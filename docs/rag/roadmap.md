# Roadmap: from RAG lab to an operated AI system (12 weeks)

Written 2026-12-17. Updated 2026-12-26 (alarms tested, OpenTelemetry made conditional, Elias shadowing planned).

## Goal

Take this RAG lab as close to production as a lab allows, and become the person who operates, monitors and secures AI agents (AgentOps and LLMOps). The gap to close: hands-on operational experience with LLM systems, plus some theory (fine-tuning, Tree of Thoughts, temperature by task type).

## How we work

- At least 1 hour a day, 2 hours when possible. Format: 45 minutes of practice, 15 minutes of theory.
- Progress is measured by deliverables, not by weeks. A week can take longer.
- The lab is destroyed at the end of every session. Exception: some weeks (for example incidents) keep it up, with a budget alarm in AWS.
- Every week (Mondays): one LinkedIn post (what I broke, how I detected it, what I learned).
- Each session follows [runbook.md](runbook.md); each decision is logged in [decisions.md](decisions.md).

## Plan and deliverables

### Weeks 1 and 2: observability
Theory: fine-tuning vs RAG vs prompting.

- [x] Request ID per query (in the response and in every log line)
- [x] One structured TRACE line per request, with timings per stage and retrieved chunks
- [x] Add input and output tokens, and the prompt version, to the TRACE (code done 2026-12-18, deployed) (see [observability/logging-design.md](observability/logging-design.md))
- [x] Dashboard: latency, errors, tokens, stage timings (2026-12-26, see [D19](decisions.md)); estimated model cost added (price from the AWS Price List API, 2026-12-26)
- [x] SLOs written down ([observability/slos.md](observability/slos.md))
- [x] SLIs computed in CloudWatch and SLOs evaluated there (availability and latency SLIs measured 2026-12-26; availability alarm tested with a real fault, latency alarm only with a forced state; limits in [D19](decisions.md); quality stays offline)
- [ ] Conditional: traces with OpenTelemetry (ADOT layer on Lambda) and X-Ray. Build it only if an experiment shows the TRACE is not enough: first we solve a controlled fault using only the TRACE and logs, and write down what was missing. Scenario A (the TRACE is enough) and scenario B (the cause is inside a stage) are designed together with the incidents below

### Weeks 3 and 4: evals in CI
Theory: evaluation metrics, LLM-as-a-judge.

- [x] Golden set: the evaluation set with the correct chunks marked per question (27 questions, 22 with `answer_facts` that mark chunk-level facts, see D10 and D20)
- [x] precision@k, recall@k and groundedness computed automatically (recall@k by facts and by document: `agents/sal/tools/retrieval_metrics.py`, D20; groundedness: D18)
- [ ] GitHub Actions blocks a change that makes quality worse (stage 1 done, D21: the gate tool and the baseline, checked on a fresh deployment; stage 2a done, D22: a separate *RAG Eval* workflow on `eval/*` branches, passed and failed on purpose on 2026-12-28; stage 2b, groundedness in CI, pending)

### Weeks 5 and 6: governance
Theory: chain-of-thought, Tree of Thoughts, parameters (such as temperature) by task type.

- [ ] Prompt and model version stored in Git, with version pinning
- [ ] Canary between two prompt versions
- [ ] Rollback

### Weeks 7 and 8: incidents
- [ ] Break things on purpose: failing ingestion, an outdated document, a prompt that makes things worse, throttling (429)
- [ ] Detect each one with an alarm
- [ ] One post-mortem per incident
- [ ] Design the incidents as two groups: A (the cause is visible in the TRACE and logs) and B (the cause is only visible inside a stage), checked by hand before use. They become the test bed for Elias

### Weeks 9 and 10: security
- [ ] A document with a hidden prompt injection, and the guardrail that stops it
- [ ] Least privilege in IAM
- [ ] Audit logs

### Weeks 11 and 12: agents
- [ ] Investigation agent v0, offline on result files (design and criteria: D23); v1 live after it
- [ ] Agent or script? For each task, use the checklist (complexity, value, risk of the capabilities, cost of errors) and move to code what a script can decide; the agent keeps only what code cannot reach. Decide with the v0 numbers (agent against `fact_ranks`: tokens, seconds, cost) and record it as a decision. It is also a post, after the chapter on what an agent is.
- [ ] Sal (judge) and Elias (support) with human in the loop
- [ ] Minimum permissions per agent
- [ ] A trace per step and a cost cap
- [ ] Elias in shadowing on the A and B incidents: read-only, we watch whether he escalates from the TRACE to traces only when needed (and not when the TRACE is enough). Success criteria are written before the run. Only after that does he decide alone

## What already exists

| Item | Where |
| --- | --- |
| Pipeline, TRACE, `source_prefix` filter | `modules/knowledge_base_query/`, [pipeline.md](pipeline.md) |
| 23-question evaluation set and two baselines | `scripts/rag/eval/`, [eval-baseline.md](eval-baseline.md) |
| Sal: rules judge, LLM groundedness judge, metrics | [`agents/sal/`](../../agents/sal/) |
| Design of the investigation agent | [agent-design.md](agent-design.md) |
