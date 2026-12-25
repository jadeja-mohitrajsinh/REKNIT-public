import React, { useEffect, useState } from 'react'
import './review.css'

async function request(token, path, data) {
  const response = await fetch('/v1/local/' + path, {
    method: data ? 'POST' : 'GET', cache: 'no-store',
    headers: {'X-Reknit-Local': token, 'Content-Type': 'application/json'},
    body: data ? JSON.stringify(data) : undefined,
  })
  if (response.status === 403) throw new Error('Local session expired. Refresh this tab.')
  const result = await response.json()
  if (!response.ok) throw new Error(result.error || 'Local review unavailable.')
  return result
}

function Commit({revision}) {
  return <a className="revision" href={'https://github.com/' + revision.full_name + '/tree/' + revision.sha}
    target="_blank" rel="noreferrer">{revision.default_branch} · {revision.sha.slice(0, 9)} ↗</a>
}

function Issue({item, revision}) {
  const result = item.baseline
  const file = [revision.folder, item.file].filter(Boolean).join('/').split('/').map(encodeURIComponent).join('/')
  const link = 'https://github.com/' + revision.full_name + '/blob/' + revision.sha + '/' + file
  return <article className="issue">
    <div className="spread"><h3>{item.symbol}</h3>
      <span className={'pill ' + (result.status === 'Unknown' ? 'amber' : 'red')}>{result.status}</span></div>
    <p>{result.detail}</p>
    <a className="line-link" href={link + (item.line ? '#L' + item.line : '')}
      target="_blank" rel="noreferrer">{item.file}{item.line && ':' + item.line} ↗</a>
    {item.source && <pre className="code-line"><span>{item.line}</span><code>{item.source.trimStart()}</code></pre>}
    {result.keyword_lines && Object.entries(result.keyword_lines).map(([name, number]) =>
      <a className="line-link" key={name} href={link + '#L' + number}
        target="_blank" rel="noreferrer">{name}= on line {number} ↗</a>)}
    {!!result.evidence?.length && <div className="chain">
      <h4>{result.status==='Unknown' ? 'Available evidence' : 'Dependency chain'}</h4>
      <ol>
        <li><b>{item.symbol}</b><code>{item.file}:{item.line}</code></li>
        {result.evidence.map((ref,i)=><li key={i}><b>{ref.package} {ref.version}</b>
          <code>{ref.path}{ref.line && ':'+ref.line}</code></li>)}
      </ol>
    </div>}
  </article>
}

function Coverage({counts}) {
  if (!counts) return null
  const deps = counts.dependency_calls
  const origins = counts.origins
  return <section className="scan-coverage" aria-label="Static scan coverage">
    {deps && <div className="dep-count">
      <b>{deps.checked} / {deps.found} dependency calls checked</b>
      <span>{deps.unknown} unknown · {deps.outside_scope} outside scope</span>
    </div>}
    <div><b>{counts.imports.checked} / {counts.imports.found} imports checked</b>
      <span>{counts.imports.unknown} unknown · {counts.imports.outside_scope} outside scope</span>
    </div>
    <details><summary>{counts.calls.checked} / {counts.calls.found} calls checked across all code</summary>
      {origins && <p>{origins.dependency} attributed to dependencies · {origins.local} local · {origins.stdlib} standard library · {origins.builtin} built-in · {origins.unresolved} unresolved</p>}
      <p>Dependency calls include receivers traced to a package. Unresolved receivers stay separate.
        Each imported name counts once per occurrence. A static verdict can be a failure.</p>
    </details>
    {counts.unparsed_files > 0 && <strong>Excluded {counts.unparsed_files} unparsed file(s).</strong>}
  </section>
}

function Plan({best, report, job}) {
  const [copied, setCopied] = useState('')
  const tested = best.runtime.status === 'passed'
  const reproduced = report.runtime.status === 'failed'
  const verified = report.verification === 'Verified by tests'
  const edits = best.diff.map(row => best.proposed_edits.find(edit =>
    edit.before.split(/[=\[]/)[0].toLowerCase().replace(/[-_.]+/g, '-') === row.package) ||
    {before: row.package + '==' + row.before, after: row.package + '==' + row.after, indirect: true})
  const diff = edits.map(e => '- ' + e.before + '\n+ ' + e.after).join('\n')
  async function copy() {
    try {
      await navigator.clipboard.writeText(diff)
      setCopied('Diff copied')
    } catch { setCopied('Select the diff above to copy') }
  }
  return <section className="review-card plan">
    <div className="spread">
      <span className={'pill ' + (verified ? 'green' : 'amber')}>{verified && report.verification_scope ? 'Verified by import checks' : report.verification || 'Not checked'}</span>
      <span className="dim">{report.attempts.length} trials</span>
    </div>
    <h2>{verified ? 'Smallest verified repair' : 'Candidate repair'}</h2>
    {report.verification_scope && <p className="caution">{report.verification_scope}. Repository tests were not run.</p>}
    {!!best.unchanged_unknowns && <p className="caution">{best.unchanged_unknowns} checks were unknown before and after this change. Full project compatibility remains unverified.</p>}
    <p>{edits.length} {edits.length === 1 ? 'change' : 'changes'} · {Object.keys(report.baseline).length - edits.length} other versions unchanged</p>
    <div className="diff-box">
      <div className="spread"><code>{edits.some(e => e.indirect) ? 'Package versions' :
        report.manifest === 'pyproject.toml' ? 'pyproject.toml · project.dependencies' : 'requirements.txt'}</code>
        <button type="button" className="text-button" onClick={copy}>{copied || 'Copy diff'}</button></div>
      {edits.map(edit => <div key={edit.before}>
        <code className="minus">− {edit.before}</code><code className="plus">+ {edit.after}</code>
      </div>)}
    </div>
    <ul className="checklist">
      <li>{best.scan.cleared} findings cleared · {best.scan.introduced} introduced</li>
      <li>Resolved with uv · dependency check passed</li>
      {job.keep && <li>Kept {job.keep} {report.baseline[job.keep]}</li>}
      {tested && <li>{best.runtime.tests.length} of {best.runtime.tests.length} tests passed</li>}
    </ul>
    {!tested && <p className="caution">{report.runtime.reason ||
      'Tests were off. Run the suite only if you trust this commit and its dependencies.'}</p>}
    {tested && !reproduced && <p className="caution">The original tests passed too. They did not reproduce the issue.</p>}
    {tested && <details><summary>Test evidence</summary>
      {best.runtime.tests.map(test => <div className="test-row" key={test}><code>{test}</code>
        <span>{report.runtime.failures.includes(test) ? 'Failed → passed' : 'Passed in both'}</span></div>)}
    </details>}
    <p className="note">{verified && 'Verification covers only the tests shown. '}
      Ranked among the trials shown by package count, release distance and then downgrades. No changes applied.</p>
  </section>
}

function Trials({report}) {
  const trials = report.attempts.filter(a => a.status)
  if (!trials.length) return null
  return <section className="review-card history"><div className="spread"><h2>Repair trials</h2>
    <span className="dim">{trials.length} evaluated</span></div>
    <div className="table-scroll"><table><thead><tr>
      <th>Proposed versions</th><th>Cleared</th><th>Tests passed</th><th>Result</th>
    </tr></thead><tbody>
      {trials.map((trial, i) => {
        const win = i === report.recommendation
        const runtime = trial.runtime
        return <tr key={i} className={win ? 'win' : ''}>
          <td>{Object.entries(trial.updates).map(([name, v]) => <code key={name}>{name}=={v}</code>)}
            {(trial.reason || trial.status === 'conflict') && <details><summary>Details</summary>
              <p>{trial.reason || trial.resolution.detail}</p></details>}</td>
          <td>{trial.scan ? trial.scan.cleared + ' / ' + report.failures.length : '—'}</td>
          <td>{runtime.tests ? (runtime.tests.length - runtime.failures.length) + ' / ' + runtime.tests.length : 'Not run'}</td>
          <td><span className={'pill ' + (win ? (report.verification === 'Verified by tests' ? 'green' : 'amber') : 'neutral')}>
            {win ? report.verification : trial.status}</span></td>
        </tr>
      })}
    </tbody></table></div>
  </section>
}

export function Results({job}) {
  const report = job.report
  const best = report?.recommendation != null && report.attempts[report.recommendation]
  const busy = job.state === 'running'
  return <>
    {busy && <div className="progress" role="status"><i/>{job.stage}</div>}
    {job.state === 'error' && <p role="alert"><strong>Review incomplete. </strong>{job.error}</p>}
    {report && <>
      <div className="results-grid">
        <section className="review-card findings-card">
          <div className="spread"><h2>Code findings</h2>
            <span className="dim">{report.files} Python {report.files === 1 ? 'file' : 'files'} · {report.summary.issues} issues</span></div>
          <Coverage counts={report.coverage}/>
          {report.failures.map((item, i) => <Issue key={i} item={item} revision={job.revision}/>)}
          {!report.failures.length && <p className="caution">{report.summary.matched
            ? 'No failure found in checked code. Unchecked calls and imports remain unverified.'
            : 'No conclusive checks. Project compatibility is unknown.'}</p>}
          {!!report.unknowns?.length && <details><summary>{report.unknowns.length} inconclusive checks</summary>
            {report.unknowns.map((item, i) => <Issue key={i} item={item} revision={job.revision}/>)}
          </details>}
        </section>
        <div>
          {best ? <Plan report={report} job={job} best={best}/> : <section className="review-card">
            {!busy && <span className="pill neutral">Repair verification · Not checked</span>}
            <h2>{busy ? 'Checking repair options' : report.failures.length ? 'No verified repair' :
              report.exit_code === 3 ? 'Insufficient evidence' : 'No repair suggested'}</h2>
            <p>{busy ? 'Comparing versions in temporary environments. Each candidate must clear every finding.' :
              report.status === 'Insufficient evidence' ? 'Some calls or imports could not be checked. Review the coverage before deciding.' :
              report.status || 'Review stopped.'}</p>
            {report.runtime.reason && <p className="caution">{report.runtime.reason}</p>}
            {Object.entries(report.blocked).map(([name, reason]) => <p key={name}>{name} · {reason}</p>)}
          </section>}
        </div>
      </div>
      <Trials report={report}/>
      <div className="footnote">{report.target} · {report.uv} · {Object.keys(report.baseline).length} baseline packages ·
        {' '}<Commit revision={job.revision}/></div>
    </>}
  </>
}

export default function Review({token}) {
  const [account, setAccount] = useState(null)
  const [selected, setSelected] = useState('')
  const [revision, setRevision] = useState(null)
  const [keep, setKeep] = useState('')
  const [test, setTest] = useState(false)
  const [job, setJob] = useState(null)
  const [busy, setBusy] = useState('Connecting to GitHub…')
  const [error, setError] = useState('')
  const locked = !!busy || job?.state === 'running'

  async function connect() {
    setError('')
    setBusy('Connecting to GitHub…')
    try {
      const info = await request(token, 'repos')
      setAccount(info)
      if (info.last) {
        const last = await request(token, 'reviews/' + info.last)
        setSelected(String(last.revision.id))
        setRevision(last.revision)
        setKeep(last.keep)
        setJob(last)
      }
    } catch (e) { setError(e.message) }
    finally { setBusy('') }
  }

  useEffect(() => { connect() }, [])
  useEffect(() => {
    if (job?.state !== 'running') return
    let stopped = false, timer
    async function poll() {
      try {
        const next = await request(token, 'reviews/' + job.id)
        if (stopped) return
        setJob(next)
        if (next.state === 'running') timer = setTimeout(poll, 1300)
      } catch (e) {
        if (!stopped) {
          setJob(null)
          setError(e.message + ' Refresh to reconnect.')
        }
      }
    }
    poll()
    return () => { stopped = true; clearTimeout(timer) }
  }, [job?.id, job?.state])

  async function choose(id) {
    setSelected(id)
    setRevision(null)
    setKeep('')
    setTest(false)
    setJob(null)
    setError('')
    if (!id) return
    setBusy('Reading the default branch…')
    try { setRevision(await request(token, 'repos/' + id)) }
    catch (e) { setError(e.message) }
    finally { setBusy('') }
  }

  async function review() {
    setError('')
    setJob(null)
    setBusy('Starting local review…')
    try {
      const {id} = await request(token, 'reviews', {id: revision.id, sha: revision.sha, keep, test})
      setTest(false)
      setJob({id, stage: 'Starting local review', state: 'running'})
    } catch (e) { setError(e.message) }
    finally { setBusy('') }
  }

  return <main className="frame repo-review">
    <div className="intro-review">
      <div className="eyebrow">LOCAL WORKSPACE</div>
      <h1>Repository review</h1>
      <p>Find broken Python calls and imports, then compare repairs against the same commit.</p>
    </div>
    <section className="review-card settings">
      <div className="spread"><h2>GitHub repository</h2>
        {account && <span className="account"><i/>{account.login} · GitHub CLI</span>}</div>
      <div className="pickers">
        <label>Repository<select value={selected} disabled={locked || !account}
          onChange={e => choose(e.target.value)}>
          <option value="">Choose a repository</option>
          {account?.repos.map(r => <option key={r.id} value={r.id}>{r.full_name}</option>)}
        </select></label>
        <label>Keep pinned<select disabled={locked || !revision} value={keep} onChange={e => {
          setKeep(e.target.value); setJob(null)
        }}><option value="">No extra pin</option>
          {revision?.packages.map(p => <option key={p} value={p}>{p}</option>)}
        </select></label>
        <button className="run-review" disabled={locked || !revision} onClick={review}>
          {job?.state === 'running' ? 'Reviewing…' : test ? 'Verify repairs' : 'Analyze repository'}</button>
      </div>
      {busy && <p role="status">{busy}</p>}
      {error && <div role="alert">{error} <button className="text-button"
        onClick={() => account ? choose(selected) : connect()}>Retry</button></div>}
      {revision && <>
        <div className="revision-row"><Commit revision={revision}/>
          <button className="text-button" disabled={locked} onClick={() => choose(selected)}>Refresh commit</button>
          <span>Python {account.python} · {revision.manifest || 'requirements.txt'} · lockfiles excluded</span>
        </div>
        <label className="trust"><input type="checkbox" checked={test} disabled={locked} aria-describedby="execution-warning"
          onChange={e => {setTest(e.target.checked); setJob(null)}}/>
          <span>I trust this commit and its packages. Run its unittest suite locally.</span></label>
        <p className="note" id="execution-warning"><strong>Tests can read your files and secrets, write files and use the network.</strong>{' '}
          They run as your OS user. Temporary copies and virtual environments do not sandbox code.
          Leave this off for unfamiliar repositories.</p>
      </>}
    </section>
    {!revision && !error && <section className="review-tips">
      <div><b>01 &nbsp; Select a commit</b><p>Choose a repository with a root requirements.txt or static pyproject.toml dependencies.</p></div>
      <div><b>02 &nbsp; Trace the error</b><p>Follow each affected line from your code to the exact installed package and signature.</p></div>
      <div><b>03 &nbsp; Verify a repair</b><p>Compare version changes and test outcomes. Tests are optional and run only with your permission.</p></div>
    </section>}
    {revision && !job && <section className="review-card"><h2>Declared requirements</h2>
      <div className="requirement-list">{revision.requirements.map((req,i) => <code key={i}>{req}</code>)}</div>
      <p className="note">The baseline is resolved from this manifest and root constraints.txt using public PyPI wheels. A lockfile or your active environment may differ.</p>
    </section>}
    {job && <Results job={job}/>}
  </main>
}
