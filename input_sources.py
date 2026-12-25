"""Attribute retained input to named sources using evidence in the rollout."""

import hashlib
import json
import re
from pathlib import PurePosixPath

from local_tokens import count_tokens


NAME = re.compile(r"[\w][\w.:+-]{0,119}")
ROOT = re.compile(r"^- `(r\d+)` = `([^`\r\n]+)`\s*$", re.MULTILINE)
ENTRY = re.compile(r"^- ([\w][\w.:+-]{0,119}):[^\n]*?\(file: ([^\r\n]+)\)[ \t]*\r?$", re.MULTILINE)
AGENTS = re.compile(r"^# AGENTS\.md instructions for ([^\r\n]+)\s*\n<INSTRUCTIONS>\s*\n"
                    r"(?:These AGENTS\.md instructions replace all previously provided AGENTS\.md instructions\.\s*\n)?"
                    r"(?P<body>.*?)\s*</INSTRUCTIONS>\s*$", re.DOTALL)
PROJECT_SEPARATOR = re.compile(r"^--- project-doc ---[ \t]*\r?$", re.MULTILINE)
INSTRUCTIONS = {
    "model.base_instructions": "Base model instructions",
    "model.instructions": "Model instructions",
    "generic.developer_instructions": "Developer instructions",
    "permissions.instructions": "Permissions",
    "collaboration_mode.instructions": "Collaboration mode",
    "environments.environment_context": "Environment context",
    "multi_agent.role_instructions": "Agent role",
    "multi_agent.mode_instructions": "Multi-agent mode",
    "multi_agent.usage_hint": "Multi-agent guidance",
    "multi_agent.model_catalog_change": "Agent model catalog update",
    "plugins.recommendations": "Plugin recommendations",
    "additional_content.codex_apps_client_time_context": "Client time context",
    "additional_content.heartbeat_instructions": "Scheduled check instructions",
    "guardian.followup_review_reminder": "Follow-up review reminder",
    "tools.removed_definition": "Removed tool notice",
    "generic.turn_aborted": "Turn interruption notice",
    "exec.command_sessions": "Command sessions",
}


def _row(category, group, name, **fields):
    return {"category": category, "group": group, "name": name, **fields}


def _path(value):
    if (not isinstance(value, str) or not value or len(value) > 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or "\\" in value or ".." in value.split("/")):
        return None
    return PurePosixPath(value)


def _digest(text):
    return hashlib.sha256(text.strip().encode("utf-8", errors="replace")).hexdigest()


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _pieces(text, total, spans, remainder):
    """Allocate BPE boundary differences proportionally, retaining one exact block total."""
    weights, gap_weight, end = [], 0, 0
    for start, stop, row in spans:
        gap_weight += count_tokens(text[end:start])
        weights.append((row, count_tokens(text[start:stop])))
        end = stop
    gap_weight += count_tokens(text[end:])
    if gap_weight or not weights:
        weights.append((remainder, gap_weight))
    denominator = sum(weight for _, weight in weights)
    cumulative = allocated = 0
    for row, weight in weights:
        cumulative += weight
        boundary = (2 * total * cumulative + denominator) // (2 * denominator) if denominator else total
        row["tokens"] = boundary - allocated
        allocated = boundary
    return [row for row, _ in weights]


class InputSources:
    def __init__(self):
        self.roots = {}
        self.skills = {}
        self.agents_directory = self.agents_digest = None
        self.agents_delivery = 0
        # Kept separate from public accounting and frozen rows. Retained rows in a
        # fork can register their text without exposing the parent's other versions.
        self.global_texts = {}
        self.clear()

    def clear(self):
        self.rows = []
        self.pending_skills = []
        self.pending_agents = []

    def world_state(self, payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("state"), dict):
            return
        state = payload["state"]
        if payload.get("full"):
            self.skills.clear()
            self.roots.clear()
            self.agents_directory = self.agents_digest = None
        host = state.get("host_skills")
        if "host_skills" in state and host is None:
            self.skills.clear()
            self.roots.clear()
            self.pending_skills.clear()
        if isinstance(host, dict):
            if "roots" in host and host["roots"] is None:
                self.roots.clear()
            if "entries" in host and host["entries"] is None:
                self.skills.clear()
            for alias, value in _mapping(host.get("roots")).items():
                root = _path(value)
                if root and root.is_absolute():
                    self.roots[alias] = str(root)
                else:
                    self.roots.pop(alias, None)
            for key, entry in _mapping(host.get("entries")).items():
                try:
                    identity = json.loads(key)
                except (TypeError, ValueError, RecursionError):
                    continue
                if not isinstance(identity, list) or len(identity) != 3 or identity[:2] != ["host", "host"]:
                    continue
                path = _path(identity[2])
                if not path or not path.is_absolute() or path.name != "SKILL.md":
                    continue
                if isinstance(entry, dict):
                    if "shown" in entry:
                        self.skills[str(path)] = entry["shown"] is True
                    else:
                        self.skills.setdefault(str(path), False)
                elif entry is None:
                    self.skills.pop(str(path), None)
            if self.pending_skills:
                rows = self.rows.copy()
                pending = []
                for index, alias, root in self.pending_skills:
                    prior = rows[index]
                    rows[index] = dict(prior)
                    self._verify_skill(rows[index], alias, root)
                    if rows[index].get("unverified"):
                        pending.append((index, alias, root))
                self.rows = rows
                self.pending_skills = pending
        agents = state.get("agents_md")
        if "agents_md" in state and agents is None:
            self.agents_directory = self.agents_digest = None
            self.pending_agents.clear()
        if isinstance(agents, dict):
            if "directory" in agents:
                self.agents_directory = _path(agents["directory"])
            if "text" in agents:
                self.agents_digest = _digest(agents["text"]) if isinstance(agents["text"], str) else None
            self._confirm_agents()

    def _verify_skill(self, row, alias, root):
        row.pop("verifiedTargets", None)
        if alias is None or self.roots.get(alias) == root:
            if self.skills.get(row["path"]) is True:
                row.pop("unverified", None)
                return
            # A catalog can advertise a symlink while the state records its target.
            # Only the caller with filesystem access can establish this equivalence.
            targets = tuple(path for path, shown in self.skills.items() if shown)
            if targets:
                row["verifiedTargets"] = targets
        row["unverified"] = True

    def _confirm_agents(self):
        pending = []
        for index, directory, body_digest, candidate in self.pending_agents:
            if directory == self.agents_directory and body_digest == self.agents_digest:
                row = dict(self.rows[index], candidatePath=candidate)
                self.rows = [*self.rows[:index], row, *self.rows[index + 1:]]
            else:
                pending.append((index, directory, body_digest, candidate))
        self.pending_agents = pending

    def _agents(self, text, tokens, match):
        directory = _path(match[1])
        body = match["body"]
        digest = _digest(body)
        matches = list(PROJECT_SEPARATOR.finditer(body))
        parts = [("AGENTS.md", 0, len(body))]
        if len(matches) == 1:
            sep = matches[0]
            parts = [("Global AGENTS.md", 0, sep.start()), ("Project AGENTS.md", sep.end(), len(body))]
        spans = []
        for label, start, end in parts:
            portion = body[start:end]
            if not portion.strip():
                continue
            row = _row("other", "instructions", label, sha256=_digest(portion), delivery=self.agents_delivery)
            if label == "Global AGENTS.md":
                self.global_texts.setdefault(row["sha256"], portion.strip())
            if directory and directory.is_absolute():
                candidate = "~/.codex/AGENTS.md" if label == "Global AGENTS.md" else str(directory / "AGENTS.md")
                self.pending_agents.append((len(self.rows) + len(spans), directory, digest, candidate))
            spans.append((match.start("body") + start, match.start("body") + end, row))
        self.rows = self.rows + _pieces(text, tokens, spans, _row("other", "instructions", "AGENTS.md header and separators"))
        self._confirm_agents()

    def _skill_ref(self, row, ref, roots, index):
        path = _path(ref)
        if not path or path.name != "SKILL.md":
            return
        alias = root = None
        if not path.is_absolute():
            alias = path.parts[0]
            root = roots.get(alias)
            if not root:
                row.update(path=str(path), unverified=True)
                return
            path = PurePosixPath(root, *path.parts[1:])
        row["path"] = str(path)
        self._verify_skill(row, alias, root)
        if row.get("unverified"):
            self.pending_skills.append((index, alias, root))

    def message(self, category, text, kind, source, tokens):
        if category not in ("skills", "other") or not isinstance(text, str):
            return
        # The rollout emits message deliveries before the corresponding world-state patch.
        # Evidence from a later catalog must never resolve paths in an older delivery.
        source = source if isinstance(source, dict) else {}
        provenance = source.get("provenance")
        provenance = provenance if isinstance(provenance, dict) else {}
        if category == "other":
            if kind == "agents_md.instructions" or provenance.get("type") == "agents_md" or text.startswith("# AGENTS.md instructions for "):
                self.pending_agents.clear()
                self.agents_delivery += 1
                if match := AGENTS.fullmatch(text):
                    self._agents(text, tokens, match)
                    return
                self.rows = [*self.rows, _row(category, "instructions", "AGENTS.md", tokens=tokens, delivery=self.agents_delivery)]
                return
            else:
                label = INSTRUCTIONS.get(kind, "Other instructions") if isinstance(kind, str) else "Other instructions"
                if text.lstrip().startswith("<environment_context>"):
                    label = "Environment context"
            self.rows = [*self.rows, _row(category, "instructions", label, tokens=tokens)]
            return

        if text.strip().startswith("<skill>") and text.strip().endswith("</skill>"):
            name = re.search(r"<name>([^<\n]+)</name>", text)
            path = re.search(r"<path>([^<\n]+)</path>", text)
            label = name[1] if name and NAME.fullmatch(name[1]) else "Injected skill"
            row = _row(category, "injected", label, tokens=tokens)
            if path:
                self._skill_ref(row, path[1], self.roots, len(self.rows))
            self.rows = [*self.rows, row]
            return

        if not text.lstrip().startswith("<skills_instructions>") and kind != "host_skills.instructions":
            self.rows = [*self.rows, _row(category, "injected", "Injected skill", tokens=tokens)]
            return
        self.pending_skills.clear()
        roots = self.roots.copy()
        for alias, raw in ROOT.findall(text):
            root = _path(raw)
            if root and root.is_absolute():
                roots[alias] = str(root)
        spans = []
        for entry in ENTRY.finditer(text):
            row = _row(category, "catalog", entry[1])
            self._skill_ref(row, entry[2], roots, len(self.rows) + len(spans))
            spans.append((entry.start(), entry.end(), row))
        self.rows = self.rows + _pieces(text, tokens, spans, _row(category, "catalog", "Catalog instructions"))

    def read(self, path, tokens):
        path = _path(path)
        name = path.parent.name if path and path.name == "SKILL.md" else ""
        row = _row("skills", "reads", name or "SKILL.md", tokens=tokens)
        if path and path.name == "SKILL.md":
            row["path"] = str(path)
            if str(path) not in self.skills:
                if path.is_absolute():
                    self._verify_skill(row, None, None)
                else:
                    row["unverified"] = True
        self.rows = [*self.rows, row]
