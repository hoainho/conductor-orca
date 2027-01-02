import test from "node:test"
import assert from "node:assert/strict"
import {native} from "./sdk-loopback.ts"
import type {Decision} from "../extensions/team-orchestrator/controller.ts"

test("standalone SDK test adapter refuses non-loopback before credential access",async()=>{
  let keys=0
  const m={provider:"typesafe",id:"jev-fixture",api:"typesafe",baseUrl:"https://example.com"}
  const p={...m,url:m.baseUrl,family:"Jev",evidence:"fixture",verified:true,quota:true,billing:"mock",efforts:[]}
  const reg={find:()=>m,getApiKey:async()=>{keys++;return "mock"}}
  await assert.rejects(native(reg,{jev:p},()=>true).judge({} as Decision,new AbortController().signal),/fixture loopback required/)
  assert.equal(keys,0)
})
test("standalone SDK fixture never reads registry credentials even on loopback",async()=>{
  let keys=0
  const m={provider:"typesafe",id:"wrong-model",api:"typesafe",baseUrl:"http://127.0.0.1:9876"}
  const p={...m,url:m.baseUrl,family:"Jev",evidence:"fixture",verified:true,quota:true,billing:"mock",efforts:[]}
  const reg={find:()=>m,getApiKey:async()=>{keys++;return "not-the-fixture-key"}}
  await assert.rejects(native(reg,{jev:p},()=>true).judge({} as Decision,new AbortController().signal),/denied/)
  assert.equal(keys,0)
})
