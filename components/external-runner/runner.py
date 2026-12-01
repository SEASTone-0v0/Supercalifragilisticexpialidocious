#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P6 统一执行器 Runner：CodeBuddy / Kimi Code 两后端。
职责：命令构造、cwd 隔离、env 注入、JSON 解析、session/usage 记录、
超时与进程树 kill（Windows taskkill /T /F）、结果落盘。
边界（实测登记）：Kimi 默认即可写文件→cwd 限定+目录 diff 监控；
CodeBuddy --bg 不可用→一律前台子进程管理；费用仅有 token 代理计量。
"""
import argparse, json, os, subprocess, sys, time, uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KIMI_EXE = ROOT / "kimi-code-native" / "bin" / "kimi.exe"
KIMI_HOME = ROOT / "kimi-code-home"
CB_CMD = ROOT / "codebuddy-cli" / "node_modules" / ".bin" / "codebuddy.cmd"
RUNS = ROOT / "runs"


def snapshot(workdir: Path):
    return {str(p.relative_to(workdir)): p.stat().st_size
            for p in workdir.rglob("*") if p.is_file()}


def kill_tree(pid: int):
    r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).strip()


def run(args):
    workdir = Path(args.workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    RUNS.mkdir(exist_ok=True)
    run_id = f"run-{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    env = dict(os.environ)
    if args.backend == "kimi":
        cmd = [str(KIMI_EXE), "-p", args.prompt, "--output-format", "stream-json"]
        env["KIMI_CODE_HOME"] = str(KIMI_HOME)
    else:
        cmd = ["cmd", "/c", str(CB_CMD), "-p", args.prompt,
               "--output-format", "json", "--strict-mcp-config"]
        if not args.allow_write:
            cmd += ["--tools", ""]
    before = snapshot(workdir)
    out_path = RUNS / f"{run_id}.stdout.log"
    t0 = time.time()
    with out_path.open("w", encoding="utf-8") as out:
        proc = subprocess.Popen(cmd, cwd=str(workdir), env=env,
                                stdout=out, stderr=subprocess.STDOUT)
        (RUNS / f"{run_id}.pid").write_text(str(proc.pid))
        timed_out = False
        try:
            code = proc.wait(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc.pid)
            code = proc.wait(timeout=15)
    duration_ms = int((time.time() - t0) * 1000)
    after = snapshot(workdir)
    raw = out_path.read_text(encoding="utf-8", errors="replace")
    result_text, session_id, usage, is_error = None, None, None, None
    try:
        if args.backend == "codebuddy":
            events = json.loads(raw)
            for e in events:
                if e.get("type") == "result":
                    result_text = e.get("result")
                    session_id = e.get("session_id")
                    usage = e.get("usage")
                    is_error = e.get("is_error")
        else:
            for line in raw.splitlines():
                try:
                    e = json.loads(line)
                except Exception:
                    continue  # 非 JSON 行（banner/警告）跳过，不拖垮整体解析
                if e.get("role") == "assistant" and e.get("content"):
                    result_text = e["content"]
                if e.get("type") == "session.resume_hint":
                    session_id = e.get("session_id")
    except Exception as ex:  # 输出不可解析也是结果，如实记录
        result_text = f"<unparseable output: {ex}>"
    report = {
        "run_id": run_id, "backend": args.backend, "exit_code": code,
        "timed_out": timed_out, "duration_ms": duration_ms,
        "session_id": session_id, "usage": usage, "is_error": is_error,
        "result_text": result_text,
        "files_created": sorted(set(after) - set(before)),
        "files_modified": sorted(k for k in after if k in before and before[k] != after[k]),
        "stdout_log": str(out_path), "workdir": str(workdir),
        "pid": proc.pid,
    }
    (RUNS / f"{run_id}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in
                      ("run_id", "exit_code", "timed_out", "duration_ms",
                       "session_id", "files_created", "files_modified",
                       "usage", "result_text")},
                     ensure_ascii=False))
    return 0 if code == 0 and not timed_out else 1


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--backend", choices=["kimi", "codebuddy"], required=True)
    r.add_argument("--prompt", required=True)
    r.add_argument("--workdir", required=True)
    r.add_argument("--timeout", type=int, default=180)
    r.add_argument("--allow-write", action="store_true",
                   help="CodeBuddy 不传 --tools 空（仍受默认审批门）；Kimi 无审批门，靠 cwd+diff")
    k = sub.add_parser("kill")
    k.add_argument("--pid", type=int, required=True)
    args = ap.parse_args()
    if args.cmd == "kill":
        code, msg = kill_tree(args.pid)
        print(msg)
        return code
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
