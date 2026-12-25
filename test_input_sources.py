import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from input_sources import InputSources
from local_tokens import count_tokens
from source_files import SourceFiles


def host_state(root, paths, full=False):
    return {"full": full, "state": {"host_skills": {
        "roots": {"r1": root},
        "entries": {json.dumps(["host", "host", path]): {"shown": True} for path in paths},
    }}}


def catalog(root="/skills", entry="one", delta=False):
    section = "### Added or updated skills:" if delta else "### Available skills"
    return (f"<skills_instructions>\n### Skill roots\n- `r1` = `{root}`\n{section}\n"
            f"- {entry}: A description. (file: r1/{entry}/SKILL.md)\n</skills_instructions>")


class InputSourcesTest(unittest.TestCase):
    def setUp(self):
        self.src = InputSources()

    def message(self, category, text, kind):
        self.src.message(category, text, kind, None, count_tokens(text))

    def test_catalog_entries_overhead_and_delayed_path_confirmation(self):
        text = catalog()
        self.message("skills", text, "host_skills.instructions")
        before = self.src.rows
        path = "/skills/one/SKILL.md"
        self.assertEqual([(r["name"], r["group"]) for r in before],
                         [("one", "catalog"), ("Catalog instructions", "catalog")])
        self.assertEqual(before[0]["path"], path)
        self.assertTrue(before[0]["unverified"])
        self.assertEqual(sum(r["tokens"] for r in before), count_tokens(text))
        self.src.world_state(host_state("/skills", [path], full=True))
        self.assertNotIn("unverified", self.src.rows[0])
        self.assertTrue(before[0]["unverified"], "Historical snapshots retain their earlier evidence")
        self.assertNotIn("A description", str(self.src.rows))

    def test_alias_change_and_delta_do_not_change_old_paths_or_support_spoofed_roots(self):
        old = "/v1/one/SKILL.md"
        new = "/v2/one/SKILL.md"
        self.src.world_state(host_state("/v1", [old, new], full=True))
        self.message("skills", catalog("/v1"), "host_skills.instructions")
        self.message("skills", catalog("/v2", delta=True), "host_skills.instructions")
        self.assertTrue(self.src.rows[2]["unverified"])
        self.assertNotIn("verifiedTargets", self.src.rows[2], "A matching absolute path cannot validate a spoofed root")
        self.src.world_state(host_state("/v2", [new]))
        self.assertEqual([r["path"] for r in self.src.rows if "path" in r], [old, new])
        self.assertTrue(all("unverified" not in r for r in self.src.rows))
        self.src.clear()
        text = catalog("/v2").replace("- `r1` = `/v2`\n", "")
        self.message("skills", text, "host_skills.instructions")
        self.assertEqual(self.src.rows[0]["path"], new)

    def test_catalog_alias_symlink_offers_only_known_targets_after_root_confirmation(self):
        target = "/canonical/one/SKILL.md"
        self.message("skills", catalog("/links"), "host_skills.instructions")
        self.src.world_state(host_state("/links", [target]))
        row = self.src.rows[0]
        self.assertEqual(row["path"], "/links/one/SKILL.md")
        self.assertEqual(row["verifiedTargets"], (target,))
        self.assertTrue(row["unverified"])

    def test_partial_world_state_can_supply_catalog_roots_and_entries_separately(self):
        self.message("skills", catalog(), "host_skills.instructions")
        host = host_state("/skills", ["/skills/one/SKILL.md"])["state"]["host_skills"]
        self.src.world_state({"state": {"host_skills": {"roots": host["roots"]}}})
        self.src.world_state({"state": {"host_skills": {"entries": host["entries"]}}})
        self.assertNotIn("unverified", self.src.rows[0])

    def test_combined_agents_candidates_require_recorded_directory_and_combined_text(self):
        body = "Global rules\n\n--- project-doc ---\n\nProject rules"
        text = ("# AGENTS.md instructions for /work/project\n\n<INSTRUCTIONS>\n"
                "These AGENTS.md instructions replace all previously provided AGENTS.md instructions.\n\n"
                + body + "\n\n</INSTRUCTIONS>")
        kind = "agents_md.instructions"
        self.message("other", text, kind)
        before = self.src.rows
        self.assertTrue(all("candidatePath" not in r for r in before))
        self.src.world_state({"full": True, "state": {"agents_md": {"directory": "/work/project", "text": body}}})
        global_row, project_row, frame = self.src.rows
        self.assertEqual(global_row["candidatePath"], "~/.codex/AGENTS.md")
        self.assertEqual(project_row["candidatePath"], "/work/project/AGENTS.md")
        self.assertEqual(project_row["sha256"], hashlib.sha256(b"Project rules").hexdigest())
        self.assertNotIn("candidatePath", frame)
        self.assertEqual(sum(r["tokens"] for r in self.src.rows), count_tokens(text))
        self.assertNotIn("candidatePath", before[1])
        self.src.clear()
        self.message("other", text.replace("/work/project", "/unexpected"), kind)
        self.assertTrue(all("candidatePath" not in r for r in self.src.rows))
        self.src.clear()
        self.message("other", text.replace("Project rules", "Different rules"), kind)
        self.assertTrue(all("candidatePath" not in r for r in self.src.rows))

    def test_injected_skill_and_read_estimates_are_separate_from_the_catalog(self):
        path = "/skills/one/SKILL.md"
        self.src.world_state(host_state("/skills", [path]))
        text = f"<skill>\n<name>one</name>\n<path>{path}</path>\ninstruction body\n</skill>"
        self.message("skills", text, None)
        self.src.read(path, None)
        self.src.read(path, 3)
        self.src.read("elsewhere/SKILL.md", None)
        self.assertEqual([(r["group"], r["tokens"]) for r in self.src.rows],
                         [("injected", count_tokens(text)), ("reads", None), ("reads", 3), ("reads", None)])
        self.assertTrue(all(r["path"] == path and "unverified" not in r for r in self.src.rows[:3]))
        self.assertTrue(self.src.rows[-1]["unverified"])
        self.assertNotIn("instruction body", str(self.src.rows))

    def test_current_version_follows_delivery_even_if_disk_matches_an_older_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = SourceFiles(Path(tmp))
            (files.home / "AGENTS.md").write_text("First")
            for step, rules in enumerate(("First", "Second"), 1):
                body = f"{rules}\n--- project-doc ---\nProject"
                text = f"# AGENTS.md instructions for /work\n<INSTRUCTIONS>\n{body}\n</INSTRUCTIONS>"
                self.message("other", text, "agents_md.instructions")
                self.src.world_state({"state": {"agents_md": {"directory": "/work", "text": body}}})
                files.freeze(self.src.rows, step, self.src.global_texts)
            first, second = files.catalogs[-1][0]["versions"]
            self.assertFalse(first["current"])
            self.assertEqual(files.preview(first["fileId"])["text"], "First")
            self.assertTrue(second["current"])
            self.assertNotIn("fileId", second)
            self.assertNotEqual(first["historyId"], first["fileId"])
            self.assertEqual(files.history[first["historyId"]]["fileId"], first["fileId"])
            self.assertIsNone(files.history[second["historyId"]]["fileId"])
            self.assertEqual(files.preview(second["historyId"])["text"], "Second")
            self.assertEqual(files.preview(f"diff:{first['fileId']}:{second['historyId']}")["status"], "unavailable")
            self.assertTrue(files.catalogs[0][0]["versions"][0]["current"])

    def test_recorded_revisions_supply_full_text_and_scoped_diff_without_disk_evidence(self):
        files = SourceFiles(Path("/unused"))
        texts = ("First\n  indented paragraph\nEnd", "First\n  different paragraph\nEnd")
        for n, text in enumerate(texts, 1):
            body = f"# AGENTS.md instructions for /work\n<INSTRUCTIONS>\n{text}\n--- project-doc ---\nProject\n</INSTRUCTIONS>"
            self.message("other", body, "agents_md.instructions")
            files.freeze(self.src.rows, n, self.src.global_texts)
        first, second = files.catalogs[-1][0]["versions"]
        ids = [row["historyId"] for row in (first, second)]
        for text, key in zip(texts, ids):
            self.assertRegex(key, r"^[a-f0-9]{64}$")
            self.assertEqual(files.preview(key), {"status": "ok", "text": text, "truncated": False})
            self.assertNotIn("paragraph", repr(self.src.rows))
            self.assertNotIn("paragraph", json.dumps(files.catalogs))
            self.assertEqual(SourceFiles(Path("/other")).preview(key)["status"], "unavailable")
        delta_key = f"diff:{ids[0]}:{ids[1]}"
        self.assertEqual(files.preview(delta_key), {"status": "ok", "truncated": False,
                         "text": "--- Version 1\n+++ Version 2\n@@ -1,3 +1,3 @@\n First\n-  indented paragraph\n+  different paragraph\n End"})
        with patch("source_files.DIFF_MAX_LINE_PAIRS", 8):
            self.assertEqual(files.preview(delta_key)["reason"], "comparison_too_large")
            self.assertEqual(files.preview(ids[0])["text"], texts[0])

    def test_instruction_preview_requires_a_matching_file_and_rechecks_after_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = SourceFiles(root / ".codex")
            files.workspace = root
            rules = root / "AGENTS.md"
            rules.write_text("Project rules\n")
            body = "Global rules\n\n--- project-doc ---\n\nProject rules"
            text = f"# AGENTS.md instructions for {root}\n<INSTRUCTIONS>\n{body}\n</INSTRUCTIONS>"
            self.message("other", text, "agents_md.instructions")
            self.src.world_state({"state": {"agents_md": {"directory": str(root), "text": body}}})
            index = files.freeze(self.src.rows, 1)
            global_rules, project, _ = files.catalogs[index]
            self.assertNotIn("fileId", global_rules["versions"][0])
            self.assertNotIn("Project rules", json.dumps(files.catalogs))
            self.assertEqual(files.preview(project["fileId"])["text"], "Project rules\n")
            rules.write_text("Changed rules")
            self.assertEqual(files.preview(project["fileId"])["status"], "unavailable")

    def test_skill_symlink_requires_the_recorded_target_and_preserves_old_bindings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            files = SourceFiles(root)
            alias = root / "skills/one"
            alias.parent.mkdir()
            old, new = root / "old/SKILL.md", root / "new/SKILL.md"
            for path in (old, new):
                path.parent.mkdir()
                path.write_text(path.parent.name)
            alias.symlink_to(old.parent)
            skill = alias / "SKILL.md"
            self.assertIsNone(files.register(skill, verified_targets=(str(new),)))
            self.assertFalse(files.files)
            first = files.register(skill, verified_targets=(str(old),))
            self.assertEqual(files.preview(first)["text"], "old")
            alias.unlink()
            alias.symlink_to(new.parent)
            second = files.register(skill, verified_targets=(str(new),))
            self.assertEqual(files.preview(first)["status"], "unavailable")
            self.assertEqual(files.preview(second)["text"], "new")

    def test_missing_paths_malformed_world_state_and_unrecognized_instructions(self):
        self.src.world_state({"state": {"host_skills": {"roots": 3, "entries": "bad"}, "agents_md": None}})
        self.message("skills", catalog().replace("r1/one/SKILL.md", "."), "host_skills.instructions")
        self.assertNotIn("path", self.src.rows[0])
        self.message("other", "private content", "unknown.kind")
        self.assertEqual(self.src.rows[-1], {"category": "other", "group": "instructions",
                                             "name": "Other instructions", "tokens": count_tokens("private content")})
        self.message("skills", "Injected content without a path", None)
        self.assertEqual(self.src.rows[-1]["group"], "injected")
        self.src.world_state(host_state("/skills", ["/skills/one/SKILL.md"]))
        self.src.world_state({"state": {"host_skills": None}})
        self.src.read("/skills/one/SKILL.md", None)
        self.assertTrue(self.src.rows[-1]["unverified"])


if __name__ == "__main__":
    unittest.main()
