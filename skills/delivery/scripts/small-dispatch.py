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


def default_route(role, builder):
    if role == "build":
        return builder, *route("Builder", builder)
    reviewer = {"codex": "claude", "claude": "codex"}[builder]
    return reviewer, *route("Reviewer", reviewer)


def dispatch_herdr(parser, args, worker):
    if args.role not in {"build", "screen"} or args.reason is not None:
        parser.error("Herdr dispatch supports the default build and screen routes. See herdr.md for explicit routes.")
    worker_parser = argparse.ArgumentParser(prog=f"{parser.prog} {args.role} --herdr-core HC --", allow_abbrev=False)
    worker_parser.add_argument("--state", required=True, help="herdr-run.py state directory")
    worker_parser.add_argument("--key", required=True, help="Unique attempt key, such as ENG-123-build-1")
    worker_parser.add_argument("--worktree", required=True)
    worker_parser.add_argument("--spec-file", required=True)
    launch, extra = worker_parser.parse_known_args(worker)
    if any(flag.split("=")[0] in {"--agent", "--model", "--effort"} for flag in extra):
        worker_parser.error("Use herdr-run.py start for an explicit route")

    cli, model, effort = default_route(args.role, args.builder)
    runner = Path(__file__).resolve().with_name("herdr-run.py")
    os.execv(sys.executable, [
        sys.executable, str(runner), "--state", launch.state, "--hc", args.herdr_core, "start", launch.key,
        "--worktree", launch.worktree, "--agent", cli, "--model", model, "--effort", effort,
        "--spec-file", launch.spec_file, *extra,
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=["build", "screen", "full-review", "coordinator"])
    runner = parser.add_mutually_exclusive_group(required=True)
    runner.add_argument("--orca", help="Orca executable selected for this session")
    runner.add_argument("--herdr-core", help="Herdr Core executable, usually hc")
    parser.add_argument("--builder", choices=["codex", "claude"], default="codex")
    parser.add_argument("--reason", help="Reason for an escalation or explicit route override")
    # Parse the Orca arguments separately so flags such as --worktree pass through unchanged.
    if "--" not in sys.argv[1:]:
        if "--help" in sys.argv[1:] or "-h" in sys.argv[1:]:
            parser.print_help()
            return
        parser.error("Separate the worker launch arguments with --")
    boundary = sys.argv.index("--")
    parser_arguments = sys.argv[1:boundary]
    worker = sys.argv[boundary + 1:]
    args = parser.parse_args(parser_arguments)
    if args.herdr_core is not None:
        dispatch_herdr(parser, args, worker)
        return
    custom = any(flag.split("=")[0] in {"--agent", "--model", "--effort", "--terminal"}
                 for flag in worker)
    override = custom or args.role in {"full-review", "coordinator"}
    if override:
        if not (args.reason or "").strip():
            parser.error("Supply --reason for this route and record it on the issue")
        if not {"--agent", "--model"}.issubset(worker):
            parser.error("Pass the explicit --agent and --model from routing.md after --")
        agents = worker[worker.index("--agent") + 1:][:1]
        if len(agents) != 1 or agents[0] not in {"codex", "claude"}:
            parser.error("Specify one supported CLI after --agent")
        if args.role in {"screen", "full-review"} and agents[0] == args.builder:
            parser.error("Use a different CLI for independent review")
        if "--effort" not in worker:
            parser.error("Pass --effort for the selected agent")
        print(f"Small issue dispatch: {args.reason}", file=sys.stderr, flush=True)
    else:
        cli, model, effort = default_route(args.role, args.builder)
        worker += ["--agent", cli, "--model", model]
        if effort != "n/a":
            worker += ["--effort", effort]
    os.execvp(args.orca, [args.orca, "orchestration", "worker-start", *worker])


if __name__ == "__main__":
    main()
