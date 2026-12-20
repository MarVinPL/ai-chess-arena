"""Exercise the initial installation identity script without a device or network."""
from pathlib import Path
import shutil
import subprocess
import unittest
from html.parser import HTMLParser

UI = Path(__file__).resolve().parents[1] / 'remote_worker_gui/public/index.html'


class ServerField(HTMLParser):
    value = None
    attrs = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and attrs.get('id') == 'server':
            self.attrs = attrs
            self.value = attrs.get('value')


def test_default_server_is_editable_https():
    parser = ServerField()
    parser.feed(UI.read_text(encoding='utf-8'))
    assert parser.value == 'https://arena.148-113-182-137.sslip.io'
    assert 'readonly' not in parser.attrs and 'disabled' not in parser.attrs


@unittest.skipUnless(shutil.which('node'), 'Node.js required for execution test')
class InstallationIdentityTests(unittest.TestCase):
    def test_initial_identity_lifecycle(self):
        script = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
const html = fs.readFileSync(process.argv[1], 'utf8');
const start = html.indexOf('const workerIdentityKey=');
const end = html.indexOf('const cpu=', start);
assert.ok(start >= 0 && end > start);
const source = html.slice(start, end);
const key = 'arena-worker-installation-id-v1';
function launch(storage, fail = false, failCrypto = false, silentFail = false) {
  const events = {};
  const fields = {workerId: {value: '', addEventListener: (name, fn) => {events[name]=fn;}}, backendStatus: {textContent: ''}};
  let calls = 0;
  vm.runInNewContext(source, {
    document: {getElementById: name => fields[name]},
    localStorage: {
      getItem: name => storage.get(name) ?? null,
      setItem: (name, value) => {if (fail) throw Error('storage'); if (!silentFail) storage.set(name, value);}
    },
    crypto: {getRandomValues: bytes => {calls++; if (failCrypto) throw Error('crypto'); return webcrypto.getRandomValues(bytes);}}
  });
  return {id: fields.workerId.value, status: fields.backendStatus.textContent, calls, edit: id => {fields.workerId.value=id; return events.change();}};
}
const store = new Map([['unrelated', 'unchanged']]);
const first = launch(store);
assert.match(first.id, /^android_[0-9a-f]{32}$/);
assert.equal(first.calls, 1);
assert.equal(store.get(key), first.id);
assert.equal(store.get('unrelated'), 'unchanged');
assert.equal(store.size, 2);
const restart = launch(store);
assert.equal(restart.id, first.id);
assert.equal(restart.calls, 0);
assert.equal(restart.edit('android_marvin_01'), true);
assert.equal(launch(store).id, 'android_marvin_01');
assert.equal(restart.edit('bad'), false);
assert.equal(launch(store).id, 'android_marvin_01');
for (const options of [[true,false,false],[false,false,true]]) {
  const instance=launch(store,...options);
  assert.equal(instance.edit('android_other_01'),false);
  assert.equal(store.get(key),'android_marvin_01');
}
const fresh = launch(new Map());
assert.notEqual(fresh.id, first.id);
const corrupt = new Map([[key, 'bad']]);
assert.match(launch(corrupt).id, /^android_[0-9a-f]{32}$/);
// Device-name upgrade: only for a freshly generated identity, once, and never over an edited or stored one.
async function launchWithModel(storage, model, editBefore) {
  const events = {};
  const fields = {workerId: {value: '', addEventListener: (name, fn) => {events[name]=fn;}}, backendStatus: {textContent: ''}};
  vm.runInNewContext(source, {
    document: {getElementById: name => fields[name]},
    localStorage: {getItem: name => storage.get(name) ?? null, setItem: (name, value) => storage.set(name, value)},
    crypto: {getRandomValues: bytes => webcrypto.getRandomValues(bytes)},
    navigator: {userAgentData: {getHighEntropyValues: async () => ({model})}}
  });
  if (editBefore) {fields.workerId.value = editBefore; await events.change();}
  await new Promise(resolve => setTimeout(resolve, 10));
  return fields.workerId.value;
}
(async () => {
  const s1 = new Map();
  const named = await launchWithModel(s1, 'Pixel 8');
  assert.match(named, /^android_pixel8_[0-9a-f]{8}$/);
  assert.equal(s1.get(key), named);
  assert.match(await launchWithModel(new Map(), 'K'), /^android_[0-9a-f]{32}$/);
  assert.match(await launchWithModel(new Map(), ''), /^android_[0-9a-f]{32}$/);
  const s2 = new Map();
  assert.equal(await launchWithModel(s2, 'Pixel 8', 'android_marvin_01'), 'android_marvin_01');
  assert.equal(s2.get(key), 'android_marvin_01');
  const s3 = new Map([[key, 'android_marvin_01']]);
  assert.equal(await launchWithModel(s3, 'Pixel 8'), 'android_marvin_01');
})().catch(error => {console.error(error); process.exit(1);});
// Optional device name button: explicit click only.
{
  const events = {}; let click = null;
  const fields = {workerId: {value: '', addEventListener: (n, f) => {events[n]=f;}}, backendStatus: {textContent: ''},
    deviceLabel: {value: 'Telefon Marcina!'}, applyDeviceLabel: {addEventListener: (n, f) => {click = f;}}};
  const storage = new Map();
  vm.runInNewContext(source, {document: {getElementById: n => fields[n]},
    localStorage: {getItem: n => storage.get(n) ?? null, setItem: (n, v) => storage.set(n, v)},
    crypto: {getRandomValues: b => webcrypto.getRandomValues(b)}});
  const before = fields.workerId.value;
  click();
  assert.match(fields.workerId.value, /^android_telefon_marcina_[0-9a-f]{8}$/);
  assert.equal(storage.get(key), fields.workerId.value);
  assert.notEqual(fields.workerId.value, before);
  fields.deviceLabel.value = 'x';
  const kept = fields.workerId.value;
  click();
  assert.equal(fields.workerId.value, kept);
  assert.ok(fields.backendStatus.textContent.includes('Wpisz nazwę'));
}
for (const failure of [launch(new Map(), true), launch(new Map(), false, true), launch(new Map(), false, false, true)]) {
  assert.equal(failure.id, '');
  assert.ok(failure.status.includes('Wpisz go ręcznie'));
}
'''
        subprocess.run(['node', '-e', script, str(UI)], check=True, timeout=15)
