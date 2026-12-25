import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from server import Snapshot
from test_server import item, usage, with_reasoning


def message(text, key):
    return item("message", id=key, role="user", content=[{"type": "input_text", "text": text}])


class ForkHistoryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "sessions" / "2030" / "01" / "01"
        self.directory.mkdir(parents=True)

    def path(self, thread):
        return self.directory / f"rollout-test-{thread}.jsonl"

    def log(self, *rows, base=None, thread=None):
        thread = thread or str(uuid4())
        header = {"id": thread}
        if base is not None:
            header["history_base"] = base
        with self.path(thread).open("w", encoding="utf-8") as stream:
            for kind, payload in [("session_meta", header), *rows]:
                print(json.dumps({"type": kind, "payload": payload}, ensure_ascii=False), file=stream)
        return {"thread_id": thread, "end_byte_offset": self.path(thread).stat().st_size,
                "end_ordinal_exclusive": len(rows) + 1}

    def read(self, base):
        thread = base["thread_id"]
        return json.loads(Snapshot(self.path(thread), thread).snapshot())

    def test_prefix_uses_both_boundaries_and_keeps_only_accounting(self):
        shared = message("Синтетический текст родителя", "shared")
        parent = self.log(shared, usage(700, 700, "ancestor"))
        expected = self.read(parent)["steps"][0]["inputParts"][:-1]
        self.log(shared, usage(700, 700, "ancestor"), message("late " * 300, "late"),
                 thread=parent["thread_id"])
        child = self.read(self.log(shared, usage(900, 900, "child"), base=parent))
        self.assertEqual(len(child["steps"]), 1)
        self.assertEqual(child["totals"]["input"], 900)
        self.assertEqual(child["steps"][0]["inputParts"][:-1], expected)
        self.assertTrue(child["composition"]["evidence"]["inheritedHistory"])
        self.assertNotIn(parent["thread_id"], json.dumps(child))
        self.assertNotIn("Синтетический", json.dumps(child, ensure_ascii=False))

    def test_nested_forks_replay_compaction_and_ignore_earlier_history(self):
        summary = message("retained", "summary")
        addition = message("new data", "child")
        parent = self.log(message("obsolete " * 100, "old"), ("compacted", {"replacement_history": [summary[1]]}))
        middle = self.log(addition, base=parent)
        leaf = self.read(self.log(usage(900, 900), base=middle))
        direct = self.read(self.log(summary, addition, usage(900, 900)))
        self.assertEqual(leaf["steps"][0]["inputParts"], direct["steps"][0]["inputParts"])
        self.assertTrue(leaf["composition"]["evidence"]["inheritedHistory"])

    def test_fork_carries_retained_estimates_but_does_not_infer_across_boundary(self):
        image = item("message", role="user", content=[{"type": "input_image", "image_url": "fixture"}])
        parent = self.log(usage(100, 100, "first"), image, with_reasoning(222, 322, "second", 8))
        child = self.read(self.log(image, usage(600, 600, "child"), base=parent))
        self.assertEqual(child["steps"][0]["inputParts"][5:], [8, 100, 0, 492])

    def test_single_boundary_is_sufficient_but_never_reads_the_tail(self):
        retained = message("included", "first")
        parent = self.log(retained)
        self.log(retained, message("outside " * 100, "second"), thread=parent["thread_id"])
        expected = self.read(self.log(retained, usage(900, 900)))["steps"][0]["inputParts"]
        for field in ("end_byte_offset", "end_ordinal_exclusive"):
            base = {"thread_id": parent["thread_id"], field: parent[field]}
            child = self.read(self.log(usage(900, 900), base=base))
            self.assertEqual(child["steps"][0]["inputParts"], expected)

    def test_bad_reference_preserves_local_accounting(self):
        parent = self.log(message("external", "external"))
        local = message("local", "local")
        expected = self.read(self.log(local, usage(900, 900)))["steps"][0]["inputParts"]
        for changes in ({"thread_id": "../*"}, {"thread_id": str(uuid4())}, {"end_byte_offset": -1},
                        {"end_byte_offset": parent["end_byte_offset"] - 1}, {"end_ordinal_exclusive": 1},
                        {"end_ordinal_exclusive": 3}, {"end_ordinal_exclusive": False},
                        {"end_byte_offset": None, "end_ordinal_exclusive": None}):
            with self.subTest(changes=changes):
                data = self.read(self.log(local, usage(900, 900), base={**parent, **changes}))
                self.assertTrue(data["composition"]["evidence"]["incompleteHistory"])
                self.assertEqual(data["steps"][0]["inputParts"], expected)

    def test_cycle_header_mismatch_and_symlink_are_rejected(self):
        thread = str(uuid4())
        cycle = self.log(usage(900, 900), base={"thread_id": thread, "end_ordinal_exclusive": 1}, thread=thread)
        self.assertTrue(self.read(cycle)["composition"]["evidence"]["incompleteHistory"])
        original = self.log(message("external", "external"))
        path = self.path(original["thread_id"])
        another = self.log(message("different", "other"))
        source = self.path(another["thread_id"])
        path.write_bytes(source.read_bytes())
        for symlink in (False, True):
            if symlink:
                source.write_bytes(source.read_bytes().replace(another["thread_id"].encode(),
                                                              original["thread_id"].encode()))
                path.unlink()
                path.symlink_to(source)
            data = self.read(self.log(usage(900, 900), base={**original, "end_byte_offset": source.stat().st_size}))
            self.assertTrue(data["composition"]["evidence"]["incompleteHistory"])

    def test_missing_grandparent_does_not_publish_a_partial_prefix(self):
        missing = {"thread_id": str(uuid4()), "end_ordinal_exclusive": 5}
        middle = self.log(message("must not leak", "ancestor"), base=missing)
        local = message("only local", "own")
        child = self.read(self.log(local, usage(900, 900), base=middle))
        direct = self.read(self.log(local, usage(900, 900)))
        self.assertEqual(child["steps"][0]["inputParts"], direct["steps"][0]["inputParts"])
        self.assertTrue(child["composition"]["evidence"]["incompleteHistory"])
        self.assertNotIn("inheritedHistory", child["composition"]["evidence"])
