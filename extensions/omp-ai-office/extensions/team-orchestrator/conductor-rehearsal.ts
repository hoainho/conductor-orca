import {execFileSync} from "node:child_process"
import {fileURLToPath} from "node:url"
import {Controller,type Ports} from "./controller.ts"
import {assert,type Candidate,type Binding,type Task} from "./policy.ts"

type Pick = {selector:string, provider:string, vendor:string, role:string, allowed:boolean,
  remaining:number|null, against?:string|null, considered?:{selector:string,allowed:boolean,reason:string|null}[]}
type Picks = {schema_version:1,mode:"rehearsal",producer:Pick,reviewer:Pick,verifier:Pick}

const expected = {
  producer:{selector:"anthropic/claude-haiku-5-5:medium",provider:"anthropic",vendor:"anthropic",role:"implement"},
  reviewer:{selector:"openai-codex/gpt-6.2-sol:medium",provider:"openai-codex",vendor:"openai",role:"review"},
  verifier:{selector:"openai-codex/gpt-6.2-sol:medium",provider:"openai-codex",vendor:"openai",role:"verify"}
} as const

// This gate is solely a fixture adapter to the existing picker: the only
// accepted input is its three exact synthetic selections. It cannot authorize
// any real provider, task, account, credential, repository, or worker.
export function readPicks():Picks {
  const file=fileURLToPath(new URL("../../scripts/conductor-fixture.py", import.meta.url))
  return JSON.parse(execFileSync("python3",["-I","-B",file],{encoding:"utf8",timeout:5000,maxBuffer:64000}))
}

export function validatePicks(p:Picks) {
  assert(p?.schema_version===1&&p.mode==="rehearsal","rehearsal")
  for (const key of ["producer","reviewer","verifier"] as const) {
    const row=p[key], want=expected[key]
    assert(row?.allowed===true && row.selector===want.selector && row.provider===want.provider &&
      row.vendor===want.vendor && row.role===want.role && typeof row.remaining==="number" &&
      Number.isFinite(row.remaining) && row.remaining>0 && row.remaining<=1,"conductor policy")
  }
  assert(p.reviewer.against===p.producer.selector && p.verifier.against===p.producer.selector &&
    p.reviewer.vendor!==p.producer.vendor && p.verifier.vendor!==p.producer.vendor,"conductor independence")
  assert(p.producer.considered?.some(x=>x.selector.startsWith("minimax-code/") && x.allowed===false),"conductor policy")
}

export function rehearsal(p=readPicks()):Controller {
  validatePicks(p)
  const task:Task={project:"synthetic",id:"hello",base:"fixture-v1",objective:"Write the fixed sample greeting",
    scope:"one synthetic JSON file",owner:"fixture",nonGoals:["no live provider or repository"],
    criteria:["exact greeting"],dependencies:[],files:["welcome.json"],tools:[],risks:[],budget:2,
    candidates:[{role:"junior",effort:"medium"}],approvals:[],checks:["exact-json"]}
  const binding=(c:Candidate):Binding=>{
    assert(c.effort==="medium" && ["junior","review"].includes(c.role),"conductor policy")
    const row=c.role==="junior"?p.producer:p.reviewer
    return {provider:row.provider,id:row.selector.split("/")[1].split(":")[0],
      family:c.role==="junior"?"Haiku":"Sol",api:"fixture",url:"fixture",
      evidence:"synthetic Conductor pick",billing:"mock",efforts:["medium"],verified:true,quota:true}
  }
  const ports:Ports={binding,version:"conductor-rehearsal/1",persist(){},
    authorize(t,c){return t.id===task.id && (c==="verify" || typeof c!=="string" &&
      c.effort==="medium" && ["junior","review"].includes(c.role))},
    async judge(){throw Error("no judge needed for one fixture candidate")},
    async worker(c,t,a,s,d){assert(d && !s.aborted && t.id===task.id,"permission")
      return {receipt:d,text:c.role==="review"?"PASS "+d.digest:'{"greeting":"Hello"}',usage:{tokens:0,cost:0}}},
    async verify(t,a,s){assert(!s.aborted && t.id===task.id,"permission")
      return [{name:"exact-json",exit:a==='{"greeting":"Hello"}'?0:1,log:"synthetic exact comparison"}]}}
  return new Controller(task,ports)
}
