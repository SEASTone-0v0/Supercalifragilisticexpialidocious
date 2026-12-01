import argparse
from importlib.metadata import version


def main() -> int:
    parser = argparse.ArgumentParser(prog="datongling", description="大统领本地工作台")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('datongling')}")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "ask", "todo", "check", "bg", "rebuild"):
        commands.add_parser(name, help="后续里程碑实现")
    args = parser.parse_args()
    parser.exit(2, f"{args.command} 将在后续里程碑实现。\n")


if __name__ == "__main__":
    raise SystemExit(main())
