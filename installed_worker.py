"""Verify the active Codex installation and run a fresh inspector MCP for one tab."""

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path


VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?\Z")
PANEL_URI = "ui://session-inspector/panel.html"
PANEL_MIME = "text/html;profile=mcp-app"
MAX_REPLY = 4 * 1024 * 1024


class WorkerError(Exception):
    pass


def manifest_version(directory):
    manifest = json.loads((directory / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    version = manifest.get("version") if isinstance(manifest, dict) else None
    if not isinstance(version, str) or not VERSION.fullmatch(version) or manifest.get("name") != "session-inspector":
        raise ValueError("Invalid inspector manifest")
    return version


def active_installation():
    # Query Codex outside any project's configuration. A stale launch cwd may already be gone.
    bundle = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
    cli = str(bundle) if bundle.is_file() else shutil.which("codex", path=os.pathsep.join(
        str(p) for p in (Path.home() / ".local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")))
    if not cli:
        raise WorkerError("unavailable")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    try:
        proc = subprocess.run([cli, "mcp", "get", "session_inspector", "--json"], cwd=home, timeout=3,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
        config = json.loads(proc.stdout)
        return installed_directory(config, home)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise WorkerError("unavailable") from error


def installed_directory(config, home):
    transport = config.get("transport") if isinstance(config, dict) else None
    if (not isinstance(transport, dict) or config.get("enabled") is not True or config.get("name") != "session_inspector"
            or transport.get("type") != "stdio" or transport.get("args") != ["-B", "mcp_server.py"]
            or transport.get("command") != "python3" or not isinstance(transport.get("cwd"), str)):
        raise WorkerError("unavailable")
    root = home.resolve() / "plugins/cache/session-inspector-local/session-inspector"
    configured = Path(transport["cwd"])
    if not configured.is_absolute():
        raise WorkerError("unavailable")
    directory = configured.resolve()
    if directory.parent != root or configured.parent.resolve() != root or configured.name != directory.name:
        raise WorkerError("unavailable")
    # Only launch the normal script inside the named installed package. The browser never supplies a path.
    for leaf in ("mcp_server.py", "installed_worker.py", "server.py", "local_tokens.py", "fork_history.py", "tool_definitions.py",
                 "input_sources.py", "source_files.py", "image_sources.py", ".codex-plugin/plugin.json", "index.html", "styles.css",
                 "activity.css", "bridge.js", "activity.js", "app.js"):
        asset = directory / leaf
        if asset.resolve() != asset or not asset.is_file():
            raise WorkerError("unavailable")
    version = manifest_version(directory)
    if version != directory.name:
        raise WorkerError("unavailable")
    return directory, version


class InstalledWorker:
    def __init__(self, directory):
        self.proc = subprocess.Popen([sys.executable, "-E", "-s", "-B", str(directory / "mcp_server.py")],
                                     cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL)
        self.responses = queue.SimpleQueue()
        self.sequence = 0
        self.binding = None
        threading.Thread(target=self.read_responses, daemon=True).start()

    def read_responses(self):
        try:
            while line := self.proc.stdout.readline(MAX_REPLY + 1):
                if len(line) > MAX_REPLY:
                    break
                self.responses.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self.proc.stdout.close()
            self.responses.put(None)

    def send(self, packet):
        self.proc.stdin.write(json.dumps(packet, separators=(",", ":")).encode() + b"\n")
        self.proc.stdin.flush()

    def request(self, method, params, timeout):
        self.sequence += 1
        deadline = time.monotonic() + timeout
        try:
            if self.proc.poll() is not None:
                raise WorkerError("interrupted")
            self.send({"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params})
            while line := self.responses.get(timeout=max(0, deadline - time.monotonic())):
                reply = json.loads(line)
                if not isinstance(reply, dict) or type(reply.get("id")) is not int:
                    break
                if reply["id"] < self.sequence:
                    continue  # A previous read timed out while the worker was replaying a large rollout.
                if reply["id"] == self.sequence and isinstance(reply.get("result"), dict):
                    return reply["result"]
                break
        except (OSError, ValueError, queue.Empty):
            pass
        raise WorkerError("interrupted")

    def tool(self, tool, args, thread, timeout):
        result = self.request("tools/call", {"name": tool, "arguments": args, "_meta": {"thread_id": thread}}, timeout)
        meta = result.get("_meta")
        if result.get("isError") or not isinstance(meta, dict):
            raise WorkerError("interrupted")
        return meta

    def prepare(self, version, thread):
        deadline = time.monotonic() + 6
        init = self.request("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                         "clientInfo": {"name": "session-inspector-tab", "version": version}},
                            deadline - time.monotonic())
        info = init.get("serverInfo")
        if not isinstance(info, dict) or info.get("name") != "session-inspector" or info.get("version") != version:
            raise WorkerError("startup_failed")
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        opened = self.tool("open_inspector", {}, thread, deadline - time.monotonic())
        self.binding = opened.get("binding")
        if opened.get("status") not in ("ready", "waiting") or not isinstance(self.binding, str) or not self.binding:
            raise WorkerError("startup_failed")
        resource = self.request("resources/read", {"uri": PANEL_URI}, deadline - time.monotonic())
        items = resource.get("contents")
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise WorkerError("startup_failed")
        item = items[0]
        html = item.get("text")
        if (item.get("uri") != PANEL_URI or item.get("mimeType") != PANEL_MIME or not isinstance(html, str)
                or not re.search(r'<html\b[^>]*\bdata-version="' + re.escape(version) + r'"', html[:1500])):
            raise WorkerError("startup_failed")
        return html

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
