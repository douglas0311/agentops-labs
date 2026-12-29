"""Run the three cases of D23 (3 runs each) and score them against the criteria written before the first run.

The table below is a copy of the one in docs/rag/decisions.md, D23; a test keeps the two in sync. Do not change it
after seeing results: a change after the fact is a new decision with its own entry.

Scoring, per run (all must hold for the run to pass):
  stage     the diagnosis has the expected class and stage                      (D23 criterion 1)
  cites     it cites the chunk(s) the case requires                              (what the agent must find)
  evidence  every chunk it cites was returned by a tool                          (criterion 2, checked by code)
  calls     it finished within the cap of tool calls                             (criterion 3)
  ruled_out confidence is set and `ruled_out` is not empty                       (criterion 5; "lists" read as non-empty)
A case passes only if all its runs pass (3 of 3). Criterion 4 (read-only) holds by construction: see case_tools.py.

Not part of the pass/fail, reported for the later "agent or script?" question: tokens, seconds, an estimated cost, and the
stage a plain script (fact_ranks) would give for the same case.

    AWS_PROFILE not needed: pass --profile investigator.   --dry-run prints the plan and calls nothing.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from case_tools import ROOT, CaseTools  # noqa: E402
import investigate as inv  # noqa: E402

RESULTS = ROOT / "scripts/rag/eval/results"
ANSWER_RUN = RESULTS / "baseline-20261225T193816Z.json"      # top_k 3, the deployed value
RETRIEVAL_RUN = RESULTS / "baseline-20261225T222411Z.json"   # top_k 7
CORPUS = ROOT / "scripts/rag/eval/corpus/v1"
REPS = 3
PRICE_PER_M = (1.10, 5.50)  # USD per million input / output tokens for Haiku 4.5, as in agents/sal/tools/run_llm_judge.py
ABORT_AFTER_FAILED_CALLS = 3


@dataclass(frozen=True)
class Expected:
    qid: str
    cls: str
    stage: str
    must_cite: tuple  # ((document, chunk_index), ...)


CASES = (
    Expected("Q19", "incomplete", "retrieval", (("04-api-integration-faq.md", 1),)),
    Expected("Q25", "incomplete", "retrieval", (("05-plan-limits.md", 0),)),
    Expected("Q05", "correct", "none", ()),
)


def score_run(report: inv.Report, expected: Expected) -> dict:
    d = report.diagnosis or {}
    cited = {(e.get("document"), e.get("chunk_index")) for e in d.get("evidence", [])}
    return {
        "stage": report.ok and d.get("class") == expected.cls and d.get("stage") == expected.stage,
        "cites": report.ok and all(c in cited for c in expected.must_cite),
        "evidence": report.ok and not inv.verify_evidence(report),
        "calls": report.ok,  # a case that hit the cap has no diagnosis (ok is False)
        "ruled_out": report.ok and d.get("confidence") in ("high", "medium", "low") and len(d.get("ruled_out", [])) > 0,
    }


def script_stage(tools: CaseTools, qid: str) -> str:
    """What a plain script says for the same case: a needed fact outside the deployed top_k is a retrieval gap."""
    facts = tools.fact_ranks(qid)["facts"]
    return "retrieval" if any(not f["in_deployed_top_k"] for f in facts) else "none"


def estimate_cost(input_tokens: int, output_tokens: int) -> float:
    return input_tokens / 1e6 * PRICE_PER_M[0] + output_tokens / 1e6 * PRICE_PER_M[1]


def run_criteria(tools: CaseTools, client, model_id: str = inv.HAIKU, reps: int = REPS, cases=CASES,
                 max_cost_usd: float = 1.0, clock=time.monotonic) -> dict:
    runs, cost, failed_in_a_row, aborted = [], 0.0, 0, None
    for exp in cases:
        for rep in range(1, reps + 1):
            t0 = clock()
            report = inv.investigate(exp.qid, tools, client, model_id)
            seconds = clock() - t0
            cost += estimate_cost(report.input_tokens, report.output_tokens)
            scores = score_run(report, exp)
            runs.append({"qid": exp.qid, "rep": rep, "passed": all(scores.values()), "scores": scores,
                         "seconds": round(seconds, 2), "report": report.as_dict()})
            failed_in_a_row = failed_in_a_row + 1 if report.reason.startswith("call failed") else 0
            if failed_in_a_row >= ABORT_AFTER_FAILED_CALLS:
                aborted = f"{failed_in_a_row} failed model calls in a row"
            elif cost > max_cost_usd:
                aborted = f"estimated cost passed the limit of ${max_cost_usd:.2f}"
            if aborted:
                break
        if aborted:
            break
    per_case = {}
    for exp in cases:
        mine = [r for r in runs if r["qid"] == exp.qid]
        per_case[exp.qid] = {
            "runs": len(mine), "passed": sum(r["passed"] for r in mine),
            "stage_correct": sum(r["scores"]["stage"] for r in mine),
            "case_passes": len(mine) == reps and all(r["passed"] for r in mine),
            "script_stage": script_stage(tools, exp.qid),
            "agent_stages": [(r["report"]["diagnosis"] or {}).get("stage") for r in mine],
        }
    return {
        "model_id": model_id, "prompt_sha256_12": inv.PROMPT_SHA256_12, "reps": reps, "aborted": aborted,
        "all_cases_pass": aborted is None and all(c["case_passes"] for c in per_case.values()),
        "per_case": per_case, "estimated_cost_usd": round(cost, 4),
        "input_tokens": sum(r["report"]["input_tokens"] for r in runs),
        "output_tokens": sum(r["report"]["output_tokens"] for r in runs), "runs": runs,
    }


def summary_lines(result: dict) -> list[str]:
    lines = [f"model {result['model_id']}  prompt {result['prompt_sha256_12']}  runs per case {result['reps']}"]
    for qid, c in result["per_case"].items():
        lines.append(f"{qid}: {'PASS' if c['case_passes'] else 'FAIL'}  runs passed {c['passed']}/{c['runs']}  "
                     f"stage correct {c['stage_correct']}/{c['runs']}  agent stages {c['agent_stages']}  script says {c['script_stage']}")
    for r in result["runs"]:
        if not r["passed"]:
            lines.append(f"  {r['qid']} run {r['rep']} failed: {[k for k, v in r['scores'].items() if not v]}"
                         + (f"  ({r['report']['reason']})" if r["report"]["reason"] else ""))
    lines.append(f"tokens in/out {result['input_tokens']}/{result['output_tokens']}  estimated cost ${result['estimated_cost_usd']:.4f} "
                 "(price table of Sal; check the console)")
    if result["aborted"]:
        lines.append(f"ABORTED: {result['aborted']}")
    lines.append("RESULT: " + ("all cases pass" if result["all_cases_pass"] else "criteria NOT met"))
    return lines


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--profile", default=None)
    p.add_argument("--region", default="us-east-1")
    p.add_argument("--model", default=inv.HAIKU)
    p.add_argument("--reps", type=int, default=REPS)
    p.add_argument("--max-cost-usd", type=float, default=1.0)
    p.add_argument("--out-dir", default="/tmp/investigator-runs")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    tools = CaseTools(ROOT / "scripts/rag/eval/eval-set.json", {"answer": ANSWER_RUN, "retrieval": RETRIEVAL_RUN}, [CORPUS])
    n = a.reps * len(CASES)
    print(f"Plan: {len(CASES)} cases x {a.reps} runs = {n} runs, model {a.model}, prompt {inv.PROMPT_SHA256_12}, "
          f"cap {inv.MAX_TOOL_CALLS} tool calls per run, stop above ${a.max_cost_usd:.2f}")
    for e in CASES:
        print(f"  {e.qid}: expect class {e.cls}, stage {e.stage}, cites {list(e.must_cite) or 'nothing required'}")
    if a.dry_run:
        return 0
    if not a.profile:
        print("Stopping: name the AWS profile (--profile investigator).")
        return 2
    result = run_criteria(tools, inv.bedrock_client(a.region, a.profile), a.model, a.reps, max_cost_usd=a.max_cost_usd)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"investigator-v0-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print("\n".join(summary_lines(result)))
    print(f"Saved: {path}")
    return 0 if result["all_cases_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
