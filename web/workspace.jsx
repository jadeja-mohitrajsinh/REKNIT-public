import React, { useEffect, useState } from 'react'
import { decodeInventory, exactPinConflicts, maxBytes } from 'reknit/manifests'
import { isManifest, repositorySummary } from './repository-manifests.js'
import CloudReview from './cloud-review.jsx'
import StartupEvidence from './startup-evidence.jsx'
import PullReview from './pull-review.jsx'
import CliReportView, { decodeReportFragment, normalizeCliReport } from './cli-report.jsx'

const clientId = import.meta.env.VITE_GITHUB_CLIENT_ID
const installUrl = import.meta.env.VITE_GITHUB_INSTALL_URL
const authKey = 'reknit.github.authorization'
import {GitBranch, ArrowUpRight, Terminal, Copy, ScanSearch, Boxes, FlaskConical, LockKeyhole, LogOut, FolderGit2, Upload} from 'lucide-react'

function Network(){
  return <svg className="network" viewBox="0 0 420 200" aria-hidden="true">
    <defs><pattern id="grid" width="16" height="16" patternUnits="userSpaceOnUse"><circle cx="8" cy="8" r="1" fill="#ffffff26"/></pattern></defs>
    <rect width="420" height="200" fill="url(#grid)"/>
    <g fill="none" strokeWidth="2" stroke="#595963">
      <path d="M0 100H420 M0 44H85 C135 44 121 100 175 100 H230 C300 100 267 156 338 156 H420 M0 156H100 C165 156 139 100 200 100"/>
      <path d="M0 100H230 C300 100 267 44 338 44 H420" stroke="#ff454c"/>
    </g>
    {[[65,44],[92,156],[350,156],[375,100],[110,100],[334,44]].map(([x,y],i)=><circle key={i} cx={x} cy={y} r="6" fill="#151518" stroke={i>3?'#ff454c':'#888892'} strokeWidth="3"/>)}
    <circle cx="209" cy="100" r="33" fill="#ff40401a"/><circle cx="209" cy="100" r="23" fill="#ed343c"/>
    <GitBranch x="197" y="88" color="white"/>
  </svg>
}

function CopyCommand({command}){
  const [status,setStatus]=useState('')
  return <div className="command"><Terminal size={16}/> <code>{command}</code>
    <button type="button" aria-label={'Copy '+command} onClick={async()=>{
      try { await navigator.clipboard.writeText(command); setStatus('Copied') }
      catch { setStatus('Select to copy') }
      setTimeout(()=>setStatus(''),2500)
    }}>{status || <Copy size={15}/>}</button></div>
}

function base64url(bytes) {
  return btoa(String.fromCharCode(...bytes)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '')
}

async function signIn() {
  const state = base64url(crypto.getRandomValues(new Uint8Array(24)))
  const verifier = base64url(crypto.getRandomValues(new Uint8Array(48)))
  const challenge = base64url(new Uint8Array(await crypto.subtle.digest(
    'SHA-256', new TextEncoder().encode(verifier))))
  // State and verifier are scoped to this browser tab and consumed at callback.
  sessionStorage.setItem(authKey, JSON.stringify({state, verifier, time: Date.now()}))
  const params = new URLSearchParams({client_id: clientId, state,
    redirect_uri: location.origin + '/github/callback', code_challenge: challenge,
    code_challenge_method: 'S256'})
  location.assign('https://github.com/login/oauth/authorize?' + params)
}

async function github(path, token) {
  const response = await fetch('https://api.github.com' + path, {
    headers: {Accept: 'application/vnd.github+json', ...(token ? {Authorization: 'Bearer ' + token} : {})},
    cache: 'no-store',
  })
  if (response.status === 404) return null
  if (!token && response.status === 403) throw new Error('GitHub limited anonymous requests. Wait for the limit to reset or sign in.')
  if (response.status === 401) throw new Error('Your GitHub session expired. Sign in again.')
  if (!response.ok) throw new Error('GitHub could not complete the request (' + response.status + ').')
  return response.json()
}

async function pages(path, token, key) {
  const result = []
  for (let page = 1; page <= 5; page++) {
    const response = await github(path + '?per_page=100&page=' + page, token)
    const items = response?.[key] || []
    result.push(...items)
    if (items.length < 100) break
  }
  return result
}

async function readManifests(repo, token) {
  const path = '/repos/' + repo.full_name.split('/').map(encodeURIComponent).join('/')
  const ref = await github(path + '/commits/' + encodeURIComponent(repo.pinned || repo.default_branch), token)
  if (!ref?.sha) throw new Error('The selected repository has no readable commit for this revision.')
  const treeSha = ref.commit?.tree?.sha
  if (!treeSha) throw new Error('GitHub did not return the commit tree.')
  const tree = await github(path + '/git/trees/' + treeSha + '?recursive=1', token)
  if (!tree?.tree) throw new Error('GitHub did not return a readable repository tree.')
  const manifests = tree.tree.filter(entry => entry.type === 'blob' &&
    entry.mode !== '120000' && isManifest(entry.path))
  manifests.sort((a, b) => a.path.split('/').length - b.path.split('/').length ||
    a.path.localeCompare(b.path))
  const files = {}
  const warnings = []
  if (tree.truncated) warnings.push('GitHub returned a partial repository tree. Some manifests may be missing.')
  if (manifests.length > 24) warnings.push('Scanned the first 24 matching manifests, starting at the repository root.')
  for (let start = 0; start < Math.min(manifests.length, 24); start += 4) {
    const group = await Promise.all(manifests.slice(start, Math.min(start + 4, 24)).map(async entry => {
      const filename = entry.path
      if (entry.size > maxBytes) return {filename, skipped: true}
      const encoded = filename.split('/').map(encodeURIComponent).join('/')
      const contents = await github(path + '/contents/' + encoded + '?ref=' + ref.sha, token)
      if (contents?.type !== 'file' || contents.size > maxBytes || contents.encoding !== 'base64') {
        return {filename, skipped: true}
      }
      const bytes = Uint8Array.from(atob(contents.content), character => character.charCodeAt(0))
      return {filename, text: new TextDecoder().decode(bytes)}
    }))
    for (const item of group) {
      if (item.skipped) warnings.push(item.filename + ' could not be read or exceeded the file size limit.')
      else files[item.filename] = item.text
    }
  }
  const summary = repositorySummary(files)
  return {...summary, warnings: [...summary.warnings, ...warnings], commit: ref.sha}
}

function initialFragmentState() {
  const params = new URLSearchParams(location.hash.slice(1))
  const reportFragment = params.get('report')
  if (reportFragment) return {summary: null, error: '', reportFragment}
  const fragment = params.get('inventory')
  if (!fragment) return {summary: null, error: '', reportFragment: ''}
  try {
    if (fragment.length > 100000) throw new Error('The dependency inventory is too large.')
    return {summary: decodeInventory(fragment), error: '', reportFragment: ''}
  } catch (error) {
    return {summary: null, error: error.message, reportFragment: ''}
  }
}

function Inventory({ summary }) {
  const [filter, setFilter] = useState('')
  const pythonProjects = Object.groupBy(summary.rows.filter(row => row.ecosystem !== 'npm'), row =>
    row.file.includes('/') ? row.file.slice(0, row.file.lastIndexOf('/')) : '.')
  const rows = summary.rows.filter(row => row.name.toLowerCase().includes(filter.toLowerCase()))
  const conflicts = Object.entries(pythonProjects).flatMap(([directory, project]) =>
    exactPinConflicts(project).map(conflict => ({...conflict, directory})))
  const hasNpm = summary.rows.some(row => row.ecosystem === 'npm')
  return <section className="panel inventory">
    <div className="panel-heading"><h2>{summary.commit ? 'Declared repository dependencies' : 'Declared Python dependencies'}</h2>
      <span>{summary.rows.length} declarations · {summary.files.length} files</span></div>
    <div className="pins">{summary.files.map(file => <code key={file}>{file}</code>)}</div>
    {summary.commit && <p className="muted">Analyzed commit <code>{summary.commit.slice(0, 12)}</code></p>}
    {summary.warnings.map((warning, index) => <p className="muted" key={index}>{warning}</p>)}
    {!summary.rows.length && <p>No supported dependency declarations found in the scanned manifests.</p>}
    {!!conflicts.length && <div className="matches">
      <h3>Multiple exact pins</h3>
      {conflicts.map(conflict => <p key={conflict.directory + '/' + conflict.name}>
        <code>{conflict.name}</code> in <code>{conflict.directory}</code> has multiple exact
        declarations to review ({conflict.pins.join(', ')}).</p>)}
    </div>}
    {!!summary.rows.length && <>
      <label className="text-field">Filter dependencies<input value={filter}
        onChange={event => setFilter(event.target.value)} placeholder="Package name"/></label>
      <div className="table-scroll"><table><thead><tr>
        <th>Package</th>{hasNpm && <th>Ecosystem</th>}<th>Declared range</th><th>Manifest</th><th>Scope</th>
      </tr></thead><tbody>{rows.map((row, index) => <tr key={index}>
        <td><code>{row.name}</code></td>{hasNpm && <td>{row.ecosystem || 'Python'}</td>}
        <td>{row.range || 'Unpinned'}</td><td>{row.file}</td>
        <td>{row.scope}{row.conditional ? ' · conditional' : ''}</td>
      </tr>)}</tbody></table></div>
      {!rows.length && <p>No packages match this filter.</p>}
    </>}
  </section>
}

export function Workspace({ api }) {
  const [initial] = useState(initialFragmentState)
  const [mode,setMode] = useState(initial.summary || initial.error || initial.reportFragment || location.pathname!=='/' || location.search.includes('repository') ? 'repo':'pr')
  const [summary, setSummary] = useState(initial.summary)
  const [cliReport, setCliReport] = useState(null)
  const [error, setError] = useState(initial.error)
  const [busy, setBusy] = useState(initial.reportFragment ? 'Decoding CLI report…' : '')
  const [user, setUser] = useState(null)
  const [token, setToken] = useState('')
  const [repos, setRepos] = useState([])
  const [running, setRunning] = useState(false)
  const [input,setInput] = useState('')
  const [guest,setGuest] = useState(null)
  const [selection, setSelection] = useState('')

  useEffect(() => {
    function handleFragment(hashText) {
      const params = new URLSearchParams(hashText.slice(1))
      const reportFragment = params.get('report')
      if (reportFragment) {
        setMode('repo')
        setBusy('Decoding CLI report…')
        decodeReportFragment(reportFragment)
          .then(decoded => { setCliReport(decoded); setError('') })
          .catch(err => setError(err.message))
          .finally(() => setBusy(''))
        history.replaceState(null, '', location.pathname + location.search)
        return
      }
      const inventoryFragment = params.get('inventory')
      if (inventoryFragment) {
        try {
          if (inventoryFragment.length > 100000) throw new Error('The dependency inventory is too large.')
          setSummary(decodeInventory(inventoryFragment))
          setError('')
          setMode('repo')
        } catch (err) {
          setError(err.message)
        }
        history.replaceState(null, '', location.pathname + location.search)
      }
    }
    if (initial.reportFragment) {
      setBusy('Decoding CLI report…')
      decodeReportFragment(initial.reportFragment)
        .then(decoded => { setCliReport(decoded); setError('') })
        .catch(err => setError(err.message))
        .finally(() => setBusy(''))
    }
    if (location.hash) history.replaceState(null, '', location.pathname + location.search)
    const onHashChange = () => handleFragment(location.hash)
    window.addEventListener('hashchange', onHashChange)
    if (location.pathname !== '/github/callback') return () => window.removeEventListener('hashchange', onHashChange)
    const params = new URLSearchParams(location.search)
    history.replaceState(null, '', '/workspace')
    const entered = sessionStorage.getItem(authKey)
    sessionStorage.removeItem(authKey)
    async function exchange() {
      setBusy('Connecting to GitHub…')
      try {
        const saved = JSON.parse(entered)
        if (!saved || saved.state !== params.get('state') || Date.now() - saved.time > 600000 ||
            !params.get('code')) throw new Error('GitHub authorization was cancelled or expired. Start again.')
        const response = await fetch(api + '/v1/github/exchange', {method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({code: params.get('code'), verifier: saved.verifier})})
        const data = await response.json()
        if (!response.ok) throw new Error(data.error || 'GitHub authorization could not be completed.')
        const profile = await github('/user', data.token)
        const installations = await pages('/user/installations', data.token, 'installations')
        const allowed = await Promise.all(installations.slice(0, 20).map(item =>
          pages('/user/installations/' + item.id + '/repositories', data.token, 'repositories')))
        const unique = Array.from(new Map(allowed.flat().map(repo => [repo.id, repo])).values())
        unique.sort((a, b) => a.full_name.localeCompare(b.full_name))
        setRepos(unique)
        setSelection(String(unique[0]?.id || ''))
        setToken(data.token)
        setUser(profile.login)
      } catch (error) {
        setError(error.message)
      } finally {
        setBusy('')
      }
    }
    exchange()
    return () => window.removeEventListener('hashchange', onHashChange)
  }, [])

  async function analyze() {
    const repo = repos.find(item => String(item.id) === selection)
    if (!repo) return
    setBusy('Reading dependency manifests…')
    setError('')
    setSummary(null)
    try {
      setSummary(await readManifests(repo, token))
    } catch (error) {
      setError(error.message)
    } finally {
      setBusy('')
    }
  }

  async function inspectPublic(event) {
    event.preventDefault()
    if (busy || running) return
    setSummary(null)
    setGuest(null)
    setError('')
    setBusy('Reading public GitHub manifests…')
    try {
      const match = /^(?:https:\/\/github\.com\/)?([a-z0-9_-]+)\/([a-z0-9_.-]+?)(?:\.git)?(?:\/(?:tree|commit)\/([a-f0-9]{40}))?\/?$/i.exec(input.trim())
      if (!match || ['.','..'].includes(match[2])) throw new Error('Use owner/repository or a GitHub repository URL. A full 40-character commit is optional.')
      const info=await github('/repos/'+match[1]+'/'+match[2])
      if (!info || info.private !== false) throw new Error('Public repository unavailable. Check the name or sign in for a private repository.')
      const repo={...info,pinned:match[3]?.toLowerCase()}
      const inventory=await readManifests(repo)
      if (repo.pinned && repo.pinned!==inventory.commit) throw new Error('Commit mismatch. Check the URL.')
      setGuest(repo)
      setSummary(inventory)
    } catch(e) {setError(e.message)}
    finally {setBusy('')}
  }

  async function loadReportFile(event) {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    if (file.size > 5 * 1024 * 1024) {
      setError('Report file exceeds the 5 MiB viewer limit.')
      setMode('repo')
      return
    }
    setBusy('Loading CLI report…')
    setError('')
    try {
      const parsed = JSON.parse(await file.text())
      setCliReport(normalizeCliReport(parsed))
      setMode('repo')
    } catch (err) {
      setError(err.message || 'Could not parse JSON report.')
      setMode('repo')
    } finally {
      setBusy('')
    }
  }

  function signOut() {
    setToken('')
    setUser(null)
    setRepos([])
    setSelection('')
    setSummary(null)
    setError('')
  }

  const selected = guest || repos.find(r=>String(r.id)===selection)
  return <main className="frame dashboard">
    <div className="bar"><h1>Review dashboard</h1>
      <div className="pr-tabs">{[['pr','Pull request'],['repo','Repository']].map(([key,name])=>
        <button key={key} disabled={running || !!busy} aria-pressed={mode===key} onClick={()=>setMode(key)}>{name}</button>)}</div>
      {user && <button className="logout" disabled={!!busy || running} onClick={signOut}>{user} <LogOut size={15}/> Sign out</button>}
    </div>
    {mode==='pr'?<PullReview api={api} onRunning={setRunning}/>:<>
    <section className={'launch'+(user || guest?' connected':'')}>
      {!user && !guest && <Network/>}
      <div className="launch-body">
        <div className="overline"><FolderGit2 size={17}/> GitHub {user ? '· '+repos.length+' authorized' : 'repository'}</div>
        {!user ? <>
          {!guest && <><h2>Find the call that broke.</h2>
          <p>Explore Python and JavaScript or TypeScript with REKNIT MAP. Test Python repairs on a temporary copy. No sign-in required.</p></>}
          <form className="public-form" onSubmit={inspectPublic}>
            <input required aria-label="Public GitHub repository" spellCheck={false} autoComplete="off"
              value={input} maxLength={320} disabled={!!busy || running} onChange={e=>{setInput(e.target.value);setGuest(null);setSummary(null);setError('')}}
              placeholder="https://github.com/owner/repository"/>
            <button type="submit" className="primary" disabled={!!busy || running}><ScanSearch size={17}/>Analyze repository</button>
          </form>
          <div className="guest-note">Use a repository URL or a link to a full commit.</div>
          <button className="signin" disabled={!!busy || running || !clientId}
            onClick={()=>signIn().catch(e=>setError(e.message))}><GitBranch size={18}/>Sign in with GitHub</button>
          {!clientId && <p>GitHub sign-in is unavailable on this host.</p>}
        </> : !!repos.length ? <div className="picker">
          <select aria-label="Repository" value={selection} disabled={!!busy || running} onChange={e=>{setSelection(e.target.value);setSummary(null);setError('')}}>
            {repos.map(r=><option key={r.id} value={r.id}>{r.full_name}</option>)}
          </select>
          <button className="primary" onClick={analyze} disabled={!!busy || running}><ScanSearch size={17}/> Analyze repository</button>
        </div> : <p>Grant the GitHub App access to a repository, then sign in again.</p>}
        {installUrl && <a className="manage" href={installUrl} target="_blank" rel="noreferrer">Manage repository access <ArrowUpRight size={14}/></a>}
        <div role="status">{busy}{error && <p role="alert">{error}</p>}</div>
      </div>
    </section>
    <StartupEvidence api={api}/>
    {cliReport && <CliReportView envelope={cliReport} onClear={() => setCliReport(null)}/>}
    {summary ? <>
      <div className="metrics">{[['Manifests',summary.files.length],['Declarations',summary.rows.length],['Warnings',summary.warnings.length],['Revision',summary.commit?.slice(0,8)||'Local']].map(([label,value])=>
        <div key={label}>{label}<strong>{value}</strong></div>)}</div>
      {selected && summary.commit && <CloudReview key={selection + summary.commit} api={api}
        repo={selected} summary={summary} token={token} onRunning={setRunning}/>}
      <Inventory summary={summary}/>
    </> : <div className="steps">
      {[[ScanSearch,'Inspect code','Trace unsupported calls and imports to the file and line in your commit.'],
        [Boxes,'Compare versions','Check one or two package changes against the rest of your environment.'],
        [FlaskConical,'Verify the fix','Run trusted unittest suites before and after each candidate in isolated containers.']].map(([Icon,title,info])=>
          <section key={title}><Icon size={22}/><h3>{title}</h3><p>{info}</p></section>)}
    </div>}
    </>}
    <section className="local-strip cli-connect">
      <div>
        <h2>Connect pip, npm, and CLI reports</h2>
        <p>Run REKNIT locally and open redacted results right here — reports stay in the URL fragment or browser memory. <a href="https://www.npmjs.com/package/reknit">npm docs ↗</a></p>
        <div className="cli-commands">
          <CopyCommand command="pip install reknit"/>
          <CopyCommand command="reknit review-change --base HEAD~1 --head HEAD --open"/>
          <CopyCommand command="npx reknit"/>
          <CopyCommand command="npx reknit open report.json"/>
        </div>
      </div>
      <label className="cli-upload"><Upload size={16}/>Open CLI report (.json)<input className="cli-file-input" type="file" accept=".json,application/json" onChange={loadReportFile}/></label>
    </section>
    <footer><LockKeyhole size={14}/> Read-only GitHub access · No changes pushed</footer>
  </main>
}
