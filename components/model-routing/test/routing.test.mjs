import test from "node:test";
import assert from "node:assert/strict";
import {dispatch} from "../lib/execution.js";
const route = model => ({provider:"p", model});
const routing = {tiers:Object.fromEntries(["fast","code","deep"].map(t => [t,[route(t),route("backup")]])),
  fallbackOn:["429","503","timeout","model_not_found"], startTimeoutSec:1};
const run = (tier, fn, policy) => dispatch(routing, policy,tier,{prompt:"private"},undefined,fn,
  e => assert.ok(!JSON.stringify(e).includes("private")));
for(const tier of ["fast","code","deep"]) test(tier, async () => {
  assert.equal(await run(tier,a=>a.model),tier);
  assert.equal(await run(tier,a=>a.model,{enabled:true,allowedModels:[route("backup")]}),"backup");
});
test("fallback only after explicit unstarted rejection",async()=>{
  for(const [failure,count] of [[{started:false},2],[{},1],[{started:false,activationId:"id"},1],[{started:true},1]]) {
    let attempts=0;
    await run("fast",()=>{if(++attempts===1) throw Object.assign(new Error(),{code:"429",...failure});})
      .catch(()=>{});
    assert.equal(attempts,count);
  }
});
test("legacy names require migration",async()=>{
  for(const name of ["lead","implementer"]) await assert.rejects(run(name,assert.fail),/fast, code or deep/);
});
