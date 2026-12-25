import {Client} from '@modelcontextprotocol/sdk/client/index.js'
import {StdioClientTransport} from '@modelcontextprotocol/sdk/client/stdio.js'
import path from 'node:path'
import {createHash} from 'node:crypto'
const [root,query,...scripts]=process.argv.slice(2)
if(!root||!query||!scripts.length)throw Error('Usage: node benchmark/session.js ROOT SYMBOL CLI_JS [CLI_JS...]')
const requests=[
 ['find_symbol',{target:query}],
 ['get_callers',{target:query}],
 ['get_token_optimized_context',{task:query,budget:800}],
 ['analyze_change_impact',{target:query}],
 ['get_dependencies',{target:query}]
]
const median=a=>[...a].sort((a,b)=>a-b)[Math.floor(a.length/2)]
for(const script of scripts){
 const client=new Client({name:'reknit-map-timing',version:'1'})
 const t=performance.now()
 await client.connect(new StdioClientTransport({command:process.execPath,args:[path.resolve(script),'mcp','--root',path.resolve(root)]}))
 try{
  const times=[],digests=new Set()
  for(let i=0;i<6;i++){
   const run=[],hash=createHash('sha256')
   for(const [name,args] of requests){
    const start=performance.now()
    const r=await client.callTool({name,arguments:args})
    if(r.isError)throw Error(r.content[0].text)
    run.push(+(performance.now()-start).toFixed(2))
    const data=JSON.parse(r.content[0].text)
    if(name==='find_symbol'&&!data.result.length)throw Error('Missing benchmark symbol')
    hash.update(r.content[0].text)
   }
   digests.add(hash.digest('hex'))
   times.push(run)
  }
  console.log(JSON.stringify({node:process.version,query,totalMs:Math.round(performance.now()-t),digest:[...digests],firstRoundMs:times[0],warmMedianMs:median(times.slice(1).flat()),rounds:times}))
 }finally{await client.close()}
}
