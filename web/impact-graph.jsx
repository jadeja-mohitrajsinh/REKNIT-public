import React,{useEffect,useState} from 'react'
import {Network,ArrowRight,FileCode2,RotateCcw} from 'lucide-react'
import './impact.css'

const label=path=>path.replace(/^external:/,'')
const short=path=>label(path).split('/').at(-1)
function Explorer({map,revision,focus,saved,dependency}){
  const {files,links,symbols,tests,totals}=map
  const root=files.includes(focus)?focus:files[0]
  const [file,setFile]=useState(root)
  const [symbol,setSymbol]=useState('')
  const [query,search]=useState('')
  const [edge,inspect]=useState(null)
  const go=path=>{setFile(path);setSymbol('');inspect(null);search('')}
  if(!root)return <p>No supported source files indexed at this commit.</p>
  const source=(path,line)=>'https://github.com/'+revision.full_name+'/blob/'+revision.sha+'/'+path.split('/').map(encodeURIComponent).join('/')+(line?'#L'+line:'')
  const defs=symbols.filter(s=>s[0]===file)
  const def=defs.find(s=>s[1]+':'+s[2]===symbol)
  const incoming=links.filter(e=>e[1]===file&&(!def||e[6]===def[1]&&e[7]===def[2]))
  const outgoing=links.filter(e=>e[0]===file&&(!def||e[3]>=def[2]&&e[3]<=def[4]))
  const affected=new Set([file,...incoming.map(e=>e[0])])
  const reverse=new Map()
  for(const [from,to] of links){
    if(!reverse.has(to))reverse.set(to,[])
    reverse.get(to).push(from)
  }
  for(const path of affected)if(path!==file)for(const from of reverse.get(path)||[])affected.add(from)
  const impacted=tests.filter(t=>affected.has(t))
  const paths=[...new Set([...files,...links.map(e=>e[1])])]
  const matches=str=>str.toLowerCase().includes(query.toLowerCase())
  const hits=query?[...paths.filter(matches).map(p=>[p]),...symbols.filter(s=>matches(s[1]))].slice(0,12):[]
  const detail=edge||outgoing.find(e=>e[1]===dependency)||outgoing[0]||incoming[0]
  function side(title,edges,index){
    const groups=new Map()
    for(const e of edges){
      if(!groups.has(e[index]))groups.set(e[index],[])
      groups.get(e[index]).push(e)
    }
    return <div className="im-side"><strong>{title} · {groups.size}</strong>
      {groups.size===0&&<span>No indexed links</span>}
      {[...groups].map(([path,items])=><button key={path} type="button" title={path} onClick={()=>go(path)}>
        <b>{path===file?'Within this file':short(path)}</b>
        <span>{[...new Set(items.map(e=>e[2]))].join(', ')} · {items.length}</span>
      </button>)}
    </div>
  }
  return <>
    <div className="im-top"><strong><Network size={18}/> REKNIT MAP</strong>
      <span>{saved?'Saved commit map':'AWS commit map'} · {revision.sha.slice(0,8)}</span>
      <button onClick={()=>go(root)}><RotateCcw size={14}/> Reset view</button></div>
    <h3>Change impact</h3>
    <p>{files.length} of {totals.files} files · {symbols.length} of {totals.definitions} definitions · {links.length} of {totals.links} links · {totals.warnings} indexing warnings</p>
    <div className="im-tools">
      <input type="search" aria-label="Find file, import or symbol" placeholder="Find file, import or symbol" value={query} onChange={e=>search(e.target.value)}/>
      <select aria-label="Focus file" value={file} onChange={e=>go(e.target.value)}>{paths.map(p=><option key={p} value={p}>{label(p)}</option>)}</select>
      <select aria-label="Focus definition" value={symbol} onChange={e=>{setSymbol(e.target.value);inspect(null)}}><option value="">All definitions</option>
        {defs.map((s,i)=><option key={i} value={s[1]+':'+s[2]}>{s[1]} · L{s[2]}</option>)}</select>
    </div>
    {query&&<div className="im-hits">{!hits.length?'No indexed matches':hits.map(([p,name,line],i)=><button key={i} onClick={()=>{go(p);if(name)setSymbol(name+':'+line)}}>{name&&name+' · '}{label(p)}</button>)}</div>}
    <div className="im-flow" key={file+symbol}>
      {side('Used by',incoming,0)}<ArrowRight/>
      <div className="im-center"><FileCode2/><strong>{def?.[1]||short(file)}</strong>
        {file.startsWith('external:')?<span>External import</span>:<a href={source(file,def?.[2])} target="_blank" rel="noreferrer">{file} ↗</a>}
        <span>{affected.size-1} linked consumers · {impacted.length} potential tests</span>
      </div><ArrowRight/>{side('Uses',outgoing,1)}
    </div>
    {detail&&<div className="im-proof"><select aria-label="Inspect source link" value={links.indexOf(detail)} onChange={e=>inspect(links[Number(e.target.value)])}>
      {[...new Set([...outgoing,...incoming])].map(e=><option key={links.indexOf(e)} value={links.indexOf(e)}>{short(e[0])}:{e[3]} {e[2]} {e[4]}</option>)}
    </select><a href={source(detail[0],detail[3])} target="_blank" rel="noreferrer">{detail[0]}:{detail[3]} ↗</a>
      <span>{detail[5]||'Module'} {detail[2]} {detail[4]} · {detail[8]} confidence</span></div>}
    {!!impacted.length&&<div className="im-hits">{impacted.map(t=><button key={t} onClick={()=>go(t)}>{t}</button>)}</div>}
    <p>{map.partial&&'Partial map. Display limits reached. '}Select a neighbor to follow its links. Static imports and calls suggest which tests to run. Indexing warnings include unresolved dynamic calls and unsupported syntax. They indicate gaps in coverage. Test execution is reported separately.</p>
  </>
}

export default function ImpactGraph({job,saved=false}){
  const [snapshot,setSnapshot]=useState(null)
  const sha=job.revision?.sha
  useEffect(()=>{
    if(!saved||!sha||job.impact)return
    const ctl=new AbortController()
    fetch('/maps/'+sha+'.json',{signal:ctl.signal}).then(r=>r.json()).then(m=>{
      if(m.sha!==sha||m.repo!==job.revision.full_name)throw Error()
      setSnapshot(m)
    }).catch(()=>{if(!ctl.signal.aborted)setSnapshot({error:'Saved map unavailable.'})})
    return ()=>ctl.abort()
  },[saved,sha])
  const map=job.impact||snapshot
  useEffect(()=>{
    if(map&&window.location.hash==='#impact')document.getElementById('impact')?.scrollIntoView()
  },[!!map])
  if(!map&&!saved)return null
  return <section className="impact" aria-label="Repository impact graph" id="impact">
    {!map?'Loading commit map…':map.error?<p>{map.error}</p>:<Explorer key={sha} map={map} revision={job.revision} dependency={'external:'+job.report?.location?.chain?.[0]} focus={job.report?.location?.file} saved={saved}/>}
  </section>
}
