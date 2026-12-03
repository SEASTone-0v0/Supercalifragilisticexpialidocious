import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {apply,accountStream} from "./index.js";
import {backupWriter,restoreBackup,dayKey} from "./backup.js";
import {canonical,digest} from "./guards.js";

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
  const on=(key,fn)=>hooks[key]=fn;
  apply({on,inject(keys,register){
    assert.deepEqual(keys,["fs"]);
    register({on,fs:{processPath:target=>target.local}});
  }},{chiefHome:home});
  const exec=(name,args,cwd=work,id="one")=>({token:Symbol(),agent:{session:{id,header:{cwd}}},name,arguments:args});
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
test("Win32 trailing dots and spaces share the guard and backup target", {skip:process.platform!=="win32"}, async t=>{
  const {home,work,other,exec,pre}=fixture(t);
  const dir=path.join(work,"画像");
  fs.mkdirSync(dir);
  const file=path.join(dir,"example.txt"), alias=path.join(work,"画像. ","example.txt.");
  fs.writeFileSync(file,"before");
  assert.equal(canonical(alias),canonical(file));
  assert.equal(canonical("画像\\..\\new.txt. ",work),canonical(path.join(work,"new.txt")));
  const namespaced=path.toNamespacedPath(file+".");
  for (const literal of [namespaced,"\\??\\"+namespaced.slice(4)]) {
    assert.ok(canonical(literal).endsWith("example.txt."));
  }
  const write=(p,cwd)=>pre(exec("edit_file",{path:p},cwd));
  assert.equal((await write(alias,other)).reason,"protected-path");
  assert.equal((await write(alias,work)).kind,"allow");
  const backups=path.join(home,"backups");
  const day=path.join(backups,fs.readdirSync(backups)[0]);
  const copy=fs.readdirSync(day).find(name=>! /\.(sha256|path)$/.test(name));
  assert.equal(fs.readFileSync(path.join(day,copy),"utf8"),"before");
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

test("BOM config, missing and broken config allow local diagnostics",async t=>{
  const {home,cfg,exec,pre}=fixture(t);
  const file=path.join(home,"config.json");
  fs.writeFileSync(file,"\uFEFF"+JSON.stringify(cfg));
  assert.equal((await pre(exec("write",{filePath:"a"}))).kind,"allow");
  for(const broken of [null,"{","{}"]){
    if(broken===null) fs.unlinkSync(file); else fs.writeFileSync(file,broken);
    for(const name of ["read","read_file","grep"]) assert.equal((await pre(exec(name,{}))).kind,"allow");
    for(const name of ["apply_patch","web_fetch","subagent","terminal_send","write"])
      assert.equal((await pre(exec(name,{}))).reason,"invalid-config");
  }
  const logs=path.join(home,"logs");
  assert.match(fs.readFileSync(path.join(logs,fs.readdirSync(logs)[0]),"utf8"),/guard-diagnostic/);
});

test("patch guards every target, including move destinations, and saves original bytes",async t=>{
  const {home,work,other,exec,pre}=fixture(t);
  const patch=lines=>pre(exec("apply_patch",{input:["*** Begin Patch",...lines,"*** End Patch"].join("\r\n")}));
  const headers=["Add File","Update File","Move to","Delete File"];
  fs.symlinkSync(other,path.join(work,"jump"),"junction");
  for(const header of headers){
    const lines=header==="Move to"?["*** Update File: from"]:[];
    assert.equal((await patch([...lines,"*** "+header+": jump/out"])).reason,"cross-workspace");
  }
  const paths=["add","from","to","remove"];
  for(const p of paths) fs.writeFileSync(path.join(work,p),p);
  assert.equal((await patch(["*** Add File: add","+x","*** Update File: from","*** Move to: to",
    "@@","-old","+new","*** Delete File: remove"])).kind,"allow");
  const root=path.join(home,"backups"), day=path.join(root,fs.readdirSync(root)[0]);
  assert.deepEqual(fs.readdirSync(day).filter(p=>! /\.(sha256|path)$/.test(p)).map(p=>fs.readFileSync(path.join(day,p),"utf8")).sort(),paths.sort());
});

test("write intent hooks preserve host guard and save preimages",async t=>{
  const {home,work,other,hooks,exec}=fixture(t), actor=exec("unused",{});
  const guard={version:"v1"};
  for(const kind of ["write","edit","delete"]){
    const file=path.join(work,kind);
    fs.writeFileSync(file,kind);
    const hook=hooks["fs/"+kind+"-intent"];
    assert.equal(await hook({local:file},actor,()=>guard),guard);
    await assert.rejects(hook({local:path.join(other,kind)},actor,()=>guard),/cross-workspace/);
  }
  const root=path.join(home,"backups"), day=path.join(root,fs.readdirSync(root)[0]);
  assert.equal(fs.readdirSync(day).filter(p=>! /\.(sha256|path)$/.test(p)).length,3);
});

test("shell and terminal extract only file redirections and write operands",async t=>{
  const {exec,pre,other}=fixture(t);
  for(const name of ["bash","terminal_send"]){
    const check=cmd=>pre(exec(name,{[name==="bash"?"command":"text"]:cmd}));
    for(const op of ["2>&1","1>&2",">&2","2>/dev/null","> nul","> $null","a=>b","a->b"])
      assert.equal((await check('echo "'+other+'" '+op)).kind,"allow",op);
    assert.equal((await check('cp "'+other+'/source" local')).kind,"allow");
    for(const cmd of ['Set-Content -Value ok -Path "'+other+'/new"', 'echo foo >> "'+other+'/new"','rm "'+other+'/new"'])
      assert.equal((await check(cmd)).reason,"cross-workspace");
  }
});

test("web and delegation guard logs only rule numbers; bound source reads",async t=>{
  const {home,work,exec,pre}=fixture(t);
  for(const name of ["web_search","web_fetch","subagent_codex","workflow","dispatch_tier"])
    assert.equal((await pre(exec(name,{nested:[{data:"test-private"}]}))).reason,"sensitive-term-0");
  const dir=path.join(home,"logs");
  assert.ok(!fs.readFileSync(path.join(dir,fs.readdirSync(dir)[0]),"utf8").includes("test-private"));
  const big=path.join(work,"large");
  fs.writeFileSync(big,"");
  fs.truncateSync(big,5*1048576+1);
  assert.equal((await pre(exec("hindsight_ingest_document",{source:big}))).kind,"deny");
  fs.renameSync(big,path.join(home,"tombstone-ledger.json"));
  assert.equal((await pre(exec("hindsight_ingest_document",{content:"ok"}))).kind,"deny");
});

test("breaker normalizes object keys, isolates arguments and releases disposed sessions",async t=>{
  const {exec,pre,post,hooks}=fixture(t);
  for(const name of ["web_fetch","grep","mcp_example"]){
    for(const args of [{q:"a",path:"x"},{path:"x",q:"a"}]){
      const e=exec(name,args);
      await pre(e);post(e,{isError:true,error:{message:"failure"}});
    }
    assert.equal((await pre(exec(name,{q:"a",path:"x"}))).reason,"circuit-open");
    assert.equal((await pre(exec(name,{q:"b",path:"x"}))).kind,"allow");
    hooks["session/disposed"]({id:"one"});
    assert.equal((await pre(exec(name,{q:"a",path:"x"}))).kind,"allow");
  }
});

test("journal errors leave stream completion and upstream exceptions intact",async()=>{
  const fail=()=>{throw new Error("journal");}, chunks=[];
  for await(const chunk of accountStream({},async function*(){yield {type:"finish"};},{},fail)) chunks.push(chunk);
  assert.equal(chunks.length,1);
  await assert.rejects(async()=>{
    for await(const chunk of accountStream({},async function*(){throw new Error("upstream");},{},fail)) assert.fail();
  },/upstream/);
});

test("one preimage per execution token and canonical target even with zero dedup", async t=>{
  const {home,work,cfg,exec,pre,post,hooks}=fixture(t);
  cfg.guard.backup.dedupMin=0;
  fs.writeFileSync(path.join(home,"config.json"),JSON.stringify(cfg));
  const file=path.join(work,"item.txt");
  fs.writeFileSync(file,"before");
  for(let i=1;i<=2;i++){
    const e=exec("write",{filePath:file});
    assert.equal((await pre(e)).kind,"allow");
    await hooks["fs/write-intent"]({local:file},{...e},()=>({}));
    post(e,{});
    const dir=path.join(home,"backups",fs.readdirSync(path.join(home,"backups"))[0]);
    assert.equal(fs.readdirSync(dir).filter(n=>n.endsWith(".sha256")).length,i);
    for(const n of fs.readdirSync(dir).filter(n=>n.endsWith(".sha256")))
      assert.equal(fs.readFileSync(path.join(dir,n.slice(0,-7)+".path"),"utf8"),canonical(file));
  }
});

test("each write enforces payload quota and removes both sidecars", t=>{
  const {home,work,cfg}=fixture(t), save=backupWriter(home);
  const opts={...cfg.guard.backup,maxMB:1};
  const a=path.join(work,"a"), b=path.join(work,"b");
  for(const file of [a,b]) fs.writeFileSync(file,Buffer.alloc(1048576));
  const first=save(a,opts,"UTC");
  fs.utimesSync(first,1,1);
  const second=save(b,opts,"UTC");
  for(const suffix of ["",".sha256",".path"]) {
    assert.equal(fs.existsSync(first+suffix),false);
    assert.ok(fs.existsSync(second+suffix));
  }
  assert.ok(fs.existsSync(save(a,opts,"UTC")));
});

test("native completion uses configured snapshot and acceptance labels", async t=>{
  const {home,cfg,exec,pre}=fixture(t);
  cfg.board={snapshotPath:"team.json",acceptanceTags:["review","rework","decision","accepted"]};
  fs.writeFileSync(path.join(home,"config.json"),JSON.stringify(cfg));
  const cards=[{id:"ok",tags:["accepted"],receipt:"verified"},{id:"blocked",tags:["accepted","decision"],receipt:"ok"},
    {id:"child",parentId:"ok"},{id:"empty"}];
  fs.writeFileSync(path.join(home,"team.json"),JSON.stringify({tasks:cards}));
  const run=(id,fields)=>pre(exec("team_task_update",{task_id:id,expected_revision:2,...fields}));
  for(const fields of [{action:"complete"},{status:"completed"}]){
    for(const id of ["ok","child","unknown"]) assert.equal((await run(id,fields)).kind,"allow");
    for(const id of ["empty","blocked"]) assert.equal((await run(id,fields)).kind,"deny");
  }
  assert.equal((await run("empty",{action:"edit"})).kind,"allow");
});

test("oversized preimage leaves earlier restorable history intact", t=>{
  const {home,work,cfg}=fixture(t), save=backupWriter(home);
  const opts={...cfg.guard.backup,maxMB:1};
  const file=path.join(work,"item");
  fs.writeFileSync(file,"old");
  const prior=save(file,opts,"UTC");
  fs.writeFileSync(file,Buffer.alloc(1048577));
  assert.throws(()=>save(file,opts,"UTC"),/quota|retention/);
  assert.equal(fs.readFileSync(prior,"utf8"),"old");
});

test("quota eviction never recycles an earlier snapshot name", t=>{
  const {home,work,cfg}=fixture(t), save=backupWriter(home);
  const opts={...cfg.guard.backup,maxMB:1,dedupMin:0};
  const file=path.join(work,"revisions"), names=[];
  for(let i=0;i<3;i++){
    fs.writeFileSync(file,Buffer.alloc(1048576,i));
    names.push(save(file,opts,"UTC"));
  }
  assert.equal(new Set(names).size,3);
});

test("native Hindsight respects the same disabled flag as safe_ingest", async t=>{
  const {home,cfg,exec,pre}=fixture(t);
  const call=()=>pre(exec("hindsight_ingest_document",{content:"example"}));
  assert.equal((await call()).reason,"hindsight-disabled");
  cfg.hindsight.enabled=true;
  fs.writeFileSync(path.join(home,"config.json"),JSON.stringify(cfg));
  assert.equal((await call()).kind,"allow");
});

test("partial payload writes leave no unusable snapshot", t=>{
  const {home,work,cfg}=fixture(t), file=path.join(work,"partial");
  fs.writeFileSync(file,"original");
  const write=fs.writeFileSync;
  t.mock.method(fs,"writeFileSync",(dest,...args)=>{
    write(dest,...args);
    throw Object.assign(new Error("disk full"),{code:"ENOSPC"});
  });
  assert.throws(()=>backupWriter(home)(file,cfg.guard.backup,"UTC"),/disk full/);
  const root=path.join(home,"backups");
  assert.deepEqual(fs.readdirSync(path.join(root,fs.readdirSync(root)[0])),[]);
});
