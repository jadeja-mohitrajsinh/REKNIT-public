import React, {useEffect, useRef, useState} from 'react'
import {ArrowRight, Download, RotateCw} from 'lucide-react'
import capture from '../evidence/speaches-startup.json'
import login from '../evidence/frozen-login.json'
import jinja from '../evidence/frozen-jinja.json'
import './startup-evidence.css'

const repo = 'https://github.com/speaches-ai/speaches'

async function request(api, body, signal) {
  const res = await fetch(api+'/v1/reviews', {method:'POST', signal, redirect:'error',
    cache:'no-store', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)})
  if (!res.headers.get('content-type')?.includes('application/json')) throw new Error('The AWS review endpoint is unavailable.')
  const data = await res.json()
  if (!res.ok || data.state==='error') throw new Error(data.error || 'The worker stopped before verification.')
  return data
}

function Logs({record, label}) {
  const passed = record.status==='healthy' && record.health===200
  return <article>
    <span>{label} · {record.seconds}s</span>
    <strong className={passed?'ok':''}>{passed?'GET /health · 200 OK':
      record.status==='reproduced'?'TypeError · unexpected keyword ‘type’':
      record.status==='timeout'?'Startup timed out':'Startup failed'}</strong>
    <details><summary>{label} log</summary><pre>{record.log}</pre></details>
  </article>
}

function Control({data,good,name}) {
  const broken=data['2.1.0']
  const findings=broken.checks.filter(x=>x.baseline.status==='Import missing')
  return <article>
    <a href={data.issue} target="_blank" rel="noreferrer">{name} ↗</a>
    <strong>{findings.length ? 'Detected at '+findings.map(x=>x.file+':'+x.line).join(', ') : 'Missed by the scanner'}</strong>
    {findings.length>0 && <code>{findings[0].symbol}</code>}
    <p>{data.package} 2.1.0 · {broken.exit?'Failed':'Passed'}</p>
    <p>{data.package} {good} · {data[good].log.trim()} · {data[good].summary.issues} issues flagged</p>
    <details><summary>Probe and failure</summary><pre>{data.probe+'\n'+broken.log}</pre></details>
  </article>
}

export default function StartupEvidence({api}) {
  const dialog=useRef(null)
  const current=useRef(null)
  const [result,setResult]=useState(capture)
  const [stage,setStage]=useState('')
  const [error,setError]=useState('')
  const [seconds,setSeconds]=useState(0)
  useEffect(()=>()=>current.current?.abort(),[])

  async function rerun(){
    if (current.current) return
    const controller = new AbortController()
    current.current=controller
    const start=Date.now()
    setSeconds(0)
    setError('')
    setStage('Requesting an isolated AWS worker')
    const tick=setInterval(()=>setSeconds(Math.floor((Date.now()-start)/1000)),1000)
    const timeout=setTimeout(()=>controller.abort(),18*60*1000)
    try {
      const job=await request(api,{experiment:'speaches-678'},controller.signal)
      if (!job.id) throw new Error('Worker did not return a review ID.')
      let data=job
      while (data.state==='running'){
        setStage(data.stage || 'Waiting for CodeBuild')
        await new Promise(resolve=>setTimeout(resolve,4500))
        data=await request(api,{id:job.id},controller.signal)
      }
      const r=data.report
      if (data.state!=='done' || r?.case!==capture.case || r.sha!==capture.sha ||
          r.gradio!==capture.gradio || r.origin!=='AWS CodeBuild' || !r.before || !r.after)
        throw new Error('The worker returned a different or incomplete experiment.')
      setResult(r)
    } catch(e) {
      setError((controller.signal.aborted?'Review timed out.':e.message)+' No new verdict. The previous result is still shown.')
    } finally {
      clearInterval(tick);clearTimeout(timeout);current.current=null;setStage('')
    }
  }
  return <section className="startup-strip">
    <span>Can a one-line change restore a broken UI?</span>
    <button onClick={()=>dialog.current.showModal()}>Try Speaches #678 <ArrowRight size={16}/></button>
    <dialog className="startup" aria-labelledby="startup-title" ref={dialog}>
      <div className="startup-top">
        <a href={repo+'/issues/678'} target="_blank" rel="noreferrer">Speaches #678 ↗</a>
        <button autoFocus aria-label="Close startup report" onClick={()=>dialog.current.close()}>Close</button>
      </div>
      <h2 id="startup-title">{result.verified?'Removing one argument restored startup':'Startup repair unverified'}</h2>
      <p>{result===capture?'Saved':'Fresh'} {result.origin} run · {new Date(result.started).toLocaleString()} · Gradio {result.gradio}</p>
      <a href={repo+'/blob/'+result.sha+'/'+result.file+'#L'+result.line} target="_blank" rel="noreferrer">
        audio_chat.py:{result.line} · {result.sha.slice(0,12)} ↗</a>
      <pre className="startup-diff">{result.diff.split('\n').filter(l=>!l.startsWith('---')&&!l.startsWith('+++')).map((l,i)=>
        <span key={i} className={l.startsWith('-')?'removed':''}>{l}</span>)}</pre>
      <div className="startup-grid"><Logs label="Before" record={result.before}/><Logs label="After" record={result.after}/></div>
      <p>{result.scope}</p>
      <div className="startup-actions">
        <button className="primary" onClick={rerun} disabled={!!stage}><RotateCw size={15}/>Rerun on AWS</button>
        <a href={'data:application/json;charset=utf-8,'+encodeURIComponent(JSON.stringify(result,null,2))} download="speaches-678.json"><Download size={15}/> Export JSON</a>
      </div>
      <p role="status">{stage?stage+' · '+seconds+'s elapsed. Keep this tab open.':'A rerun starts one billable CodeBuild job with a 12-minute build limit.'}</p>
      {error && <p role="alert">{error}</p>}
      <details className="controls-evidence">
        <summary>Beyond Speaches · Two independent regressions</summary>
        <p>Saved local Docker results · scanner frozen at 21f77e3. Both version pairs were selected manually. Each probe covers only the operation shown.</p>
        <div className="startup-grid">
          <Control data={login} name="Flask-Login 0.5.0" good="2.0.3"/>
          <Control data={jinja} name="Jinja2 2.11.3" good="2.0.1"/>
        </div>
      </details>
    </dialog>
  </section>
}
