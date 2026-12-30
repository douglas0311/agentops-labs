"""The investigation agent, v0: a loop where the model picks the next read-only tool until it can report. D23.

One call to `investigate` = one case (one question). The model never touches files, AWS or the network:
it only asks for tools from `CaseTools.TOOL_NAMES`, and this loop runs them. Rules that live in code, not in the prompt:

  - at most `max_tool_calls` tool calls per case (D23 criterion 3); after that the case stops, no guessing.
  - a model or network failure is a failed case, never an invented diagnosis (same rule as Sal).
  - every chunk the diagnosis cites must have been returned by a tool (D23 criterion 2): `verify_evidence`.
  - every step is recorded in the trace (tool, input, size, error) and tokens are summed, so cost is measured.

The model client is injected: tests use a scripted fake, the CLI uses Bedrock Converse with the `investigator` identity.

    python3 agents/investigator/tools/investigate.py --dry-run Q19 --run answer=A.json --run retrieval=B.json --corpus DIR
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from case_tools import DEPLOYED_TOP_K, ROOT, CaseTools, ToolError  # noqa: E402

HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
REQUIRED_IDENTITY = "user/investigator"
MAX_TOOL_CALLS = 8
MAX_TOKENS = 1500

Client = Callable[[str, dict], dict]  # (model_id, converse kwargs) -> the raw Converse response

CLASSES = ("correct", "correct_decline", "false_refusal", "answered_with_disclaimer", "ungrounded",
           "incorrect", "incomplete", "behavior_mismatch")
STAGES = ("none", "retrieval", "generation", "prompt", "corpus")

SYSTEM = f"""You investigate one answer of a RAG system and say which stage failed and why, using evidence.
You are read-only: you can only call the tools you are given.

How the system works. A question is embedded; the {DEPLOYED_TOP_K} closest chunks of the knowledge base are retrieved
(top_k = {DEPLOYED_TOP_K} is what is deployed); a model writes the answer from those chunks only. Chunks come from
Markdown files, one chunk per section. Retrieval is deterministic. A "retrieval run" lists more chunks than the deployed
{DEPLOYED_TOP_K}, so you can see at which rank something would have appeared (in_deployed_top_k tells you).

Classes: {", ".join(CLASSES)}.
 - correct: the answer matches the ground truth and is grounded in the chunks.
 - incomplete: correct but misses part of what the question asks.
 - false_refusal: the answer is in the documents and the system declined.
 - correct_decline: the answer is not in the documents and the system declined.
 - ungrounded: content that is not in the retrieved chunks. incorrect: contradicts the documents.
 - answered_with_disclaimer: correct content followed by a contradictory refusal. behavior_mismatch: wrong behaviour for the question type.
Stages: {", ".join(STAGES)} ("none" when the answer is correct).
 - retrieval: a fact the answer needs is in the corpus but not among the deployed chunks.
 - generation: the needed facts were among the deployed chunks and the answer still lacks or distorts them.
 - corpus: the needed fact is not in any document. prompt: the instructions to the model are the cause.

Rules:
 1. Start from the case and the answer, then look at the evidence you need. Stop calling tools when you have enough.
 2. Never claim what no tool returned. Cite only chunks that a tool returned, as document and chunk_index.
 3. If a case is fine, say it is fine. Do not invent a problem.
 4. State your confidence (high, medium or low) and what you ruled out.
 5. A question can need several facts, and each missing fact can have a different cause. For every needed fact that was not among
    the deployed chunks, say where it is: its rank if a retrieved chunk has it, or, if none does, the chunk of the knowledge base that
    holds it. Cite that chunk. If retrieval brought a different chunk of the same document, say so. One fact found at a low rank
    does not explain the others.

Finish with ONE JSON object and nothing after it:
{{"class": "...", "stage": "...", "evidence": [{{"document": "...", "chunk_index": 0, "rank": 1, "note": "..."}}],
  "confidence": "high|medium|low", "ruled_out": ["..."], "summary": "one or two sentences"}}"""

TOOL_SPECS = [
    {"toolSpec": {"name": "get_case", "description": "The question, expected behaviour, ground truth and the facts a correct answer needs.",
                  "inputSchema": {"json": {"type": "object", "properties": {"qid": {"type": "string"}}, "required": ["qid"]}}}},
    {"toolSpec": {"name": "get_answer", "description": "The answer the system gave (default: the answer run).",
                  "inputSchema": {"json": {"type": "object", "properties": {"qid": {"type": "string"}, "run": {"type": "string"}}, "required": ["qid"]}}}},
    {"toolSpec": {"name": "get_chunks", "description": "Retrieved chunks with text, document, chunk_index, rank and in_deployed_top_k (default: the retrieval run).",
                  "inputSchema": {"json": {"type": "object", "properties": {"qid": {"type": "string"}, "run": {"type": "string"}, "k": {"type": "integer"}}, "required": ["qid"]}}}},
    {"toolSpec": {"name": "fact_ranks", "description": "For each fact the answer needs: the first rank at which a retrieved chunk contains it, or null if none does. For a fact that no retrieved chunk contains, in_corpus lists the document and chunk of the knowledge base where it is (an empty list: it is in no document).",
                  "inputSchema": {"json": {"type": "object", "properties": {"qid": {"type": "string"}, "run": {"type": "string"}}, "required": ["qid"]}}}},
    {"toolSpec": {"name": "compare_runs", "description": "The same question in two runs: do the top chunks and the answer differ? Runs are named 'answer' and 'retrieval'.",
                  "inputSchema": {"json": {"type": "object", "properties": {"qid": {"type": "string"}, "run_a": {"type": "string"}, "run_b": {"type": "string"}}, "required": ["qid", "run_a", "run_b"]}}}},
    {"toolSpec": {"name": "find_in_corpus", "description": "Which document and chunk of the knowledge base contain a text (at least 8 characters).",
                  "inputSchema": {"json": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}}},
]
assert [t["toolSpec"]["name"] for t in TOOL_SPECS] == list(CaseTools.TOOL_NAMES)

PROMPT_SHA256_12 = hashlib.sha256((SYSTEM + json.dumps(TOOL_SPECS, sort_keys=True)).encode()).hexdigest()[:12]


@dataclass
class Report:
    qid: str
    ok: bool
    reason: str = ""                       # why the case failed when ok is False
    diagnosis: dict | None = None
    steps: list[dict] = field(default_factory=list)
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seen_chunks: set = field(default_factory=set)   # (document, chunk_index) returned by any tool
    model_id: str = ""
    prompt_sha256_12: str = PROMPT_SHA256_12

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        d["seen_chunks"] = sorted(f"{doc}#{idx}" for doc, idx in self.seen_chunks)
        return d


def _collect_chunks(name: str, result: dict) -> set:
    """Chunks that a tool result actually showed to the model."""
    seen = set()
    if name == "get_chunks":
        seen |= {(c["document"], c["chunk_index"]) for c in result.get("chunks", [])}
    elif name == "fact_ranks":
        for f in result.get("facts", []):
            if f.get("chunk"):
                seen.add((f["chunk"]["document"], f["chunk"]["chunk_index"]))
            seen |= {(m["document"], m["chunk_index"]) for m in (f.get("in_corpus") or [])}
    elif name == "find_in_corpus":
        seen |= {(m["document"], m["chunk_index"]) for m in result.get("matches", [])}
    elif name == "compare_runs":
        for side in ("a", "b"):
            for cid in result.get(side, {}).get("chunks", []):
                doc, _, idx = cid.rpartition("#")
                seen.add((doc, int(idx)) if idx.isdigit() else (doc, None))
    return seen


def parse_diagnosis(text: str) -> dict:
    """The last JSON object in the reply. Raises ValueError if it is missing or malformed."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the reply")
    d = json.loads(text[start:end + 1])
    if d.get("class") not in CLASSES:
        raise ValueError(f"unknown class {d.get('class')!r}")
    if d.get("stage") not in STAGES:
        raise ValueError(f"unknown stage {d.get('stage')!r}")
    if d.get("confidence") not in ("high", "medium", "low"):
        raise ValueError("missing or invalid confidence")
    if not isinstance(d.get("ruled_out"), list) or not isinstance(d.get("evidence"), list):
        raise ValueError("evidence and ruled_out must be lists")
    return d


def verify_evidence(report: Report) -> list[str]:
    """D23 criterion 2: every chunk cited must have been returned by a tool. Returns the problems found."""
    if not report.diagnosis:
        return ["no diagnosis"]
    problems = []
    for e in report.diagnosis.get("evidence", []):
        key = (e.get("document"), e.get("chunk_index"))
        if key not in report.seen_chunks:
            problems.append(f"cited chunk {key[0]}#{key[1]} was never returned by a tool")
    return problems


def _text(message: dict) -> str:
    return "".join(b["text"] for b in message.get("content", []) if "text" in b)


def investigate(qid: str, tools: CaseTools, client: Client, model_id: str = HAIKU,
                max_tool_calls: int = MAX_TOOL_CALLS) -> Report:
    report = Report(qid=qid, ok=False, model_id=model_id)
    messages = [{"role": "user", "content": [{"text": f"Investigate question {qid}. Say which stage failed, if any, and why."}]}]
    while True:
        request = dict(system=[{"text": SYSTEM}], messages=messages, toolConfig={"tools": TOOL_SPECS},
                       inferenceConfig={"maxTokens": MAX_TOKENS, "temperature": 0})
        try:
            out = client(model_id, request)
        except Exception as exc:  # network, access, throttling: never guess a diagnosis
            report.reason = f"call failed: {exc}"[:300]
            return report
        usage = out.get("usage", {})
        report.input_tokens += int(usage.get("inputTokens", 0))
        report.output_tokens += int(usage.get("outputTokens", 0))
        message = out["output"]["message"]
        messages.append(message)
        if out.get("stopReason") != "tool_use":
            try:
                report.diagnosis = parse_diagnosis(_text(message))
            except (ValueError, json.JSONDecodeError) as exc:
                report.reason = f"bad final reply: {exc}"[:300]
                return report
            report.ok = True
            return report
        uses = [b["toolUse"] for b in message["content"] if "toolUse" in b]
        if report.tool_calls + len(uses) > max_tool_calls:
            report.reason = f"tool call cap reached ({max_tool_calls})"
            return report
        results = []
        for tu in uses:
            report.tool_calls += 1
            step = {"step": report.tool_calls, "tool": tu["name"], "input": tu["input"]}
            try:
                data = tools.call(tu["name"], **tu["input"])
                report.seen_chunks |= _collect_chunks(tu["name"], data)
                block = {"toolUseId": tu["toolUseId"], "content": [{"json": data}], "status": "success"}
                step["result_chars"] = len(json.dumps(data))
            except ToolError as exc:
                block = {"toolUseId": tu["toolUseId"], "content": [{"json": {"error": str(exc)}}], "status": "error"}
                step["error"] = str(exc)
            report.steps.append(step)
            results.append({"toolResult": block})
        messages.append({"role": "user", "content": results})


def identity_matches(arn: str) -> bool:
    return arn.endswith(REQUIRED_IDENTITY)


def bedrock_client(region: str, profile: str) -> Client:
    """Imported lazily: tests and --dry-run need neither boto3 nor credentials."""
    import boto3  # noqa: PLC0415

    session = boto3.Session(profile_name=profile, region_name=region)
    arn = session.client("sts").get_caller_identity()["Arn"]
    if not identity_matches(arn):
        raise SystemExit(f"Stopping: this profile is '{arn.split(':')[-1]}', not '{REQUIRED_IDENTITY}'. "
                         "The investigator never runs with another identity.")
    runtime = session.client("bedrock-runtime")
    return lambda model_id, request: runtime.converse(modelId=model_id, **request)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("qid")
    p.add_argument("--eval-set", default=str(ROOT / "scripts/rag/eval/eval-set.json"))
    p.add_argument("--run", action="append", default=[], metavar="LABEL=FILE")
    p.add_argument("--corpus", action="append", default=[])
    p.add_argument("--model", default=HAIKU)
    p.add_argument("--region", default="us-east-1")
    p.add_argument("--profile", default=None)
    p.add_argument("--max-tool-calls", type=int, default=MAX_TOOL_CALLS)
    p.add_argument("--dry-run", action="store_true", help="print the first request and stop: no AWS, no cost")
    a = p.parse_args(argv)
    tools = CaseTools(a.eval_set, dict(r.split("=", 1) for r in a.run), a.corpus)
    if a.dry_run:
        print(json.dumps({"model": a.model, "prompt_sha256_12": PROMPT_SHA256_12, "tools": list(CaseTools.TOOL_NAMES),
                          "max_tool_calls": a.max_tool_calls, "system": SYSTEM}, indent=2, ensure_ascii=False))
        return 0
    if not a.profile:
        print("Stopping: name the AWS profile (--profile investigator).")
        return 2
    report = investigate(a.qid, tools, bedrock_client(a.region, a.profile), a.model, a.max_tool_calls)
    print(json.dumps(report.as_dict(), indent=2, ensure_ascii=False))
    for problem in verify_evidence(report) if report.ok else []:
        print("EVIDENCE PROBLEM:", problem, file=sys.stderr)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
