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
test("fallback before activation; preserve positive start evidence",async()=>{
  for(const [failure,count] of [[{started:false},2],[{},2],[{started:false,activationId:"id"},1],[{started:true},2],[{subagentId:"id"},1],[{sideEffects:true},1]]) {
    let attempts=0;
    await run("fast",()=>{if(++attempts===1) throw Object.assign(new Error(),{code:"429",...failure});})
      .catch(()=>{});
    assert.equal(attempts,count);
  }
});
test("legacy names require migration",async()=>{
  for(const name of ["lead","implementer"]) await assert.rejects(run(name,assert.fail),/fast, code or deep/);
});

test("caller cancellation takes precedence over empty routing and a late success", async () => {
  const stop = new Error("cancelled");
  const events = [];
  const aborted = AbortSignal.abort(stop);
  const denied = {enabled:true,allowedModels:[]};
  await assert.rejects(dispatch(routing,denied,"fast",{prompt:"test"},aborted,assert.fail,e=>events.push(e)),stop);
  assert.deepEqual(events[0].tried,[]);

  const controller = new AbortController();
  await assert.rejects(dispatch(routing,undefined,"fast",{prompt:"test"},controller.signal,async () => {
    controller.abort(stop);
    return "late";
  }, e=>events.push(e)),stop);
  assert.equal(events[1].used,null);
  assert.deepEqual(events[1].tried,[route("fast")]);
});

test("host errors without a start flag try the next candidate",async()=>{
  for(const error of [new Error("429"),new Error("HTTP 503"),new Error("model_not_found"),
    new Error('child route is not allowed for this Session'),new Error("timed out")]){
    const models=[];
    const result=await run("fast",args=>{
      models.push(args.model);
      if(models.length===1) throw error;
      return "activated";
    });
    assert.equal(result,"activated");
    assert.deepEqual(models,["fast","backup"]);
  }
});

test("completed attempt signals no longer time out",async()=>{
  const signals=[];
  const config={...routing,startTimeoutSec:0.02};
  await dispatch(config,null,"fast",{prompt:"test"},undefined,(args,signal)=>{
    signals.push(signal);
    if(signals.length===1) throw new Error("HTTP 503");
    return "ok";
  },()=>{});
  await new Promise(resolve=>setTimeout(resolve,45));
  assert.deepEqual(signals.map(signal=>signal.aborted),[false,false]);
});
