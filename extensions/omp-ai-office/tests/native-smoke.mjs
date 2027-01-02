import {getBundledModel} from "@oh-my-pi/pi-catalog/models"
import {native} from "./sdk-loopback.ts"
import {Controller,hash} from "../extensions/team-orchestrator/controller.ts"
import {strict as assert} from "node:assert"
import task from "../fixtures/feature.json" with {type:"json"}
const m3=process.argv.includes("--m3")
const multi=process.argv.includes("--slices")
const value=multi?JSON.stringify({"welcome.json":'{"greeting":"Hello"}'}):'{"greeting":"Hello"}'
const verdict="PASS "+hash([task.base,value])
if(multi) task.slices=[{id:"slice1",files:task.files,dependencies:[],criteria:task.criteria}]
const traces=[]
const server=Bun.serve({hostname:"127.0.0.1",port:0,async fetch(req){
 const body=await req.json()
 traces.push([new URL(req.url).pathname,body.model,body.output_config?.effort??body.reasoning?.effort])
 if(body.questions)return Response.json({answers:{route:{type:"choice",choice:m3?"c1":"c0",confidence:1,probabilities:{c0:m3?0:1,c1:m3?1:0,abstain:0}}}})
 const model=body.model
 const msg={id:"msg_1",role:"assistant",type:"message",model,content:[],usage:{input_tokens:2,output_tokens:0}}
 const item={id:"msg_2",type:"message",role:"assistant",content:[],status:"in_progress"}
 const response={id:"resp_1",object:"response",model,output:[],status:"in_progress"}
 const events=body.output_config?[
  {type:"message_start",message:msg},{type:"content_block_start",index:0,content_block:{type:"text",text:""}},
  {type:"content_block_delta",index:0,delta:{type:"text_delta",text:value}},
  {type:"content_block_stop",index:0},{type:"message_delta",delta:{stop_reason:"end_turn"},usage:{output_tokens:3}},{type:"message_stop"}
 ]:[
 {type:"response.created",response},{type:"response.output_item.added",output_index:0,item},
 {type:"response.content_part.added",output_index:0,content_index:0,part:{type:"output_text",text:"",annotations:[]}},
 {type:"response.output_text.delta",output_index:0,content_index:0,delta:verdict},
 {type:"response.output_item.done",output_index:0,item:{...item,status:"completed",content:[{type:"output_text",text:verdict,annotations:[]}]}},
 {type:"response.completed",response:{...response,status:"completed",usage:{input_tokens:1,output_tokens:1,total_tokens:2}}}]
 return new Response(events.map(e=>"event: "+e.type+"\ndata: "+JSON.stringify(e)+"\n\n").join(""),{headers:{"content-type":"text/event-stream"}})
}})
try{
 const reg={find:(p,id)=>({...getBundledModel(p,id),baseUrl:server.url.origin})}
 function bind(p,id,family){const m=reg.find(p,id);return {provider:p,id,api:m.api,url:m.baseUrl,family,evidence:"fixture",billing:"mock",efforts:["medium","high"],verified:true,quota:true}}
 const profile={jev:bind("typesafe","jev-1.16.0","Jev"),junior:bind("anthropic","claude-haiku-5-5","Haiku"),
 implement:bind("minimax","MiniMax-M3","M3"),review:bind("openai","gpt-6-sol","Sol")}
 const bridge=native(reg,profile,()=>true)
 const ctrl=new Controller(task,{...bridge,version:"fixture",authorize:()=>true,persist:()=>{},
 verify:async(t,a)=>[{name:"exact-json",exit:a===value?0:1,log:"fixture"}]},undefined,5000)
 const result=await ctrl.run()
 console.log(traces,result.status,result.blocker)
 if(m3){assert.equal(result.status,"blocked");assert.equal(result.blocker,"effort");assert.equal(traces.length,1)}else{
 assert.equal(result.status,"pending_approval")
 assert.deepEqual(traces.map(t=>t[2]),[undefined,m3?"high":"medium","medium"])
 }
}finally{server.stop(true)}
