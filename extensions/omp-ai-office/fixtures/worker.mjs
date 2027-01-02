// Deterministic fixture process. No model, file access, shell or tool calls.
import {readFileSync} from "node:fs"
import assert from "node:assert/strict"
const {slice,artifact,d}=JSON.parse(readFileSync(0,"utf8"))
const input=JSON.parse(artifact)
if(slice==="logic"){
 const fix=d.action==="repair" && input.findings.some(x=>x.includes("trim"))
 const value=fix?"name.trim()":"name"
 console.log(JSON.stringify({"greet.mjs":'export const greet = name => "Hi " + '+value+'\n'}))
}else{
 assert.equal(slice,"facade")
 assert.ok(input.integrated["greet.mjs"])
 console.log(JSON.stringify({"index.mjs":'export {greet} from "./greet.mjs"\n'}))
}
