"""Command-line entry point for agents and operators."""

import argparse
import json
from pathlib import Path
import signal
import sqlite3
import sys

from . import __version__, artifacts, capability, diagnostics, discovery, mcp, product, report, study, team
from . import core, lab
from .records import ENVIRONMENTS, HarnessError
from .runner import capabilities, execute, recover, verify
from .store import NOTE_KINDS, STAGES, Project, init_project


def parser():
    cli = argparse.ArgumentParser(
        prog="robotics-harness",
        description="Plan, run and review robotics investigations with your coding agent.",
        epilog="Try 'demo PROJECT', browse 'workflow', or preview 'setup WORKSPACE'. Commands emit JSON.",
    )
    cli.add_argument("--version", action="version", version=__version__)
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="discover local tools without starting services")
    init = commands.add_parser("init", help="create a local investigation project")
    init.add_argument("project", type=Path)
    init.add_argument("--task", required=True)
    init.add_argument("--success", required=True)
    status = commands.add_parser("status", help="read intake, attempts, notes, and evidence")
    status.add_argument("project", type=Path)
    status.add_argument("--run", help="focus on one experiment and relevant notes")
    status.add_argument("--query", help="filter notes by text")
    prepare = commands.add_parser("prepare", help="freeze the intake, experiment spec and declared inputs")
    prepare.add_argument("project", type=Path)
    prepare.add_argument("spec", type=Path)
    for name, description in (
        ("run", "make one bounded attempt with a reviewed offline or simulation adapter"),
        ("recover", "reconcile an abandoned attempt without running the adapter"),
        ("verify", "independently recompute evidence identities and the scoped verdict"),
    ):
        command = commands.add_parser(name, help=description)
        command.add_argument("project", type=Path)
        command.add_argument("run_id")
    note = commands.add_parser("note", help="save a finding or supersede a previous note")
    note.add_argument("project", type=Path)
    note.add_argument("--kind", choices=NOTE_KINDS, required=True)
    note.add_argument("--text", required=True)
    note.add_argument("--run")
    note.add_argument("--supersedes", type=int)
    evidence = commands.add_parser("evidence", help="retain and label externally observed evidence")
    evidence.add_argument("project", type=Path)
    evidence.add_argument("--stage", choices=STAGES, required=True)
    evidence.add_argument("--environment", choices=(*ENVIRONMENTS, "hardware"), required=True)
    evidence.add_argument("--artifact", required=True, type=Path)
    evidence.add_argument("--summary", required=True)
    evidence.add_argument("--run")
    for module in (core, lab, product, diagnostics, study, team, report, mcp, capability, artifacts, discovery):
        module.register(commands)
    return cli


def interrupted(_signal, _frame):
    raise KeyboardInterrupt


def dispatch(args):
    if args.command == "lab":
        return lab.dispatch(args)
    if args.command == "core-lab":
        return product.export_core_lab(args.target), 0
    if args.command == "core":
        return core.dispatch(args)
    if args.command == "doctor":
        return capabilities(), 0
    if args.command == "init":
        return init_project(args.project, args.task, args.success), 0
    if args.command == "setup":
        return product.setup(args.target, args.client, args.apply), 0
    if args.command == "workflow":
        return product.workflow_catalog(args.name), 0
    if args.command == "demo":
        return product.demo(args.project, args.case, args.output)
    extensions = {"inspect": diagnostics, "study": study, "team": team, "report": report,
                  "capability": capability, "artifact": artifacts, "discover": discovery}
    if args.command in extensions:
        return extensions[args.command].dispatch(args)
    with Project(args.project) as project:
        match args.command:
            case "status":
                return project.status(args.run, args.query), 0
            case "prepare":
                return project.prepare(args.spec), 0
            case "run":
                previous = signal.signal(signal.SIGTERM, interrupted)
                try:
                    value = execute(project, args.run_id)
                finally:
                    signal.signal(signal.SIGTERM, previous)
                return value, int(value["verdict"] != "met")
            case "recover":
                return recover(project, args.run_id), 0
            case "verify":
                value = verify(project, args.run_id)
                return value, int(not (value["integrity"] and value["settled"]))
            case "note":
                return project.note(args.kind, args.text, args.run, args.supersedes), 0
            case "evidence":
                return project.evidence(args.stage, args.environment, args.artifact, args.summary, args.run), 0
    raise HarnessError("unknown command")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "mcp":
            return mcp.serve(args.project, args.include_content)
        value, code = dispatch(args)
        print(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False))
        return code
    except KeyboardInterrupt:
        print("robotics-harness: interrupted", file=sys.stderr)
        return 130
    except (HarnessError, OSError, sqlite3.Error) as exc:
        print(f"robotics-harness: {exc}", file=sys.stderr)
        return 2
