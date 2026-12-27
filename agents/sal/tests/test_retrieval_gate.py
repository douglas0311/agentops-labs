import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from load_results import Chunk, Response  # noqa: E402
import retrieval_gate as g  # noqa: E402

QS = {"Q1": {"answer_facts": ["alpha", "beta"], "source_doc": "a.md"}, "Q2": {"answer_facts": ["gamma"], "source_doc": "b.md"}}


def chunk(text, doc="a.md", idx=0):
    return Chunk(key="k", document=doc, chunk_index=idx, distance=0.1, text=text)


def run(q1_texts, q2_texts, reps=1):
    out = []
    for rep in range(1, reps + 1):
        out.append(Response("Q1", rep, "r", "x", [chunk(t, "a.md", i) for i, t in enumerate(q1_texts)]))
        out.append(Response("Q2", rep, "r", "x", [chunk(t, "b.md", i) for i, t in enumerate(q2_texts)]))
    return out


GOOD = run(["alpha beta", "z", "z"], ["gamma", "z", "z"])
BASE = g.build_baseline(GOOD, QS, 3, "v1", "good.json")


class GateTests(unittest.TestCase):
    def test_same_run_passes(self):
        r = g.check(BASE, GOOD, QS, "v1")
        self.assertEqual(r["problems"], [])

    def test_a_lost_fact_is_a_regression_without_tolerance(self):
        worse = run(["alpha", "z", "z"], ["gamma", "z", "z"])
        r = g.check(BASE, worse, QS, "v1")
        self.assertEqual(len(r["problems"]), 1)
        self.assertIn("Q1: recall@3 fell from 2/2 to 1/2", r["problems"][0])

    def test_improvement_passes_and_is_reported(self):
        weak = run(["alpha", "z", "z"], ["gamma", "z", "z"])
        base = g.build_baseline(weak, QS, 3, "v1", "weak.json")
        r = g.check(base, GOOD, QS, "v1")
        self.assertEqual(r["problems"], [])
        self.assertEqual(len(r["improvements"]), 1)

    def test_changed_labels_stop_the_gate(self):
        changed = {**QS, "Q1": {"answer_facts": ["alpha"], "source_doc": "a.md"}}
        r = g.check(BASE, GOOD, changed, "v1")
        self.assertTrue(any("answer_facts changed" in p for p in r["problems"]))

    def test_missing_question_and_wrong_corpus_fail(self):
        only_q1 = [x for x in GOOD if x.qid == "Q1"]
        self.assertTrue(any("Q2: no usable response" in p for p in g.check(BASE, only_q1, QS, "v1")["problems"]))
        self.assertTrue(any("corpus" in p for p in g.check(BASE, GOOD, QS, "v2")["problems"]))

    def test_nondeterministic_top_k_fails(self):
        a = run(["alpha beta", "z", "z"], ["gamma", "z", "z"])
        b = [Response("Q1", 2, "r", "x", [chunk("alpha beta", "a.md", 9), chunk("z"), chunk("z")])]
        r = g.check(BASE, a + b, QS, "v1")
        self.assertTrue(any("changes between repetitions" in p for p in r["problems"]))

    def test_too_few_chunks_fails(self):
        r = g.check(BASE, run(["alpha beta"], ["gamma"]), QS, "v1")
        self.assertTrue(any("only 1 chunks" in p for p in r["problems"]))

    def test_document_loss_is_only_a_warning(self):
        moved = [Response("Q1", 1, "r", "x", [Chunk("k", "other.md", i, 0.1, "alpha beta" if i == 0 else "z") for i in range(3)]),
                 *[x for x in GOOD if x.qid == "Q2"]]
        r = g.check(BASE, moved, QS, "v1")
        self.assertEqual(r["problems"], [])
        self.assertEqual(len(r["warnings"]), 1)


class CliTests(unittest.TestCase):
    def test_baseline_is_not_overwritten_without_force(self):
        with tempfile.TemporaryDirectory() as d:
            results = Path(d, "res.json")
            results.write_text(json.dumps({"corpus": "v1", "responses": [
                {"id": "Q1", "rep": 1, "request_id": "r", "answer": "x", "error": None,
                 "retrieved": [{"rank": i + 1, "distance": 0.1, "metadata": {"document_name": "a.md", "chunk_index": i, "chunk_text": "alpha beta" if i == 0 else "z"}} for i in range(3)]}]}))
            evalset = Path(d, "ev.json")
            evalset.write_text(json.dumps([QS["Q1"] | {"id": "Q1"}]))
            out = Path(d, "base.json")
            args = ["make-baseline", str(results), "--out", str(out), "--eval-set", str(evalset)]
            self.assertEqual(g.main(args), 0)
            self.assertEqual(g.main(args), 2)
            self.assertEqual(g.main(args + ["--force"]), 0)
            self.assertEqual(g.main(["check", str(results), "--baseline", str(out), "--eval-set", str(evalset)]), 0)


if __name__ == "__main__":
    unittest.main()
