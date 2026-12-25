"""Token estimates for tool descriptions. Only names and numbers leave this module."""

import re

from local_tokens import count_tokens


IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,99}")
EXEC_HEADER = re.compile(r"^## ([\w-]+)[ \t]*\r?$|^### `([\w.-]+)`[ \t]*\r?$", re.M)
SECTIONS = {"clock": "Clock", "image_gen": "Image generation", "web": "Web"}
DEFERRED = re.compile(r"^- (mcp__[\w.-]+)(?=:|[ \t]*\r?$)|^</tools>[ \t]*\r?$", re.M)


def _name(value):
    if isinstance(value, str) and IDENTIFIER.fullmatch(value) and not value.startswith(("sk-", "ghp_", "gAAAA")):
        return value
    return "Other"


def _node(name, tokens, children=None):
    node = {"name": name, "tokens": tokens}
    if children:
        node["children"] = children
    return node


def merge_nodes(existing, added):
    """Accumulate separate deliveries without editing the catalog of an earlier step."""
    groups = {}
    for node in (*existing, *added):
        groups.setdefault(node["name"], []).append(node)
    result = []
    for name, nodes in groups.items():
        total = sum(n["tokens"] for n in nodes)
        children = []
        if any(n.get("children") for n in nodes):
            for n in nodes:
                children.extend(n.get("children") or [_node("General", n["tokens"])])
            children = merge_nodes([], children)
        result.append(_node(name, total, children))
    return result


def _sections(text, total, marks):
    """Split one counted block. BPE boundaries can change when pieces are counted alone."""
    if not marks:
        return []
    starts = [(0, "General"), *marks]
    weights = {}
    for (start, label), (end, _) in zip(starts, starts[1:] + [(len(text), None)]):
        if end > start:
            weights[label] = weights.get(label, 0) + count_tokens(text[start:end])
    # Round cumulative shares so the drill-down always sums to the unsplit estimate.
    denominator = sum(weights.values())
    cumulative = allocated = 0
    children = []
    for label, weight in weights.items():
        cumulative += weight
        boundary = round(total * cumulative / denominator)
        if boundary > allocated:
            children.append(_node(label, boundary - allocated))
        allocated = boundary
    return children


def _exec_sections(text, total):
    headers = list(EXEC_HEADER.finditer(text))
    namespaces = {h[2].split("__", 1)[0] for h in headers if h[2] and "__" in h[2]}
    marks = []
    grouped = False
    for h in headers:
        namespace, tool = h.groups()
        if namespace in SECTIONS or namespace in namespaces:
            grouped = True
            marks.append((h.start(), SECTIONS.get(namespace, _name(namespace))))
        elif tool and not grouped:
            marks.append((h.start(), _name(tool)))
    return _sections(text, total, marks)


def deferred_node(text):
    """A visible deferred catalog already belongs to the prompt, including its wrappers."""
    marks = [(m.start(), _name(m[1]) if m[1] else "General") for m in DEFERRED.finditer(text)]
    tokens = count_tokens(text)
    return _node("Deferred tools", tokens, _sections(text, tokens, marks) if any(i != "General" for _, i in marks) else [])


def _description(value):
    return count_tokens(value) if isinstance(value, str) else 0


def _parameters(schema):
    if isinstance(schema, list):
        return sum(_parameters(part) for part in schema)
    if not isinstance(schema, dict):
        return 0
    tokens = _description(schema.get("description"))
    for key, child in schema.items():
        if key in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas") and isinstance(child, dict):
            tokens += sum(_parameters(part) for part in child.values())
        elif key in ("items", "prefixItems", "additionalProperties", "oneOf", "anyOf", "allOf", "not", "if", "then", "else",
                     "contains", "propertyNames", "unevaluatedProperties", "unevaluatedItems"):
            tokens += _parameters(child)
    return tokens


def definition_nodes(tools):
    """Include prose in namespaces, functions and parameter schemas, never serialized JSON."""
    nodes = []
    for tool in tools if isinstance(tools, list) else ():
        if not isinstance(tool, dict):
            continue
        name = _name(tool.get("name"))
        description = tool.get("description")
        tokens = _description(description)
        children = []
        if tool.get("type") == "namespace":
            children = definition_nodes(tool.get("tools"))
            if tokens and children:
                children.append(_node("Description", tokens))
            tokens = sum(n["tokens"] for n in children) if children else tokens
        else:
            parameters = _parameters(tool.get("parameters"))
            if name == "exec" and tokens:
                children = _exec_sections(description, tokens)
                if children and parameters:
                    children.append(_node("Parameters", parameters))
            tokens += parameters
        if tokens:
            nodes.append(_node(name, tokens, children))
    return merge_nodes([], nodes)
