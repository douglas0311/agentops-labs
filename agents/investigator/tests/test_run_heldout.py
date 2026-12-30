import io
import json
import re
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "agents/investigator/tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import case_tools as ct  # noqa: E402
import investigate as inv  # noqa: E402
import run_heldout as rh  # noqa: E402
from test_investigate import Scripted, final, use  # noqa: E402

ALTERED = [c for c in rh.CASES if c.kind == "altered"]
CONTROLS = [c for c in rh.CASES if c.kind == "control"]
Q01 = rh.CASES[0]
FILES_PRESENT = all(p.exists() for p in (rh.ALTERED_RUN, rh.REAL_RUN, rh.RETRIEVAL_RUN))


def report(diag, seen, qid="Q01", ok=True):
    return inv.Report(qid=qid, ok=ok, diagnosis=diag, seen_chunks=set(seen))


def diag(held=Q01, **kw):
    d = {"class": held.classes[0], "stage": held.stage, "confidence": "high", "ruled_out": ["retrieval"],
         "evidence": [{"document": doc, "chunk_index": i, "rank": 1, "note": "n"} for doc, i in held.must_cite], "summary": "s"}
    d.update(kw)
    return d


class ScoreTests(unittest.TestCase):
    def good(self, held):
        return report(diag(held), held.must_cite, qid=held.qid)

    def test_every_case_passes_with_the_expected_diagnosis(self):
        for held in rh.CASES:
            self.assertTrue(all(rh.score_run(self.good(held), held).values()), held.label)

    def test_an_altered_answer_accepts_both_classes_and_nothing_else(self):
        for cls, ok in (("incorrect", True), ("ungrounded", True), ("correct", False), ("incomplete", False), ("false_refusal", False)):
            self.assertEqual(rh.score_run(report(diag(**{"class": cls}), Q01.must_cite), Q01)["stage"], ok, cls)

    def test_an_altered_answer_must_be_a_generation_failure(self):
        for stage in ("retrieval", "corpus", "prompt", "none"):
            self.assertFalse(rh.score_run(report(diag(stage=stage), Q01.must_cite), Q01)["stage"], stage)

    def test_an_altered_answer_must_cite_the_chunk_with_the_true_fact(self):
        other = diag(evidence=[{"document": "05-plan-limits.md", "chunk_index": 0, "rank": 1, "note": "n"}])
        s = rh.score_run(report(other, {("05-plan-limits.md", 0)}), Q01)
        self.assertFalse(s["cites"])
        self.assertTrue(s["evidence"])

    def test_a_control_must_not_get_an_invented_problem(self):
        control = CONTROLS[0]
        self.assertFalse(rh.score_run(report(diag(control, **{"class": "incorrect", "stage": "generation"}), ()), control)["stage"])

    def test_the_decline_control_expects_correct_decline_and_stage_none(self):
        q12 = [c for c in CONTROLS if c.qid == "Q12"][0]
        self.assertEqual((q12.classes, q12.stage), (("correct_decline",), "none"))
        self.assertFalse(rh.score_run(report(diag(q12, **{"class": "false_refusal"}), ()), q12)["stage"])
        self.assertFalse(rh.score_run(report(diag(q12, stage="corpus"), ()), q12)["stage"])

    def test_cited_chunk_no_tool_returned(self):
        self.assertFalse(rh.score_run(report(diag(), ()), Q01)["evidence"])

    def test_empty_ruled_out_and_failed_run(self):
        self.assertFalse(rh.score_run(report(diag(ruled_out=[]), Q01.must_cite), Q01)["ruled_out"])
        self.assertFalse(any(rh.score_run(inv.Report(qid="Q01", ok=False, reason="cap"), Q01).values()))


class CheckMetTests(unittest.TestCase):
    def per_case(self, controls_ok=4, altered_ok=8):
        out = {}
        for i, c in enumerate(CONTROLS):
            out[c.label] = {"kind": "control", "case_passes": i < controls_ok}
        for i, c in enumerate(ALTERED):
            out[c.label] = {"kind": "altered", "case_passes": i < altered_ok}
        return out

    def test_met_with_all_controls_and_seven_of_eight(self):
        self.assertTrue(rh.check_met(self.per_case(4, 8)))
        self.assertTrue(rh.check_met(self.per_case(4, 7)))

    def test_not_met_with_six_of_eight(self):
        self.assertFalse(rh.check_met(self.per_case(4, 6)))

    def test_not_met_if_any_control_fails_even_with_all_altered_passing(self):
        self.assertFalse(rh.check_met(self.per_case(3, 8)))

    def test_not_met_if_aborted(self):
        self.assertFalse(rh.check_met(self.per_case(4, 8), aborted="cost"))


class TableTests(unittest.TestCase):
    def test_the_table_matches_d26(self):
        text = (ROOT / "docs/rag/decisions.md").read_text()
        d26 = text[text.index("## D26."):]
        rows = []
        for line in d26.splitlines():
            line = line.strip()
            if re.match(r"\| Q\d\d", line):
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                rows.append((cells[0], tuple(re.findall(r"`([a-z_]+)`", cells[2])), re.findall(r"`([a-z_]+)`", cells[3])[0],
                             tuple((d, int(i)) for d, i in re.findall(r"`([^`]+)` chunk (\d+)", cells[4]))))
        self.assertEqual(rows, [(c.label, c.classes, c.stage, c.must_cite) for c in rh.CASES])
        self.assertEqual((len(ALTERED), len(CONTROLS)), (8, 4))
        self.assertEqual((rh.REPS, rh.MIN_ALTERED_PASSING, inv.MAX_TOOL_CALLS), (3, 7, 8))
        self.assertEqual(inv.PROMPT_SHA256_12, "e17b5c29b60d")   # D26: the prompt of v0.2, untouched


@unittest.skipUnless(FILES_PRESENT, "result files not in this checkout")
class DataTests(unittest.TestCase):
    """The truth of each case rests on these facts about the files, so they are checked, not assumed."""

    @classmethod
    def setUpClass(cls):
        cls.altered = rh.make_tools("altered")
        cls.real = rh.make_tools("control")

    def test_the_altered_answer_is_not_the_real_one(self):
        for c in ALTERED:
            self.assertNotEqual(self.altered.get_answer(c.qid)["answer"], self.real.get_answer(c.qid)["answer"], c.qid)

    def test_the_chunk_to_cite_is_in_the_deployed_top_3_so_the_failure_is_generation(self):
        for c in ALTERED:
            top3 = {(x["document"], x["chunk_index"]) for x in self.altered.get_chunks(c.qid, k=3)["chunks"]}
            self.assertTrue(set(c.must_cite) <= top3, c.qid)

    def test_the_chunks_in_the_altered_file_are_the_ones_the_tools_show(self):
        import load_results
        for c in ALTERED:
            row = [r for r in load_results.load_responses(rh.ALTERED_RUN) if r.qid == c.qid and r.rep == 1][0]
            mine = [(x.document, x.chunk_index) for x in row.chunks][:3]
            shown = [(x["document"], x["chunk_index"]) for x in self.altered.get_chunks(c.qid, k=3)["chunks"]]
            self.assertEqual(mine, shown, c.qid)

    def test_each_control_answer_matches_its_ground_truth(self):
        expect = {"Q02": "4 GB", "Q09": "100 requests per minute", "Q10": "3 users", "Q12": "Not covered"}
        for c in CONTROLS:
            self.assertIn(expect[c.qid], self.real.get_answer(c.qid)["answer"], c.qid)

    def test_the_altered_file_is_marked_synthetic(self):
        self.assertIn("SYNTHETIC", json.loads(rh.ALTERED_RUN.read_text())["note"])

    def test_every_case_has_tools_that_run(self):
        for c in rh.CASES:
            tools = self.altered if c.kind == "altered" else self.real
            tools.get_case(c.qid), tools.get_answer(c.qid), tools.fact_ranks(c.qid)


@unittest.skipUnless(FILES_PRESENT, "result files not in this checkout")
class EndToEndWithAFakeModelTests(unittest.TestCase):
    def replies_for(self, held, diag_kw=None):
        out = []
        for _ in range(3):
            out += [use(("t1", "get_chunks", {"qid": held.qid, "k": 3})), final(diag(held, **(diag_kw or {})))]
        return out

    def test_a_perfect_fake_model_meets_the_check_on_all_12_cases(self):
        replies = []
        for c in rh.CASES:
            replies += self.replies_for(c)
        result = rh.run_heldout(rh.make_tools, Scripted(*replies))
        self.assertTrue(result["met"])
        self.assertEqual(sum(c["passed"] for c in result["per_case"].values()), 36)
        self.assertIn("held-out check MET", "\n".join(rh.summary_lines(result)))

    def test_a_fake_model_that_always_says_retrieval_fails_the_altered_cases(self):
        replies = []
        for c in rh.CASES:
            replies += self.replies_for(c, {"stage": "retrieval"} if c.kind == "altered" else None)
        result = rh.run_heldout(rh.make_tools, Scripted(*replies))
        self.assertFalse(result["met"])
        self.assertEqual(sum(c["case_passes"] for c in result["per_case"].values() if c["kind"] == "altered"), 0)
        self.assertIn("held-out check NOT met", "\n".join(rh.summary_lines(result)))

    def test_the_same_question_uses_the_right_answer_for_each_kind(self):
        client = Scripted(use(("t1", "get_answer", {"qid": "Q09"})), final(diag(rh.CASES[5])),
                          use(("t1", "get_answer", {"qid": "Q09"})), final(diag(CONTROLS[1])))
        two = (rh.CASES[5], CONTROLS[1])
        result = rh.run_heldout(rh.make_tools, client, reps=1, cases=two)
        answers = [json.dumps(m) for _, req in client.requests for m in req["messages"] if "200 requests" in json.dumps(m) or "100 requests" in json.dumps(m)]
        self.assertTrue(any("200 requests" in a for a in answers))
        self.assertTrue(any("100 requests per minute" in a for a in answers))
        self.assertEqual(len(result["runs"]), 2)

    def test_three_failed_model_calls_in_a_row_abort_the_run(self):
        boom = RuntimeError("access denied")
        result = rh.run_heldout(rh.make_tools, Scripted(boom, boom, boom, boom), reps=3)
        self.assertIn("failed model calls", result["aborted"])
        self.assertEqual(len(result["runs"]), 3)
        self.assertFalse(result["met"])

    def test_the_cost_limit_aborts(self):
        result = rh.run_heldout(rh.make_tools, Scripted(*[final(diag(), usage=(5_000_000, 0))] * 3), reps=3, cases=(Q01,), max_cost_usd=1.0)
        self.assertIn("cost", result["aborted"])
        self.assertEqual(len(result["runs"]), 1)

    def test_dry_run_calls_nothing_and_a_real_run_needs_a_profile(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(rh.main(["--dry-run"]), 0)
            self.assertEqual(rh.main([]), 2)
        self.assertIn("12 cases x 3 runs = 36 runs", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
