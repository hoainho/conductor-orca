import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {Controller,RetryableJudgment,type Ports,type State} from "../extensions/team-orchestrator/controller.ts"
import {graph,roles,resolve,Slots,type Candidate,type Task} from "../extensions/team-orchestrator/policy.ts"
const task:Task=JSON.parse(readFileSync("fixtures/feature.json","utf8"))
function mock():Ports{
 return {binding(c){const [provider,family]=roles[c.role];return {provider,family,id:family,url:"mock",api:"mock",evidence:"fixture",billing:"mock",efforts:["medium","high","xhigh"],verified:true,quota:true}},
 authorize:()=>true,persist(){},version:"mock",async judge(){return {choice:"c0",usage:{tokens:1}}},
 async worker(c,t,a,s,d){return {receipt:d,text:roles[c.role][0]==="codex"?"PASS "+d?.digest:"{}",usage:{tokens:1}}},
 async verify(){return [{name:"exact-json",exit:0,log:"mock"}]}}
}
for(const choice of ["c0","c1"])test("direct "+choice,async()=>{
 const p=mock();p.judge=async()=>({choice,usage:{}})
 const ctrl=new Controller(task,p)
 const a=ctrl.run();assert.equal(a,ctrl.run())
 const st=await a;assert.equal(st.status,"pending_approval");assert.equal(st.spent,3)
 assert.equal(st.producer?.role,choice==="c0"?"junior":"implement")
 const digest=st.digest;ctrl.approve(task.owner,digest)
 ctrl.patch('{"new":1}');assert.equal(st.tests.length,0);assert.equal(st.reviewed,"");assert.equal(st.approved,"")
 assert.throws(()=>ctrl.approve(task.owner,digest));await ctrl.run();assert.notEqual(st.reviewed,digest)
})
test("permissions rechecked",async()=>{
 const p=mock();p.judge=async()=>{p.authorize=()=>false;return {choice:"c0",usage:{}}}
 const st=await new Controller(task,p).run();assert.equal(st.blocker,"permission");assert.equal(st.spent,1)
})
test("invalid choice",async()=>{
 const p=mock();p.judge=async()=>({choice:"shell",usage:{}})
 assert.equal((await new Controller(task,p).run()).blocker,"triage")
})
test("timeout",async()=>{
 const p=mock();p.judge=()=>new Promise(()=>{})
 assert.equal((await new Controller(task,p,new Slots(),10).run()).blocker,"timeout/cancel")
})
test("cancel, late result and restart",async()=>{
 const p=mock();let done!:Function;let prior!:State
 p.persist=s=>{prior=s};p.worker=()=>new Promise(r=>{done=r})
 const c=new Controller(task,p);const flight=c.run();await new Promise(r=>setImmediate(r))
 const resumed=new Controller(task,p,new Slots(),100,prior)
 assert.equal((await resumed.run()).blocker,"interrupted: reconcile")
 c.cancel();done({text:"late",usage:{}});await flight;assert.equal(c.state.digest,"");assert.equal(c.state.status,"cancelled")
})
test("retry and budget",async()=>{
 const p=mock();let n=0;p.judge=async()=>{if(!n++)throw new RetryableJudgment();return {choice:"c0",usage:{}}}
 const s=await new Controller({...task,budget:3},p).run()
 assert.equal(s.spent,3);assert.equal(s.blocker,"budget");assert.ok(s.digest)
})
test("high risk cannot downgrade",async()=>{
 const s=await new Controller({...task,risks:["auth"]},mock()).run();assert.equal(s.events.at(-1)?.purpose,"audit")
})
test("effort floor and exception",()=>{
 for(const effort of ["hi","medium","low","auto","xhigh"]){
 const c:Candidate={role:"implement",effort};assert.throws(()=>resolve(c,mock().binding(c)))}
 const c:Candidate={role:"critical",effort:"xhigh"};assert.throws(()=>resolve(c,mock().binding(c)))
})
test("DAG and coverage",()=>{
 assert.throws(()=>graph([{...task,dependencies:[task.id]}],[]));assert.throws(()=>graph([task],["missing"]))
})
test("slots",()=>{
 const s=new Slots();const release=s.take("junior",true);s.take("architect")
 assert.throws(()=>s.take("plan"));assert.throws(()=>s.take("implement",true))
 s.take("review");assert.throws(()=>s.take("explorer"));s.take("jev");assert.throws(()=>s.take("jev"));release();s.take("implement",true)
})
