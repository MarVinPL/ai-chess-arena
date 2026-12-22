"""Issue #375: Worker version vs newest release of its own channel (panel, informational)."""
from __future__ import annotations

from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
const assert = require('node:assert/strict');
const api = require('./web/js/remote-workers.js');
const now = 1795920000;
const feed = {schema_version: 1, state: 'verified', verified_at: now - 60, expires_at: now + 1740,
  candidates: [
    {channel: 'Latest', version_code: 1009, version_name: '0.1.8'},
    {channel: 'Pre-release', version_code: 1011, version_name: '0.1.10'},
    {channel: 'Latest', version_code: 1010, version_name: '0.1.9'},
  ]};
const report = extra => Object.assign({app_version: '0.1.8', installed_version_code: 1009,
  selected_channel: 'latest', evidence_kind: 'package_manager', stale: false}, extra);
const status = (version, f = feed) => api.deriveReleaseStatus(version, f, now);

assert.equal(api.RELEASE_FEED_ENDPOINT, '/api/android-worker/release-candidates/v1');
// Older code than newest Latest -> outdated; Pre-release publications do not count for Latest.
let s = status(report());
assert.equal(s.state, 'outdated');
assert.equal(s.text, 'Dostępna nowsza wersja: 0.1.9 (kod 1010).');
s = status(report({installed_version_code: 1010}));
assert.equal(s.state, 'current');
assert.equal(s.text, 'Aktualna, najnowsze w kanale: 0.1.9 (kod 1010).');
assert.equal(status(report({installed_version_code: 1012})).state, 'current');
// Pre-release channel compares only with Pre-release publications (as the Worker does).
s = status(report({selected_channel: 'pre-release', installed_version_code: 1010}));
assert.equal(s.state, 'outdated');
assert.match(s.text, /0\.1\.10 \(kod 1011\)/);
// Stale report keeps the comparison but is marked.
s = status(report({stale: true}));
assert.equal(s.state, 'stale');
assert.match(s.text, /Raport wersji jest nieświeży\./);
// Unknown cases never claim "up to date".
for (const [version, f] of [
  [report(), null],
  [report(), {state: 'unknown', candidates: [], expires_at: null}],
  [report(), Object.assign({}, feed, {expires_at: now})],
  [undefined, feed],
  [report({selected_channel: null}), feed],
  [report({evidence_kind: 'declared'}), feed],
  [report({installed_version_code: null}), feed],
  [report({installed_version_code: 0}), feed],
  [report({selected_channel: 'pre-release'}), Object.assign({}, feed, {candidates: [feed.candidates[0]]})],
]) {
  const result = status(version, f);
  assert.equal(result.state, 'unknown', JSON.stringify([version, f]));
  assert.match(result.text, /^Nieznany: /);
}
s = status(report({app_version: '0.1.8', evidence_kind: 'declared', installed_version_code: null}));
assert.equal(s.state, 'unknown');
assert.equal(s.text, 'Nieznany: wersja zgłoszona przez aplikację, bez kodu APK do porównania');
s = status(report({installed_version_code: 2000009}));
assert.equal(s.state, 'unknown');
assert.equal(s.text, 'Aplikacja testowa (kod 2000009), nie porównywana z wydaniami');
console.log('RELEASE_STATUS_OK');
"""


def test_release_status_logic_in_node():
    proc = subprocess.run(['node', '-e', SCRIPT], cwd=ROOT, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert 'RELEASE_STATUS_OK' in proc.stdout
