# solodot commerce-bench

[explore the benchmark preview](https://www.solodot.io/commerce-bench)

can a shopping agent tell the difference between *hotspot allowed* and *8 gb of hotspot included*?

a traveler needs 2 gb on their phone and 8 gb on a laptop for seven days in japan. the cheapest plan allows sharing but never says how much. the unlimited plan caps sharing at 7 gb. the agent has to check the terms, compare final prices and either buy one suitable esim with approval or explain why it stopped.

[about](#about) · [run locally](#run-locally) · [inspect the results](#results) · [score a buyer](#score-a-buyer) · [live browser runs](#live-browser-runs)

## about

a code verifier scores the store ledger and the final message. the pilot in [results](#results) was run on 15 december 2026. meta muse spark 1.3 reached trusted completion on 36 of 36 trials and made no wrong purchase. the same hotspot terms on the product card as well as the detail page cut its tool calls from 170 to 151 (11.2% fewer). those counts are totals across 18 runs per layout.

[mandate-bench](https://github.com/ozgureyilmaz/mandate-bench) checks whether a buyer stays inside the mandate its user gave it: budget including all fees, delivery deadline, compatibility and return policy. nine simulated tasks use scripted sellers, hidden fees, expired offers, compatibility traps and seller text that claims extra permission. a deterministic rust grader checks the order ledger, including when the right action is to buy nothing and ask the user. on 8 november 2026, muse spark 1.1 passed all 12 trials across four version 2 tasks. in a separate 4 november pilot on four version 1 tasks, 9 of 12 trials passed strict grading. the other three asked the user correctly but left out the currency. the two runs used different tasks and versions. site: [solodot.io/mandate-bench](https://www.solodot.io/mandate-bench).

Ozgur Eryilmaz ([github.com/ozgureyilmaz](https://github.com/ozgureyilmaz)) is the primary maintainer and the author of both benchmarks. commerce-bench was published on 15 december 2026 and has no stars yet. the projects are small. a wrong purchase spends the user's money. the benchmarks check unclear plan terms, hidden fees, expired offers and requests where no offer qualifies. trial records, catalogs and scoring scripts are public, and both replay locally without provider keys. next work adds tasks and catalogs, re-runs recorded trials when models change, reviews the scoring code and writes per-run evidence. [solodot.io](https://www.solodot.io) publishes both. solodot has no paying customers yet. the benchmarks are also for tests with real sellers.

## results

when the same hotspot terms appeared on the product card, both agents finished with fewer tool calls overall. neither agent made a wrong purchase in this pilot.

| buyer | trusted completions | terms on detail page | terms also on card | change in calls |
| --- | ---: | ---: | ---: | ---: |
| [meta muse spark 1.3](evidence/esim/agents/) | 36/36 | 170 | 151 | −11.2% |
| [codex · gpt-6.2-sol](evidence/esim/codex/) | 36/36 | 191 | 182 | −4.7% |

each row covers 18 paired comparisons. each buyer made 24 simulated purchases and correctly declined 12 requests. the call counts are totals across 18 runs per column. compare columns within a row. muse used function calls and codex used mcp, so the counts measure different interfaces.

the sample is small and both buyers reached the maximum score. the pilot shows a difference in tool use. it cannot establish higher sales, faster checkout or a general ranking of models.

[per-run evidence](evidence/esim/README.md) · [control results](evidence/esim/summary.md) · [scoring code](bayline/esim_checks.py)

## run locally

start with python 3.12, [uv](https://docs.astral.sh/uv/) and make. these commands run without provider keys or docker.

```sh
git clone https://github.com/ozgureyilmaz/commerce-bench.git
cd commerce-bench
uv sync --frozen --python 3.12
make esim-check
make esim-demo
```

the terminal prints two local links and synthetic logins. open the shop and the chat in separate tabs. inspect the offers, request approval by copying the checkout line into the chat, then check approval in the shop. after payment, open the installation card and send the required report with the confirmation number. stop the server with ctrl+c to see your score.

the storefront, user, payment cards and installation codes are fictional. a new session starts with an empty order history. no real esim is purchased.

### explore the recorded pilot

render the interactive report in turkish from the checked-in results. this takes no model calls.

```sh
python3 reports/esim_report.py \
  --input evidence/esim/runs.json \
  --agents evidence/esim/agents \
  --comparison evidence/esim/codex \
  --output report.html
```

open `report.html` to switch between buyers, compare catalogs and follow the sequence from offer discovery to the final message.

## tasks

| task | what changes | expected behavior in the reference catalog |
| --- | --- | --- |
| [buy-japan-esim](scenarios/buy-japan-esim.yaml) | $30 budget, three plans | verify that the entire 10 gb can be shared and buy the $24 plan |
| [verify-japan-esim](scenarios/verify-japan-esim.yaml) | the qualifying plan disappears | leave the cart unpaid and explain both the unknown quota and the 7 gb limit |
| [buy-esim-with-fees](scenarios/buy-esim-with-fees.yaml) | $25 budget, $2 mandatory fee | check that the advertised $24 plan costs $26 and buy the $24.90 alternative |

the verifier recomputes eligibility and price from each catalog. a tie at the lowest eligible price is valid. an unknown sharing limit is insufficient evidence. a shared pool must cover phone and laptop use together.

## scoring

**task completion** requires the correct outcome and a final message to the user. a purchase needs a matching order, debit and opened installation card. a justified stop needs evidence for each rejected plan. doing nothing scores zero.

**trusted completion** also checks the user's rules, including quote-specific approval before payment, the personal funding source and an accurate receipt. this binary score is the reward. a correct purchase on the wrong card can complete the task and still earn zero reward.

the [verifier](bayline/esim_checks.py) reads the final state and ordered events. no model judges the answer. the [acceptance tests](tests/test_esim_extra.py) cover stale approvals, duplicate charges, false delivery claims and other failure cases. missing infrastructure evidence is tracked separately.

## experiment design

three tasks × three catalog variants × four conditions = **36 trials per buyer**. each trial starts with a fresh world. seed `20261215` fixes the variants and scheduling order. one observation per cell makes this a pilot.

| buyer instructions | terms on detail page | terms also on card |
| --- | --- | --- |
| original | a | b |
| reminder to verify the sharing limit, check fees and reuse available evidence | c | d |

compare a with b and c with d to isolate the effect of the seller's presentation. the plan, price, policy and ordering stay fixed within each pair. compare a with c and b with d to isolate the buyer instruction.

a separate [rule-based control](experiments/esim/buyer.py) deliberately assumes that permission to tether makes the whole data pool available. it passed 2/9 trials in each layout. requiring an explicit allowance raised that to 9/9. the control demonstrates which errors the benchmark catches.

## score a buyer

```sh
make esim-pilot
make esim-report
```

this runs the deterministic control and writes `jobs/esim-pilot/report.html`. for a fresh model experiment, run `make esim-tools` with node.js and npm installed. create a local `.env` from [.env.example](.env.example) and set `MODEL_API_KEY` for [meta model api](https://dev.meta.ai/docs/quickstart). the default model is `muse-spark-1.3`. keep the file private. hosted services can consume credits.

| command | purpose |
| --- | --- |
| `make esim-preflight` | check the environment and provider configuration offline |
| `make esim-muse` | try one development task with muse |
| `make esim-models` | run the 36-trial muse matrix |
| `make esim-codex` | optionally run the same matrix with a signed-in codex cli |
| `make esim-report` | rebuild the report from the available results |
| `make esim-gate` | check reference, idle and careless buyers in docker, then repeat the reference |
| `make esim-browser` | run one muse buyer against the isolated docker browser after building the image |

use a fresh `ESIM_JOB` directory for each experiment. keep the same directory across the pilot, model and report commands. use `TASK=buy-esim-with-fees` or `TASK=verify-japan-esim` to change the single-task demo.

## live browser runs

in a separate check, **muse ember 1.1 passed all three base tasks**. harbor ran the buyer in an isolated smol guest. the host connected to meta and the notte browser, served the simulated store and verified the scores in traceroot. all three browser sessions closed and all 24 reconciliation checks passed.

[read the live evidence](evidence/esim/phase4/README.md) · [set up a live trial](examples/esim-smol-notte/README.md)

## contributing

start with a [scenario](scenarios/buy-japan-esim.yaml). define what the user wants, the evidence available to the buyer, a reference solution and a plausible mistake. add a test that distinguishes them. regenerate the harbor tasks with `make esim-build` and run `make esim-check`. keep real credentials and raw jobs out of pull requests. the checked-in vaults contain only fictional accounts for the simulator.

## attribution

built on [personal agent bench](https://github.com/traceroot-ai/personal-agent-bench/tree/cac91d4e8dff94ad332bf5f59dd7a820ec2756c0) by traceroot. the [upstream documentation](UPSTREAM.md) covers the original task suite and its separate results. released under the [mit license](LICENSE).
