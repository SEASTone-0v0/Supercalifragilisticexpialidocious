import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {apply} from "../lib/index.js";
test("Cordis registration and native execution leave settings intact",async t=>{
  const home=fs.mkdtempSync(path.join(os.tmpdir(),"router-"));
  t.after(()=>fs.rmSync(home,{recursive:true,force:true}));
  const cfg=fs.readFileSync(new URL("../../../config.example.json",import.meta.url));
  fs.writeFileSync(path.join(home,"config.json"),cfg);
  const previous=process.env.DSH_CHIEF_HOME;
  process.env.DSH_CHIEF_HOME=home;
  t.after(()=>{if(previous===undefined) delete process.env.DSH_CHIEF_HOME; else process.env.DSH_CHIEF_HOME=previous;});
  const entries=new Map();
  const services=Object.freeze({get:()=>({current:()=>({enabled:false})}),tools:{
    register:d=>entries.set(d.name,d),execute:async b=>{
      assert.equal(b.calls[0].name,"subagent");
      assert.equal(b.calls[0].type,"tool-call");
      assert.equal(JSON.parse(b.calls[0].arguments).model,"code-model");
      return {results:[{result:{content:[{type:"text",text:"activated"}]}}]};
    }}});
  apply({inject:(keys,fn)=>{assert.deepEqual(keys,["tools"]);fn(services);}},{chiefHome:home});
  assert.equal(entries.size,2);
  assert.equal(await entries.get("role_subagent").execute({roleId:"code",prompt:"private"},{}),"activated");
  assert.deepEqual(fs.readFileSync(path.join(home,"config.json")),cfg);
});

test("native before-dispatch timeout retries after settlement only",async t=>{
  const home=fs.mkdtempSync(path.join(os.tmpdir(),"router-deadline-"));
  t.after(()=>fs.rmSync(home,{recursive:true,force:true}));
  const previous=process.env.DSH_CHIEF_HOME;
  process.env.DSH_CHIEF_HOME=home;
  t.after(()=>{if(previous===undefined) delete process.env.DSH_CHIEF_HOME; else process.env.DSH_CHIEF_HOME=previous;});
  const route={provider:"p",model:"first"};
  fs.writeFileSync(path.join(home,"config.json"),JSON.stringify({routing:{tiers:{fast:[route,{...route,model:"second"}]},
    startTimeoutSec:1,fallbackOn:["timeout"]}}));
  let tool,calls=0;
  const scope={get:()=>undefined,tools:{
    register(d){if(d.name==="dispatch_tier") tool=d;},
    async execute(batch){
      if(++calls===1){
        await new Promise(resolve=>setTimeout(resolve,1050));
        assert.equal(batch.signal.aborted,true);
        return {results:[{result:{isError:true,error:{info:{code:"ABORTED_BEFORE_DISPATCH"}}}}]};
      }
      return {results:[{result:{content:[{type:"text",text:"activated"}]}}]};
    }
  }};
  apply({inject:(keys,fn)=>fn(scope)},{chiefHome:home});
  assert.equal(await tool.execute({tier:"fast",prompt:"test"},{}),"activated");
  assert.equal(calls,2);
});
