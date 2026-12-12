'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { verifySandbox } = require('./sandbox-check.cjs');
const good = 'PID namespaces\tYes\nNetwork namespaces\tYes\nSeccomp-BPF sandbox\tYes\nYou are adequately sandboxed.';
const args = ['/usr/bin/google-chrome', '--headless'];
test('positive sandbox evidence', () => verifySandbox(good, args));
test('reject missing layers', () => {
  for (const layer of ['PID namespaces', 'Network namespaces', 'Seccomp-BPF sandbox']) {
    assert.throws(() => verifySandbox(good.replace(layer + '\tYes', layer + '\tNo'), args));
  }
});
test('reject missing verdict or command line', () => {
  assert.throws(() => verifySandbox(good.replace('adequately', 'not adequately'), args));
  assert.throws(() => verifySandbox(good, []));
});
test('reject forbidden flags without launching an unsafe browser', () => {
  for (const flag of ['--no-sandbox', '--disable-setuid-sandbox', '--disable-seccomp-filter-sandbox', '--disable-namespace-sandbox', '--disable-gpu-sandbox', '--single-process', '--no-zygote']) {
    assert.throws(() => verifySandbox(good, [...args, flag]));
  }
});
