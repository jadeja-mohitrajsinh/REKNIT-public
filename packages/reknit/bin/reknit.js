#!/usr/bin/env node
import { spawn, spawnSync } from 'node:child_process'
import { lstat, readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { filenames, manifestSummary, maxBytes } from '../manifests.js'

const workspaceOrigin = 'https://reknit.amplify.app/'
const args = process.argv.slice(2)

function hasCommand(bin, checkArgs = ['--version']) {
  const result = spawnSync(bin, checkArgs, {encoding: 'utf8', timeout: 5000})
  return !result.error && result.status === 0 ? (result.stdout || result.stderr || '').trim() : null
}

const {version} = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8'))
const wheel = fileURLToPath(new URL('../python/reknit-0.1.0-py3-none-any.whl', import.meta.url))

function runCheck(dirArg) {
  const target = JSON.stringify(dirArg || '.')
  console.log('REKNIT ' + version + ' · environment check')
  console.log(hasCommand('uv') || 'Missing uv. Install it from https://docs.astral.sh/uv/')
  console.log(hasCommand('docker', ['version', '--format', 'Docker {{.Server.Version}}']) ||
    'Docker unavailable. Start Docker for replay and sandboxed tests.')
  console.log('No Python calls were checked. Run one of these commands with your project files.')
  console.log('npx reknit scan ' + target + ' --venv .venv-old --compare-venv .venv-new')
  console.log('npx reknit discover ' + target + ' --venv .venv --max-changes 2 --time-limit 120')
  console.log('npx reknit replay app.py --before before.txt --after after.txt')
  process.exit(0)
}

if (['--version', '-V'].includes(args[0])) {
  console.log(version)
  process.exit(0)
}

if (['scan', 'discover', 'replay'].includes(args[0])) {
  try {
    await lstat(wheel)
  } catch {
    console.error('Missing bundled Python wheel. Reinstall the npm archive or run npm pack in packages/reknit.')
    process.exit(2)
  }
  const result = spawnSync('uv', [
    'run', '--no-config', '--isolated', '--no-project', '--python', '3.12',
    '--with', wheel, 'python', '-I', '-m', 'snippetcompat.cli', ...args,
  ], {stdio: 'inherit'})
  if (result.error) console.error('Could not start uv. See https://docs.astral.sh/uv/ · ' + result.error.message)
  process.exit(result.status ?? 2)
}

if (args[0] === '--help' || args[0] === '-h') {
  console.log('REKNIT ' + version)
  console.log('  reknit [--print] [directory]   Open a local manifest inventory in REKNIT')
  console.log('  reknit check [directory]       Check uv and Docker availability')
  console.log('  reknit scan [directory]        Compare calls in Python environments')
  console.log('  reknit discover [directory]    Search for a compatible repair')
  console.log('  reknit replay FILE --before OLD --after NEW   Run trusted code in Docker')
  console.log('Use --help after a command for options. Python commands require uv.')
  process.exit(0)
}
if (args[0] === 'check') {
  if (args.length > 2 || args[1]?.startsWith('-')) {
    console.error('Usage: reknit check [directory]')
    process.exit(2)
  }
  runCheck(args[1])
}
const printOnly = args[0] === '--print'
if (printOnly) args.shift()
if (args.length > 1 || args[0]?.startsWith('-')) {
  console.error('Usage: reknit [--print] [directory] | reknit check [directory]')
  process.exit(2)
}

const directory = resolve(args[0] || '.')
const files = {}
for (const name of filenames) {
  const path = resolve(directory, name)
  try {
    const info = await lstat(path)
    if (info.isFile() && info.size <= maxBytes) files[name] = await readFile(path, 'utf8')
  } catch (error) {
    if (error.code !== 'ENOENT') console.error('Could not read ' + name)
  }
}
const summary = manifestSummary(files)
const url = new URL(workspaceOrigin)
url.pathname = '/workspace'
url.hash = new URLSearchParams({inventory: JSON.stringify(summary)}).toString()
if (!summary.files.length) {
  console.error('No supported Python dependency files found in ' + directory)
  process.exit(2)
}
if (summary.rows.length > 1000 || url.href.length > 100000) {
  console.error('The dependency inventory is too large to open in the browser.')
  process.exit(2)
}

console.log(url.href)
console.error('Manifest inventory only. Use the scan command to check Python calls.')
if (!printOnly) {
  // Pass the URL as a single argument. No shell interprets inventory contents.
  const [app, ...options] = process.platform === 'win32'
    ? ['rundll32.exe', 'url.dll,FileProtocolHandler']
    : process.platform === 'darwin' ? ['open'] : ['xdg-open']
  const child = spawn(app, [...options, url.href], {stdio: 'ignore', detached: true})
  child.on('error', () => console.error('Could not open the browser. Use the URL above.'))
  child.unref()
}
