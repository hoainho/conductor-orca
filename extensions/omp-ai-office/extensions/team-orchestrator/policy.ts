export const roles = {
  intake:["minimax","M3","high"], explorer:["minimax","M3","high"],
  implement:["minimax","M3","high"], junior:["claude","Haiku","medium"],
  plan:["claude","Sonnet","medium"], integrate:["claude","Sonnet","high"],
  architect:["claude","Opus","high"], design:["claude","Opus","medium"],
  specialist:["claude","Fable","high"], review:["codex","Sol","medium"],
  deep:["codex","Sol","high"], audit:["codex","Astra","high"], critical:["codex","Astra","xhigh"]
} as const
export type Role=keyof typeof roles
export type Binding={provider:string,id:string,api:string,url:string,family:string,
  evidence:string,billing:string,efforts:string[],verified:boolean,quota:boolean}
export type Candidate={role:Role,effort:string}
export type Task={project:string,id:string,base:string,objective:string,scope:string,nonGoals:string[],
  owner:string,criteria:string[],dependencies:string[],files:string[],tools:string[],risks:string[],
  budget:number,candidates:Candidate[],approvals:string[],checks:string[]}
export function assert(ok:unknown,msg="denied"):asserts ok { if(!ok)throw Error(msg) }
export function resolve(c:Candidate,b:Binding,approved=false){
  assert(Object.hasOwn(roles,c.role),"role")
  const [pool,family,min]=roles[c.role]
  assert(b?.verified===true && b.quota===true && b.family===family &&
    [b.id,b.provider,b.api,b.evidence,b.billing,b.url].every(x=>typeof x==="string" && x.length>0 && x!=="unknown"),"capability")
  assert((c.effort===min || (min==="medium" && c.effort==="high")) &&
    b.efforts.includes(c.effort),"effort")
  assert(!["critical","specialist"].includes(c.role)||approved,"exception")
  return {pool,model:b.provider+"/"+b.id,requestedEffort:c.effort,resolvedEffort:c.effort,
    providerValue:"unknown",actualEffort:"unknown",resolutionReason:"role and verified capability",capabilityEvidence:b.evidence}
}
export function graph(tasks:Task[],required:string[]){
  const pending=new Map(tasks.map(t=>[t.id,t]))
  assert(pending.size===tasks.length && required.every(x=>tasks.some(t=>t.criteria.includes(x))),"coverage")
  const order:string[]=[]
  while(pending.size){
    const ready=[...pending.values()].find(t=>t.dependencies.every(d=>order.includes(d)))
    assert(ready,"cycle or missing dependency")
    order.push(ready.id);pending.delete(ready.id)
  }
  return order
}
export class Slots {
  counts=new Map<string,number>()
  take(role:Role|"jev",writer=false){
    const keys=role==="jev"?["jev"]:["root",roles[role][0]]
    if(role!=="jev" && /Opus|Fable/.test(roles[role][1])) keys.push("premium")
    if(writer)keys.push("writer")
    const limits:Record<string,number>={root:3,claude:2,minimax:2}
    assert(keys.every(k=>(this.counts.get(k)||0)<(limits[k]||1)),"busy")
    for(const k of keys)this.counts.set(k,(this.counts.get(k)||0)+1)
    let released=false
    return ()=>{if(!released) for(const k of keys)this.counts.set(k,this.counts.get(k)!-1); released=true}
  }
}
