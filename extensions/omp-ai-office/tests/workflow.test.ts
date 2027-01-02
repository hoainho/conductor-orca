import test from "node:test"
import assert from "node:assert/strict"
import {mkdtempSync,readFileSync,writeFileSync,rmSync,mkdirSync} from "node:fs"
import {join} from "node:path"
import {tmpdir} from "node:os"
import {execFileSync,spawnSync} from "node:child_process"
import {Controller,hash,type Ports,type State} from "../extensions/team-orchestrator/controller.ts"
import {accept,plan,type TaskContract,type Dispatch} from "../extensions/team-orchestrator/contracts.ts"
import {journal} from "../extensions/team-orchestrator/journal.ts"
import {roles,Slots} from "../extensions/team-orchestrator/policy.ts"
import team from "../extensions/team-orchestrator/index.ts"

const contract:TaskContract={
 ...JSON.parse(readFileSync("fixtures/feature.json","utf8")),
 objective:"Publish a greeting function that trims surrounding spaces",scope:"two JS exports",nonGoals:["no network"],budget:7,
 checks:["node --test greet.test.mjs"],criteria:["trim spaces","public export"],files:["greet.mjs","index.mjs"],
 slices:[{id:"facade",files:["index.mjs"],criteria:["public export"],dependencies:["logic"]},
 {id:"logic",files:["greet.mjs"],criteria:["trim spaces"],dependencies:[]}]
}
function ports():Ports{
 return {version:"fixture",authorize:()=>true,persist(){},
 binding(c){const [provider,family]=roles[c.role];return {provider,family,id:family,url:"fixture",api:"fixture",evidence:"mock",billing:"mock",efforts:["medium","high"],verified:true,quota:true}},
 async judge(){return {choice:"c0",usage:{}}},
 async worker(c,t,a,s,d){return {receipt:d,text:d?.action==="review"?"PASS "+d.digest:JSON.stringify({[t.files[0]]:"hello"}),usage:{}}},
 async verify(){return [{name:"node --test greet.test.mjs",exit:0,log:"mock"}]}}
}
function temporary(t:test.TestContext){
 const dir=mkdtempSync(join(tmpdir(),"team-"))
 t.after(()=>rmSync(dir,{recursive:true,force:true}))
 return dir
}

test("isolated Git feature: dispatch, execute, review, repair, reverify, export, invalidate",async t=>{
 const root=temporary(t),repo=join(root,"repo"),tree=join(root,"candidate")
 mkdirSync(repo)
 const git=(cwd:string,...args:string[])=>execFileSync("git",args,{cwd,encoding:"utf8",timeout:5000}).trim()
 git(repo,"init","-q","-b","main")
 writeFileSync(join(repo,"index.mjs"),"export {}\n")
 writeFileSync(join(repo,"greet.mjs"),"// TODO\n")
 writeFileSync(join(repo,"greet.test.mjs"),'import assert from "node:assert/strict";import {greet} from "./index.mjs";assert.equal(greet("Example"),"Hi Example")\n')
 git(repo,"add",".")
 git(repo,"-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm","base")
 const task={...contract,base:git(repo,"rev-parse","HEAD")}
 git(repo,"worktree","add","-q","-b","fixture/feature",tree,task.base)
 const runTest=()=>spawnSync(process.execPath,["--test","greet.test.mjs"],{env:{PATH:process.env.PATH},cwd:tree,encoding:"utf8",timeout:5000})
 const red=runTest();assert.equal(red.status,1);assert.match(red.stdout,/does not provide an export/);console.log(JSON.stringify({red:red.stdout}))
 const log=journal(join(root,"run"))
 const p=ports(),order:string[]=[]
 let rejected!:State
 p.persist=s=>{log.persist(s);if(s.status==="failed")rejected=structuredClone(s)}
 p.worker=async(c,slice,artifact,signal,d)=>{
   assert(d)
   assert.equal(d.task,task.id)
   order.push(d.action+":"+slice.id)
   const review=d.action==="review"
   if(review)assert.equal(d.digest,hash([task.base,artifact]))
   const input=JSON.stringify({slice:slice.id,artifact,d,...(review?{tree,base:task.base}:{})})
   const worker=spawnSync(process.execPath,[review?"fixtures/reviewer.mjs":"fixtures/worker.mjs"],{input,encoding:"utf8",signal,timeout:5000})
   assert.equal(worker.status,0,worker.stderr)
   return {text:worker.stdout.trim(),usage:{},receipt:{...d,agentId:c.role,jobId:String(worker.pid)}}
 }
 p.verify=async(t,artifact)=>{
   const files=JSON.parse(artifact)
   assert.equal(git(tree,"rev-parse","HEAD"),task.base)
   for(const target of task.files)writeFileSync(join(tree,target),files[target])
   const result=runTest()
   const diff=git(tree,"diff","--no-ext-diff",task.base)
   assert.deepEqual(git(tree,"diff","--name-only",task.base).split("\n"),task.files)
   console.log(JSON.stringify({command:"node --test greet.test.mjs",status:result.status,output:result.stdout,diff,digest:hash([task.base,artifact])}))
   return [{name:t.checks[0],exit:result.status??1,log:result.stdout+"\n"+hash(diff)}]
 }
 const ctrl=new Controller(task,p)
 const run=ctrl.runBounded();assert.equal(run,ctrl.runBounded())
 const final=await run
 assert.equal(rejected.status,"failed",rejected.blocker)
 assert.match(rejected.findings[0],/trim/)
 const old=rejected.digest
 assert.equal(final.status,"pending_approval",final.blocker)
 assert.equal(final.attempt,2)
 assert.equal(final.spent,7)
 assert.equal(final.completed.length,6)
 assert.deepEqual(order,["assign:logic","assign:facade","review:welcome","repair:logic","repair:facade","review:welcome"])
 assert.notEqual(final.digest,old)
 assert.equal(ctrl.report().prReady,true)
 assert.equal(ctrl.report().accounting.settled,7)
 assert.equal(ctrl.report().accounting.cost,null)
 assert.equal(ctrl.exportVerified(final.digest)["greet.mjs"],readFileSync(join(tree,"greet.mjs"),"utf8"))
 assert.throws(()=>ctrl.exportVerified(old))
 assert.equal(git(repo,"status","--porcelain"),"")
 const restored=journal(join(root,"run"))
 const after=new Controller(task,{...p,persist:restored.persist},new Slots(),2000,restored.prior)
 assert.equal((await after.run()).digest,final.digest)
 assert.equal(order.length,6)
 assert.throws(()=>after.approve("other",final.digest))
 assert.throws(()=>after.approve(task.owner,old))
 console.log(JSON.stringify({workflow:order,report:after.report()}))
 after.patch(JSON.stringify({...JSON.parse(final.artifact),"greet.mjs":"changed"}))
 assert.equal(after.ready(),false);assert.throws(()=>after.exportVerified(final.digest))
 assert.throws(()=>after.approve(task.owner,final.digest))
 assert.equal(after.state.tests.length,0)
 assert.equal(after.state.reviewed,"")
})

test("conflicting writes, path aliases, cycles and missing coverage fail closed",()=>{
 for(const path of ["index.mjs","../bad","/abs","src//abc","src/../abc",".git/hooks/bad","INDEX.mjs"]){
   const task=structuredClone(contract)
   task.files[0]=path
   task.slices![1].files[0]=path
   assert.throws(()=>plan(task))
 }
 assert.throws(()=>plan({...contract,criteria:["missing"]}))
 const cycle=structuredClone(contract);cycle.slices![1].dependencies=["facade"]
 assert.throws(()=>plan(cycle))
})
test("a second unauthorized path rejects the whole result before verification",async()=>{
 let count=0
 const p=ports()
 p.worker=async(c,t,a,s,d)=>({receipt:d,text:JSON.stringify({[t.files[0]]:"ok","other":"bad"}),usage:{}})
 p.verify=async()=>{count++;return []}
 const result=await new Controller(contract,p).run()
 assert.equal(result.blocker,"permission")
 assert.equal(result.digest,"")
 assert.equal(count,0)
})
test("duplicate, stale attempt, wrong digest and wrong task receipts",async()=>{
 const d:Dispatch={id:"id",action:"assign",attempt:2,task:"task",revision:4,digest:"digest",slice:"s",evidence:[]}
 const done:string[]=[]
 accept(d,d,done)
 assert.throws(()=>accept(d,d,done))
 for(const wrong of [{attempt:0},{revision:0},{digest:"old"},{id:"other"},{task:"other"}]){
   const p=ports(),orig=p.worker
   p.worker=async(c,t,a,s,d)=>({...await orig(c,t,a,s,d),receipt:{...d!,...wrong}})
   const result=await new Controller(contract,p).run()
   assert.equal(result.blocker,"stale")
   assert.equal(result.digest,"")
 }
})
test("quota loss before review blocks without dropping integrated artifact or switching provider",async()=>{
 const p=ports(),bind=p.binding
 p.binding=c=>({...bind(c),quota:c.role!=="review"})
 const st=await new Controller(contract,p).run()
 assert.equal(st.blocker,"capability")
 assert.ok(st.digest);assert.equal(st.spent,3);assert.equal(st.reviewed,"")
})
test("uncertain timeout retains slot and reservation until transport settles",async()=>{
 const slots=new Slots(),p=ports()
 let release!:()=>void,calls=0
 p.worker=async()=>{calls++;await new Promise<void>(r=>release=r);return {text:"late",usage:{}}}
 const ctrl=new Controller(contract,p,slots,25)
 const result=await ctrl.run()
 assert.equal(result.blocker,"timeout/cancel")
 assert.equal(result.events.at(-1)?.reservation,"unknown")
 assert.throws(()=>slots.take("junior",true))
 await ctrl.run()
 assert.equal(calls,1)
 release();await new Promise(r=>setImmediate(r))
 slots.take("junior",true)()
 assert.equal(result.digest,"")
})
test("transport-owned retry is not retried by controller",async()=>{
 const p=ports();let calls=0
 p.judge=async()=>{calls++;throw Error("native retry exhausted")}
 const result=await new Controller(contract,p).run()
 assert.equal(calls,1)
 assert.equal(result.spent,1)
 assert.equal(result.status,"blocked")
})
test("checkpoint race, abandoned temp and interrupted dispatch never replay",async t=>{
 const path=join(temporary(t),"task")
 writeFileSync(path+".tmp","{")
 const a=journal(path),b=journal(path)
 const p=ports();let snapshot!:State,calls=0;let childExit:number|null=null
 p.persist=st=>{a.persist(st);snapshot=st}
 p.worker=async()=>{calls++;childExit=spawnSync(process.execPath,["-e","process.exit(42)"],{timeout:2000}).status;throw Error("crash")}
 const result=await new Controller(contract,p).run()
 assert.equal(result.status,"blocked")
 assert.equal(childExit,42);assert.throws(()=>b.persist(snapshot))
 const inFlight=JSON.parse(readFileSync(path+".4.json","utf8"))
 assert.equal(inFlight.status,"running")
 const recovered=new Controller(contract,{...p,persist(){}},new Slots(),100,inFlight)
 assert.equal((await recovered.run()).blocker,"interrupted: reconcile")
 assert.equal(calls,1)
})
test("restart from a persisted output verifies without a second implementation",async()=>{
 const p=ports();let saved!:State
 p.persist=s=>{if(s.status==="recheck")saved=s}
 await new Controller(contract,p).run()
 const orig=p.worker
 p.worker=(c,...args)=>{assert.equal(c.role,"review");return orig(c,...args)}
 const resumed=new Controller(contract,p,new Slots(),1000,saved)
 assert.equal((await resumed.run()).status,"pending_approval")
 const forged=structuredClone(resumed.state);forged.tests[0].exit=1
 assert.throws(()=>new Controller(contract,p,new Slots(),1000,forged))
})
test("wrong review digest cannot become PR-ready",async()=>{
 const p=ports(),orig=p.worker
 p.worker=async(c,t,a,s,d)=>c.role==="review"?{receipt:d,text:"PASS old",usage:{}}:orig(c,t,a,s,d)
 const ctrl=new Controller(contract,p)
 assert.equal((await ctrl.run()).status,"blocked")
 assert.equal(ctrl.ready(),false)
})
test("extension commands isolate session reports and require explicit offline rehearsal",async t=>{
 const output:any[]=[],handlers=new Map<string,Function>()
 team({registerCommand:(n:string,c:any)=>handlers.set(n,c.handler),on:(n:string,fn:Function)=>handlers.set(n,fn)})
 let id="A"
 const ctx={hasUI:true,cwd:temporary(t),sessionManager:{getSessionId:()=>id},
 ui:{notify:(m:string)=>output.push(JSON.parse(m))},
 getContextBreakdown:async()=>({thresholdTokens:555,usedTokens:12})}
 const run=async(n:string,args="")=>{await handlers.get("team-"+n)!(args,ctx);return output.at(-1)}
 assert.equal((await run("doctor")).thresholdTokens,555)
 assert.equal((await run("doctor")).liveDispatch,false)
 assert.equal((await run("run")).status,"blocked")
 const result=await run("run","--rehearsal")
 assert.equal(result.status,"pending_approval",JSON.stringify(result))
 assert.equal(result.spent,2)
 assert.equal(result.mode,"rehearsal")
 assert.equal(result.liveDispatch,false)
 assert.equal(result.artifactReady,true)
 assert.equal(result.repositoryPrReady,false)
 assert.equal("prReady" in result,false)
 id="B";assert.equal(await run("status"),"idle")
 id="A";assert.equal((await run("status")).status,"pending_approval")
 handlers.get("session_shutdown")!({},ctx)
 assert.equal(await run("status"),"idle")
})
test("repair cannot skip regression tests or cause a third worker attempt",async()=>{
 const p=ports()
 const phases:string[]=[]
 p.verify=async()=>{phases.push("verify");return [{name:contract.checks[0],exit:1,log:"failed"}]}
 const ctrl=new Controller(contract,p)
 await ctrl.run();ctrl.repair();await ctrl.run()
 assert.deepEqual(phases,["verify","verify"])
 assert.equal(ctrl.state.attempt,2)
 assert.equal(ctrl.state.reviewed,"")
 assert.throws(()=>ctrl.repair())
 assert.equal(ctrl.ready(),false)
})
test("per-file template dispatches each target once and verifies the integrated result",async()=>{
 const task:TaskContract={...contract,slices:undefined,decomposition:"per-file"}
 const ctrl=new Controller(task,ports())
 const result=await ctrl.run()
 assert.equal(result.status,"pending_approval")
 assert.deepEqual(Object.keys(ctrl.exportVerified(result.digest)),task.files)
 assert.equal(result.spent,4)
 assert.equal(ctrl.report().accounting.settled,4)
 assert.throws(()=>new Controller({...contract,decomposition:"per-file"},ports()))
})

test("legacy single-file review requires a revision-bound verdict and dispatch receipt",async()=>{
 const single=JSON.parse(readFileSync("fixtures/feature.json","utf8"))
 for(const variant of ["plain-pass","missing-receipt"]){
   const p=ports()
   p.worker=async(c,t,a,s,d)=>({receipt:variant==="missing-receipt"?undefined:d,
     text:d?.action==="review"?"PASS":'{"greeting":"Hello"}',usage:{}})
   p.verify=async()=>[{name:"exact-json",exit:0,log:"fixture"}]
   const ctrl=new Controller(single,p)
   assert.equal((await ctrl.run()).status,"blocked")
   assert.equal(ctrl.ready(),false)
 }
})

test("late transport usage is reconciled after timeout but its artifact is never accepted",async()=>{
 const p=ports(),slots=new Slots()
 let resolve!: (v:{text:string,usage:{tokens:number,cost:number}})=>void
 let snapshot!:State, calls=0
 p.persist=s=>{snapshot=s}
 p.worker=async()=>{calls++;return new Promise(r=>{resolve=r})}
 const ctrl=new Controller(contract,p,slots,20)
 const state=await ctrl.run()
 assert.equal(state.blocker,"timeout/cancel")
 assert.equal(ctrl.report().accounting.unknown,1)
 assert.equal(snapshot.events.at(-1)?.reservation,"unknown")
 resolve({text:"malicious late output",usage:{tokens:11,cost:0}})
 await new Promise(r=>setImmediate(r))
 assert.equal(ctrl.report().accounting.unknown,0)
 assert.equal(ctrl.report().accounting.settled,2)
 assert.equal(snapshot.events.at(-1)?.late,true)
 assert.equal(snapshot.events.at(-1)?.reservation,"settled")
 assert.equal(snapshot.digest,"")
 assert.equal(snapshot.status,"blocked")
 await ctrl.run()
 assert.equal(calls,1)
})

test("cancellation persists uncertain reservation and reconciles late receipt without accepting it",async()=>{
 const p=ports()
 let resolve!: (out:{text:string,usage:{tokens:number}})=>void
 let snapshot!:State
 p.persist=s=>{snapshot=s}
 p.worker=async()=>new Promise(r=>{resolve=r})
 const ctrl=new Controller(contract,p,new Slots(),1000)
 const flight=ctrl.run()
 await new Promise(r=>setImmediate(r))
 ctrl.cancel();await flight
 assert.equal(snapshot.status,"cancelled")
 assert.equal(snapshot.events.at(-1)?.reservation,"unknown")
 resolve({text:"late",usage:{tokens:2}})
 await new Promise(r=>setImmediate(r))
 assert.equal(snapshot.status,"cancelled")
 assert.equal(snapshot.events.at(-1)?.reservation,"settled")
 assert.equal(snapshot.digest,"")
})

test("checkpoint generation gap blocks recovery instead of replaying an older snapshot",async t=>{
 const path=join(temporary(t),"task")
 const p=ports(),j=journal(path)
 p.persist=j.persist
 const c=new Controller(contract,p)
 await c.run()
 rmSync(path+".2.json")
 assert.throws(()=>journal(path),/checkpoint/)
})

test("accepted checkpoints require explicit owner approval bound to verified digest",async()=>{
 const p=ports(),c=new Controller(contract,p)
 await c.run()
 assert.equal(c.ready(),true)
 const forged=structuredClone(c.state)
 forged.status="accepted"
 assert.throws(()=>new Controller(contract,p,new Slots(),1000,forged),/checkpoint/)
 c.approve(contract.owner,c.state.digest)
 const restored=new Controller(contract,p,new Slots(),1000,c.state)
 assert.equal(restored.ready(),true)
})

test("bounded automatic repair performs another verification and a revision-bound review",async()=>{
 const p=ports(),verdicts:string[]=[],checks:string[]=[]
 const worker=p.worker
 p.verify=async(t,a)=>{checks.push(hash(a));return [{name:t.checks[0],exit:0,log:"fixture"}]}
 p.worker=async(c,t,a,s,d)=>{
   const reply=await worker(c,t,a,s,d)
   if(d?.action==="review"){verdicts.push(d.digest);if(verdicts.length===1)return {...reply,text:"FAIL "+d.digest+" improve"}}
   return reply
 }
 const ctrl=new Controller(contract,p)
 const state=await ctrl.runBounded()
 assert.equal(state.status,"pending_approval")
 assert.equal(state.attempt,2)
 assert.equal(checks.length,2)
 assert.equal(verdicts.length,2)
 assert.equal(state.reviewed,verdicts[1])
 assert.equal(ctrl.report().prReady,true)
})

test("slice revocation while the dispatch checkpoint commits prevents any provider invocation",async()=>{
 const p=ports()
 let revoked=false,workerCalls=0
 p.authorize=(target)=>target.id===contract.id||!revoked
 p.persist=state=>{
   if(state.events.some(e=>(e.dispatch as Dispatch|undefined)?.slice==="logic"))revoked=true
 }
 p.worker=async(c,t,a,s,d)=>{workerCalls++;return {receipt:d,text:'{"greet.mjs":"bad"}',usage:{}}}
 const state=await new Controller(contract,p).run()
 assert.equal(revoked,true)
 assert.equal(workerCalls,0)
 assert.equal(state.status,"blocked")
 assert.equal(state.blocker,"permission")
 assert.equal(state.events.at(-1)?.reservation,"not_dispatched")
 assert.equal(state.spent,1) // Jev only; no worker reservation consumed.
 assert.deepEqual(state.completed,[])
 assert.equal(state.digest,"")
})

test("slice revocation during transport rejects the returned artifact without losing usage",async()=>{
 const p=ports(),worker=p.worker
 let revoked=false,workerCalls=0
 p.authorize=(target)=>target.id===contract.id||!revoked
 p.worker=async(...args)=>{
   workerCalls++;const reply=await worker(...args);revoked=true
   return {...reply,usage:{tokens:5,cost:0}}
 }
 const ctrl=new Controller(contract,p)
 const state=await ctrl.run()
 assert.equal(workerCalls,1)
 assert.equal(state.status,"blocked")
 assert.equal(state.blocker,"permission")
 assert.equal(state.events.at(-1)?.reservation,"settled")
 assert.deepEqual(state.events.at(-1)?.usage,{tokens:5,cost:0})
 assert.deepEqual(state.completed,[])
 assert.equal(state.digest,"")
})
