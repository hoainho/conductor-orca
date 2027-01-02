import {assert, graph, type Task} from "./policy.ts"
import type {State} from "./controller.ts"

export const ActionCatalog = {
  assign: {roles:["junior","implement"], tools:[]},
  verify: {roles:[],tools:[]},
  review: {roles:["review","audit"],tools:[]},
  repair: {roles:["junior","implement"],tools:[]}
} as const
export type Slice = {id:string, files:string[], criteria:string[], dependencies:string[]}
export type TaskContract = Task & {slices?:Slice[],decomposition?:"per-file"}
export type ResultContract = Omit<State,"artifact"> & {files:string[],quota:"unknown",handoffBytes:number,accounting:{reserved:number,unknown:number,settled:number,tokens:number|null,cost:number|null}}
export type Dispatch = {id:string, task:string, slice:string, attempt:number, revision:number,
  action:"assign"|"review"|"repair", digest:string, evidence:string[]}
export type Receipt = {id:string,task:string,attempt:number,revision:number,digest:string,jobId?:string,agentId?:string}

export function accept(expected:Dispatch, actual:Receipt|undefined, completed:string[]){
  assert(actual && actual.id===expected.id && actual.task===expected.task &&
    actual.attempt===expected.attempt && actual.revision===expected.revision &&
    actual.digest===expected.digest && !completed.includes(expected.id),"stale")
  completed.push(expected.id)
}

// Explicitly opt in only for independent outputs. Dependent slices need an explicit DAG.
export function decompose(request:TaskContract){
  const task=structuredClone(request)
  if(task.decomposition!==undefined){
    assert(task.decomposition==="per-file" && !task.slices,"coverage")
    task.slices=task.files.map((file,i)=>({id:"file-"+i,files:[file],criteria:task.criteria,dependencies:[]}))
    delete task.decomposition
  }
  return task
}

// No path interpretation by the model. Targets are exact, project-relative names.
export function plan(t:TaskContract):Task[] {
  assert(t.files.length && !t.tools.length && !t.dependencies.length,"permission")
  if (!t.slices) {
    assert(t.files.length===1 && /^[a-zA-Z0-9_-]+\.json$/.test(t.files[0]))
    return [t]
  }
  assert(t.slices.length && t.slices.length<=32 && t.files.length<=64)
  const owned=new Set<string>()
  const tasks=t.slices.map(({id,files,criteria,dependencies})=>{
    assert(typeof id==="string" && id.trim() && files.length && criteria.length &&
      criteria.every(c=>t.criteria.includes(c)) && Array.isArray(dependencies),"coverage")
    for(const f of files){
      assert(typeof f==="string" && t.files.includes(f) && f.split("/").every(seg=>/^[a-zA-Z0-9_-][a-zA-Z0-9_.-]*$/.test(seg)) &&
        !owned.has(f.toLowerCase()),"permission")
      const name=f.toLowerCase()
      for(const other of owned)assert(!name.startsWith(other+"/")&&!other.startsWith(name+"/"),"permission")
      owned.add(name)
    }
    return {...t,id,files,criteria,dependencies}
  })
  assert(owned.size===t.files.length && new Set(t.files).size===t.files.length,"coverage")
  return graph(tasks,t.criteria).map(id=>tasks.find(s=>s.id===id)!)
}

export function payload(text:string,files:string[]):Record<string,string>{
  assert(typeof text==="string" && Buffer.byteLength(text)>0 && Buffer.byteLength(text)<64000,"artifact")
  const value=JSON.parse(text)
  assert(value && typeof value==="object" && !Array.isArray(value) &&
    Object.keys(value).length===files.length && files.every(f=>Object.hasOwn(value,f) && typeof value[f]==="string"),"permission")
  return Object.fromEntries(files.map(f=>[f,value[f]]))
}
