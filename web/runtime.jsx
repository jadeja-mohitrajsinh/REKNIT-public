import React, {useState} from 'react'
import matrix from '../evidence/indirect-locked.json'
import './runtime.css'

const reports = import.meta.glob('../evidence/runtime/*_{break,safe}.json', {eager:true, import:'default'})
const locks = import.meta.glob('../evidence/indirect/env-*.json', {eager:true, import:'default'})
const incidents = matrix.cases.filter(c => c.expect === 'break')
const data = c => reports['../evidence/runtime/'+c.id+'.json']
const count = (type, status) => matrix.cases.filter(c => c.expect === type && data(c)?.status === status).length
const download = text => 'data:text/plain;charset=utf-8,' + encodeURIComponent(text)
const label = s => s.split('==')[0]

export default function Runtime(){
  const [id, pick] = useState(location.hash.slice(1))
  const selected = matrix.cases.find(c => c.id === id) || incidents[0]
  const chain = selected.id.split('_')[0]
  const pins = locks['../evidence/indirect/env-'+chain+'.json']
  const lock = version => Object.entries(pins[version].pins).map(([k,v]) => k+'=='+v).join('\n')+'\n'
  const code = selected.imports+'\n'+selected.operation+'\n'
  const report = data(selected)
  const broken = report.status === 'regression'
  const trace = report.after?.stack || []
  const [copied, setCopied] = useState('')
  const command = 'npx reknit replay app.py --before before.txt --after after.txt --python 3.11'
  function open(next){
    pick(next)
    history.replaceState(null,'','#'+next)
    setCopied('')
  }
  return <main className="frame runs">
    <div className="runs-lead">
      <div><small>PYTHON 3.11　/　RECORDED DOCKER RUNS</small>
        <h1>What broke after the upgrade?</h1>
        <p>Compare the same Python operation in two environments. Only one package changes.</p>
        <p><a className="live-link" href="/workspace">Review a GitHub repository →</a></p>
        <a href="/project">Try a project · Repair a broken sales report →</a>
      </div>
      <div className="tally"><span><b>{count('break','regression')}/8</b> failures reproduced</span><span><b>{count('safe','passed')}/8</b> controls passed</span></div>
    </div>
    <div className="runs-grid">
      <div className="chains" aria-label="Library chains">
        {incidents.map(c=><button key={c.id} aria-pressed={c.dep===selected.dep} onClick={()=>open(c.id)}>
          <strong>{label(c.caller)}</strong><span> → {c.dep}</span></button>)}
      </div>
      <article className="run">
        <div className="run-head">
          <h2>{selected.caller.replace('==',' ')} <span> / {selected.dep}</span></h2>
          <div>{['break','safe'].map(t=><button key={t} aria-pressed={selected.expect===t} onClick={()=>open(chain+'_'+t)}>{t==='break'?'Reported break':'Safe control'}</button>)}</div>
        </div>
        <div className="run-pair">{['before','after'].map((phase,i)=>
          <div key={phase} className={report[phase]?.exit===0?'ok':'fail'}>
            <small>{phase.toUpperCase()}</small>
            <strong>{selected.dep} {i?selected.next:selected.old}</strong>
            {report[phase]?.exit===0?'Passed':broken?'Failed':'Unknown'}
          </div>)}</div>
        <pre className="run-code">{code.trimEnd().split('\n').map((line,i)=><div key={i}><span>{i+1}</span>{line}</div>)}</pre>
        <div aria-live="polite">
          {broken ? <><p className="exception">{report.after.exception}</p>
          <details><summary>Traceback · {trace.length} frames</summary>{trace.map((f,i)=><div key={i}><code>{f.file.split('/').pop()==='app.py'?'app.py':f.file}:{f.line}</code></div>)}</details>
          <p>Last passing version in this comparison <strong>{selected.dep}=={selected.old}</strong></p></> :
          <p>{report.status==='passed'?'This operation passed in both environments. Other application behavior remains untested.':report.reason}</p>}
        </div>
        <div className="run-meta"><a href={selected.source} target="_blank" rel="noreferrer">Public incident ↗</a> · {report.runner} · {report.seconds.toFixed(1)} s · wheel checks passed</div>
        <details className="reproduce"><summary>Reproduce locally with REKNIT</summary>
          <p>Download all three files into one folder. Review the script first. Run the command there with Node 20+, uv and Docker.</p>
          <div>{[['app.py',code],['before.txt',lock(selected.old)],['after.txt',lock(selected.next)]].map(([name,text])=><a key={name} download={name} href={download(text)}>{name} ↓</a>)}</div>
          <code>{command}</code>
          <button onClick={async()=>{try{await navigator.clipboard.writeText(command);setCopied('Copied')}catch{setCopied('Select the command to copy')}}}>{copied||'Copy command'}</button>
        </details>
      </article>
    </div>
    <p className="run-note">Each result comes from a supplied example run offline in Docker. This page displays saved evidence. For version repair planning, open <a href="/cases">case analysis</a>.</p>
  </main>
}
