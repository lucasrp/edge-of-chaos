"""Wiki projection and synthesis routing (ADR-0005).

The wiki is a re-rendered projection of the graph. These pin the parts that need no LLM and no
graph: fact de-duplication, honoring the grill's `merged_into`, the honest cluster tag, and the
English-idiom synthesis prompt. The injected `q` stands in for the Neo4j query function.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import wiki_render  # noqa: E402


class FactsAreDedupedPreservingOrder(unittest.TestCase):
    def test_duplicate_facts_collapse_to_first_occurrence(self):
        rows = [{"f": "A"}, {"f": "A"}, {"f": "B"}]
        q = mock.Mock(return_value=rows)
        self.assertEqual(wiki_render._facts(q, "test", "x"), ["A", "B"])
        self.assertEqual(q.call_args.kwargs["g"], "test")
        self.assertEqual(q.call_args.args[0].count("group_id:$g"), 2)


class ClustersHonorTheGrillsMerge(unittest.TestCase):
    def test_merged_into_entity_is_dropped_from_its_cluster(self):
        ents = [
            {"d": "genotype change proposal", "n": "genotype change proposal", "m": None},
            {"d": "genotype-change-proposal", "n": "genotype-change-proposal",
             "m": "genotype change proposal"},
        ]
        q = lambda c, **k: ([{"l": "Genotype workflow"}] if "l" not in k else ents)
        (label, got), = wiki_render._clusters(q, "exp004")
        self.assertEqual([e["n"] for e in got], ["genotype change proposal"])


class ClusterTagReflectsGrilledState(unittest.TestCase):
    def test_all_grilled_is_curated(self):
        self.assertEqual(wiki_render.cluster_tag(5, 5), "curated")

    def test_none_grilled_is_draft(self):
        self.assertEqual(wiki_render.cluster_tag(0, 4), "draft")

    def test_partial_shows_progress(self):
        self.assertEqual(wiki_render.cluster_tag(3, 5), "3/5 grilled")


class SynthesisPromptPinsEnglishKeepingCoinedTerms(unittest.TestCase):
    def test_prompt_pins_english_but_preserves_the_coined_idiom(self):
        p = wiki_render.synthesis_prompt("Beat lifecycle", ["assemble blocks the beat"],
                                         "IDIOM-X", "VOCAB-Y", identity="test")
        self.assertIn("English", p)               # output language pinned
        self.assertIn("not their language", p)    # idiom = terminology, not language
        self.assertIn("verbatim", p)              # coined terms kept untranslated
        self.assertIn("IDIOM-X", p)               # the idiom flows through
        self.assertIn("VOCAB-Y", p)               # the projects' vocabulary flows through
        self.assertIn("assemble blocks the beat", p)
        self.assertIn("Beat lifecycle", p)


class WikiRenderRouting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.out = self.home / "output"
        self.yaml = self.home / "agent.yaml"
        self.yaml.write_text("routers: {}\n")
        self.start(mock.patch.dict(os.environ, {"EDGE_GROUP": "test", "EDGE_HOME": tmp.name},
                                   clear=True))
        self.start(mock.patch.object(wiki_render, "project_vocab", return_value="Sample"))
        self.load_key = self.start(mock.patch.object(wiki_render, "_load_key"))
        self.api = self.start(mock.patch("openai.OpenAI"))
        response = self.api.return_value.chat.completions.create.return_value
        response.choices[0].message.content = "A summary"
        self.cli = self.start(mock.patch("_llm.CodexClient._default_exec"))
        self.driver = self.start(mock.patch("neo4j.GraphDatabase.driver")).return_value
        self.run_query = self.driver.session.return_value.__enter__.return_value.run

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def render(self, style="threads"):
        wiki_render.main("test", self.out, style)

    def rows(self, *results):
        from neo4j import Record
        self.run_query.side_effect = [[Record(row) for row in rows] for rows in results]

    def curated(self):
        self.rows([{"l": "Library"}], [{"d": "Book", "n": "book"}], [{"f": "A fact"}], [])

    def test_empty_and_uncurated_graphs_need_no_model(self):
        self.run_query.return_value = []
        self.render()
        self.assertTrue((self.out / "index.html").is_file())
        self.render("dictionary")
        self.assertTrue((self.out / "dictionary.html").is_file())
        self.rows([], [{"n": "book", "d": "Book"}], [{"f": "A fact"}])
        self.render()
        self.assertIn("cluster-noncurated.html", (self.out / "index.html").read_text())
        self.assertIn("A fact", (self.out / "cluster-noncurated.html").read_text())
        self.load_key.assert_not_called()
        self.api.assert_not_called()
        self.cli.assert_not_called()

    def test_render_provider_from_install_handles_both_styles(self):
        self.yaml.write_text("routers:\n  chat: {provider: openai}\n"
                             "  render: {provider: codex, model: example}\n")
        self.cli.side_effect = ["A <summary>", '{"Book": "A volume"}']
        self.curated()
        self.render()
        self.curated()
        self.render("dictionary")
        self.assertEqual([c.args[1:] for c in self.cli.call_args_list],
                         [("example", 600), ("example", 700)])
        self.assertIn("A fact", self.cli.call_args.args[0])
        self.assertIn("A &lt;summary&gt;", (self.out / "cluster-library.html").read_text())
        self.assertIn("A volume", (self.out / "dictionary.html").read_text())
        self.api.assert_not_called()
        self.load_key.assert_not_called()

    def test_clusters_with_no_active_members_skip_synthesis(self):
        self.rows([{"l": "Old"}], [{"m": "merged"}], [])
        self.render()
        self.assertNotIn("cluster-old.html", (self.out / "index.html").read_text())
        self.api.assert_not_called()

    def test_invalid_route_does_not_select_the_legacy_api(self):
        self.yaml.write_text("routers:\n  render: {provider: null, model: example}\n")
        self.curated()
        with self.assertRaisesRegex(ValueError, "provider"):
            self.render()
        self.api.assert_not_called()

    def test_subscription_failure_closes_driver_without_api_retry(self):
        import _llm
        self.yaml.write_text("routers:\n  render: {provider: codex}\n")
        self.curated()
        self.cli.side_effect = _llm.LLMTransportError("private CLI detail", status=401)
        with self.assertRaises(_llm.LLMTransportError) as failure:
            self.render()
        self.assertEqual(failure.exception.status, 401)
        self.assertNotIn("private CLI detail", str(failure.exception))
        self.driver.close.assert_called_once()
        self.api.assert_not_called()
        self.load_key.assert_not_called()

    def test_explicit_api_provider_uses_its_secret_ref(self):
        self.yaml.write_text("routers:\n  render: {provider: openai, model: example, "
                             "secret_ref: test.env:TEST_RENDER_KEY}\n")
        os.environ["TEST_RENDER_KEY"] = "fixture"
        self.curated()
        self.render()
        self.assertEqual(self.api.call_args.kwargs["api_key"], "fixture")
        self.load_key.assert_not_called()

    def test_legacy_model_and_default_keep_the_original_api_path(self):
        for config, expected in [("chat: {provider: codex}", "gpt-6-luna"),
                                 ("render: {model: legacy}", "legacy")]:
            with self.subTest(config=config):
                self.yaml.write_text(f"routers:\n  {config}\n")
                self.curated()
                self.render()
                create = self.api.return_value.chat.completions.create
                self.assertEqual(create.call_args.kwargs["model"], expected)
        self.cli.assert_not_called()


if __name__ == "__main__":
    unittest.main()
