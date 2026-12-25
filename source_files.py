"""Public source summaries and on-demand previews scoped to a single rollout."""

import difflib
import hashlib
import os
import stat
from pathlib import Path
from urllib.parse import unquote, urlsplit

PREVIEW_BYTES = 256 * 1024
DIFF_MAX_CHARS = 2 * 1024 * 1024
DIFF_MAX_LINE_PAIRS = 16_000_000


def local_path(value):
    if not isinstance(value, str) or not value or "\0" in value:
        return None
    if value.startswith("file:"):
        try:
            uri = urlsplit(value)
        except ValueError:
            return None
        if uri.netloc not in ("", "localhost") or uri.query or uri.fragment:
            return None
        value = unquote(uri.path)
    if "\0" in value:
        return None
    return Path(value)


def skill_path(word, cwd):
    path = Path(word)
    if path.parts[0] == "~":
        path = Path.home().joinpath(*path.parts[1:])
    if not path.is_absolute():
        directory = local_path(cwd)
        if directory and directory.is_absolute():
            path = directory / path
    return str(path)


def read_text(path):
    # Refuse special files, including a symlink substituted since the catalog was loaded.
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with open(path, "rb", opener=lambda name, _: os.open(name, flags)) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Not a regular file")
        data = stream.read(PREVIEW_BYTES + 1)
    truncated = len(data) > PREVIEW_BYTES
    return data[:PREVIEW_BYTES].decode("utf-8", errors="replace" if truncated else "strict"), truncated


class SourceFiles:
    def __init__(self, home):
        self.home = home
        self.workspace = None
        self.catalogs = []
        self.files = {}
        self.matches = {}
        self.delivery_steps = {}
        self.global_revisions = {}
        self.history = {}
        self.previous = None

    def match_instructions(self, candidate, digest):
        path = local_path(candidate)
        if path is None or not digest:
            return None
        if path == Path("~/.codex/AGENTS.md"):
            path = self.home / "AGENTS.md"
        if path != self.home / "AGENTS.md" and not (
                self.workspace and self.workspace.is_absolute() and path == self.workspace / "AGENTS.md"):
            return None
        key = (path, digest)
        if key not in self.matches:
            try:
                text, truncated = read_text(path.resolve(strict=True))
                matched = not truncated and hashlib.sha256(text.strip().encode()).hexdigest() == digest
            except (OSError, ValueError, RuntimeError):
                matched = False
            self.matches[key] = path if matched else None
        return self.matches[key]

    def register(self, path, digest=None, verified_targets=None):
        if not path or not path.is_absolute() or ".." in path.parts:
            return None
        if not digest:
            roots = [self.home / "skills", self.home / "plugins/cache", Path.home() / ".agents/skills"]
            if self.workspace and self.workspace.is_absolute():
                roots.extend((self.workspace / ".agents/skills", self.workspace / ".codex/skills"))
            if path.name != "SKILL.md" or not any(root in path.parents for root in roots):
                return None
        try:
            target = path.resolve(strict=True)
            if (not digest and target.name != "SKILL.md") or not target.is_file():
                return None
        except (OSError, ValueError, RuntimeError):
            return None
        if verified_targets is not None and str(target) not in verified_targets:
            return None
        identity = "\0".join((str(path), str(target), digest or ""))
        identifier = hashlib.sha256(identity.encode()).hexdigest()
        self.files[identifier] = (path, target, digest)
        return identifier

    def project(self, row):
        result = {key: row[key] for key in ("category", "group", "name", "tokens")}
        if row.get("candidatePath"):
            path = self.match_instructions(row["candidatePath"], row.get("sha256"))
            if not path and row["name"] == "AGENTS.md":
                # With no project separator the entire block may be the global file.
                path = self.match_instructions("~/.codex/AGENTS.md", row.get("sha256"))
            if path:
                result.update(path=str(path), origin="matched")
                file_id = self.register(path, row["sha256"])
                if file_id:
                    result["fileId"] = file_id
            else:
                result["origin"] = "unmatched"
        elif row.get("path"):
            logged = row["group"] == "reads" or not row.get("unverified")
            result.update(path=row["path"], origin="recorded" if logged else "unverified")
            if not row.get("unverified") or row.get("verifiedTargets"):
                file_id = self.register(local_path(row["path"]), verified_targets=row.get("verifiedTargets"))
                if file_id:
                    result.update(fileId=file_id, origin="recorded")
        return result

    def global_instructions(self, rows, step, global_texts):
        # Compaction replaces retained deliveries. Keep revision numbers stable across it.
        by_digest = {}
        latest = None
        for row in rows:
            if "delivery" in row:
                latest = row["delivery"]
            if row["name"] == "Global AGENTS.md":
                self.delivery_steps.setdefault(row["delivery"], step)
                by_digest.setdefault(row["sha256"], []).append(row)

        versions = []
        for digest, entries in by_digest.items():
            steps = list(dict.fromkeys(self.delivery_steps[r["delivery"]] for r in entries))
            number, first = self.global_revisions.setdefault(digest, (len(self.global_revisions) + 1, steps[0]))
            # A later occurrence may supply file evidence missing from the first one.
            source = next((r for r in entries if r.get("candidatePath")), entries[0])
            version = self.project(source)
            version.update(version=number, firstStep=first, steps=steps, current=entries[-1]["delivery"] == latest,
                           tokens=sum(r["tokens"] for r in entries))
            if digest in global_texts:
                # A recorded revision and a live file have independent identities.
                identifier = hashlib.sha256(("global-agents\0" + digest).encode()).hexdigest()
                recorded = self.history.setdefault(identifier, {"version": number, "text": global_texts[digest], "fileId": None})
                if "fileId" in version:
                    recorded["fileId"] = version["fileId"]
                version["historyId"] = identifier
            if len(entries) > 1:
                version["count"] = len(entries)
            versions.append(version)
        return {"category": "other", "group": "instructions", "name": "Global AGENTS.md",
                "tokens": sum(v["tokens"] for v in versions), "versions": versions}

    def freeze(self, rows, step, global_texts=None):
        if not rows:
            return None
        # The same catalog and instruction set usually serve many consecutive steps.
        if self.previous != rows:
            grouped = {}
            for row in rows:
                if row["name"] == "Global AGENTS.md":
                    if row["name"] not in grouped:
                        grouped[row["name"]] = self.global_instructions(rows, step, global_texts or {})
                    continue
                key = (row["category"], row["group"], row["name"], row.get("path"), row.get("sha256"),
                       row.get("candidatePath"), row.get("unverified"), row.get("verifiedTargets"), row["tokens"] is None)
                if key not in grouped:
                    grouped[key] = self.project(row)
                    continue
                entry = grouped[key]
                entry["count"] = entry.get("count", 1) + 1
                if row["tokens"] is not None:
                    entry["tokens"] += row["tokens"]
            self.catalogs.append(list(grouped.values()))
            self.previous = list(rows)
        return len(self.catalogs) - 1

    def preview(self, identifier):
        unavailable = {"status": "unavailable"}
        if not isinstance(identifier, str):
            return unavailable
        if identifier in self.history:
            return {"status": "ok", "text": self.history[identifier]["text"], "truncated": False}
        if identifier.startswith("diff:"):
            pair = identifier.split(":", 2)[1:]
            if len(pair) != 2 or not all(key in self.history for key in pair):
                return unavailable
            old, new = (self.history[key] for key in pair)
            before, after = old["text"], new["text"]
            if before == after:
                return {"status": "ok", "text": "", "truncated": False}
            if (len(before) + len(after) > DIFF_MAX_CHARS
                    or (before.count("\n") + 1) * (after.count("\n") + 1) > DIFF_MAX_LINE_PAIRS):
                return {"status": "unavailable", "reason": "comparison_too_large"}
            lines = difflib.unified_diff(before.split("\n"), after.split("\n"),
                                         fromfile=f"Version {old['version']}", tofile=f"Version {new['version']}",
                                         lineterm="")
            return {"status": "ok", "text": "\n".join(lines), "truncated": False}
        if identifier not in self.files:
            return unavailable
        path, target, digest = self.files[identifier]
        try:
            if path.resolve(strict=True) != target:
                return unavailable
            text, truncated = read_text(target)
        except (OSError, ValueError, RuntimeError):
            return unavailable
        if digest and (truncated or hashlib.sha256(text.strip().encode()).hexdigest() != digest):
            return unavailable
        return {"status": "ok", "text": text, "truncated": truncated}
