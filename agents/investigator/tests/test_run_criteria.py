import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "agents/investigator/tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import case_tools as ct  # noqa: E402
import investigate as inv  # noqa: E402
import run_criteria as rc  # noqa: E402
from test_investigate import Scripted, final, use  # noqa: E402

Q19 = rc.CASES[0]


def report(diag, seen=(("04-api-integration-faq.md", 1),), ok=True):
    return inv.Report(qid="Q19", ok=ok, diagnosis=diag, seen_chunks=set(seen))


def diag(**kw):
    d = {"class": "incomplete", "stage": "retrieval", "confidence": "high", "ruled_out": ["generation"],
         "evidence": [{"document": "04-api-integration-faq.md", "chunk_index": 1, "rank": None, "note": "n"}], "summary": "s"}
    d.update(kw)
    return d


class ScoreRunTests(unittest.TestCase):
    def test_a_good_run_passes_every_criterion(self):
        self.assertTrue(all(rc.score_run(report(diag()), Q19).values()))

    def test_wrong_stage(self):
        self.assertFalse(rc.score_run(report(diag(stage="generation")), Q19)["stage"])

    def test_wrong_class(self):
        self.assertFalse(rc.score_run(report(diag(**{"class": "correct"})), Q19)["stage"])

    def test_missing_required_citation(self):
        other = diag(evidence=[{"document": "05-plan-limits.md", "chunk_index": 0, "rank": 7, "note": "n"}])
        s = rc.score_run(report(other, seen={("05-plan-limits.md", 0)}), Q19)
        self.assertFalse(s["cites"])
        self.assertTrue(s["evidence"])

    def test_cited_chunk_no_tool_returned(self):
        s = rc.score_run(report(diag(), seen=()), Q19)
        self.assertFalse(s["evidence"])
        self.assertTrue(s["stage"])

    def test_empty_ruled_out_does_not_pass(self):
        self.assertFalse(rc.score_run(report(diag(ruled_out=[])), Q19)["ruled_out"])

    def test_a_failed_case_scores_false_everywhere(self):
        self.assertFalse(any(rc.score_run(inv.Report(qid="Q19", ok=False, reason="cap"), Q19).values()))

    def test_control_case_expects_no_problem_and_no_citation(self):
        control = rc.CASES[2]
        good = report(diag(**{"class": "correct", "stage": "none", "evidence": []}))
        self.assertTrue(all(rc.score_run(good, control).values()))
        invented = report(diag())  # claims a retrieval problem on a good answer
        self.assertFalse(rc.score_run(invented, control)["stage"])


class CriteriaTableTests(unittest.TestCase):
    def test_the_table_matches_d23(self):
        text = (ROOT / "docs/rag/decisions.md").read_text()
        d23 = text[text.index("## D23."):]
        self.assertIn("| Q19 (real failure) | Stage `retrieval`, class `incomplete`.", d23)
        self.assertIn("chunk 1 of `04-api-integration-faq.md`", d23)
        self.assertIn("| Q25 (real failure) | Stage `retrieval`, class `incomplete`.", d23)
        self.assertIn("plan-limits document appears at rank 6", d23)
        self.assertIn("| Q05 (control, passes) | Class `correct`.", d23)
        # The criteria as written in D23 on 2026-12-29. Changing any of these after the first run needs a new decision.
        self.assertEqual([(c.qid, c.cls, c.stage, c.must_cite) for c in rc.CASES], [
            ("Q19", "incomplete", "retrieval", (("04-api-integration-faq.md", 1),)),
            ("Q25", "incomplete", "retrieval", (("05-plan-limits.md", 0),)),
            ("Q05", "correct", "none", ()),
        ])
        self.assertEqual(rc.REPS, 3)
        self.assertEqual(inv.MAX_TOOL_CALLS, 8)

    def test_cost_estimate(self):
        self.assertAlmostEqual(rc.estimate_cost(1_000_000, 1_000_000), 6.6)


@unittest.skipUnless(rc.ANSWER_RUN.exists() and rc.RETRIEVAL_RUN.exists(), "result files not in this checkout")
class EndToEndWithAFakeModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = ct.CaseTools(ROOT / "scripts/rag/eval/eval-set.json",
                                 {"answer": rc.ANSWER_RUN, "retrieval": rc.RETRIEVAL_RUN}, [rc.CORPUS])

    def script_for(self, qid, d):
        return [use(("t1", "fact_ranks", {"qid": qid}), ("t2", "find_in_corpus", {"text": "The Free plan has no API access"})), final(d)]

    def test_script_stage_matches_what_we_know(self):
        self.assertEqual([rc.script_stage(self.tools, q) for q in ("Q19", "Q25", "Q05")], ["retrieval", "retrieval", "none"])

    def test_a_perfect_fake_model_passes_a_case_in_three_of_three(self):
        replies = []
        for _ in range(3):
            replies += self.script_for("Q19", diag())
        result = rc.run_criteria(self.tools, Scripted(*replies), reps=3, cases=(Q19,))
        self.assertEqual(result["per_case"]["Q19"]["passed"], 3)
        self.assertTrue(result["all_cases_pass"])
        self.assertEqual(result["input_tokens"], 3 * (10 + 20))

    def test_one_bad_run_out_of_three_fails_the_case(self):
        replies = self.script_for("Q19", diag()) * 2 + self.script_for("Q19", diag(stage="generation"))
        result = rc.run_criteria(self.tools, Scripted(*replies), reps=3, cases=(Q19,))
        self.assertEqual((result["per_case"]["Q19"]["passed"], result["per_case"]["Q19"]["stage_correct"]), (2, 2))
        self.assertFalse(result["all_cases_pass"])

    def test_three_failed_model_calls_in_a_row_abort_the_run(self):
        boom = RuntimeError("access denied")
        result = rc.run_criteria(self.tools, Scripted(boom, boom, boom, boom, boom), reps=3, cases=rc.CASES)
        self.assertIn("failed model calls", result["aborted"])
        self.assertEqual(len(result["runs"]), 3)
        self.assertFalse(result["all_cases_pass"])

    def test_the_cost_limit_aborts(self):
        big = final(diag(), usage=(5_000_000, 0))      # about $5.50 in one run
        replies = [big, big, big]
        result = rc.run_criteria(self.tools, Scripted(*replies), reps=3, cases=(Q19,), max_cost_usd=1.0)
        self.assertIn("cost", result["aborted"])
        self.assertEqual(len(result["runs"]), 1)

    def test_the_summary_says_when_the_criteria_are_not_met(self):
        result = rc.run_criteria(self.tools, Scripted(*(self.script_for("Q19", diag(stage="generation")) * 3)), reps=3, cases=(Q19,))
        text = "\n".join(rc.summary_lines(result))
        self.assertIn("criteria NOT met", text)
        self.assertIn("script says retrieval", text)

    def test_dry_run_calls_nothing(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rc.main(["--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("3 cases x 3 runs = 9 runs", buf.getvalue())

    def test_a_real_run_needs_a_profile(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(rc.main([]), 2)


if __name__ == "__main__":
    unittest.main()
