import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { inflateSync } from 'node:zlib'

const bin = fileURLToPath(new URL('../bin/reknit.js', import.meta.url))

function decodeReportUrl(url) {
  const parsed = new URL(url)
  const encoded = new URLSearchParams(parsed.hash.slice(1)).get('report')
  assert.ok(encoded, 'Expected #report= fragment')
  const raw = encoded.startsWith('z:')
    ? inflateSync(Buffer.from(encoded.slice(2).replaceAll('-', '+').replaceAll('_', '/'), 'base64'))
    : Buffer.from(encoded.replaceAll('-', '+').replaceAll('_', '/'), 'base64')
  return JSON.parse(raw.toString('utf8'))
}

test('npm cli reports v0.3.0', () => {
  const res = spawnSync(process.execPath, [bin, '--version'], {encoding: 'utf8'})
  assert.equal(res.status, 0)
  assert.equal(res.stdout.trim(), '0.3.0')
})

test('npm cli open encodes redacted reknit.report.v1 URL without Python', () => {
  const dir = mkdtempSync(join(tmpdir(), 'reknit-npm-'))
  try {
    const file = join(dir, 'report.json')
    writeFileSync(file, JSON.stringify({
      version: 1,
      status: 'STATIC_ONLY',
      api_token: 'must-redact',
      environment: {KEY: 'hidden'},
      environments: [{status: 'READY', package_manager: 'uv', isolation: 'docker'}],
    }))
    const res = spawnSync(process.execPath, [bin, 'open', file, '--print', '--web-url', 'http://127.0.0.1:4173'], {encoding: 'utf8'})
    assert.equal(res.status, 0, res.stderr)
    const url = res.stdout.trim()
    assert.ok(url.startsWith('http://127.0.0.1:4173/workspace#report='))
    const envelope = decodeReportUrl(url)
    assert.equal(envelope.schema, 'reknit.report.v1')
    assert.equal(envelope.result.api_token, '[REDACTED]')
    assert.equal(envelope.result.environment, '[REDACTED]')
    assert.equal(envelope.result.environments[0].isolation, 'docker')
  } finally {
    rmSync(dir, {recursive: true, force: true})
  }
})

test('npm cli rejects insecure non-local http web URLs', () => {
  const dir = mkdtempSync(join(tmpdir(), 'reknit-npm-'))
  try {
    const file = join(dir, 'report.json')
    writeFileSync(file, JSON.stringify({version: 1}))
    const res = spawnSync(process.execPath, [bin, 'open', file, '--print', '--web-url', 'http://evil.example'], {encoding: 'utf8'})
    assert.equal(res.status, 2)
  } finally {
    rmSync(dir, {recursive: true, force: true})
  }
})

test('npm cli delegates v1.3.1 doctor command to bundled wheel', () => {
  const dir = mkdtempSync(join(tmpdir(), 'reknit-npm-doc-'))
  try {
    const res = spawnSync(process.execPath, [bin, 'doctor', '--root', dir, '--format', 'json'], {encoding: 'utf8', timeout: 60000})
    assert.equal(res.status, 0, res.stderr)
    const payload = JSON.parse(res.stdout)
    assert.equal(payload.version, 1)
    assert.equal(payload.package_version, '1.3.1')
  } finally {
    rmSync(dir, {recursive: true, force: true})
  }
})
