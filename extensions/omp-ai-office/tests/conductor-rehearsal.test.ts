import assert from "node:assert/strict"
import test from "node:test"
import {readPicks,validatePicks,rehearsal} from "../extensions/team-orchestrator/conductor-rehearsal.ts"

test("actual Conductor picker rejects MiniMax implementation and selects independent roles",()=>{
  const p=readPicks()
  validatePicks(p)
  assert.match(p.producer.selector,/^anthropic\//)
  assert.equal(p.reviewer.against,p.producer.selector)
  assert.match(p.producer.considered!.find(x=>x.selector.startsWith("minimax-code/"))!.reason!,/allowed_roles|only for chore/)
})
test("fixture rejects altered selection, stale implementation selector, unknown quota and forged live mode",()=>{
  const p=readPicks()
  for(const change of [
    {...p,producer:{...p.producer,selector:"minimax-code/MiniMax-M3:high"}},
    {...p,reviewer:{...p.reviewer,against:"other"}},
    {...p,producer:{...p.producer,remaining:null}},
    {...p,mode:"live"},
  ]) assert.throws(()=>validatePicks(change as typeof p))
})
test("offline Conductor-gated controller reaches pending approval, not a real PR",async()=>{
  const c=rehearsal()
  const result=await c.runBounded()
  assert.equal(result.status,"pending_approval")
  assert.equal(result.spent,2)
  assert.equal(result.approved,"")
  assert.equal(c.report().accounting.cost,0)
  assert.deepEqual(c.exportVerified(result.digest),{"welcome.json":'{"greeting":"Hello"}'})
})
