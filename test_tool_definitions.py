import json
import unittest
from copy import deepcopy

from local_tokens import count_tokens
from tool_definitions import deferred_node, definition_nodes, merge_nodes


class DefinitionTest(unittest.TestCase):
    def check_tree(self, nodes):
        self.assertEqual(len({node["name"] for node in nodes}), len(nodes))
        for node in nodes:
            self.assertIs(type(node["tokens"]), int)
            self.assertGreater(node["tokens"], 0)
            if "children" in node:
                self.assertEqual(self.check_tree(node["children"]), node["tokens"])
        return sum(node["tokens"] for node in nodes)

    def test_only_prose_in_schema_and_namespaces(self):
        schema = {"description": "All inputs", "properties": {
            "description": {"description": "Description value"},
            "items": {"items": {"oneOf": [{"description": "First"}, {"description": "Second"}]}},
            "key": {"examples": [{"description": "not counted"}], "default": {"description": "omitted"}}}}
        tool = {"type": "function", "name": "run", "description": "Run a job", "parameters": schema}
        tree = definition_nodes([{"type": "namespace", "name": "jobs", "description": "Jobs", "tools": [tool]},
                                 {"type": "custom", "name": "other", "format": {"definition": "ignored"}}])
        expected = sum(map(count_tokens, ["Jobs", "Run a job", "All inputs", "Description value", "First", "Second"]))
        self.assertEqual(self.check_tree(tree), expected)
        self.assertEqual([n["name"] for n in tree[0]["children"]], ["run", "Description"])
        self.assertNotIn("Description value", json.dumps(tree))

    def test_exec_keeps_web_subheadings_together(self):
        web = "## web\n### `web__run`\nSearch\n## Examples\nSome examples\n## Citations\nCite sources."
        description = ("Intro\n### `apply_patch`\nPatch\n## clock\n### `clock__now`\nTime\n"
                       "## image_gen\n### `image_gen__draw`\nDraw\n" + web)
        tree = definition_nodes([{"type": "custom", "name": "exec", "description": description}])
        self.assertEqual(self.check_tree(tree), count_tokens(description))
        sections = {n["name"]: n["tokens"] for n in tree[0]["children"]}
        self.assertEqual(set(sections), {"General", "apply_patch", "Clock", "Image generation", "Web"})
        self.assertLessEqual(abs(sections["Web"] - count_tokens(web)), 1)

    def test_additional_versions_preserve_snapshots_and_count_each_delivery_once(self):
        def catalog(description):
            return definition_nodes([{"type": "namespace", "name": "functions", "tools": [
                {"type": "custom", "name": "exec", "description": description}]}])

        first = catalog("Initial version")
        plus = catalog("New version\n## web\nSearch")
        saved = deepcopy((first, plus))
        merged = merge_nodes(first, plus)
        self.assertEqual(self.check_tree(merged), first[0]["tokens"] + plus[0]["tokens"])
        self.assertEqual([n["name"] for n in merged[0]["children"][0]["children"]], ["General", "Web"])
        merged[0]["children"][0]["children"][1]["name"] = "Changed"
        self.assertEqual((first, plus), saved)

    def test_deferred_text_is_counted_once_and_exposes_only_identifiers(self):
        text = ("<tools>\nDeferred tool namespaces:\n- mcp__demo: private_details\n- mcp__other\n"
                "- mcp__demo: more_private_details\n</tools>")
        node = deferred_node(text)
        self.assertEqual(self.check_tree([node]), count_tokens(text))
        self.assertEqual({n["name"] for n in node["children"]}, {"General", "mcp__demo", "mcp__other"})
        self.assertNotIn("private", json.dumps(node))
        self.assertNotIn("children", deferred_node("a catalog in an unknown format"))

    def test_unknown_names_and_invalid_blocks_do_not_leak_raw_data(self):
        nodes = definition_nodes([None, {"name": "<bad>", "description": "secret"},
                                  {"name": "sk-private", "description": "content"}, {"name": 4}])
        self.assertEqual(nodes, [{"name": "Other", "tokens": count_tokens("secret") + count_tokens("content")}])
        self.assertEqual(definition_nodes(None), [])


if __name__ == "__main__":
    unittest.main()
