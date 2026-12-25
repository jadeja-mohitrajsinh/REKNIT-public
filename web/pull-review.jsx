import ImpactGraph from './impact-graph.jsx'
import React,{useEffect,useState} from 'react'
import {GitPullRequest,ArrowRight,Download,Link2,Activity,CheckCircle2,AlertCircle,Layers,GitCommitHorizontal,FlaskConical,FileCode2} from 'lucide-react'
import './pull-review.css'
import FailureGraph from './failure-graph.jsx'
import forwardRun from '../evidence/aws-forward.json'
import savedRun from '../evidence/aws-exchange-104.json'
import uvg from '../evidence/awsuvg.json'
import cisco from '../evidence/awscisco.json'
import discovery from '../evidence/aws-dionysus-630.json'
import {GitBranch, ShieldCheck, ChevronRight, ScanLine, History, ArrowUpRight, ChartNoAxesColumn, Network, CirclePlay, Terminal} from 'lucide-react'
import './studio.css'

const historyKey='reknit.recent.public.v1'
function recent(){
  try{return JSON.parse(localStorage.getItem(historyKey)||'[]').filter(v=>/^[a-f0-9]{64}$/.test(v.id)&&Date.now()-v.time<3600000)}catch{return []}
}
function Timer({start}){
  const [now,setNow]=useState(Date.now)
  useEffect(()=>{const t=setInterval(()=>setNow(Date.now()),1000);return ()=>clearInterval(t)},[])
  return <span>{Math.max(0,Math.floor((now-start)/1000))}s elapsed</span>
}

const sample='https://github.com/narumiruna/exchange-changelog/pull/104'
const autoSample='https://github.com/toonarmycaptain/dionysus/pull/630'
const checksById={forward:'Forward repair (requirements.txt)',api:'Automatic API repair',help:'CLI help',pytest:'pytest'}
const examples=[forwardRun,discovery,savedRun,uvg,cisco]
function Library({runs,clear}){
  const [recentTab,change]=useState(false)
  return <aside className="library">
    <svg className="branches" viewBox="0 0 400 110" aria-hidden="true">
      <defs><pattern id="grid" width="15" height="15" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r=".8" fill="#fff" opacity=".2"/></pattern></defs>
      <rect width="400" height="110" fill="url(#grid)"/>
      {['M-10 55H410','M64 55C112 55 96 18 144 18H232C280 18 264 55 312 55','M115 55C158 55 149 92 190 92H256C300 92 293 55 348 55'].map((d,i)=>
        <g key={d}><path d={d} fill="none" stroke={i===1?'#fa586b':'#797d91'} strokeWidth="2"/>
          <path className="pulse" d={d} fill="none" stroke="white" strokeWidth="2" style={{animationDelay:-i*1.3+'s'}}/></g>)}
      {[[64,55],[179,18],[232,18],[256,92],[312,55],[115,55]].map(([x,y])=><circle key={x} cx={x} cy={y} r="5" fill="#191a23" stroke={y===18?'#ff5d70':'#ccd1e0'} strokeWidth="2.5"/>)}
      <g transform="translate(195 55)"><circle r="20" fill="#dc3044" opacity=".22"/><circle r="13" fill="#e93047"/><path d="M-6 0l4 4 8-9" stroke="white" strokeWidth="2.5" fill="none"/></g>
    </svg>
    <div className="lib-tabs"><button type="button" aria-pressed={!recentTab} onClick={()=>change(false)}>Saved reviews</button>
      <button type="button" aria-pressed={recentTab} onClick={()=>change(true)}><History size={14}/>Recent ({runs.length})</button></div>
    {recentTab?<div className="history">{runs.length===0?<p>Live reviews appear here for one hour on this device.</p>:<>
      {runs.map(v=><a key={v.id} href={'?review='+v.id}>{v.label}<small>{new Date(v.time).toLocaleTimeString()}</small></a>)}
      <button onClick={clear}>Clear history</button></>}</div>:
    examples.map(({revision:v,report:r})=><a className="lib-item" key={r.head} href={'?example='+v.pr.number}>
      <GitBranch size={17}/><span>{r.repo.split('/')[1]} <em>#{v.pr.number}</em><small>{v.pr.check==='forward'?'NumPy / OpenCV startup':v.pr.check==='api'?'Pillow · Removed constant':v.pr.number===104?'Click · Missing argument':'Typer · Missing import'}</small></span>
      <ChevronRight size={16}/></a>)}
  </aside>
}
const stages=[
  [GitPullRequest,'GitHub','Resolve PR','Read the base and head commits from the public pull request.'],
  [Layers,'Lambda','Pin revisions','API Gateway sends the request to Lambda. S3 holds the temporary source and report.'],
  [GitCommitHorizontal,'CodeBuild','Build environments','API probes isolate the selected dependency before application replay. Project checks use a supported lockfile or a fresh resolution on the same Python version.'],
  [FlaskConical,'Docker','Replay check','Run the same command offline on both commits, then retest proposed edits.'],
  [FileCode2,'Amplify','Review evidence','Inspect the caller, compare versions and download the patch for review.']
]
async function request(api,body,signal){
  const res=await fetch(api+'/v1/reviews',{method:'POST',redirect:'error',cache:'no-store',signal,
    headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
  const data=await res.json()
  if(!res.ok) throw Error(data.error||'Could not reach the review worker.')
  return data
}
function save(name,text){
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob([text],{type:'text/plain'}))
  a.download=name
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),1500)
}
function Pipeline({job,busy}){
  const [detail,setDetail]=useState(null)
  const current=job?.state==='done'?4:!busy?-1:/same check|repair candidates|source edits|installed APIs/.test(job?.stage)?3:/environment|install|build/i.test(job?.stage)?2:job?1:0
  return <section className="pr-paper pipeline">
    <div className="pr-between"><h2>Review architecture</h2><small><Activity size={15}/>{busy?'Live progress':current===4?'Review complete':'Select a step'}</small></div>
    <div className="pr-path">{stages.map(([Icon,name,action],i)=>
      <button key={name} className={i===current?'current':i<current?'complete':''} aria-pressed={detail===i} onClick={()=>setDetail(detail===i?null:i)}>
        <Icon size={20}/><span>{name}<small>{action}</small></span></button>)}</div>
    <p>{detail!==null?stages[detail][3]:job?.stage||'One check, two GitHub commits. Every candidate runs against a temporary copy.'}</p>
  </section>
}
function Evidence({job,saved}){
  const raw=job.report
  const r=raw.scope&&raw.patch&&!raw.application?.verified
    ?{...raw,patch:null,candidate_patch:raw.patch,verdict:'Proposed edit only - application unverified'}:raw
  const site=r.location, diff=r.patch||r.candidate_patch, winner=diff?r.trials.at(-1):null
  const app=r.application
  const url='https://github.com/'+r.repo
  const [copied,setCopied]=useState('')
  const line=site&&url+'/blob/'+r.head+'/'+site.file.split('/').map(encodeURIComponent).join('/')+'#L'+site.line
  const checks=[['Base',r.before.check,r.base],['PR head',r.after.check,r.head],[r.scope?'Patched probe':'Repair',winner?.check,null]]
  return <section className="pr-paper results104">
    <div className="pr-between"><a href={url+'/pull/'+job.revision.pr.number}>{r.repo} #{job.revision.pr.number} ↗</a>
      <small>Python {r.before.python} · {r.seconds}s · {r.architecture||'Linux'}</small></div>
    {saved&&<p className="saved-label">Saved AWS run · {r.repo.split('/')[1]} #{job.revision.pr.number} · No new job started</p>}
    {job.revision.pr.target&&job.revision.pr.target!==r.base&&<p className="saved-label">The target branch moved. Comparing the PR with its common ancestor {r.base.slice(0,8)} to isolate the proposed change.</p>}
    <h2>{r.patch?(r.scope?'Repair verified by application tests':'Hold merge · Repair verified for this check'):r.verdict==='Head check failed'?'Hold merge · Head check failed':r.verdict}</h2>
    <div className="scope"><ShieldCheck size={19}/><div><strong>{checksById[job.revision.pr.check]||'Recorded check'}</strong>
      <p>{r.scope||'Only the recorded command was tested. Review the check results before merging.'}</p>
      {r.scope&&<p>Probe results below cover only the installed dependency. Application results are shown separately.</p>}</div></div>
    {r.trigger&&<p>Kept {r.trigger} at the PR version. {r.command[1]==='-c'?'Only module startup was checked. No functional tests ran.':'This review required matching pytest tests.'}</p>}
    {r.nearest&&<p>Search included older stable releases. Review any downgrade before merging.</p>}
    {r.verdict.startsWith('Inconclusive')&&<p>Check the base environment and test coverage before deciding whether to merge.</p>}
    {r.command.some(x=>x.includes('/openapi.json'))&&<p>Server entry point detected. Tested startup and GET /openapi.json instead of CLI help.</p>}
    {r.command.some(x=>x.includes('Loopback download'))&&<p>Checked the download helper against a local HTTP fixture instead of CLI help. Verified the downloaded bytes only. External services were not contacted.</p>}
    {[r.before,r.after].some(x=>x.resolution.includes('failed offline'))&&<p>Lock validation failed. This comparison uses a temporary resolution. Review the lockfile before merging.</p>}
    <details><summary>Check command and revisions</summary>
      <code className="pr-cmd">{r.command.map(x=>x.includes(' ')?JSON.stringify(x):x).join(' ')}</code>
      <p>Merge base {r.base} · Head {r.head}</p></details>
    <div className="pr-checks">{checks.map(([label,c,sha],i)=><div key={label} className={!c?'':c.exit?'failed':'passed'}>
      <small>{label} {sha&&<a href={url+'/commit/'+sha}>{sha.slice(0,8)}</a>}</small>
      <strong>{!c?'Not verified':c.exit?<><AlertCircle size={18}/>Fail</>:<><CheckCircle2 size={18}/>Pass</>}</strong>
      <small>{i===2?(winner?.steps.join(' → ')||'No passing patch'):[r.before,r.after][i].resolution}</small>
      {i<2&&[r.before,r.after][i].profile&&<small>{[r.before,r.after][i].profile}</small>}
      {c&&<code>{c.error||c.summary||'Exit '+c.exit}</code>}
    </div>)}</div>
    {r.scope&&<section className="app-proof">
      <h3>Application tests</h3>
      <p>{app?.verified?'The project reproduced the failure. The patch restored the original passing tests and exercised the edited code.':app?.reason||'No application run recorded. Treat this edit as a suggestion.'}</p>
      {app&&<><code>{app.command.join(' ')}</code>
        <div className="pr-checks">{['base','head','patched'].map((key,i)=>{
          const step=app[key]
          return <div key={key} className={!step?'':step.exit?'failed':'passed'}>
            <small>{['Base','PR head','Patched project'][i]}</small>
            <strong>{!step?'Not run':step.exit?'Fail':'Pass'}</strong>
            {step&&<><small>Python {step.python} / {step.resolution}</small>
              <code>{step.error||step.summary||'Exit '+step.exit}</code></>}
          </div>
        })}</div></>}
    </section>}
    {(saved||job.impact)&&<a href="#impact">Explore caller and test impact in REKNIT MAP</a>}
    {site&&<FailureGraph report={r} line={line}/>}
    <h3>Dependency changes</h3>
    <div className="pr-table"><table><thead><tr>{['Package','Base','PR head','Repair'].map(x=><th key={x}>{x}</th>)}</tr></thead>
    <tbody>{[...r.changes,...(winner?.changes||[]).filter(f=>!r.changes.some(x=>x.name===f.name)).map(f=>({...f,after:f.before}))].map(row=><tr key={row.name}><td><b>{row.name}</b> · {row.kind} {r.protected.includes(row.name)&&' · protected'}</td>
      <td>{row.before||'—'}</td><td>{row.after||'—'}</td><td>{winner?(winner.changes.find(x=>x.name===row.name)?.after||row.after||'—'):'—'}</td></tr>)}</tbody></table></div>
    {!r.changes.length&&<p>No installed version changes. This command did not exercise a dependency upgrade in this environment.</p>}
    {r.trials.map((t,i)=><details key={i}><summary>{t.steps.join(' → ')} · {t.unavailable?'Unavailable':t.check.exit?'Failed':'Passed'}</summary>
      <pre>{t.unavailable||t.check.error||t.check.summary}</pre></details>)}
    {winner&&<><details open={!!r.scope}><summary>{r.patch?'View verified patch':'Review proposed edit'}</summary><pre>{r.patch}</pre></details>
      <p>{r.patch?'First passing plan in a bounded search. Review the diff before merging.':'Probe only. Run the affected application before applying this edit.'}</p></>}
    <div className="pr-actions">
      {winner&&<button className="primary" onClick={()=>save(r.patch?'repair.patch':'proposal.patch',diff)}><Download size={16}/>{r.patch?'Download patch':'Download proposal'}</button>}
      <button onClick={()=>save('review.json',JSON.stringify({...job,report:r},null,2))}>Export JSON</button>
      <button onClick={async()=>{try{await navigator.clipboard.writeText(location.href);setCopied('Link copied')}catch{setCopied('Copy the browser URL')}}}><Link2 size={15}/>{copied||'Copy report link'}</button>
      <small>{saved?'Permanent example link':'Expires one hour after submission'}</small></div>
  </section>
}
export default function PullReview({api,onRunning}){
  const initialId=new URLSearchParams(location.search).get('review')||''
  const example=!initialId&&examples.find(j=>String(j.revision.pr.number)===new URLSearchParams(location.search).get('example'))
  const [pull,setPull]=useState(example?'https://github.com/'+example.report.repo+'/pull/'+example.revision.pr.number:autoSample)
  const [keep,setKeep]=useState(example?.revision?.keep||''),[check,setCheck]=useState(example?.revision?.pr.check||'api')
  const [nearest,setNearest]=useState(false)
  const [saved,setSaved]=useState(!!example)
  const [id,setId]=useState(initialId),[job,setJob]=useState(example||null),[error,setError]=useState('')
  const [runs,setRuns]=useState(recent)
  const [startTime,setStartTime]=useState(()=>runs.find(r=>r.id===initialId)?.time||Date.now())
  const [busy,setBusy]=useState(!!initialId)
  useEffect(()=>{onRunning(busy)},[busy,onRunning])
  useEffect(()=>{
    if(!id||job?.state!=='done')return
    const motion=window.matchMedia('(prefers-reduced-motion: reduce)').matches
    document.querySelector('.results104')?.scrollIntoView({behavior:motion?'instant':'smooth'})
  },[id,job?.state])
  useEffect(()=>{
    if(!id)return
    const ctl=new AbortController(), start=Date.now()
    let timer
    async function poll(){
      try{
        const next=await request(api,{id},ctl.signal)
        if(next.state==='error'){setJob(next);throw Error(next.error)}
        if(next.revision&&!next.revision.pr) throw Error('This link is not a pull request review.')
        if(next.revision){
          const v=next.revision
          setPull('https://github.com/'+v.full_name+'/pull/'+v.pr.number);setKeep(v.keep||'');setCheck(v.pr.check);setNearest(!!v.pr.nearest)
        }
        setJob(next)
        if(next.state==='done')return setBusy(false)
        if(Date.now()-start>1050000)throw Error('Review timed out. No result verified.')
        timer=setTimeout(poll,5000)
      }catch(e){if(!ctl.signal.aborted){setBusy(false);setError(e.message)}}
    }
    poll()
    return ()=>{clearTimeout(timer);ctl.abort()}
  },[id])
  async function submit(e){
    e.preventDefault()
    if(!/^https:\/\/github\.com\/[\w-]+\/[\w.-]+\/pull\/[1-9]\d{0,8}\/?$/.test(pull.trim())){setError('Enter a public PR URL ending in /pull/123.');return}
    const time=Date.now()
    setStartTime(time);setSaved(false);setBusy(true);setError('');setJob(null);setId('')
    history.replaceState(null,'',location.pathname)
    try{
      const next=await request(api,{pull:pull.trim(),check,...(nearest&&check!=="api"&&check!=="forward"?{nearest:true}:{}),keep:check==='api'?'':keep.trim()})
      history.replaceState(null,'','?review='+next.id)
      const list=[{id:next.id,label:next.revision.full_name+' #'+next.revision.pr.number,time},...recent()].slice(0,5)
      setRuns(list)
      try{localStorage.setItem(historyKey,JSON.stringify(list))}catch{}
      setJob(next);setId(next.id)
    }catch(e){setBusy(false);setError(e.message)}
  }
  return <div className="pull-review">
    <div className="studio-grid"><form className="pr-hero" onSubmit={submit}>
      <div className="pr-kicker"><GitPullRequest size={16}/> Public GitHub PR <span>No sign-in required</span></div>
      <h2>Review a dependency update</h2>
      <p>Compare the PR with its merge base and test a repair on AWS.</p>
      <div className="pr-fields">
        <label>Pull request URL<input required type="url" maxLength={300} value={pull} disabled={busy} onChange={e=>{setPull(e.target.value);setKeep('')}}/></label>
        <label>Check<select value={check} disabled={busy} onChange={e=>setCheck(e.target.value)}>{Object.entries(checksById).map(([v,label])=><option key={v} value={v}>{label}</option>)}</select></label>
        {check==='api'?<div className="pin"><ShieldCheck size={17}/>Upgrade stays pinned</div>:<label>Protect package<input placeholder="Optional" value={keep} disabled={busy} onChange={e=>setKeep(e.target.value)}/></label>}
      </div>
      <div className="check-info"><ScanLine size={17}/><span>{check==='forward'?'Keeps the upgraded pin fixed and tries newer callers. Runs pinned pytest or imports main.py, app.py or server.py offline with Python 3.11. Run only on trusted PRs.':check==='api'?'Checks one exact version change for removed enum aliases and unused fixture parameters. Tests candidate edits with project tests when available.':check==='help'?'Tests one CLI entry point. Recognized services and downloaders use local HTTP checks.':'Runs the project’s pytest suite offline inside a disposable container.'}</span></div>
      {check!=='api'&&check!=='forward'&&<label className="nearby"><input type="checkbox" checked={nearest} disabled={busy} onChange={e=>setNearest(e.target.checked)}/> Allow nearby downgrades if needed. Protected pins stay fixed.</label>}
      <div className="pr-note"><button type="button" disabled={busy} onClick={()=>{setPull(check==='forward'?'https://github.com/Lxcasx/video-image-extractor/pull/3':check==='help'?sample:check==='api'?autoSample:'https://github.com/Reddan/checkpointer/pull/2');setKeep(check==='help'?'click':'')}}>Load example PR</button>
      <button className="primary" disabled={busy}>{busy?'Reviewing…':'Run on AWS'}<ArrowRight size={17}/></button></div>
    </form>
    <Library runs={runs} clear={()=>{setRuns([]);try{localStorage.removeItem(historyKey)}catch{}}}/></div>
    {!busy&&<div className="pr-links">
      {[[Network,'?example=104','Open saved failure graph + MAP'],[ChartNoAxesColumn,'/benchmark.html','20-PR benchmark'],[Terminal,'/complexity.html','Project complexity'],[CirclePlay,'/walkthrough.mp4','Watch walkthrough']].map(([Icon,url,title])=><a key={url} href={url}><Icon size={17}/>{title}<ArrowUpRight size={14}/></a>)}</div>}
    {!busy&&!job&&<a className="experiment-link" href="/forward.html">Forward repairs on public PRs <ArrowUpRight size={15}/></a>}
    {!busy&&!job&&<a className="experiment-link" href="/repairs.html">Earlier downgrade experiments <ArrowUpRight size={15}/></a>}
    {busy&&<div className="pr-progress"><span role="status">{job?.stage||'Resolving GitHub commits'}</span> · <Timer start={startTime}/> · Keep this link to resume</div>}
    {error&&<p className="pr-paper" role="alert">Review unavailable · {error}</p>}
    {job?.state==='done'&&<Evidence job={job} saved={saved}/>}
    {job && job.state!=='running' && (saved||job.impact) && <ImpactGraph key={job.revision.sha} job={job} saved={saved}/>}
    <Pipeline job={job} busy={busy}/>
  </div>
}
