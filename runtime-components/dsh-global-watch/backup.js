import fs from "node:fs";
import path from "node:path";
import {digest} from "./guards.js";

export function dayKey(date,timeZone) {
  return new Intl.DateTimeFormat("sv-SE",{timeZone,year:"numeric",month:"2-digit",day:"2-digit"}).format(date);
}
function prune(root, now, opts) {
  const entries=[];
  for (const dir of fs.readdirSync(root,{withFileTypes:true})) {
    if (!dir.isDirectory() || !/^\d{8}$/.test(dir.name)) continue;
    for (const f of fs.readdirSync(path.join(root,dir.name),{withFileTypes:true})) {
      if(!f.isFile() || f.name.endsWith(".sha256")) continue;
      const file=path.join(root,dir.name,f.name);
      entries.push({file,stat:fs.statSync(file)});
    }
  }
  let total=entries.reduce((n,e)=>n+e.stat.size,0);
  for(const {file,stat} of entries.sort((a,b)=>a.stat.mtimeMs-b.stat.mtimeMs)) {
    if(now-stat.mtimeMs <= opts.ttlDays*86400000 && total <= opts.maxMB*1048576) break;
    fs.unlinkSync(file);
    fs.rmSync(file+".sha256",{force:true});
    total-=stat.size;
  }
}
export function backupWriter(home) {
  const recent=new Map();
  let lastDay;
  return (file,opts,zone) => {
    if (file.split(path.sep).some(p=>[".git","node_modules"].includes(p))) return;
    const stat=fs.statSync(file,{throwIfNoEntry:false});
    if (!stat?.isFile() || stat.size>5*1048576) return;
    const now=new Date(), key=dayKey(now,zone).replaceAll("-","");
    const root=path.join(home,"backups"), dir=path.join(root,key);
    fs.mkdirSync(dir,{recursive:true});
    const cached=recent.get(file);
    if(cached && now-cached.at < opts.dedupMin*60000 && cached.size===stat.size && cached.mtimeMs===stat.mtimeMs && fs.existsSync(cached.file)) return cached.file;
    const clock=new Intl.DateTimeFormat("sv-SE",{timeZone:zone,hour:"2-digit",minute:"2-digit",second:"2-digit"}).format(now).replaceAll(":","");
    const stem=path.join(dir,digest(file,"sha1").slice(0,12)+"__"+path.basename(file)+"."+clock);
    const data=fs.readFileSync(file);
    let dest=stem;
    for(let i=1;;i++){
      try {fs.writeFileSync(dest,data,{flag:"wx",mode:0o600});break;}
      catch(e){if(e.code!=="EEXIST") throw e;dest=stem+"."+i;}
    }
    fs.writeFileSync(dest+".sha256",digest(data),{flag:"wx"});
    if(lastDay!==key){prune(root,now,opts);lastDay=key;}
    if(!fs.existsSync(dest)) throw new Error("Backup exceeds retention limit");
    recent.set(file,{size:stat.size,mtimeMs:stat.mtimeMs,at:now,file:dest});
    return dest;
  };
}
export function restoreBackup(backup,target) {
  const data=fs.readFileSync(backup);
  if(digest(data)!==fs.readFileSync(backup+".sha256","utf8").trim()) throw new Error("Backup checksum mismatch");
  fs.writeFileSync(target,data);
}
