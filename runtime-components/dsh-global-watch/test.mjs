import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {apply,accountStream} from "./index.js";
import {backupWriter,restoreBackup,dayKey} from "./backup.js";
import {digest} from "./guards.js";

function fixture(t) {
  const home=fs.mkdtempSync(path.join(os.tmpdir(),"watch-"));
  t.after(()=>fs.rmSync(home,{recursive:true,force:true}));
  const previous=process.env.DSH_CHIEF_HOME;
  process.env.DSH_CHIEF_HOME=home;
  t.after(()=>{if(previous===undefined) delete process.env.DSH_CHIEF_HOME; else process.env.DSH_CHIEF_HOME=previous;});
  const cfg=JSON.parse(fs.readFileSync(new URL("../../config.example.json",import.meta.url)));
  const work=path.join(home,"work"), other=work+"2";
  for(const root of [work,other]) fs.mkdirSync(root);
  cfg.workspaces.roots={chief:work,other};
  cfg.guard.sensitiveTerms=["test-private"];
  fs.writeFileSync(path.join(home,"config.json"),JSON.stringify(cfg));
  const hooks={};
  apply({on:(key,fn)=>hooks[key]=fn},{chiefHome:home});
  const exec=(name,args,cwd=work,id="one")=>({token:{},agent:{session:{id,header:{cwd}}},name,arguments:args});
  const pre=e=>hooks["tools/pre-execute"](e,()=>({kind:"allow"}));
  const post=(e,r)=>hooks["tools/post-execute"](e,r,()=>({kind:"accept"}));
  return {cfg,home,work,other,exec,pre,post,hooks};
}
test("canonical workspace, protected targets and shell redirections",async t=>{
  const {work,other,exec,pre}=fixture(t);
  fs.symlinkSync(other,path.join(work,"jump"),"junction");
  const write=(p,cwd)=>pre(exec("str_replace_editor",{command:"create",path:p},cwd));
  for(const p of [path.join(work,"jump","new","file"),path.join(other,"file"),"../work2/new"])
    assert.equal((await write(p,work)).reason,"cross-workspace");
  assert.equal((await write(path.join(work,"画像","file"),other)).reason,"protected-path");
  assert.equal((await pre(exec("bash",{command:'echo x > "'+path.join(other,"file")+'"'}))).reason,"cross-workspace");
  for(const tool of ["ops_write_file","ops_edit_file"]) {
    assert.equal((await pre(exec(tool,{file_path:path.join(other,"file")}))).reason,"cross-workspace");
  }
  assert.equal((await pre(exec("pwsh",{command:'Set-Content "'+path.join(other,"file")+'" x'}))).reason,"cross-workspace");
  assert.equal((await write("new/file",work)).kind,"allow");
});
test("two failures isolate session, denials persist, real user turn resets",async t=>{
  const {exec,pre,post,hooks}=fixture(t);
  const e=()=>exec("read_file",{path:"x"});
  for(let i=0;i<2;i++){const run=e();await pre(run);post(run,{isError:true,content:[{type:"text",text:"missing "+i}]});}
  for(let i=0;i<2;i++){const run=e();assert.equal((await pre(run)).reason,"circuit-open");post(run,{isError:false});}
  assert.equal((await pre(exec("read_file",{path:"x"},undefined,"two"))).kind,"allow");
  hooks["session/event"]({id:"one"},{type:"user/message",data:{source:{kind:"user"}}});
  assert.equal((await pre(e())).kind,"allow");
});
test("backup retention, dedup, collision and verified restore",t=>{
  const {home,work,cfg}=fixture(t), opts=cfg.guard.backup;
  const old=path.join(home,"backups","20000101","old");
  fs.mkdirSync(path.dirname(old),{recursive:true});fs.writeFileSync(old,"old");fs.utimesSync(old,1,1);
  const file=path.join(work,"example"), save=backupWriter(home);
  fs.writeFileSync(file,"v1");
  const bak=save(file,opts,"UTC");
  assert.equal(fs.existsSync(old),false);
  assert.equal(save(file,opts,"UTC"),bak);
  fs.writeFileSync(file,"second");
  assert.notEqual(save(file,opts,"UTC"),bak);
  restoreBackup(bak,file);assert.equal(fs.readFileSync(file,"utf8"),"v1");
  fs.writeFileSync(bak,"wrong");assert.throws(()=>restoreBackup(bak,file),/checksum/);
});
test("protected backup failure denies operation",async t=>{
  const {home,work,exec,pre}=fixture(t);
  fs.writeFileSync(path.join(home,"backups"),"occupied");
  fs.mkdirSync(path.join(work,"画像"));const file=path.join(work,"画像","sample");
  fs.writeFileSync(file,"prior");
  assert.equal((await pre(exec("edit_file",{path:file}))).reason,"backup-failed");
});
test("source, rule index, shared tombstone and corrupt ledger",async t=>{
  const {home,work,exec,pre}=fixture(t);
  const check=args=>pre(exec("hindsight_ingest_document",args));
  assert.equal((await check({source_path:path.join(work,"画像","x")})).reason,"sensitive-path");
  assert.equal((await check({content:"test-private"})).reason,"sensitive-term-0");
  const file=path.join(home,"tombstone-ledger.json");
  fs.writeFileSync(file,JSON.stringify({tombstones:[{document_id:"del",content_sha256:digest("é\n")}]}));
  for(const args of [{content:"e\u0301\r\n"},{doc_id:"del"}]) assert.equal((await check(args)).reason,"tombstone");
  fs.writeFileSync(file,"broken");assert.equal((await check({content:"ok"})).kind,"deny");
  const logs=fs.readdirSync(path.join(home,"logs"));
  assert.ok(!fs.readFileSync(path.join(home,"logs",logs[0]),"utf8").includes("test-private"));
});
test("stream passes each chunk, bills final usage and records missing usage",async()=>{
  const rows=[], opts={provider:"p",model:"m"}, budget={rates:{p:{inputTokens:2}}};
  const chunks=[{type:"usage",usage:{inputTokens:1}},{type:"usage",usage:{inputTokens:3}},{type:"finish",reason:{kind:"stop"}}];
  const stream=async function*(){yield*chunks;};
  const observed=[];
  for await(const c of accountStream(opts,stream,budget,r=>rows.push(r))) observed.push(c);
  assert.deepEqual(observed,chunks);assert.equal(rows[0].costCNY,6/1e6);assert.equal(rows[0].finish,"stop");
  assert.equal(accountStream(opts,()=>1,budget,r=>rows.push(r)),1);assert.equal(rows[1].costCNY,null);
  assert.equal(dayKey(new Date("2026-01-01T23:00:00Z"),"Asia/Shanghai"),"2026-01-02");
});

test("board changes merge snapshots and preserve partial or child extensions",async t=>{
  const {home,pre,exec}=fixture(t);
  fs.writeFileSync(path.join(home,"board-snapshot.json"),JSON.stringify({tasks:[
    {id:"parent",tags:["已验收"],receipt:"OK"},{id:"child",parentId:"parent"}
  ]}));
  const check=args=>pre(exec("task_board_update",{status:"done",...args}));
  assert.equal((await check({id:"parent"})).kind,"allow");
  assert.equal((await check({id:"parent",patch:{tags:["待决策","已验收"]}})).kind,"deny");
  assert.equal((await check({id:"parent",receipt:" "})).kind,"deny");
  assert.equal((await check({id:"child"})).kind,"allow");
  assert.equal((await check({extension:{x:1}})).kind,"allow");
});
