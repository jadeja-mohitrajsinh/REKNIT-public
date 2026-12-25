#!/usr/bin/env node
import { spawn, spawnSync } from 'node:child_process'
import { lstat, readdir, readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { deflateSync } from 'node:zlib'
import { filenames, manifestSummary, maxBytes } from '../manifests.js'

const defaultWebUrl = 'https://reknit.amplify.app'
const maxUrlLength = 100000
const pythonCommands = new Set([
  'init', 'doctor', 'overview', 'index', 'symbol', 'callers', 'callees',
  'dependencies', 'impact', 'tests', 'retrieve', 'probes', 'compare-probes',
  'review', 'review-change', 'report',
])
const legacyCommands = new Set(['scan', 'discover', 'replay'])
const sensitiveKeys = ['password', 'secret', 'token', 'api_key', 'authorization', 'credential']
const rawArgs = process.argv.slice(2)

function hasCommand(bin, checkArgs = ['--version']) {
  const result = spawnSync(bin, checkArgs, {encoding: 'utf8', timeout: 5000})
  return !result.error && result.status === 0 ? (result.stdout || result.stderr || '').trim() : null
}

function normalizeWebUrl(input) {
  const raw = (input || process.env.REKNIT_WEB_URL || defaultWebUrl).trim()
  let parsed
  try {
    parsed = new URL(raw)
  } catch {
    throw new Error(`Unsupported web URL: ${raw}. Use an http(s) origin.`)
  }
  if (!['http:', 'https:'].includes(parsed.protocol)) {
    throw new Error(`Unsupported web URL protocol: ${parsed.protocol}. Use http(s).`)
  }
  if (parsed.username || parsed.password) {
    throw new Error('Web URL must not contain embedded credentials.')
  }
  if (parsed.protocol === 'http:' && !['127.0.0.1', 'localhost', '[::1]'].includes(parsed.hostname)) {
    throw new Error('Plain http web URLs are allowed only for localhost.')
  }
  return (parsed.origin + parsed.pathname).replace(/\/+$/, '')
}

function extractFlag(list, name) {
  const out = []
  let value
  for (let i = 0; i < list.length; i++) {
    const item = list[i]
    if (item === name) {
      if (i + 1 >= list.length) throw new Error(`Missing value for ${name}`)
      value = list[++i]
    } else if (item.startsWith(name + '=')) {
      value = item.slice(name.length + 1)
    } else {
      out.push(item)
    }
  }
  return {args: out, value}
}

function extractBoolFlag(list, name) {
  const out = list.filter(item => item !== name)
  return {args: out, present: out.length !== list.length}
}

function redactData(value, key = '') {
  const lower = String(key).toLowerCase()
  if (lower === 'environment' || sensitiveKeys.some(part => lower.includes(part))) {
    return '[REDACTED]'
  }
  if (Array.isArray(value)) return value.map(item => redactData(item, key))
  if (value && typeof value === 'object') {
    const result = {}
    for (const [k, v] of Object.entries(value)) result[k] = redactData(v, k)
    return result
  }
  return value
}

function canonicalize(value) {
  if (Array.isArray(value)) return value.map(canonicalize)
  if (value && typeof value === 'object') {
    const sorted = {}
    for (const key of Object.keys(value).sort()) sorted[key] = canonicalize(value[key])
    return sorted
  }
  return value
}

function toBase64Url(buffer) {
  return buffer.toString('base64').replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '')
}

function buildReportUrl(payload, {webUrl, command, version}) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new Error('Only JSON object reports can be opened in the web dashboard.')
  }
  const origin = normalizeWebUrl(webUrl)
  const envelope = payload.schema === 'reknit.report.v1' && payload.result && typeof payload.result === 'object'
    ? {...redactData(payload), ...(command && !payload.command ? {command} : {})}
    : {
        schema: 'reknit.report.v1',
        generated_at: new Date().toISOString(),
        package_version: version,
        ...(command ? {command} : {}),
        result: redactData(payload),
      }
  const raw = Buffer.from(JSON.stringify(canonicalize(envelope)), 'utf8')
  const compressed = deflateSync(raw, {level: 9})
  const b64Raw = toBase64Url(raw)
  const b64Zip = 'z:' + toBase64Url(compressed)
  const encoded = b64Zip.length < b64Raw.length ? b64Zip : b64Raw
  const url = `${origin}/workspace#${new URLSearchParams({report: encoded}).toString()}`
  if (url.length > maxUrlLength) {
    throw new Error('Report exceeds the browser URL handoff limit (100 KB compressed). Load the JSON file directly in /workspace.')
  }
  return url
}

function openBrowser(url) {
  // Pass the URL as a single argument. No shell interprets payload contents.
  const [app, ...options] = process.platform === 'win32'
    ? ['rundll32.exe', 'url.dll,FileProtocolHandler']
    : process.platform === 'darwin' ? ['open'] : ['xdg-open']
  const child = spawn(app, [...options, url], {stdio: 'ignore', detached: true})
  child.on('error', () => console.error('Could not open the browser. Use the URL above.'))
  child.unref()
}

async function resolveBundledWheel() {
  const pythonDir = fileURLToPath(new URL('../python', import.meta.url))
  const entries = await readdir(pythonDir)
  const preferred = entries.find(name => name === 'reknit-1.3.1-py3-none-any.whl')
  const fallback = entries.filter(name => /^reknit-.*\.whl$/.test(name)).sort().at(-1)
  const name = preferred || fallback
  if (!name) throw new Error('Missing bundled Python wheel. Reinstall the npm archive or run npm pack in packages/reknit.')
  return resolve(pythonDir, name)
}

const {version} = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8'))

function runCheck(dirArg) {
  const target = JSON.stringify(dirArg || '.')
  console.log('REKNIT ' + version + ' · environment check')
  console.log(hasCommand('uv') || 'Missing uv. Install it from https://docs.astral.sh/uv/')
  console.log(hasCommand('docker', ['version', '--format', 'Docker {{.Server.Version}}']) ||
    'Docker unavailable. Start Docker for replay and sandboxed tests.')
  console.log('Web dashboard: ' + normalizeWebUrl())
  console.log('No Python calls were checked. Run one of these commands with your project files.')
  console.log('npx reknit review-change --root ' + target + ' --base HEAD~1 --head HEAD --open')
  console.log('npx reknit scan ' + target + ' --venv .venv-old --compare-venv .venv-new --open')
  console.log('npx reknit discover ' + target + ' --venv .venv --max-changes 2 --time-limit 120 --open')
  console.log('npx reknit replay app.py --before before.txt --after after.txt --open')
  console.log('npx reknit open report.json')
  process.exit(0)
}

if (['--version', '-V'].includes(rawArgs[0])) {
  console.log(version)
  process.exit(0)
}

if (rawArgs[0] === '--help' || rawArgs[0] === '-h') {
  console.log('REKNIT ' + version)
  console.log('  reknit [--print] [--web-url URL] [directory]   Open a local manifest inventory in REKNIT')
  console.log('  reknit open FILE [--print] [--web-url URL]     Open a saved REKNIT JSON report in the web dashboard')
  console.log('  reknit check [directory]                       Check uv, Docker, and web dashboard config')
  console.log('  reknit scan|discover|replay ... [--open]       Run compatibility checks (add --open to view in browser)')
  console.log('  reknit review-change|review|index|retrieve|impact|doctor|overview|report ... [--open]')
  console.log('Use --help after a command for options. Set REKNIT_WEB_URL to target a self-hosted dashboard.')
  process.exit(0)
}

try {
  if (rawArgs[0] === 'check') {
    if (rawArgs.length > 2 || rawArgs[1]?.startsWith('-')) {
      console.error('Usage: reknit check [directory]')
      process.exit(2)
    }
    runCheck(rawArgs[1])
  }

  if (rawArgs[0] === 'open') {
    const rest1 = extractBoolFlag(rawArgs.slice(1), '--print')
    const rest2 = extractFlag(rest1.args, '--web-url')
    if (rest2.args.length !== 1 || rest2.args[0].startsWith('-')) {
      console.error('Usage: reknit open <report.json> [--print] [--web-url URL]')
      process.exit(2)
    }
    const raw = await readFile(resolve(rest2.args[0]), 'utf8')
    const payload = JSON.parse(raw)
    const url = buildReportUrl(payload, {webUrl: rest2.value, command: 'open', version})
    console.log(url)
    if (!rest1.present) openBrowser(url)
    process.exit(0)
  }

  if (pythonCommands.has(rawArgs[0])) {
    const wheel = await resolveBundledWheel()
    const result = spawnSync('uv', [
      'run', '--no-config', '--isolated', '--no-project', '--python', '3.12',
      '--with', wheel, 'python', '-I', '-m', 'reknit.cli', ...rawArgs,
    ], {stdio: 'inherit'})
    if (result.error) console.error('Could not start uv. See https://docs.astral.sh/uv/ · ' + result.error.message)
    process.exit(result.status ?? 2)
  }

  if (legacyCommands.has(rawArgs[0])) {
    const wheel = await resolveBundledWheel()
    const openParsed = extractBoolFlag(rawArgs.slice(1), '--open')
    const webParsed = extractFlag(openParsed.args, '--web-url')
    const forwardArgs = [rawArgs[0], ...webParsed.args]
    if (!openParsed.present) {
      const result = spawnSync('uv', [
        'run', '--no-config', '--isolated', '--no-project', '--python', '3.12',
        '--with', wheel, 'python', '-I', '-m', 'snippetcompat.cli', ...forwardArgs,
      ], {stdio: 'inherit'})
      if (result.error) console.error('Could not start uv. See https://docs.astral.sh/uv/ · ' + result.error.message)
      process.exit(result.status ?? 2)
    }
    const fmtParsed = extractFlag(forwardArgs.slice(1), '--format')
    const jsonArgs = [rawArgs[0], ...fmtParsed.args, '--format', 'json']
    const result = spawnSync('uv', [
      'run', '--no-config', '--isolated', '--no-project', '--python', '3.12',
      '--with', wheel, 'python', '-I', '-m', 'snippetcompat.cli', ...jsonArgs,
    ], {encoding: 'utf8', maxBuffer: 20 * 1024 * 1024})
    if (result.stderr) process.stderr.write(result.stderr)
    if (result.error) {
      console.error('Could not start uv. See https://docs.astral.sh/uv/ · ' + result.error.message)
      process.exit(2)
    }
    if (result.stdout) process.stdout.write(result.stdout)
    const trimmed = (result.stdout || '').trim()
    if (trimmed.startsWith('{')) {
      const url = buildReportUrl(JSON.parse(trimmed), {webUrl: webParsed.value, command: rawArgs[0], version})
      console.error('Web dashboard: ' + url)
      openBrowser(url)
    }
    process.exit(result.status ?? 2)
  }

  const webParsed = extractFlag(rawArgs, '--web-url')
  const printParsed = extractBoolFlag(webParsed.args, '--print')
  const args = printParsed.args
  if (args.length > 1 || args[0]?.startsWith('-')) {
    console.error('Usage: reknit [--print] [--web-url URL] [directory] | reknit open FILE | reknit check [directory]')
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
  const origin = normalizeWebUrl(webParsed.value)
  const url = new URL(origin)
  url.pathname = (url.pathname.replace(/\/+$/, '') || '') + '/workspace'
  url.hash = new URLSearchParams({inventory: JSON.stringify(summary)}).toString()
  if (!summary.files.length) {
    console.error('No supported Python dependency files found in ' + directory)
    process.exit(2)
  }
  if (summary.rows.length > 1000 || url.href.length > maxUrlLength) {
    console.error('The dependency inventory is too large to open in the browser.')
    process.exit(2)
  }

  console.log(url.href)
  console.error('Manifest inventory only. Use scan, discover, replay, or review-change to check Python code.')
  if (!printParsed.present) openBrowser(url.href)
} catch (error) {
  console.error(error?.message || String(error))
  process.exit(2)
}
