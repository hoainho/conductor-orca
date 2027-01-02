import {openSync,closeSync,fsyncSync,writeFileSync,linkSync,unlinkSync,readFileSync,lstatSync,readdirSync} from "node:fs"
import {randomUUID} from "node:crypto"
import {dirname,basename} from "node:path"
import {assert} from "./policy.ts"
import type {State} from "./controller.ts"

// Each checkpoint is immutable. An exclusive hard link fences competing sessions
// before dispatch. Interrupted temp files never count as committed checkpoints.
export function journal(path:string) {
  let generation=0
  let prior:State|undefined
  const next=()=>path+"."+String(generation+1)+".json"
  const prefix=basename(path)+"."
  const records=readdirSync(dirname(path)).filter(file=>file.startsWith(prefix)&&/^\d+\.json$/.test(file.slice(prefix.length)))
    .map(file=>({file,n:Number(file.slice(prefix.length,-5))})).sort((a,b)=>a.n-b.n)
  for (const record of records) {
    assert(record.n===generation+1 && Number.isSafeInteger(record.n) && record.file===prefix+record.n+".json","checkpoint")
    const file=next()
    assert(lstatSync(file).isFile(),"checkpoint")
    prior=JSON.parse(readFileSync(file,"utf8"))
    generation++
  }
  function persist(state:State){
    const temp=path+"."+randomUUID()+".tmp"
    const fd=openSync(temp,"wx",0o600)
    try{
      try{writeFileSync(fd,JSON.stringify(state));fsyncSync(fd)} finally{closeSync(fd)}
      linkSync(temp,next())
      generation++
      const dir=openSync(dirname(path),"r")
      try{fsyncSync(dir)}finally{closeSync(dir)}
    }finally{unlinkSync(temp)}
  }
  return {prior,persist}
}
