"""Run an external CLI and journal only its outcome and numeric usage."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import uuid
from time import monotonic
from accounting import append_event, settings


def kill_tree(pid):
    if os.name == "nt":
        return subprocess.run(["taskkill","/PID",str(pid),"/T","/F"], capture_output=True,
                              creationflags=subprocess.CREATE_NO_WINDOW).returncode
    os.killpg(pid, signal.SIGKILL)
    return 0


def cli_command(args):
    exe = os.environ.get(args.backend.upper()+"_EXE") or shutil.which(args.backend)
    if not exe:
        raise ValueError("backend unavailable")
    cmd = [exe]
    if exe.lower().endswith((".cmd",".bat")):
        # Read npm's node entry rather than interpolating the task into cmd.exe.
        import re
        shim = Path(exe)
        match = re.search(r'"%dp0%[\\/]([^"]+\.(?:js|cjs|mjs))"', shim.read_text(encoding="utf8"), re.I)
        if not match:
            raise ValueError("supply a native backend executable")
        cmd = [shutil.which("node") or "node", str(shim.parent/match[1])]
    cmd += ["-p", args.prompt, "--output-format", "stream-json" if args.backend=="kimi" else "json"]
    if args.backend=="codebuddy":
        cmd.append("--strict-mcp-config")
        if not args.allow_write:
            cmd += ["--tools",""]
    return cmd


def run(args):
    home,cfg = settings()
    event = dict(kind="external-settle",backend=args.backend,run_id=uuid.uuid4().hex,
                 exit_code=None,timed_out=False,ok=False,costCNY=None)
    hold = cfg["budget"].get("externalPreholdCNY", {}).get(args.backend)
    if hold:
        append_event(home,cfg["budget"]["timezone"], dict(event,kind="external-prehold",ok=None,preholdCNY=hold))
    started = monotonic()
    answer = None
    try:
        workdir = Path(args.workdir).resolve()
        workdir.mkdir(parents=True,exist_ok=True)
        proc = subprocess.Popen(cli_command(args),cwd=workdir,stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                start_new_session=os.name!="nt",
                                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        try:
            raw,_ = proc.communicate(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            event["timed_out"] = True
            kill_tree(proc.pid)
            raw,_ = proc.communicate()
        event["exit_code"] = proc.returncode
        event["ok"] = proc.returncode==0 and not event["timed_out"]
        text = raw.decode("utf-8-sig","replace")
        records = []
        try:
            records = json.loads(text)
            if not isinstance(records,list):
                records = [records]
        except ValueError:
            for line in text.splitlines():
                try:
                    records.append(json.loads(line))
                except ValueError:
                    continue
        for row in records:
            if not isinstance(row,dict):
                continue
            if row.get("type")=="result" or row.get("role")=="assistant":
                answer = row.get("result", row.get("content"))
                if row.get("is_error"):
                    event["ok"] = False
                usage = row.get("usage")
                if isinstance(usage,dict):
                    event["usage"] = {k:v for k,v in usage.items()
                                      if k in {"input_tokens","output_tokens","cache_read_input_tokens","cache_creation_input_tokens"}
                                      and type(v) is int and v>=0}
                cost = row.get("costCNY")
                if type(cost) in (float,int) and cost>=0:
                    event["costCNY"] = cost
        if args.backend in cfg["budget"]["subscriptionProviders"]:
            event["costCNY"] = 0
    except (OSError,ValueError):
        event["ok"] = False
    finally:
        event["duration_ms"] = round((monotonic()-started)*1000)
        append_event(home,cfg["budget"]["timezone"],event)
    print(json.dumps(dict(**event,result_text=answer),ensure_ascii=True))
    return 0 if event["ok"] else 1


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest="cmd",required=True)
    cmd=sub.add_parser("run")
    cmd.add_argument("--backend",choices=["kimi","codebuddy"],required=True)
    cmd.add_argument("--prompt",required=True)
    cmd.add_argument("--workdir",required=True)
    cmd.add_argument("--timeout",type=int,default=180)
    cmd.add_argument("--allow-write",action="store_true")
    sub.add_parser("kill").add_argument("--pid",type=int,required=True)
    args=parser.parse_args()
    if args.cmd=="kill" and args.pid<=0:
        parser.error("positive pid required")
    raise SystemExit(kill_tree(args.pid) if args.cmd=="kill" else run(args))
