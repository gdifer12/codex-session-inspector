import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from server import Snapshot
from test_server import item, usage


PIXEL = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4"
         "2mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
IMAGE = {"type": "input_image", "image_url": PIXEL}
USER = item("message", role="user", id="user", content=[IMAGE])


class ImageSourcesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "sessions" / "2030" / "01" / "01"
        self.directory.mkdir(parents=True)
        self.start()

    def start(self, **header):
        thread = str(uuid4())
        self.reader = Snapshot(self.directory / f"rollout-test-{thread}.jsonl", thread)
        self.advance(("session_meta", {"id": thread, **header}))

    def advance(self, *rows):
        with self.reader.path.open("a", encoding="utf-8") as stream:
            for tag, payload in rows:
                print(json.dumps({"type": tag, "payload": payload}), file=stream)
        return json.loads(self.reader.snapshot())["imageSources"]

    def test_delivery_step_frozen_before_tool_results_and_duplicate_usage(self):
        call = item("custom_tool_call", name="exec", call_id="abc", input="do work")
        output = item("custom_tool_call_output", call_id="abc", output=[IMAGE, IMAGE])
        first = self.advance(USER, USER, call, output, usage(100, 100, "first"), usage(100, 101))
        self.assertEqual(list(first), ["1"])
        row, = first["1"]
        self.assertEqual((row["source"], row["width"], row["height"]), ("User", 1, 1))
        self.assertNotIn("base64", json.dumps(first))
        self.assertEqual(self.reader.preview(row["id"]), {"status": "ok", "dataUrl": PIXEL})
        later = self.advance(output, usage(500, 600, "second"), usage(600, 1200))
        self.assertEqual(list(later), ["1", "3"])
        self.assertEqual(later["1"], [row])
        self.assertEqual([r["source"] for r in later["3"]], ["Tool · exec"] * 2)
        self.assertNotEqual(later["3"][0]["id"], later["3"][1]["id"])
        for entry in later["3"]:
            self.assertEqual(self.reader.preview(entry["id"])["dataUrl"], PIXEL)
        self.assertEqual(json.loads(Snapshot(self.reader.path, self.reader.thread).snapshot())["imageSources"], later)

    def test_compaction_replaces_pending_images_and_preserves_earlier_steps(self):
        other = item("message", role="user", content=[IMAGE])
        first = self.advance(USER, usage(100, 100, "first"), other, usage(500, 600, "compact"))
        old = first["2"][0]["id"]
        after = self.advance(("compacted", {"compaction_response_id": "compact",
                                            "replacement_history": [USER[1], USER[1]]}),
                             usage(0, 100), usage(400, 500, "after"))
        self.assertEqual(list(after), ["1", "4"])
        self.assertEqual(self.reader.preview(old)["status"], "unavailable")
        for rows in after.values():
            row, = rows
            self.assertEqual(self.reader.preview(row["id"])["dataUrl"], PIXEL)

    def test_only_registered_inline_raster_bytes_can_be_read(self):
        bad = ["https://private.example/a.png", "file:///private/secret", "data:image/svg+xml;base64,AAAA",
               "data:image/png;base64,AAAA", PIXEL.replace("png", "jpeg")]
        message = item("message", role="user", content=[dict(IMAGE, image_url=url) for url in bad])
        data = self.advance(message, usage(100, 100))
        self.assertEqual(data["1"], [{"source": "User", "id": None}] * len(bad))
        for identifier in (None, "/etc/hosts", "image:../secret", "image:" + "0" * 64):
            self.assertEqual(self.reader.preview(identifier)["status"], "unavailable")
        with patch("image_sources.MAX_BYTES", 6):
            self.assertIsNone(self.advance(USER, usage(200, 300))["2"][0]["id"])

    def test_changed_bytes_and_fork_ancestor_are_unavailable(self):
        key = self.advance(USER, usage(100, 100))["1"][0]["id"]
        parent = self.reader
        self.start(history_base={"thread_id": parent.thread, "end_byte_offset": parent.path.stat().st_size})
        self.assertEqual(self.advance(usage(200, 200)), {})
        self.assertEqual(self.reader.preview(key)["status"], "unavailable")
        parent.path.write_bytes(parent.path.read_bytes().replace(b"iVBOR", b"XXXXX"))
        self.assertEqual(parent.preview(key)["status"], "unavailable")
