# Investigation agent: design

Status: **v0 built and validated** (D23 to D27). The report as a list of findings (D28) and the handoff from Sal to Tomás with a case in Jira (D29) are proposed, not built. Public name: **Tomás** (code name `investigator`). v0 runs offline on result files; v1 (live) is described below but not coded.

## Goal
Given a bad answer, find out which stage failed and why, using evidence, and say how confident the diagnosis is.

## RAG pipeline versus agent
The RAG pipeline always runs the same steps in the same order. The agent runs a loop: it decides what to look at next from what it has found. Q16 may need only the retrieval record; Q06 may need chunk text, a re-run with a variant question and the logs.

```
question -> think -> call a tool -> read result -> need more evidence? -> yes: loop / no: report
```

## Failure taxonomy
| Class | Meaning |
| --- | --- |
| `correct` | Answer matches the ground truth and is grounded in the chunks |
| `correct_decline` | The answer is not in the documents and the system declined |
| `false_refusal` | The answer is in the documents, the system declined |
| `answered_with_disclaimer` | Correct content followed by a contradictory refusal |
| `ungrounded` | The system answered with content that is not in the retrieved chunks |
| `incomplete` | The answer is correct but misses part of what the question asks (completeness, D14). Q19 and Q25 |
| `incorrect` | The answer contradicts the documents |
| `behavior_mismatch` | Wrong behaviour for the question type, such as a refusal where a clarifying question was expected |
| `not_reached_us` | The reported error was not produced by Ledgerly: the response had no `X-Ledgerly-Request-Id` and our logs show no request in that time window |

Failed stage: `retrieval`, `generation`, `prompt` or `corpus`.

### `not_reached_us`: two pieces of evidence

A missing `X-Ledgerly-Request-Id` header is a hint, not proof: a load balancer or CDN of ours could also return an error without the header. The agent may conclude `not_reached_us` only when both conditions hold:

1. The response had no `X-Ledgerly-Request-Id` header.
2. `search_logs` over the reported time window (and the `user_sha256_12`, when known) finds no matching request.

With only the first, the class is "unconfirmed, probably not ours". If our logs do show the request, the case is reopened as a Ledgerly failure. The recommended action is read-only: send the timestamp, the URL and any request or correlation ID to the team that manages the customer's proxy. The agent never changes anything on the customer side.

## Judge
Deterministic rules first.

| Condition | Verdict |
| --- | --- |
| Expected to answer; the answer-bearing chunk is not in the top 3 | `retrieval` failure |
| Expected to answer; the chunk is present; the answer is only the refusal sentence | `false_refusal`, `generation` |
| Expected to decline and the system declined | `correct_decline` |
| Expected to decline and the system answered | `ungrounded` |
| Expected `clarify` and the system refused | `behavior_mismatch` |
| Answer plus a refusal sentence | doubtful, send to the LLM judge |

The LLM judge handles doubtful cases and compares the answer with `ground_truth`.

**Chunk-level check.** "The right document was retrieved" is not the same as "the right chunk was retrieved". The rule checks the chunk text against key facts of the ground truth. Each entry of `eval-set.json` has an `answer_facts` list (phrases that the answer-bearing chunks must contain), so the check is a plain substring test. In the baseline, document-level and chunk-level checks gave the same verdict for every refusal. The chunk text comes from `get_chunks`. In v0 it reads `retrieved[].metadata.chunk_text` from the eval result file (D20); in v1 it reads the index (`GetVectors`).

## Tools: v0 (offline) and v1 (live)
Same interface in both: only the data source changes. All read-only.

| Tool | Purpose | v0 offline | v1 live |
| --- | --- | --- | --- |
| `get_case(qid)` | Question, expected behaviour, `ground_truth`, `answer_facts` (not `trap`, D23 amendment 1) | `eval-set.json` | same |
| `get_answer(qid, run)` | The answer being investigated, its request id and error | answer run file | the live response |
| `get_chunks(qid, run, k)` | Retrieved chunks with text, doc, rank, distance and `in_deployed_top_k` | result file (`chunk_text`) | TRACE keys + index (`GetVectors`) |
| `find_in_corpus(text)` | Document and chunk of the corpus that contain a text (same chunker as the ingestor) | corpus folder | same |
| `fact_ranks(qid, run)` | Which `answer_facts` appear in which rank; for a fact not retrieved, where it lives in the corpus (`in_corpus`, D24) | result file | same |
| `compare_runs(run_a, run_b)` | Compare two runs, before and after a change | two result files | same |
| `get_trace(request_id)` | The TRACE line of one request | the response record in the file (rank, timings) | CloudWatch Logs |
| `search_logs(window, question_hash, user_hash)` | Find related requests (needed for `not_reached_us`) | **not available** | CloudWatch Logs |
| `rerun(question, variant)` | Ask a variant question to test a hypothesis | **not available** | query API |

Success criteria for v0 are in D23 and were fixed before building.

## Troubleshooting needs mapped to TRACE fields
| Need | Field |
| --- | --- |
| When did it happen | `ts` |
| Is the same question repeated | `question_sha256_12` |
| How many users are affected | `user_sha256_12` |
| Follow one request end to end | `request_id` |
| Retrieval or generation | `retrieved[]`, `timings_ms`, `model_declined`, `stage`, `outcome` |

## Output of a diagnosis
Failed stage, class, evidence (request IDs and chunk ranks), confidence, hypotheses ruled out, and a recommended fix.

## Where it runs
Locally first: a Python CLI that calls Claude through Bedrock with tools. v0 reads result files (no AWS besides the model call); v1 adds CloudWatch Logs and the query API; a simple local GUI and a Lambda version come later.

## Backlog
- Investigate why the deploy smoke test fails after the prefix change; the deployed system itself worked when tested.
- Delete vectors when an S3 object is removed (handle `ObjectRemoved`).
- Mark `chunk_text` as non-filterable metadata; this needs the index to be recreated.
- Add a clarify behaviour so Q15 can pass.
