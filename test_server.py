import json
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import local_tokens
from server import PARTS, Snapshot, composition, count_tokens, split_result


def item(kind, **fields):
    return "response_item", {"type": kind, **fields}


def agents(global_text):
    body = f"{global_text}\n\n--- project-doc ---\n\nProject rules"
    return item("message", role="user", content=f"# AGENTS.md instructions for /work\n<INSTRUCTIONS>\n{body}\n</INSTRUCTIONS>")


def completed(kind, **fields):
    return "event_msg", {"type": "item_completed", "item": {"type": kind, **fields}}


def usage(tokens, cumulative, response_id=None):
    last = {"input_tokens": tokens, "cached_input_tokens": tokens // 2, "output_tokens": 4 if tokens else 0}
    total = {"input_tokens": cumulative, "output_tokens": 20}
    if response_id:
        return "token_usage_record", {"response_id": response_id, "usage": last, "thread_token_usage": total}
    return "event_msg", {"type": "token_count", "info": {"last_token_usage": last, "total_token_usage": total}}


def parts(snapshot):
    return {part["kind"]: part["tokens"] for part in snapshot["composition"]["parts"]}


def with_reasoning(tokens, cumulative, response_id, reasoning):
    row = usage(tokens, cumulative, response_id)
    row[1]["usage"].update(output_tokens=50, reasoning_output_tokens=reasoning)
    return row


class TokenEstimatesTest(unittest.TestCase):
    @unittest.skipUnless(local_tokens.TOKENIZER == "o200k_base", "Run local_tokens.py --install for BPE tests")
    def test_ordinary_multilingual_text_and_special_literal(self):
        self.assertEqual([count_tokens(t) for t in ("", "Привет, мир!", "你好", "12345678", "<|endoftext|>")],
                         [0, 5, 1, 3, 7])

    def test_missing_vocabulary_uses_offline_fallback(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(local_tokens, "LIB", Path(tmp)), \
                patch.object(local_tokens, "VOCAB", Path(tmp) / "absent"):
            self.assertIsNone(local_tokens.load_encoding())
            local_tokens.VOCAB.write_bytes(b"corrupt")
            self.assertIsNone(local_tokens.load_encoding())
        with patch.object(local_tokens, "ENCODING", None):
            self.assertEqual([count_tokens(t) for t in ("", "abcd", "你好")], [0, 1, 2])

    def test_scaled_breakdown_retains_raw_counts_and_measured_sum(self):
        raw = [1, 2345, 38001, 11810, 0]
        for total in (0, 1, 52139, 52156, 52157, 60000):
            result = composition(1, total, dict(zip(PARTS, raw)), {})
            values = [entry["tokens"] for entry in result["parts"]]
            self.assertEqual(sum(values), total)
            self.assertEqual(values[-1], max(0, total - sum(raw)))
            self.assertTrue(all(t >= 0 for t in values))
            if total < sum(raw):
                self.assertEqual(result["status"], "scaled")
                self.assertEqual(result["evidence"]["rawParts"], raw)
                for t, n in zip(values, raw):
                    self.assertLess(abs(t - n * total / sum(raw)), 1)
            else:
                self.assertEqual(result["status"], "estimated")
                self.assertEqual(values[:-1], raw + [0, 0, 0])

    def test_partial_matches_cannot_spend_more_than_the_whole_block(self):
        sizes = dict.fromkeys(PARTS, 0)
        fragments = ["a" * 49, "a" * 48 + "b"]
        events = [{"id": i, "payloadTokens": {}} for i in (1, 2)]
        evidence = [("mcp", event, [fragment]) for event, fragment in zip(events, fragments)]
        block = "".join(fragments)
        matched, total = split_result(sizes, [block], {"mcp": False, "evidence": evidence})
        self.assertEqual(matched, {1, 2})
        self.assertEqual(sum(sizes.values()), count_tokens(block))
        self.assertGreaterEqual(sizes["tools"], 0)
        self.assertLessEqual(sizes["mcp"], total)


class SessionAccountingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "sessions" / "2030" / "01" / "01" / "fixture.jsonl"
        path.parent.mkdir(parents=True)
        self.session = Snapshot(path, "fixture")
        self.advance(("session_meta", {"id": "fixture"}))

    def advance(self, *rows):
        with self.session.path.open("a", encoding="utf-8") as stream:
            for kind, payload in rows:
                stream.write(json.dumps({"type": kind, "payload": payload}) + "\n")
        return json.loads(self.session.snapshot())

    def timed(self, *rows):
        with self.session.path.open("a", encoding="utf-8") as stream:
            for second, (kind, payload) in rows:
                stamp = f"2030-01-01T00:00:{second:06.3f}Z" if isinstance(second, (int, float)) else second
                stream.write(json.dumps({"timestamp": stamp, "type": kind, "payload": payload}) + "\n")
        return json.loads(self.session.snapshot())

    def test_global_versions_follow_recorded_steps_including_reversions(self):
        state = self.advance(agents("First private rule"), usage(80, 80, "first"),
                             usage(80, 81), item("reasoning"), agents("Second private rule"),
                             usage(90, 171, "next"), usage(170, 341, "changed"),
                             agents("First private rule"), usage(250, 591, "reverted"))
        first, next_step, changed, reverted = state["steps"]
        self.assertEqual(first["sourceIndices"], [1, 2])
        self.assertEqual(first["sourceIndex"], next_step["sourceIndex"])

        def global_row(step):
            return next(row for row in state["inputSources"][step["sourceIndex"]] if row["name"] == "Global AGENTS.md")

        def history(row):
            self.assertEqual(row["tokens"], sum(v["tokens"] for v in row["versions"]))
            return [(v["version"], v["steps"], v["current"]) for v in row["versions"]]

        one, two, three = map(global_row, (first, changed, reverted))
        self.assertEqual(history(one), [(1, [1], True)])
        self.assertEqual(history(two), [(1, [1], False), (2, [4], True)])
        self.assertEqual(history(three), [(1, [1, 5], True), (2, [4], False)])
        self.assertEqual(three["tokens"], one["tokens"] + two["tokens"])
        self.assertEqual(three["versions"][0]["count"], 2)
        self.assertEqual(three["versions"][0]["historyId"], one["versions"][0]["historyId"])
        self.assertEqual(self.session.source_files.preview(three["versions"][0]["historyId"])["text"], "First private rule")
        self.assertEqual(self.session.source_files.preview(three["versions"][1]["historyId"])["text"], "Second private rule")
        self.assertNotIn("private rule", json.dumps(state))
        self.assertNotIn("sha256", json.dumps(state["inputSources"]))

    def test_compaction_retains_version_identity_without_counting_discarded_copies(self):
        replacement = agents("New")
        state = self.advance(agents("Old"), usage(100, 100, "initial"), replacement, usage(170, 270, "changed"),
                             usage(200, 470, "summary"),
                             ("compacted", {"compaction_response_id": "summary", "replacement_history": [replacement[1]]}),
                             usage(0, 20), usage(80, 100, "restored"))
        last = state["steps"][-1]
        rows = state["inputSources"][last["sourceIndex"]]
        parent = next(r for r in rows if r["name"] == "Global AGENTS.md")
        version, = parent["versions"]
        self.assertEqual((version["version"], version["firstStep"], version["steps"]), (2, 2, [5]))
        self.assertTrue(version["current"])
        self.assertEqual(parent["tokens"], version["tokens"])
        initial = state["inputSources"][state["steps"][0]["sourceIndex"]][0]["versions"][0]
        self.assertEqual(self.session.source_files.preview(initial["historyId"])["text"], "Old")
        self.assertEqual(self.session.source_files.preview(version["historyId"])["text"], "New")

    def test_fork_registers_only_retained_versions_at_the_recorded_boundary(self):
        thread = "00000000-0000-4000-8000-000000000001"
        directory = self.session.path.parent
        path = directory / f"rollout-test-{thread}.jsonl"
        retained = agents("Parent retained")
        rows = [("session_meta", {"id": thread}), agents("Parent discarded"), usage(80, 80),
                ("compacted", {"replacement_history": [retained[1]]}), usage(90, 170)]
        boundary = len(rows)
        rows.extend([agents("Parent after boundary"), usage(120, 290)])
        path.write_text("".join(json.dumps({"type": kind, "payload": payload}) + "\n" for kind, payload in rows))
        child = Snapshot(directory / "fork.jsonl", "fork")
        self.session = child
        state = self.advance(("session_meta", {"id": "fork", "history_base": {
            "thread_id": thread, "end_ordinal_exclusive": boundary}}), usage(90, 90))
        version, = state["inputSources"][0][0]["versions"]
        self.assertEqual(list(child.source_files.history), [version["historyId"]])
        self.assertEqual(child.source_files.preview(version["historyId"])["text"], "Parent retained")
        self.assertNotIn("Parent retained", json.dumps(state))

    def test_timing_uses_model_output_and_union_of_issued_call_intervals(self):
        self.timed((0, ("event_msg", {"type": "task_started", "turn_id": "one"})),
                   (1, item("message", role="user", content="go")),
                   (2, item("function_call", name="first", call_id="a", arguments="{}")),
                   (3, item("function_call", name="second", call_id="b", arguments="{}")),
                   (3.3, item("reasoning")),
                   (4, item("function_call_output", call_id="b", output="done")))
        before = self.timed((8, usage(100, 120, "r1")), (9, usage(100, 100)))
        self.assertEqual(before["steps"][0]["timing"], {"modelMs": 2300, "toolsMs": None})
        after = self.timed((12, item("function_call_output", call_id="a", output="done")),
                           (14, item("function_call_output", call_id="a", output="duplicate")),
                           (15, item("message", role="assistant", content="done")),
                           (17, usage(110, 230, "r2")))
        first, second = after["steps"]
        self.assertEqual(first["timing"], {"modelMs": 2300, "toolsMs": 10000})
        self.assertEqual(second["timing"], {"modelMs": 3000, "toolsMs": 0})
        self.assertEqual([r["timing"] for r in after["requests"][:2]], [first["timing"]] * 2)
        self.assertGreater(after["historyRevision"], before["historyRevision"])

    def test_tool_timing_excludes_gaps_and_keeps_a_delayed_result_with_its_step(self):
        state = self.timed((0, item("function_call", name="first", call_id="a")),
                           (1, item("function_call_output", call_id="a", output="done")),
                           (3, item("function_call", name="second", call_id="b")),
                           (4, usage(10, 10, "r1")),
                           (5, item("message", role="user", content="continue")),
                           (7, item("reasoning")), (8, usage(20, 30, "r2")),
                           (9, item("function_call_output", call_id="b", output="done")))
        self.assertEqual([r["timing"] for r in state["steps"]],
                         [{"modelMs": None, "toolsMs": 7000}, {"modelMs": 2000, "toolsMs": 0}])

    def test_next_model_step_waits_for_current_output_despite_early_input(self):
        state = self.timed((0, item("message", role="user", content="go")),
                           (1, item("function_call", name="first", call_id="a")),
                           (2, item("function_call_output", call_id="a", output="ready")),
                           (9, item("reasoning")), (9.1, usage(10, 10, "r1")),
                           (12, item("reasoning")), (12.1, usage(20, 30, "r2")),
                           (14, item("message", role="user", content="continue")),
                           (15, item("reasoning")),
                           (16, item("agent_message", content="new input")),
                           (24, item("message", role="assistant", content="answer")),
                           (24.1, usage(30, 60, "r3")),
                           (27, item("reasoning")), (27.1, usage(40, 100, "r4")),
                           (30, item("reasoning")), (30.1, usage(50, 150, "r5")))
        self.assertEqual([r["timing"]["modelMs"] for r in state["steps"]],
                         [9000, 3000, 10000, 3000, None])
        self.assertEqual(state["steps"][0]["timing"]["toolsMs"], 1000)

    def test_timing_rejects_missing_or_backwards_timestamps_and_resets_at_turn_boundaries(self):
        state = self.timed((8, ("event_msg", {"type": "task_started", "turn_id": "one"})),
                           (7, item("function_call", name="first", call_id="a")),
                           (9, usage(10, 10, "r1")), (6, item("function_call_output", call_id="a")),
                           (10, ("event_msg", {"type": "task_complete"})),
                           (30, item("reasoning")), (31, usage(20, 30, "r2")),
                           (32, item("message", role="user", content="part")),
                           ("bad", item("function_call", name="second", call_id="b")),
                           (33, usage(30, 60, "r3")), (34, item("function_call_output", call_id="b")))
        self.assertEqual([r["timing"] for r in state["steps"]],
                         [{"modelMs": None, "toolsMs": None}, {"modelMs": None, "toolsMs": 0},
                          {"modelMs": None, "toolsMs": None}])

    def test_usage_mirror_keeps_its_url_and_equal_distinct_responses_stay_separate(self):
        result = self.advance(usage(100, 500, "first"), usage(100, 450),
                              usage(100, 600, "second"), item("reasoning"), usage(100, 550))
        identities = [(r["index"], r["usageKey"], r.get("duplicateOf")) for r in result["requests"]]
        self.assertEqual(identities, [(1, "request-1", None), (2, "request-1", 1),
                                      (3, "request-3", None), (4, "request-4", None)])

    def test_confirmed_messages_mark_the_first_input_after_delivery_including_steering(self):
        started = ("event_msg", {"type": "task_started", "turn_id": "one"})
        message = completed("UserMessage", id="first", content=[{"type": "text", "text": "PRIVATE_USER_TEXT"}])
        state = self.advance(started, item("message", role="user", content="environment"), usage(10, 10, "env"),
                             message, item("reasoning"), completed("UserMessage", id="steering"),
                             usage(20, 30, "first"), usage(20, 28), item("reasoning"), usage(30, 60, "second"),
                             message, usage(40, 100, "third"))
        self.assertEqual([(r["index"], r["userMessage"], r["replyStart"]) for r in state["steps"]],
                         [(1, False, False), (2, True, False), (4, True, False), (5, False, False)])
        self.assertNotIn("PRIVATE_USER_TEXT", json.dumps(state))

    def test_legacy_task_start_is_consumed_once_and_does_not_inherit_a_previous_turn_id(self):
        legacy = ("event_msg", {"type": "task_started"})
        state = self.advance(("event_msg", {"type": "task_started", "turn_id": "known"}), usage(10, 10),
                             legacy, usage(12, 22), usage(13, 35), legacy, completed("UserMessage", id="legacy"),
                             usage(15, 50))
        self.assertEqual([(r["turnId"], r["replyStart"], r["userMessage"]) for r in state["steps"]],
                         [("known", False, False), (None, True, False), (None, False, False), (None, True, True)])
        resumed = self.advance(("event_msg", {"type": "task_started", "turn_id": "new"}), usage(16, 66))
        self.assertTrue(resumed["steps"][-1]["replyStart"])

    def test_context_window_prefers_the_measurement_and_never_uses_another_turn_or_model(self):
        started = ("event_msg", {"type": "task_started", "turn_id": "one", "model_context_window": 300})
        initial = self.advance(started, ("turn_context", {"turn_id": "one", "model": "alpha"}), usage(100, 100, "r1"))
        self.assertEqual((initial["steps"][0]["window"], initial["steps"][0]["windowSource"]), (300, "turn"))
        mirror = usage(100, 90)
        mirror[1]["info"]["model_context_window"] = 200
        second = self.advance(mirror, usage(110, 210, "r2"),
                              ("turn_context", {"turn_id": "two", "model": "alpha"}), usage(120, 330, "r3"))
        self.assertEqual([(r["window"], r["windowSource"]) for r in second["requests"]],
                         [(200, "usage"), (200, "usage"), (None, None), (None, None)])
        self.assertEqual(second["window"], 200)
        rerouted = self.advance(("event_msg", {"type": "task_started", "turn_id": "three", "model_context_window": 500}),
                                ("turn_context", {"turn_id": "three", "model": "alpha"}),
                                ("event_msg", {"type": "model_reroute", "turn_id": "three", "to_model": "beta"}),
                                usage(130, 460, "r4"))
        self.assertIsNone(rerouted["steps"][-1]["window"])

    def test_equal_totals_mirror_corrects_history_and_compactor_drops_unverified_capacity(self):
        started = ("event_msg", {"type": "task_started", "turn_id": "one", "model_context_window": 150})
        self.advance(started, usage(40, 40, "first"))
        mirror = usage(40, 40)
        mirror[1]["info"]["model_context_window"] = 150
        second = self.advance(mirror, usage(50, 90, "compact"),
                              ("compacted", {"compaction_response_id": "compact", "replacement_history": []}),
                              usage(0, 60), ("event_msg", {"type": "task_started", "turn_id": "two",
                                                          "model_context_window": {"window_id": "not-a-number"}}),
                              usage(20, 80, "after"))
        self.assertEqual([(r["index"], r["window"], r["windowSource"]) for r in second["steps"]],
                         [(1, 150, "usage"), (2, None, None), (4, None, None)])
        self.assertTrue(second["requests"][2]["accountingReset"])
        self.assertIsNone(second["requests"][2]["window"])

    def test_mixed_wrapper_charges_each_visible_text_range_once(self):
        skill_text, mcp_text = "s" * 64, "m" * 64

        def mcp(tool, text):
            return completed("McpToolCall", id=tool, server="demo", tool=tool,
                             result={"content": [{"type": "text", "text": text}]})

        result = self.advance(
            item("custom_tool_call", name="exec", call_id="outer", input="call"), usage(40, 40, "first"),
            completed("CommandExecution", id="read", command=["cat", "/demo/foo/SKILL.md"],
                      status="completed", exit_code=0, aggregated_output=skill_text),
            mcp("unique", mcp_text), mcp("overlap", skill_text[:48]),
            item("custom_tool_call_output", call_id="outer",
                 output=[{"type": "input_text", "text": "wrap" + skill_text + mcp_text},
                         {"type": "input_image", "image_url": "data:image/png;base64," + "A" * 4000}]),
            item("reasoning"), usage(100, 140, "second"))
        events = result["requests"][-1]["events"]
        outputs = {e["name"]: e.get("payloadTokens", {}).get("output") for e in events}
        self.assertEqual(outputs, {"cat": None, "foo": 16, "demo.unique": 16, "demo.overlap": None})
        self.assertEqual(parts(result), {"skills": 16, "mcp": 16, "tools": 2, "messages": 0,
                                         "other": 0, "reasoning": 0, "images": 4, "agents": 0, "unattributed": 62})

    def test_compaction_replaces_history_and_freezes_input_before_the_model_replies(self):
        self.advance(item("message", role="user", content="old " * 20), usage(80, 80, "before"))
        retained = {"type": "message", "id": "retained", "role": "user", "content": "abcd xyz"}
        after = self.advance(("compacted", {"replacement_history": [retained, {"type": "compaction",
                                                                               "encrypted_content": "x" * 800}]}),
                             usage(0, 60), completed("ContextCompaction", id="notice"),
                             ("response_item", retained), item("message", role="assistant", content="reply" * 20),
                             usage(30, 110, "after"))
        self.assertTrue(after["requests"][1]["accountingReset"])
        self.assertEqual((after["composition"]["request"], parts(after)["messages"], parts(after)["unattributed"],
                          sum(parts(after).values())), (3, 2, 28, after["requests"][2]["input"]))
        self.assertEqual(after["steps"][-1]["compositionEvidence"],
                         {"toolDefinitions": 0, "imageBlocks": 0, "opaqueItems": 1, "visibleEstimate": 2})

    def test_composition_counts_descriptions_but_not_schema_examples_images_or_ciphertext(self):
        image = {"type": "input_image", "image_url": "data:image/png;base64," + "A" * 800}
        opaque = {"type": "encrypted_content", "encrypted_content": "X" * 700}
        tools = [{"type": "namespace", "tools": [{"type": "function", "name": "a", "description": "abcd", "examples": ["L" * 4000]},
                                                  {"type": "custom", "name": "b"}]},
                 {"type": "function", "name": "c"}, {"type": "namespace", "tools": []}]
        typed = [image] + [{"type": "input_text", "text": text} for text in ("abcd xyz", "abcd", "abcd xyz")]
        metadata = {"content_item_kinds": ["user.image", "host_skills.instructions", "unknown", "tools.deferred_namespaces"],
                    "content_item_metadata": [{}, {}, {"provenance": {"type": "skills"}}, {}]}
        after = self.advance(item("additional_tools", tools=tools),
                             item("message", role="user", content=typed, internal_chat_message_metadata_passthrough=metadata),
                             item("agent_message", content=[{"type": "input_text", "text": "abcd"}, opaque, opaque]),
                             item("function_call", name="read", arguments="abcd", call_id="a", encrypted_content="copy"),
                             usage(5, 5, "first"),
                             item("function_call_output", call_id="a", output=[image, {"type": "input_text", "text": "abcd"}]),
                             item("reasoning", encrypted_content="hidden"), usage(20, 25, "second"), usage(20, 24))
        first, second = after["steps"]
        self.assertEqual((first["compositionStatus"], first["inputParts"], first["compositionEvidence"]),
                         ("scaled", [2, 0, 2, 1, 0, 0, 0, 0, 0],
                          {"toolDefinitions": 3, "imageBlocks": 1, "opaqueItems": 1, "visibleEstimate": 7,
                           "opaqueAgentMessages": 1, "rawParts": [3, 0, 3, 1, 0]}))
        evidence = {"toolDefinitions": 3, "imageBlocks": 2, "opaqueItems": 1, "visibleEstimate": 9,
                    "opaqueAgentMessages": 1}
        self.assertEqual((second["inputParts"], second["compositionEvidence"]), ([3, 0, 5, 1, 0, 0, 0, 0, 11], evidence))
        self.assertEqual([row["compositionEvidence"] for row in after["requests"][1:]], [evidence, evidence])
        self.assertEqual(after["composition"]["evidence"], evidence)

    def test_inferred_inputs_use_only_new_evidence_and_prior_reasoning(self):
        image = {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}
        opaque = {"type": "encrypted_content", "encrypted_content": "opaque agent payload"}
        first = with_reasoning(1000, 1000, "one", 7)
        mirror = usage(1000, 990)
        mirror[1]["info"]["last_token_usage"] = first[1]["usage"]
        # Two images share a single 400-token increase after reasoning and overhead.
        self.advance(item("reasoning", encrypted_content="private"), first, first, mirror,
                     item("message", role="user", content=[image, image]), with_reasoning(1429, 2429, "two", 10))
        # Plain text in the subagent message still belongs to Messages.
        state = self.advance(item("agent_message", content=[{"type": "input_text", "text": "abcd"}, opaque]),
                             usage(1762, 4191, "three"), item("agent_message", content="abcd"),
                             item("reasoning", encrypted_content="private"), usage(1900, 6091, "four"))
        self.assertEqual([r["inputParts"][5:] for r in state["requests"]], [
            [0, 0, 0, 1000], [0, 0, 0, 1000], [7, 400, 0, 1022],
            [17, 400, 300, 1044], [17, 400, 300, 1181]])
        self.assertEqual([r["inputParts"][3] for r in state["steps"]], [0, 0, 1, 2])
        self.assertEqual(list(parts(state)), state["compositionKinds"])
        self.assertEqual(list(parts(state).values()), state["steps"][-1]["inputParts"])
        self.assertNotIn("opaque agent payload", json.dumps(state))

    def test_unidentifiable_growth_stays_unknown(self):
        image = item("message", role="user", content=[{"type": "input_image", "image_url": "fixture"}])
        opaque = item("agent_message", content=[{"type": "encrypted_content", "encrypted_content": "fixture"}])
        state = self.advance(image, with_reasoning(500, 500, "first", 9),
                             image, opaque, usage(900, 1400, "mixed"), usage(1000, 2400, "unchanged"))
        self.assertEqual([r["inputParts"][5:] for r in state["steps"]],
                         [[0, 0, 0, 500], [9, 0, 0, 891], [9, 0, 0, 991]])
        self.assertEqual(state["composition"]["evidence"]["mixedImageAgentSteps"], 1)

    def test_invalid_reasoning_never_increases_attributed_input(self):
        rows = [with_reasoning(100, i * 100, str(i), raw)
                for i, raw in enumerate((True, -1, 51, 1.5, "12", None), 1)]
        state = self.advance(*rows, usage(100, 700, "last"))
        self.assertTrue(all(r["inputParts"][5:] == [0, 0, 0, 100] for r in state["steps"]))

    def test_inferred_inputs_are_capped_and_cleared_on_compaction(self):
        state = self.advance(with_reasoning(100, 100, "first", 20),
                             item("message", role="user", content=[{"type": "input_image", "image_url": "fixture"}]),
                             usage(242, 342, "picture"), usage(50, 392, "limited"), usage(200, 592, "larger"))
        self.assertEqual([r["inputParts"][5:] for r in state["steps"][1:]],
                         [[20, 100, 0, 122], [20, 30, 0, 0], [20, 30, 0, 150]])
        self.assertTrue(state["steps"][2]["compositionEvidence"]["estimatesCapped"])
        state = self.advance(with_reasoning(240, 832, "compact", 8),
                             ("compacted", {"compaction_response_id": "compact", "replacement_history": []}),
                             usage(0, 100), usage(400, 500, "after"))
        self.assertEqual([r["inputParts"] for r in state["requests"][-3:]],
                         [[0] * 8 + [240], [0] * 9, [0] * 8 + [400]])

    def test_scaled_input_preserves_text_and_cannot_seed_image_growth(self):
        state = self.advance(with_reasoning(100, 100, "first", 30),
                             item("message", role="user", content="abcd" * 20), usage(5, 105, "scaled"),
                             item("message", role="user", content=[{"type": "input_image", "image_url": "fixture"}]),
                             usage(500, 605, "restored"))
        scaled, restored = state["steps"][1:]
        self.assertEqual(scaled["inputParts"], [0, 0, 0, 5, 0, 0, 0, 0, 0])
        self.assertEqual(restored["inputParts"], [0, 0, 0, 20, 0, 0, 0, 0, 480])

    def test_mirror_is_one_step_and_its_tool_result_stays_with_issuing_response(self):
        state = self.advance(item("message", role="user", content="hello"),
                             item("function_call", name="read", call_id="sensitive-id", arguments="abcd"),
                             usage(100, 120, "r1"), item("function_call_output", call_id="sensitive-id", output="result!!"),
                             usage(100, 100), item("agent_message", content="new"), item("reasoning"), usage(110, 230, "r2"))
        first, second = state["steps"]
        self.assertEqual((first["sourceIndices"], first["endIndex"], second["delta"]), ([1, 2], 2, 10))
        call, = first["calls"]
        self.assertEqual((call["id"], call["argumentTokens"], call["outputTokens"], call["resultLine"]),
                         ("call-3", 1, 2, 5))
        self.assertEqual([(e["id"], e["phase"]) for e in first["events"]], [("2-message", "input"), ("5-tool", "tool")])
        self.assertEqual([e["id"] for e in second["events"]], ["7-agent"])
        self.assertEqual(state["stepAliases"], {"1": 1, "2": 1, "3": 3})

    def test_parallel_delayed_and_partial_results_keep_the_original_owner(self):
        before = self.advance(item("function_call", name="one", call_id="a", arguments=""),
                              item("function_call", name="two", call_id="b", arguments="abcd"), usage(40, 40, "first"),
                              item("reasoning"), usage(44, 84, "second"))
        self.assertEqual([c["status"] for c in before["steps"][0]["calls"]], ["pending", "pending"])
        nested_event = completed("McpToolCall", id="runtime", parent_call_id="b", server="demo", tool="get")
        self.advance(nested_event, item("function_call_output", call_id="b",
                                        output=[{"type": "input_image", "image_url": "hidden"}]))
        part = json.dumps({"type": "response_item", "payload": {"type": "function_call_output", "call_id": "a",
                                                               "output": ""}})
        with self.session.path.open("a") as stream:
            stream.write(part[:-1])
        partial = json.loads(self.session.snapshot())
        self.assertIsNone(partial["steps"][0]["calls"][0]["resultLine"])
        with self.session.path.open("a") as stream:
            stream.write(part[-1:] + "\n")
        after = json.loads(self.session.snapshot())
        first, second = after["steps"]
        one, two = first["calls"]
        self.assertEqual((one["outputTokens"], two["outputTokens"], two["hasNonTextResult"]), (0, None, True))
        self.assertEqual([(e["id"], e["callId"]) for e in first["events"]],
                         [(two["eventIds"][0], two["id"]), (one["eventIds"][0], one["id"])])
        self.assertEqual(second["events"], [])
        self.assertGreater(after["historyRevision"], partial["historyRevision"])

    def test_older_usage_and_an_unmatched_result_do_not_invent_an_issuer(self):
        state = self.advance(item("function_call", name="exec_command", id="older-call", arguments="{}"), usage(20, 20),
                             ("event_msg", {"type": "exec_command_end", "call_id": "older-call",
                                            "command": ["echo", "ok"], "exit_code": 0}),
                             item("function_call_output", parent_call_id="older-call", output=[]),
                             item("function_call_output", name="orphan", output="from omitted history"),
                             item("reasoning"), usage(25, 45))
        first, second = state["steps"]
        self.assertEqual([(e["name"], e["phase"]) for e in first["events"]], [("echo", "tool")])
        self.assertEqual((first["calls"][0]["outputTokens"], first["calls"][0]["resultLine"]), (0, 5))
        self.assertEqual((second["calls"], [(e["name"], e["phase"]) for e in second["events"]]), ([], [("orphan", "input")]))

    def test_return_provenance_uses_delivery_and_response_boundaries(self):
        state = self.advance(item("function_call", name="one", call_id="a", arguments="{}"),
                             item("function_call", name="two", call_id="b", arguments="{}"),
                             item("function_call_output", call_id="b", output="already returned"),
                             usage(20, 25, "first"), usage(20, 24),
                             item("reasoning"), item("function_call_output", call_id="a", output=[]),
                             item("function_call_output", call_id="b", output="duplicate"),
                             item("function_call_output", call_id="orphan", output="unknown issuer"),
                             item("message", role="assistant", phase="final_answer", content="The checks passed."),
                             usage(30, 55, "second"), item("reasoning"), usage(35, 90, "third"))
        first, second, third = state["steps"]
        one, two = first["calls"]
        self.assertEqual([r["incomingCallIds"] for r in state["steps"]], [[], [two["id"]], [one["id"]]])
        self.assertEqual((second["replyPreview"], second["replyLine"]), ("The checks passed.", 11))
        after = self.advance(item("function_call", name="late", call_id="c", arguments="{}"), usage(40, 130, "fourth"),
                             item("function_call_output", call_id="c", output="result"),
                             ("compacted", {"replacement_history": []}), usage(0, 100),
                             item("reasoning"), usage(25, 125, "after"))
        self.assertEqual(after["steps"][-1]["incomingCallIds"], [])
        self.assertEqual(json.loads(self.session.snapshot())["steps"], after["steps"])

    def test_previews_project_safe_fields_and_keep_model_visible_results_separate(self):
        secret = "PRIVATE_FIXTURE_CREDENTIAL"
        script = f"cat > /private/tmp/check.py <<'PY'\nprint('{secret}')\nPY"
        args = "text(await tools.exec_command({cmd:" + json.dumps(script) + "}))"
        pending = self.advance(item("custom_tool_call", name="exec", call_id="outer", input=args),
                               usage(30, 40, "first"))["steps"][0]["calls"][0]
        self.assertEqual(pending["commandPreview"], "cat > …/check.py")
        self.assertNotIn("resultPreview", pending)
        result = '{"newCheckReady":true,"secretKey":true,"report":"' + secret + '"}'
        rows = self.advance(completed("McpToolCall", parent_call_id="outer", id="nested", server="demo",
                                      tool="read_thread", arguments={"includeTurns": False, "password": secret},
                                      result={"content": [{"type": "text", "text": result}]}),
                            item("custom_tool_call_output", call_id="outer", output=result),
                            item("function_call", name="exec_command", id="legacy", arguments="{}"),
                            ("event_msg", {"type": "exec_command_end", "call_id": "legacy", "exit_code": 0,
                                          "command": ["node", "--check", "/private/tmp/code.js", secret],
                                          "aggregated_output": secret}), usage(40, 80, "second"),
                            item("function_call_output", call_id="legacy", output=[{"type": "input_image", "image_url": secret}]),
                            item("message", role="assistant", content="Password: " + secret), usage(45, 125, "last"))
        first, second, last = rows["steps"]
        nested, = first["events"]
        self.assertEqual((nested["commandPreview"], nested["resultPreview"], first["calls"][0]["resultPreview"]),
                         ("read_thread(includeTurns: false)", "newCheckReady: true", "newCheckReady: true"))
        command, = second["events"]
        self.assertEqual((command["commandPreview"], command["resultPreview"]), ("node --check …/code.js", "Exit 0"))
        self.assertNotIn("resultPreview", second["calls"][0])
        self.assertNotIn("replyPreview", last)
        self.assertNotIn(secret, json.dumps(rows))

    def test_request_model_and_composition_follow_response_and_turn_boundaries(self):
        explicit = usage(40, 100, "first")
        explicit[1]["attribution"] = {"model": "provider/actual"}
        after = self.advance(("turn_context", {"turn_id": "a", "model": "selected"}),
                             item("message", role="user", content="abcd" * 8), explicit, usage(40, 90),
                             item("reasoning"), usage(50, 150, "second"),
                             ("event_msg", {"type": "task_started", "turn_id": "b"}), usage(60, 210, "third"))
        rows = after["requests"]
        self.assertEqual([(r["model"], r["modelSource"]) for r in rows],
                         [("provider/actual", "attribution")] * 2 + [("selected", "turn"), (None, None)])
        self.assertEqual(dict(zip(after["compositionKinds"], rows[0]["inputParts"])),
                         {"skills": 0, "mcp": 0, "tools": 0, "messages": 8, "other": 0,
                          "reasoning": 0, "images": 0, "agents": 0, "unattributed": 32})
        self.assertEqual([sum(r["inputParts"]) for r in rows], [r["input"] for r in rows])

    def test_identified_compactor_does_not_inherit_the_chat_prompt_or_model(self):
        self.advance(("turn_context", {"turn_id": "a", "model": "chat"}),
                     item("message", role="user", content="abcd" * 10), usage(50, 80, "summary"), usage(50, 70))
        after = self.advance(("compacted", {"compaction_response_id": "summary", "replacement_history": []}))
        rows = after["requests"]
        self.assertTrue(all(r["model"] is None and r["compositionStatus"] == "compaction-input-unknown"
                            and r["inputParts"] == [0] * 8 + [50] for r in rows))
        self.assertEqual((after["composition"]["status"], parts(after)["unattributed"]),
                         ("compaction-input-unknown", 50))
        self.assertIsNone(after["composition"]["evidence"])
        self.assertEqual([row["compositionEvidence"] for row in rows], [None, None])
        self.assertGreater(after["historyRevision"], 0)
        finished = self.advance(usage(0, 60), completed("ContextCompaction", id="another-notice"),
                                item("reasoning"), usage(35, 115, "following"))
        self.assertEqual([(s["index"], s["sourceIndices"], s["delta"]) for s in finished["steps"]],
                         [(1, [1, 2], None), (4, [4], -15)])
        self.assertEqual((finished["stepAliases"]["3"], set(finished["eventAliases"].values())),
                         (1, {next(e["id"] for e in finished["steps"][0]["events"] if e["kind"] == "compaction")}))

    def test_theme_follows_desktop_config_without_any_new_rollout_rows(self):
        config = self.session.path.parents[4] / "config.toml"
        for contents, expected in [('[desktop]\nappearanceTheme = "dark"', "dark"),
                                   ('desktop.appearanceTheme = "light"', "light"),
                                   ('[desktop]\nappearanceTheme = "other"', "system"),
                                   ('[other]\nappearanceTheme = "dark"', "system")]:
            with self.subTest(contents=contents):
                config.write_text(contents, encoding="utf-8")
                self.assertEqual(json.loads(self.session.snapshot())["theme"], expected)

    def test_recorded_compaction_limit_changes_and_gaps_are_isolated_by_thread_and_turn(self):
        path = self.session.path.parents[4] / "logs_2.sqlite"
        turn = "00000000-0000-4000-8000-000000000001"
        other_turn = "00000000-0000-4000-8000-000000000002"
        self.assertEqual(json.loads(self.session.snapshot())["compactionLimits"], [])
        schema = """CREATE TABLE logs (id INTEGER PRIMARY KEY, ts INTEGER, ts_nanos INTEGER,
                    thread_id TEXT, target TEXT, feedback_log_body TEXT)"""

        def append(db, instant, turn_id=turn, limit="Some(90)", scope="Total", thread="fixture", target="codex_core::session::turn"):
            message = (f'turn{{model=test-model}}: post sampling token usage turn_id={turn_id} '
                       f'auto_compact_limit_scope={scope} auto_compact_scope_limit={limit} full_context_window_limit=Some(95)')
            db.execute("INSERT INTO logs VALUES(NULL,?,?,?,?,?)", (instant, 123, thread, target, message))
            db.commit()

        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(schema)
            append(db, 100, thread="different")
            append(db, 101, target="feedback_tags")
            append(db, 102, limit="Some(-2)")
            append(db, 103)
            append(db, 104)
            append(db, 105, scope="BodyAfterPrefix")
            append(db, 106, limit="None")
            append(db, 107, limit="Some(75)")
            append(db, 108, turn_id=other_turn, limit="Some(75)")
            result = json.loads(self.session.snapshot())
            entries = result["compactionLimits"]
            self.assertEqual([(r["turnId"], r["tokens"]) for r in entries],
                             [(turn, 90), (turn, None), (turn, 75), (other_turn, 75)])
            self.assertEqual(entries[0], {"turnId": turn, "model": "test-model", "tokens": 90, "window": 95,
                                          "time": "1970-01-01T00:01:43.000000123Z"})
            append(db, 109, turn_id=other_turn, limit="Some(75)")
            self.assertEqual(json.loads(self.session.snapshot())["historyRevision"], result["historyRevision"])

        path.rename(path.with_suffix(".old"))
        with closing(sqlite3.connect(path)) as db:
            db.execute(schema)
            append(db, 110, turn_id=other_turn, limit="None")
        rotated = json.loads(self.session.snapshot())
        self.assertEqual(rotated["compactionLimits"][:-1], entries)
        self.assertIsNone(rotated["compactionLimits"][-1]["tokens"])
        self.assertGreater(rotated["historyRevision"], result["historyRevision"])
        path.write_bytes(b"damaged database")
        self.assertEqual(json.loads(self.session.snapshot())["compactionLimits"], rotated["compactionLimits"])

    def test_native_base_colors_and_translucent_tokens(self):
        palette = json.loads(self.session.snapshot())["palettes"]
        keys = ("surface", "surfaceUnder", "panel", "control", "text", "secondaryText", "accentSoft", "onAccent")
        self.assertEqual([palette["light"][k] for k in keys],
                         ["#ffffff", "#f6f6f6", "#ffffff", "#ffffff", "#1a1c1f", "#1a1c1fb1", "#e5f2ff", "#ffffff"])
        self.assertEqual([palette["dark"][k] for k in keys],
                         ["#181818", "#141414", "#232323", "#2d2d2d", "#dfdfdf", "#ffffffb5", "#0d273f", "#ffffff"])

    def test_custom_palette_and_preset_refresh_without_mode_or_rollout_changes(self):
        config = self.session.path.parents[4] / "config.toml"
        config.write_text('[desktop]\nappearanceDarkCodeThemeId = "github"\n', encoding="utf-8")
        first = json.loads(self.session.snapshot())
        self.assertEqual(first["palettes"]["dark"]["surface"], "#0d1117")
        config.write_text('[desktop.appearanceDarkChromeTheme]\nsurface = "#101010"\naccent = "#257FE8"\n'
                          'ink = "url(https://invalid.example)"\n[desktop.appearanceDarkChromeTheme.semanticColors]\n'
                          'skill = "#CF2F98"\n', encoding="utf-8")
        second = json.loads(self.session.snapshot())
        dark = second["palettes"]["dark"]
        self.assertEqual((first["theme"], second["theme"], dark["surface"], dark["text"], dark["accentText"],
                          dark["onAccent"], dark["skill"]),
                         ("system", "system", "#101010", "#ffffff", "#7ab1f1", "#000000", "#cf2f98"))
        self.assertTrue(all(re.fullmatch(r"#[0-9a-f]{6}(?:[0-9a-f]{2})?", value)
                            for palette in second["palettes"].values() for value in palette.values()))


if __name__ == "__main__":
    unittest.main()
