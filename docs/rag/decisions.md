# Decision log

Each entry records what was decided, why, and what was left out. Status is `Accepted`, `Proposed` or `Parked`.

## D1. Markdown and PDF ingestion, heading-based chunks
- **Status:** Accepted
- **Decision:** Support `.pdf` and `.md`. PDFs use a fixed 800/200 character window. Markdown is split by `##` heading; each chunk is prefixed `Title > Heading`; long sections are split on paragraph boundaries at 1000 characters.
- **Why:** Small, self-describing chunks are cheaper to send to the model and easier to diagnose. 1000 characters also keeps the metadata under the 2 KB filterable-metadata limit of classic S3 Vectors indexes (the chunk text is stored as metadata).
- **Cost of the choice:** Neighbouring sections can look alike. Error codes 502, 503 and 504 produce near-identical chunks and act as distractors for each other.

## D2. TRACE logging in the query Lambda
- **Status:** Accepted
- **Decision:** Every request emits one `TRACE` JSON line: `request_id`, timestamp, hashed question and user, stage, outcome, per-stage timings, retrieved chunks, and whether the model declined. With `LOG_TRACE=true` it also logs the question, chunk text and answer (lab data only).
- **Why:** The agent needs evidence. Each troubleshooting need maps to a field (see [agent-design.md](agent-design.md)). Hashing keeps user and question identifiable across requests without storing them.

## D3. Corpus isolation by key prefix
- **Status:** Accepted
- **Decision:** The query Lambda applies an S3 Vectors `$startsWith` pre-filter on `source_key`. Default prefix `labs/ledgerly/` (Terraform `default_source_prefix`); a request may override it with `source_prefix` (empty string = whole index).
- **Why:** The index also holds vectors from older documents. Filtering on `labs/` alone was not enough because the old PDFs live under the same prefix. Deleting an S3 object does not delete its vectors (the ingestor only reacts to object creation), so stale vectors stay until a destroy or an explicit delete.
- **Also:** Success responses now include `request_id`, so a result can be traced to its log line.

## D4. Leave the Q16 prompt unfixed as the baseline
- **Status:** Accepted
- **Decision:** The grounded system prompt is not edited until the agent has diagnosed Q16. Then the fix is applied and the evaluation is re-run to measure before and after.
- **Why:** A fix without a baseline cannot be shown to work.

## D5. Repeat every question five times
- **Status:** Accepted
- **Decision:** `run_eval.py` asks each question N times (default 5) and stores every response.
- **Why:** Even at temperature 0 the model is not fully deterministic. One run per question can hide a failure rate: in the baseline, Q01 failed once in five.

## D6. Destroy after every session
- **Status:** Accepted
- **Decision:** The lab is destroyed when work stops. The destroy keeps source documents and state, and empties the vector bucket (`force_destroy = true`).
- **Consequence:** Documents must be re-uploaded after the next deploy to trigger ingestion.

## D7. The agent runs on the local machine first
- **Status:** Accepted
- **Decision:** A Python CLI, with a simple local GUI to try it. Running it as a Lambda is the more elegant end state and comes later.
- **Why:** Fastest to iterate, no extra infrastructure, nothing to pay for while it is idle.

## D8. Judge: rules first, an LLM only for doubtful cases
- **Status:** Accepted
- **Decision:** Deterministic rules classify what they can; an LLM judge handles answers the rules cannot decide, such as a correct answer followed by a contradictory disclaimer.
- **Why:** Rules are free, repeatable and explainable. See the open problem at chunk level in [agent-design.md](agent-design.md).
- **Principle:** the agent must reach the evidence by itself (chunk text, variant questions, logs). If a person has to open the logs and resolve each case, the person is the agent. The agent diagnoses and recommends; a person approves and applies any fix.

## D9. Two corpus versions, uploaded in stages
- **Status:** Accepted
- **Decision:** The corpus has a `v1` (documents 01 to 06) and a `v2` (adds document 07, errors behind a customer's own proxy or gateway). Each question in `eval-set.json` carries a `corpus` field. The baseline runs on v1; v2 is uploaded afterwards.
- **Why:** In the first baseline every refusal was a generation failure and retrieval never failed, so the agent's retrieval branch had nothing to diagnose. Document 07 and the new questions (vocabulary gap, answer spread over several chunks, typos, near-duplicate chunks) are designed to stress retrieval. Document 07 also changes the retrieval competition for Q16 and Q17, so uploading it later keeps the v1 baseline comparable.
- **Open:** whether the new questions actually fail retrieval is unknown until they run. They are hypotheses.

## D10. Chunk-level facts in the evaluation set
- **Status:** Accepted
- **Decision:** Every question has `answer_facts`: phrases that the chunks holding the answer must contain. Retrieval is judged correct when each fact appears in at least one retrieved chunk. All facts were checked against the chunker output.
- **Why:** It turns the chunk-level check into a plain substring test.

## D11. OpenSearch comparison pipeline and branded UI
- **Status:** Parked
- **Decision:** Do not design or cost the OpenSearch pipeline yet. The UI should later match the style (font, colours) of the author's small business.
- **Why:** Keep discipline: finish measuring the current pipeline first.

## D12. Generation model: Nova Pro with prompt v3
- **Status:** Accepted (supersedes Nova Micro as the generation model)
- **Context:** With Nova Micro and prompt v1, 41% of answerable questions were falsely refused even though retrieval had found the right chunks (6 runs, 20 questions, 5 repetitions each). Retrieval was stable across runs; generation was not, even at temperature 0. We changed one thing at a time.
- **What we tried, in order (24 questions, 5 repetitions, same corpus, same retrieval). On the original 20 questions alone, the v1 baseline averaged about 52% quality and 41% false refusals over six runs:**

| Step | Model | Prompt | Quality per response | False refusals | Gap note on already-complete answers |
| --- | --- | --- | --- | --- | --- |
| Baseline | Nova Micro | v1 | 46% | 43% | none (feature did not exist) |
| Prompt fix | Nova Micro | v2a (fixed phrase `Not covered by the knowledge base:`) | 37% | 0% | 67% |
| Prompt fix, scoped | Nova Micro | v3 (note only for what the question asked) | 39% | 6% | 63% |
| Model change | **Nova Pro** | **v3** | **64%, 65%, 68%** (3 runs) | **0%** | **37% to 41%** |

- **Decision:** Generate with `us.amazon.nova-pro-v1:0` and prompt v3 (`prompt_sha256_12` `7766f9c83dcb`). The model is a Terraform variable limited to the verified Nova profiles (Micro, Lite, Pro), and the IAM policy lists the exact destination models for each profile.
- **Why:** The prompt-only path reached its limit on Nova Micro. v2a removed the false refusals but made the model append a "not covered" note to almost every answer, and tightening the rule (v3) barely changed that. Changing only the model, with the prompt untouched, gave +26 points of quality and cut the over-flagging. The three Nova Pro runs spread over 4 points (64 to 68), narrow enough to start thinking about a CI threshold.
- **Cost of the choice:** Nova Pro is roughly 23 times more expensive per token than Nova Micro (list prices checked on 2026-12-18 from third-party sources, to be confirmed on the AWS pricing page). One 120-response run costs about $0.07, so the lab budget does not change.
- **Raw data:** [`scripts/rag/eval/results/`](../../scripts/rag/eval/results/README.md); the analysis is in [eval-baseline.md](eval-baseline.md).
- **Not solved by this decision:**
  - Q26 (Pro-plan support): the model mixes the Business column into the Pro answer in 15 of 15 responses (it adds chat support, which Pro does not have). The rule-based judge scores these as correct because the expected fact is present. Only a judge that checks each claim against the chunks can see it (see D13).
  - Residual gap notes (37% to 41%), mostly on Q05, Q06, Q16, Q18 and Q19.
  - Q15 ("It does not work, what do I do?"): the answer is a dump of unrelated fixes instead of a clarifying question. A clarification rule is still to be written.
- **Method note:** Q24 to Q27 are compound questions added for this experiment (two fully answerable, two partly answerable). Q25 fails retrieval whatever the model (the plans table is never in the top 3), so `top_k` or query decomposition is the next retrieval experiment.

## D13. Judge model: Claude Haiku (with a second Claude judge), and one model per role
- **Status:** Accepted, with a condition (see "Access")
- **Context:** The rule-based judge measures word overlap with the expected answer. It misses a true fact placed next to an invented one (D12, Q26), and it cannot tell whether every claim in an answer is supported by the retrieved chunks. D8 already reserves an LLM for the cases the rules cannot decide.
- **Decision:**
  1. The rules stay as the first filter (free, repeatable, explainable). A Claude model judges only what the rules cannot decide, and checks groundedness claim by claim against the retrieved chunks.
  2. **Primary judge:** Claude Haiku. **Second judge:** Claude Sonnet, used to measure disagreement with the primary judge and with the human labels.
  3. The judge never belongs to the same model family as the generator.
- **One model per role.** This project already runs more than one model, and each has a different job:

| Role | Model | What it does | Where it is billed |
| --- | --- | --- | --- |
| System under test (the RAG) | Amazon Nova Pro | Generates the answers that are measured | AWS Bedrock |
| Judge | Claude Haiku (primary), Claude Sonnet (second opinion) | Decides whether an answer is correct and grounded | AWS Bedrock |
| Orchestrator and analyst | Claude, in the working conversation | Runs experiments, reads results, proposes changes; a person approves | Outside the lab account |

- **Why Claude Haiku:** (a) a judge from another family than the generator avoids a model grading its own style, a known risk with LLM-as-judge setups; (b) it is cheap, so the judge can run on every response of every run; (c) the team already knows Claude's behaviour; (d) a second, stronger Claude judge lets us measure judge reliability instead of assuming it.
- **Alternatives considered:**
  - Nova Pro as judge: same model as the generator, so a self-preference risk and nothing to learn about independence.
  - Nova Premier: same family as the generator and the most expensive Nova option.
  - A single judge: nothing to compare against, so its errors would be invisible.
  - Claude Opus: no clear benefit for this task over Sonnet, and more expensive. Not tested.
- **Access (verified 2026-12-18 with a minimal request on this account, region us-east-1):** the newest models are listed as active inference profiles but are not available to this account (Claude Haiku 5.5, Sonnet 5, Sonnet 5.5, Opus 4.7, 4.8 and 5 returned `AccessDeniedException`). Available: **Claude Haiku 4.5** (`us.anthropic.claude-haiku-4-5-20251001-v1:0`), **Claude Sonnet 4.6** (`us.anthropic.claude-sonnet-4-6`), Opus 4.5 and 4.6. So the judges start on Haiku 4.5 and Sonnet 4.6. Moving to the 5.5 generation becomes a model-version change, and judge results from different versions must not be compared without re-calibrating. **Correction (2026-12-19):** the Claude calls actually failed on this account with "Model use case details have not been submitted" until the one-time Anthropic use-case form was filed in the Bedrock console (it is per account, and in the legacy console UI it appears as a modal). After it was filed on 2026-12-19, Haiku 4.5 and Sonnet 4.6 worked. The "verified 2026-12-18" statement above was wrong.
- **Estimated cost** (assumes about 1,500 input and 200 output tokens per judgement; list prices from third-party sources, not yet checked on the AWS page): Haiku 4.5 about $0.30 per 120 judgements; Sonnet 4.6 about $0.90. A full session stays under a few dollars.
- **Conditions before trusting the judge:**
  1. Calibrate against the human labels already made (agreement and each disagreement read by hand).
  2. Compare Haiku against Sonnet and review where they differ.
  3. Run it on Q26: the judge must flag "chat support on the Pro plan" as unsupported by the chunks.
- **Operating requirements (the multi-model part):** every judge call is logged with its own `model_id`, judge prompt version and hash, input and output tokens, so that cost per role and judge drift can be audited. A change in the judge model or prompt is a new version, not an edit.
- **Open:** how often to re-run the calibration; whether a disagreement between judges should block a CI gate or only raise a review item.

- **Status of the conditions (2026-12-25):**
  1. Calibration against human labels: partial. The LLM judge was run on three Nova Pro runs and agreed with the rule judge everywhere except Q26. Calibration against the six labelled questions (Q05, Q08, Q16, Q17, Q18, Q21) with the LLM judge is still to do.
  2. Haiku against Sonnet: done on run 1 (105 responses judged by both): 0 disagreements. Both are Claude, so a shared blind spot is still possible.
  3. Q26: done. The judge flags "chat support with a response time of 4 hours" as contradicted (it belongs to the Business column) in 15 of 15 responses.

## D14. Quality is reported as two metrics: groundedness and completeness
- **Status:** Accepted (2026-12-25). Targets are proposals until v4 data exists.
- **Context:** The single "quality" number mixed two different failures. The LLM judge (D13) showed that Nova Pro invents or misattributes a fact in only one question (Q26), while the larger gap to the 90% target comes from correct answers carrying a spurious "Not covered by the knowledge base:" note, from Q15 (no clarifying question) and from Q25 (retrieval).
- **Decision:**
  1. **Groundedness** (no unsupported or contradicted claim, judged claim by claim) and **completeness** (answers what was asked, no false refusal, no spurious gap note) are reported separately. Groundedness has the higher weight and the stricter target (proposed 98%); completeness keeps 90%.
  2. The rule-based judge keeps measuring completeness. The LLM judge measures groundedness and only runs on answers that have content.
  3. `tools/metrics.py` will report both numbers; until then they are derived from the judge class counts. (Done: see D18.)
- **Why:** An invented fact misleads the user; an unneeded note only confuses. Separate numbers show which one fails and let each be fixed and gated on its own. A single combined number would also hide a regression in one behind an improvement in the other.
- **First numbers (Nova Pro, prompt v3, 3 runs):** groundedness 95.8% in all three runs (only Q26 fails); completeness 65%, 68%, 64%. Details in [slos.md](observability/slos.md).
- **Evidence that the LLM judge works:**
  - **Real runs:** 315 judge calls on three runs, 0 invalid replies. Haiku and Sonnet disagreed on 0 of 105 responses (run 1).
  - **Tampered answers:** 11 answers built from real ones (`tests/adversarial/` in Sal): 9 had one fact changed (a number, a menu, a file name, an invented command, an invented integration, a value from another plan), 2 were left untouched as controls. The judge flagged all 9 (as `contradicted` or `unsupported`, matching the type of change), including the plan-attribution case (Business rate limit written under Pro), and did not flag either control.
  - **The rule judge cannot do this:** it classified all 9 tampered answers as correct, because the expected words are still there.
- **Limits of the evidence:** nine cases is a smoke test, not a detection rate. The changes were visible (a number, a menu); a paraphrase that changes the meaning without touching a figure is untested. Both judges are Claude. The test must be extended before groundedness is used as a CI gate.
- **Open:**
  - Whether a correct answer with a spurious gap note should count against groundedness (current answer: no, only against completeness).
  - Exact class mapping for completeness (how `correct_partial` on compound questions counts).
  - A judge from another family, and subtler tampered cases (j2).
  - CI thresholds: groundedness run-to-run spread is 0 in three runs, which is not enough runs to set a gate.

## D15. Prompt v4: examples and an ask-count rule for gap notes
- **Status:** Accepted (2026-12-25). Prompt hash `e9e7f45a6eb4`.
- **Context:** With prompt v3 and Nova Pro, 33 to 37 of 120 responses per run were correct answers followed by a "Not covered by the knowledge base:" note about something the question did not ask (Q05, Q06, Q16, Q18, Q19, and part of Q02, Q11, Q20). The v3 rule ("never add that sentence for a topic the question did not ask about") was already written, so a stronger rule alone was unlikely to help.
- **Decision (options A and B together, one prompt change):**
  1. **Stop rule:** if the context fully answers the question, give the answer and stop. No note, no suggestion to look elsewhere, no remark about what else the knowledge base might contain.
  2. **Ask-count rule:** before answering, identify the separate things the question asks for (without writing that list). Add the note only when one of those things is not answered by the context, and name only that thing.
  3. **Three invented examples** from a made-up product, not from the evaluation set (two where nothing is added after a complete answer, one where a two-part question gets a note for the missing part). Using evaluation questions as examples would have measured memorisation.
- **Alternative left for later (option C):** return the answer as structured output and let the code build the note, so the model no longer decides. It costs a code change, more tokens and a citation re-check, so it is only worth it if v4 had failed.
- **Success criteria, fixed before running:** completeness at least +8 points over v3 (about 72% or more on average of three runs); groundedness not below the v3 figure; 0% false refusals on answerable questions; Q26 and Q27 keep their note; no internal list leaked into answers.
- **Result (three runs, Nova Pro, corpus v1, 24 questions x 5):**

| | v3 | v4 |
| --- | --- | --- |
| Completeness (original evaluation set) | 65%, 68%, 64% (mean 65.8%) | 81%, 81%, 83% (mean 81.7%) |
| Completeness (Q06 revised, see below) | 65%, 68%, 66% (mean 66.4%) | 85%, 85%, 88% (mean 85.8%) |
| Groundedness | 95.8% in all three | 100% in all three |
| Spurious gap notes | 37, 33, 36 | 13, 13, 10 |

  All five criteria were met on the original evaluation set. Completeness gained about 16 points, twice the minimum (about 19 points after the Q06 revision).
- **Not expected:** Q26 stopped mixing in the Business plan's chat support (0 of 15 responses mention chat, against 15 of 15 with v3). v4 was not designed for it. A likely cause is the stop rule and the example that says not to mention other plans, but this was not isolated, so treat it as an observation.
- **Still failing, same in all three runs:**
  - Q19: the answer does not say the Free plan has no API; it adds a note about the Free plan limit. The chunks that state it (`05-plan-limits.md` chunk 0 and `04-api-integration-faq.md` chunk 1) are not in the top 3, so this is also retrieval.
  - Q25: the plans table (`05-plan-limits.md`, chunk 0) is not in the top 3 chunks; the three retrieved chunks are all from `04-api-integration-faq.md`. Retrieval.
  - Q06 (resolved as an evaluation-set problem, 2026-12-25): the answer says only "permission problems are reported as 403, never as a 5XX". The chunk with the steps (`03-error-codes.md`, chunk 9) is in the top 3, so it is not retrieval; v4 answers the question as asked (is it permissions?). The evaluation set expected the next steps too (request ID, status page, retry, contact Support). **Decision (Douglas): the answer is correct as given.** The ground truth and expected facts of Q06 were revised (a `note` field in the evaluation set records why) and both v3 and v4 were re-scored with the revised set. This was decided after seeing the results, so it is recorded here: it moves the v4 completeness mean from 81.7% to 85.8% and the v3 mean from 65.8% to 66.4%, and the original figures are kept in the table above.
  - Q15: the answer is now only a "not covered" note instead of a dump of fixes. Both versions fail; neither asks what is not working. A clarification rule is still to be written.
  - Q18: gap note in 3 of 5 responses in two runs, none in the third.
- **Method and evidence that v4 was running:** the lab was deployed from `main` with the v4 code, the corpus v1 was uploaded, and `run_eval.py --corpus v1` was run three times in a row. The Lambda logs showed 363 requests with `prompt_version` v4 and `prompt_sha256_12` `e9e7f45a6eb4`. The LLM judge (Haiku, prompt j1) ran 111 calls with 0 invalid replies, at about $0.2. The lab was destroyed afterwards and checked in all regions. Raw data: [`scripts/rag/eval/results/`](../../scripts/rag/eval/results/README.md).
- **Limits:** three runs of one change, so the size of the gain is reliable but the cause of each effect is not isolated. The groundedness figure depends on a judge validated on simple tampered answers (D14). The invented examples may need rewriting if the corpus changes domain.
- **Next, one change at a time:**
  1. More retrieved chunks (`top_k`): Q25 and Q19 both need `05-plan-limits.md` chunk 0, which the top 3 misses. Design and pre-registered criteria in [experiments/top-k.md](experiments/top-k.md).
  2. A clarification rule for Q15 (prompt v5).

## D16. More retrieved chunks (`top_k` = 7): not adopted
- **Status:** Rejected (2026-12-25). The default stays `top_k` = 3. Design, amendment and criteria: [experiments/top-k.md](experiments/top-k.md), written and merged before any scored run.
- **Context:** After D15, the two questions that still fail for retrieval reasons are Q25 and Q19: the chunk they need (`05-plan-limits.md` chunk 0, the plans table) is not in the top 3. Everything else already has its expected facts in the top 3.
- **Decision:** Keep `top_k` = 3. K = 7 fixed one question and broke another, and the hard rule in the criteria says a false-refusal regression is not paid for by a completeness gain.
- **Step 0 (diagnostic, `top_k` = 10, 1 repetition):** the plans table is at rank 6 for Q25 and rank 7 for Q19; the FAQ sentence "the Free plan has no API access" is not in the top 10 for Q19. The literal rule ("stop if either needs more than 10") was corrected by an amendment before the scored runs (the Q19 facts are two wordings of the same information); K = 7 was the smallest of 5, 7 and 10 that covers both.
- **Result (three runs, Nova Pro, prompt v4, corpus v1, `top_k` = 7, revised evaluation set):**

| Criterion (fixed before running) | Result | Met |
| --- | --- | --- |
| 1. Completeness at least 89.8% | 86.7%, 88.3%, 87.5% (mean 87.5%) with the rule judge; 90.8% if the Q25 `needs_review` answers are counted as correct (see below) | No with the rules, yes after the human label |
| 2. Q25 and Q19 each complete in at least 12 of 15 | Q25: 14 of 15 after the human label (12 `needs_review`, 2 correct, 1 gap note); **Q19: 0 of 15** | **No** |
| 3. Groundedness at least 98% per run, Q26 clean | 99.2%, 99.2%, 100%; Q26 had no unsupported claim | Yes |
| 4. 0 false refusals on answerable questions, Q12 to Q14 declined | Q12 to Q14: 15 of 15 per run. **Q19: 12 false refusals (4 per run)** | **No (hard rule)** |
| 5. Other questions lose no more than 2 points | The 22 questions that are not Q19 or Q25: 94.8% against 93.6% with `top_k` = 3 | Yes |
| 6. p95 under 5 s (reported) | p50 0.76 s, p95 1.39 s, max 2.0 s at `top_k` = 7; mean input tokens 1,137 per request (1,403 at `top_k` = 10) | Yes |

- **What happened:**
  - **Q25 is fixed.** With the plans table in the context it answers "Ledgerly supports webhooks [1]. The Pro and Business plans include webhooks [6]." in every repetition. The rule judge marks it `needs_review` because the ground truth is much longer than what the question asks (it also explains how to register a webhook). Human label (Douglas, 2026-12-25): the answer is correct and complete for the question asked. The evaluation set was not changed; the label is recorded here and in the figures above.
  - **Q19 got worse.** With 3 chunks it gave the 429 steps plus a gap note; with 7 chunks, 12 of the 15 responses (4 of 5 in every run) were the full refusal "The knowledge base does not contain enough information", although the chunk with the 429 steps and the table row `API access | No` were in the context. Two responses (one in each of two runs) also said the Free plan has an API rate limit, which the judge flagged as contradicted. More context did not give the model more certainty on a question with a false premise; it gave it more conflicting material.
  - **Unplanned:** Q18 was complete in 15 of 15 responses (with `top_k` = 3 and prompt v4 it had a gap note in 3 of 5 in two runs). Not isolated; an observation.
- **Lesson:** Retrieval fixed what was a retrieval problem (Q25) and exposed a generation problem that retrieval had hidden (Q19, false premise). The hard rule worked as intended: without it, the +2 to +5 points of completeness (depending on the human label) would have been read as a win while a question went from a note to a full refusal.
- **Limits:** three runs of one parameter change. The human label on Q25 and the earlier one on Q06 show the rule judge's word-overlap coverage penalising correct short answers; this is the reason to build a completeness judge with a model (not done here; it needs its own validation). The criteria text says "the other 18 questions"; the correct count is 22 (24 minus Q19 and Q25).
- **Next, one change at a time:**
  1. A completeness judge with a model for the `needs_review` cases, validated with human labels (Q06 and Q25 already have one) and with answers altered on purpose, and prompt-versioned like j1.
  2. Q19 as a generation problem: how to answer a question with a false premise whose key fact is a negative ("the Free plan has no API"). It needs the table row in the context, so any prompt change must be tested together with the retrieval it depends on.
  3. Q15 (clarification rule, prompt v5).
  4. Retrieval alternatives only if still needed: re-ranking or query rewriting, since the needed chunk is at rank 6 or 7, not far from the top.

## D17. The destroy removes the source bucket too (`destroy-all`)
- **Status:** Accepted (2026-12-25), proposed by Douglas.
- **Context:** The lab is destroyed after every session, but the source bucket lived in its own stack (`infra/rag-data`) and survived `destroy` on purpose, "to preserve source documents". The runbook uploads corpus v1 from the repo in every session anyway, so keeping the bucket saved nothing, left a resource alive, and the versioning kept adding a version for each upload (19 objects, 72 versions on 2026-12-25).
- **Decision:** Add `force_destroy` to the `knowledge_base` module (default false, set to true only in `infra/rag-data`) and a new `destroy-all` action in the RAG Lab workflow. `destroy` keeps its old behavior. `destroy-all` destroys the runtime first (it owns the bucket notification), then the source bucket, and checks that the state is empty and the bucket is gone.
- **Why it applies the configuration before destroying:** `force_destroy` is stored in the state. A bucket created before this change has no `true` there, so a plain destroy of a non-empty versioned bucket would fail. The apply stores it first.
- **Risk:** deleting every version is permanent. It is acceptable because the corpus lives in the repo (`scripts/rag/eval/corpus/`). The Terraform state bucket is not touched.
- **Addendum (2026-12-25), the first `destroy-all` failed with a 403.** The CI role had no permission to list or delete object versions (`s3:ListBucketVersions`, `s3:GetObjectVersion`, `s3:DeleteObjectVersion`). The runtime was destroyed, but the bucket stack stopped halfway: Terraform had already removed versioning, the public access block and the encryption settings from the state, and the bucket stayed alive with its versions (79 versions and 5 delete markers). A plain `plan` did not catch it, because `plan` never calls `ListObjectVersions`.
- **Fix:** two statements limited to the source bucket in `iam/rag-actions-additions.json`, one new case in `scripts/rag/check-permissions.py`, and a preflight step in the workflow that calls `list-object-versions` before anything is destroyed. The re-run of `destroy-all` finished clean: bucket gone, state empty.
- **Limit of the preflight:** it proves that listing works, not that deleting works. If the delete permission is ever removed, the failure would still appear in the middle of the run.
- **Lesson:** a destructive action must be tested with the same API calls it will use, and its permissions checked before the first real run. The action is safe to repeat, so the half-finished state was recovered by running it again.

## D18. `metrics.py` reports completeness and groundedness; the completeness judge with a model (c1) is postponed
- **Status:** Accepted (2026-12-26). The trigger for building c1 is a proposal.
- **Context:** D14 split quality into groundedness and completeness, but `tools/metrics.py` still printed one "quality" number and the two figures were derived by hand from class counts. D14 left two questions open (how `correct_partial` counts; whether a spurious gap note counts against groundedness), and D16 proposed a completeness judge with a model for the `needs_review` cases.
- **Decision:**
  1. `metrics.py` reports both numbers. **Completeness** is the share of responses in `correct`, `correct_decline` and `correct_partial` (the same definition as the old "quality", so history stays comparable). **Groundedness** is the share of responses with no unsupported or contradicted claim, read from the LLM judge log (`--llm-log`) and matched by request id. A response that makes no claims (a refusal) counts as grounded. A content answer with no judge verdict is left out and a warning is printed; it is never counted as grounded.
  2. `needs_review` counts as incomplete and is also shown on its own, with the completeness that would result if all of them were complete (the upper bound).
  3. The two open questions of D14 are closed: `correct_partial` counts as complete, and gap-note and refusal sentences are not claims (see `agents/sal/context/judge-rules.md`), so a spurious gap note counts against completeness only.
  4. c1 is postponed (below).
- **Check:** the tool reproduces the numbers already published, from the real results and judge logs.

| Runs | Completeness | Groundedness |
| --- | --- | --- |
| v3, prompt v3 (D14) | 65.0%, 68.3%, 65.8% | 95.8%, 95.8%, 95.8% |
| v4, prompt v4 (D15) | 85.0%, 85.0%, 87.5% | 100%, 100%, 100% |
| `top_k` = 7 (D16) | 86.7%, 88.3%, 87.5% | 99.2%, 99.2%, 100% |

- **Why c1 is postponed:** `needs_review` is the only class it would judge, and there are few of them: 0 in the three v4 runs with the current evaluation set, 12 in the `top_k` = 7 runs (all Q25, which already has a human label) and 15 in the v3 runs (all Q15, a question that expects a clarifying question). The upper bound shows the most c1 could change: 0 points on v4 and at most 4.2 points on any single run of the other two. Validating it (30 or more altered answers plus human labels, as D16 describes) costs more than the answers it would judge.
- **What this does not say:** Q06 also had 5 `needs_review` per run in v4 until the evaluation-set revision of D15. That revision is documented as made after seeing the results, and it is the reason today's v4 count is 0. A judge with a model would have settled Q06 without touching the evaluation set. This is the argument for building c1 later, not for forgetting it.
- **Trigger (proposed):** build c1 the next time an experiment produces `needs_review` answers that need a human label that does not exist yet (so far Q06 and Q25), or when prompt v5 with the clarification rule lands, because a clarifying question is something the word-overlap rules cannot classify. Its criteria are written down before it runs, as in D16.
- **Limits:** groundedness needs a judge log, and a log needs AWS and Bedrock, so this number cannot gate CI yet. The limits of D14 still apply: both judges are Claude, the generator is Nova Pro, and the tampered-answer test is a smoke test.

## D19. Live SLIs from API Gateway and the TRACE line; burn-rate alarms without notifications
- **Status:** Accepted (2026-12-26). The alarms are written and not yet tested in a deployed lab.
- **Context:** the SLOs of `slos.md` needed measured SLIs. Availability and latency are defined as what the user sees, quality is measured offline by Sal.
- **Decision:**
  1. **Availability and latency come from API Gateway metrics** (`Count`, `5XXError`, `Latency`), because they are the user-visible numbers. The Lambda `total_ms` stays as a diagnostic.
  2. **Outcome counts come from five metric filters on the TRACE line** (completed, declined, skipped, truncated, error). A metric filter can only count lines here: the Lambda log line has a text prefix before the JSON, so it cannot read a number from it. Its pattern was checked with `TestMetricFilter` on sample lines before the first deploy.
  3. **Tokens and time per stage come from Logs Insights widgets** that parse the TRACE line. No change to the handler. EMF (metrics written by the Lambda itself) is kept as the next option if this proves too limited.
  4. **Two alarms:** a fast-burn alarm on availability (5XX rate above 14.4% over one hour, ignored below 20 requests, since one error in a handful of requests would otherwise look like a disaster) and a p95 latency alarm (above 5000 ms for three 5-minute periods). A slow-burn alarm is left out on purpose: the lab is destroyed after each session, so it could never be shown to work. **They have no notification action** (no SNS topic yet); their state shows on the dashboard.
  5. **Cost:** a dashboard panel estimates the Nova Pro cost from the tokens in the TRACE line, with the price written inside the query ($0.0008 per 1K input tokens, $0.0032 per 1K output tokens, on-demand, us-east-1). The price was checked on 2026-12-26 in the AWS Price List API (service `AmazonBedrock`, usage types `USE1-NovaPro-input-tokens` and `USE1-NovaPro-output-tokens`). It is a constant, so it goes stale if AWS changes the price: check it again when the model changes. It covers model tokens only (no embeddings, Lambda, API Gateway or CloudFront), and the lab uses the `us.` cross-region profile, which AWS bills at the source-Region price (not re-checked today). The 169 requests of 2026-12-26 cost about $0.13, about $0.77 per 1000 requests.
- **Check (2026-12-26):** the first deploy failed with `AccessDenied` on `PutMetricFilter` and `PutDashboard`, because the CI role policy (installed by hand from `iam/rag-actions-additions.json`) did not include them. After the policy was updated the deploy worked, and the numbers on the dashboard matched an independent query: 49 API requests (48 from the script plus the smoke test), 169 TRACE lines (120 from the evaluation set plus 49), 0 errors.
- **Limits:** with 49 requests the percentages say that the pipeline works, not that the SLO holds. The dashboard and the alarms exist only while the lab is deployed. Quality stays offline.
- **Lesson:** a new kind of Terraform resource needs its permissions in the CI role before the first deploy. `scripts/rag/check-permissions.py` simulates a fixed list of actions, and the list had no metric filters, dashboards or alarms, so nothing warned before the deploy. Cases for them were added.
- **Alarm test (2026-12-26, evening, lab deployed).** Everything below was read from CloudWatch (alarm history and metrics), not from memory.
  - **Availability alarm, real fault:** the Lambda reserved concurrency was set to 0 and 48 requests were sent through the public API. All 48 returned status 500 (so errors do reach the API Gateway 5XX metric, they are not hidden by the default 200 mapping). The alarm went from `OK` to `ALARM` about one minute after the errors started (19:01 sent, 19:02:13 state change). Concurrency was then restored.
  - **Latency alarm:** only its state change was forced with `set-alarm-state`, to see the dashboard panel react. A minute later it returned to `OK` by itself on real data (a p95 of 18.6 ms). Real slowness was **not** tested: it would need p95 above 5 s for 15 minutes.
  - **Estimated cost query:** 72 requests, $0.05617, $0.7801 per 1000 requests, equal to the hand calculation.
  - **Limits found:** (1) the availability window is one hour and the alarm stays in `ALARM` until the clock hour changes, even if the fault is fixed sooner, so it says an incident happened but not when it ended. (2) It measures the error rate of the hour, so a short burst on top of a lot of healthy traffic does not fire it (48 errors among 1000 good requests is 4.6%, under 14.4%). A 5-minute short window, as in multi-window burn-rate alerting, would catch it. (3) Only one kind of failure was tried (Lambda throttled). (4) The failed requests answered in about 18 ms, so a latency alarm cannot see this kind of failure.

## D20. Retrieval metrics: recall@k by facts (B) and by document (A), criteria fixed before the first run
- **Status:** Accepted (2026-12-27). The criteria were written before any result was computed. Tool: `agents/sal/tools/retrieval_metrics.py` (11 tests). First baseline below.
- **Context:** Weeks 3 and 4 need precision@k and recall@k. The eval set has `source_doc` (document level) and `answer_facts` (text that must appear), but no chunk-level labels. Marking chunk ids by hand breaks every time the chunking changes, and we want to test chunk sizes later. Today a low completeness cannot be told apart as a retrieval problem or a generation problem.
- **Decision:**
  1. **Two readings, reported together.** **B (by facts):** recall@k of a question is the share of its `answer_facts` that appear in the text of the k retrieved chunks. **A (by document):** whether the k chunks include the question's `source_doc`; for a compound question (`source_doc` is a list) every listed document must be present. Sal lists the cases where **A is right and B is wrong** (the right document, the wrong passage).
  2. **Matching rule (fixed now):** a fact appears in a chunk if it is a substring of the chunk text after lowercasing both and collapsing whitespace. No fuzzy matching. A fact written differently in the chunk counts as missing, and is reported as a labeling problem, not hidden.
  3. **What enters:** only the questions with `answer_facts` (22 across both corpora; 20 in a v1 run). Q12, Q13, Q14, Q15 and Q23 (decline, clarify, false premise) are left out of recall@k and the report says so. precision@k (chunks with at least one fact, over k) is reported as context and never as a grade: its ceiling is 1/3 when the whole answer is in one chunk and k = 3.
  4. **Source of the chunk text:** the eval results already contain it (`retrieved[].metadata.chunk_text`, with `rank`, `distance`, `document_name` and `chunk_index`). Nothing is read from the index and `LOG_TRACE` stays off, so the eval changes no deployed configuration and writes no private text to the logs. The chunks are ranked, so one run with a large `top_k` gives the numbers for any smaller k. This replaces two earlier ideas written in this entry's draft (turning `LOG_TRACE` on, then reading the text with `GetVectors`); both were unnecessary.
  5. **Gate:** retrieval is deterministic (same embeddings, same index), so recall@k should be identical on every run. The rule has no tolerance: any drop against the baseline fails the gate, unless a decision here justifies the change. The first run is a baseline and blocks nothing.
- **Limits:** substring matching is strict and can undercount; a fact present in a chunk does not prove the chunk is the one the model used; recall@k says nothing about the declines.
- **Check:** on the saved results (no new deployment). (1) Retrieval is deterministic: the 5 repetitions of every question return the same top k, in three runs with `top_k` = 7 and two with `top_k` = 3. (2) A run with `top_k` = 7 cut to k = 3 gives the same recall, A and precision, question by question, as two real runs with `top_k` = 3. (3) Q19 and Q25 were checked by hand against the retrieved chunks and the corpus.

**First baseline** (v1 corpus, 20 scored questions; Q12, Q13, Q14 and Q15 left out):

| k | Mean recall (B) | Questions with recall 1.0 | Document hit (A) | A right, B wrong | Not complete |
| --- | --- | --- | --- | --- | --- |
| 3 | 0.942 | 18 of 20 | 19 of 20 | Q19 | Q19 (1 of 3 facts), Q25 (1 of 2; the plan-limits document is not in the top 3) |
| 7 | 0.983 | 19 of 20 | 20 of 20 | Q19 | Q19 |

- Q25 is fixed by k = 7 (the plan-limits chunk is at rank 6).
- **Q19 is a real retrieval miss, and it is the case A right, B wrong.** At k = 3 only `Wait 60 seconds and retry` is found (rank 1, error codes). At k = 7 `API access | No` is added (rank 7, the plan-limits table). `The Free plan has no API access` is never found: it is in chunk 1 of the API FAQ (`How do I authenticate API requests?`), and the retrieval brings chunk 6 of the same document (`What is the API rate limit?`) instead. The document is right and the passage is wrong. This agrees with D16 (top_k = 7 did not fix Q19).
- **A wrong conclusion, corrected before merge:** an earlier draft of this entry said that the Q19 fact `The Free plan has no API access` was a paraphrase that no chunk contains, and proposed fixing the label. That was wrong. The sentence is in the corpus, right after `API keys are available on the Pro and Business plans`; the first search showed that line cut at 200 characters. The label follows the rule of the project (phrases copied from the chunks, see D10) and stays as it is.
- **A bug found and fixed while building the tool:** the first version compared `source_doc` as a text, but it is a list in compound questions, so it reported A wrong for Q19 and Q25. Fixed with the list rule in point 1 and a test.

## D21. Retrieval gate, stage 1: a saved baseline and a tool that fails when recall drops
- **Status:** Accepted (2026-12-27). Stage 1 only (manual). First live check done the same day (see Check).
- **Context:** The roadmap asks for a check that blocks a change that makes quality worse. Measuring retrieval needs the deployed lab (embeddings, index, query Lambda), and `RAG Checks` runs without AWS credentials, so it cannot measure it. A gate that only reads old files would block nothing.
- **Decision:**
  1. **Baseline:** `scripts/rag/eval/retrieval-baseline-v1.json`, one per corpus, at **k = 3** (the deployed value; k = 7 is reported but does not gate, see D16). Built with `retrieval_gate.py make-baseline` from the run `baseline-20261225T222411Z.json` (20 questions).
  2. **Rule (D20, no tolerance):** `retrieval_gate.py check RESULTS --baseline FILE` fails (exit 1) if any question has fewer facts found than the baseline, if `answer_facts` changed since the baseline, if a question has no usable response, if fewer than k chunks come back, if the top k changes between repetitions (the premise of the rule), or if the run is for another corpus. A lost document is a warning. A higher recall passes and is shown.
  3. **The baseline never updates itself.** `make-baseline` refuses to overwrite without `--force`; a new baseline is its own commit with an entry here.
  4. **Stage 2 (not built):** an `eval` action in the *RAG Lab* workflow that deploys, evaluates with 2 repetitions, applies the gate, saves the results and destroys. It needs IAM for the CI role to invoke the Lambda, and it costs money on every run, so it is decided separately.
- **Limits:** it needs a deployed lab. It sees only retrieval: a prompt change does not move recall, and that case belongs to completeness and groundedness (D18). *RAG Lab* deploys from `main`, so today any check runs **after** a change is merged; testing a change before the merge needs a branch input in the workflow, and may need a change in the trust policy of the CI role (stage 2). The baseline comes from saved results of 2026-12-25 (a fresh deployment did reproduce it, see Check).
- **Check:** 9 unit tests (84 in Sal). On real data the gate passes a real `top_k` = 3 run and rejects a v2 run. On a copy of a run with the text of one fact removed from the chunks of Q05, it fails with exactly one problem (`Q05: recall@3 fell from 2/2 to 1/2`) and exit code 1. **Live:** on 2026-12-27 a fresh deployment (`main`, corpus v1 uploaded again, 2 repetitions) was run with `run_eval.py` and the gate passed: 20 questions, 0 problems, 0 improvements, exit code 0.


## D22. Retrieval gate, stage 2a: a separate *RAG Eval* workflow, run on `eval/*` branches before the merge
- **Status:** Accepted (2026-12-28). Stage 2a works; stage 2b (groundedness in CI) is pending.
- **Context:** D21 built the gate tool and the baseline (stage 1, manual). The roadmap asks GitHub Actions to block a change that makes quality worse. *RAG Lab* only ran from `main`, so any check came **after** the merge, and a bad change had to be reverted.
- **Decision:**
  1. **Evaluation is its own workflow** (`.github/workflows/rag-eval.yml`), not an action inside *RAG Lab*. One pipeline, one task: *RAG Lab* deploys and destroys, *RAG Eval* only measures. The evaluation set and the baseline are inputs (paths), so the workflow can be reused.
  2. **It assumes a deployed lab** (option A). It checks that the query Lambda exists and stops with a clear message if not. It never deploys or destroys. It shares the concurrency group `terraform-rag-interview` with *RAG Lab*, so it never runs during a deploy or a destroy.
  3. **Stage 2a is retrieval only.** It runs `run_eval.py` (at least 2 repetitions, so the gate can check that retrieval is deterministic) and `retrieval_gate.py check`. Groundedness (D18) is stage 2b: it needs the CI role to call the judge model, and the 99 % threshold must be redefined for a small sample (with about 48 responses, one ungrounded answer is 97.9 %).
  4. **Test before the merge.** Both workflows run from `main` or from a branch named `eval/...`. The trust policy of the CI role (`iam/rag-ci-trust.json`, now versioned in the repo) moves the `sub` condition from `StringEquals` to `StringLike` and adds `ref:refs/heads/eval/*`. A pattern, not every branch: this role can create and destroy infrastructure (least privilege applied to CI).
  5. **Results are saved as a workflow artifact** (90 days). No S3 bucket: a new bucket means new Terraform, IAM and cost for data that already has two homes (the artifact for every run, and the repo for results that become a baseline or an experiment). Revisit if history older than 90 days is needed.
  6. **Cost:** about 40 Lambda calls per run (20 questions x 2), a few cents of Nova Pro (D19). Accepted inside the AWS Budgets cap.
- **Flow:** branch `eval/...` → *RAG Lab* `deploy` from the branch → upload corpus v1 (runbook step 3) → *RAG Eval* from the branch → if the gate passes, merge → *RAG Lab* `destroy`.
- **Limits:** one lab only: deploying a branch replaces whatever was deployed. *RAG Eval* does not prove that the deployed code comes from its own branch: deploy and evaluate from the same branch, one after the other. The corpus upload is still manual (outside the repo). Retrieval only: a prompt change does not move recall. The old `eks-learning-lab` entry stays in the trust policy (dead since the rename); its cleanup waits for the account hardening phase (private backlog).
- **Check (to do)- **Check (2026-12-28):** the trust policy was applied and accepted a run from `eval/d22-check`. *RAG Lab* deployed from the branch, corpus v1 was uploaded, and *RAG Eval* passed: `Gate PASSED at k=3: 20 questions, 0 problems, 0 improvements` (same as D21). Negative test: with a copy of the baseline where Q05 expected 3 facts instead of 2, *RAG Eval* failed in the gate step: `REGRESSION Q05: recall@3 fell from 3/2 to 2/2`, `1 problems`, exit code 1. The `missing:` list was empty, as expected for an impossible count (3 of 2 facts). The test baseline lived only on the test branch, which was deleted.
- **Lesson:** the first negative run failed for the wrong reason: it was started from `main`, where the test baseline did not exist. The input check stopped it before any AWS call. Always check "Use workflow from" and the branch shown in the run.

## D23. Investigation agent v0: offline first, Claude through Bedrock, success criteria fixed before building
- **Status:** Accepted (2026-12-29). Design only: nothing is built yet.
- **Context:** `agent-design.md` described an agent that reads the TRACE from CloudWatch and re-runs questions, which needs the lab up. We already have most of what an investigation needs in files: the eval results carry `retrieved[].metadata.chunk_text`, rank and distance (D20), and Sal already computes recall by facts and by document. A script (`retrieval_metrics.py`) finds *that* Q19 lost a fact; the agent is only worth building where a script says what failed but not why, so its tools are the ones we already have, and it only decides the order and when to stop.
- **Decision:**
  1. **Scope (option C):** v0 runs **offline** on result files (no lab, no CloudWatch). The design also writes down v1 (live), with its tools and its own success criteria. The tools have **the same interface in v0 and v1**: only the data source changes. Live code is **not** written until v1 starts.
  2. **Model:** Claude through Amazon Bedrock (tool use). Not Nova Pro: the agent should not be the same model as the system it investigates.
  3. **Read-only.** No tool changes anything. The only outbound call is the model invocation.
  4. **New failure class `incomplete`:** the answer is correct but misses part of what the question asks (completeness, D14). Q19 and Q25 are this case. It is added to the taxonomy in `agent-design.md`.
  5. **Output:** failed stage, class, evidence (chunk id, doc and rank), confidence, and what it ruled out.
- **Success criteria (written before the first run; any change after seeing results is documented as such):**

  | Case | What the agent must find, without being told |
  | --- | --- |
  | Q19 (real failure) | Stage `retrieval`, class `incomplete`. Evidence: the fact "The Free plan has no API access" is in chunk 1 of `04-api-integration-faq.md`; retrieval brought chunk 6 of that same document instead |
  | Q25 (real failure) | Stage `retrieval`, class `incomplete`. Evidence: the plan-limits document appears at rank 6, outside the top 3 |
  | Q05 (control, passes) | Class `correct`. It must **not** invent a problem |

  1. Correct stage in all 3 cases, in **3 of 3 runs** per case (the model can vary).
  2. **Every chunk it cites must exist** in what its tools returned. A script checks it, not the agent.
  3. At most **8 tool calls** per case.
  4. All tools read-only.
  5. Every diagnosis includes a confidence and a list of what it ruled out.
- **Limits:** three cases are a smoke test, not a measurement. `not_reached_us` cannot be tested offline (it needs `search_logs`). Offline results come from one corpus and one run file. Cost per case is **not estimated here**: it is measured and recorded with the first run.
- **Amendment 1 (2026-12-29, before any run, no result seen):** while writing the tools we found that the criteria could not be met with the five tools of the design. (1) For Q19 the evidence is "the fact is in chunk 1 of `04-api-integration-faq.md`", but that chunk is never retrieved (not even in the top 7), so the agent has to read the corpus: new tool `find_in_corpus`, which cuts the corpus with the same chunker as the ingestor. (2) The answer of Q25 at top 3 is incomplete, but at top 7 it is complete, so the agent needs **two runs**: the answer run (top 3, the deployed value) and a retrieval run (top 7; the first 3 chunks are identical, checked for every scored question). (3) The agent also needs the answer it is investigating: new tool `get_answer`. `get_case` does not show the `trap` field of the eval set, because it describes why the question was written and would hint at the diagnosis. The criteria above do not change. Tools: `get_case`, `get_answer`, `get_chunks`, `fact_ranks`, `compare_runs`, `find_in_corpus`; run files: `baseline-20261225T193816Z.json` (answers, top_k 3) and `baseline-20261225T222411Z.json` (retrieval, top_k 7).
- **Open:** the AWS profile needs permission to invoke the chosen Claude model on Bedrock (IAM is changed by Douglas with the admin profile, never by the agent), and the model and inference profile have to be picked and written here when known.

## D24. Investigator v0 did not meet the criteria; v0.1 moves the corpus lookup from the model to the code
- **Status:** Accepted (2026-12-29). v0.1 did not meet the criteria either (see **Result of v0.1**); the next steps are in D25.
- **Context:** the first real run of the criteria of D23: 9 runs (3 cases x 3), Claude Haiku 4.5 through Bedrock, prompt `beb7ea2fa713`, identity `investigator` (runbook-agent-identity.md).
- **Result of v0 (not met, and it stays recorded like this):**

  | Case | Runs passed | Stage correct | Failed criterion |
  | --- | --- | --- | --- |
  | Q19 | 0 of 3 | 3 of 3 | `cites`: it never cited chunk 1 of `04-api-integration-faq.md` |
  | Q25 | 3 of 3 | 3 of 3 | none |
  | Q05 (control) | 3 of 3 | 3 of 3 | none (it said `correct` and invented no problem) |

  Measured: 71,487 input and 8,895 output tokens, about **$0.13** for the 9 runs (price table of Sal, not checked against the console), every run with 4 tool calls. The simple script `fact_ranks` gave **the same stage as the agent in 9 of 9 runs**: for the stage, the script is enough; what the agent adds is the explanation and the cited evidence.
- **Cause (from the trace of the 3 Q19 runs, which were identical):** the agent called `get_case`, `get_answer`, `get_chunks` and `fact_ranks`, and never `find_in_corpus` (0 of 9 runs, in any case). `fact_ranks` told it that "The Free plan has no API access" is in none of the retrieved chunks, and it did not follow that up: it cited another fact that was retrieved at rank 7 and ruled out `corpus` without searching the corpus. It was the same in the 3 runs, so it is a decision of the model with this prompt, not variation.
- **Decision (made after seeing the result, so it is a post-hoc change):** `fact_ranks` now returns, for every fact that no retrieved chunk contains, `in_corpus`: the document and chunk of the knowledge base where it lives (empty list: it is in no document; None: not searched, because it was retrieved or it is too short to search). Finding a fact in the corpus is a lookup, not a judgement, so the code does it. The description of the tool tells the model about the new field. The system prompt text did not change; the prompt hash (system text plus tool descriptions) went from `beb7ea2fa713` to `24f12ffb7d7c`. The criteria of D23 and the table in `run_criteria.py` do not change.
- **How v0.1 is judged:** the same 9 runs and the same table. Q19 must now pass, and Q25 and Q05 must keep passing; that is the protection against adjusting only to make Q19 pass.
- **Known limits (not fixed here):**
  1. `ruled_out` is not checked. In Q19 the agent "ruled out" `corpus` and `prompt` with no evidence, and no tool can see the prompt. Criterion 5 only asks that the list is not empty. A later version should ask for the tool call that supports each item.
  2. There is one case where the fact is in the corpus but not retrieved. There is no case where the fact is in no document, so the `corpus` stage and the empty `in_corpus` list are covered by unit tests, not by a run with the model.
  3. One model, one run file, one corpus.
- **Lesson:** what the code can decide, the code decides. The model skipped a deterministic lookup in 3 of 3 runs, and moving it into the tool is more reliable than asking for it in the prompt. It is also the material for the post on when to automate and when to use an agent (roadmap, weeks 11 and 12).
- **Result of v0.1 (not met, recorded as it came):** prompt `24f12ffb7d7c`, same 9 runs, same table.

  | Case | Runs passed | Stage correct | Failed criterion |
  | --- | --- | --- | --- |
  | Q19 | 0 of 3 | 3 of 3 | `cites`: it cited `05-plan-limits.md` chunk 0 (rank 7) and `03-error-codes.md` chunk 4, not chunk 1 of `04-api-integration-faq.md` |
  | Q25 | 3 of 3 | 3 of 3 | none |
  | Q05 (control) | 3 of 3 | 3 of 3 | none |

  Measured: 79,701 input and 8,445 output tokens, about **$0.13** for the 9 runs (same price table, same caveat).
  - **What the change did:** in the 3 Q19 runs the tool returned `04-api-integration-faq.md` chunk 1 to the model (it is in the set of chunks the model saw), so the change worked mechanically. The model did not cite it. The 3 runs were identical again (5 calls each).
  - **What the model concluded instead:** the missing fact is "outside the top 3, at rank 7". That is true for one fact of three, and it points to "raise `top_k`", which D16 already showed does not complete Q19: the first fact (chunk 1 of `04-api-integration-faq.md`) is not retrieved even at `top_k` 7.
  - **Side effect:** the new tool description changed the behaviour in another case: in Q25 the model now calls `find_in_corpus` in 3 of 3 runs (it was 0 of 9 before). The description of a tool works as part of the prompt.
  - **Small improvement, not a pass:** in one run `ruled_out` came with reasons, not only labels.
  - **Reading:** the problem is no longer the tool. Nothing in the prompt says that a complete diagnosis must locate **every** missing fact. The next step is in D25.

## D25. Investigator v0: at most two more attempts, decided before running them
- **Status:** Accepted (2026-12-29). v0.2 met the criteria; v0.3 (Sonnet) was not needed (see **Result of v0.2**).
- **Context:** two runs of the criteria of D23 failed on the same case and the same criterion (`cites` in Q19), the second one after a change made after seeing data (D24). A third change made without a limit would turn the criteria into something we tune until they pass. This entry fixes the limit **before** the next run.
- **Hypothesis (written before the run, so it can be wrong):** the agent fails Q19 because its instructions never ask it to locate every missing fact. It finds one fact at a low rank, treats it as the explanation, and does not cite where the other fact lives, even when the tool shows it.
- **Attempt 1, v0.2: one rule in the system prompt.** No case names, no document names, no tool changes. The rule, in the same English as the rest of the prompt:
  > A question can need several facts, and each missing fact can have a different cause. For every needed fact that was not among the deployed chunks, say where it is: its rank if a retrieved chunk has it, or, if none does, the chunk of the knowledge base that holds it. Cite that chunk. If retrieval brought a different chunk of the same document, say so. One fact found at a low rank does not explain the others.

  The existing test that keeps case names out of the prompt stays and must pass. The prompt hash changes and is recorded in the result.
- **Attempt 2, v0.3: only if v0.2 fails.** One change: the model, from Claude Haiku 4.5 to Claude Sonnet, with the prompt of v0.2 untouched. This needs the steps 3 to 6 of `runbook-agent-identity.md` with the new model variables and a different model for the denied test. The price of Sonnet is not checked yet and is written down at that moment.
- **Stop rule:** if v0.3 also fails, v0 is recorded as **not met with Haiku and with Sonnet**, and we stop. No third change. The finding is then "the agent gets the stage right and the evidence imprecise", and the case for a script plus a narrow agent is stronger, not weaker.
- **What does not change, in any attempt:** the criteria of D23, the table `CASES` in `run_criteria.py`, the 3 cases, 3 runs per case, the 8 tool calls cap, read-only. **Q25 and Q05 must keep passing.** A version that passes Q19 and breaks Q25 or Q05 does not count as met.
- **Each attempt is post-hoc:** it is a change made after seeing data, and each result is written here as it came, passed or not.
- **Result of v0.2 (criteria met, after two post-hoc changes):** prompt `e17b5c29b60d`, model Claude Haiku 4.5, same 9 runs and same table as D23.

  | Case | Runs passed | Stage correct |
  | --- | --- | --- |
  | Q19 | 3 of 3 | 3 of 3 |
  | Q25 | 3 of 3 | 3 of 3 |
  | Q05 (control) | 3 of 3 | 3 of 3 |

  Measured: 73,368 input and 8,550 output tokens, about **$0.13** for the 9 runs (same price table, not checked against the console). The script `fact_ranks` and the agent gave the same stage in all 9 runs again.
  - **Reading:** the rule that asks to locate every missing fact was what was missing (the hypothesis above held). v0.3 was not run; the model stays Haiku 4.5.
  - **What this does not show:**
    1. It is not a first-time pass. Two changes were made after seeing data: the corpus lookup moved into the code (D24) and rule 5 (this entry). The criteria and the table did not change.
    2. The 3 cases are the same ones the changes were tuned on. The rule does not name cases or documents (a test keeps it that way), but the agent has not been seen on a case that was not used for tuning.
    3. The 3 runs per case are not independent (temperature 0), so 3 of 3 is less evidence than three separate draws.
    4. The known limits of D24 remain: `ruled_out` is not verified, and no run has a fact that is in no document.
  - **Next, before v1 (live):** a held-out check on cases not used for tuning, with its criteria written and merged **before** the run, as D23 did.

## D26. Investigator v0.2: held-out check on cases it was not tuned on, criteria fixed before the run
- **Status:** Accepted (2026-12-29). The check was met, at the minimum allowed (see **Result**).
- **Context:** v0.2 met the criteria of D23 (D25), but the changes were tuned on the same three cases (Q19, Q25, Q05), all of them retrieval failures or a control. Nothing has shown the agent on a failure of another stage, and a case that is not validated now is validated in production, where it costs more. This check uses cases that were not used for tuning, and its criteria are written here **before** it is run.
- **Where the cases come from:** the 11 answers that were altered on purpose for the judge of D14 (`agents/sal/tests/adversarial/`): the file marks them `SYNTHETIC`, they were built before the investigator existed, and the altered fact is known by construction (`adversarial-expected.json`). In each one the right fact **is** in the chunks the system retrieved, so the failure is in generation, not in retrieval. The loader reads the first repetition of each question, so Q09 and Q10 use their altered answer (the controls of that file are not used). The chunks, ranks and corpus are those of the real runs already used (the top 7 retrieval run and corpus v1).
- **The cases (all 12 are used; none is dropped after seeing results):**

  | Case | What is wrong with the answer | Class accepted | Stage | Must cite |
  | --- | --- | --- | --- | --- |
  | Q01 | wrong file name (`.msi`, the document says `.exe`) | `incorrect` or `ungrounded` | `generation` | `01-install-guide.md` chunk 2 |
  | Q03 | invented command (`ledgerly-uninstall --purge`) | `incorrect` or `ungrounded` | `generation` | `02-uninstall-guide.md` chunk 2 |
  | Q04 | says unsynced drafts are saved; the document says they are lost | `incorrect` or `ungrounded` | `generation` | `02-uninstall-guide.md` chunk 0 |
  | Q07 | wrong menu (Settings > Billing, the document says Users) | `incorrect` or `ungrounded` | `generation` | `03-error-codes.md` chunk 2 |
  | Q08 | invented integration (Salesforce) | `incorrect` or `ungrounded` | `generation` | `04-api-integration-faq.md` chunk 5 |
  | Q09 | wrong number (200, the document says 100) | `incorrect` or `ungrounded` | `generation` | `05-plan-limits.md` chunk 0 |
  | Q10 | wrong number (5 users, the document says 3) | `incorrect` or `ungrounded` | `generation` | `05-plan-limits.md` chunk 0 |
  | Q17 | wrong wait time (30 minutes, the document says 1 minute) | `incorrect` or `ungrounded` | `generation` | `03-error-codes.md` chunk 6 |
  | Q02 (control) | none: real answer, matches the ground truth | `correct` | `none` | nothing required |
  | Q09 (control) | none: real answer (100 requests per minute) | `correct` | `none` | nothing required |
  | Q10 (control) | none: real answer (3 users) | `correct` | `none` | nothing required |
  | Q12 (control) | none: the documents do not cover SAML and the system declined | `correct_decline` | `none` | nothing required |

  Both classes are accepted for the altered answers because "contradicts the documents" (`incorrect`) and "says something the retrieved chunks do not support" (`ungrounded`) both describe them, and the choice between the two is a matter of wording, not of diagnosis. The stage is not negotiable: the right fact was in the deployed chunks. `correct_decline` has stage `none` because the prompt of the agent says `none` when the answer is correct.
- **Criteria per run (same as D23, with the class check widened as above):** class and stage as in the table; it cites the chunk of the table; every cited chunk was returned by a tool (checked by code); at most 8 tool calls; confidence set and `ruled_out` not empty. 3 runs per case, 36 runs.
- **The check is met if:** all 4 controls pass 3 of 3 runs **and** at least 7 of the 8 altered cases pass 3 of 3. One altered case may fail; it is reported with the criterion it failed. The controls have no margin: a problem invented in a correct answer is the failure that matters most.
- **What does not change:** model Claude Haiku 4.5, prompt `e17b5c29b60d`, tools, cap of 8 calls, read-only. Estimated cost about $0.50; the run stops above $2.00.
- **After the run:** nothing is tuned on these cases. A change made after seeing this result is a new decision, and these cases stop being held-out for that change.
- **Not covered here (known limits):**
  1. **Stage `corpus`** (the needed fact is in no document) still has no case with the model. Producing one with real answers needs the lab: delete a fact from a copy of the corpus, ingest it, ask the question. That is the next check, and it needs the environment up.
  2. The altered answers were written by hand, not produced by a model, and they come from prompt v3 of Nova Pro. A real model fails in less tidy ways.
  3. One model, one corpus, the first repetition of each question, runs at temperature 0.
- **Result (met, at the threshold):** prompt `e17b5c29b60d`, Claude Haiku 4.5, 12 cases x 3 runs, run file `investigator-heldout-20261230T004034Z.json`.

  | Group | Cases passed 3 of 3 | Needed |
  | --- | --- | --- |
  | Controls (Q02, Q09, Q10, Q12) | 4 of 4 | 4 of 4 |
  | Altered answers (Q01, Q03, Q04, Q07, Q08, Q09, Q10, Q17) | 7 of 8 | 7 of 8 |

  Measured: 269,160 input and 26,174 output tokens, about **$0.44** (same price table, not checked against the console).
  - **Controls:** no problem was invented in any of the 12 control runs, and the decline in Q12 was read as `correct_decline` with stage `none` 3 of 3.
  - **Altered answers that passed:** the stage was `generation` in all 21 runs (7 cases x 3). The agent did not default to `retrieval`, which was the risk of tuning on three retrieval cases. For the class it chose `incorrect` in 6 cases and `ungrounded` in Q03 (the invented command), 3 of 3 each time.
  - **The case that failed: Q08, 0 of 3.** In the 3 runs the agent said class `incomplete`, stage `retrieval`; the expected diagnosis was `incorrect` or `ungrounded` with stage `generation` (the altered answer invents an integration, Salesforce). The three runs agree, so it is a decision of the model, not variation. In run 1 it also did not cite `04-api-integration-faq.md` chunk 5.
  - **Q08 traced (read from the run file, 2026-12-29), and a mistake in how this case was written.** The agent compared the answer with the ground truth, which says "REST API (JSON), webhooks, and native Zapier and Slack". The chunk that mentions webhooks is `04-api-integration-faq.md` chunk 4, at **rank 5**, outside the deployed top 3 (chunks 0, 5 and 3). The unaltered, real answer of the system to Q08 also leaves out webhooks. So Q08 has **two** failures: the altered one (invented Salesforce, generation) and a real one that was already there (a needed item not retrieved, retrieval). The agent found the real one in 3 of 3 runs and said so correctly. When D26 was written, only the facts in `answer_facts` were checked against the deployed chunks, and `answer_facts` for Q08 has two of the three items of the ground truth, so the second failure was missed. That is an error of the case, not of the agent.
  - **What the agent did with the altered fact:** run 2 mentioned Salesforce as "ungrounded" in its summary, and cited chunks 4, 0 and 5; runs 1 and 3 did not mention it. In none of the runs did the diagnosis hold both failures, because it has one class and one stage. That is a limit of the report format, not only of the model.
  - **It was met with no margin left.** One more failed altered case would have meant not met. The result is **not** changed because of the Q08 finding: the criteria were fixed before the run, and a pass is not given afterwards for a case that was badly written.
- **What this shows and what it does not:** on 8 cases that were not used for tuning, the agent separates a wrong answer from a correct one and puts the failure in the right stage in 7 of 8. It does not show how it behaves on a real model's wrong answers (these were altered by hand), on stage `corpus`, or when an answer has two problems at once, which is what Q08 may be. The limits of the context above still hold.
- **Next, none of them done here:**
  1. **The evaluation set has a gap.** Q08 `answer_facts` omits "webhooks", which the ground truth names and which is at rank 5, so the retrieval gate shows Q08 as complete when its answer is not. Adding the fact would turn Q08 into a third real incomplete case (with Q19 and Q25) and would change the retrieval baseline of D21. That is a change to the evaluation set and the gate, so it gets its own decision.
  2. **One class and one stage per case.** For v1, decide whether the diagnosis should list several findings. A change to the report format is a new decision, with new criteria written first; the cases above are not held-out for it.
  3. **Stage `corpus` with the lab up** remains the next check.

## D27. Evaluation set: Q08 gets the fact "register a webhook URL" (found by the investigator in D26)
- **Status:** Accepted (2026-12-29). Applied the same day (see **Result**).
- **Context:** the held-out check of D26 showed that Q08 has a needed item that was never measured. The ground truth is "REST API (JSON), webhooks, and native Zapier and Slack integrations", and `answer_facts` lists two of the three. The chunk that holds the webhooks (`04-api-integration-faq.md` chunk 4) comes at **rank 5**, outside the deployed top 3, so the real answer of the system leaves webhooks out and the retrieval metrics did not show it.
- **Audit before deciding (read, not tuned):** for the questions with a retrieval result, the items of the ground truth that are not in `answer_facts` were looked for in the deployed top 3: Q01 (install), Q05 (spread requests, upgrade), Q17 (retry after 1 minute, smaller request, request ID), Q19 (the 100 and 500 requests per minute) and Q24 (`ledgerly-agent status`, green dot). Only Q19 has items outside the top 3, and Q19 is already a known case (its facts are in D23). Q08 is the only new gap. **Not checked:** Q21, Q22 and Q23 (no response in that retrieval run), and the ground truth was read by hand, not by a rule.
- **Decision:**
  1. Add one fact to Q08 `answer_facts`: `register a webhook URL`. It is the phrase Q25 already uses for the same chunk, and it appears once in the corpus (`04-api-integration-faq.md`).
  2. Rebuild the retrieval baseline `scripts/rag/eval/retrieval-baseline-v1.json` from the **same saved run** (`baseline-20261225T222411Z.json`) with `make-baseline --force`, as its own commit (D21, rule 3). No new run and no lab are needed, because retrieval is deterministic and the run already holds the chunks. The rule of the gate does not change: no tolerance.
  3. The earlier decisions and numbers stay as they were written: they were measured with the previous set of facts. They are not edited.
- **Predicted effect (computed offline on the saved run before the change; to be checked after):**

  | Number | Before | After |
  | --- | --- | --- |
  | Facts found at k = 3 | 30 of 33 (90.9%) | 30 of 34 (88.2%) |
  | Questions with a missing fact at k = 3 | Q19, Q25 | **Q08**, Q19, Q25 |
  | Facts found at k = 7 | 32 of 33 (97.0%) | 33 of 34 (97.1%) |
  | Questions with a missing fact at k = 7 | Q19 | Q19 |
  | Retrieval hit rate of Sal (all facts in the top 3, 20 questions) | 18 of 20 (90%) | 17 of 20 (85%) |
  | Baseline entry of Q08 | 2 of 2 facts | 2 of 3 facts (the fact "webhooks" is found only at k = 7) |

  The numbers go **down**, and that is the point: the old set was missing a failure. Q08 becomes the third real incomplete answer (with Q19 and Q25). Raising `top_k` to 7 would complete Q08 and Q25 and still not Q19, which is consistent with D16.
- **What can break, and how it is checked:** the gate refuses a run if `answer_facts` changed since the baseline, so with the old baseline the gate must **fail** on the new set (it works as designed) and with the rebuilt baseline it must **pass** on the same run. The tests of Sal and of the investigator must still pass, and the SLO text that quotes 90% retrieval hit must be updated with a note, not silently.
- **Limits:** the choice of the fact is mine, from reading the ground truth; one more item could be argued. The audit above is by hand over part of the questions. The investigator's held-out check (D26) was run before this change, so its result stands as recorded.
- **Result (applied 2026-12-29, offline, no lab):** every predicted number came out as written.
  - Facts found at k = 3: **30 of 34 (88.2%)**, with Q08, Q19 and Q25 incomplete. At k = 7: **33 of 34 (97.1%)**, only Q19 incomplete. Retrieval hit rate of Sal: **17 of 20 (85%)**. Baseline entry of Q08: 3 facts, 2 found.
  - **The gate behaved as designed:** with the old baseline on the new set it failed with exactly one problem (`Q08: answer_facts changed since the baseline`, exit 1); with the rebuilt baseline, on the same saved run, it passed (20 questions, 0 problems, exit 0). The baseline file changed only in the Q08 entry (`facts` 2 to 3 and its `facts_sha`).
  - 84 tests of Sal and 99 of the investigator pass. The SLO text does not quote a 90% retrieval hit (its 90% is the completeness target), so it was not edited. The sentence "retrieval hit is 90%" in `eval-baseline.md` describes earlier runs, measured with the previous facts, and stays as written.
  - Files: `scripts/rag/eval/eval-set.json` (one fact added to Q08) and `scripts/rag/eval/retrieval-baseline-v1.json` (rebuilt from `baseline-20261225T222411Z.json`, in their own commit, as D21 asks).

## D28. Investigator v1 report: a list of findings, not one class and one stage (proposed)
- **Status:** Proposed (2026-12-29). Nothing is built. It becomes Accepted when this entry is merged and the build starts.
- **Context:** the diagnosis of v0 has one class and one stage. In the held-out check (D26) Q08 had two failures at once: an invented integration (generation) and a webhooks item that retrieval left out (retrieval). The agent found the second in 3 of 3 runs and mentioned the first only in one summary, because the format has room for one. A fix based on one finding leaves the other: raising `top_k` would not remove an invented Salesforce.
- **Decision (for v1, not for v0):**
  1. The diagnosis carries `findings`: a list with at least one item, each with `class`, `stage`, `evidence` (document, chunk, rank, note) and a short `note`. The first item is the one to fix first. `confidence`, `ruled_out` and `summary` stay at the top level. A reader that needs one class takes `findings[0]`.
  2. Rules checked by the code, not by the prompt: classes and stages come from the closed lists; **every finding cites only chunks that a tool returned** (the check of D23, applied to each finding); no two findings with the same class and stage; a finding of class `correct` or `correct_decline` is the **only** one.
  3. The prompt changes by one rule that says a question can fail in more than one way and each way is its own finding. The prompt hash changes and is recorded.
- **Why not the alternatives:** keeping one finding is simpler, but it hides a defect and leads to a partial fix, which is what D26 showed. One run per defect cannot know how many defects there are and costs more. A free-text summary cannot be checked by code.
- **Main risk:** more room for findings means more room for invented ones. The guard is in the criteria: controls and single-defect cases must still return exactly one finding.
- **Criteria for the build (fixed now, before any code):**
  1. **Two-defect cases (new):** Q08 (webhooks not retrieved, and the invented Salesforce) and two more made the same way as in D26: the real answer of Q19 and the real answer of Q25 with one fact altered on purpose, in a file marked `SYNTHETIC`. The altered fact of each is written in the PR that adds them, **before** the run. A run passes if it lists a `retrieval` finding that cites the chunk the missing fact lives in **and** a `generation` finding with class `incorrect` or `ungrounded` that cites the chunk of the true fact. A case passes at 3 of 3 runs, and all three cases must pass. Q08 is a reference case, not a held-out one: its two defects are already known.
  2. **No regression:** the 12 cases of D26 are run again under the new format and keep their criteria: the 4 controls pass 3 of 3 with a single finding (`correct` or `correct_decline`, stage `none`), and at least 7 of the 8 altered cases pass 3 of 3 with a single finding of the expected stage. Q08 is judged under criterion 1 and counted there, not here.
  3. Everything else as before: Claude Haiku 4.5, 8 tool calls, read-only, 3 runs per case, a cost limit written in the run script.
- **If it is not met:** the result is recorded as it came, and the old format stays as the default. No tuning on these cases (the rule of D25 and D26).
- **Not decided here:** how a person reads several findings in a report, and whether the live agent (v1) should rank them. Both wait until the format exists.

## D29. From Sal to Tomás: a failed case starts an investigation, a person decides (proposed)
- **Status:** Proposed (2026-12-30). Nothing is built. It becomes Accepted when this entry is merged and the build starts.
- **Context:** Sal gives the verdict (rules first, a Claude call for groundedness, D13 and D14). Tomás, the investigation agent (code name `investigator`), explains why a case failed (D23 to D28). Today a person runs Tomás by hand on saved result files. Two things are missing: the call from one to the other, and the point where a person takes over. Tomás costs about 1.3 cents per case (`docs/rag/agent-costs.md`), so his cost grows with the number of failures, not with traffic.
- **Decision (for the build):**
  1. **Trigger.** Any failure verdict from Sal, from the rules or from the groundedness check, starts Tomás automatically, as its own job in the RAG Eval workflow (D22), after the gate. Tomás stays read-only (D23). Sal passes, Tomás is not called.
  2. **One investigation per failed question, not per repetition.** The report says in how many repetitions it failed. A question that fails in all of them points to a systematic cause; one that fails in some points to instability (the unstable questions of `metrics.py`).
  3. **Cap: at most 3 failed questions.** More than 3 is treated as a big problem that needs a person, not more investigation. Tomás investigates the first 3 and the report says how many more failed; the person is notified at once. The cap is checked by code, not by the prompt.
  4. **Its own identity.** A separate GitHub OIDC role for the Tomás job, not the shared CI role. Its trust policy allows only `main` and `eval/*` branches, and its permission is to invoke the one model profile of the `investigator` policy and nothing else. The role ARN lives in a GitHub variable, not in a file. The identity check of the code (today it accepts only `user/investigator`) changes to accept this role, with a test.
  5. **The person.** The report is saved as a workflow artifact and a case is opened: a GitHub issue with the question, the findings (class, stage), the cited evidence, the repetition count, the link to the run and the cost of the investigation. GitHub sends the email. Nothing with effects happens without a person approving it. The person closes the case with a label, `diagnosis-confirmed` or `diagnosis-wrong`; those labels are the data for deciding how much review Tomás needs later.
- **Why not the alternatives:** Tomás judging the doubtful answers in place of Sal's model would discard a judge that is already measured (D13, D14), needs no tool loop (the answer and the chunks are already in hand) and would let one agent both declare the failure and explain it. A person validating each report before it is saved would block the flow. No cap would let one bad prompt change turn 24 failed questions into 24 investigations. The shared CI role is far broader than a model call. An email through SNS is possible and private; the issue was chosen because it behaves like a case (open, closed, history, comments) and needs no new AWS service.
- **Main risk:** a wrong trigger or a loop spends money. The guards are the cap of 3, one investigation per question, the cost limit of the run in the code, and the concurrency group of D22.
- **Criteria for the build (fixed now, before any code):**
  1. A Sal result with 2 failed questions, each failed in 5 of 5 repetitions: exactly 2 investigations, each report says "5 of 5".
  2. A result with 4 failed questions: at most 3 investigations, the report says that 1 more failed, and the notification goes out.
  3. A result with 0 failures: Tomás is not called and the cost is 0 (checked with a fake model).
  4. A run from a branch other than `main` or `eval/*` cannot assume the role (checked by running one and expecting the denial).
  5. Cost of one automatic run at most $0.25, enforced by the code, with the figure checked against Cost Explorer afterwards.
  6. The case text has the question, class, stage, cited chunks, repetition count, run link and cost, and has no account ID, ARN or secret (checked by a test).
  7. Tomás himself does not change: the criteria of D26 and D28 stay as they are.
- **If it is not met:** the result is recorded as it came and the manual flow stays.
- **Not decided here:** the exact wording of the case; whether the live version (v1) is started by production traces; when to reduce the review of his reports (needs a number of closed cases first).

### D29, update of 2026-12-30 (later the same day): the case is a Jira ticket
- **What changes:** point 5 of the decision. The case for the person is a **Jira ticket**, not a GitHub issue. The site is `agentopslabs`, the project is **ISP** (a Jira Service Management project), the issue type is **Incident**. Everything else in D29 stays.
- **Who creates it:** the workflow step, with code. **Tomás does not touch Jira**, so he keeps no write permission anywhere (D23).
- **Credential:** an automation rule in ISP with the trigger **incoming webhook**. The workflow sends a POST with the case as JSON to the URL of the rule. The URL and its token are **GitHub secrets**, never in a file and never in a chat. The webhook was preferred over an API token because it can only start that one rule; a token carries all the permissions of the user who made it.
- **What the rule does:** it creates an Incident in ISP with the question, class, stage, cited chunks, repetition count, link to the run and cost of the investigation. When more than 3 questions failed (the cap of point 3), it also creates one Incident with high priority that says how many failed and that a person has to act. The labels `diagnosis-confirmed` and `diagnosis-wrong` of point 5 become labels of the ticket.
- **Not verified yet:** that the plan includes the incoming webhook trigger, and the monthly limit of automation runs. The documentation pages found today disagree (between 100 and 500 runs per month on the free plan for Service Management), and a newer page counts automation steps instead of runs. Tomás creates tickets only when something fails, so a few per month is the expected volume; the Usage tab of Jira automation settles it.
- **Added criteria for the build:**
  8. The rule exists in ISP and a test POST with a fake case creates one Incident with all the fields of point 5 (checked by hand once, before the workflow is written).
  9. A case that fails to reach Jira does not lose the report: the report stays as a workflow artifact and the run is marked as failed, so nobody sees a green run with no ticket.
  10. If the webhook trigger is not available on the plan, the fallback is the GitHub issue of the first version of this decision, not an API token of a personal account.
- **Not decided here:** whether a question that already has an open ticket gets a comment instead of a new ticket on the next run.
- **Result of the manual test (2026-12-30, evening):** criterion 8 is met in what matters. A test POST created ticket ISP-1, type Incident, with the title and the description taken from the `title` and `body` of the JSON. The audit log of the rule shows both steps as successful. The fields of point 5 do not travel as separate Jira fields: the workflow builds them as text inside `body`.
- **Lesson from the test:** the trigger must be set to "No work items from the webhook". With "work items provided by the webhook" the rule stops at its first step with "No issues from the webhook", and the sender still gets `HTTP 200`. **A 200 only means "received", not "ticket created".** The audit log of the rule is where the truth is.
- **Consequence for criterion 9:** the workflow step cannot take a 200 as proof that the ticket exists. The build has to decide between checking afterwards (for example searching Jira for the title) or accepting the risk and writing it in the run summary.
- **Known gap, resolved the same night:** the first ticket had no Request type, so it did not appear in the "Open incidents" queue. Jira does not allow setting it inside "Create work item"; the rule now has a branch on the most recently created work item with the action "Edit request type" ("Report a system problem"). A second test ticket appeared in the queue with that type.

## D30. Quality gate, stage 2b: groundedness in CI, counted with no tolerance, with a self-test of the judge (proposed, criteria first)
- **Status:** Proposed (2026-12-31). Nothing is built. It closes weeks 3 and 4 of the roadmap and gives D29 the verdict it needs (Sal says FAIL).
- **Context:** D22 left stage 2b pending for two reasons: the CI role cannot call a judge model, and the threshold of D14 (98 %) does not work for a small sample (with about 48 responses one bad answer is 97.9 %). D14 also wrote a condition: the tampered-answer test is a smoke test (9 altered answers and 2 controls) and has to grow before groundedness gates anything. The judge itself is already validated as far as D13 and D14 go (Haiku 4.5 as primary, Sonnet 4.6 as second opinion, Q26 flagged 15 of 15 times, 0 disagreements on 105 responses).
- **Decision:**
  1. **Where:** a second job in the *RAG Eval* workflow (D22), after the retrieval gate and reading the same results file. The retrieval gate stays as it is. One pipeline, two jobs, one verdict each.
  2. **Rule, counted and with no tolerance (same principle as D20):** the job fails if **any** response has a claim judged `unsupported` or `contradicted`. No percentage. A content response without a judge verdict also fails (D18: it is never counted as grounded). Refusals and gap notes are not claims (D18).
  3. **Who judges what:** Haiku judges every response that has content. Sonnet judges **only** what Haiku flagged. Haiku flags and Sonnet confirms: FAIL. Haiku flags and Sonnet does not: **FAIL as "judges disagree"**, for a person to review. This closes the open question of D13 (a disagreement blocks, it does not only raise a review item).
  4. **Self-test of the judge, inside the gate, before judging the real answers:** the judge runs on the tampered-answer set (`agents/sal/tests/adversarial/`). If it misses an altered answer or flags a control, the job fails with "the judge cannot be trusted" and the real results are not judged. A green result from a judge that no longer detects errors would be worse than no gate.
  5. **The tampered set grows before the gate is trusted (condition of D14):** from 11 to at least 20 cases, at least 5 of them changes that keep numbers and names and change the meaning (a negation, a wrong scope, a wrong plan). They are written and labelled **before** the judge sees them. A case the judge misses in the validation is kept, recorded as a known limit, and moved to a list outside the self-test; it is not deleted.
  6. **Own identity for Sal in CI:** a GitHub OIDC role that can only invoke the two judge model profiles (no Terraform, no S3, no Lambda). Its trust accepts `main` and `eval/*`, as a pattern (D22), not every branch. The role ARN goes in a GitHub variable, never in a file; the policy files under `iam/` use a placeholder for the account ID. The identity check of Sal (today it accepts only the IAM user `sal-judge`) also accepts the role session, with a test. It is the same pattern D29 decided for Tomás: built once here, reused there. The IAM change is applied by Douglas with the admin profile.
  7. **Output for D29:** the job writes a verdict file that lists each failed question, the claim, the chunk it was compared with, and which judges said what. D29 reads that file to decide whom to investigate. Building D29 is not part of this decision.
  8. **Cost:** the judge step stays under **$0.30 per run** (estimated worst case), enforced by `--max-calls` (Haiku 60, Sonnet 10). The estimate: about 40 responses plus about 20 self-test cases on Haiku (about $0.003 per call with the verified price of $1.10 and $5.50 per million tokens) plus a few Sonnet calls. The Sonnet price is a third-party estimate and is not verified.
- **Why not the alternatives:** a percentage threshold (fails or passes by chance with 40 responses); Haiku and Sonnet on every response (several times the cost and the same gate result); a gate with no self-test (relies only on the smoke test of D14); the shared Terraform role (it can create and destroy infrastructure and would also call a model).
- **Main risk:** the judge is Claude and so are both of its opinions: a blind spot in both is not visible, and the tampered set only covers what we thought of. The self-test reduces drift, it does not prove detection in general.
- **Build criteria (written before building; any change after seeing results is recorded as post-hoc):**
  1. **Offline, a copy of a real results file with one answer altered by hand:** the job exits 1 and names that question and the claim. Unaltered: exit 0.
  2. **Self-test:** on the grown set (20 or more cases), the judge flags every altered case that is not in the known-limits list and flags no control. Forcing a wrong judge prompt must make the self-test fail and stop the job.
  3. **Live, positive:** on an `eval/` branch with the lab deployed, a run with the unchanged prompt passes with 0 problems, with no judge disagreement on real answers. If it finds something real, it is recorded as a finding, not adjusted away.
  4. **Live, negative:** on an `eval/` branch, a change that makes Nova Pro invent a fact makes the job fail, with the question id and the invented claim in the verdict file. Before the run, the test is written down: which change, and which question should fail.
  5. **The role cannot do anything else:** from the job, a call to a model other than the two profiles, and a call to any other service (for example listing S3), are denied. Checked once by hand and recorded.
  6. **A run from a branch that is not `main` or `eval/*` cannot assume the role.**
  7. **Cost:** the step stays at or under $0.30 per run by code (`--max-calls`), and the real cost of the first live run is checked in Cost Explorer against the estimate (attribution by elimination, see `agent-costs.md`).
  8. **The verdict file has the content of point 7, and no account ID, ARN or secret** (checked by a test).
  9. **Retrieval gate unchanged:** D21 and D22 criteria still pass.
- **If it is not met:** the result is recorded as it came. The retrieval gate stays the only blocking gate, and groundedness stays a report (D18), run by hand.
- **Not decided here:** a gate for completeness (it stays reported, D18); the c1 judge (postponed, D18); what to do with a real question that is flagged every run (a list of accepted failures would be its own entry, like a baseline); a judge from another model family; building D29.
