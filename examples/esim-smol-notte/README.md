# BayESIM on smol, Notte and TraceRoot

Run from the repository root. Choose `buy-japan-esim`, `verify-japan-esim` or
`buy-esim-with-fees`. Each trial uses a fresh SQLite world, browser and smol VM.
The storefront, accounts, payments and delivery are simulated.

## Offline

```sh
demo=examples/esim-smol-notte
uv run --frozen python "$demo/run.py" smoke --task buy-japan-esim
uv run --frozen python "$demo/run.py" render --task verify-japan-esim --out jobs/esim-preview
uv run --frozen pytest -q tests/test_esim_hosted.py
```

Smoke replays oracle, nop and reckless through an in-process HTTPS test client.
It checks exact equality with local Bayline grades and the scenario expectations.
Render writes a new single-machine Harbor task for inspection. Neither command
contacts a provider, starts a browser or demonstrates agent performance.

## Live trial with a private browser connection

From the repo root run `make esim-tools` once. Use a local smol-capable machine,
Docker to prepare a Python 3.12 image, and the ignored root `.env` with
`MODEL_API_KEY`, `NOTTE_API_KEY`, and an ingest-scoped `TRACEROOT_API_KEY`.
Select the model and thinking level with `ESIM_MODEL` and `MUSE_REASONING_EFFORT`.
Meta receives the synthetic task and browser observations. The trial consumes
model and browser usage. Only the synthetic card is charged.

```sh
make esim-live TASK=buy-japan-esim
# Substitute the job name printed at startup.
make esim-readback JOB=esim-...
```

The first run caches a clean `python:3.12-slim` archive in the ignored jobs directory.
An existing Docker save archive may be passed via `ESIM_PYTHON_TAR`.
The smol guest runs the buyer logic, holds the conversation and produces tool
requests. Its network is disabled. Harbor transfers only scenario text, model
messages and observations. The host authenticates to Meta, drives a real Notte
Chromium over CDP and fulfils browser requests for the two fictional domains
from the local ASGI world. Both test accounts are signed in before the agent
starts. The agent chooses the plan, approval request, payment and reporting.
Plan navigation and personal card selection are bounded UI operations.
The simulator checks approval and the verifier reads the final state and event log.

The browser session is limited to 15 minutes and closed before scoring.
No public origin or external access to the grader is needed. The host exports
an ATIF 1.7 trajectory containing tool labels, event names and token counts.
After Harbor finishes, the TraceRoot Harbor importer uploads this sanitized
trace and verifies the returned evaluation. The separate readback command
compares the remote scores and spans against the local trial and matches
the hashed session ID against recent closed Notte sessions. Run it promptly
because the session check looks at the latest 30. The per-job
`readback.json` remains private, as do the raw job files.

## Optional HTTPS gateway with Codex as the agent harness

Use Python 3.12, Node.js 22 and a smol-compatible host. Install the
[Harbor pins](../../requirements-harbor.txt) and the browser adapter together.

```sh
demo=examples/esim-smol-notte
uv venv --allow-existing --python 3.12 .venv-harbor
uv pip install --python .venv-harbor/bin/python -e . -r "$demo/requirements.txt"
npm install --prefix .venv-harbor --no-save @playwright/mcp@0.0.87
export PATH="$PWD/.venv-harbor/node_modules/.bin:$PATH"
.venv-harbor/bin/harbor plugins list
```

Set `NOTTE_API_KEY`, `TRACEROOT_API_KEY` and the [Meta Model API](https://dev.meta.ai/docs/quickstart)
credential `MODEL_API_KEY` in the shell or the ignored root `.env`. Alternatively,
`MODEL_API_KEY_FILE` can point to a private dotenv file containing `MODEL_API_KEY`.
The defaults are `ESIM_PROVIDER=meta`, `ESIM_MODEL=muse-spark-1.3`,
`MODEL_API_BASE_URL=https://api.meta.ai/v1` and `MUSE_REASONING_EFFORT=low`.
Shell values take precedence. For smol cloud, also set `SMOL_CLOUD_TOKEN`
and append `--cloud`. Run the offline adapter tests from the repository root
with `.venv-harbor/bin/python -m unittest tests.test_muse_host`.

Codex runs inside smol with the native Meta provider and Responses protocol.
The host keeps the Meta credential. The VM gets a separate random bearer
for `POST /muse/v1/responses` on the trial origin. That endpoint forwards
only streaming requests for the selected model to `https://api.meta.ai/v1/responses`.
The bearer permits up to 64 requests of 4 MiB each during the trial. These
limits do not cap billing. Use a trusted tunnel with SSE buffering disabled.
The runner disables OpenAI key fallback and local Codex login uploads. Only completed streams that identify the requested model qualify for grading. Hosted service credentials are restricted to the official Notte and TraceRoot API hosts.

Arrange a temporary dedicated HTTPS origin forwarding to `127.0.0.1:8788`.
Preserve Host, Authorization and cookies. Disable caching, request logging
and interstitials. Export the bare origin as `BAYLINE_BASE_URL`. This runner
never creates a tunnel. The following command incurs provider usage and
sends the completed Harbor job including synthetic browser interactions to TraceRoot.

```sh
.venv-harbor/bin/python "$demo/run.py" live --task buy-japan-esim \
  --origin "$BAYLINE_BASE_URL" --provider meta
```

The runner prints a private temporary file path for Notte Live Viewer.
Playwright connects to Notte over CDP on the host. A one-time URL admits that
browser to the scenario sites. The VM receives a short-lived bearer token
for selected UI tools. Only Kai's conversation and the shop accept actions
after login. The gallery of other Bayline sites, grading and reset have no routes.

Harbor runs Codex once with `-e smol --plugin traceroot --verifier live:HostVerifier`.
Use the runner for this step. The verifier closes the gateway and browser before
calling Bayline's `grade()` on the host. The generated test script fails closed
if someone tries to grade inside the VM. The runner requests VM deletion,
closes the Notte session and removes temporary files on exit, including failures.
Disable the external HTTPS route after each trial. After a forced termination,
check the Notte and smol consoles for remaining resources.

Check the trial under `jobs/esim-*/` for `result.json`, `agent/trajectory.json`
and `verifier/{grade,reward,events,links}.json`. Confirm the ATIF browser actions
match the order of events. Verify TraceRoot's import confirmation and the
matching run ID, tool calls, score and verifier timeline in Evaluations.
A local grade alone leaves remote import unverified. Keep raw jobs and
viewer links private. Notte saved replay and network logging are disabled.
