'use strict';
// Bootstrap only the exact npm release into an isolated runner-local prefix.
// No project script, lifecycle hook, registry resolution or global host change.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');

const NODE = '26.15.0';
const NPM = '12.2.3';
const INTEGRITY = 'ovmNRRe76Jvcp1E6iOePQ6H9Zr4XMOrqgfaeGNhtRvP3XSl2Lo/a9C1N5/jRlLLrsqCem/omgGdZHpZ5a6yn1Q==';
const URL = 'https://registry.npmjs.org/npm/-/npm-12.2.3.tgz';

function verifyArchive(bytes) {
  if (!Buffer.isBuffer(bytes) || bytes.length > 20 * 1024 * 1024 ||
      crypto.createHash('sha512').update(bytes).digest('base64') !== INTEGRITY) {
    throw new Error('npm archive integrity mismatch');
  }
}

function run(args, cwd) {
  const result = spawnSync(process.execPath, args, {
    cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 60000,
  });
  if (result.error || result.status !== 0) {
    throw new Error('npm bootstrap command failed: ' + (result.error || result.stderr));
  }
  return result.stdout.trim();
}

async function main() {
  if (process.versions.node !== NODE) throw new Error('Unexpected Node.js version');
  const temp = process.env.RUNNER_TEMP;
  const githubPath = process.env.GITHUB_PATH;
  if (!temp || !githubPath || !path.isAbsolute(temp) || !path.isAbsolute(githubPath)) {
    throw new Error('Require runner-local temporary directory and GITHUB_PATH');
  }
  const prefix = fs.mkdtempSync(path.join(temp, 'arena-npm-'));
  const archive = path.join(prefix, 'npm.tgz');
  const cache = path.join(prefix, 'bootstrap-cache');
  const windows = process.platform === 'win32';
  const moduleRoot = windows ? path.join(prefix, 'node_modules') : path.join(prefix, 'lib', 'node_modules');
  const bundledRoot = windows
    ? path.join(path.dirname(process.execPath), 'node_modules')
    : path.join(path.dirname(process.execPath), '..', 'lib', 'node_modules');
  const bundled = path.join(bundledRoot, 'npm', 'bin', 'npm-cli.js');
  try {
    const response = await fetch(URL, { redirect: 'error', signal: AbortSignal.timeout(60000) });
    if (!response.ok) throw new Error('npm archive HTTP ' + response.status);
    const chunks = [];
    let length = 0;
    for await (const chunk of response.body) {
      length += chunk.length;
      if (length > 20 * 1024 * 1024) throw new Error('npm archive too large');
      chunks.push(chunk);
    }
    const bytes = Buffer.concat(chunks);
    verifyArchive(bytes);
    fs.writeFileSync(archive, bytes, { mode: 0o600, flag: 'wx' });
    run([bundled, 'install', '--global', '--prefix', prefix, '--cache', cache,
      '--offline', '--ignore-scripts', '--no-audit', '--no-fund', archive], prefix);
    for (const cli of ['npm-cli.js', 'npx-cli.js']) {
      if (run([path.join(moduleRoot, 'npm', 'bin', cli), '--version'], prefix) !== NPM) {
        throw new Error('Unexpected installed npm/npx version');
      }
    }
    const bin = windows ? prefix : path.join(prefix, 'bin');
    for (const name of windows ? ['npm.cmd', 'npx.cmd'] : ['npm', 'npx']) {
      if (!fs.existsSync(path.join(bin, name))) throw new Error('Missing npm/npx shim');
    }
    fs.unlinkSync(archive);
    fs.rmSync(cache, { recursive: true, force: true });
    fs.appendFileSync(githubPath, bin + '\n');
    console.log('Verified Node.js ' + NODE + ', npm/npx ' + NPM);
  } catch (error) {
    fs.rmSync(prefix, { recursive: true, force: true });
    throw error;
  }
}

module.exports = { verifyArchive, NODE, NPM };
if (require.main === module) main().catch(error => { console.error(error.message); process.exitCode = 1; });
