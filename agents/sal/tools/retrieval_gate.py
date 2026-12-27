"""Retrieval gate (D21): fail if recall@k of any question drops below the saved baseline.

  make-baseline RESULTS.json --out FILE [--k 3] [--force]   write the baseline (never overwrites without --force)
  check RESULTS.json --baseline FILE                        compare a run against the baseline

Rule (D20, D21): retrieval is deterministic, so there is no tolerance. Exit code 0 = pass, 1 = regression,
2 = the gate could not be applied (unreadable file, other corpus). A higher recall passes but never updates
the baseline: that is a separate commit with a decision entry.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retrieval_metrics as rm  # noqa: E402
from load_results import load_eval_set, load_responses  # noqa: E402

DEFAULT_EVAL = Path(__file__).resolve().parents[3] / "scripts/rag/eval/eval-set.json"


def facts_sha(facts: list[str]) -> str:
    return hashlib.sha256("\n".join(facts).encode()).hexdigest()[:12]


def build_baseline(responses, questions: dict, k: int, corpus: str, source: str) -> dict:
    res = rm.evaluate(responses, questions, k)
    qs = {
        r["qid"]: {
            "facts": r["facts"],
            "found": r["found"],
            "doc_hit": r["doc_hit"],
            "facts_sha": facts_sha(questions[r["qid"]]["answer_facts"]),
        }
        for r in res["rows"]
    }
    return {"rule": "D20", "corpus": corpus, "k": k, "source_results": source, "left_out": res["excluded"], "questions": qs}


def check(baseline: dict, responses, questions: dict, corpus: str) -> dict:
    k = baseline["k"]
    problems: list[str] = []
    improvements: list[str] = []
    warnings: list[str] = []
    if corpus != baseline["corpus"]:
        problems.append(f"the run used corpus {corpus!r} but the baseline is for {baseline['corpus']!r}")
    res = rm.evaluate(responses, questions, k)
    rows = {r["qid"]: r for r in res["rows"]}
    for qid in rm.nondeterministic(responses, k):
        if qid in baseline["questions"]:
            problems.append(f"{qid}: the top {k} changes between repetitions (the gate assumes deterministic retrieval)")
    for qid, b in sorted(baseline["questions"].items()):
        q = questions.get(qid)
        if q is None or facts_sha(q.get("answer_facts") or []) != b["facts_sha"]:
            problems.append(f"{qid}: answer_facts changed since the baseline; regenerate the baseline on purpose and record why")
            continue
        r = rows.get(qid)
        if r is None:
            problems.append(f"{qid}: no usable response in this run")
            continue
        if r["k_used"] < k:
            problems.append(f"{qid}: only {r['k_used']} chunks retrieved, the baseline is at k={k}")
        if r["found"] < b["found"]:
            problems.append(f"{qid}: recall@{k} fell from {b['found']}/{b['facts']} to {r['found']}/{r['facts']}; missing: {'; '.join(r['missing'])}")
        elif r["found"] > b["found"]:
            improvements.append(f"{qid}: recall@{k} rose from {b['found']}/{b['facts']} to {r['found']}/{r['facts']}")
        if b["doc_hit"] and not r["doc_hit"]:
            warnings.append(f"{qid}: the right document is no longer in the top {k}")
    new = sorted(set(rows) - set(baseline["questions"]))
    return {"problems": problems, "improvements": improvements, "warnings": warnings, "not_in_baseline": new, "k": k}


def _corpus_of(path: str) -> str:
    return str(json.loads(Path(path).read_text()).get("corpus"))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make-baseline")
    mk.add_argument("results")
    mk.add_argument("--out", required=True)
    mk.add_argument("--k", type=int, default=3)
    mk.add_argument("--force", action="store_true")
    mk.add_argument("--eval-set", default=str(DEFAULT_EVAL))
    ck = sub.add_parser("check")
    ck.add_argument("results")
    ck.add_argument("--baseline", required=True)
    ck.add_argument("--eval-set", default=str(DEFAULT_EVAL))
    a = p.parse_args(argv)
    try:
        questions = load_eval_set(a.eval_set)
        responses = load_responses(a.results)
        corpus = _corpus_of(a.results)
        if a.cmd == "make-baseline":
            out = Path(a.out)
            if out.exists() and not a.force:
                print(f"{out} already exists. A new baseline needs a decision entry; use --force on purpose.")
                return 2
            base = build_baseline(responses, questions, a.k, corpus, Path(a.results).name)
            out.write_text(json.dumps(base, indent=1, sort_keys=True) + "\n")
            print(f"Baseline written: {out} (corpus {corpus}, k={a.k}, {len(base['questions'])} questions)")
            return 0
        baseline = json.loads(Path(a.baseline).read_text())
    except (OSError, ValueError, KeyError) as e:
        print(f"Gate could not be applied: {e}")
        return 2
    r = check(baseline, responses, questions, corpus)
    for line in r["improvements"]:
        print("IMPROVED  ", line)
    for line in r["warnings"]:
        print("WARNING   ", line)
    if r["not_in_baseline"]:
        print("NOT IN BASELINE:", ", ".join(r["not_in_baseline"]), "(add them with a new baseline and a decision entry)")
    for line in r["problems"]:
        print("REGRESSION", line)
    n = len(baseline["questions"])
    print(f"\nGate {'FAILED' if r['problems'] else 'PASSED'} at k={r['k']}: {n} questions in the baseline, "
          f"{len(r['problems'])} problems, {len(r['improvements'])} improvements.")
    return 1 if r["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
