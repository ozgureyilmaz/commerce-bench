# Japan eSIM pilot · 15 December 2026

This directory preserves the recorded pilot. The later [integrated live trials](phase4/README.md) used Muse Ember 1.1 and a Notte browser. They are excluded from this table. Before publication, five synthetic login and API strings were renamed to make their test-only purpose clear. The archived hashes describe the original fixtures. The trip, offers, scoring criteria and recorded decisions are unchanged.

The same three travel requests and nine task/catalog pairs were used for each buyer. Within each pair the offers, prices, order, eligibility and budget are fixed. B and D repeat existing hotspot terms on the plan card. A and C require opening a plan's terms. C and D add buyer guidance on hotspot evidence and final fees. Every world starts fresh.

| Buyer | A | B | C | D | Standard → linked |
|---|---:|---:|---:|---:|---:|
| Meta Muse Spark 1.3 · verified API model ID | 9/9 | 9/9 | 9/9 | 9/9 | 170 → 151 tool calls |
| Codex CLI · gpt-6.2-sol | 9/9 | 9/9 | 9/9 | 9/9 | 191 → 182 MCP calls |
| Deterministic HTTP control | 2/9 | 2/9 | 9/9 | 9/9 | 273 → 246 HTTP requests |

For each model, 24 trials placed one simulated order, and 12 correctly declined to buy. None placed an ineligible order. The display change affected effort, with no observed accuracy lift. In this sample, Muse used 19 fewer tool calls across 18 paired observations (11.2% fewer), and Codex used 9 fewer (4.7%). The counts are not directly comparable across interfaces. The control buyer's V0→V1 improvement comes from correcting a deliberately weak hand-written rule. It is not evidence that an LLM retrained itself.

## Accounting and limitations

- A [separate Meta Muse browser check](docker/muse-buy-japan-esim.json) completed ES-01 via Harbor, a Docker Playwright browser and the direct Meta API. It scored 1/1 after 42 browser calls including one recovered error. This run is outside the matrix. Notte and a remote TraceRoot upload were not verified in this snapshot.
- The [Muse records](agents/) use Meta Chat Completions, standard mode, low effort, six concurrent workers at most. Returned model IDs were checked on each of 290 successful API responses. These calls produced 321 local tool requests. The API reported 614,471 input tokens including 339,945 cached tokens, plus 100,596 output tokens. Counts exclude development and browser trials. No actual bill was collected.
- The [Codex records](codex/) use 36 ephemeral CLI sessions, a local stdio MCP server and up to three workers. User task and guidance hashes match across providers. The system prompts, serialization and serving stacks differ. Calls and elapsed times are descriptive. Muse's aggregate elapsed time was higher on linked trials despite fewer actions.
- The [control data](runs.json) and [summary](summary.md) use a deterministic HTML buyer. The nine task/catalog combinations are synthetic variants, not independent customers. One sample per cell only. No result establishes sales uplift or general agent superiority.
- Seed 20261215 determines the catalogs and scheduling order. The model loop shuffles all 36 trials. The control shuffles cells within each pair. The three base scenarios are separate from the measured variants. There are no provider fallbacks.
- Early Codex setup followed a login redirect and logged a catalog response that the buyer did not see. The final harness skips that redirect. We replayed the buyer's actual selections and messages with clean login state, excluding automatic events. All [36 Codex grades](codex-replay.json) and [36 Muse grades](agents-replay.json) were identical. Replays use new worlds with the recorded choices, not new model completions.
- Browser trials and the [Docker gates](docker/gates.json) are separate. Three host Codex sessions drove the Docker Playwright browser against the original tasks. All three passed. One or more UI calls returned an error in two runs before the agent recovered. [Repeated reference grades](docker/determinism.json) agreed on all three tasks. A local smol VM also passed the three scripted gates with networking off. TraceRoot dry-run accepted both Harbor job directories covering three valid results. Dry-run does not establish an upload.
- Setup failures were not scored. The first local MCP connection lacked unattended access to its simulated tools. The first Docker adapter lacked an MCP capability declaration. The first Muse bridge attempts stopped on tool routing and tab selection. All were separate development sessions outside the planned matrices. No real carrier, payment or activation was involved.

## Reproduction

Generate the report from this snapshot without any model call:

```sh
python3 reports/esim_report.py --input evidence/esim/runs.json --agents evidence/esim/agents --comparison evidence/esim/codex --output report.html
```

The [repository instructions](../../README.md) cover fresh runs. Keep new output in a separate directory. Original reference YAML, evaluation code, model trial evidence and generated task files are included. Model transcripts, raw infrastructure logs and credentials are excluded.
