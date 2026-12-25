import React, {useState} from 'react'
import {ArrowRight, Box, FileCode2, CircleX, CircleCheck, ShieldCheck} from 'lucide-react'
import './failure-graph.css'

function describeError(error){
  const required=error.match(/([\w.]+)\(\) missing \d+ required positional argument[s]?: ['"]([^'"]+)['"]/)
  if(required) return 'The call to '+required[1]+'() omitted the required argument “'+required[2]+'”.'
  const keyword=error.match(/unexpected keyword argument ['"]([^'"]+)['"]/)
  if(keyword)return 'The installed API rejected the keyword “'+keyword[1]+'”.'
  return error || 'The selected check returned a nonzero exit code.'
}

export default function FailureGraph({report:r,line}){
  const site=r.location
  const verified=r.patch?r.trials.at(-1):null
  const [mode,setMode]=useState('head')
  const [selected,select]=useState(0)
  const repaired=mode==='repair'
  const check=repaired?verified.check:r.after.check
  const items=[...new Set([...(site.chain||[]),...(r.trigger?[r.trigger]:[])])]
  const error=r.after.check.error||site.detail
  const changes=verified?.changes||[]
  const nodes=[{
    title:site.file.split('/').at(-1)+':'+site.line,
    type:'Caller',icon:FileCode2,sub:site.source||site.symbol||'Source frame',
    body:<><a href={line}>{site.file}:{site.line} ↗</a><pre>{site.source||site.symbol||site.detail}</pre>
      {site.dependency_frame&&<div>Last dependency frame · {site.dependency_frame}</div>}</>
  },...items.map(name=>{
    const diff=r.changes.find(x=>x.name===name)
    const fix=changes.find(x=>x.name===name)
    const held=r.protected.includes(name)
    const version=diff?.after||fix?.before||site.versions?.[name]
    const source=site.dependency_frame?.split('/')[0]?.replaceAll('_','-').toLowerCase()===name
    return {title:name,type:held?'Protected':fix&&repaired?'Updated':'Dependency',icon:held?ShieldCheck:Box,
      sub:(repaired?fix?.after:null)||version||(diff?.before?'Removed in PR':'Version unknown'),
      body:<><strong>{name} · {diff?.kind||'Traceback module'}</strong>
        <p>Base {diff?.before||(!diff&&version)||'—'} → PR {version||'—'}{verified?' → Repair '+(fix?.after||version||'—'):''}</p>
        {source&&<div>Last dependency frame · {site.dependency_frame}</div>}
        {held&&<div>REKNIT kept the PR version fixed during repair trials.</div>}
        {version&&<a href={'https://pypi.org/project/'+encodeURIComponent(name)+'/'+encodeURIComponent(version)+'/'}>Review release on PyPI ↗</a>}</>}
  }),{title:repaired?'Passed':'Failed',type:'Check',icon:repaired?CircleCheck:CircleX,
      sub:repaired?'Exit 0':(error||'Exit '+check.exit).split(':')[0],
      body:<><strong>{repaired?'Verified only for the selected command':describeError(error)}</strong><pre>{check.error||check.summary||'Exit '+check.exit}</pre></>}]
  return <section className={'failure-map '+(repaired?'fixed':'broken')} aria-label="Failure graph">
    <div className="pr-between"><h3>Failure graph</h3>
      {verified&&<div className="map-toggle">{[['head','PR head'],['repair','Verified repair']].map(([key,title])=>
        <button key={key} aria-pressed={mode===key} onClick={()=>setMode(key)}>{title}</button>)}</div>}
    </div>
    <p>{repaired?verified.steps.join(' → ')+'. The original check now passes.':describeError(error)}</p>
    <div className="trace-nodes">{nodes.map(({icon:Icon,type,title,sub},i)=>
      <React.Fragment key={i}>
        {!!i&&<ArrowRight className="map-edge" size={16} aria-hidden="true"/>}
        <button aria-pressed={selected===i} onClick={()=>select(i)}>
          <small><Icon size={15}/>{type}</small><b>{title}</b><code title={sub}>{sub}</code>
        </button>
      </React.Fragment>)}</div>
    <div className="map-detail" aria-live="polite">{nodes[selected].body}</div>
    <small>Traceback modules appear in order, followed by the protected upgrade if absent. {repaired?'Versions reflect the passing candidate.':'Select a node to inspect the evidence.'}</small>
  </section>
}
