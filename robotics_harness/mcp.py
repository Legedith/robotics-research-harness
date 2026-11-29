"""Project-bound Model Context Protocol tools over standard input and output."""

import json
from pathlib import Path
import re
import sqlite3
import sys

from . import __version__, capability, discovery, study, team
from .product import workflow_catalog
from .records import HarnessError, canonical, unique_keys
from .runner import verify
from .store import Project


PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26")
MAX_MESSAGE = 1024 * 1024
IDENTIFIER = {"type": "string", "pattern": "^[a-f0-9]{20}$"}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 100}


def definition(name, description, properties=None, required=()):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties or {},
                            "required": list(required), "additionalProperties": False},
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}}


TOOLS = {entry["name"]: entry for entry in (
    definition("project_status", "Read recent prepared runs, measured outcomes and review pointers.",
               {"run_id": IDENTIFIER, "limit": LIMIT}),
    definition("verify_run", "Independently verify identities and the declared verdict of a project run.",
               {"run_id": IDENTIFIER}, ("run_id",)),
    definition("workflows", "Find a robotics investigation recipe and suggested specialist roles.",
               {"name": {"type": "string", "maxLength": 64}}),
    definition("specialists", "Discover the available specialist roles and handoff instructions."),
    definition("team_state", "Read the specialist queue and evidence review status.", {"limit": LIMIT}),
    definition("capability_state", "Count recorded engineering failures, proposed improvements and retained capabilities."),
    definition("discovery_state", "Summarize domain discovery coverage and experiment blockers."),
    definition("study_state", "Read a registered paired study or list project studies.", {"study_id": IDENTIFIER}),
    definition("evaluate_study", "Recompute the effect across verified, comparable pairs.",
               {"study_id": IDENTIFIER}, ("study_id",)),
)}


def validate(tool, arguments):
    schema = tool["inputSchema"]
    properties = schema["properties"]
    if not isinstance(arguments, dict) or set(arguments) - set(properties) or set(schema["required"]) - set(arguments):
        raise HarnessError("arguments do not match the tool's declared fields")
    for key, value in arguments.items():
        field = properties[key]
        if field["type"] == "integer":
            valid = type(value) is int and field["minimum"] <= value <= field["maximum"]
        else:
            valid = isinstance(value, str) and len(value) <= field.get("maxLength", 64)
            if valid and "pattern" in field:
                valid = re.fullmatch(field["pattern"], value) is not None
        if not valid:
            raise HarnessError(f"invalid argument {key}")


def attempt_view(attempt):
    allowed = ("attempt", "environment", "status", "verdict", "metrics", "files", "exit_code", "elapsed_seconds")
    return {field: attempt[field] for field in allowed if field in attempt}


def status_view(value, limit, include_content):
    runs = value["runs"]
    result = {"total_runs": len(runs), "runs": [], "note_count": len(value["notes"]),
              "external_evidence_count": len(value["external_evidence"])}
    for run in runs[-limit:]:
        details = {key: run[key] for key in ("run_id", "plan_sha256", "environment", "intake_changed", "max_attempts")
                   if key in run}
        details["plan_readable"] = "plan_error" not in run
        details["attempts"] = [attempt_view(attempt) for attempt in run["attempts"][-10:]]
        if include_content:
            details["question"] = run.get("question")
        result["runs"].append(details)
    if include_content:
        result.update(intake=value["intake"], notes=value["notes"][-limit:])
    return result


def team_view(value, limit, include_content):
    result = {"paused": value["paused"], "total_tasks": len(value["tasks"]),
              "total_findings": len(value["findings"]), "total_reviews": len(value["reviews"])}
    if include_content:
        for key in ("tasks", "findings", "reviews"):
            result[key] = value[key][-limit:]
        return result
    groups = {"tasks": ("id", "kind", "state", "profile", "run_id"),
              "findings": ("id", "task_id", "claim"), "reviews": ("id", "task_id", "finding_id", "decision")}
    for name, properties in groups.items():
        result[name] = [{key: item[key] for key in properties if key in item} for item in value[name][-limit:]]
    return result


def call(root, name, args, include_content):
    if name == "workflows":
        return workflow_catalog(args.get("name"))
    if name == "specialists":
        return {"profiles": team.profiles()}
    with Project(root, readonly=True) as project:
        if name == "project_status":
            return status_view(project.status(args.get("run_id")), args.get("limit", 20), include_content)
        if name == "verify_run":
            checked = verify(project, args["run_id"])
            result = {key: checked[key] for key in ("run_id", "plan_sha256", "environment", "integrity", "settled")}
            result["attempts"] = [attempt_view(attempt) for attempt in checked["attempts"][-10:]]
            result["integrity_issue_count"] = len(checked["errors"])
            if include_content:
                result["expectation"] = checked["expectation"]
            return result
        if name == "team_state":
            return team_view(team.team_status(project), args.get("limit", 20), include_content)
        if name == "capability_state":
            ledger = capability.capability_status(project)
            return {key: len(ledger[key]) for key in capability.TABLES}
        if name == "discovery_state":
            result = discovery.status(project)
            if not include_content:
                for record in result["records"]:
                    record.pop("domain", None)
            return result
        if name == "study_state":
            result = study.status(project, args.get("study_id"))
            if not include_content:
                for item in result.get("studies", [result]):
                    item.pop("name", None)
            return result
        if name == "evaluate_study":
            return study.evaluate(project, args["study_id"])
    raise HarnessError("unknown MCP tool")


def result_message(id, *, value=None, code=None, message=None):
    data = {"jsonrpc": "2.0", "id": id}
    if code is None:
        data["result"] = value
    else:
        data["error"] = {"code": code, "message": message}
    return data


def tool_result(value, *, error=False):
    result = {"content": [{"type": "text", "text": canonical(value).decode()}], "isError": error}
    if not error:
        result["structuredContent"] = value
    if len(canonical(result)) > MAX_MESSAGE:
        return tool_result({"error": "Tool output exceeds the message limit. Narrow the query or use the local CLI."}, error=True)
    return result


def process(root, request, phase, include_content):
    if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
            or not isinstance(request.get("method"), str)):
        return result_message(None, code=-32600, message="Invalid Request"), phase
    method, id = request["method"], request.get("id")
    if "id" not in request:
        if method == "notifications/initialized" and phase == "initializing":
            phase = "ready"
        return None, phase
    if type(id) not in (int, str):
        return result_message(None, code=-32600, message="Invalid request ID"), phase
    params = request.get("params", {})
    if not isinstance(params, dict):
        return result_message(id, code=-32602, message="Invalid params"), phase
    if method == "initialize" and phase == "new":
        version = params.get("protocolVersion")
        client = params.get("clientInfo")
        if (not isinstance(version, str) or not isinstance(params.get("capabilities"), dict)
                or not isinstance(client, dict)
                or any(not isinstance(client.get(field), str) or not client[field] for field in ("name", "version"))):
            return result_message(id, code=-32602, message="Expected protocolVersion, capabilities and client identity"), phase
        value = {"protocolVersion": version if version in PROTOCOLS else PROTOCOLS[0],
                 "capabilities": {"tools": {"listChanged": False}},
                 "serverInfo": {"name": "robotics-harness", "version": __version__},
                 "instructions": "Read-only evidence tools for one operator-selected project. Use local CLI for reviewed experiments."}
        return result_message(id, value=value), "initializing"
    if method == "ping":
        return result_message(id, value={}), phase
    if phase != "ready":
        return result_message(id, code=-32002, message="Server not initialized"), phase
    if method == "tools/list":
        if params.get("cursor") is not None:
            return result_message(id, code=-32602, message="Unknown cursor"), phase
        return result_message(id, value={"tools": list(TOOLS.values())}), phase
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in TOOLS:
            return result_message(id, code=-32602, message="Unknown tool"), phase
        inputs = params.get("arguments", {})
        if not isinstance(inputs, dict):
            return result_message(id, code=-32602, message="Tool arguments must be an object"), phase
        try:
            validate(TOOLS[name], inputs)
            value = tool_result(call(root, name, inputs, include_content))
        except (HarnessError, OSError, sqlite3.Error) as exc:
            message = (str(exc) if include_content or name == "workflows"
                       else "Request could not be completed. Check its inputs and project evidence using the local CLI.")
            value = tool_result({"error": message}, error=True)
        return result_message(id, value=value), phase
    return result_message(id, code=-32601, message="Method not found"), phase


def serve(root, include_content, source=None, destination=None):
    root = root.resolve()
    with Project(root, readonly=True):
        pass
    source = sys.stdin.buffer if source is None else source
    destination = sys.stdout.buffer if destination is None else destination
    phase = "new"
    while line := source.readline(MAX_MESSAGE + 1):
        try:
            if len(line) > MAX_MESSAGE:
                while line and not line.endswith(b"\n"):
                    line = source.readline(MAX_MESSAGE + 1)
                raise ValueError("message too large")
            request = json.loads(line, object_pairs_hook=unique_keys)
            canonical(request)
        except (ValueError, RecursionError):
            response = result_message(None, code=-32700, message="Parse error")
        else:
            response, phase = process(root, request, phase, include_content)
        if response is not None:
            destination.write(canonical(response) + b"\n")
            destination.flush()
    return 0


def register(commands):
    server = commands.add_parser("mcp", help="serve read-only tools for a single project over stdio")
    server.add_argument("project", type=Path)
    server.add_argument("--include-content", action="store_true", help="include project intake and note text")
