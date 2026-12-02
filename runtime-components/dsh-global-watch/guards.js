import fs from "node:fs";
import path from "node:path";
import {createHash} from "node:crypto";

export const digest = (bytes, kind="sha256") => createHash(kind).update(bytes).digest("hex");
export function stableJson(args) {
  return JSON.stringify(args, (_, value) => {
    if (!value || typeof value !== "object" || Array.isArray(value)) return value;
    return Object.fromEntries(Object.keys(value).sort().map(key=>[key,value[key]]));
  });
}
export function outboundTerm(args, terms) {
  const strings = [];
  function collect(value) {
    if (typeof value === "string") strings.push(value);
    else if (value && typeof value === "object") {
      for (const [key,item] of Object.entries(value)) {
        strings.push(key);
        collect(item);
      }
    }
  }
  collect(args);
  return terms.findIndex(term=>term && strings.some(s=>s.includes(term)));
}
export function canonical(input, cwd = process.cwd()) {
  const windows = process.platform === "win32";
  if (windows && input.startsWith("\\??\\")) input = "\\\\?\\" + input.slice(4);
  let p = path.resolve(cwd,input);
  if (windows && !p.startsWith("\\\\?\\")) {
    const {root} = path.parse(p);
    const parts = p.slice(root.length).split("\\").map(part => part.replace(/[. ]+$/, ""));
    p = root + parts.filter(Boolean).join("\\");
  }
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
  return windows ? target.toLowerCase() : target;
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

const maxReadBytes = 5 * 1048576;
function readSmallFile(file) {
  const fd = fs.openSync(file,"r");
  try {
    const stat = fs.fstatSync(fd);
    if (!stat.isFile() || stat.size > maxReadBytes) throw new Error("unscannable file");
    const bytes = Buffer.alloc(stat.size + 1);
    let used = 0;
    while (used < bytes.length) {
      const count = fs.readSync(fd,bytes,used,bytes.length-used,null);
      if (!count) break;
      used += count;
    }
    if (used !== stat.size) throw new Error("source changed");
    return bytes.toString("utf8",0,used);
  } finally {
    fs.closeSync(fd);
  }
}

export function ingestGate(cfg,home,args,cwd) {
  try {
    const content = [];
    const ids = [];
    let blocked = false;
    const scan = (v,k) => {
      if (typeof v === "string") {
        if (["source_path","sourcePath","path","file_path","filePath","source"].includes(k)) {
          const file = canonical(v,cwd);
          if (matches(cfg,cfg.guard.sensitivePaths,file)) blocked = true;
          const stat = fs.statSync(file,{throwIfNoEntry:false});
          if (stat?.isFile()) content.push(readSmallFile(file));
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
    try { data = JSON.parse(readSmallFile(file).replace(/^\uFEFF/, "")); }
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
  const resolve = p => canonical(p,cwd);
  if (name === "str_replace_editor" && args.command === "view") return [];
  if (["str_replace_editor","write_file","edit_file","ops_edit_file","ops_write_file","delete_file","write","edit","remove_file"].includes(name)) {
    return [resolve(args.path ?? args.file_path ?? args.filePath)];
  }
  if (name === "apply_patch") {
    const files = new Set();
    let updating = false;
    for (const line of args.input.split(/\r?\n/)) {
      const header = updating ? line.trimEnd() : line.trim();
      const match = /^\*\*\* (Add File|Update File|Delete File|Move to): (.+)$/.exec(header);
      if (!match) continue;
      files.add(resolve(match[2]));
      updating = match[1] === "Update File" || match[1] === "Move to";
    }
    return [...files];
  }
  if (!["bash","ops_bash","shell","powershell","pwsh","terminal_send"].includes(name)) return [];
  const command = args.command ?? args.code ?? args.text ?? "";
  const base = path.resolve(cwd,args.workdir ?? ".");
  // Keep quoted operands intact and consume descriptor duplication and arrows as tokens.
  const tokens = command.match(/\d*>&\d+|\d*>>?|(?:"[^"]*"|'[^']*'|=>|->|[=-](?!>)|[^\s"';&|>=-])+|[;&|\n]/g) ?? [];
  const files = [];
  const add = token => {
    if (!token) return;
    const value = token.replace(/^["']|["']$/g,"");
    if (!/^(?:\/dev\/null|nul|\$null)$/i.test(value)) files.push(canonical(value,base));
  };
  function collectCommand(words) {
    while (["sudo","command","then","do"].includes(words[0])) words.shift();
    const verb=words.shift()?.toLowerCase();
    if (!verb) return;
    const operands=[];
    let destination, namedPath;
    for (let i=0;i<words.length;i++) {
      const arg=words[i];
      if (/^-(?:path|literalpath|filepath)$/i.test(arg)) {
        namedPath=words[++i]; continue;
      }
      if (/^-(?:value|encoding|inputobject)$/i.test(arg)) { i++; continue; }
      if (/^(?:-destination|-t|--target-directory)$/i.test(arg)) {
        destination=words[++i]; continue;
      }
      if (!arg.startsWith("-")) operands.push(arg);
    }
    if (/^(?:cp|copy|copy-item)$/.test(verb)) add(destination ?? operands.at(-1));
    else if (/^(?:set-content|add-content|out-file)$/.test(verb)) add(namedPath ?? operands[0]);
    else if (/^(?:rm|mv|mkdir|touch|tee|del|move|remove-item|move-item)$/.test(verb)) {
      add(namedPath);
      operands.forEach(add);
      add(destination);
    }
  }
  let words=[];
  for (let i=0;i<tokens.length;i++) {
    const token=tokens[i];
    if (/^[;|\n&]$/.test(token)) {
      collectCommand(words);
      words=[];
    } else if (/^\d*>>?$/.test(token)) {
      add(tokens[++i]);
    } else if (!/^\d*>&\d+$/.test(token)) {
      words.push(token);
    }
  }
  collectCommand(words);
  return [...new Set(files)];
}
