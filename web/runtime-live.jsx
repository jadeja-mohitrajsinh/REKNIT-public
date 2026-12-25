import React, {useState} from 'react'
import './review.css'

function RuntimeSection({title, children}) {
  return <section className="review-card"><h2>{title}</h2>{children}</section>
}

function RuntimeReport({report}) {
  const staticReview = report.static_review || {}
  const dependencies = staticReview.changed_dependencies || []
  const candidates = report.probe_selection?.candidates || []
  return <div className="runtime-report">
    <div className="results-grid">
      <RuntimeSection title="Workflow status">
        <p><strong>{report.status}</strong> · backend <code>{report.backend}</code> · {report.base} → {report.head}</p>
        {report.warnings?.map((item, index) => <p className="caution" key={index}>{item}</p>)}
      </RuntimeSection>
      <RuntimeSection title="Environment fingerprints">
        {report.environments?.map((item, index) => <div className="test-row" key={index}>
          <code>{index ? 'PR' : 'BASE'}</code><span>{item.status} · {item.package_manager || 'unknown'} · {item.isolation}</span>
          {item.error && <small>{item.error}</small>}
        </div>)}
      </RuntimeSection>
    </div>
    <RuntimeSection title="Dependency changes and MAP impact">
      {!dependencies.length && <p className="caution">No changed dependencies were found in the selected revisions.</p>}
      {!!dependencies.length && <div className="table-scroll"><table><thead><tr><th>Package</th><th>Base</th><th>PR</th><th>Manifest</th></tr></thead><tbody>
        {dependencies.map(item => <tr key={item.name}><td><code>{item.name}</code></td><td>{item.base || '—'}</td><td>{item.head || '—'}</td><td>{item.manifest}</td></tr>)}
      </tbody></table></div>}
      {!!candidates.length && <details open><summary>{candidates.length} selected runtime probes</summary>
        {candidates.map(item => <div className="test-row" key={item.probe_id}><code>{item.probe_id}</code><span>{item.target_operation} · {item.relationship} · {item.confidence}</span><small>{item.source_files.join(', ') || 'No source file attached'}</small></div>)}
      </details>}
    </RuntimeSection>
    <RuntimeSection title="Base / PR comparison">
      {!report.operations?.length && <p className="caution">No operations executed. Provisioning failure and static-only results are not application verdicts.</p>}
      {report.operations?.map(item => <details key={item.probe.probe_id} open>
        <summary><code>{item.probe.probe_id}</code> · {item.correlation?.status || item.status}</summary>
        <p>{item.correlation?.reason || item.error}</p>
        <div className="test-row"><span>Base</span><code>{item.base?.execution?.observation?.status || 'not run'}</code></div>
        <div className="test-row"><span>PR</span><code>{item.pr?.execution?.observation?.status || 'not run'}</code></div>
        {item.repair && <div className="test-row"><span>Repair</span><code>{item.repair.status}</code></div>}
      </details>)}
    </RuntimeSection>
    <RuntimeSection title="Repair verification">
      {!report.repairs?.length && <p className="caution">No bounded repair attempt was produced. A repair requires a reproduced, correlated PR failure.</p>}
      {report.repairs?.map(item => <details key={item.candidate?.candidate_id || item.probe_id} open>
        <summary><code>{item.candidate?.candidate_id || item.probe_id}</code> · {item.status}</summary>
        <p>{item.error || item.candidate?.description}</p>
        {item.evidence?.map((e, index) => <div className="test-row" key={index}><code>{e.path}</code><span>{e.operation} · source hashes retained</span></div>)}
        {item.regression_checks?.map((check, index) => <div className="test-row" key={index}><code>{check.command}</code><span>{check.execution?.observation?.status}</span></div>)}
      </details>)}
    </RuntimeSection>
    <details className="review-card"><summary>Raw traceable JSON</summary><pre>{JSON.stringify(report, null, 2)}</pre></details>
  </div>
}

export default function RuntimeLive({token}) {
  const [base, setBase] = useState('HEAD~1')
  const [head, setHead] = useState('HEAD')
  const [backend, setBackend] = useState('docker')
  const [execute, setExecute] = useState(true)
  const [repair, setRepair] = useState(true)
  const [check, setCheck] = useState('python -m unittest discover -s tests')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [report, setReport] = useState(null)
  async function run() {
    setBusy(true); setError(''); setReport(null)
    try {
      const response = await fetch('/v1/runtime/review', {method:'POST', cache:'no-store',
        headers:{'X-Reknit-Local':token, 'Content-Type':'application/json', 'Origin':location.origin},
        body:JSON.stringify({base, head, backend, execute, verify_repairs:repair, checks:check ? [check] : []})})
      const data = await response.json()
      if (!response.ok) throw new Error(data.error || 'Runtime review unavailable.')
      setReport(data)
    } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  return <main className="frame repo-review">
    <div className="intro-review"><div className="eyebrow">RUNTIME EVIDENCE</div><h1>Verified dependency repair</h1>
      <p>Run the real base/PR workflow, retain provenance, and verify bounded repair candidates. A blocked environment is shown as blocked.</p></div>
    <section className="review-card settings"><div className="pickers">
      <label>Base revision<input value={base} disabled={busy} onChange={e=>setBase(e.target.value)} /></label>
      <label>PR revision<input value={head} disabled={busy} onChange={e=>setHead(e.target.value)} /></label>
      <label>Backend<select value={backend} disabled={busy} onChange={e=>setBackend(e.target.value)}><option>docker</option><option>local</option><option>remote</option></select></label>
    </div><label className="text-field">Regression check<input value={check} disabled={busy} onChange={e=>setCheck(e.target.value)} /></label>
      <label className="trust"><input type="checkbox" checked={execute} disabled={busy} onChange={e=>setExecute(e.target.checked)}/><span>Execute isolated runtime probes</span></label>
      <label className="trust"><input type="checkbox" checked={repair} disabled={busy} onChange={e=>setRepair(e.target.checked)}/><span>Verify bounded repair candidates after a reproduced regression</span></label>
      <button className="run-review" disabled={busy || !base || !head} onClick={run}>{busy ? 'Running runtime evidence…' : 'Run runtime verification'}</button>
      {error && <p role="alert">{error}</p>}
    </section>
    {report && <RuntimeReport report={report}/>} 
  </main>
}
