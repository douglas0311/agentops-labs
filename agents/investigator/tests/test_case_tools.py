import json
import re
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "agents/investigator/tools"))
import case_tools as ct  # noqa: E402

RESULTS = ROOT / "scripts/rag/eval/results"
ANSWER_RUN = RESULTS / "baseline-20261225T193816Z.json"     # top_k 3, the deployed value
RETRIEVAL_RUN = RESULTS / "baseline-20261225T222411Z.json"  # top_k 7
CORPUS_V1 = ROOT / "scripts/rag/eval/corpus/v1"


@dataclass
class FakeChunk:
    text: str
    heading: str = ""


def fake_chunker(text, title):
    """One chunk per non-empty line, so tests know the chunk numbers."""
    return [FakeChunk(line, heading=f"{title}:{i}") for i, line in enumerate(l for l in text.splitlines() if l.strip())]


def retrieved(doc, idx, text, distance=0.1):
    return {"key": f"{doc}#{idx}", "distance": distance,
            "metadata": {"document_name": doc, "chunk_index": idx, "chunk_text": text}}


def response(qid, answer, chunks, rep=1, error=None):
    return {"id": qid, "rep": rep, "request_id": f"req-{qid}-{rep}", "answer": answer, "retrieved": chunks, "error": error}


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        eval_set = [
            {"id": "Q1", "question": "What is the limit?", "expected_behavior": "answer", "ground_truth": "100 per minute",
             "answer_facts": ["100 requests per minute", "upgrade to Pro"], "source_doc": "plans.md",
             "answer_in_docs": True, "corpus": "v1", "trap": "SECRET HINT about the diagnosis"},
            {"id": "Q3", "question": "Free plan API?", "expected_behavior": "answer", "ground_truth": "no API",
             "answer_facts": ["The Free plan has no API access", "tiny"], "source_doc": "plans.md", "corpus": "v1"},
            {"id": "Q2", "question": "Unrelated?", "expected_behavior": "decline", "ground_truth": "n/a",
             "answer_in_docs": False, "corpus": "v1"},
        ]
        (d / "eval.json").write_text(json.dumps(eval_set))
        answer = {"responses": [
            response("Q1", "Short answer", [retrieved("plans.md", 0, "intro"), retrieved("faq.md", 2, "other"),
                                            retrieved("faq.md", 3, "more")]),
            response("Q1", "Second rep answer", [retrieved("x.md", 9, "different")], rep=2),
            response("Q2", "", [], error="timeout"),
            response("Q3", "Answer 3", [retrieved("faq.md", 0, "nothing useful")]),
        ]}
        wide = {"responses": [response("Q3", "Answer 3", [retrieved("faq.md", 0, "nothing useful")]),
                              response("Q1", "Long answer", [
            retrieved("plans.md", 0, "intro"), retrieved("faq.md", 2, "other"), retrieved("faq.md", 3, "more"),
            retrieved("plans.md", 1, "Pro gets 100  requests per minute\nso Upgrade   to Pro"),
        ])]}
        (d / "answer.json").write_text(json.dumps(answer))
        (d / "wide.json").write_text(json.dumps(wide))
        (d / "corpus").mkdir()
        (d / "corpus" / "plans.md").write_text("line zero\nThe Free plan has no API access\n")
        (d / "corpus" / "faq.md").write_text("only line about webhooks\n")
        cls.dir = d

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def tools(self):
        return ct.CaseTools(self.dir / "eval.json", {"answer": self.dir / "answer.json", "retrieval": self.dir / "wide.json"},
                            [self.dir / "corpus"], chunker=fake_chunker)


class GetCaseAndAnswerTests(Base):
    def test_case_hides_the_trap_field(self):
        case = self.tools().get_case("Q1")
        self.assertNotIn("trap", case)
        self.assertEqual(case["answer_facts"], ["100 requests per minute", "upgrade to Pro"])

    def test_unknown_question(self):
        with self.assertRaises(ct.ToolError):
            self.tools().get_case("Q99")

    def test_answer_uses_the_answer_run_and_first_repetition(self):
        a = self.tools().get_answer("Q1")
        self.assertEqual((a["run"], a["answer"], a["request_id"]), ("answer", "Short answer", "req-Q1-1"))

    def test_answer_from_another_run(self):
        self.assertEqual(self.tools().get_answer("Q1", run="retrieval")["answer"], "Long answer")

    def test_errors_are_reported_not_hidden(self):
        a = self.tools().get_answer("Q2")
        self.assertEqual(a["error"], "timeout")

    def test_unknown_run_label_lists_the_valid_ones(self):
        with self.assertRaises(ct.ToolError) as cm:
            self.tools().get_answer("Q1", run="/etc/passwd")
        self.assertIn("answer", str(cm.exception))

    def test_run_without_the_question(self):
        with self.assertRaises(ct.ToolError):
            self.tools().get_answer("Q2", run="retrieval")


class ChunksAndRanksTests(Base):
    def test_ranks_start_at_one_and_flag_the_deployed_top_k(self):
        c = self.tools().get_chunks("Q1")
        self.assertEqual([x["rank"] for x in c["chunks"]], [1, 2, 3, 4])
        self.assertEqual([x["in_deployed_top_k"] for x in c["chunks"]], [True, True, True, False])
        self.assertEqual(c["deployed_top_k"], 3)

    def test_k_limits_the_chunks(self):
        self.assertEqual(self.tools().get_chunks("Q1", k=2)["count"], 2)

    def test_fact_ranks_match_like_the_metrics_do(self):
        r = self.tools().fact_ranks("Q1")["facts"]
        self.assertEqual([f["first_rank"] for f in r], [4, 4])          # case and whitespace are ignored
        self.assertEqual([f["in_deployed_top_k"] for f in r], [False, False])
        self.assertEqual(r[0]["chunk"], {"document": "plans.md", "chunk_index": 1})

    def test_fact_ranks_on_the_answer_run_says_not_found(self):
        r = self.tools().fact_ranks("Q1", run="answer")["facts"]
        self.assertEqual([f["first_rank"] for f in r], [None, None])
        self.assertIsNone(r[0]["chunk"])

    def test_question_without_facts(self):
        d = self.dir
        t = ct.CaseTools(d / "eval.json", {"answer": d / "answer.json", "retrieval": d / "answer.json"}, [], chunker=fake_chunker)
        self.assertEqual(t.fact_ranks("Q1", run="answer")["retrieved"], 3)


class FactLocationTests(Base):
    """v0.1 (D24): a fact no retrieved chunk contains comes with the place where it lives in the corpus."""

    def facts(self, qid, run=None):
        return {f["fact"]: f for f in self.tools().fact_ranks(qid, run=run)["facts"]}

    def test_a_fact_that_was_not_retrieved_shows_where_it_lives(self):
        f = self.facts("Q3")["The Free plan has no API access"]
        self.assertIsNone(f["first_rank"])
        self.assertEqual(f["in_corpus"], [{"document": "plans.md", "chunk_index": 1, "heading": "plans:1"}])

    def test_a_fact_in_no_document_gives_an_empty_list(self):
        f = self.facts("Q1", run="answer")["100 requests per minute"]
        self.assertEqual(f["in_corpus"], [])

    def test_a_retrieved_fact_is_not_searched(self):
        f = self.facts("Q1")["100 requests per minute"]
        self.assertEqual(f["first_rank"], 4)
        self.assertIsNone(f["in_corpus"])

    def test_a_fact_too_short_to_search_is_not_searched(self):
        self.assertIsNone(self.facts("Q3")["tiny"]["in_corpus"])


class CompareRunsTests(Base):
    def test_same_top_chunks_but_different_answer(self):
        c = self.tools().compare_runs("Q1", "answer", "retrieval")
        self.assertTrue(c["same_top_chunks"])
        self.assertFalse(c["same_answer"])
        self.assertEqual(c["b"]["chunks"][3], "plans.md#1")

    def test_unknown_run(self):
        with self.assertRaises(ct.ToolError):
            self.tools().compare_runs("Q1", "answer", "nope")


class FindInCorpusTests(Base):
    def test_finds_document_and_chunk(self):
        m = self.tools().find_in_corpus("the free plan has NO API access")
        self.assertEqual(m["matches"], [{"document": "plans.md", "chunk_index": 1, "heading": "plans:1"}])
        self.assertEqual(m["documents_searched"], 2)

    def test_no_match_is_an_empty_list(self):
        self.assertEqual(self.tools().find_in_corpus("this sentence is nowhere")["matches"], [])

    def test_too_short_text_is_refused(self):
        with self.assertRaises(ct.ToolError):
            self.tools().find_in_corpus("api")

    def test_real_chunker_is_used_by_default(self):
        (self.dir / "real").mkdir(exist_ok=True)
        (self.dir / "real" / "doc.md").write_text("# My Doc\n\n## First part\n\nalpha beta gamma\n\n## Second part\n\ndelta epsilon zeta\n")
        d = self.dir
        t = ct.CaseTools(d / "eval.json", {"answer": d / "answer.json", "retrieval": d / "wide.json"}, [d / "real"])
        m = t.find_in_corpus("delta epsilon")["matches"]
        self.assertEqual([x["heading"] for x in m], ["Second part"])


class DispatchTests(Base):
    def test_call_runs_a_known_tool(self):
        self.assertEqual(self.tools().call("get_case", qid="Q1")["id"], "Q1")

    def test_call_refuses_anything_that_is_not_a_tool(self):
        for name in ("__init__", "_load_corpus", "questions", "os.system"):
            with self.assertRaises(ct.ToolError):
                self.tools().call(name)

    def test_bad_arguments_become_a_tool_error(self):
        with self.assertRaises(ct.ToolError):
            self.tools().call("get_case", qid="Q1", path="/etc/passwd")

    def test_run_must_be_registered_at_construction(self):
        d = self.dir
        with self.assertRaises(ValueError):
            ct.CaseTools(d / "eval.json", {"answer": d / "answer.json"}, [])


class ConsistencyTests(unittest.TestCase):
    def test_chunk_size_matches_the_ingestor(self):
        tf = (ROOT / "modules/knowledge_base_lambda/main.tf").read_text()
        value = int(re.search(r'MD_MAX_CHARS\s*=\s*"(\d+)"', tf).group(1))
        self.assertEqual(ct.MD_MAX_CHARS, value)


@unittest.skipUnless(ANSWER_RUN.exists() and RETRIEVAL_RUN.exists(), "result files not in this checkout")
class RealDataTests(unittest.TestCase):
    """Known facts from D20, checked through the tools. These are tests of the tools, not the agent's criteria."""

    @classmethod
    def setUpClass(cls):
        cls.t = ct.CaseTools(ROOT / "scripts/rag/eval/eval-set.json", {"answer": ANSWER_RUN, "retrieval": RETRIEVAL_RUN}, [CORPUS_V1])

    def ranks(self, qid):
        return {f["fact"]: f for f in self.t.fact_ranks(qid)["facts"]}

    def test_q19_misses_a_fact_and_finds_it_in_the_corpus(self):
        r = self.ranks("Q19")
        self.assertIsNone(r["The Free plan has no API access"]["first_rank"])
        self.assertEqual(r["API access | No"]["first_rank"], 7)
        self.assertEqual(r["Wait 60 seconds and retry"]["first_rank"], 1)
        m = self.t.find_in_corpus("The Free plan has no API access")["matches"]
        self.assertEqual([(x["document"], x["chunk_index"]) for x in m], [("04-api-integration-faq.md", 1)])

    def test_q19_retrieved_chunk_6_of_the_same_document(self):
        ids = [(c["document"], c["chunk_index"]) for c in self.t.get_chunks("Q19", k=3)["chunks"]]
        self.assertIn(("04-api-integration-faq.md", 6), ids)

    def test_q19_missing_fact_comes_with_its_corpus_location(self):
        f = self.ranks("Q19")["The Free plan has no API access"]
        self.assertEqual([(m["document"], m["chunk_index"]) for m in f["in_corpus"]], [("04-api-integration-faq.md", 1)])
        self.assertIsNone(self.ranks("Q19")["Wait 60 seconds and retry"]["in_corpus"])

    def test_q25_plan_limits_document_is_at_rank_6(self):
        r = self.ranks("Q25")
        self.assertEqual(r["Webhooks | No | Yes | Yes"]["first_rank"], 6)
        self.assertFalse(r["Webhooks | No | Yes | Yes"]["in_deployed_top_k"])
        self.assertTrue(r["register a webhook URL"]["in_deployed_top_k"])

    def test_q25_answers_differ_between_top_3_and_top_7_runs(self):
        c = self.t.compare_runs("Q25", "answer", "retrieval")
        self.assertTrue(c["same_top_chunks"])
        self.assertFalse(c["same_answer"])

    def test_q05_control_finds_every_fact_in_the_deployed_top_k(self):
        self.assertTrue(all(f["in_deployed_top_k"] for f in self.t.fact_ranks("Q05")["facts"]))

    def test_every_scored_question_has_the_same_first_chunks_in_both_runs(self):
        for qid, q in self.t.questions.items():
            if q.get("corpus") != "v1" or not q.get("answer_facts"):
                continue
            with self.subTest(qid=qid):
                self.assertTrue(self.t.compare_runs(qid, "answer", "retrieval")["same_top_chunks"])


if __name__ == "__main__":
    unittest.main()
