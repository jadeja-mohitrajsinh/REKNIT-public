import ImpactGraph from './impact-graph.jsx'
import React, {useEffect, useRef, useState} from 'react'
import { Results } from './review.jsx'
import './cloud-review.css'

async function request(api, body, signal) {
  const response = await fetch(api + '/v1/reviews', {
    method:'POST', redirect:'error', cache:'no-store', signal,
    headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
  })
  const result = await response.json()
  if (!response.ok) throw new Error(result.error || 'Review unavailable. Please retry.')
  return result
}

function RunSummary({job,started,paused}) {
  const [now,setNow] = useState(Date.now)
  const active = job.state==='running'
  useEffect(()=>{
    if (!active) {setNow(Date.now());return}
    const timer=setInterval(()=>setNow(Date.now()),1000)
    return ()=>clearInterval(timer)
  },[active])
  const report=job.report
  const calls=report?.coverage?.dependency_calls
  function download(){
    const {revision,report}=job
    const data=JSON.stringify({revision,report,impact:job.impact},null,2)
    const url=URL.createObjectURL(new Blob([data],{type:'application/json'}))
    const a=document.createElement('a')
    a.download='reknit-'+revision.sha.slice(0,10)+'.json'
    a.href=url
    a.click()
    setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
  return <section className="run" aria-label="Review activity">
    <div className="spread"><h2>{paused?'Updates paused':active?'Review in progress':job.state==='done'?'Review complete':'Review interrupted'}</h2>
      <span>{Math.max(0,Math.round((now-started)/1000))}s elapsed</span>
      {job.state==='done' && (report||job.impact) && <button onClick={download}>Download review JSON ↓</button>}</div>
    <p>{job.stage}</p>
    {!job.revision?.mapOnly && <div className="metrics">
      <div>Python files<strong>{report?.files ?? '—'}</strong></div>
      <div>Calls checked<strong>{calls ? calls.checked+' / '+calls.found:'—'}</strong></div>
      <div>Issues<strong>{report?.summary.issues ?? '—'}</strong></div>
      <div>Repair trials<strong>{report?.attempts.filter(t=>t.status).length ?? '—'}</strong></div>
    </div>}
  </section>
}

export default function CloudReview({api, repo, summary, token, onRunning}) {
  const folders = [...new Set(summary.files.filter(file=>/(^|\/)(requirements\.txt|pyproject\.toml)$/.test(file))
    .map(file=>file.split('/').slice(0,-1).join('/')))]
  const [folder, setFolder] = useState(folders[0] || '')
  const [keep, setKeep] = useState('')
  const [probe,setProbe] = useState(false)
  const [test, setTest] = useState(false)
  const [job, setJob] = useState(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [startedAt,setStartedAt]=useState(0)
  const controller = useRef(null)
  const busy = job?.state==='running'
  useEffect(()=>{onRunning(busy && !error)},[busy,error,onRunning])
  useEffect(()=>()=>controller.current?.abort(),[])
  useEffect(()=>{
    if (!busy || !job.id) return
    const signal = new AbortController()
    let timer, failures = 0
    async function poll(){
      try {
        const updated = await request(api,{id:job.id},signal.signal)
        if (signal.signal.aborted) return
        failures = 0
        setJob(old=>({...old,...updated}))
        if (updated.state!=='running') return
      } catch (e) {
        if (signal.signal.aborted) return
        if (++failures>=3) {setError(e.message);return}
      }
      timer=setTimeout(poll,4500)
    }
    poll()
    return ()=>{clearTimeout(timer);signal.abort()}
  },[api,job?.id,busy,retry])
  async function review(mapOnly=false){
    setStartedAt(Date.now())
    controller.current = new AbortController()
    setError('')
    setJob({state:'running',stage:'Checking access and downloading the pinned commit…'})
    try {
      const started = await request(api,mapOnly?{repo:repo.full_name,sha:summary.commit,public:true,test:false,mapOnly:true}:{repo:repo.full_name,sha:summary.commit,folder,
        ...(token ? {token} : {public:true}), ...(probe ? {probe:true} : {}), keep:keep.trim().toLowerCase().replace(/[-_.]+/g,'-'),test},controller.current.signal)
      setJob({...started,keep:started.revision.keep})
    } catch(e) {
      if (e.name!=='AbortError'){setError(e.message);setJob(null)}
    }
  }
  const reset = fn => value => {setJob(null);setError('');fn(value)}
  return <div className="repo-review cloud-review">
    <section className="review-card">
      <div className="spread"><h2>Live Python review</h2>
        <a className="revision" href={'https://github.com/'+repo.full_name+'/tree/'+summary.commit} target="_blank" rel="noreferrer">
          {repo.full_name} · {summary.commit.slice(0,12)} ↗
        </a>
      </div>
      {!token && <div className="im-top"><button disabled={busy} onClick={()=>review(true)}>Map repository</button>
        <span>REKNIT MAP reads Python and JS/TS on AWS without running the project. Included in public reviews.</span></div>}
      {!folders.length ? <p>No supported Python project found in these manifests. Select a repository with requirements.txt or a static pyproject.toml.</p> : <>
        <div className="cloud-settings">
          <label>Python project<select value={folder} disabled={busy} onChange={e=>reset(setFolder)(e.target.value)}>
            {folders.map(f=><option key={f} value={f}>{f || 'Repository root'}</option>)}
          </select></label>
          <label>Keep a package fixed (optional)
            <input placeholder="e.g. httpx" maxLength={100} value={keep} disabled={busy} onChange={e=>reset(setKeep)(e.target.value)}/>
          </label>
        </div>
        <p>{token ? 'The API uses your GitHub session to download the commit. The worker receives only the archive.' : 'The worker checks the public archive at the exact commit shown above. No GitHub credentials are used.'} It checks Python 3.12 wheels and tries temporary changes to up to two implicated pins. Constraints stay fixed. No changes are pushed.</p>
        <label className="cloud-opt"><input type="checkbox" checked={probe} disabled={busy}
          onChange={e=>{reset(setProbe)(e.target.checked);setTest(false)}}/> Check missing imports in isolation</label>
        <p>Replays the affected dependency imports without loading the checkout. Covers import failures only.</p>
        <label className="cloud-opt"><input type="checkbox" checked={test} disabled={busy}
          onChange={e=>{reset(setTest)(e.target.checked);setProbe(false)}}/> Run unittest in isolated Docker containers</label>
        <p>Enable unittest only for trusted code. It runs repository tests offline. Choose one verification method or leave both off for static analysis. Jobs use AWS compute and temporary storage for up to one day.</p>
        <button className="primary" disabled={busy} onClick={()=>review()}>{busy?'Review in progress…':(test || probe)?'Find and verify repair':'Scan code and suggest repair'}</button>
        {busy && <p>Keep this tab open. Updates arrive about every 5 seconds. The worker stops after 12 minutes.</p>}
      </>}
      {error && <p role="alert">{error} {job?.id && <button onClick={()=>{setError('');setRetry(x=>x+1)}}>Reconnect</button>}</p>}
    </section>
    {job && <RunSummary job={job} started={startedAt} paused={!!error}/>}
    {job && !error && !job.revision?.mapOnly && <Results job={job}/>}
    {job?.revision?.mapOnly && job.error && <p role="alert">{job.error}</p>}
    {job?.impact && !(job.error && job.revision?.mapOnly) && <ImpactGraph job={job}/>}
  </div>
}
