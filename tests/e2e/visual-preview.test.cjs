'use strict';
const assert = require('node:assert/strict');
const test = require('node:test');
const { responseFor, SCENARIOS, SIZES } = require('./visual-preview.cjs');

test('only actual checked-out assets, known API fixtures and GET allowed', () => {
  assert.deepEqual(responseFor('http://arena.test/', 'GET').asset, ['index.html','text/html']);
  assert.deepEqual(responseFor('http://arena.test/remote-workers', 'GET').asset, ['remote_workers.html','text/html']);
  assert.equal(responseFor('http://arena.test/assets/pieces/cburnett/wQ.svg','GET').asset[0], 'web/pieces/cburnett/wQ.svg');
  assert.equal(responseFor('http://arena.test/api/live','GET').json.game_state, 'active');
  assert.equal(responseFor('http://arena.test/api/remote-workers/registry','GET').json.workers.length, 2);
  for (const [url, method] of [
    ['https://arena.test/api/live','GET'], ['http://127.0.0.1/api/live','GET'],
    ['http://arena.test/api/tournaments/start','POST'], ['http://arena.test/api/live','POST'],
    ['http://arena.test/api/not-a-fixture','GET'], ['http://arena.test/assets/pieces/other/wQ.svg','GET'],
    ['http://arena.test/assets/../../.env','GET'], ['http://arena.test@elsewhere.test/','GET'],
    ['file:///etc/passwd','GET'], ['not a URL','GET'],
  ]) assert.equal(responseFor(url,method),null);
});
test('exact six distinct views and two fixed CSS viewports', () => {
  assert.deepEqual(SCENARIOS,['live','tournaments','models','history','settings','workers']);
  assert.deepEqual(SIZES,[{width:1348,height:926},{width:390,height:844}]);
});
