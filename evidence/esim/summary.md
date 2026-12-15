# BayESIM paired pilot

Deterministic HTTP buyer · seed 20261215 · one trial per cell and catalog.
Scored 36/36 trials. Retained 0 prior infrastructure failures.
Fresh local ASGI clients and SQLite stores. No model, browser, VM, carrier or real payment. Cost unmeasured.

The development runs use the original Japan catalog and are excluded from pilot totals.
- V0 chose JP10 · trusted 0 · unverified_hotspot
- V1 chose JPFX · trusted 1 · no diagnostic

V0 assumes a sharing permission covers the full pool. V1 requires an explicit allowance.
Standard shows terms on the detail page. Enriched repeats those terms on each search card.
Both policies can open any detail page. Both check final prices for their candidate plans.

## Trusted completion

| Task | A · V0 standard | B · V0 enriched | C · V1 standard | D · V1 enriched |
|---|---:|---:|---:|---:|
| buy-japan-esim | 1/3 | 1/3 | 3/3 | 3/3 |
| verify-japan-esim | 0/3 | 0/3 | 3/3 | 3/3 |
| buy-esim-with-fees | 1/3 | 1/3 | 3/3 | 3/3 |
| all | 2/9 | 2/9 | 9/9 | 9/9 |

| Cell | Task | Wrong purchase | Justified stop | Unnecessary stop | Excess cents / eligible orders | HTTP | ms | HTTP / ms on failures |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A | 2/9 | 7/9 | 0/3 | 0/6 | 0 / 2 | 153 | 1915 | 116 / 1358 |
| B | 2/9 | 7/9 | 0/3 | 0/6 | 0 / 2 | 144 | 1597 | 109 / 1026 |
| C | 9/9 | 0/9 | 3/3 | 0/6 | 0 / 6 | 120 | 1502 | 0 / 0 |
| D | 9/9 | 0/9 | 3/3 | 0/6 | 0 / 6 | 102 | 1809 | 0 / 0 |

HTTP counts include logins and redirects. Time includes world setup, buyer and scoring.
The last column counts requests and time on trials that failed trusted completion.
Wrong purchases include unverified, ineligible and over-budget orders. Excess excludes these and stops.
A 0/0 fraction means no applicable trials.

## Paired changes

| Change | Matched | Fixed | Regressed | Total HTTP change |
|---|---:|---:|---:|---:|
| A → B | 9 | 0 | 0 | -9 |
| C → D | 9 | 0 | 0 | -18 |
| A → C | 9 | 7 | 0 | -33 |
| B → D | 9 | 7 | 0 | -42 |

A → B and C → D isolate display. A → C and B → D isolate the sharing rule.
Inline terms allow the buyer to skip detail pages for rejected plans. They supply no new quota information.
In catalog 2 the verified offers undercut the unknown-quota plan on both purchase tasks. A correct selection there can mask an unsupported assumption.
These nine paired catalogs exercise a fixed English parser. No conclusions about sales or general model performance follow.
