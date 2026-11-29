from concurrent.futures import ThreadPoolExecutor
import time

import pytest

from remote_worker_tokens import WorkerTokenStore
from remote_worker_version_reports import (
    REPORT_MAX_AGE, REPORT_RETENTION, VersionReportConflict,
    initialize_version_reports, latest_version_reports, record_version_report,
)


def version_report(now, *, report_id='1' * 32, app_version='0.1.3-test.5', **fields):
    return {
        'schema_version': 1, 'report_id': report_id, 'app_version': app_version,
        'installed_version_code': 1003, 'selected_channel': 'pre-release',
        'protocol_version': 4, 'evidence_kind': 'package_manager',
        'observed_at': now, **fields,
    }


def test_latest_observation_and_retries_across_connections(tmp_path):
    path = tmp_path / 'arena.sqlite3'
    now = REPORT_RETENTION + REPORT_MAX_AGE
    clock = lambda: now
    initialize_version_reports(path, clock=clock)
    assert latest_version_reports(path, clock=clock)['versions'] == []
    tokens = WorkerTokenStore(path, clock=clock)
    first = tokens.issue('worker_test01', ttl_seconds=REPORT_RETENTION)
    second = tokens.issue('worker_test02', ttl_seconds=REPORT_RETENTION)
    tokens.issue('worker_legacy', ttl_seconds=REPORT_RETENTION)

    def record(worker, token, report):
        return record_version_report(
            path, worker, token, report, admit_identity=lambda: None, clock=clock,
        )

    first_received = now
    report = version_report(now)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writes = [pool.submit(record, 'worker_test01', first, report) for _ in range(2)]
        assert sorted(write.result() for write in writes) == [
            ('accepted', first_received), ('duplicate', first_received),
        ]

    now += 1
    newer = version_report(now, report_id='2' * 32, app_version='0.1.4')
    assert record('worker_test01', first, newer) == ('accepted', now)
    assert record('worker_test01', first, report) == ('duplicate', first_received)
    with pytest.raises(VersionReportConflict):
        record('worker_test01', first, dict(report, app_version='0.1.5'))
    with pytest.raises(VersionReportConflict):
        record('worker_test01', first, dict(report, report_id='3' * 32))
    with pytest.raises(PermissionError):
        record('worker_test01', second, newer)
    assert record('worker_test02', second, report) == ('accepted', now)

    tokens.revoke('worker_test01')
    with pytest.raises(PermissionError):
        record('worker_test01', first, newer)
    versions = latest_version_reports(path, clock=clock)['versions']
    assert [entry['app_version'] for entry in versions] == ['0.1.4', '0.1.3-test.5']
    assert [entry['worker_id'] for entry in versions] == ['worker_test01', 'worker_test02']
    assert not versions[0]['stale']
    assert versions[0]['installed_release_identity'] is None
    assert 'token' not in str(versions)

    now += REPORT_MAX_AGE
    assert all(entry['stale'] for entry in latest_version_reports(path, clock=clock)['versions'])
    now += REPORT_RETENTION
    initialize_version_reports(path, clock=clock)
    assert latest_version_reports(path, clock=clock)['versions'] == []
    renewed = tokens.issue('worker_test02')
    with pytest.raises(VersionReportConflict):
        record('worker_test02', renewed, report)


@pytest.mark.parametrize('changes', [
    {'schema_version': True}, {'report_id': 'invalid'}, {'app_version': 'invalid version'},
    {'installed_version_code': True}, {'installed_version_code': None},
    {'protocol_version': -1}, {'evidence_kind': 'attested'},
    {'selected_channel': 'auto'}, {'observed_at': 100.5}, {'hold_token': 'unexpected'},
])
def test_invalid_reports_do_not_write(tmp_path, changes):
    path = tmp_path / 'arena.sqlite3'
    initialize_version_reports(path)
    tokens = WorkerTokenStore(path)
    token = tokens.issue('worker_test01')
    with pytest.raises(ValueError):
        record_version_report(
            path, 'worker_test01', token, version_report(int(time.time()), **changes),
            admit_identity=lambda: pytest.fail('an invalid report reached identity admission'),
        )
    assert latest_version_reports(path)['versions'] == []
