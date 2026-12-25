import base64
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import mcp_server as mcp
import installed_worker
from test_image_sources import PIXEL
from test_input_sources import catalog, host_state
from test_server import agents, item, usage


class InspectorTabTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.directory = self.home / ".codex" / "sessions" / "2030" / "01" / "01"
        self.directory.mkdir(parents=True)
        self.env = patch.dict(os.environ, HOME=temp.name)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app = mcp.Inspector()
        self.addCleanup(self.app.close)

    def log(self, thread, rows):
        path = self.directory / f"rollout-test-{thread}.jsonl"
        with path.open("a", encoding="utf-8") as stream:
            for kind, payload in rows:
                print(json.dumps({"type": kind, "payload": payload}), file=stream)
        return path

    def call(self, name, args=None, meta=None):
        result = self.app.dispatch("tools/call", {"name": name, "arguments": args or {}, "_meta": meta or {}})
        self.assertEqual(result["content"], [])
        if name == "open_inspector":
            self.assertEqual(result["structuredContent"], {})
        else:
            self.assertNotIn("structuredContent", result)
        return result["_meta"]

    def test_only_host_metadata_binds_views_and_missing_rollout_can_appear(self):
        first, second = str(uuid4()), str(uuid4())
        self.log(second, [("session_meta", {"id": second})])
        self.assertEqual(self.call("open_inspector"), {"status": "unbound"})
        self.assertEqual(self.call("open_inspector", meta={"threadId": first, "thread_id": second}),
                         {"status": "unbound"})
        with self.assertRaises(mcp.RpcError):
            self.call("open_inspector", {"threadId": second})
        a = self.call("open_inspector", meta={"thread_id": first})
        b = self.call("open_inspector", meta={"x-codex-turn-metadata": json.dumps({"thread_id": second})})
        self.assertEqual((a["status"], b["status"]), ("waiting", "ready"))
        self.assertEqual(self.call("session_snapshot", {"binding": a["binding"]}), {"status": "waiting"})
        path = self.log(first, [("session_meta", {"id": second})])
        self.assertEqual(self.call("session_snapshot", {"binding": a["binding"]}), {"status": "waiting"})
        path.unlink()
        self.log(first, [("session_meta", {"id": first})])
        # A replay from another thread cannot read the view, even with its token.
        for meta in ({"threadId": second}, {"threadId": "invalid"}, {"threadId": first, "thread_id": second}):
            self.assertEqual(self.call("session_snapshot", {"binding": a["binding"]}, meta), {"status": "unbound"})
        data = self.call("session_snapshot", {"binding": a["binding"]}, {"threadId": first})
        self.assertEqual((data["status"], data["snapshot"]["threadId"], data["snapshot"]["steps"]),
                         ("snapshot", first, []))
        self.assertEqual(self.call("session_snapshot", {"binding": b["binding"]})["snapshot"]["threadId"], second)
        with patch("mcp_server.time.monotonic", return_value=self.app.views[a["binding"]].last_seen + mcp.IDLE_SECONDS + 1):
            self.assertEqual(self.call("session_snapshot", {"binding": a["binding"]}), {"status": "expired"})

    def test_unmodified_snapshot_avoids_serialization_and_renames_invalidate_revision(self):
        thread = str(uuid4())
        self.log(thread, [("session_meta", {"id": thread})])
        binding = self.call("open_inspector", meta={"threadId": thread})["binding"]
        first = self.call("session_snapshot", {"binding": binding})
        with patch.object(mcp.Snapshot, "snapshot", side_effect=AssertionError("Unnecessary re-read")):
            result = self.call("session_snapshot", {"binding": binding, "knownRevision": first["revision"]})
            self.assertEqual(result, {"status": "unchanged", "revision": first["revision"]})
        index = self.home / ".codex" / "session_index.jsonl"
        index.write_text(json.dumps({"id": thread, "thread_name": "A renamed conversation"}) + "\n")
        renamed = self.call("session_snapshot", {"binding": binding, "knownRevision": first["revision"]})
        self.assertEqual(renamed["snapshot"]["title"], "A renamed conversation")
        self.assertNotEqual(first["revision"], renamed["revision"])

    def test_image_preview_is_loaded_only_by_its_own_view_on_request(self):
        thread, other = str(uuid4()), str(uuid4())
        self.log(thread, [("session_meta", {"id": thread}), usage(100, 100),
                          item("message", role="user", content=[{"type": "input_image", "image_url": PIXEL}]),
                          usage(500, 600)])
        self.log(other, [("session_meta", {"id": other})])
        binding = self.call("open_inspector", meta={"threadId": thread})["binding"]
        second = self.call("open_inspector", meta={"threadId": other})["binding"]
        result = self.call("session_snapshot", {"binding": binding})["snapshot"]
        self.assertNotIn("base64,", json.dumps(result))
        key = result["imageSources"]["2"][0]["id"]
        args = {"binding": binding, "revision": "source:" + key, "offset": 0}
        self.assertEqual(self.call("session_snapshot", args)["dataUrl"], PIXEL)
        self.assertEqual(self.call("session_snapshot", {**args, "binding": second})["status"], "unavailable")
        self.assertEqual(self.call("session_snapshot", {**args, "revision": "file:" + key})["status"], "unavailable")

    def test_source_transfer_is_bound_to_the_rollout_and_independent_of_snapshot_pages(self):
        thread = str(uuid4())
        root = self.home / ".codex/skills"
        path = root / "one/SKILL.md"
        path.parent.mkdir(parents=True)
        document = "Private preview text\n" + os.urandom(40_000).hex()
        path.write_text(document)
        self.log(thread, [("session_meta", {"id": thread}),
                          item("message", role="developer", content=catalog(str(root))),
                          ("world_state", host_state(str(root), [str(path)])), usage(100, 100)])
        binding = self.call("open_inspector", meta={"threadId": thread})["binding"]
        result = self.call("session_snapshot", {"binding": binding})["snapshot"]
        self.assertNotIn("Private preview text", json.dumps(result))
        rows = result["inputSources"][result["steps"][0]["sourceIndex"]]
        args = {"binding": binding, "revision": "source:" + rows[0]["fileId"], "offset": 0}
        self.assertEqual(self.call("session_snapshot", {**args, "revision": "source:" + str(path)})["status"],
                         "unavailable")
        self.assertEqual(self.call("session_snapshot", args, {"threadId": str(uuid4())})["status"], "unbound")
        page = self.call("session_snapshot", args)
        self.assertIsNotNone(page["nextOffset"])
        chunks = [page["data"]]
        path.write_text("changed")
        self.call("session_snapshot", {"binding": binding})
        while page["nextOffset"] is not None:
            page = self.call("session_snapshot", {"binding": binding, "revision": page["revision"],
                                                  "offset": page["nextOffset"]})
            chunks.append(page["data"])
        self.assertEqual(json.loads(gzip.decompress(base64.b64decode("".join(chunks))))["text"], document)
        self.assertEqual(self.call("session_snapshot", args)["text"], "changed")
        native = {**args, "revision": "file:" + rows[0]["fileId"]}
        self.assertEqual(self.call("session_snapshot", native), {"status": "ok", "path": str(path.resolve())})
        path.unlink()
        path.symlink_to(self.home / ".codex/AGENTS.md")
        path.write_text("unrelated file")
        self.assertEqual(self.call("session_snapshot", args)["status"], "unavailable")
        self.assertEqual(self.call("session_snapshot", native)["status"], "unavailable")

    def test_native_tabs_use_verified_or_private_view_scoped_files(self):
        thread = str(uuid4())
        meta = {"threadId": thread}
        current = self.home / ".codex/AGENTS.md"
        current.write_text("New rules\n")
        self.log(thread, [("session_meta", {"id": thread}), agents("Old rules"), usage(80, 80),
                          agents("New rules"), ("world_state", {"state": {"agents_md": {
                              "directory": "/work", "text": "New rules\n\n--- project-doc ---\n\nProject rules"}}}),
                          usage(170, 250)])
        binding = self.call("open_inspector", meta=meta)["binding"]
        session = self.call("session_snapshot", {"binding": binding})["snapshot"]
        rows = session["inputSources"][session["steps"][-1]["sourceIndex"]]
        old, new = (v["historyId"] for v in rows[0]["versions"])
        diff = f"diff:{old}:{new}"

        def read(identifier, prefix="file:", host=meta):
            return self.call("session_snapshot", {"binding": binding, "revision": prefix + identifier, "offset": 0}, host)

        self.assertEqual(read(old, host={"threadId": str(uuid4())})["status"], "unbound")
        for invalid in (str(current), "../AGENTS.md", "diff:" + new, f"diff:{old}:unknown"):
            self.assertEqual(read(invalid)["status"], "unavailable")
        self.assertEqual(read(new)["path"], str(current.resolve()))
        self.assertEqual(read(old, "source:")["text"], "Old rules")
        expected = read(diff, "source:")["text"]
        self.assertIn("-Old rules\n+New rules", expected)
        self.assertIsNone(self.app.views[binding].panel_cache)
        copy = Path(read(old)["path"])
        self.assertEqual(copy.read_text(), "Old rules")
        self.assertEqual(copy.stat().st_mode & 0o777, 0o400)
        self.assertEqual(copy.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(read(old)["path"], str(copy))
        compared = Path(read(diff)["path"])
        self.assertEqual(compared.read_text(), expected)
        current.write_text("Edited later")
        self.assertEqual(Path(read(new)["path"]).read_text(), "New rules")
        copy.unlink()
        copy.symlink_to(current)
        self.assertEqual(read(old)["status"], "unavailable")
        self.app.release(binding)
        self.assertFalse(compared.parent.exists())
        self.assertEqual(current.read_text(), "Edited later")

    @patch.object(mcp, "CHUNK_SIZE", 128)
    def test_paginated_transfer_is_immutable_for_each_view(self):
        thread = str(uuid4())
        self.log(thread, [("session_meta", {"id": thread})])
        a, b = [self.call("open_inspector", meta={"threadId": thread})["binding"] for _ in range(2)]
        chunk = self.call("session_snapshot", {"binding": a})
        first_revision = chunk["revision"]
        self.assertIsNotNone(chunk["nextOffset"])
        self.log(thread, [("turn_context", {"model": "updated-model", "turn_id": "test-turn"})])
        self.assertNotEqual(self.call("session_snapshot", {"binding": b})["revision"], first_revision)
        encoded = []
        while True:
            encoded.append(chunk["data"])
            if chunk["nextOffset"] is None:
                break
            chunk = self.call("session_snapshot", {"binding": a, "revision": first_revision, "offset": chunk["nextOffset"]})
        decoded = json.loads(gzip.decompress(base64.b64decode("".join(encoded))))
        self.assertEqual((decoded["threadId"], decoded["model"]), (thread, None))

    def test_stdio_discovery_and_standalone_resource(self):
        calls = [("initialize", {"protocolVersion": "2025-11-25"}), ("tools/list", {}),
                 ("resources/read", {"uri": mcp.URI}), ("resources/read", {"uri": "file:///etc/hosts"})]
        lines = [json.dumps({"jsonrpc": "2.0", "id": i, "method": op, "params": params})
                 for i, (op, params) in enumerate(calls)]
        lines.insert(1, '{"jsonrpc":"2.0","method":"notifications/initialized"}')
        process = subprocess.run([sys.executable, "-B", str(mcp.ASSET_ROOT / "mcp_server.py")],
                                 input="\n".join(lines) + "\n", text=True, capture_output=True, check=True)
        initialize, tools, resource, unknown = map(json.loads, process.stdout.splitlines())
        self.assertEqual(initialize["result"]["protocolVersion"], "2025-11-25")
        entry, poll, reload = tools["result"]["tools"]
        self.assertEqual(entry["_meta"]["openai/ui"]["entrypoints"], [{"type": "thread"}])
        self.assertEqual(poll["_meta"]["ui"]["visibility"], ["app"])
        self.assertEqual((reload["name"], reload["_meta"]["ui"]["visibility"]), ("reload_inspector", ["app"]))
        html = resource["result"]["contents"][0]
        self.assertEqual((html["uri"], html["mimeType"]), (mcp.URI, mcp.MIME))
        self.assertIn('data-transport="mcp"', html["text"])
        self.assertIn('data-version="' + initialize["result"]["serverInfo"]["version"] + '"', html["text"])
        self.assertNotRegex(html["text"], r'<(?:script|link)\b[^>]+(?:src|href)="/')
        self.assertEqual(unknown["error"]["code"], -32002)

    def install_fixture(self):
        codex_home = (self.home / ".codex").resolve()
        version = "9.8.7"
        target = codex_home / "plugins/cache/session-inspector-local/session-inspector" / version
        (target / ".codex-plugin").mkdir(parents=True)
        (target / ".codex-plugin/plugin.json").write_text(json.dumps({"name": "session-inspector", "version": version}))
        for name in ("installed_worker.py", "mcp_server.py", "server.py", "local_tokens.py", "fork_history.py", "tool_definitions.py",
                     "input_sources.py", "source_files.py", "image_sources.py", "index.html", "styles.css", "activity.css", "bridge.js", "activity.js", "app.js"):
            shutil.copyfile(mcp.ASSET_ROOT / name, target / name)
        config = {"name": "session_inspector", "enabled": True, "transport": {
            "type": "stdio", "command": "python3", "args": ["-B", "mcp_server.py"], "cwd": str(target)}}
        return codex_home, target, version, config

    def test_selects_configured_installed_package_only(self):
        home, target, version, config = self.install_fixture()
        self.assertEqual(installed_worker.installed_directory(config, home), (target, version))
        for bad in ({**config, "enabled": False},
                    {**config, "transport": {**config["transport"], "cwd": str(mcp.ASSET_ROOT)}},
                    {**config, "transport": {**config["transport"], "args": ["-B", "/tmp/script.py"]}}):
            with self.assertRaises(installed_worker.WorkerError):
                installed_worker.installed_directory(bad, home)
        (target / "server.py").unlink()
        (target / "server.py").symlink_to(mcp.ASSET_ROOT / "server.py")
        with self.assertRaises(installed_worker.WorkerError):
            installed_worker.installed_directory(config, home)

    def reload_pages(self, initial):
        page = initial
        chunks = [page["data"]]
        while page["nextOffset"] is not None:
            page = self.call("reload_inspector", {"binding": initial["binding"], "revision": initial["revision"],
                                                 "offset": page["nextOffset"]})
            chunks.append(page["data"])
        raw = gzip.decompress(base64.b64decode("".join(chunks)))
        self.assertEqual(hashlib.sha256(raw).hexdigest(), initial["revision"])
        return raw.decode("utf-8")

    def test_restart_promotes_one_real_worker_per_view_and_reads_its_installed_assets(self):
        _, target, version, _ = self.install_fixture()
        thread = str(uuid4())
        self.log(thread, [("session_meta", {"id": thread})])
        a, b = [self.call("open_inspector", meta={"threadId": thread})["binding"] for _ in range(2)]
        # A harmless fixture marker in the worker's snapshot identifies the actual Python implementation.
        original = (target / "server.py").read_text()
        source = original + ("\n_original = Snapshot.snapshot\ndef marked(self):\n"
                             "    payload = json.loads(_original(self))\n"
                             "    payload['fixtureWorker'] = 'FIRST'\n"
                             "    return json.dumps(payload).encode()\nSnapshot.snapshot = marked\n")
        (target / "server.py").write_text(source)
        with patch.object(mcp, "active_installation", return_value=(target, version)):
            initial = self.call("reload_inspector", {"binding": a})
            self.assertEqual((initial["binding"], initial["version"]), (a, version))
            self.assertIsNotNone(initial["nextOffset"])
            self.assertIsNone(self.app.views[a].worker)
            self.assertIn('data-version="9.8.7"', self.reload_pages(initial))
            first = self.app.views[a].worker
            self.assertEqual(self.call("session_snapshot", {"binding": a})["snapshot"]["fixtureWorker"], "FIRST")
            self.assertNotIn("fixtureWorker", self.call("session_snapshot", {"binding": b})["snapshot"])
            (target / "server.py").write_text(source.replace("'FIRST'", "'SECOND'"))
            with (target / "index.html").open("a") as stream:
                stream.write("<!-- installed update -->")
            newer = self.call("reload_inspector", {"binding": a})
            self.assertIs(self.app.views[a].worker, first)
            self.assertIn("<!-- installed update -->", self.reload_pages(newer))
            self.assertIsNotNone(first.proc.poll())
            self.assertEqual(self.call("session_snapshot", {"binding": a})["snapshot"]["fixtureWorker"], "SECOND")
            partial = self.call("reload_inspector", {"binding": a})
            candidate = self.app.views[a].reload_transfer.worker
            self.app.reap(self.app.views[a].reload_transfer.expires + 1)
            self.assertIsNotNone(candidate.proc.poll())
            resume = {"binding": a, "revision": partial["revision"], "offset": partial["nextOffset"]}
            self.assertEqual(self.call("reload_inspector", resume), {"status": "reload_failed", "reason": "interrupted"})
            (target / ".codex-plugin/plugin.json").write_text(json.dumps({"name": "session-inspector", "version": "0.0.1"}))
            self.assertEqual(self.call("reload_inspector", {"binding": a}), {"status": "reload_failed", "reason": "startup_failed"})
        with patch.object(mcp, "active_installation", side_effect=mcp.WorkerError("unavailable")):
            self.assertEqual(self.call("reload_inspector", {"binding": a}), {"status": "reload_failed", "reason": "unavailable"})
            self.assertEqual(self.call("session_snapshot", {"binding": a})["snapshot"]["fixtureWorker"], "SECOND")

    def test_reload_recovery_requires_host_identity_and_keeps_mismatched_views_private(self):
        _, target, version, _ = self.install_fixture()
        thread = str(uuid4())
        meta = {"thread_id": thread}
        a = self.call("open_inspector", meta=meta)["binding"]
        with patch.object(mcp, "active_installation", return_value=(target, version)):
            self.assertEqual(self.call("reload_inspector", {"binding": a}, {"threadId": str(uuid4())}), {"status": "unbound"})
            self.assertEqual(self.call("reload_inspector"), {"status": "unbound"})
            self.assertEqual(self.call("reload_inspector", {"binding": "expired"}), {"status": "expired"})
            with self.assertRaises(mcp.RpcError):
                self.call("reload_inspector", {"binding": a, "cwd": str(target)}, meta)
            for args in ({}, {"binding": "expired"}):
                new = self.call("reload_inspector", args, meta)
                self.assertNotIn(new["binding"], (a, "expired"))
                self.assertEqual(self.app.views[new["binding"]].thread, thread)
                self.reload_pages(new)
                self.assertEqual(self.call("session_snapshot", {"binding": new["binding"]}), {"status": "waiting"})


if __name__ == "__main__":
    unittest.main()
