import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from local_tokens import count_tokens
from server import Snapshot
from test_server import completed, item, parts, usage


def catalog(key, text):
    return item("additional_tools", id=key, tools=[{"type": "function", "name": key, "description": text}])


def encrypted(name="spawn_agent"):
    args = {"message": "gAAAA" + "Abc123_-" * 15 + "abc"}
    args["task_name" if name == "spawn_agent" else "target"] = "demo"
    return item("function_call", namespace="collaboration", name=name, call_id=name,
                arguments=json.dumps(args), encrypted_content="opaque copy")


def output(response, reasoning=6):
    reading = usage(500, 500, response)
    reading[1]["usage"].update(output_tokens=29, reasoning_output_tokens=reasoning)
    return reading


class ToolsBreakdownTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "sessions" / "2030" / "01" / "01"
        self.directory.mkdir(parents=True)
        self.start()

    def start(self, **metadata):
        thread = str(uuid4())
        self.reader = Snapshot(self.directory / f"rollout-test-{thread}.jsonl", thread)
        self.advance(("session_meta", {"id": thread, **metadata}))

    def advance(self, *rows):
        with self.reader.path.open("a", encoding="utf-8") as stream:
            for kind, payload in rows:
                print(json.dumps({"type": kind, "payload": payload}), file=stream)
        state = json.loads(self.reader.snapshot())
        self.assertEqual(state["compositionKinds"], ["skills", "mcp", "tools", "messages", "other",
                                                     "reasoning", "images", "agents", "unattributed"])
        for row in state["requests"] + state["steps"]:
            self.assertEqual(len(row["inputParts"]), len(state["compositionKinds"]))
            self.assertEqual(sum(row["inputParts"]), row["input"])
            self.assertTrue(all(value >= 0 for value in row["inputParts"]))
            detail = row["toolsBreakdown"]
            if row["compositionStatus"] in ("accounting-reset", "compaction-input-unknown"):
                self.assertIsNone(detail)
                continue
            raw = row["compositionEvidence"].get("rawParts", row["inputParts"])
            self.assertEqual(sum(detail[k] for k in ("definitions", "calls", "results")), raw[2])
            nodes = state["definitionCatalogs"][detail["catalog"]]
            self.assertEqual(sum(n["tokens"] for n in nodes), detail["definitions"])
        return state

    def test_catalog_and_mirror_are_frozen_before_the_next_update(self):
        first = catalog("lookup", "Look up a record")
        labels = ["Deferred tools", "Another namespace"]
        updates = item("message", id="update", role="developer",
                       content=[{"type": "input_text", "text": t} for t in labels],
                       internal_chat_message_metadata_passthrough={
                           "content_item_kinds": ["tools.deferred_namespaces", "tools.incremental_update"]})
        before = self.advance(first, first, usage(100, 100, "initial"))
        state = self.advance(usage(100, 90), updates, updates, catalog("search", "Find records"), usage(2, 102, "next"))
        original, mirror, next_row = state["requests"]
        self.assertEqual(original["toolsBreakdown"], before["steps"][0]["toolsBreakdown"])
        self.assertEqual(original["toolsBreakdown"], mirror["toolsBreakdown"])
        initial = count_tokens("Look up a record")
        self.assertEqual(original["toolsBreakdown"]["definitions"], initial)
        self.assertEqual(next_row["compositionStatus"], "scaled")
        self.assertEqual(next_row["toolsBreakdown"]["definitions"],
                         initial + count_tokens("Find records") + sum(map(count_tokens, labels)))
        self.assertNotIn("Look up a record", json.dumps(state))

    def test_wrapper_results_exclude_separate_skill_and_mcp_fragments(self):
        skill, mcp = "s" * 64, "m" * 64
        state = self.advance(
            item("custom_tool_call", name="exec", call_id="wrapper", input="call"), usage(40, 40, "one"),
            completed("CommandExecution", id="skill", command=["cat", "/demo/sample/SKILL.md"],
                      status="completed", exit_code=0, aggregated_output=skill),
            completed("McpToolCall", id="mcp", server="demo", tool="query", result={"content": [
                {"type": "text", "text": mcp}]}),
            item("custom_tool_call_output", call_id="wrapper", output="wrap" + skill + mcp),
            item("reasoning"), usage(100, 140, "two"))
        first, second = (r["toolsBreakdown"] for r in state["steps"])
        self.assertEqual((first["calls"], first["results"]), (0, 0))
        self.assertEqual((second["calls"], second["results"]), (1, 1))
        self.assertEqual((parts(state)["skills"], parts(state)["mcp"]), (16, 16))
        self.assertIsNone(state["steps"][0]["sourceIndex"])
        rows = state["inputSources"][state["steps"][1]["sourceIndex"]]
        self.assertEqual([(r["group"], r["path"], r["tokens"]) for r in rows],
                         [("reads", "/demo/sample/SKILL.md", 16)])

    def test_compaction_replaces_catalog_and_discards_prior_calls_and_results(self):
        replacement = catalog("new", "Only this tool remains")
        state = self.advance(catalog("old", "A different tool"),
                             item("function_call", call_id="one", name="old", arguments="{}"), usage(50, 50, "call"),
                             item("function_call_output", call_id="one", output="result"), usage(80, 130, "summary"),
                             ("compacted", {"compaction_response_id": "summary", "replacement_history": [replacement[1]]}),
                             usage(0, 20), replacement, usage(40, 60, "next"))
        self.assertEqual([r["compositionStatus"] for r in state["requests"][1:3]],
                         ["compaction-input-unknown", "accounting-reset"])
        current = state["steps"][-1]["toolsBreakdown"]
        self.assertEqual((current["definitions"], current["calls"], current["results"]),
                         (count_tokens("Only this tool remains"), 0, 0))

    def test_fork_keeps_catalog_and_call_totals_only_to_its_boundary(self):
        initial = catalog("shared", "Common tool")
        parent = self.advance(initial, item("function_call", call_id="one", name="shared", arguments="{}"),
                              usage(40, 40, "first"), item("function_call_output", call_id="one", output="here"),
                              usage(100, 140, "second"))
        base = {"thread_id": self.reader.thread, "end_byte_offset": self.reader.path.stat().st_size,
                "end_ordinal_exclusive": self.reader.line}
        self.advance(catalog("later", "Do not inherit"), usage(120, 260, "later"))
        self.start(history_base=base)
        child = self.advance(initial, usage(150, 150, "child"))
        self.assertEqual(len(child["steps"]), 1)
        old, new = parent["steps"][-1]["toolsBreakdown"], child["steps"][0]["toolsBreakdown"]
        for field in ("definitions", "calls", "results"):
            self.assertEqual(new[field], old[field])
        self.assertEqual(child["definitionCatalogs"][new["catalog"]], parent["definitionCatalogs"][old["catalog"]])

    def test_single_encrypted_argument_uses_non_reasoning_output_once(self):
        for name in ("spawn_agent", "followup_task", "send_message"):
            with self.subTest(name=name):
                self.start()
                state = self.advance(item("reasoning"), encrypted(name), output(name),
                                     item("function_call_output", call_id=name, output="ok"), usage(600, 1100, "next"))
                first, second = state["steps"]
                self.assertEqual(first["calls"][0]["argumentTokens"], 23)
                self.assertEqual(first["toolsBreakdown"]["calls"], 0)
                detail = second["toolsBreakdown"]
                self.assertEqual((detail["calls"], detail["encryptedEstimates"], detail["encryptedUnknown"]), (23, 1, 0))
                self.assertEqual((parts(state)["reasoning"], parts(state)["agents"]), (6, 0))
                self.assertNotIn("gAAAA", json.dumps(state))

    def test_ambiguous_or_invalid_output_never_charges_ciphertext(self):
        for extra, reading in (([], usage(500, 500, "missing")), ([], output("invalid", reasoning=30)),
                               ([], output("negative", reasoning=-1)), ([], output("boolean", reasoning=True)),
                               ([item("message", role="assistant", content="Also text")], output("mixed"))):
            with self.subTest(response=reading[1]["response_id"]):
                self.start()
                state = self.advance(*extra, encrypted(), reading, usage(600, 1100, "next"))
                self.assertIsNone(state["steps"][0]["calls"][0]["argumentTokens"])
                detail = state["steps"][1]["toolsBreakdown"]
                self.assertEqual((detail["calls"], detail["encryptedEstimates"], detail["encryptedUnknown"]), (0, 0, 1))

    def test_early_result_and_mirrored_usage_keep_one_estimate_in_both_views(self):
        reading = output("first")
        mirror = usage(500, 450)
        mirror[1]["info"]["last_token_usage"] = reading[1]["usage"]
        self.advance(encrypted(), item("function_call_output", call_id="spawn_agent", output="done"))
        state = self.advance(reading, reading, mirror, usage(600, 1100, "next"))
        step, following = state["steps"]
        self.assertEqual(step["sourceIndices"], [1, 2])
        self.assertEqual(step["calls"][0]["argumentTokens"], 23)
        self.assertEqual(step["events"][0]["payloadTokens"]["input"], 23)
        self.assertEqual([r["toolsBreakdown"]["calls"] for r in state["requests"]], [0, 0, 23])
        detail = following["toolsBreakdown"]
        self.assertEqual((detail["results"], detail["encryptedEstimates"]), (count_tokens("done"), 1))
        self.assertEqual(parts(state)["reasoning"], 6)

    def test_parallel_calls_do_not_each_receive_the_same_model_output(self):
        state = self.advance(encrypted(), encrypted("send_message"), output("parallel"), usage(600, 1100, "next"))
        self.assertEqual([c["argumentTokens"] for c in state["steps"][0]["calls"]], [None, None])
        detail = state["steps"][1]["toolsBreakdown"]
        self.assertEqual((detail["calls"], detail["encryptedEstimates"], detail["encryptedUnknown"]), (0, 0, 2))

    def test_visible_arguments_with_encrypted_copy_still_count_as_text(self):
        args = json.dumps({"message": "short visible message", "target": "demo"})
        state = self.advance(item("function_call", namespace="collaboration", name="send_message",
                                  arguments=args, encrypted_content="opaque copy", call_id="text"),
                             output("visible"), usage(600, 1100, "next"))
        self.assertEqual(state["steps"][0]["calls"][0]["argumentTokens"], count_tokens(args))
        detail = state["steps"][1]["toolsBreakdown"]
        self.assertEqual((detail["calls"], detail["encryptedEstimates"], detail["encryptedUnknown"]),
                         (count_tokens(args), 0, 0))
