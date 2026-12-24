"""Read only the call edges in a serialized Core BehaviorTree, not its payloads."""

import ast
from collections import Counter, defaultdict
from hashlib import sha256
import re
from textwrap import dedent


# Projection of executive/proto/{behavior_tree,behavior_call}.proto, Core
# 50927e35c5c85992b2a4d0b91dabb9cf4172b2d5. '*' means repeated.
EDGES = {
    "Tree": {2: "Node"},
    "Node": {1: "Children", 2: "Children", 3: "Task", 4: "Leaf", 5: "Alternatives",
             6: "Alternatives", 7: "Branch", 8: "Loop", 9: "Retry", 11: "Subtree",
             12: "Decorators", 18: "Leaf", 19: "Leaf"},
    "Children": {1: "*Node"},
    "Alternatives": {1: "*Node", 2: "*Choice"},
    "Choice": {1: "Condition", 2: "Node"},
    "Condition": {4: "Compound", 5: "Compound", 6: "Condition", 9: "Tree"},
    "Compound": {1: "*Condition"},
    "Decorators": {1: "Condition"},
    "Branch": {1: "Condition", 2: "Node", 3: "Node"},
    "Loop": {1: "Condition", 2: "Node"},
    "Retry": {1: "Node", 5: "Node"},
    "Subtree": {11: "Tree"},
    "Task": {3: "Call", 5: "Code"},
    "Call": {1: "string", 3: "Parameters", 4: "*Assignment", 5: "*Resource"},
    "Parameters": {1: "string"},
    "Assignment": {},
    "Resource": {1: "string", 2: "Binding"},
    "Binding": {1: "string", 2: "string"},
    "Code": {1: "Python"}, "Python": {1: "string"}, "Leaf": {},
}


def tree_type():
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

    file = descriptor_pb2.FileDescriptorProto(name="inventory.proto", syntax="proto2")
    for name, edges in EDGES.items():
        msg = file.message_type.add(name=name)
        for number, target in edges.items():
            field = msg.field.add(name=f"f{number}", number=number)
            field.label = field.LABEL_REPEATED if target.startswith("*") else field.LABEL_OPTIONAL
            if target == "string":
                field.type = field.TYPE_STRING
            else:
                field.type = field.TYPE_MESSAGE
                field.type_name = "." + target.lstrip("*")
    schema = descriptor_pool.DescriptorPool().Add(file)
    return message_factory.GetMessageClass(schema.message_types_by_name["Tree"])


NODE_KINDS = {1: "sequence", 2: "parallel", 3: "task", 4: "fail", 5: "selector",
              6: "fallback", 7: "branch", 8: "loop", 9: "retry", 11: "subtree",
              12: "decorators", 18: "data", 19: "debug"}


def inspect(path, include_paths=False):
    try:
        from google.protobuf.message import DecodeError
    except ImportError:
        raise ValueError("Install robotics-research-harness[core] to read binary trees.") from None
    limit = 32 * 1024 * 1024
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("BehaviorTree exceeds the 32 MiB inventory limit")
    try:
        tree = tree_type().FromString(data)
    except DecodeError:
        raise ValueError("Cannot decode BehaviorTree") from None
    counts = Counter()
    calls = Counter()
    signatures = defaultdict(Counter)
    bodies = Counter()
    imports = set()
    unparsed = 0
    sites = []
    stack = [(tree, "root")]
    while stack:
        msg, location = stack.pop()
        name = msg.DESCRIPTOR.name
        counts[name] += 1
        fields = msg.ListFields()
        if name == "Python":
            body = msg.f1
            if not body.strip():
                continue
            digest = sha256(body.encode()).hexdigest()
            bodies[digest] += 1
            if bodies[digest] > 1:
                continue
            # Treat code as data. Do not import modules or evaluate expressions.
            try:
                if len(body) > 128_000:
                    raise ValueError("body too large")
                syntax = ast.parse(dedent(body))
            except (ValueError, SyntaxError, RecursionError):
                unparsed += 1
                continue
            for node in ast.walk(syntax):
                if isinstance(node, ast.Import):
                    imports.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    imports.add("." * node.level + (node.module or ""))
            continue
        if name == "Call":
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", msg.f1):
                raise ValueError("Missing or invalid skill ID")
            calls[msg.f1] += 1
            if include_paths:
                sites.append({"skill": msg.f1, "path": location})
            # Keep slot names and binding kinds, never handles, expressions or parameter values.
            parameter = msg.f3.f1.rsplit("/", 1)[-1]
            if parameter and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,511}", parameter):
                raise ValueError("Invalid parameter type")
            slots = []
            for item in msg.f5:
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", item.f1):
                    raise ValueError("Invalid resource slot")
                kind = "handle" if item.f2.f1 else "reference" if item.f2.f2 else "unknown"
                slots.append((item.f1, kind))
            signatures[msg.f1][parameter, tuple(sorted(slots)), bool(msg.f4)] += 1
            continue
        if name in ("Tree", "Task", "Node") and sum(f.number != 12 for f, _ in fields) != 1:
            raise ValueError("Missing or ambiguous tree, node or task type")
        for field, value in reversed(fields):
            target = EDGES[name][field.number]
            label = NODE_KINDS[field.number] if name == "Node" else f"{name}.{field.number}"
            if target.startswith("*"):
                for i in reversed(range(len(value))):
                    stack.append((value[i], f"{location}/{label}[{i}]"))
            else:
                stack.append((value, f"{location}/{label}"))
    return {"sha256": sha256(data).hexdigest(), "nodes": counts["Node"],
            **({"call_sites": sites} if include_paths else {}),
            "signatures": {skill: [
                {"parameter_type": param or None, "slots": dict(slots),
                 "has_assignments": dynamic, "count": count}
                for (param, slots, dynamic), count in sorted(variants.items())]
                for skill, variants in sorted(signatures.items())},
            "skill_calls": dict(sorted(calls.items())), "opaque_code_tasks": counts["Code"],
            "python": {"body_count": sum(bodies.values()), "unique_bodies": len(bodies),
                       "unparsed_unique_bodies": unparsed, "static_imports": sorted(imports)},
            "scope": "Static call sites and imports only. Parameters, dynamic dependencies and behavior unverified."}
