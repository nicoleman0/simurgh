#!/usr/bin/env python3
"""Start a small issue worker with Simurgh's routing defaults."""

import argparse
import os
import sys
from pathlib import Path


def route(role, cli):
    table = Path(__file__).resolve().parents[1] / "routing.md"
    for line in table.read_text().splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) == 5 and cells[:2] == [role, cli] and cells[2] == "small":
            return cells[3], cells[4]
    raise SystemExit(f"Missing {role} / {cli} / small row in {table.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=["build", "screen", "full-review", "coordinator"])
    parser.add_argument("--orca", required=True, help="Orca executable selected for this session")
    parser.add_argument("--builder", choices=["codex", "claude", "opencode"], default="codex")
    parser.add_argument("--reason", help="Reason for an escalation or explicit route override")
    # Parse the Orca arguments separately so flags such as --worktree pass through unchanged.
    if "--" not in sys.argv[1:]:
        parser.error("Separate the Orca worker-start arguments with --")
    boundary = sys.argv.index("--")
    parser_arguments = sys.argv[1:boundary]
    worker = sys.argv[boundary + 1:]
    args = parser.parse_args(parser_arguments)
    custom = any(flag.split("=")[0] in {"--agent", "--model", "--effort", "--terminal"}
                 for flag in worker)
    override = custom or args.role in {"full-review", "coordinator"} or args.builder == "opencode"
    if override:
        if not (args.reason or "").strip():
            parser.error("Supply --reason for this route and record it on the issue")
        if not {"--agent", "--model"}.issubset(worker):
            parser.error("Pass the explicit --agent and --model from routing.md after --")
        agents = worker[worker.index("--agent") + 1:][:1]
        if len(agents) != 1 or agents[0] not in {"codex", "claude", "opencode"}:
            parser.error("Specify one supported CLI after --agent")
        if args.role in {"screen", "full-review"} and agents[0] == args.builder:
            parser.error("Use a different CLI for independent review")
        if agents[0] != "opencode" and "--effort" not in worker:
            parser.error("Pass --effort for the selected agent")
        print(f"Small issue dispatch: {args.reason}", file=sys.stderr, flush=True)
    else:
        cli = args.builder if args.role == "build" else "opencode"
        model, effort = route("Builder" if args.role == "build" else "Review screen", cli)
        worker += ["--agent", cli, "--model", model]
        if effort != "n/a":
            worker += ["--effort", effort]
    os.execvp(args.orca, [args.orca, "orchestration", "worker-start", *worker])


if __name__ == "__main__":
    main()
