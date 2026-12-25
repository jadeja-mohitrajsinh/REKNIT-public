import React, {useState} from 'react'
import run from '../examples/restaurant/results.json'
import script from '../examples/restaurant/app.py?raw'
import baseline from '../examples/restaurant/baseline.txt?raw'
import upgrade from '../examples/restaurant/upgrade.txt?raw'
import forward from '../examples/restaurant/forward.txt?raw'
import './project.css'

const files = {'app.py':script,'baseline.txt':baseline,'upgrade.txt':upgrade,'forward.txt':forward}
const choices = {
  upgrade: ['Inspect the failure','SQLAlchemy 2.0.0 · pandas 1.5.3'],
  baseline: ['Keep pandas 1.5.3','Roll back SQLAlchemy to 1.4.46'],
  forward: ['Keep SQLAlchemy 2.0.0','Upgrade pandas to 2.0.0'],
}
const money = cents => (cents/100).toLocaleString('en-US',{style:'currency',currency:'USD'})
const error = run.reports.upgrade.after
const line = error.stack.filter(f=>f.file.endsWith('app.py')).at(-1).line
const source = error.stack.at(-1)
const totals = rows => [rows.reduce((s,r)=>s+r[1],0),rows.reduce((s,r)=>s+r[2],0)]

export default function Sales(){
  const [mode, set] = useState(Object.hasOwn(choices,location.hash.slice(1)) ? location.hash.slice(1) : 'upgrade')
  const rows = run.rows[mode]
  const [checks, amount] = totals(run.rows.baseline)
  const [copied, copy] = useState('')
  const command = 'npx reknit replay app.py --before baseline.txt --after '+(mode==='forward'?'forward':'upgrade')+'.txt --python 3.11'
  const reply = 'The sales report fails at app.py:'+line+' with pandas 1.5.3 and SQLAlchemy 2.0.0. '+error.exception+
    '. '+(rows? choices[mode][1]+'. The example reproduced '+checks+' checks and '+money(amount)+' in sales on Python 3.11.':'Both packages installed successfully. Reproduce with the attached example.')+' '+location.href
  return <main className="frame runs sales">
    <small>PROJECT WALKTHROUGH　/　PYTHON 3.11　/　RECORDED DOCKER RUNS</small>
    <h1>Restore the daily sales report</h1>
    <p>A SQLAlchemy upgrade stopped a restaurant’s reporting job. Pick a package to keep and compare the results from the same SQLite query.</p>
    <p className="run-note">Sample project based on <a href="https://github.com/pandas-dev/pandas/issues/51015">pandas #51015</a> and <a href={run.source}>public restaurant bills</a>. All three environments passed <code>uv pip check</code>.</p>
    <div className="sales-grid">
      <div className="choices">
        {Object.entries(choices).map(([key,[title,sub]])=><button key={key} aria-pressed={mode===key} onClick={()=>{
          history.replaceState(null,'','#'+key);set(key);copy('')
        }}><strong>{title}</strong><span>{sub}</span></button>)}
        <div className="target"><small>EXPECTED OUTPUT</small><strong>{money(amount)}</strong>{checks} checks · {run.rows.baseline.length} days of the week</div>
      </div>
      <article className="run" aria-live="polite">
        <small>{rows?'PASSED · SALES TOTALS MATCH':'FAILED · NO REPORT GENERATED'}</small>
        <h2>{rows?choices[mode][1]:'The database call failed'}</h2>
        {!rows ? <>
          <pre className="run-code">{script.split('\n').slice(line-2,line).map((s,i)=><div key={i}><span>{line-1+i}</span>{s}</div>)}</pre>
          <p className="exception">{error.exception}</p>
          <p>At app.py:{line}, pandas calls an execution method that SQLAlchemy 2.0 removed. The job stops before it can return any rows.</p>
          <a href={'https://github.com/pandas-dev/pandas/blob/v1.5.3/'+source.file+'#L'+source.line}>Inspect {source.file}:{source.line} ↗</a>
        </> : <>
          <pre className="run-code">{upgrade.trim().split('\n').filter(pin=>!files[mode+'.txt'].split('\n').includes(pin)).map(pin=>'- '+pin+'\n+ '+files[mode+'.txt'].split('\n').find(x=>x.startsWith(pin.split('==')[0]+'==')))}</pre>
          <table><thead><tr><th>Day</th><th>Checks</th><th>Sales</th></tr></thead>
            <tbody>{rows.map(([day,count,cents])=><tr key={day}><td>{day}</td><td>{count}</td><td>{money(cents)}</td></tr>)}</tbody>
            <tfoot><tr><th>Total</th><th>{totals(rows)[0]}</th><th>{money(totals(rows)[1])}</th></tr></tfoot></table>
          <p>Each day matched the independent count and sum from the input data. Seven other pins stayed fixed. Only this report was tested.</p>
        </>}
        <button className="primary" onClick={async()=>{try{await navigator.clipboard.writeText(reply);copy('Copied')}catch{copy('manual')}}}>{copied==='Copied'?'Copied':'Copy issue reply'}</button>
        {copied==='manual' && <textarea readOnly value={reply} aria-label="Issue reply"/>}
        <details className="reproduce"><summary>Run the project locally</summary>
          <p>Save these files in one folder. Review the example, then run it with Node 20+, uv and Docker. {mode==='forward'?'Compare the original and repaired outputs.':'The first run tests the rollback version. The second reproduces the failure.'}</p>
          {Object.entries(files).map(([name,text])=><a key={name} download={name} href={'data:text/plain;charset=utf-8,'+encodeURIComponent(text)}>{name} ↓</a>)}
          <code>{command}</code>
        </details>
      </article>
    </div>
  </main>
}
