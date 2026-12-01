"""Opt-in transport authenticated only by the independently pinned supervisor."""

import re
import sqlite3

from remote_worker_http_validation import WorkerRequestError

ROUTE = "/api/remote-stop-observer/v1/stop-observations"
_SIGNATURE = re.compile(r"[0-9a-f]{16,144}\Z")


def handle_stop_observer(handler, db, payload, *, admit_identity):
    from remote_worker_stop_observer import StopObserverAuthenticationError, observation_bytes
    from remote_worker_update_pause import WorkerUpdatePause

    try:
        if set(payload) != {"event", "evidence", "signature"}:
            raise ValueError("Invalid STOP observer envelope")
        event, evidence, encoded = (payload[field] for field in ("event", "evidence", "signature"))
        observation_bytes(event, evidence)
        if not isinstance(encoded, str) or len(encoded) % 2 or not _SIGNATURE.fullmatch(encoded):
            raise ValueError("Invalid STOP observer signature")
    except ValueError:
        handler.send_json({"error": "Invalid STOP observer request"}, 400)
        return

    signature = bytes.fromhex(encoded)
    admit = lambda: admit_identity(ROUTE, evidence["worker_id"])
    try:
        pause = WorkerUpdatePause(db)
        if event == "assignment":
            reply = pause.read_native_stop_handoff(evidence, signature, admit=admit)
        elif event in ("started", "stop_claim"):
            pause.register_native_stop_execution(evidence, signature, admit=admit,
                                                 stop_claim=event == "stop_claim")
            reply = {"state": "registered"}
        elif event == "poll":
            reply = pause.poll_native_stop_execution(evidence, signature, admit=admit)
        elif event == "completed":
            reply = pause.record_supervised_completion(evidence, signature, admit=admit)
        else:
            digest = pause.acknowledge_native_stop_from_arena(evidence, signature, admit=admit)
            if digest is None:
                handler.send_json({"state": "proof_received"}, 202)
                return
            reply = {"state": "acknowledged", "checkpoint_sha256": digest}
        handler.send_json(reply)
    except StopObserverAuthenticationError:
        handler.send_json({"error": "STOP observer authentication failed"}, 401)
    except sqlite3.Error:
        handler.send_json({"error": "STOP observer temporarily unavailable"}, 503)
    except WorkerRequestError:
        raise
    except ValueError:
        handler.send_json({"error": "STOP observer state conflict"}, 409)
