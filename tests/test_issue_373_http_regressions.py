"""Local HTTP regression coverage for issue #373, using isolated SQLite."""
from contextlib import closing
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

import server
from remote_worker_rate_policy import WorkerRatePolicy, ROUTE_LIMITS

ROUTE = "/api/remote-workers/version-report"
WORKER = "worker_test_373"


class HttpRegressionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "arena.sqlite3"
        self.now = int(time.time())
        server.remote_worker_version_reports.initialize_version_reports(self.db)
        self.tokens = server.remote_worker_tokens.WorkerTokenStore(self.db)
        self.token = self.tokens.issue(WORKER)
        self.policy = WorkerRatePolicy(clock=lambda: 0)
        self.enterContext(patch.object(server, "DB", self.db))
        self.enterContext(patch.object(server, "_worker_rate_policy", self.policy))
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.http.shutdown)

    def payload(self, **changes):
        report = dict(schema_version=1, report_id="b"*32, app_version="0.1.3",
                      installed_version_code=None, selected_channel="latest",
                      protocol_version=None, evidence_kind="declared",
                      observed_at=self.now)
        report.update(changes)
        return dict(worker_id=WORKER, token=self.token, nonce="a"*32, report=report)

    def rows(self):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("SELECT * FROM worker_version_reports ORDER BY worker_id, report_id").fetchall()

    def request(self, payload, expected, *, duplicate_length=False, forwarding=False):
        body = json.dumps(payload).encode()
        with closing(http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)) as conn:
            conn.putrequest("POST", ROUTE)
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(body)))
            if duplicate_length:
                conn.putheader("Content-Length", str(len(body)))
            if forwarding:
                conn.putheader("X-Forwarded-For", "192.0.2.1")
            conn.endheaders(body)
            response = conn.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, expected, result)
            if expected != 200:
                self.assertNotIn("authenticated", result)
                self.assertNotIn("received_at", result)
                self.assertNotIn(self.token, json.dumps(result))
            if duplicate_length:
                self.assertTrue(response.will_close)
            return result

    def test_r01_conflict_preserves_report(self):
        self.request(self.payload(), 200)
        before = self.rows()
        self.assertEqual(len(before), 1)
        self.request(self.payload(app_version="0.1.4"), 409)
        self.assertEqual(self.rows(), before)

    def test_r02_invalid_report(self):
        self.request(self.payload(app_version="invalid"), 400)
        self.assertEqual(self.rows(), [])

    def test_r03_sqlite_write_failure(self):
        self.request(self.payload(), 200)
        before = self.rows()
        self.assertEqual(len(before), 1)
        observed = []
        def fail_after_insert(db, now):
            self.assertTrue(db.in_transaction)
            observed.extend(db.execute(
                "SELECT report_id FROM worker_version_reports WHERE report_id=?",
                ("c"*32,)).fetchall())
            raise sqlite3.OperationalError("test failure before commit")
        with patch.object(server.remote_worker_version_reports, "_prune",
                          side_effect=fail_after_insert) as prune:
            self.request(self.payload(report_id="c"*32, observed_at=self.now+1), 503)
            prune.assert_called_once()
        self.assertEqual(observed, [("c"*32,)])
        self.assertEqual(self.rows(), before)

    def test_r04_identity_limit(self):
        self.request(self.payload(), 200)
        before = self.rows()
        for _ in range(ROUTE_LIMITS["version-report"] - 1):
            self.assertTrue(self.policy.admit_authenticated("version-report", WORKER))
        self.request(self.payload(report_id="c"*32, observed_at=self.now+1), 429)
        self.assertEqual(self.rows(), before)

    def test_r05_expiry_before_transaction(self):
        self.assertTrue(self.tokens.authenticate(WORKER, self.token))
        original = server.remote_worker_version_reports.record_version_report
        def expire_then_record(*args, **kwargs):
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE worker_tokens SET expires_at=? WHERE worker_id=?",
                           (self.now-1, WORKER))
            return original(*args, **kwargs)
        with patch.object(server.remote_worker_version_reports, "record_version_report",
                          side_effect=expire_then_record) as record:
            self.request(self.payload(), 401)
            record.assert_called_once()
        self.assertEqual(self.rows(), [])

    def test_r06_duplicate_content_length(self):
        transitions = []
        original = server.Handler._reject_worker_request
        def observe_rejection(handler, exc):
            # HTTP/1.0 normally starts closed; isolate the rejection's effect.
            handler.close_connection = False
            before = handler.close_connection
            original(handler, exc)
            transitions.append((exc.status, before, handler.close_connection))
        with patch.object(server.Handler, "_reject_worker_request", observe_rejection), patch.object(
                server.remote_worker_version_reports, "record_version_report") as record:
            self.request(self.payload(), 400, duplicate_length=True)
            record.assert_not_called()
        self.assertEqual(transitions, [(400, False, True)])
        self.assertEqual(self.rows(), [])

    def assert_peer_denied(self):
        with patch.object(server, "read_worker_json") as parser, patch.object(
                server.remote_worker_version_reports, "record_version_report") as record:
            self.request(dict(self.payload(), worker_id="worker_other_373"), 429, forwarding=True)
            parser.assert_not_called()
            record.assert_not_called()
        self.assertEqual(self.rows(), [])

    def test_r07_route_peer_limit(self):
        for _ in range(10 * ROUTE_LIMITS["version-report"]):
            self.assertTrue(self.policy.admit_peer("version-report", "127.0.0.1"))
        self.assert_peer_denied()

    def test_r07_global_peer_limit(self):
        for _ in range(600):
            self.assertTrue(self.policy.admit_peer("job-poll", "127.0.0.1"))
        self.assert_peer_denied()
