'use strict';
const assert = require('node:assert/strict');
const { verify } = require('../.github/actions/gradle-local-cache-gate/index.cjs');
const sha='a'.repeat(40);
const env={GITHUB_ACTIONS:'true',ARENA_HOSTED_MODE:'synthetic',GITHUB_WORKFLOW_REF:'MarVinPL/ai-chess-arena/.github/workflows/gradle-dependencies-warmup.yml@refs/heads/feat/issue-508-ci-toolchain',GITHUB_WORKFLOW_SHA:sha,ACTIONS_CACHE_MODE:'none',RUNNER_ENVIRONMENT:'github-hosted',RUNNER_OS:'Linux',RUNNER_ARCH:'X64',GITHUB_EVENT_NAME:'workflow_dispatch',GITHUB_RUN_ATTEMPT:'1',GITHUB_REPOSITORY:'MarVinPL/ai-chess-arena',GITHUB_REF:'refs/heads/feat/issue-508-ci-toolchain',EXPECTED_SHA:sha,GITHUB_SHA:sha};
const log=console.log; console.log=()=>{};
try {
  assert.equal(verify(env,sha),true);
  for (const key of Object.keys(env)) {
    assert.equal(verify({...env,[key]:'wrong'},sha),false,key);
    const missing={...env}; delete missing[key];
    assert.equal(verify(missing,sha),false,key);
  }
  assert.equal(verify(env,'b'.repeat(40)),false);
} finally { console.log=log; }
console.log('Cache gate: valid context, 28 missing/mismatch cases and checkout mismatch PASS');
