import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "agents/investigator/tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import case_tools as ct  # noqa: E402
import investigate as inv  # noqa: E402
from test_case_tools import Base  # noqa: E402  (same small fixtures)

GOOD = {"class": "incomplete", "stage": "retrieval", "confidence": "high", "ruled_out": ["generation"],
        "evidence": [{"document": "plans.md", "chunk_index": 1, "rank": 4, "note": "fact is here"}], "summary": "s"}


def use(*calls, usage=(10, 5)):
    """A model reply that asks for tools. calls: (id, name, input)."""
    return {"output": {"message": {"role": "assistant", "content": [
        {"toolUse": {"toolUseId": i, "name": n, "input": a}} for i, n, a in calls]}},
        "stopReason": "tool_use", "usage": {"inputTokens": usage[0], "outputTokens": usage[1]}}


def final(obj, usage=(20, 30)):
    text = obj if isinstance(obj, str) else "Here is the result.\n" + json.dumps(obj)
    return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}},
            "stopReason": "end_turn", "usage": {"inputTokens": usage[0], "outputTokens": usage[1]}}


class Scripted:
    """A fake Bedrock: returns the scripted replies in order and keeps every request it received."""
    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, model_id, request):
        self.requests.append((model_id, json.loads(json.dumps(request))))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class LoopTests(Base):
    def run_case(self, *replies, **kw):
        client = Scripted(*replies)
        return inv.investigate("Q1", self.tools(), client, **kw), client

    def test_one_tool_then_a_diagnosis(self):
        r, client = self.run_case(use(("t1", "fact_ranks", {"qid": "Q1"})), final(GOOD))
        self.assertTrue(r.ok)
        self.assertEqual((r.tool_calls, r.diagnosis["stage"]), (1, "retrieval"))
        self.assertEqual((r.input_tokens, r.output_tokens), (30, 35))     # summed over both calls
        self.assertEqual(r.steps[0]["tool"], "fact_ranks")
        self.assertEqual(len(client.requests), 2)

    def test_the_tool_result_goes_back_with_the_same_id(self):
        _, client = self.run_case(use(("abc", "get_case", {"qid": "Q1"})), final(GOOD))
        last = client.requests[1][1]["messages"][-1]
        block = last["content"][0]["toolResult"]
        self.assertEqual((last["role"], block["toolUseId"], block["status"]), ("user", "abc", "success"))
        self.assertEqual(block["content"][0]["json"]["id"], "Q1")

    def test_every_request_is_deterministic_and_carries_the_tools(self):
        _, client = self.run_case(use(("t1", "get_case", {"qid": "Q1"})), final(GOOD))
        for _, req in client.requests:
            self.assertEqual(req["inferenceConfig"]["temperature"], 0)
            self.assertEqual(len(req["toolConfig"]["tools"]), 6)
            self.assertIn("read-only", req["system"][0]["text"])

    def test_a_tool_error_is_returned_to_the_model_and_the_loop_goes_on(self):
        r, client = self.run_case(use(("t1", "get_case", {"qid": "Q99"})), final(GOOD))
        self.assertTrue(r.ok)
        block = client.requests[1][1]["messages"][-1]["content"][0]["toolResult"]
        self.assertEqual(block["status"], "error")
        self.assertIn("unknown question", block["content"][0]["json"]["error"])
        self.assertIn("error", r.steps[0])

    def test_the_model_cannot_call_anything_outside_the_list(self):
        r, client = self.run_case(use(("t1", "os.system", {"cmd": "ls"})), final(GOOD))
        block = client.requests[1][1]["messages"][-1]["content"][0]["toolResult"]
        self.assertEqual(block["status"], "error")
        self.assertTrue(r.ok)

    def test_several_tool_uses_in_one_reply(self):
        r, client = self.run_case(use(("a", "get_case", {"qid": "Q1"}), ("b", "get_answer", {"qid": "Q1"})), final(GOOD))
        self.assertEqual(r.tool_calls, 2)
        results = client.requests[1][1]["messages"][-1]["content"]
        self.assertEqual([x["toolResult"]["toolUseId"] for x in results], ["a", "b"])

    def test_cap_stops_the_case_without_a_diagnosis(self):
        replies = [use((f"t{i}", "get_case", {"qid": "Q1"})) for i in range(10)]
        r, client = self.run_case(*replies, max_tool_calls=3)
        self.assertFalse(r.ok)
        self.assertEqual(r.tool_calls, 3)
        self.assertIn("cap", r.reason)
        self.assertIsNone(r.diagnosis)

    def test_a_model_failure_is_a_failed_case_not_a_guess(self):
        r, _ = self.run_case(RuntimeError("throttled"))
        self.assertFalse(r.ok)
        self.assertIn("throttled", r.reason)

    def test_a_reply_that_is_not_a_valid_diagnosis_fails_the_case(self):
        for bad in ("I think it is retrieval.", {**GOOD, "class": "weird"}, {**GOOD, "stage": "magic"},
                    {**GOOD, "confidence": "certain"}, {k: v for k, v in GOOD.items() if k != "ruled_out"}):
            with self.subTest(bad=bad):
                r, _ = self.run_case(final(bad))
                self.assertFalse(r.ok)
                self.assertIn("bad final reply", r.reason)

    def test_the_prompt_hash_is_recorded(self):
        r, _ = self.run_case(final(GOOD))
        self.assertEqual(r.prompt_sha256_12, inv.PROMPT_SHA256_12)
        self.assertEqual(len(r.prompt_sha256_12), 12)


class EvidenceTests(Base):
    def test_cited_chunk_that_a_tool_returned_passes(self):
        client = Scripted(use(("t1", "fact_ranks", {"qid": "Q1"})), final(GOOD))
        r = inv.investigate("Q1", self.tools(), client)
        self.assertEqual(inv.verify_evidence(r), [])          # fact_ranks showed plans.md#1

    def test_cited_chunk_that_no_tool_returned_is_flagged(self):
        invented = {**GOOD, "evidence": [{"document": "04-ghost.md", "chunk_index": 7, "rank": 1, "note": "made up"}]}
        r = inv.investigate("Q1", self.tools(), Scripted(use(("t1", "fact_ranks", {"qid": "Q1"})), final(invented)))
        problems = inv.verify_evidence(r)
        self.assertEqual(len(problems), 1)
        self.assertIn("04-ghost.md#7", problems[0])

    def test_chunks_from_the_corpus_search_count_as_seen(self):
        found = {**GOOD, "evidence": [{"document": "plans.md", "chunk_index": 1, "rank": None, "note": "in corpus"}]}
        r = inv.investigate("Q1", self.tools(), Scripted(use(("t1", "find_in_corpus", {"text": "the free plan has no api access"})), final(found)))
        self.assertEqual(inv.verify_evidence(r), [])

    def test_chunks_located_by_fact_ranks_count_as_seen(self):
        located = {**GOOD, "evidence": [{"document": "plans.md", "chunk_index": 1, "rank": None, "note": "where the fact lives"}]}
        r = inv.investigate("Q3", self.tools(), Scripted(use(("t1", "fact_ranks", {"qid": "Q3"})), final(located)))
        self.assertEqual(inv.verify_evidence(r), [])

    def test_no_diagnosis_means_a_problem(self):
        r = inv.Report(qid="Q1", ok=False)
        self.assertEqual(inv.verify_evidence(r), ["no diagnosis"])


class GuardsAndCliTests(unittest.TestCase):
    def test_identity_guard(self):
        self.assertTrue(inv.identity_matches("arn:aws:iam::123456789012:user/investigator"))
        self.assertFalse(inv.identity_matches("arn:aws:iam::123456789012:user/sal-judge"))
        self.assertFalse(inv.identity_matches("arn:aws:iam::123456789012:user/admin-investigator"))
        self.assertFalse(inv.identity_matches("arn:aws:iam::123456789012:user/investigator-admin"))

    def test_the_fact_ranks_description_tells_the_model_about_in_corpus(self):
        spec = next(t["toolSpec"] for t in inv.TOOL_SPECS if t["toolSpec"]["name"] == "fact_ranks")
        self.assertIn("in_corpus", spec["description"])

    def test_tool_specs_match_the_tools(self):
        self.assertEqual([t["toolSpec"]["name"] for t in inv.TOOL_SPECS], list(ct.CaseTools.TOOL_NAMES))

    def test_the_prompt_does_not_leak_the_expected_diagnoses(self):
        for word in ("Q19", "Q25", "Q05", "04-api", "05-plan"):
            self.assertNotIn(word, inv.SYSTEM)

    def test_system_asks_to_locate_every_missing_fact(self):
        # D25, attempt 1 (v0.2): the rule must stay in the prompt
        flat = " ".join(inv.SYSTEM.split())
        self.assertIn("For every needed fact that was not among the deployed chunks, say where it is", flat)
        self.assertIn("One fact found at a low rank does not explain the others", flat)

    def test_dry_run_prints_the_setup_and_calls_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "e.json").write_text("[]")
            Path(d, "r.json").write_text('{"responses": []}')
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = inv.main(["Q1", "--eval-set", f"{d}/e.json", "--run", f"answer={d}/r.json",
                                 "--run", f"retrieval={d}/r.json", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(buf.getvalue())["max_tool_calls"], 8)

    def test_a_real_run_without_a_profile_stops(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "e.json").write_text("[]")
            Path(d, "r.json").write_text('{"responses": []}')
            with redirect_stdout(io.StringIO()):
                code = inv.main(["Q1", "--eval-set", f"{d}/e.json", "--run", f"answer={d}/r.json", "--run", f"retrieval={d}/r.json"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
