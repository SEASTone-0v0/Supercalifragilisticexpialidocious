import io, json, sys, os
import zstandard as zstd

# 用法：python read_session.py <会话目录或zstd全路径>
arg = sys.argv[1]
PATH = arg if arg.endswith(".zstd") else os.path.join(arg, "session.v4.jsonl.zstd")
data = zstd.ZstdDecompressor().stream_reader(open(PATH, "rb")).read().decode("utf-8", "replace")
lines = [l for l in data.splitlines() if l.strip()]
print("TOTAL LINES:", len(lines))
rows = []
for i, l in enumerate(lines):
    try:
        o = json.loads(l)
    except Exception:
        continue
    t = o.get("type") or o.get("kind") or ""
    rows.append((i, t, o))
from collections import Counter
print(Counter(t for _, t, _ in rows))
print("=== last 12 entries overview ===")
for i, t, o in rows[-12:]:
    s = json.dumps(o, ensure_ascii=False)
    print(i, t, s[:300].replace("\\n", " "))
print("=== 用户消息与助手正文 ===")
for i, t, o in rows:
    d = o.get("data") or {}
    if t == "user/message":
        c = d.get("content")
        print(f"--- USER[{i}] ---")
        print((c if isinstance(c, str) else json.dumps(c, ensure_ascii=False))[:1200])
    elif t == "assistant/message":
        m = d.get("message") or {}
        for c in m.get("content") or []:
            if isinstance(c, dict) and c.get("type") == "text":
                print(f"--- ASSISTANT[{i}] ---")
                print(c.get("text", "")[:1500])
