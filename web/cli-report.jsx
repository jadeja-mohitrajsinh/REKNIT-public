import React from 'react'
import { Download, FileJson2, X } from 'lucide-react'

const MAX_ENCODED_LENGTH = 100000
const MAX_DECODED_BYTES = 5 * 1024 * 1024

function fromBase64Url(input) {
  if (!/^[A-Za-z0-9_-]+$/.test(input)) throw new Error('Invalid encoded report payload.')
  const padded = input.replaceAll('-', '+').replaceAll('_', '/') + '='.repeat((4 - (input.length % 4)) % 4)
  const binary = atob(padded)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i)
  return bytes
}

async function inflateDeflateLimited(bytes) {
  if (typeof DecompressionStream === 'undefined') {
    throw new Error('This browser cannot decode compressed CLI reports. Upload the .json file instead.')
  }
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate'))
  const reader = stream.getReader()
  const chunks = []
  let total = 0
  while (true) {
    const {done, value} = await reader.read()
    if (done) break
    total += value.byteLength
    if (total > MAX_DECODED_BYTES) {
      await reader.cancel()
      throw new Error('Decoded report exceeds the 5 MiB viewer limit.')
    }
    chunks.push(value)
  }
  const merged = new Uint8Array(total)
  let offset = 0
  for (const chunk of chunks) {
    merged.set(chunk, offset)
    offset += chunk.byteLength
  }
  return merged
}

export function normalizeCliReport(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('Report must contain a JSON object.')
  }
  if (raw.schema === 'reknit.report.v1' && raw.result && typeof raw.result === 'object' && !Array.isArray(raw.result)) {
    return raw
  }
  return {
    schema: 'reknit.report.v1',
    generated_at: typeof raw.generated_at === 'string' ? raw.generated_at : null,
    package_version: typeof raw.package_version === 'string' ? raw.package_version : null,
    command: typeof raw.command === 'string' ? raw.command : null,
    result: raw,
  }
}

export async function decodeReportFragment(fragment) {
  if (!fragment || fragment.length > MAX_ENCODED_LENGTH) {
    throw new Error('CLI report link is empty or exceeds the 100 KB URL limit.')
  }
  const bytes = fragment.startsWith('z:')
    ? await inflateDeflateLimited(fromBase64Url(fragment.slice(2)))
    : fromBase64Url(fragment)
  if (bytes.byteLength > MAX_DECODED_BYTES) {
    throw new Error('Decoded report exceeds the 5 MiB viewer limit.')
  }
  return normalizeCliReport(JSON.parse(new TextDecoder().decode(bytes)))
}

function detectKind(result) {
  if (result.static_review && Array.isArray(result.environments) && Array.isArray(result.operations)) return 'runtime'
  if (Array.isArray(result.checks) && result.coverage) return 'scan'
  if (typeof result.verification === 'string' && (Array.isArray(result.attempts) || Array.isArray(result.plans))) return 'discover'
  if (typeof result.status === 'string' && (result.before || result.after || result.diff)) return 'replay'
  return 'generic'
}

const kindLabels = {
  runtime: 'Runtime review',
  scan: 'Call scan',
  discover: 'Repair discovery',
  replay: 'Docker replay',
  generic: 'CLI report',
}

function downloadJson(envelope) {
  const blob = new Blob([JSON.stringify(envelope, null, 2) + '\n'], {type: 'application/json'})
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = 'reknit-cli-report.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function RuntimeBody({result}) {
  const deps = result.static_review?.changed_dependencies || []
  const candidates = result.probe_selection?.candidates || []
  return <>
    <div className="metrics cli-metrics">
      <div>Status<strong>{result.status || '—'}</strong></div>
      <div>Backend<strong>{result.backend || '—'}</strong></div>
      <div>Changed deps<strong>{deps.length}</strong></div>
      <div>Operations<strong>{result.operations?.length ?? 0}</strong></div>
    </div>
    <p className="muted">Revisions <code>{result.base || '—'}</code> → <code>{result.head || '—'}</code></p>
    {!!result.warnings?.length && result.warnings.map((w, i) => <p className="muted" key={i}>{w}</p>)}
    {!!result.environments?.length && <div className="cli-block">
      <h3>Environments</h3>
      <div className="table-scroll"><table><thead><tr><th>Role</th><th>Status</th><th>Manager</th><th>Isolation</th></tr></thead>
        <tbody>{result.environments.map((env, i) => <tr key={i}>
          <td>{i ? 'PR' : 'Base'}</td><td>{env.status || '—'}</td><td>{env.package_manager || '—'}</td><td>{env.isolation || '—'}</td>
        </tr>)}</tbody></table></div>
    </div>}
    {!!deps.length && <div className="cli-block">
      <h3>Changed dependencies</h3>
      <div className="table-scroll"><table><thead><tr><th>Package</th><th>Base</th><th>PR</th><th>Manifest</th></tr></thead>
        <tbody>{deps.map((dep, i) => <tr key={dep.name || i}>
          <td><code>{dep.name}</code></td><td>{dep.base || '—'}</td><td>{dep.head || '—'}</td><td>{dep.manifest || '—'}</td>
        </tr>)}</tbody></table></div>
    </div>}
    {!!candidates.length && <details className="cli-block" open><summary>{candidates.length} selected runtime probes</summary>
      <div className="table-scroll"><table><thead><tr><th>Probe</th><th>Target</th><th>Relationship</th><th>Confidence</th></tr></thead>
        <tbody>{candidates.map((c, i) => <tr key={c.probe_id || i}>
          <td><code>{c.probe_id}</code></td><td>{c.target_operation || '—'}</td><td>{c.relationship || '—'}</td><td>{c.confidence || '—'}</td>
        </tr>)}</tbody></table></div>
    </details>}
    {!!result.operations?.length && <div className="cli-block">
      <h3>Base / PR comparisons</h3>
      {result.operations.map((op, i) => <details key={op.probe?.probe_id || i} open>
        <summary><code>{op.probe?.probe_id || `op-${i + 1}`}</code> · {op.correlation?.status || op.status || '—'}</summary>
        <p className="muted">{op.correlation?.reason || op.error || 'Recorded comparison.'}</p>
      </details>)}
    </div>}
  </>
}

function ScanBody({result}) {
  const calls = result.coverage?.dependency_calls
  return <>
    <div className="metrics cli-metrics">
      <div>Files scanned<strong>{result.files ?? '—'}</strong></div>
      <div>Calls checked<strong>{calls ? `${calls.checked} / ${calls.found}` : '—'}</strong></div>
      <div>Issues<strong>{result.summary?.issues ?? result.checks?.length ?? 0}</strong></div>
      <div>Exit code<strong>{result.exit_code ?? '—'}</strong></div>
    </div>
    {!!result.checks?.length && <div className="cli-block">
      <h3>Checks</h3>
      <div className="table-scroll"><table><thead><tr><th>Location</th><th>Symbol</th><th>Status</th><th>Detail</th></tr></thead>
        <tbody>{result.checks.slice(0, 100).map((check, i) => <tr key={i}>
          <td><code>{check.file || '—'}{check.line ? ':' + check.line : ''}</code></td>
          <td>{check.symbol || check.call || '—'}</td>
          <td>{check.status || check.candidate?.status || check.baseline?.status || '—'}</td>
          <td>{check.detail || check.candidate?.detail || check.reason || '—'}</td>
        </tr>)}</tbody></table></div>
    </div>}
  </>
}

function DiscoverBody({result}) {
  const attempts = result.attempts || result.plans || []
  return <>
    <div className="metrics cli-metrics">
      <div>Status<strong>{result.status || '—'}</strong></div>
      <div>Verification<strong>{result.verification || '—'}</strong></div>
      <div>Attempts<strong>{attempts.length}</strong></div>
      <div>Exit code<strong>{result.exit_code ?? '—'}</strong></div>
    </div>
    {result.reason && <p className="muted">{result.reason}</p>}
    {!!attempts.length && <div className="cli-block">
      <h3>Candidate attempts</h3>
      <div className="table-scroll"><table><thead><tr><th>Candidate</th><th>Status</th><th>Detail</th></tr></thead>
        <tbody>{attempts.slice(0, 50).map((item, i) => <tr key={i}>
          <td><code>{item.candidate || item.id || (Array.isArray(item.changes) ? item.changes.map(c => `${c.name}==${c.after}`).join(', ') : `attempt-${i + 1}`)}</code></td>
          <td>{item.status || item.verdict || '—'}</td>
          <td>{item.detail || item.reason || item.error || '—'}</td>
        </tr>)}</tbody></table></div>
    </div>}
  </>
}

function ReplayBody({result}) {
  const diffEntries = Object.entries(result.diff || {})
  return <>
    <div className="metrics cli-metrics">
      <div>Status<strong>{result.status || '—'}</strong></div>
      <div>Changed deps<strong>{diffEntries.length}</strong></div>
      <div>Before<strong>{result.before?.exception ? 'Failed' : result.before ? 'Pass' : '—'}</strong></div>
      <div>After<strong>{result.after?.exception ? 'Failed' : result.after ? 'Pass' : '—'}</strong></div>
    </div>
    {result.reason && <p className="muted">{result.reason}</p>}
    {!!diffEntries.length && <div className="cli-block">
      <h3>Dependency changes</h3>
      <div className="table-scroll"><table><thead><tr><th>Package</th><th>Before</th><th>After</th></tr></thead>
        <tbody>{diffEntries.map(([name, pair]) => <tr key={name}>
          <td><code>{name}</code></td>
          <td>{Array.isArray(pair) ? pair[0] : String(pair)}</td>
          <td>{Array.isArray(pair) ? pair[1] : '—'}</td>
        </tr>)}</tbody></table></div>
    </div>}
    {['before', 'after'].map(phase => result[phase]?.exception && <details className="cli-block" key={phase} open>
      <summary>{phase === 'before' ? 'Before' : 'After'} exception</summary>
      <pre>{result[phase].exception}{'\n'}{(result[phase].stack || []).map(f => `  ${f.file}:${f.line}`).join('\n')}</pre>
    </details>)}
  </>
}

function GenericBody({result}) {
  const entries = Object.entries(result).filter(([, value]) => value === null || ['string', 'number', 'boolean'].includes(typeof value)).slice(0, 8)
  if (!entries.length) return null
  return <div className="metrics cli-metrics">
    {entries.map(([key, value]) => <div key={key}>{key}<strong>{value === null ? '—' : String(value)}</strong></div>)}
  </div>
}

export default function CliReportView({envelope, onClear}) {
  const result = envelope.result || {}
  const kind = detectKind(result)
  return <section className="panel cli-report" aria-label="Imported CLI report">
    <div className="panel-heading cli-heading">
      <div>
        <span className="cli-badge"><FileJson2 size={14}/>{kindLabels[kind]}</span>
        <h2>{envelope.command ? `reknit ${envelope.command}` : 'Imported CLI report'}</h2>
        <p className="muted">
          {envelope.schema}
          {envelope.package_version ? ` · v${envelope.package_version}` : ''}
          {envelope.generated_at ? ` · ${envelope.generated_at}` : ''}
          {' · Decoded locally in this browser'}
        </p>
      </div>
      <div className="cli-actions">
        <button type="button" onClick={() => downloadJson(envelope)}><Download size={15}/>Download JSON</button>
        <button type="button" onClick={onClear} aria-label="Close imported report"><X size={15}/>Close</button>
      </div>
    </div>
    {kind === 'runtime' && <RuntimeBody result={result}/>}
    {kind === 'scan' && <ScanBody result={result}/>}
    {kind === 'discover' && <DiscoverBody result={result}/>}
    {kind === 'replay' && <ReplayBody result={result}/>}
    {kind === 'generic' && <GenericBody result={result}/>}
    <details className="cli-block" open={kind === 'generic'}><summary>Raw traceable JSON</summary>
      <pre>{JSON.stringify(envelope, null, 2)}</pre>
    </details>
  </section>
}
