'use strict';
const assert = require('node:assert/strict');
const { verify, run } = require('../.github/actions/gradle-local-cache-gate/index.cjs');
const sha='a'.repeat(40);
const env={GITHUB_ACTIONS:'true',ARENA_HOSTED_MODE:'synthetic',GITHUB_WORKFLOW_REF:'MarVinPL/ai-chess-arena/.github/workflows/gradle-dependencies-warmup.yml@refs/heads/feat/issue-508-ci-toolchain',GITHUB_WORKFLOW_SHA:sha,ACTIONS_CACHE_MODE:'none',RUNNER_ENVIRONMENT:'github-hosted',RUNNER_OS:'Linux',RUNNER_ARCH:'X64',GITHUB_EVENT_NAME:'workflow_dispatch',GITHUB_RUN_ID:'123',GITHUB_RUN_ATTEMPT:'1',GITHUB_REPOSITORY:'MarVinPL/ai-chess-arena',GITHUB_REF:'refs/heads/feat/issue-508-ci-toolchain',EXPECTED_SHA:sha,GITHUB_SHA:sha};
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
console.log('Cache gate: valid context, ' + (2 * Object.keys(env).length) + ' missing/mismatch cases and checkout mismatch PASS');

// Synthetic fixture only: never mutate process.env or run the real inventory.
const path = require('node:path');
const os = require('node:os');
const fs = require('node:fs');
const { spawnSync } = require('node:child_process');
const root = path.resolve(__dirname, '..');
const readHead = (cmd, args, opts) => {
  assert.equal(cmd, 'git');
  assert.deepEqual(args, ['rev-parse', 'HEAD']);
  assert.ok(path.isAbsolute(opts.cwd));
  return sha + '\n';
};
const fixture = Object.freeze({...env, GITHUB_WORKSPACE:root,
  ImageOS:'ubuntu24', ImageVersion:'fixture'});
let checks = 0;
const record = (f) => { f(); checks++; };
const quiet = console.log;
console.log = () => {};
try {
  for (const phase of ['inventory', 'final']) {
    record(() => {
      const current = Object.freeze({...fixture, INPUT_PHASE:phase});
      let called = 0;
      run(current, readHead, (cmd,args,opts) => {
        called++;
        assert.equal(cmd,'python3');
        assert.deepEqual(args,['-I','-B','scripts/hosted_disk_admission.py',phase]);
        assert.equal(opts.cwd, root);
        assert.equal(opts.stdio,'inherit');
        assert.equal(opts.shell,false);
        assert.equal(opts.env,current);
        return {status:0,signal:null};
      });
      assert.equal(called,1);
    });
    for (const mode of [undefined, '', 'read', 'read-only', 'write', 'NONE']) {
      record(() => {
        const current = {...fixture, INPUT_PHASE:phase};
        if (mode === undefined) delete current.ACTIONS_CACHE_MODE;
        else current.ACTIONS_CACHE_MODE = mode;
        assert.throws(() => run(current,readHead,() => assert.fail('spawn after invalid cache mode')), /admission refused/);
      });
    }
    for (const [key,value] of [['ARENA_HOSTED_MODE','configure'],['ARENA_HOSTED_MODE','cold-warm'],
      ['GITHUB_RUN_ID','0'],['GITHUB_RUN_ATTEMPT','2'],['GITHUB_WORKFLOW_SHA','b'.repeat(40)],
      ['GITHUB_REPOSITORY','other/repo'],['GITHUB_REF','refs/heads/main']]) {
      record(() => assert.throws(() => run({...fixture,INPUT_PHASE:phase,[key]:value},readHead,
        () => assert.fail('spawn after invalid context')), /admission refused|phase\/mode mismatch/));
    }
    record(() => assert.throws(() => run({...fixture,INPUT_PHASE:phase},() => 'b'.repeat(40),
      () => assert.fail('spawn after checkout mismatch')), /admission refused/));
    for (const result of [{status:1},{status:null,signal:'SIGTERM'},
      {status:null,error:new Error('fixture spawn error')},{status:0,signal:'SIGKILL'}]) {
      record(() => assert.throws(() => run({...fixture,INPUT_PHASE:phase},readHead,() => result),
        /Hosted disk .* failed/));
    }
  }
  for (const phase of ['setup','checkpoint','inventory;build']) {
    record(() => assert.throws(() => run({...fixture,INPUT_PHASE:phase},
      () => assert.fail('unexpected git read'),() => assert.fail('unexpected spawn')), /Invalid phase/));
  }
  record(() => run({...fixture,INPUT_PHASE:'verify'},readHead,() => assert.fail('verify spawned a child')));
  for (const [phase,mode] of [['configure','configure'],['build','cold-warm']]) {
    record(() => run({...fixture,INPUT_PHASE:phase,ARENA_HOSTED_MODE:mode},readHead,(cmd,args) => {
      assert.equal(cmd,'bash');
      assert.deepEqual(args,['scripts/gradle_local_cold_warm.sh']);
      return {status:0};
    }));
    record(() => assert.throws(() => run({...fixture,INPUT_PHASE:phase},readHead,
      () => assert.fail('synthetic started a build')), /phase\/mode mismatch/));
  }
  // Real child-process inheritance, with the original Python context gate
  // imported into a disposable fixture. No filesystem inventory or build.
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(),'arena-cache-gate-fixture-'));
  try {
    fs.mkdirSync(path.join(tmp,'scripts'));
    fs.writeFileSync(path.join(tmp,'scripts','hosted_disk_admission.py'),
      'import os, sys\n' +
      'sys.path.insert(0, ' + JSON.stringify(path.join(root,'scripts')) + ')\n' +
      'from hosted_disk_admission import verify_context\n' +
      'assert sys.flags.isolated and sys.flags.dont_write_bytecode\n' +
      'verify_context(os.environ, ' + JSON.stringify(sha) + ', "x86_64")\n' +
      'assert sys.argv[1] in ("inventory", "final")\n');
    for (const phase of ['inventory','final']) {
      record(() => run(Object.freeze({...fixture,INPUT_PHASE:phase,GITHUB_WORKSPACE:tmp}),
        readHead,spawnSync));
      // Independent Python check still refuses an image context not accepted
      // by the original helper, even when the JS checks pass.
      record(() => assert.throws(() => run({...fixture,INPUT_PHASE:phase,GITHUB_WORKSPACE:tmp,
        ImageOS:'unqualified'},readHead,(cmd,args,opts) => {
        const result = spawnSync(cmd,args,{...opts,stdio:'pipe',encoding:'utf8'});
        assert.notEqual(result.status,0);
        assert.match(result.stderr,/unqualified ImageOS/);
        return result;
      }), /Hosted disk .* failed/));
    }
  } finally { fs.rmSync(tmp,{recursive:true,force:true}); }
} finally { console.log = quiet; }
console.log('Synthetic child routing, unchanged environment, independent refusal and failures: ' + checks + '/' + checks + ' PASS');
