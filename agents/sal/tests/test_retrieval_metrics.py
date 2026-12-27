import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from load_results import Chunk, Response  # noqa: E402
import retrieval_metrics as rm  # noqa: E402


def chunk(text, doc="a.md", idx=0):
    return Chunk(key="k", document=doc, chunk_index=idx, distance=0.1, text=text)


class MatchingTests(unittest.TestCase):
    def test_ignores_case_and_whitespace(self):
        self.assertTrue(rm.fact_in_chunk("Wait 60  seconds", "please wait\n60 SECONDS and retry"))

    def test_no_fuzzy_matching(self):
        self.assertFalse(rm.fact_in_chunk("wait 60 seconds", "wait sixty seconds"))


class QuestionMetricsTests(unittest.TestCase):
    q = {"answer_facts": ["alpha", "beta"], "source_doc": "a.md"}

    def test_recall_counts_facts_found_in_first_k(self):
        resp = Response("Q1", 1, "r", "x", [chunk("alpha here"), chunk("zzz"), chunk("beta here")])
        m = rm.question_metrics(resp, self.q, k=2)
        self.assertEqual((m["found"], m["recall"], m["missing"]), (1, 0.5, ["beta"]))
        m3 = rm.question_metrics(resp, self.q, k=3)
        self.assertEqual((m3["recall"], m3["missing"]), (1.0, []))

    def test_precision_is_relevant_chunks_over_k(self):
        resp = Response("Q1", 1, "r", "x", [chunk("alpha beta"), chunk("zzz"), chunk("yyy")])
        self.assertAlmostEqual(rm.question_metrics(resp, self.q, 3)["precision"], 1 / 3)

    def test_document_hit_is_independent_of_facts(self):
        resp = Response("Q1", 1, "r", "x", [chunk("zzz", doc="a.md")])
        m = rm.question_metrics(resp, self.q, 3)
        self.assertTrue(m["doc_hit"])
        self.assertEqual(m["recall"], 0.0)

    def test_document_miss(self):
        resp = Response("Q1", 1, "r", "x", [chunk("alpha beta", doc="other.md")])
        self.assertFalse(rm.question_metrics(resp, self.q, 3)["doc_hit"])

    def test_compound_question_needs_every_listed_document(self):
        q = {"answer_facts": ["alpha"], "source_doc": ["a.md", "b.md"]}
        both = Response("Q1", 1, "r", "x", [chunk("alpha", doc="a.md"), chunk("z", doc="b.md")])
        only_a = Response("Q1", 1, "r", "x", [chunk("alpha", doc="a.md"), chunk("z", doc="a.md")])
        self.assertTrue(rm.question_metrics(both, q, 3)["doc_hit"])
        self.assertFalse(rm.question_metrics(only_a, q, 3)["doc_hit"])

    def test_fewer_chunks_than_k_is_reported(self):
        resp = Response("Q1", 1, "r", "x", [chunk("alpha")])
        self.assertEqual(rm.question_metrics(resp, self.q, 3)["k_used"], 1)


class EvaluateTests(unittest.TestCase):
    def test_questions_without_facts_are_left_out_and_errors_are_flagged(self):
        qs = {
            "Q1": {"answer_facts": ["alpha"], "source_doc": "a.md"},
            "Q2": {"answer_facts": [], "source_doc": None},
            "Q3": {"answer_facts": ["gamma"], "source_doc": "a.md"},
        }
        rs = [
            Response("Q1", 1, "r1", "x", [chunk("alpha")]),
            Response("Q2", 1, "r2", "x", [chunk("anything")]),
            Response("Q3", 1, None, "", [], error="boom"),
        ]
        res = rm.evaluate(rs, qs, 3)
        self.assertEqual([r["qid"] for r in res["rows"]], ["Q1"])
        self.assertEqual(res["excluded"], ["Q2"])
        self.assertEqual(res["unavailable"], ["Q3"])

    def test_summary_lists_right_document_wrong_passage(self):
        rows = [
            {"qid": "Q1", "recall": 1.0, "doc_hit": True},
            {"qid": "Q2", "recall": 0.5, "doc_hit": True},
            {"qid": "Q3", "recall": 0.0, "doc_hit": False},
        ]
        s = rm.summary(rows)
        self.assertEqual([r["qid"] for r in s["a_right_b_wrong"]], ["Q2"])
        self.assertEqual([r["qid"] for r in s["a_wrong"]], ["Q3"])
        self.assertAlmostEqual(s["mean_recall"], 0.5)


class DeterminismTests(unittest.TestCase):
    def test_flags_question_whose_top_k_changes_between_reps(self):
        rs = [
            Response("Q1", 1, "a", "x", [chunk("t", idx=0), chunk("t", idx=1)]),
            Response("Q1", 2, "b", "x", [chunk("t", idx=0), chunk("t", idx=2)]),
            Response("Q2", 1, "c", "x", [chunk("t", idx=0)]),
            Response("Q2", 2, "d", "x", [chunk("t", idx=0)]),
        ]
        self.assertEqual(rm.nondeterministic(rs, 2), ["Q1"])
        self.assertEqual(rm.nondeterministic(rs, 1), [])


if __name__ == "__main__":
    unittest.main()
