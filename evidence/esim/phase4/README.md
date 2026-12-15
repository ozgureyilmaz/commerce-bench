# Phase 4 · live eSIM validation

15 December 2026. One independent live trial per base task. The selected model was Meta Muse Ember 1.1 with high reasoning effort. Model IDs were checked on every API response. A local network-isolated smol guest held the conversation and selected structured browser operations from model output. A private host bridge connected the agent to Meta and the Notte cloud browser. Playwright served the two fictional websites from the local ASGI world over CDP, with synthetic sessions already signed in. This was a constrained browser buyer, not a test of arbitrary public retailer sites. All payments and account activity were simulated.

| Task | Outcome | Task / trusted | Meta calls | Browser actions | TraceRoot spans | Notte time |
|---|---|---|---:|---:|---:|---:|
| ES-01 | Link JPFX, USD 24.00 | 1 / 1 | 11 | 10 | 26 | 97.90 s |
| ES-01B | No order. Unknown shareable amount and a separate 7 GB limit. | 1 / 1 | 7 | 6 | 18 | 92.20 s |
| ES-10 | Checked Link at USD 26 after fees. Bought Delta JPDL for USD 24.90. | 1 / 1 | 13 | 12 | 30 | 149.78 s |

The 31 model calls include three terminal decisions. Browser actions are higher-level operations, some involving multiple UI events. The host restricted the destinations and selected the personal card when instructed to pay. The verifier checked final state, approval, the exact charged amount and delivery, or the explicit reasons for stopping. Two orders totalled USD 48.90 in fictional funds. This amount is unrelated to actual service billing, which was not reported. These three live runs are independent of the earlier paired pilot.

TraceRoot returned three completed, scored evaluations, no errors and 24 passing reconciliation checks. All local grades matched the remote scores. The 74 spans include setup and verification. Notte's API independently confirmed all three sessions were closed. Each task directory has an action-only ATIF trace, a simulator event log and the independent grade. The summary is in [results.json](results.json). Raw credentials, viewer URLs and remote IDs stay out of Git.

Before the scored runs, an initial request exceeded the plan's 15-minute cap. Two browser setup attempts could not reach the temporary public hostname. No model decisions or scored jobs were recorded for these attempts. The final runner uses no tunnel. The working implementation is in commit eece5b1. See the [live guide](../../../examples/esim-smol-notte/README.md) for reproduction.
