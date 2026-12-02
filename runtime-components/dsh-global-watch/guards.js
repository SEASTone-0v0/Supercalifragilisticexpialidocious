import fs from "node:fs";
import path from "node:path";
import {createHash} from "node:crypto";

export const digest = (bytes, kind="sha256") => createHash(kind).update(bytes).digest("hex");
export function canonical(input) {
  let p = path.resolve(input);
  const tail = [];
  for (;;) {
    try { fs.lstatSync(p); break; }
    catch (e) {
      if (e.code !== "ENOENT" || path.dirname(p) === p) throw e;
      tail.unshift(path.basename(p));
      p = path.dirname(p);
    }
  }
  const target = path.join(fs.realpathSync.native(p), ...tail);
  return process.platform === "win32" ? target.toLowerCase() : target;
}
export function inside(root, p) {
  const rel = path.relative(root,p);
  return !rel || (rel !== ".." && !rel.startsWith(".."+path.sep) && !path.isAbsolute(rel));
}
export function workspace(cfg, target) {
  return Object.entries(cfg.workspaces.roots).map(([id,root])=>[id,canonical(root)])
    .filter(([,root])=>inside(root,target)).sort((a,b)=>b[1].length-a[1].length)[0]?.[0];
}
export function matches(cfg, rules, target) {
  return rules.some(rule => {
    if (path.isAbsolute(rule)) return inside(canonical(rule),target);
    const i = rule.indexOf(":");
    const root = cfg.workspaces.roots[rule.slice(0,i)];
    return i >= 0 && root && inside(canonical(path.join(root,rule.slice(i+1))),target);
  });
}

export function ingestGate(cfg,home,args,cwd) {
  try {
    const content = [];
    const ids = [];
    let blocked = false;
    const scan = (v,k) => {
      if (typeof v === "string") {
        if (["source_path","sourcePath","path","file_path","filePath","source"].includes(k)) {
          const file = canonical(path.resolve(cwd,v));
          if (matches(cfg,cfg.guard.sensitivePaths,file)) blocked = true;
          if (fs.existsSync(file) && fs.statSync(file).isFile()) content.push(fs.readFileSync(file,"utf8"));
        }
        if (["doc_id","document_id","documentId","docId"].includes(k)) ids.push(v);
        content.push(v);
      } else if (v && typeof v === "object") Object.entries(v).forEach(([key,value])=>scan(value,key));
    };
    scan(args,"");
    if (blocked) return "sensitive-path";
    const rule = cfg.guard.sensitiveTerms.findIndex(t => t && content.some(s => s.includes(t)));
    if (rule >= 0) return "sensitive-term-"+rule;
    const file = path.join(home,"tombstone-ledger.json");
    let data;
    try { data = JSON.parse(fs.readFileSync(file,"utf8")); }
    catch(e) { if(e.code === "ENOENT" && !fs.lstatSync(file,{throwIfNoEntry:false})) return; throw e; }
    const hashes = new Set(content.flatMap(s=>[digest(s),digest(s.normalize("NFC").replace(/\r\n?/g,"\n"))]));
    if (!Array.isArray(data.tombstones)) return "invalid-ledger";
    for (const row of data.tombstones) {
      const id = row.doc_id ?? row.document_id;
      const stored = [row.content_sha256, ...("normalized_sha256" in row ? [row.normalized_sha256] : [])];
      if (typeof id !== "string" || !id || !stored.every(h=>typeof h === "string" && /^[a-f0-9]{64}$/.test(h))) return "invalid-ledger";
      if (ids.includes(id) || stored.some(h=>hashes.has(h))) return "tombstone";
    }
  } catch { return "ingest-check-failed"; }
}
export function writeTargets(name,args,cwd) {
  if (name === "str_replace_editor" && args.command === "view") return [];
  if (["str_replace_editor","write_file","edit_file","ops_edit_file","ops_write_file","delete_file","write","edit","remove_file"].includes(name)) {
    return [canonical(path.resolve(cwd,args.path ?? args.file_path ?? args.filePath))];
  }
  if (!["bash","ops_bash","shell","powershell","pwsh"].includes(name)) return [];
  const cmd = args.command ?? args.code ?? "";
  if (!/(?:^|[\s;&|])(?:rm|mv|cp|mkdir|touch|tee|del|copy|move|remove-item|move-item|copy-item|set-content|add-content|out-file)\s|>{1,2}/i.test(cmd)) return [];
  const base = path.resolve(cwd,args.workdir ?? ".");
  const words = cmd.match(/"[^"]*"|'[^']*'|[^\s;&|>]+/g) ?? [];
  return words.filter(w=>!w.startsWith("-") && !/^(rm|mv|cp|mkdir|touch|tee|del|copy|move|echo|remove-item|move-item|copy-item|set-content|add-content|out-file)$/i.test(w))
    .map(w=>canonical(path.resolve(base,w.replace(/^["']|["']$/g,""))));
}
