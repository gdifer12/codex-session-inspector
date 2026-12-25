"""Stdio MCP server for the per-conversation Session inspector tab."""

import base64
import gzip
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from installed_worker import InstalledWorker, WorkerError, active_installation, manifest_version
from server import ASSET_ROOT, Snapshot, rollout


URI = "ui://session-inspector/panel.html"
MIME = "text/html;profile=mcp-app"
RESOURCE = {"uri": URI, "name": "Session inspector", "mimeType": MIME}
CAPABILITIES = {"tools": {}, "resources": {}}
IDENTITY = {"name": "session-inspector", "title": "Session inspector", "version": manifest_version(ASSET_ROOT)}
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
CHUNK_SIZE = 32768  # Base64 characters, aligned on a four-character boundary.
IDLE_SECONDS = 30 * 60
RELOAD_TRANSFER_SECONDS = 60
MAX_VIEWS = 32
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
TOOLS = [
    {"name": "open_inspector", "title": "Session inspector",
     "description": "Open the local usage inspector for this conversation.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": READ_ONLY,
     "_meta": {"ui": {"resourceUri": URI}, "openai/ui": {"entrypoints": [{"type": "thread"}]}}},
    {"name": "session_snapshot", "title": "Refresh session inspector",
     "description": "Read this view’s session or a source preview, optionally as a temporary local file.",
     "inputSchema": {"type": "object", "required": ["binding"], "additionalProperties": False, "properties": {
         "binding": {"type": "string"}, "knownRevision": {"type": "string"},
         "revision": {"type": "string"}, "offset": {"type": "integer", "minimum": 0}}},
     "annotations": READ_ONLY, "_meta": {"ui": {"visibility": ["app"]}}},
    {"name": "reload_inspector", "title": "Reload installed session inspector",
     "description": "Refresh the installed user interface and MCP worker for this tab.",
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
         "binding": {"type": "string"}, "revision": {"type": "string"},
         "offset": {"type": "integer", "minimum": 0}}},
     "annotations": {**READ_ONLY, "readOnlyHint": False, "idempotentHint": False},
     "_meta": {"ui": {"visibility": ["app"]}}},
]


def panel_html():
    html = (ASSET_ROOT / "index.html").read_text(encoding="utf-8")
    html = html.replace("<html ", f'<html data-transport="mcp" data-version="{IDENTITY["version"]}" ', 1)
    scripts = []
    for filename in ("styles.css", "activity.css", "bridge.js", "activity.js", "app.js"):
        asset = (ASSET_ROOT / filename).read_text(encoding="utf-8")
        if filename.endswith(".css"):
            pattern = rf'<link\b[^>]*\bhref="/{re.escape(filename)}"[^>]*>'
            tag = f'<style data-inspector-style="{filename}">{asset}</style>'
        else:
            pattern = rf'<script\b[^>]*\bsrc="/{re.escape(filename)}"[^>]*>\s*</script>'
            scripts.append(re.sub(r"</script", r"<\\/script", asset, flags=re.I))
            tag = ""
            if filename == "app.js":
                # Stage a package's entry point before replacing the running inspector.
                # Each mount has fresh lexical state within the host's original Document.
                tag = ('<script id="inspector-code">(() => {const module = document.currentScript;\n'
                       'module.mountInspector = function(resumeInspector) {\n' + "\n".join(scripts) +
                       '\n};\nif (!module.hasAttribute("data-stage")) module.mountInspector(null);\n})();</script>')
        html, replacements = re.subn(pattern, lambda _: tag, html)
        if replacements != 1:
            raise ValueError(f"Missing or duplicated panel asset: {filename}")
    return html


def host_thread(meta):
    """Only transport metadata can bind a new view. Reject contradictory identifiers."""
    ids = set()
    turn = meta.get("x-codex-turn-metadata")
    if isinstance(turn, str):
        try:
            turn = json.loads(turn)
        except ValueError:
            turn = None
    for source in (meta, turn):
        if not isinstance(source, dict):
            continue
        for key in ("thread_id", "threadId"):
            if key not in source:
                continue
            value = source[key]
            if not isinstance(value, str) or str(UUID(value)) != value.lower():
                raise ValueError("Invalid host thread identifier")
            ids.add(value.lower())
    if len(ids) > 1:
        raise ValueError("Contradictory host thread identifiers")
    return ids.pop() if ids else None


def signature(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@dataclass
class Edition:
    revision: str
    snapshot: object = None
    encoded: str = ""

    def page(self, offset):
        if not self.encoded:
            return {"status": "snapshot", "revision": self.revision, "snapshot": self.snapshot}
        end = offset + CHUNK_SIZE
        return {"status": "chunk", "revision": self.revision, "data": self.encoded[offset:end],
                "nextOffset": end if end < len(self.encoded) else None}


class Conversation:
    def __init__(self, path, thread):
        self.reader = Snapshot(path, thread)
        self.signature = None
        self.edition = None

    def read(self):
        path = self.reader.path
        home = path.parents[4]
        # A renamed conversation and a changed desktop theme both invalidate an otherwise idle view.
        current = (signature(path), signature(home / "session_index.jsonl"), signature(home / "config.toml"),
                   self.reader.limits.refresh())
        if current != self.signature:
            raw = self.reader.snapshot()
            rev = hashlib.sha256(raw).hexdigest()
            if self.edition is None or rev != self.edition.revision:
                if len(raw) <= CHUNK_SIZE:
                    self.edition = Edition(rev, snapshot=json.loads(raw))
                else:
                    encoded = base64.b64encode(gzip.compress(raw, compresslevel=2, mtime=0)).decode("ascii")
                    self.edition = Edition(rev, encoded=encoded)
            self.signature = current
        return self.edition


@dataclass
class ReloadTransfer:
    version: str
    revision: str
    encoded: str
    worker: InstalledWorker
    expires: float

    @classmethod
    def prepare(cls, thread):
        directory, version = active_installation()
        worker = InstalledWorker(directory)
        try:
            raw = worker.prepare(version, thread).encode("utf-8")
            encoded = base64.b64encode(gzip.compress(raw, compresslevel=2, mtime=0)).decode("ascii")
            return cls(version, hashlib.sha256(raw).hexdigest(), encoded,
                       worker, time.monotonic() + RELOAD_TRANSFER_SECONDS)
        except (OSError, ValueError, WorkerError):
            worker.close()
            raise


@dataclass
class View:
    thread: str
    last_seen: float
    transfer: Edition = None
    source_transfer: Edition = None
    worker: InstalledWorker = None
    reload_transfer: ReloadTransfer = None
    panel_cache: tempfile.TemporaryDirectory = None

    def clear_panel_cache(self):
        if self.panel_cache:
            self.panel_cache.cleanup()
            self.panel_cache = None

    def panel_file(self, sources, identifier):
        # Only the host needs an absolute path. Revalidate registered files on each click.
        history = sources.history.get(identifier)
        file_id = history.get("fileId") if history else identifier
        if file_id in sources.files and sources.preview(file_id)["status"] == "ok":
            _, target, _ = sources.files[file_id]
            return {"status": "ok", "path": str(target)}

        # A recorded revision can outlive its local file. Materialize only the requested
        # text, never an arbitrary name or payload supplied by the UI.
        if history:
            name = f"Global AGENTS v{history['version']}.md"
        elif identifier.startswith("diff:"):
            ids = identifier.split(":")[1:]
            if len(ids) != 2 or not all(key in sources.history for key in ids):
                return {"status": "unavailable"}
            left, right = (sources.history[key]["version"] for key in ids)
            name = f"Global AGENTS v{left}-v{right}.diff"
        else:
            return {"status": "unavailable"}
        preview = sources.preview(identifier)
        if preview["status"] != "ok" or preview["truncated"]:
            return {"status": "unavailable"}
        if not self.panel_cache:
            self.panel_cache = tempfile.TemporaryDirectory(prefix="session-inspector-")
        path = Path(self.panel_cache.name).resolve() / name
        data = preview["text"].encode("utf-8")
        try:
            with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o400)) as stream:
                stream.write(data)
        except FileExistsError:
            # Reuse an existing preview tab only if its file still holds the same revision.
            if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
                return {"status": "unavailable"}
        return {"status": "ok", "path": str(path)}

    def discard_reload(self):
        if self.reload_transfer and self.reload_transfer.worker is not None:
            self.reload_transfer.worker.close()
        self.reload_transfer = None


class RpcError(Exception):
    def __init__(self, code, message):
        self.error = {"code": code, "message": message}


class Inspector:
    def __init__(self):
        self.views = {}
        self.conversations = {}

    def release(self, key):
        view = self.views.pop(key)
        view.clear_panel_cache()
        view.discard_reload()
        if view.worker:
            view.worker.close()
        if not any(other.thread == view.thread for other in self.views.values()):
            self.conversations.pop(view.thread, None)

    def close(self):
        for key in list(self.views):
            self.release(key)

    def reap(self, now):
        for key, view in list(self.views.items()):
            if now - view.last_seen >= IDLE_SECONDS:
                self.release(key)
            elif view.reload_transfer and now >= view.reload_transfer.expires:
                view.discard_reload()

    def conversation(self, thread):
        if thread not in self.conversations:
            self.conversations[thread] = Conversation(rollout(thread), thread)
        return self.conversations[thread]

    def open(self, thread):
        if thread is None:
            return {"status": "unbound"}
        if len(self.views) >= MAX_VIEWS:
            self.release(min(self.views, key=lambda key: self.views[key].last_seen))
        key = secrets.token_urlsafe(32)
        self.views[key] = View(thread, time.monotonic())
        try:
            self.conversation(thread)
            status = "ready"
        except (ValueError, OSError):
            status = "waiting"
        return {"binding": key, "status": status}

    def source_page(self, view, revision, offset):
        # Use the existing app-only transfer protocol so already-open tabs can
        # forward requests to a reloaded worker. Never accept a file path here.
        if type(offset) is not int or offset < 0 or offset % CHUNK_SIZE:
            raise RpcError(-32602, "Invalid source offset")
        if offset == 0:
            conversation = self.conversations.get(view.thread)
            if not conversation:
                return {"status": "unavailable"}
            result = conversation.reader.preview(revision[len("source:"):])
            if result["status"] != "ok":
                return result
            raw = json.dumps(result, ensure_ascii=False).encode()
            if len(raw) <= CHUNK_SIZE:
                return result
            encoded = base64.b64encode(gzip.compress(raw, compresslevel=2, mtime=0)).decode("ascii")
            view.source_transfer = Edition("source:" + hashlib.sha256(raw).hexdigest(), encoded=encoded)
        elif not view.source_transfer or revision != view.source_transfer.revision or offset >= len(view.source_transfer.encoded):
            raise RpcError(-32602, "Invalid source continuation")
        page = view.source_transfer.page(offset)
        if page["nextOffset"] is None:
            view.source_transfer = None
        return page

    def poll(self, args, thread):
        if (args.keys() - {"binding", "knownRevision", "revision", "offset"}
                or not isinstance(args.get("binding"), str)
                or any(not isinstance(args[k], str) for k in ("knownRevision", "revision") if k in args)):
            raise RpcError(-32602, "Invalid snapshot arguments")
        view = self.views.get(args["binding"])
        if view is None:
            return {"status": "expired"}
        if thread is not None and thread != view.thread:
            return {"status": "unbound"}
        view.last_seen = time.monotonic()
        if view.worker:
            try:
                return view.worker.tool("session_snapshot", {**args, "binding": view.worker.binding}, view.thread, 8)
            except WorkerError as error:
                raise RpcError(-32603, "Installed worker unavailable. Reload the inspector.") from error
        if args.get("revision", "").startswith("file:"):
            conversation = self.conversations.get(view.thread)
            if not conversation or args.get("offset") != 0:
                return {"status": "unavailable"}
            return view.panel_file(conversation.reader.source_files, args["revision"][len("file:"):])
        if args.get("revision", "").startswith("source:"):
            return self.source_page(view, args["revision"], args.get("offset"))
        if "offset" in args or "revision" in args:
            offset, edition = args.get("offset"), view.transfer
            if (edition is None or args.get("revision") != edition.revision or type(offset) is not int
                    or not 0 <= offset < len(edition.encoded) or offset % CHUNK_SIZE):
                raise RpcError(-32602, "Invalid snapshot continuation")
            return edition.page(offset)
        try:
            edition = self.conversation(view.thread).read()
        except (OSError, ValueError):
            self.conversations.pop(view.thread, None)
            view.transfer = None
            return {"status": "waiting"}
        if args.get("knownRevision") == edition.revision:
            return {"status": "unchanged", "revision": edition.revision}
        # Each view retains its own immutable transfer while another view polls a newer revision.
        view.transfer = edition if edition.encoded else None
        return edition.page(0)

    def reload(self, args, thread):
        key, rev, offset = args.get("binding"), args.get("revision"), args.get("offset")
        continuation = "revision" in args or "offset" in args
        if (args.keys() - {"binding", "revision", "offset"}
                or ("binding" in args and (not isinstance(key, str) or not key or len(key) > 128))
                or (continuation and (not key or not isinstance(rev, str) or type(offset) is not int
                                      or offset < 0 or offset % CHUNK_SIZE))):
            raise RpcError(-32602, "Invalid reload arguments")
        view = self.views.get(key)
        if view is not None and thread is not None and thread != view.thread:
            return {"status": "unbound"}
        new_view = view is None
        if new_view:
            if not thread or continuation:
                return {"status": "expired" if key else "unbound"}
            if len(self.views) >= MAX_VIEWS:
                return {"status": "reload_failed", "reason": "unavailable"}
            key = secrets.token_urlsafe(32)
            view = View(thread, time.monotonic())
        view.last_seen = time.monotonic()
        if not continuation:
            try:
                stage = ReloadTransfer.prepare(view.thread)
            except (OSError, ValueError, WorkerError) as error:
                reason = "unavailable" if isinstance(error, WorkerError) and str(error) == "unavailable" else "startup_failed"
                return {"status": "reload_failed", "reason": reason}
            if new_view:
                self.views[key] = view
            view.discard_reload()
            view.reload_transfer = stage
            offset = 0
        else:
            stage = view.reload_transfer
            if stage is None or rev != stage.revision or offset >= len(stage.encoded):
                return {"status": "reload_failed", "reason": "interrupted"}
            stage.expires = time.monotonic() + RELOAD_TRANSFER_SECONDS
        end = offset + CHUNK_SIZE
        more = end < len(stage.encoded)
        if not more and stage.worker:
            view.clear_panel_cache()
            previous, view.worker = view.worker, stage.worker
            stage.worker = None
            view.transfer = None
            if previous:
                previous.close()
        return {"status": "reloaded", "binding": key, "version": stage.version, "revision": stage.revision,
                "data": stage.encoded[offset:end], "nextOffset": end if more else None}

    def dispatch(self, method, params):
        if method == "initialize":
            offered = params.get("protocolVersion")
            return {"protocolVersion": offered if offered in PROTOCOLS else PROTOCOLS[0],
                    "serverInfo": IDENTITY, "capabilities": CAPABILITIES}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "resources/list":
            return {"resources": [RESOURCE]}
        if method == "resources/templates/list":
            return {"resourceTemplates": []}
        if method == "resources/read":
            if params.get("uri") != URI:
                raise RpcError(-32002, "Unknown resource")
            return {"contents": [{**RESOURCE, "text": panel_html(), "_meta": {"ui": {"prefersBorder": False}}}]}
        if method != "tools/call":
            raise RpcError(-32601, "Method not found")
        self.reap(time.monotonic())
        tool = params.get("name")
        args, meta = params.get("arguments", {}), params.get("_meta", {})
        if not isinstance(args, dict) or not isinstance(meta, dict):
            raise RpcError(-32602, "Invalid tool call")
        if tool not in ("open_inspector", "session_snapshot", "reload_inspector") or (tool == "open_inspector" and args):
            raise RpcError(-32602, "Unknown tool or invalid arguments")
        try:
            thread = host_thread(meta)
        except ValueError:
            result = {"status": "unbound"}
        else:
            if tool == "open_inspector":
                result = self.open(thread)
            elif tool == "reload_inspector":
                result = self.reload(args, thread)
            else:
                result = self.poll(args, thread)
        reply = {"content": [], "_meta": result}
        if tool == "open_inspector":
            # Codex initializes the widget state only when the launch tool has an object output.
            reply["structuredContent"] = {}
        return reply

    def handle(self, request):
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
        if "id" not in request:  # Notifications do not carry a response.
            return None
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            params = request.get("params", {})
            if not isinstance(params, dict):
                raise RpcError(-32602, "Invalid parameters")
            reply["result"] = self.dispatch(request["method"], params)
        except RpcError as exc:
            reply["error"] = exc.error
        except (OSError, ValueError):
            reply["error"] = {"code": -32603, "message": "Inspector resource unavailable"}
        return reply


def main():
    inspector = Inspector()
    try:
        for line in sys.stdin.buffer:
            try:
                reply = inspector.handle(json.loads(line))
            except (ValueError, UnicodeDecodeError):
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            if reply is not None:
                print(json.dumps(reply, separators=(",", ":"), ensure_ascii=True), flush=True)
    finally:
        inspector.close()


if __name__ == "__main__":
    main()
