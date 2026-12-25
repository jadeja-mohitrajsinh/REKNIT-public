import React, { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import logo from '../logo.png'
import './style.css'
import { Workspace } from './workspace.jsx'
import '@fontsource-variable/inter/index.css'
import './dashboard.css'
import Review from './review.jsx'
import RuntimeLive from './runtime-live.jsx'

const api = (import.meta.env.VITE_API_URL || '').replace(/\/$/, '')
const layers = [['declared', 'Declared version range'], ['call', 'Call or import result'],
  ['dependency', 'Dependency resolution'], ['runtime', 'Runtime verification']]
const statuses = { Allowed: 'good', 'Signature accepts': 'good', 'Import present': 'good',
  'Recorded uv resolution': 'good', 'Indexed constraints pass': 'good', 'Smoke-tested': 'good',
  Conflict: 'bad', 'Signature rejects': 'bad', 'Import missing': 'bad', 'Smoke test failed': 'bad' }

async function request(path, body) {
  const response = await fetch(api + path, body ? {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body),
  } : undefined)
  const data = await response.json()
  if (!response.ok) throw Object.assign(new Error(data.error), { replay: data.replay })
  return data
}

function References({ items }) {
  return items.filter(item => item.url).map((item, index) =>
    <a className="reference" key={index} href={item.source_url || item.url}>
      {item.path || item.wheel}{item.line ? '#' + item.line : ''} ↗
    </a>)
}

function Finding({ value }) {
  return <>
    <strong className={'status ' + (statuses[value.status] || '')}>{value.status}</strong>
    <p>{value.detail}</p>
    {value.edges?.map(edge => <div className="edge" key={edge.from + edge.requirement}>
      <code>{edge.from}</code> <span>→</span> <code>{edge.requirement}</code>
      {value.status === 'Conflict' && <References items={[edge.evidence]}/>}
    </div>)}
    <References items={value.evidence}/>
  </>
}

function Findings({ findings }) {
  return <div className="findings">{layers.map(([key, label]) => <section className="finding" key={key}>
    <h3>{label}</h3><Finding value={findings[key]}/>
    {key === 'call' && findings.import && <div className="additional"><Finding value={findings.import}/></div>}
  </section>)}</div>
}

function Plan({ plan, candidate }) {
  const changes = plan.diff?.filter(row => row.kind === 'changed') || []
  return <section className="panel">
    <h2>{plan.strategy === 'keep' ? 'Single-package change' : 'Coordinated repair'}</h2>
    <p className="muted"><code>{candidate}</code></p>
    <Findings findings={plan.findings}/>
    {!!changes.length && <div className="diff"><h3>Observed version changes</h3>
      <table><thead><tr><th>Package</th><th>Before</th><th>Proposed</th></tr></thead>
        <tbody>{changes.map(row => <tr key={row.package}><td>{row.package}</td><td>{row.before}</td><td>{row.after}</td></tr>)}</tbody></table>
      <p className="muted">{plan.diff.filter(row => row.kind === 'unobserved').length} candidate packages were unobserved in the baseline.</p>
    </div>}
    {plan.resolved_requirements && <details><summary>Complete recorded requirements and resolver output</summary>
      <pre>{plan.uv_version + '\n' + plan.target.join(' / ') + '\n\n' +
        plan.uv_output + '\n\n' + plan.resolved_requirements}</pre></details>}
    {plan.strategy === 'keep' && plan.findings.dependency.status === 'Conflict' &&
      <details><summary>Recorded uv conflict output</summary><pre>{plan.uv_output}</pre></details>}
  </section>
}

function SharedReport() {
  const [report,setReport]=useState(null)
  const [error,setError]=useState('')
  useEffect(()=>{
    request('/v1'+location.pathname).then(setReport).catch(()=>setError('This shared report is unavailable or expired.'))
  },[])
  return <main className="frame">
    <div className="intro"><h1>{report?.title || 'Shared report'}</h1>
      <p>Saved evidence · <a href="/workspace">Start a live repository review</a></p></div>
    {error ? <p role="alert">{error}</p> : !report ? <p role="status">Loading report…</p> : <>
      <section className="panel">
        <h2>Environment findings</h2>
        {report.issue && <a href={report.issue}>Source incident ↗</a>}
        <p>{report.target.join(' · ')}</p>
        <div className="pins">{Object.entries(report.baseline).map(([name,version])=>
          <code key={name}>{name} {version}</code>)}</div>
        <Findings findings={report.findings}/>
      </section>
      {report.plans.map(plan=><Plan key={plan.strategy} plan={plan} candidate={report.candidate_id}/>)}
      <section className="panel"><h2>GitHub reply</h2>
        <textarea readOnly aria-label="GitHub issue reply" value={report.reply}/>
      </section>
    </>}
  </main>
}

const localReview = (location.pathname === '/workspace' || location.pathname === '/runtime') && !location.hash.includes('inventory=') &&
  document.querySelector('meta[name="reknit-local"]')?.content
if (localReview) {
  document.body.classList.add('local-review')
  document.title = 'Repository review · REKNIT'
}
createRoot(document.getElementById('root')).render(<>
  <header><div className="frame brand">
    <a className="brand-logo" href="/"><img src={logo} alt="REKNIT" fetchPriority="high"/></a>
    <span className="product-label">Python dependency review</span>
    <a className="guide" href="/project-report.md" download>Project report ↓</a>
  </div></header>
  {localReview ? (location.pathname === '/runtime' ? <RuntimeLive token={localReview}/> : <Review token={localReview}/>) : /^\/reports\/[^/]+$/.test(location.pathname) ? <SharedReport/> : <Workspace api={api}/>}
</>)
