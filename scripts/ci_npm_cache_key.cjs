'use strict';
// Exact dependency archive cache; no node_modules, credentials or broad fallback.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');

function cacheKey(os, arch, node, npm, lockBytes) {
  if (!['Linux', 'Windows'].includes(os) || !['X64', 'ARM64'].includes(arch) ||
      !/^\d+\.\d+\.\d+$/.test(node) || !/^\d+\.\d+\.\d+$/.test(npm) ||
      !Buffer.isBuffer(lockBytes) || lockBytes.length === 0) throw new Error('Invalid npm cache inputs');
  return ['arena-npm-v2', os, arch, node, npm,
    crypto.createHash('sha256').update(lockBytes).digest('hex')].join('-');
}

function main() {
  const { RUNNER_OS, RUNNER_ARCH, RUNNER_TEMP, GITHUB_OUTPUT, GITHUB_ENV } = process.env;
  const lock = process.argv[2];
  if (!lock || !RUNNER_TEMP || !GITHUB_OUTPUT || !GITHUB_ENV ||
      !path.isAbsolute(RUNNER_TEMP) || !path.isAbsolute(GITHUB_OUTPUT) || !path.isAbsolute(GITHUB_ENV)) {
    throw new Error('Missing runner-local cache contract');
  }
  // The preceding workflow step verifies npm and npx on PATH. Independently
  // select the installed npm shim with the same PATH (Windows uses cmd.exe).
  // The Windows shim needs a shell: pass one constant command, not an args array.
  const options = { encoding: 'utf8', timeout: 15000 };
  const npm = process.platform === 'win32'
    ? spawnSync('npm.cmd --version', { ...options, shell: true })
    : spawnSync('npm', ['--version'], options);
  if (npm.error || npm.status !== 0 || process.versions.node !== '26.15.1' ||
      npm.stdout.trim() !== '12.2.3') throw new Error('Unexpected npm toolchain');
  const bytes = fs.readFileSync(lock);
  const parsed = JSON.parse(bytes.toString('utf8'));
  if (!parsed.packages || parsed.lockfileVersion !== 3) throw new Error('Require npm v3 lockfile');
  const key = cacheKey(RUNNER_OS, RUNNER_ARCH, process.versions.node, npm.stdout.trim(), bytes);
  const cache = path.join(RUNNER_TEMP, 'arena-npm-cache');
  fs.appendFileSync(GITHUB_OUTPUT, 'key=' + key + '\npath=' + path.join(cache, '_cacache') + '\n');
  fs.appendFileSync(GITHUB_ENV, 'NPM_CONFIG_CACHE=' + cache + '\n');
  console.log(key);
}

module.exports = { cacheKey };
if (require.main === module) main();
