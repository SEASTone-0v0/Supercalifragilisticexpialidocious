import fs from "node:fs";
import path from "node:path";
import {homedir} from "node:os";
import {randomUUID} from "node:crypto";
import {boardGate} from "./board.js";
import {backupWriter,dayKey} from "./backup.js";
import {canonical,digest,ingestGate,matches,outboundTerm,stableJson,workspace,writeTargets} from "./guards.js";

const zoneOf = cfg => cfg.budget.timezone || "Asia/Shanghai";
function journal(home,zone,event) {
  const at=new Date();
  const dir=path.join(home,"logs");
  fs.mkdirSync(dir,{recursive:true});
  fs.appendFileSync(path.join(dir,dayKey(at,zone)+".jsonl"),JSON.stringify({at, ...event})+"\n");
}

export function accountStream(options,next,budget,emit) {
  const run_id=randomUUID();
  let usage,finish,logged=false;
  function record(){
    if(logged) return;
    logged=true;
    const rates=budget.rates?.[options.provider+"/"+options.model] ?? budget.rates?.[options.provider];
    const fields=["inputTokens","outputTokens","cacheReadTokens","cacheWriteTokens"];
    const counts=Object.fromEntries(fields.map(k=>[k,usage?.[k] ?? 0]));
    const prices = {
      inputTokens: rates?.inputTokens ?? rates?.inPerMTokCNY,
      outputTokens: rates?.outputTokens ?? rates?.outPerMTokCNY,
      cacheReadTokens: rates?.cacheReadTokens ?? rates?.cacheReadPerMTokCNY,
      cacheWriteTokens: rates?.cacheWriteTokens ?? rates?.cacheWritePerMTokCNY
    };
    const billable=usage && fields.every(k=>!counts[k] || Number.isFinite(prices[k]));
    let costCNY=null;
    if(usage && budget.subscriptionProviders?.includes(options.provider)) costCNY=0;
    else if(billable) costCNY=fields.reduce((n,k)=>n+counts[k]*(prices[k] ?? 0),0)/1e6;
    emit({kind:costCNY===null?"host-llm-unpriced":"host-llm",run_id,exit_code:null,timed_out:false,
      ok:finish ? !["error","aborted","failure"].includes(finish) : null,provider:options.provider,
      model:options.model,usage:usage ? counts : null,finish:finish ?? null,costCNY});
  }
  function safeRecord(){
    try {record();} catch { /* Accounting must never interrupt delivery. */ }
  }
  let stream;
  try {stream=next();} catch(e){safeRecord();throw e;}
  if(!stream?.[Symbol.asyncIterator]) {safeRecord();return stream;}
  return (async function*(){
    try {
      for await(const chunk of stream){
        if(chunk.type==="usage") usage=chunk.usage;
        if(chunk.type==="finish") finish=chunk.reason?.kind;
        yield chunk;
      }
    } finally {safeRecord();}
  })();
}

export function apply(ctx,config){
  const home=path.resolve(process.env.DSH_CHIEF_HOME || config?.chiefHome || path.join(homedir(),".dsh-chief"));
  const load=()=>JSON.parse(fs.readFileSync(path.join(home,"config.json"),"utf8").replace(/^\uFEFF/, ""));
  const backup=backupWriter(home), sessions=new Map(), pending=new WeakMap();
  const sessionKey=s=>s?.id ?? s;
  ctx.on("session/disposed",session=>sessions.delete(sessionKey(session)));
  const cwdFor = async exec => exec?.agent && ctx.get?.("workingDirectory")
    ? await ctx.get("workingDirectory").ensure(exec.agent,exec.signal) : exec?.agent?.session?.header?.cwd;
  const savedTargets=new WeakMap();
  function checkTarget(cfg,cwd,file,exec){
    const origin=cwd && workspace(cfg,canonical(cwd)), dest=workspace(cfg,file);
    const protectedFile=matches(cfg,cfg.guard.protectedPaths,file);
    if(protectedFile && origin!==cfg.workspaces.chief) return "protected-path";
    if((!dest || origin!==dest) && cfg.guard.crossWorkspaceWrite!=="allow") return "cross-workspace";
    const token=exec?.token ?? exec;
    const saved=token && savedTargets.get(token);
    if(dest && !saved?.has(file)){
      try {
        if(backup(file,cfg.guard.backup,zoneOf(cfg)) && token){
          const files=saved ?? new Set();
          files.add(file);
          savedTargets.set(token,files);
        }
      }
      catch {if(protectedFile) return "backup-failed";}
    }
  }
  ctx.inject(["fs"],scoped=>{
    for (const kind of ["write","edit","delete"]) {
      scoped.on("fs/"+kind+"-intent",async(target,exec,next)=>{
        const intent=await next();
        const reason=checkTarget(load(),await cwdFor(exec),canonical(scoped.fs.processPath(target)),exec);
        if(reason) throw new Error(reason);
        return intent;
      },{prepend:true});
    }
  });
  ctx.on("session/event",(session,event)=>{
    if(event.type==="user/message" && event.data?.source?.kind==="user") sessions.delete(sessionKey(session));
  });
  ctx.on("tools/pre-execute",async(exec,next)=>{
    const args=exec.arguments ?? {}, name=exec.name, session=exec.agent?.session;
    let cfg;
    const deny=reason=>{
      pending.delete(exec.token ?? exec);
      try {journal(home,cfg ? zoneOf(cfg) : "Asia/Shanghai",{kind:"guard-deny",reason,run_id:exec.callId,ok:false,timed_out:false,exit_code:null});} catch {}
      return {kind:"deny",reason};
    };
    try {
      cfg=load();
      if(!cfg?.guard?.breaker || !cfg.guard.backup || !cfg.workspaces?.roots ||
         !Array.isArray(cfg.guard.protectedPaths) || !Array.isArray(cfg.guard.sensitiveTerms) ||
         !Array.isArray(cfg.guard.sensitivePaths) || !cfg.budget || !cfg.board)
        throw new Error("invalid configuration");
    } catch {
      const readonly = ["read","read_image","read_file","ops_read_file","glob","grep","list_directory","list_files",
        "list_agents","list_subagent_models","terminal_read","terminal_list"].includes(name)
        || name==="str_replace_editor" && args.command==="view";
      if(!readonly) return deny("invalid-config");
      try {journal(home,"Asia/Shanghai",{kind:"guard-diagnostic",reason:"invalid-config"});} catch {}
      return next();
    }
    try {
      const cwd=await cwdFor(exec);
      if (/^(?:web_.*|.*subagent.*|workflow|dispatch_tier|send_message|spawn_agent|delegate_task)$/.test(name)) {
        const rule=outboundTerm(args,cfg.guard.sensitiveTerms);
        if(rule>=0) return deny("sensitive-term-"+rule);
      }
      if(name==="hindsight_ingest_document"){
        const reason=ingestGate(cfg,home,args,cwd ?? process.cwd());
        if(reason) return deny(reason);
        if(cfg.hindsight?.enabled===false) return deny("hindsight-disabled");
      }
      const boardReason=boardGate(name,args,home,cfg);
      if(boardReason) return deny(boardReason);
      const targets=writeTargets(name,args,cwd ?? process.cwd());
      for(const file of targets){
        const reason=checkTarget(cfg,cwd,file,exec);
        if(reason) return deny(reason);
      }
      if(session){
        const id=sessionKey(session), bucket=sessions.get(id) ?? new Map();
        sessions.set(id,bucket);
        const target=targets.length ? targets.join("\n") : digest(stableJson(args),"sha1").slice(0,12);
        const key=JSON.stringify([name,target]), last=bucket.get(key), opts=cfg.guard.breaker;
        if(last && Date.now()-last.time >= opts.ttlMin*60000) bucket.delete(key);
        else if(last && last.count>=opts.threshold) return deny("circuit-open");
        pending.set(exec.token ?? exec,{bucket,key});
      }
    } catch {return deny("guard-check-failed");}
    return next();
  });
  ctx.on("tools/post-execute",(exec,result,next)=>{
    const token=exec.token ?? exec, state=pending.get(token);
    pending.delete(token);
    savedTargets.delete(token);
    if(state){
      const {bucket,key}=state;
      if(!result.isError) bucket.delete(key);
      else {
        const msg=result.error?.message ?? result.content?.find(c=>c.type==="text")?.text ?? "error";
        const sig=digest(msg.split(/\r?\n/)[0].trim().toLowerCase().replace(/\s+/g," ").replace(/\b\d+\b/g,"#"));
        const prev=bucket.get(key);
        bucket.set(key,{sig,count:prev?.sig===sig?prev.count+1:1,time:Date.now()});
      }
    }
    return next();
  });
  ctx.on("llm/stream",(options,next)=>{
    let budget;
    try {budget=load().budget;} catch {budget={};}
    return accountStream(options,next,budget,event=>journal(home,budget.timezone || "Asia/Shanghai",event));
  });
}
