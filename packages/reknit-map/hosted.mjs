// CodeBuild runs this entrypoint inside an offline container, never in the checkout.
import {openMap, testFile} from './dist/index.js'
const map=await openMap('/source')
const graph=map.graph
const symbols=new Map(graph.symbols.map(s=>[s.id,s]))
const files=graph.files
const rank=new Map(files.map(file=>[file,0]))
const relations=[],seen=new Set()
for(const e of graph.edges){
 if(!['imports','calls','inherits'].includes(e.kind))continue
 const target=symbols.get(e.to)
 const dest=target?.file??e.to
 if(!rank.has(dest)&&!dest.startsWith('external:'))continue
 if(!target&&e.kind==='calls'&&dest.startsWith('external:'))continue
 const caller=symbols.get(e.from)
 const key=JSON.stringify([e.file,e.line,dest,e.kind,e.name])
 if(seen.has(key))continue
 seen.add(key)
 relations.push([e.file,dest,e.kind,e.line,e.name.slice(0,140),caller?.name??'',target?.name??'',target?.line??0,e.confidence])
 if(rank.has(dest))rank.set(dest,rank.get(dest)+1)
}
const sorted=files.slice().sort((a,b)=>rank.get(b)-rank.get(a))
const focus=process.argv[2]
if(rank.has(focus))sorted.unshift(focus)
const selected=new Set([...new Set(sorted)].slice(0,500))
const links=relations.filter(([a,b])=>selected.has(a)&&(selected.has(b)||b.startsWith('external:')))
 .sort((a,b)=>Number(b.includes(focus))-Number(a.includes(focus))||Number(b[2]==='imports')-Number(a[2]==='imports'))
const defs=graph.symbols.filter(s=>selected.has(s.file)&&!['variable','parameter'].includes(s.kind))
 .sort((a,b)=>Number(b.file===focus)-Number(a.file===focus))
const result={version:1,revision:graph.revision,files:[...selected],tests:[...selected].filter(testFile),
 totals:{files:files.length,definitions:graph.symbols.filter(s=>!['variable','parameter'].includes(s.kind)).length,
 links:relations.length,warnings:map.overview().warningCount},
 links:links.slice(0,1800),symbols:defs.slice(0,1200).map(s=>[s.file,s.name.slice(0,120),s.line,s.kind,s.end])}
while(Buffer.byteLength(JSON.stringify(result))>390000){
 if(!result.links.length&&!result.symbols.length)throw Error('Map too large')
 result.links.length=Math.floor(result.links.length*.75)
 result.symbols.length=Math.floor(result.symbols.length*.75)
}
result.partial=result.totals.files>result.files.length||result.totals.links>result.links.length||result.totals.definitions>result.symbols.length
console.log(JSON.stringify(result))
