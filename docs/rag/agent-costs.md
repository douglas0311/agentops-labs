# Agent and model costs

Living document. It records what each part of the project costs, how we know, what limits exist, and which decisions about cost are still open. Every figure says where it comes from. First entry: 2026-12-30.

## Why this document exists

Every agent that calls a model adds a cost line. Today there are the RAG, Sal and Tomás (the investigation agent; its code name is `investigator`); Elias will be next. Costs will grow with each one, and some day a budget will force a choice. The choices have to be written down before they are needed.

## How we read the bill

| Question | Where we look | Notes |
| --- | --- | --- |
| How much this month, by service | Cost Explorer, group by `SERVICE` | Data can lag up to 24 hours. The current month is marked as estimated. Days are UTC days |
| Tokens and price of a model | Cost Explorer, filter one service, group by `USAGE_TYPE`, metrics cost and usage quantity | Cost divided by quantity gives the real price per million tokens |
| Budget status | AWS Budgets | Read-only |

Each Cost Explorer API call costs about 1 cent. Check weekly, not constantly.

**Price check (2026-12-30).** Claude Haiku 4.5 through the `us.` inference profile was billed at about **$1.10 per million input tokens and $5.50 per million output tokens** in December, which matches the table in `agents/investigator/tools/run_criteria.py`. On 2026-12-29 and 2026-12-30 only the investigator used Haiku, and the runner's estimate matched the bill: $0.2617 against $0.2617, and $0.5677 against $0.5678.

## Ledger: December 2026 up to the 30th

Total **$3.84** (estimated month, Cost Explorer).

| Part | Model | USD | How it is attributed |
| --- | --- | --- | --- |
| RAG (system under test) | Nova Pro, Nova Micro, Titan Embed V2 | 1.25 | By usage type: certain |
| Sal (judge) | Claude Haiku 4.5 (primary), Claude Sonnet 4.6 (second opinion, D13) | about 1.35 | **By elimination**: all Haiku minus Tomás, plus all Sonnet |
| Tomás (investigation agent, code name `investigator`) | Claude Haiku 4.5 | about 0.83 | Runner estimate for four runs; equals the bill on the two days it ran alone |
| Elias | not running yet | 0 | |
| Disk (EBS gp3) | not a model | 0.35 | Billed from 8 to 26 December, not billed since 27 December |
| S3, ECR, VPC, Cost Explorer and others | not models | about 0.07 | |

Paul runs outside the lab account and does not appear in this bill.

## Budgets and brakes

| What | Limit | Kind | What it covers |
| --- | --- | --- | --- |
| Budget "Monthly Cost Budget Lab" | $10 per month, email when actual cost passes $3.50 | Alert | The whole account |
| Budget "Monthly Sal Judge Claude" | $3 per month, email when actual cost passes $1.50 | Alert | **All Claude models**, not only Sal: it includes Tomás |
| Tomás (`investigator`) | 8 tool calls per case; `--max-cost-usd` per run (1.00 in the criteria runner, 2.00 in the held-out runner) | Brake in code | One run |
| Sal | `--max-calls N` in `run_llm_judge.py` | Brake in code | One run |

**An alert warns; it does not stop spending.** Both alerts fired on 2026-12-30. The only brakes are the ones in code.

## Gaps

1. **No per-agent attribution in the bill.** Sal and Tomás share one service line (Haiku 4.5). We separate them by elimination and by the days each ran. Options to evaluate, not verified yet: tagging per agent through application inference profiles, or cost by IAM principal in the detailed billing report.
2. The budget "Sal Judge Claude" has a misleading name: it counts every Claude model.
3. Dollar figures per run are estimates from token counts. They matched the bill on two days; they are not a guarantee for every day.
4. **Tomás's cost grows with the number of failures.** Once D29 is built he is called for every failed question (at most 3 per run), so a bad run costs more than a good one. The figure of about 1.3 cents per investigated case comes from the estimates of the validation runs (D26); it is an estimate, not a measurement from the bill, and D29 sets a code limit of 25 cents per automatic run.

## Decisions still open (owner: Douglas)

| Decision | Options | Status |
| --- | --- | --- |
| Monthly ceiling per agent | One budget per agent, or one for all Claude and one for Nova | Open |
| What happens when an alert fires | A person reads it and decides (today), or add an automatic brake | Open |
| Brake in code for every agent that calls a model | Required before Elias runs | Open |
| How to attribute cost per agent | Elimination (today), tags, or IAM principal | Open |
| Before Elias runs | Estimate calls per day times tokens, set its budget first | Open |
| Review rhythm | Weekly Cost Explorer check | Open |
| Rename the Sal budget | "All Claude" or one per agent | Open |

When one of these is decided, it gets its own entry in `decisions.md` and this table points to it.

## Log

- 2026-12-30: document created; December ledger; Haiku price verified against the bill.
- 2026-12-30: D29 (handoff from Sal to Tomás, case in Jira) added as a cost driver; see gap 4.
