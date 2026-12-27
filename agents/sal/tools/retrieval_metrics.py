"""Retrieval metrics per question, as fixed in D20: recall@k by facts (B), hit by document (A), precision@k.

Read a results file made by `run_eval.py`. The chunk text is already in each row (`chunk_text`),
and the chunks are ranked, so one run with a large top_k also gives the numbers for any smaller k.

  B (facts)    recall@k = share of the question's `answer_facts` found in the first k chunks.
               A fact is found if it is a substring of a chunk after lowercasing and collapsing whitespace.
  A (document) True if the first k chunks include the question's `source_doc`. For a compound question
               (`source_doc` is a list) every listed document must be present.
  precision@k  chunks with at least one fact, over k. Context only: with the whole answer in one chunk
               and k = 3 its ceiling is 1/3.

Only questions with `answer_facts` are scored (declines, clarifications and false premises are left out).
The report lists the cases where A is right and B is wrong (right document, wrong passage).

    python3 tools/retrieval_metrics.py RESULTS.json [--k 3] [--eval-set PATH]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from load_results import Response, load_eval_set, load_responses  # noqa: E402
from retrieval_rank import first_rep  # noqa: E402


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def fact_in_chunk(fact: str, chunk_text: str) -> bool:
    return normalize(fact) in normalize(chunk_text)


def doc_hit(source_doc, chunks) -> bool:
    """`source_doc` is a file name, or a list of names for compound questions: all of them must be present."""
    if not source_doc:
        return False
    wanted = [source_doc] if isinstance(source_doc, str) else list(source_doc)
    got = {c.document for c in chunks}
    return all(d in got for d in wanted)


def question_metrics(resp: Response, question: dict, k: int) -> dict:
    facts = question.get("answer_facts") or []
    chunks = resp.chunks[:k]
    found = [any(fact_in_chunk(f, c.text) for c in chunks) for f in facts]
    relevant = sum(1 for c in chunks if any(fact_in_chunk(f, c.text) for f in facts))
    return {
        "qid": resp.qid,
        "facts": len(facts),
        "found": sum(found),
        "recall": sum(found) / len(facts),
        "missing": [f for f, ok in zip(facts, found) if not ok],
        "doc_hit": doc_hit(question.get("source_doc"), chunks),
        "precision": relevant / len(chunks) if chunks else 0.0,
        "k_used": len(chunks),
    }


def evaluate(responses: list[Response], questions: dict[str, dict], k: int) -> dict:
    first = first_rep(responses)
    rows, excluded = [], []
    for qid, resp in sorted(first.items()):
        q = questions.get(qid)
        if not q:
            continue
        if not q.get("answer_facts"):
            excluded.append(qid)
            continue
        rows.append(question_metrics(resp, q, k))
    seen = {r.qid for r in responses if r.qid in questions and questions[r.qid].get("answer_facts")}
    unavailable = sorted(seen - {r["qid"] for r in rows})
    return {"rows": rows, "excluded": excluded, "unavailable": unavailable}


def nondeterministic(responses: list[Response], k: int) -> list[str]:
    """Questions whose first k chunks (document, index) differ between repetitions."""
    sigs: dict[str, set] = {}
    for r in responses:
        if r.error or not r.chunks:
            continue
        sigs.setdefault(r.qid, set()).add(tuple((c.document, c.chunk_index) for c in r.chunks[:k]))
    return sorted(q for q, s in sigs.items() if len(s) > 1)


def summary(rows: list[dict]) -> dict:
    n = len(rows)
    return {
        "questions": n,
        "mean_recall": sum(r["recall"] for r in rows) / n if n else 0.0,
        "complete": sum(1 for r in rows if r["recall"] == 1.0),
        "doc_hit": sum(1 for r in rows if r["doc_hit"]),
        "a_right_b_wrong": [r for r in rows if r["doc_hit"] and r["recall"] < 1.0],
        "a_wrong": [r for r in rows if not r["doc_hit"]],
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("results")
    p.add_argument("--k", type=int, default=3)
    default_eval = Path(__file__).resolve().parents[3] / "scripts/rag/eval/eval-set.json"
    p.add_argument("--eval-set", default=str(default_eval))
    a = p.parse_args(argv)
    questions = load_eval_set(a.eval_set)
    responses = load_responses(a.results)
    res = evaluate(responses, questions, a.k)
    rows = res["rows"]
    print(f"{'Q':<5}{'facts':>6}{'recall@'+str(a.k):>10}{'A(doc)':>8}{'prec':>7}  missing facts")
    for r in rows:
        print(f"{r['qid']:<5}{r['facts']:>6}{r['recall']:>10.2f}{'yes' if r['doc_hit'] else 'NO':>8}"
              f"{r['precision']:>7.2f}  {'; '.join(r['missing'])}")
    s = summary(rows)
    print(f"\nScored questions: {s['questions']}   mean recall@{a.k}: {s['mean_recall']:.3f}   "
          f"recall = 1.0: {s['complete']}/{s['questions']}   document hit (A): {s['doc_hit']}/{s['questions']}")
    short = [r["qid"] for r in rows if r["k_used"] < a.k]
    if short:
        print(f"WARNING: fewer than {a.k} chunks were retrieved for: {', '.join(short)}")
    print("A right, B wrong (right document, wrong passage):",
          ", ".join(r["qid"] for r in s["a_right_b_wrong"]) or "none")
    print("A wrong (document not retrieved):", ", ".join(r["qid"] for r in s["a_wrong"]) or "none")
    print("Left out (no answer_facts):", ", ".join(res["excluded"]) or "none")
    if res["unavailable"]:
        print("WARNING: no usable response for:", ", ".join(res["unavailable"]))
    nd = nondeterministic(responses, a.k)
    print("Different top-k between repetitions:", ", ".join(nd) if nd else "none (retrieval is deterministic in this run)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
