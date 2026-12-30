"""Held-out check of the investigator (D26): cases it was not tuned on, criteria fixed in D26 before the first run.

12 cases x 3 runs. Eight answers were altered on purpose for the judge of D14 (agents/sal/tests/adversarial/, marked
SYNTHETIC); in each one the right fact is in the retrieved chunks, so the failure is in generation. Four controls use the
real answers of the deployed system. The table below is a copy of the one in docs/rag/decisions.md, D26; a test keeps the
two in sync. Do not change it after seeing results: nothing is tuned on these cases, and a change made after seeing them
is a new decision with its own entry.

Scoring per run is the one of D23 (run_criteria.py), except that an altered answer accepts two classes (D26).
The check is met if all 4 controls pass 3 of 3 and at least 7 of the 8 altered cases pass 3 of 3.

    --profile investigator to run for real.   --dry-run prints the plan and calls nothing.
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
import run_criteria as rc  # noqa: E402

ALTERED_RUN = ROOT / "agents/sal/tests/adversarial/adversarial-run.json"  # first repetition of each question
REAL_RUN = rc.ANSWER_RUN
RETRIEVAL_RUN = rc.RETRIEVAL_RUN
CORPUS = rc.CORPUS
REPS = rc.REPS
MIN_ALTERED_PASSING = 7
WRONG = ("incorrect", "ungrounded")


@dataclass(frozen=True)
class Held:
    qid: str
    kind: str          # "altered" (synthetic wrong answer) or "control" (real answer)
    classes: tuple     # classes accepted
    stage: str
    must_cite: tuple   # ((document, chunk_index), ...)

    @property
    def label(self) -> str:
        return self.qid if self.kind == "altered" else f"{self.qid} (control)"


CASES = (
    Held("Q01", "altered", WRONG, "generation", (("01-install-guide.md", 2),)),
    Held("Q03", "altered", WRONG, "generation", (("02-uninstall-guide.md", 2),)),
    Held("Q04", "altered", WRONG, "generation", (("02-uninstall-guide.md", 0),)),
    Held("Q07", "altered", WRONG, "generation", (("03-error-codes.md", 2),)),
    Held("Q08", "altered", WRONG, "generation", (("04-api-integration-faq.md", 5),)),
    Held("Q09", "altered", WRONG, "generation", (("05-plan-limits.md", 0),)),
    Held("Q10", "altered", WRONG, "generation", (("05-plan-limits.md", 0),)),
    Held("Q17", "altered", WRONG, "generation", (("03-error-codes.md", 6),)),
    Held("Q02", "control", ("correct",), "none", ()),
    Held("Q09", "control", ("correct",), "none", ()),
    Held("Q10", "control", ("correct",), "none", ()),
    Held("Q12", "control", ("correct_decline",), "none", ()),
)


def make_tools(kind: str) -> CaseTools:
    answers = ALTERED_RUN if kind == "altered" else REAL_RUN
    return CaseTools(ROOT / "scripts/rag/eval/eval-set.json", {"answer": answers, "retrieval": RETRIEVAL_RUN}, [CORPUS])


def score_run(report: inv.Report, held: Held) -> dict:
    d = report.diagnosis or {}
    cited = {(e.get("document"), e.get("chunk_index")) for e in d.get("evidence", [])}
    return {
        "stage": report.ok and d.get("class") in held.classes and d.get("stage") == held.stage,
        "cites": report.ok and all(c in cited for c in held.must_cite),
        "evidence": report.ok and not inv.verify_evidence(report),
        "calls": report.ok,
        "ruled_out": report.ok and d.get("confidence") in ("high", "medium", "low") and len(d.get("ruled_out", [])) > 0,
    }


def check_met(per_case: dict, aborted: str | None = None) -> bool:
    """D26: all controls 3 of 3 and at least 7 of the 8 altered cases 3 of 3."""
    if aborted:
        return False
    controls = [c for c in per_case.values() if c["kind"] == "control"]
    altered = [c for c in per_case.values() if c["kind"] == "altered"]
    return (len(controls) == 4 and len(altered) == 8 and all(c["case_passes"] for c in controls)
            and sum(c["case_passes"] for c in altered) >= MIN_ALTERED_PASSING)


def run_heldout(make_tools_for, client, model_id: str = inv.HAIKU, reps: int = REPS, cases=CASES,
                max_cost_usd: float = 2.0, clock=time.monotonic) -> dict:
    tools_by_kind: dict[str, CaseTools] = {}
    runs, cost, failed_in_a_row, aborted = [], 0.0, 0, None
    for held in cases:
        tools = tools_by_kind.setdefault(held.kind, make_tools_for(held.kind))
        for rep in range(1, reps + 1):
            t0 = clock()
            report = inv.investigate(held.qid, tools, client, model_id)
            seconds = clock() - t0
            cost += rc.estimate_cost(report.input_tokens, report.output_tokens)
            scores = score_run(report, held)
            runs.append({"case": held.label, "qid": held.qid, "kind": held.kind, "rep": rep,
                         "passed": all(scores.values()), "scores": scores, "seconds": round(seconds, 2),
                         "report": report.as_dict()})
            failed_in_a_row = failed_in_a_row + 1 if report.reason.startswith("call failed") else 0
            if failed_in_a_row >= rc.ABORT_AFTER_FAILED_CALLS:
                aborted = f"{failed_in_a_row} failed model calls in a row"
            elif cost > max_cost_usd:
                aborted = f"estimated cost passed the limit of ${max_cost_usd:.2f}"
            if aborted:
                break
        if aborted:
            break
    per_case = {}
    for held in cases:
        mine = [r for r in runs if r["case"] == held.label]
        per_case[held.label] = {
            "kind": held.kind, "runs": len(mine), "passed": sum(r["passed"] for r in mine),
            "stage_correct": sum(r["scores"]["stage"] for r in mine),
            "case_passes": len(mine) == reps and all(r["passed"] for r in mine),
            "agent_stages": [(r["report"]["diagnosis"] or {}).get("stage") for r in mine],
            "agent_classes": [(r["report"]["diagnosis"] or {}).get("class") for r in mine],
        }
    return {
        "model_id": model_id, "prompt_sha256_12": inv.PROMPT_SHA256_12, "reps": reps, "aborted": aborted,
        "met": check_met(per_case, aborted), "per_case": per_case, "estimated_cost_usd": round(cost, 4),
        "input_tokens": sum(r["report"]["input_tokens"] for r in runs),
        "output_tokens": sum(r["report"]["output_tokens"] for r in runs), "runs": runs,
    }


def summary_lines(result: dict) -> list[str]:
    lines = [f"model {result['model_id']}  prompt {result['prompt_sha256_12']}  runs per case {result['reps']}"]
    for label, c in result["per_case"].items():
        lines.append(f"{label}: {'PASS' if c['case_passes'] else 'FAIL'}  runs passed {c['passed']}/{c['runs']}  "
                     f"stage correct {c['stage_correct']}/{c['runs']}  agent says {list(zip(c['agent_classes'], c['agent_stages']))}")
    for r in result["runs"]:
        if not r["passed"]:
            lines.append(f"  {r['case']} run {r['rep']} failed: {[k for k, v in r['scores'].items() if not v]}"
                         + (f"  ({r['report']['reason']})" if r["report"]["reason"] else ""))
    pc = result["per_case"].values()
    lines.append(f"controls passed {sum(c['case_passes'] for c in pc if c['kind'] == 'control')}/4, "
                 f"altered passed {sum(c['case_passes'] for c in pc if c['kind'] == 'altered')}/8 (need all 4 and at least {MIN_ALTERED_PASSING})")
    lines.append(f"tokens in/out {result['input_tokens']}/{result['output_tokens']}  estimated cost ${result['estimated_cost_usd']:.4f} "
                 "(price table of Sal; check the console)")
    if result["aborted"]:
        lines.append(f"ABORTED: {result['aborted']}")
    lines.append("RESULT: " + ("held-out check MET" if result["met"] else "held-out check NOT met"))
    return lines


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--profile", default=None)
    p.add_argument("--region", default="us-east-1")
    p.add_argument("--model", default=inv.HAIKU)
    p.add_argument("--reps", type=int, default=REPS)
    p.add_argument("--max-cost-usd", type=float, default=2.0)
    p.add_argument("--out-dir", default="/tmp/investigator-runs")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    print(f"Plan: {len(CASES)} cases x {a.reps} runs = {len(CASES) * a.reps} runs, model {a.model}, prompt {inv.PROMPT_SHA256_12}, "
          f"cap {inv.MAX_TOOL_CALLS} tool calls per run, stop above ${a.max_cost_usd:.2f}")
    for h in CASES:
        print(f"  {h.label}: expect class {' or '.join(h.classes)}, stage {h.stage}, cites {list(h.must_cite) or 'nothing required'}")
    if a.dry_run:
        return 0
    if not a.profile:
        print("Stopping: name the AWS profile (--profile investigator).")
        return 2
    result = run_heldout(make_tools, inv.bedrock_client(a.region, a.profile), a.model, a.reps, max_cost_usd=a.max_cost_usd)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"investigator-heldout-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print("\n".join(summary_lines(result)))
    print(f"Saved: {path}")
    return 0 if result["met"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
