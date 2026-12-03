import fs from "node:fs";
import path from "node:path";
import {randomBytes} from "node:crypto";
import {canonical,digest} from "./guards.js";

export function dayKey(date,timeZone) {
  return new Intl.DateTimeFormat("sv-SE",{timeZone,year:"numeric",month:"2-digit",day:"2-digit"}).format(date);
}
function prune(root, now, opts, recent, newest) {
  const entries=[];
  for (const dir of fs.readdirSync(root,{withFileTypes:true})) {
    if (!dir.isDirectory() || !/^\d{8}$/.test(dir.name)) continue;
    for (const f of fs.readdirSync(path.join(root,dir.name),{withFileTypes:true})) {
      if(!f.isFile() || /\.(sha256|path)$/.test(f.name)) continue;
      const file=path.join(root,dir.name,f.name);
      const stat=fs.statSync(file,{throwIfNoEntry:false});
      if(stat) entries.push({file,stat});
    }
  }
  let total=entries.reduce((n,e)=>n+e.stat.size,0);
  const removed=new Set();
  for(const {file,stat} of entries.sort((a,b)=>a.stat.mtimeMs-b.stat.mtimeMs ||
    Number(a.file===newest)-Number(b.file===newest))) {
    if(now-stat.mtimeMs <= opts.ttlDays*86400000 && total <= opts.maxMB*1048576) break;
    fs.rmSync(file,{force:true});
    fs.rmSync(file+".sha256",{force:true});
    fs.rmSync(file+".path",{force:true});
    removed.add(file);
    total-=stat.size;
  }
  for(const [source,entry] of recent) if(removed.has(entry.file)) recent.delete(source);
}
export function backupWriter(home) {
  const recent=new Map();
  return (file,opts,zone) => {
    file=canonical(file);
    if (file.split(path.sep).some(p=>[".git","node_modules"].includes(p))) return;
    const stat=fs.statSync(file,{throwIfNoEntry:false});
    if (!stat?.isFile() || stat.size>5*1048576) return;
    if(stat.size > opts.maxMB*1048576) throw new Error("Backup exceeds capacity quota");
    const now=new Date(), key=dayKey(now,zone).replaceAll("-","");
    const root=path.join(home,"backups"), dir=path.join(root,key);
    fs.mkdirSync(dir,{recursive:true});
    const cached=recent.get(file);
    if(cached && now-cached.at < opts.dedupMin*60000 && cached.size===stat.size && cached.mtimeMs===stat.mtimeMs && fs.existsSync(cached.file)) return cached.file;
    const clock=new Intl.DateTimeFormat("sv-SE",{timeZone:zone,hour:"2-digit",minute:"2-digit",second:"2-digit"}).format(now).replaceAll(":","");
    // Leave room for the timestamp, collision suffix and sidecars on all filesystems.
    let label="";
    for(const ch of path.basename(file)){
      if(Buffer.byteLength(label+ch)>200) break;
      label+=ch;
    }
    const stem=path.join(dir,digest(file,"sha1").slice(0,12)+"__"+label+"."+clock);
    const data=fs.readFileSync(file);
    if(data.length > opts.maxMB*1048576) throw new Error("Backup exceeds capacity quota");
    let dest,fd;
    // A pruned snapshot's ID must not select a later version from the same second.
    for(;;){
      dest=stem+"."+((1n<<64n) | randomBytes(8).readBigUInt64BE());
      try {fd=fs.openSync(dest,"wx",0o600);break;}
      catch(e){if(e.code!=="EEXIST") throw e;}
    }
    try {
      try {fs.writeFileSync(fd,data);} finally {fs.closeSync(fd);}
      fs.writeFileSync(dest+".path",file,{flag:"wx",mode:0o600});
      fs.writeFileSync(dest+".sha256",digest(data),{flag:"wx",mode:0o600});
    } catch(error){
      for(const suffix of ["",".sha256",".path"]) fs.rmSync(dest+suffix,{force:true});
      throw error;
    }
    prune(root,now,opts,recent,dest);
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
