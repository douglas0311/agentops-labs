"""Read-only tools of the investigation agent, v0 (offline). Design and criteria: D23, docs/rag/agent-design.md.

The agent decides which tool to call and when to stop. These tools only read files. Nothing here calls
AWS, the network or a model, so they are tested without cost, and when the agent misbehaves later we
can tell a tool bug from a model mistake.

Data comes from named runs that a person registers (label -> results file). The model only ever passes
a label, never a path.

  answer run     the run whose answers are being investigated (the deployed top_k, 3).
  retrieval run  a run with a larger top_k (7). Retrieval is deterministic, so its first 3 chunks are the
                 same as the answer run's, and the rest show where the missing facts would have ranked.

v1 (live) keeps these names and this output shape and only changes where the data comes from (D23).

    python3 agents/investigator/tools/case_tools.py --run answer=A.json --run retrieval=B.json \
        --corpus scripts/rag/eval/corpus/v1 fact_ranks Q19
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "agents/sal/tools"))
sys.path.insert(0, str(ROOT / "modules/knowledge_base_lambda/function"))
from load_results import Response, load_eval_set, load_responses  # noqa: E402
from retrieval_metrics import fact_in_chunk, normalize  # noqa: E402
import chunking  # noqa: E402  (the same chunker the ingestor uses)

# Same value as MD_MAX_CHARS in modules/knowledge_base_lambda/main.tf (a test keeps them in sync).
MD_MAX_CHARS = 1000
DEPLOYED_TOP_K = 3
MIN_SEARCH_CHARS = 8

# Fields of an eval-set entry that the agent may see. `trap` is left out on purpose: it describes why the
# question was written and would hint at the diagnosis.
CASE_FIELDS = ("id", "question", "expected_behavior", "ground_truth", "answer_facts", "source_doc",
               "answer_in_docs", "corpus")


class ToolError(Exception):
    """A tool could not answer. The message is returned to the model as the tool result."""


def _first_rep(responses: list[Response]) -> dict[str, Response]:
    out: dict[str, Response] = {}
    for r in responses:
        if r.qid not in out or r.rep < out[r.qid].rep:
            out[r.qid] = r
    return out


def _chunk_id(chunk) -> str:
    return f"{chunk.document}#{chunk.chunk_index}"


class CaseTools:
    def __init__(self, eval_set: str | Path, runs: dict[str, str | Path], corpus_dirs: list[str | Path],
                 answer_run: str = "answer", retrieval_run: str = "retrieval",
                 deployed_k: int = DEPLOYED_TOP_K, chunker=None):
        self.questions = load_eval_set(eval_set)
        self.runs = {label: _first_rep(load_responses(path)) for label, path in runs.items()}
        for needed in (answer_run, retrieval_run):
            if needed not in self.runs:
                raise ValueError(f"run {needed!r} is not registered; got {sorted(self.runs)}")
        self.answer_run, self.retrieval_run = answer_run, retrieval_run
        self.deployed_k = deployed_k
        self.corpus_dirs = [Path(d) for d in corpus_dirs]
        self._chunker = chunker or (lambda text, title: chunking.chunk_markdown(text, title, MD_MAX_CHARS))
        self._corpus_chunks: dict[str, list] | None = None

    # ---- lookups -------------------------------------------------------------------------------

    def _question(self, qid: str) -> dict:
        if qid not in self.questions:
            raise ToolError(f"unknown question {qid!r}")
        return self.questions[qid]

    def _response(self, qid: str, run: str | None, default: str) -> tuple[str, Response]:
        self._question(qid)
        label = run or default
        if label not in self.runs:
            raise ToolError(f"unknown run {label!r}; available runs: {sorted(self.runs)}")
        resp = self.runs[label].get(qid)
        if resp is None:
            raise ToolError(f"run {label!r} has no response for {qid}")
        return label, resp

    # ---- tools ---------------------------------------------------------------------------------

    def get_case(self, qid: str) -> dict:
        q = self._question(qid)
        return {k: q[k] for k in CASE_FIELDS if k in q}

    def get_answer(self, qid: str, run: str | None = None) -> dict:
        label, resp = self._response(qid, run, self.answer_run)
        return {"run": label, "qid": qid, "request_id": resp.request_id, "answer": resp.answer, "error": resp.error}

    def get_chunks(self, qid: str, run: str | None = None, k: int | None = None) -> dict:
        label, resp = self._response(qid, run, self.retrieval_run)
        chunks = resp.chunks if k is None else resp.chunks[:k]
        return {
            "run": label, "qid": qid, "deployed_top_k": self.deployed_k, "count": len(chunks),
            "chunks": [
                {"rank": i, "document": c.document, "chunk_index": c.chunk_index, "distance": c.distance,
                 "in_deployed_top_k": i <= self.deployed_k, "text": c.text}
                for i, c in enumerate(chunks, start=1)
            ],
        }

    def fact_ranks(self, qid: str, run: str | None = None) -> dict:
        """For every `answer_fact`, the first rank at which a retrieved chunk contains it (None if none does).

        `in_corpus` (v0.1, D24): for a fact that no retrieved chunk contains, where it lives in the knowledge base
        (a list of {document, chunk_index, heading}; an empty list means it is in no document). None means "not
        searched": the fact was retrieved, or it is too short to search. Finding a fact in the corpus is a lookup,
        not a judgement, so the code does it instead of leaving it to the model to ask.
        """
        label, resp = self._response(qid, run, self.retrieval_run)
        facts = self._question(qid).get("answer_facts") or []
        out = []
        for fact in facts:
            rank = next((i for i, c in enumerate(resp.chunks, start=1) if fact_in_chunk(fact, c.text)), None)
            where = None if rank is None else {"document": resp.chunks[rank - 1].document,
                                               "chunk_index": resp.chunks[rank - 1].chunk_index}
            searchable = rank is None and len(normalize(fact)) >= MIN_SEARCH_CHARS
            out.append({"fact": fact, "first_rank": rank,
                        "in_deployed_top_k": rank is not None and rank <= self.deployed_k, "chunk": where,
                        "in_corpus": self._search_corpus(normalize(fact)) if searchable else None})
        return {"run": label, "qid": qid, "deployed_top_k": self.deployed_k, "retrieved": len(resp.chunks), "facts": out}

    def compare_runs(self, qid: str, run_a: str, run_b: str) -> dict:
        """Same question in two runs: do the top chunks and the answer differ?"""
        sides = {}
        for key, wanted in (("a", run_a), ("b", run_b)):
            label, resp = self._response(qid, wanted, wanted)
            sides[key] = {"run": label, "chunks": [_chunk_id(c) for c in resp.chunks],
                          "answer": resp.answer, "error": resp.error}
        n = self.deployed_k
        return {
            "qid": qid, "compared_top_k": n,
            "same_top_chunks": sides["a"]["chunks"][:n] == sides["b"]["chunks"][:n],
            "same_answer": sides["a"]["answer"] == sides["b"]["answer"],
            "a": sides["a"], "b": sides["b"],
        }

    def find_in_corpus(self, text: str) -> dict:
        """Which document and chunk of the corpus contain this text (chunks as the ingestor makes them)."""
        needle = normalize(text)
        if len(needle) < MIN_SEARCH_CHARS:
            raise ToolError(f"search text is too short (needs at least {MIN_SEARCH_CHARS} characters)")
        return {"query": text, "documents_searched": len(self._load_corpus()), "matches": self._search_corpus(needle)}

    # ---- dispatch ------------------------------------------------------------------------------

    TOOL_NAMES = ("get_case", "get_answer", "get_chunks", "fact_ranks", "compare_runs", "find_in_corpus")

    def call(self, name: str, **args) -> dict:
        """The only entry point for the agent loop: a fixed list of names, so the model cannot reach anything else."""
        if name not in self.TOOL_NAMES:
            raise ToolError(f"unknown tool {name!r}; available: {list(self.TOOL_NAMES)}")
        try:
            return getattr(self, name)(**args)
        except TypeError as exc:
            raise ToolError(f"bad arguments for {name}: {exc}") from exc

    # ---- internals -----------------------------------------------------------------------------

    def _search_corpus(self, needle: str) -> list[dict]:
        """`needle` is already normalised."""
        return [
            {"document": doc, "chunk_index": i, "heading": c.heading}
            for doc, doc_chunks in sorted(self._load_corpus().items())
            for i, c in enumerate(doc_chunks) if needle in normalize(c.text)
        ]

    def _load_corpus(self) -> dict[str, list]:
        if self._corpus_chunks is None:
            found: dict[str, list] = {}
            for folder in self.corpus_dirs:
                for path in sorted(folder.glob("*.md")):
                    found[path.name] = self._chunker(path.read_text(encoding="utf-8-sig"), path.stem)
            self._corpus_chunks = found
        return self._corpus_chunks


_ARG_NAMES = {"get_case": ("qid",), "get_answer": ("qid", "run"), "get_chunks": ("qid", "run"),
              "fact_ranks": ("qid", "run"), "compare_runs": ("qid", "run_a", "run_b"), "find_in_corpus": ("text",)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--eval-set", default=str(ROOT / "scripts/rag/eval/eval-set.json"))
    p.add_argument("--run", action="append", default=[], metavar="LABEL=FILE", help="register a run, repeatable")
    p.add_argument("--corpus", action="append", default=[], help="corpus folder, repeatable")
    p.add_argument("tool", choices=CaseTools.TOOL_NAMES)
    p.add_argument("args", nargs="*", help="positional arguments of the tool (qid, ...)")
    a = p.parse_args(argv)
    tools = CaseTools(a.eval_set, dict(r.split("=", 1) for r in a.run), a.corpus)
    try:
        result = tools.call(a.tool, **dict(zip(_ARG_NAMES[a.tool], a.args)))
    except ToolError as exc:
        print(f"ToolError: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
