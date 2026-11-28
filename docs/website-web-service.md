# Local web API and browser workspace (W04–W05)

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
its packaged assets and the four [v1 routes](website-api.md). Automatic polling and
result presentation remain W06/W07. API errors and attachments use `no-store`.
Submissions require JSON, have a 4 KiB limit, and reject cross-origin browser
requests. At most eight HTTP operations are admitted concurrently; excess work
receives 429 with `Retry-After: 2`.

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
fail closed. The adapter summarizes candidate identities, states and reason codes;
checks, measurements, provider provenance and compiler context remain unavailable
in this first adapter rather than inferred. Raw evidence remains in the verified
bundle for the result presentation work in W07. Temporary files are removed on
transfer failure and after HTTP attachment delivery, including disconnects.
Transfers allow 512 MiB of registered input and 512 MiB of ZIP_STORED output.

Run verification with local loopback socket access:

```sh
.venv/bin/python -m pip install -e '.[web,dev]'
.venv/bin/pytest tests/test_web.py tests/test_website_contract.py tests/test_transfer.py -q
```

Tests cover durable concurrent/restart retries, release snapshots, environment
binding, HTTP request boundaries, safe error mapping, readiness, integrity failures
and submission/status/download through an actual gRPC server with a measured test
runner. This test runner does not establish native compiler capability.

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

Open `/` to choose the allowlisted `sum-array` example. The page renders source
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
workspace, work without saved browser metadata, and only perform a status GET on
open. Refresh task status retries that read. A 404 does not start another task.
Opening `/` with an accepted saved receipt reopens that task. W05 deliberately has
no automatic polling or detailed result/download controls; those remain W06/W07.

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
