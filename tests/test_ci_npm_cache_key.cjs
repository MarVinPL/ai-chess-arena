'use strict';
const assert = require('node:assert/strict');
const { cacheKey } = require('../scripts/ci_npm_cache_key.cjs');
const inputs = ['Linux', 'X64', '24.23.0', '12.2.3', Buffer.from('{"lockfileVersion":3}')];
const key = cacheKey(...inputs);
assert.match(key, /^arena-npm-v2-Linux-X64-24\.23\.0-12\.2\.3-[a-f0-9]{64}$/);
assert.equal(cacheKey(...inputs), key);
for (const [i, different] of [[0,'Windows'],[1,'ARM64'],[2,'24.23.1'],[3,'12.2.4'],[4,Buffer.from('different')]]) {
  const changed = [...inputs]; changed[i] = different;
  assert.notEqual(cacheKey(...changed), key);
}
for (const [i, invalid] of [[0,'bad'],[1,'bad'],[2,'latest'],[3,'stable'],[4,Buffer.alloc(0)]]) {
  const changed = [...inputs]; changed[i] = invalid;
  assert.throws(() => cacheKey(...changed), /Invalid npm cache inputs/);
}
console.log('npm cache fingerprint: stability, five input mutations and five refusals PASS');
