import { openSync, closeSync, statSync, readSync } from "node:fs";
import { homedir } from "node:os";
import { resolve, join } from "node:path";

// Read only bounded local files. The key includes the path when the home changes.
export function cachedReader() {
  const entries = new Map();
  return (path, maxBytes = 65536) => {
    try {
      const stat = statSync(path);
      if (!stat.isFile()) return "";
      const cached = entries.get(path);
      if (cached && cached.size === stat.size && cached.time === stat.mtimeMs) return cached.text;
      const bytes = Buffer.alloc(Math.min(maxBytes, stat.size));
      const fd = openSync(path, "r");
      let count;
      try {
        count = readSync(fd, bytes, 0, bytes.length, 0);
      } finally {
        closeSync(fd);
      }
      let used = bytes.subarray(0, count);
      if (count < stat.size) used = used.subarray(0, Math.max(0, used.lastIndexOf(10)));
      const text = new TextDecoder("utf-8", { fatal: true }).decode(used);
      entries.set(path, { size: stat.size, time: stat.mtimeMs, text });
      return text;
    } catch {
      entries.delete(path);
      return "";
    }
  };
}

export function chiefHome(config) {
  return resolve(process.env.DSH_CHIEF_HOME || config?.chiefHome || join(homedir(), ".dsh-chief"));
}

export function loadConfig(home, read) {
  try {
    const value = JSON.parse(read(join(home, "config.json")).replace(/^\uFEFF/, ""));
    const { assistantName, callUser } = value.identity;
    if (typeof assistantName !== "string" || typeof callUser !== "string") return null;
    return value;
  } catch {
    return null;
  }
}
