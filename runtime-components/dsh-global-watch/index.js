import fs from "node:fs";
import path from "node:path";
import {homedir} from "node:os";
import {randomUUID} from "node:crypto";
import {boardGate} from "./board.js";
import {backupWriter,dayKey} from "./backup.js";
import {canonical,digest,ingestGate,matches,workspace,writeTargets} from "./guards.js";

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
  let stream;
  try {stream=next();} catch(e){record();throw e;}
  if(!stream?.[Symbol.asyncIterator]) {record();return stream;}
  return (async function*(){
    try {
      for await(const chunk of stream){
        if(chunk.type==="usage") usage=chunk.usage;
        if(chunk.type==="finish") finish=chunk.reason?.kind;
        yield chunk;
      }
    } finally {record();}
  })();
}

export function apply(ctx,config){
  const home=path.resolve(process.env.DSH_CHIEF_HOME || config?.chiefHome || path.join(homedir(),".dsh-chief"));
  const load=()=>JSON.parse(fs.readFileSync(path.join(home,"config.json"),"utf8"));
  const backup=backupWriter(home), sessions=new Map(), pending=new WeakMap();
  const sessionKey=s=>s?.id ?? s;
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
      const cwd=exec.agent && ctx.get?.("workingDirectory")
        ? await ctx.get("workingDirectory").ensure(exec.agent,exec.signal) : session?.header?.cwd;
      if(name==="hindsight_ingest_document"){
        const reason=ingestGate(cfg,home,args,cwd ?? process.cwd());
        if(reason) return deny(reason);
      }
      const boardReason=boardGate(name,args,home,cfg);
      if(boardReason) return deny(boardReason);
      const targets=writeTargets(name,args,cwd ?? process.cwd());
      const origin=cwd && workspace(cfg,canonical(cwd));
      for(const file of targets){
        const dest=workspace(cfg,file), protectedFile=matches(cfg,cfg.guard.protectedPaths,file);
        if(protectedFile && origin!==cfg.workspaces.chief) return deny("protected-path");
        if((!dest || origin!==dest) && cfg.guard.crossWorkspaceWrite!=="allow") return deny("cross-workspace");
        if(dest){
          try {backup(file,cfg.guard.backup,zoneOf(cfg));}
          catch {if(protectedFile) return deny("backup-failed");}
        }
      }
      if(session){
        const id=sessionKey(session), bucket=sessions.get(id) ?? new Map();
        sessions.set(id,bucket);
        const fileArg=args.path ?? args.file_path ?? args.filePath;
        const target=targets.join("\n") || canonical(path.resolve(cwd ?? ".",typeof fileArg==="string" ? fileArg : "."));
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
