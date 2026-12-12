'use strict';
const { execFileSync, spawnSync } = require('node:child_process');
const path = require('node:path');
function verify(env, sha) {
  const checks = [
    ['GITHUB_ACTIONS', env.GITHUB_ACTIONS === 'true', env.GITHUB_ACTIONS],
    ['ARENA_HOSTED_MODE', ['synthetic','configure','cold-warm'].includes(env.ARENA_HOSTED_MODE), env.ARENA_HOSTED_MODE],
    ['GITHUB_WORKFLOW_REF', env.GITHUB_WORKFLOW_REF === 'MarVinPL/ai-chess-arena/.github/workflows/gradle-dependencies-warmup.yml@refs/heads/feat/issue-508-ci-toolchain', env.GITHUB_WORKFLOW_REF],
    ['GITHUB_WORKFLOW_SHA', env.GITHUB_WORKFLOW_SHA === sha, env.GITHUB_WORKFLOW_SHA],
    ['ACTIONS_CACHE_MODE', env.ACTIONS_CACHE_MODE === 'none', env.ACTIONS_CACHE_MODE],
    ['RUNNER_ENVIRONMENT', env.RUNNER_ENVIRONMENT === 'github-hosted', env.RUNNER_ENVIRONMENT],
    ['RUNNER_OS', env.RUNNER_OS === 'Linux', env.RUNNER_OS],
    ['RUNNER_ARCH', env.RUNNER_ARCH === 'X64', env.RUNNER_ARCH],
    ['GITHUB_EVENT_NAME', env.GITHUB_EVENT_NAME === 'workflow_dispatch', env.GITHUB_EVENT_NAME],
    ['GITHUB_RUN_ATTEMPT', env.GITHUB_RUN_ATTEMPT === '1', env.GITHUB_RUN_ATTEMPT],
    ['GITHUB_REPOSITORY', env.GITHUB_REPOSITORY === 'MarVinPL/ai-chess-arena', env.GITHUB_REPOSITORY],
    ['GITHUB_REF', env.GITHUB_REF === 'refs/heads/feat/issue-508-ci-toolchain', env.GITHUB_REF],
    ['EXPECTED_SHA_FORMAT', /^[0-9a-f]{40}$/.test(env.EXPECTED_SHA || ''), env.EXPECTED_SHA],
    ['EXPECTED_SHA_MATCH', env.EXPECTED_SHA === env.GITHUB_SHA && sha === env.GITHUB_SHA, env.GITHUB_SHA],
  ];
  for (const [label, passed, value] of checks) {
    console.log(label + ': ' + (passed ? 'PASS' : value === undefined || value === '' ? 'UNSET' : 'MISMATCH'));
  }
  return checks.every(([, passed]) => passed);
}
function main() {
  const phase = process.env.INPUT_PHASE;
  if (!['verify','configure','build'].includes(phase)) throw new Error('Invalid phase');
  const root = process.env.GITHUB_WORKSPACE;
  if (!root || !path.isAbsolute(root)) throw new Error('Missing workspace');
  const sha = execFileSync('git', ['rev-parse', 'HEAD'], {cwd: root, encoding: 'utf8'}).trim();
  if (!verify(process.env, sha)) throw new Error('Local Gradle admission refused');
  console.log('RUNNER_CACHE_MODE_NONE_VERIFIED');
  if (phase !== 'verify') {
    if (process.env.ARENA_HOSTED_MODE !== (phase === 'configure' ? 'configure' : 'cold-warm')) throw new Error('Hosted phase/mode mismatch');
    // The child inherits the actual runner-injected mode. Never synthesize it.
    const result = spawnSync('bash', ['scripts/gradle_local_cold_warm.sh'], {cwd:root, stdio:'inherit'});
    if (result.error || result.status !== 0) throw new Error('Local Gradle proof failed');
  }
}
module.exports = { verify };
if (require.main === module) {
  try { main(); } catch (e) { console.error(e.message); process.exitCode = 1; }
}
