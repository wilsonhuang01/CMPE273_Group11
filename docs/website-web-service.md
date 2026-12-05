# Local web API and browser workspace (W04–W08)

Install and run from the project root using Python 3.11+:

```sh
.venv/bin/python -m pip install -e '.[web]'
WEB_CAPABILITY_FILE=docs/evidence/website-demo-w03.json ./project web
```

Recheck the backend setup and native capability using
[the baseline procedure](website-backend-baseline.md) before explicitly selecting
that historical capability record. No capability file is selected by default.
Missing, malformed or endpoint-mismatched evidence leaves the example unavailable.
An authenticated status probe checks RPC connectivity separately; a reachable
socket alone does not enable submissions. `/readyz` returns 503 until both the
catalog and durable ledger are available. This demo has no capability RPC, so the
operator must refresh the record after backend deployment or capability changes.

The service defaults to `http://127.0.0.1:8080`. It serves the browser workspace,
its packaged assets and the five [v1 routes](website-api.md), with automatic
task polling and verified result presentation. API errors and attachments use `no-store`.
Task submissions require JSON and have a 4 KiB limit; package uploads use a separate
bounded ZIP endpoint. Both reject cross-origin browser requests.
At most eight HTTP operations are admitted concurrently; excess work
receives 429 with `Retry-After: 2`.

If examples and task reads return 503, the HTTP web process can still be healthy
while the optimizer RPC, its credentials or the durable ledger are unavailable.
Restart the local optimizer with `./project serve`, preserving the same
`STATE_DIRECTORY` and environment used for the task, then choose Reload examples.
Do not clear browser identities or submit a replacement task to repair an outage.
Opening `/` shows the workspace; a saved receipt is offered as Open saved task.

Configuration is exclusively server-side:

- `WEB_HOST`, `WEB_PORT`: HTTP bind address and port.
- `WEB_OPTIMIZER_ENDPOINT`: default `127.0.0.1:50052`.
- `WEB_OPTIMIZER_TLS`: `true` or `false`, default `false`.
- `WEB_OPTIMIZER_CA`: optional CA file; requires TLS.
- `WEB_OPTIMIZER_TOKEN_ENV`: name of the environment variable containing the
  bearer token. A named but missing secret fails closed. Remote endpoints require
  TLS and authentication through the existing client's connection validation.
- `WEB_LEDGER`: default `var/website-demo/web/ledger.sqlite3`. Place on a durable
  volume, retain it for the environment lifetime and back it up with the deployment.
- `WEB_CAPABILITY_FILE`: operator-selected W03-format observed capability record.

The ledger is adapter-owned SQLite, separate from coordinator storage. It binds
the origin's history to endpoint, TLS, CA reference and token variable name;
rotating a token value does not change the environment identity. Changing these
bindings fails closed. Do not point an existing ledger at a different environment.
The initial implementation supports one local deployment with shared SQLite, not
multiple cloud replicas; those require shared durable storage in W12–W14.

Before upload, the service commits the complete header and package snapshot in a
transaction. Task ID equals request ID. Retries reuse message ID, timestamp and
package bytes across concurrent calls, process restarts and example changes.
Conflicting request bodies return 409 before RPC access. Status RPC deadlines are
10 seconds; upload/transfer deadlines are 119 seconds, allowing for gRPC rounding
under the server's strict 120-second limit. Submission only waits for intake.

Terminal status verifies the task-owned evidence through `OptimizerClient.download`
before enabling downloads or mapping a cohort result. Unsupported report formats
fail closed. The adapter summarizes actual checks, reviewer outcomes and
per-workload measurements with recorded execution context. Missing provenance
and other unestablished evidence remain unavailable. Raw evidence remains in the
verified bundle. Temporary files are removed on
transfer failure and after HTTP attachment delivery, including disconnects.
Transfers allow 512 MiB of registered input and 512 MiB of ZIP_STORED output.

Run verification with local loopback socket access:

```sh
.venv/bin/python -m pip install -e '.[web,dev]'
.venv/bin/pytest tests/test_web.py tests/test_web_evidence.py tests/test_web_packages.py tests/test_website_contract.py tests/test_transfer.py -q
```

Tests cover durable concurrent/restart retries, release snapshots, environment
binding, HTTP request boundaries, safe error mapping, readiness, integrity failures
and submission/status/download through an actual gRPC server with a measured test
runner. This test runner does not establish native compiler capability.

## Admin dashboard

Open `http://127.0.0.1:8080/admin` for the latest 30 coordinator runs and up to
50 model calls across connected agents. **View calls** filters by task ID and
reads up to 100 calls per agent for that task. Usage totals summarize the displayed
calls with reported tokens. The page flags agents whose data is unavailable.

**Bedrock model for new tasks** saves the coordinator's default for future task
acceptance. Choose **Deployment default** to use the agents' configured `MODEL_ID`.
An accepted task keeps its saved override across retries and restarts. Explicit
choices require RPC agents configured with `MODEL_PROVIDER=bedrock` and AWS access
to the selected model or inference profile.
The selector offers Qwen3 Coder Next, Amazon Ergo 1.0, Claude Sonnet 4.6, GPT-OSS
120B, DeepSeek V3.2, Mistral Devstral 2 123B, MiniMax M2.5, and Kimi K2.5.
For new tasks, a saved Sonnet 5.5 default resolves to Sonnet 4.6. A saved Haiku 5.5
or GPT-6.2 Sol default resolves to the deployment default.

**Estimated cost** uses the model ID on each recorded call and its input and
output token counts at US Standard on-demand list rates. The total follows the
current task filter. Calls with unknown pricing or usage are excluded from the
total, and the page reports how many displayed calls it covers.

The page and its data endpoint support direct access on a loopback-bound web
service. Set `WEB_ADMIN_PASSWORD` to require HTTP Basic authentication as `admin`.
Use an HTTPS endpoint for shared access. The dashboard uses the web service's
configured optimizer connection and the existing `AGENT_ENDPOINTS`, `AGENT_TLS`,
`AGENT_API_TOKEN`, and `AGENT_CA_DIRECTORY` settings for agent RPCs. For the
default local Compose services, copy the public agent certificates to
`var/agent-ca` as described in [Agent RPC services](agent-rpc.md).

The coordinator and agent services must support `ListRecentTasks` and
`ListModelCalls`, respectively. These RPCs return run and call metadata. Prompt
and response bodies, artifact locations, and provider error text stay in the agent
stores.

## Live local validation — November 28, 2026

The running W03 coordinator at `127.0.0.1:50052` accepted a fresh bundled example
through the ASGI API and real `OptimizerClient` RPC calls. The API returned HTTP
202 in 0.831 seconds for task `1c5fa30a-7bbe-435e-8ecc-3835482c996d`.
Polling observed queued, baseline, optimizing and completed; the supported cohort
outcome was `baseline_retained`. Both verified downloads returned HTTP 200:
1,895,334 bytes for the bundle and 603 bytes for selected source. An identical
submission retry returned the original receipt identity. The adapter ledger is
under `var/website-demo/w04/`; no coordinator filesystem access was used.
This validates the API locally, not interactive browser flows or AWS.

## Browser workspace (W05)

Open `/` to choose an allowlisted C17 example: `sum-array`, `dot-product`,
`array-stats`, `matrix-multiply`, `prefix-sum`, `histogram`, `insertion-sort`,
`linear-search`, `convolution`, `sum-array-slow`, `prefix-sum-slow`,
`distinct-count-slow`, `inversion-count-slow`, `sum-array-unused-variables`, or
`count-negatives-reparsed`. The four `-slow` examples are
explicitly labeled as intentionally inefficient. They produce correct results
using quadratic algorithms, with at least 1,024 elements in every benchmark
fixture. All fifteen have correct expected-output fixtures. See
[example input formats](../examples/README.md). The page renders source
with text nodes, displays the native target from the server catalog, and labels
missing backend provenance and performance qualification explicitly. Unavailable
capability disables Run and gives a reason. Loading failures offer Reload examples.
The layout stacks at narrow widths, controls have visible keyboard focus, source
panels can be focused for scrolling, and changing notices use a live region.

The browser requires a secure context (localhost or HTTPS), localStorage,
cryptographic UUIDs and Web Locks. If storage or coordination is unavailable,
submission fails closed. Before POST it saves the complete v1 body under
`compiler-optimizer.web.v1.submission`. No credentials or operator configuration
are stored. Web Locks serialize intake across tabs, and the Run control disables
synchronously while a submission is pending. Accepted receipts are saved alongside
the original body. A retry always uses that saved body, even if the current catalog
or target changes after a release. The saved-request panel identifies the original
target/digest and distinguishes it from the current source preview.

Reloading does not resubmit a pending request. Choose Retry same submission after
a lost, invalid or timed-out receipt; the adapter's durable ledger deduplicates it.
The 125-second browser intake deadline allows the server's bounded upload call to
finish. A browser timeout does not cancel an already accepted optimization task.
New run explicitly discards the active browser record, and the next Run generates
a fresh identity. Replacing an uncertain record requires acknowledging that the
earlier task may already be running. This does not delete or cancel earlier tasks.

Accepted submissions open `/tasks/{task_id}`. These permalinks serve the same
workspace, work without saved browser metadata, and perform status GETs on open.
Refresh task status retries that read. A 404 does not start another task.
Opening `/` with an accepted saved receipt stays on the workspace and offers
Open saved task or New run. Only opening `/tasks/{task_id}` resumes that task's
status reads; the workspace does not automatically reopen/poll an old run. W06 extends the
initial manual status read with automatic polling; W07 adds result/download controls.

Assets live in `src/compiler_optimizer/web/static/` and ship in the wheel and
source distribution. JavaScript is buildless and has no runtime dependencies.
Node 22+ runs the durable submission tests without installing frontend packages:

```sh
node --test tests/web-submission.test.mjs
```

Ten JavaScript tests cover concurrent tabs/clicks, lost/mismatched receipts,
reload/release retries, explicit new runs, HTTP rejections and unavailable or full
storage. The Python web/contract/transfer suite passes 69 tests, including static
asset MIME types and task page reopening without submission. Both suites run in CI.

On November 28, 2026, a live Brave browser at a local preview submitted task
`90093ed0-d470-4eda-a1b6-aa54173b000b` using a double-click on Run. Server requests
showed one POST returning 202. Reloading the resulting permalink performed GETs
and displayed the same task ID with `running / optimizing`; no new POST occurred.
The desktop layout and a 390px responsive viewport were visually inspected.
Simulated lost-receipt and storage failures are automated tests, not claims of
live fault injection or completion of W11's full browser acceptance milestone.

## Task polling and recovery (W06)

The task panel leads the workspace when a task link is open. It separates the
queued/running/completed/failed/rejected lifecycle from connection state, backend
stage, terminal failure reason and last successful status read. Missing stages
are explicitly unavailable. Nonterminal reasons do not imply a final task failure.
Agent activity, reviews, recovery events and percentages are not inferred from
global metrics or configuration; the current API supplies no such task timeline.

The buildless `polling.mjs` controller only receives a status fetch capability;
it has no submission or storage access. Each read is a same-origin GET for the
current task ID. It permits one in-flight request and schedules the next read two
seconds after a successful queued/running response. Browser reads have a 15-second
abort deadline; server status RPCs retain their 10-second deadline. The current
adapter can also perform bounded evidence transfers when verifying terminal status.

Transport errors and retryable HTTP 429/500/503/504 responses preserve the previous
lifecycle and last-read timestamp, mark that information stale, and retry with
jittered exponential backoff from 2 to 30 seconds. `Retry-After` accepts seconds or
an HTTP date and can extend the delay beyond that ceiling; manual retries and
visibility changes also respect it. A successful read clears the stale marker and
resets backoff. HTTP 404 and permanent/incompatible/integrity failures stop automatic
reads and offer Retry status read. Errors use known safe messages, not backend text.

Hidden pages abort pending reads and suspend polling. Returning resumes reads,
subject to backoff and the same ten-minute session limit. Navigation, New run and
page exit cancel timers and requests; late responses cannot overwrite another
task's view. Completed, failed and rejected tasks stop automatically. After ten
minutes, Resume polling starts another bounded observation session for the same
task; expiry never cancels optimization. A restored page or reload reads its saved
task link rather than resubmitting work. No RPC extension was needed for W06.

Run all browser controller tests with Node 22+:

```sh
node --test tests/web-submission.test.mjs tests/web-polling.test.mjs
```

The JavaScript suite includes 20 polling tests plus 10 existing submission tests.
Fake-clock checks cover lifecycle/reason handling, one-in-flight admission,
backoff/jitter, Retry-After, hidden-page suspension, navigation/late-response
cancellation, request/session deadlines, explicit resumption, malformed responses
and permanent errors. A regression check also covers browser timer receiver binding.
The existing 69 Python web/contract/transfer tests still pass, including the new
module's static route. Both suites run in CI.

On November 28, 2026, a live browser opened completed task
`90093ed0-d470-4eda-a1b6-aa54173b000b`, then submitted one new example as task
`81fa1f99-2dd3-4d2a-a4ed-e9bbdf8bd468`. Automatic GETs observed queued followed by
running/optimizing. Stopping only the temporary web service displayed the prior
running state as stale, retained its ID and timestamp, and offered Retry status
read. Restarting the same web service/ledger restored Connected and status reads
for that ID with no new submission; the task subsequently displayed Completed.
Opening an unknown-task permalink displayed
Task not found and a read retry control. This was a web-service outage test, not
a live coordinator restart; coordinator/reload retry behavior is also exercised
in the read-only controller tests. Full W11 browser acceptance remains separate.

## Decisions, measurements and downloads (W07)

The result panel distinguishes Candidate selected, Original retained, rejected
baseline and failed task. Reasons come from the immutable downloaded report.
It shows selected source/report identities, proposal exclusions, reviewer verdicts
and the checks actually listed in registered correctness reports. Review summaries
cannot establish generated/fuzz checks absent from those lists. Empty summaries
are labelled unavailable, not approval.

Benchmark reports are followed only through verified task-owned references.
Runtime medians convert seconds to ms and peak RSS converts bytes to KiB.
Observation counts exclude warmups. Backend uncertainty is labelled as a one-sided
relative-gain lower bound, not an invented runtime or memory interval. Each proposal
and workload retains its own measurements and context. Environment mismatches
suppress comparison; emulation cannot qualify performance. No browser-derived
speedup is calculated. Selected-result metrics remain unavailable for baseline
retention or multiple workloads rather than borrowing another proposal's numbers.
Task-scoped provider identity stays unavailable when absent.

Expand Original and selected source for escaped, keyboard-scrollable previews.
These are historical snapshots, not the current catalog source. Preview content
is capped at 128 KiB per side; omitted previews do not remove available verified
downloads. The native-CPU workflow still rejects unsupported compile-only/LLVM
report formats rather than labelling them as native measurements.

Download selected source includes the original when retained. Download evidence
bundle can remain available for failed/rejected tasks without selected source.
Both use temporary staging and existing RPC ownership, offset, size and hash
checks. The final ZIP's `X-Content-SHA256` is checked by the browser before its
save flow. Verified means integrity-checked and handed to the browser, not proof
that a user saved a file. Controls prevent duplicate clicks, abort on navigation,
and offer retry for the same task after failure. Downloads never resubmit work.
The browser buffers at most a 512 MiB attachment and has a five-minute timeout;
very large files remain subject to browser memory limits. Server transfer/archive
budgets remain 512 MiB each. Temporary files are cleaned up after delivery/failure.

The optional v1 additions and synthetic `completed-with-evidence` fixture are
documented in the [browser contract](website-api.md). Run controller tests with:

```sh
node --test tests/web-submission.test.mjs tests/web-polling.test.mjs tests/web-results.test.mjs
```

Tests cover selected/retained decisions, noisy/unqualified measurements, emulation,
separate workloads, missing/nonfinite values, foreign/corrupt/unsupported evidence,
failed-baseline diagnostics, preview bounds, text-only rendering and attachment
integrity/retry/cancellation. CI runs these alongside API, contract and RPC checks.

On November 28, 2026, the live browser displayed Original retained for task
`81fa1f99-2dd3-4d2a-a4ed-e9bbdf8bd468`, actual supplied differential/UBSan checks,
reviewer approvals and unqualified per-proposal benchmark evidence. Source
comparison showed that selected `main.c` matched the original. The browser verified
the 603-byte selected-source attachment before handing it to the save flow.
HTTP checks also verified the 1,895,307-byte evidence bundle. Rejected task
`ea8826fb-d499-4c36-a344-4241dc58b746` displayed baseline rejection and OUTPUT_MISMATCH;
its 78,255-byte diagnostic bundle verified and selected source returned 409 unavailable.
No new optimizer task was needed for W07 verification. These are local observations;
AWS and W11's complete acceptance matrix remain unvalidated.

## Bounded package uploads (W08)

Choose **Download example package (.zip)** under **Use your own code** for a
ready-to-upload C17 archive with source, a manifest, and test fixtures.

Choose a Package ZIP, then select Validate and save package. This saves the ZIP
and upload identity to IndexedDB before asking the server to validate it. Validation
does not run the optimizer. Inspect the escaped uploaded source preview and native
target, then choose Run uploaded package. Polling, task permalinks, result mapping
and verified downloads use the same workflow as bundled examples. Uploaded tasks
have `example_id: null`; their verified original source comes from their task bundle.

The current browser upload scope is UTF-8 native C17 packages with a valid v1
manifest, supplied tests and benchmark fixture. C++ and CUDA are unsupported by
the recorded C17 capability and are rejected. Source editing, arbitrary compiler
flags and filesystem paths are not accepted. Uploaded programs execute only through
the existing coordinator/worker sandbox and frozen policies, never in the web process.

Generate the optimizer's ZIP_STORED package format from a submission directory:

```sh
.venv/bin/python - examples/sum-array var/website-demo/upload.zip <<'PY'
import sys
from pathlib import Path
from compiler_optimizer.workers.package import read_package
output = Path(sys.argv[2])
output.parent.mkdir(parents=True, exist_ok=True)
with output.open('xb') as stream:
    stream.write(read_package(sys.argv[1]).package_bundle)
PY
```

Use your own directory as the first argument and a fresh output filename. Normal
OS-generated compressed ZIPs, symlinks and directory entries are not this format.
The source format and manifest validators are shared with the existing RPC client.
Limits are 100 files, 10 MiB contents and 12 MiB archive bytes; the server also
enforces a 30-second body-read deadline and eight concurrent HTTP operations.

Browser storage retains one active ZIP (at most 12 MiB), its SHA-256/upload UUID
and receipt, independently of the small task body in localStorage. Reload restores
the package and offers retry without automatic POSTs. Lost receipts and explicit
re-uploads preserve identity and bytes. Cross-tab locks prevent replacing a pending
task's package or uploading a different tab's newly selected ZIP by mistake.
Discard upload and use bundled example explicitly clears the browser ZIP; it does
not delete any task. Storage failure prevents upload but leaves bundled examples usable.

The adapter stages canonical package snapshots in its own ledger, with a shared
128 MiB payload quota. Payloads expire after 24 hours and are lazily cleared on the
next upload/submission; identity tombstones remain. Source previews are regenerated
from live payloads rather than retained in tombstones. An identical re-upload
rehydrates the same reference. Expired references return `package_unavailable`
before RPC; retry the saved upload, then the same saved task submission. Once intake
has bound its own durable package/header, its retries no longer need staging data.
Durable request history still needs operator-managed disk capacity, as in W04.

Run JavaScript tests with:

```sh
node --test tests/web-submission.test.mjs tests/web-polling.test.mjs tests/web-results.test.mjs tests/web-packages.test.mjs
```

W08 tests cover malformed/traversing/duplicate/link/compressed/over-count ZIPs,
unsupported text/name encodings and manifests, body/contents limits, origin/header
checks, deadlines, quota, expiry/rehydration, concurrent/restart/lost-receipt retries,
browser storage failures and uploaded-package submission/status/download through
an actual test gRPC service. Synthetic contract fixtures cover both new envelopes.

On November 28, 2026, the live browser validated a modified sum-array ZIP with digest
`aa3d34ff9690d1241cb4efd3ea1ef3b429e4333326c4fedd8ce501af4efe3d51`.
Reload restored its IndexedDB snapshot/receipt without another POST. Selecting Run
created task `436311d4-205a-4ea5-bf1c-c6302b6d98ae`, which completed with the baseline
retained. Its original/selected source contained the uploaded marker comment.
HTTP verification confirmed SHA-256 for the 642-byte selected-source ZIP and
1,895,657-byte evidence bundle. The validation POST alone created no optimizer task.
The local capability record was used; AWS and full W11 acceptance remain separate.

### Backend provenance, agent activity and recovery

The browser separates setup from task results. A task link shows the run overview
and outcome, while New run returns to the example/upload workflow. Connection
details, source comparisons and backend identifiers are expandable. Agent activity
has an All agents / per-agent filter that survives polling updates. The UI calls
recovery records **Execution attempts**. Each heading identifies the proposal,
attempt number, outcome, and elapsed time when recorded. Numbering restarts per
execution job. Cancelled tasks explicitly say
**Task cancelled**. Selection reasons use plain-language descriptions.

The task panel offers **Cancel task** for active tasks. Its same-origin,
bodyless `POST /api/v1/tasks/{task_id}/stop` calls the authenticated coordinator
StopOptimization RPC. Stopping is idempotent: it marks active work failed with
reason `user_stopped`, revokes its dispatch claim, prevents further result commits
and requests sandbox removal. Completed tasks are preserved. Active agent RPCs
are cancelled; a provider call already accepted by Bedrock may still finish remotely.
Restart the coordinator and web service after installing this change.

Task responses now include `agent_activity` and `recovery_events`. The website
reads task-owned, hash-verified agent RPC receipts and candidate evaluation
records through the existing artifact transfer API. Active runs fetch only these
activity documents (up to 1,000 records and 8 MiB); terminal runs use the verified
result snapshot. No coordinator database access or raw logs are exposed.

Backend provenance is derived from completed receipts, with individual identities
shown per operation. Mixed backends are labeled `mixed`; a failed call without
provenance stays unknown. A model-backed receipt identifies the agent backend,
not a guarantee that that operation made an inference request (some reviews can
reject before inference). Replay identities remain labeled replay.

Agent activity lists committed operation outcomes, not calls currently in flight.
Each receipt includes its recorded start and finish timestamps and elapsed RPC
time, including artifact transfer and validation. The browser shows local times
and duration in seconds. Older receipts without timing show Unavailable.
Recovery events summarize recorded execution attempts, including ordinary
completion, retries and failures, with worker and available start/finish times.
These appear when candidate evaluation evidence is published; they are not a
complete live scheduler event stream. Missing records are explicitly unavailable.
Lease tokens, raw errors, prompts and response bodies are excluded.

The **Original and selected source** disclosure shows the original code in the
left column. A dropdown in the right column switches between the selected source
and individual agent proposals, labeled by role, proposal number, and ID prefix.
Only the chosen source is displayed, together with its selection state and reason.
The source choice and disclosure state survive status updates for the same task;
new tasks default to the selected source. The columns stack on narrow screens.
Rejected and non-compiling candidates remain inspectable when a task-owned source
bundle is recorded. Previews require a matching registered proposal owner and, when declared, the report source digest. They are
hash-verified, limited to 128 KiB per bundle, and rendered as text. Missing or
unpreviewable generated source is explicitly unavailable; raw failed model replies
are not presented as generated program source.

**New Task** defaults to six tries, with slots for Performance, Memory and
Architecture in that repeating order. Set `CANDIDATE_MAX_TRIES` on the coordinator
to override the default, or set `DEBATE_POLICY_JSON` for an explicit policy.
Restart the coordinator after changing its environment. Search stops when a
candidate qualifies or another [search budget](debate.md#search-until-an-improvement-is-found)
is exhausted. Model generators see the earlier proposed strategies and outcomes,
along with the previous patch and any actionable model or compiler diagnostics.

On native workers with RPC agents, New Task collects advisory timing and input
sizes from up to two search benchmarks before generating proposals. For C17
programs that use libc `scanf`, a separate instrumented run can estimate its
share of process CPU time. The sample is included only when the run reproduces
the original return status, stdout and stderr. Holdout inputs stay out of the
prompt. The existing paired benchmarks determine whether a change qualifies.
Model repair and token limits are configured on the agent services.
[Model agent settings](model-agents.md#configuration)

Completed results include a validated `candidate_loop` summary: `tries_used`,
`max_tries`, and `stop_reason`. The browser shows the used search budget and why
search stopped. Reserved candidates left unused after an early improvement are
labeled skipped rather than generation failures. Configuration changes apply to
new submissions; reopening an existing task does not restart its search.

## Proposal assessment explanations

Each proposal in **Proposals and reviews** has an independently collapsible box.
Boxes start closed, showing only the agent title and selection status, and preserve
open states during updates for the same task. Expanding shows the proposal ID,
selection reason, available source preview link, recorded agent operations with
backend and timing, checks/reviews, and benchmark measurements. Excluded and
duplicate proposals retain their recorded information. Missing activity and
skipped checks or benchmarks are explained explicitly. **View generated code**
opens that proposal in the source comparison dropdown.

Proposal cards use specific reasons from the verified candidate-evaluation evidence,
including for historical reports that stored only `assessment_failed` or
`generation_failed`. Duplicate generated code is labeled **Skipped: duplicate code**,
with an explanation that checks and benchmarks were not repeated. Search time and
agent-call limits, lack of actionable progress, and execution recovery failures
have separate messages. Known terminal recovery receipts provide the specific
cause, such as rejected execution evidence, a confirmed program crash, or an
exhausted retry budget. Unrecognized recovery causes keep the generic message. Unknown reasons retain the generic assessment explanation;
raw internal diagnostics are not displayed. Under **Checks and reviews**, a
Critic rejection shows its summary and blocking findings, and an abstention
shows its summary and findings with their recorded severities.
Generated-source headings use the same explanation as the proposal card. Saved
reports and selection decisions are unchanged.

Historical candidate failures may omit the outer evidence version. The adapter
accepts the known generation, assessment, and terminal-recovery failure formats
while retaining artifact integrity and proposal identity checks. Terminal recovery
receipts contain an attempt count rather than an attempt timeline; they are
validated without inventing worker or timing records. These receipts no longer
prevent a completed task from being displayed.

## Acceptance strictness

New runs offer **Strict**, **Balanced** (default), **Relaxed**, and **Custom** policies for both
bundled examples and uploaded packages. The selection is saved with the browser
request identity and carried through the upload RPC into the coordinator's frozen
execution configuration. Retries cannot change it; choose New run to use another
preset. Existing runs retain their recorded policy.

- Strict allows up to 10% memory regression and 5% runtime regression for
  memory-focused proposals. It requires variability at most 10%, gain above 10%,
  median runtime of at least 0.5 ms, significance level 2.5%, and minimum weighted gain 2%.
- Balanced allows up to 20% memory regression and 10% runtime regression for
  memory-focused proposals. It requires variability at most 15%, gain above 5%,
  median runtime of at least 0.5 ms, significance level 5%, and minimum weighted gain 1%.
- Relaxed allows up to 30% memory regression and 15% runtime regression for
  memory-focused proposals. It requires variability at most 30%, gain above 3%,
  median runtime of at least 0.5 ms, significance level 10%, and minimum weighted gain 0.5%.

Significance levels are adjusted for workload and
candidate comparisons. Relaxed accepts weaker statistical evidence; it does not
ensure a candidate will be selected. Every selected workload must still pass.
Correctness tests, sanitizers, required reviews, native execution, artifact integrity,
and execution limits are unchanged. Weights remain 70% runtime and 30% memory by
default (or the operator's configured weights).

`strictness_policy` is optional in the v1 task POST, `PackageUploadHeader`, and
`Submission`: accepted explicit values are `strict`, `balanced`, `relaxed`, and `custom`.
Omitting it preserves operator defaults for existing clients. The CLI exposes
`client submit ... --strictness relaxed`; retry with the same flag and request file.
Task responses include the backend's effective `acceptance_policy` when a frozen
execution configuration exists; the run page shows its thresholds. Restart the
coordinator and web process after upgrading; no database migration is needed.

Custom uses `strictness_criteria` in HTTP requests, with all seven numeric fields:
`variability_percent` (0–100), `minimum_gain_percent` (0.01–99),
`memory_regression_percent` (0–100), `runtime_regression_percent` (0–100),
`minimum_runtime_ms` (0.001–10,000), `significance_percent` (0.0001–10), and
`weighted_gain_percent` (0–99). Percent fields use percentage units, not fractions.
The three presets all use a 0.5 ms minimum; Custom can set its own bounded value.

The Custom form starts with Balanced's values. Its text boxes accept plain decimals
with up to six decimal places and at most
16 characters. The browser trims surrounding whitespace and converts values into
numbers before saving the request. It rejects blanks, expressions, exponents,
commas, units, markup, non-finite values, and values outside the displayed bounds.
The backend independently validates numeric types (excluding booleans), precision,
bounds, exact field names, completeness, request size, and duplicate JSON keys.
RPC headers and submissions carry canonical `custom_policy_json`, bounded to
2,048 characters. Custom criteria on a preset or missing criteria for Custom are
rejected before intake. Text is never evaluated or rendered as HTML.

Custom settings are immutable with the request identity and survive retries and
service restarts. The CLI supports `--strictness custom --criteria-file criteria.json`;
reuse both arguments for a saved request. Numeric explanations and inputs are in
**Policy explanations and criteria**; the selector description stays qualitative.

Agent activity groups correctness, critic, and benchmark steps under the
generation activity for the same proposal. Standalone steps remain visible.
Generation entries and their nested steps are each ordered newest start first,
with missing start times last. Filtering by an assessment agent keeps the
corresponding generation entry visible for context.

Proposal measurements include original/candidate runtime variability (MAD divided
by median, displayed as a percentage), median RSS where recorded, and existing
median runtime/peak RSS. Expand **Gain, variability limits and statistical evidence**
for paired objective gain, its signed lower bound, wins above the required gain,
sign-test p-value, adjusted significance level, and recorded benchmark thresholds.
Known failed checks are explained beside the measurements. Memory-focused evidence
also exposes the largest recorded memory variability and the signed upper bound
on runtime regression. These values come from verified task-owned reports; missing
historical statistics remain unavailable. A workload passing its checks does not
imply that the candidate passed every workload or the final weighted selection.
