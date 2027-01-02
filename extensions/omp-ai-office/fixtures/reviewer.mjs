// Separate deterministic process checks actual files in the fixture worktree and
// an acceptance case absent from the first test suite. Never use this fixture
// with provider-generated code or a production checkout.
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {join} from "node:path"
import {pathToFileURL} from "node:url"
import {createHash} from "node:crypto"
const {artifact,d,tree,base}=JSON.parse(readFileSync(0,"utf8"))
const expected=JSON.parse(artifact)
assert.equal(createHash("sha256").update(JSON.stringify([base,artifact])).digest("hex"),d.digest)
assert.deepEqual(Object.keys(expected).sort(),["greet.mjs","index.mjs"])
for(const file of Object.keys(expected))assert.equal(readFileSync(join(tree,file),"utf8"),expected[file],"materialized file changed after verification")
const {greet}=await import(pathToFileURL(join(tree,"index.mjs")).href)
console.log(greet(" Example ")==="Hi Example"?"PASS "+d.digest:"FAIL "+d.digest+" trim surrounding spaces")
