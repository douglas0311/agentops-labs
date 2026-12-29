# Lessons learned: week 2, live alarms, retrieval metrics and the first gate

Written 2026-12-29. A debrief of the work of 2026-12-26 and 2026-12-27: what we built, what we measured, what we got wrong on the way, and what we decided. Every number has its source in [decisions.md](decisions.md) (D19, D20, D21), [observability/slos.md](observability/slos.md) or the result files listed in `scripts/rag/eval/results/README.md`.

## What we did

- **Closed the observability work in a live lab (D19).** Dashboard with availability, latency, outcomes, tokens, stage timings and an estimated cost panel. Two alarms without notifications: availability fast-burn and latency p95.
- **Tested the availability alarm with a real fault.** We set the query Lambda's reserved concurrency to 0 and sent 48 requests through the public API. All 48 returned HTTP 500, and the alarm went from `OK` to `ALARM` about one minute after the errors started. We restored the concurrency afterwards.
- **Measured retrieval (D20).** recall@k by facts (B) and by document (A), reported together, with the criteria written before any result was computed. Tool: `agents/sal/tools/retrieval_metrics.py`.
- **Built the first retrieval gate (D21), stage 1.** A saved baseline (`scripts/rag/eval/retrieval-baseline-v1.json`, k = 3, 20 questions) and a tool that fails if any question loses a fact. We checked it on a fresh deployment: 0 problems.

## What we measured

| k | Mean recall (B) | Questions with recall 1.0 | Document hit (A) | A right, B wrong |
| --- | --- | --- | --- | --- |
| 3 | 0.942 | 18 of 20 | 19 of 20 | Q19 |
| 7 | 0.983 | 19 of 20 | 20 of 20 | Q19 |

Retrieval was identical in every repetition of every run we checked, and a run with `top_k` = 7 cut to 3 gave the same numbers, question by question, as a real run with `top_k` = 3.

## Lessons

### 1. A check you have not tested is not a check
We took a copy of a real result, removed the text of one fact from the chunks of Q05, and ran the gate. It failed with exactly one problem and exit code 1. Only after that did the gate pass on the live lab mean something.

### 2. Criteria first, then the premise
D20 fixed the rule before any number existed ("any drop fails, no tolerance"). That rule only works if retrieval is deterministic, so we **checked** that premise on five saved runs and on the live lab instead of assuming it.

### 3. Three mistakes in one day, each caught by looking at the raw data
- **We designed around data we already had.** First idea: turn `LOG_TRACE` on during the eval. Second: read the chunk text from the index. The result files already contained `chunk_text`. Lesson: read what the data holds before designing how to get it.
- **A field with two shapes.** `source_doc` is a text in most questions and a list in compound ones (Q19, Q25). The first version of the tool reported "right document missing" for both. We found it by reading the retrieved chunks by hand.
- **A wrong diagnosis from a cut line.** We said the Q19 label was a paraphrase that no chunk contains, and proposed fixing it. A `grep` line had been cut at 200 characters and hid the end of the sentence. The fact was in the corpus, in chunk 1 of the API FAQ, and the retrieval simply brings chunk 6 of the same document instead. The label was right and the miss was real. We corrected the entry before it was merged.

**Rule:** when a result surprises you, look at the raw rows before you change a label or the code.

### 4. "Right document, wrong passage" is a real failure class
Q19 shows it: all three documents it needs are in the top 3, but the chunk that holds `The Free plan has no API access` is not. Document-level checks (A) would have called it a pass. That is why we report A and B together.

### 5. An alarm has a time window, and the window is part of what it says
The availability alarm uses a one-hour window. It stays red until the clock hour changes even after the fix, and a short burst on top of a lot of healthy traffic does not reach its threshold. It tells you an incident happened, not when it ended. A short window as well (multi-window burn rate) would fix both. We tested only one failure (throttling), and the latency alarm only with a forced state, because a real slow response would need p95 above 5 seconds for 15 minutes.

### 6. Each check sees a different kind of failure
Unit tests and `terraform validate` run in every pull request with no AWS and see logic and syntax. The smoke test sees "did it deploy and answer". The eval and the gate see retrieval quality and need the lab. Alarms see real failures under traffic. The slower and more expensive a check is, the later it runs.

### 7. A gate has to run where the change can still be stopped
Today the eval and the gate are run by hand, and the *RAG Lab* workflow deploys from `main`, so a check runs **after** a change is merged. A gate that blocks a pull request needs an `eval` action that deploys the branch, evaluates, applies the baseline and destroys, with a required check on the pull request. That is stage 2. **Update 2026-12-28 (D22):** stage 2a now exists. A separate *RAG Eval* workflow runs the gate from an `eval/*` branch before the merge (retrieval only, one lab at a time, corpus upload still manual). Groundedness in CI (stage 2b) is still pending.

### 8. Do not choose the tool before the evidence says you need it
OpenTelemetry was on the plan from the start. We made it conditional: first solve a controlled fault with only the TRACE and the logs, write down what was missing, and build tracing only if something is. The same incidents will be the test bed for the support agent, in shadowing mode.

## Seeds for posts (ideas, not chapters)

- **Who tests the test?** The sabotaged copy and the gate that went red on purpose (lesson 1).
- **Right document, wrong passage.** Q19 and why a document-level check lies (lesson 4).
- **An alarm that stays red.** What a one-hour window says and does not say (lesson 5).
- **Three mistakes before lunch.** Looking at the raw rows before changing anything (lesson 3). Keep it honest: the mistakes were real and each was caught by a check.
- **The gate that can only run after the merge.** Why automation has to run where the change can still be stopped (lesson 7; D22 moved it before the merge).

## What is still open

- Stage 2b of the gate (D22): groundedness in CI. The CI role has to call the judge model, and the 99 % threshold must be redefined for a small sample.
- Experiment with the support agent: scenarios where the TRACE is enough (A) and where it is not (B), with success criteria written before the run.
- The latency alarm has only been tested with a forced state.
