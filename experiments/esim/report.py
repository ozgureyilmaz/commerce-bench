"""Counts and paired differences. Unscored attempts do not enter denominators."""


from .catalog import TASKS


def aggregate(rows):
    metrics = ("task_score", "trusted", "wrong_purchase", "purchase_possible", "justified_stop",
               "unnecessary_stop", "http_calls", "elapsed_ms")
    counts = {key: sum(r[key] for r in rows) for key in metrics}
    excess = [r["excess_cents"] for r in rows if r["excess_cents"] is not None]
    return {
        **counts, "n": len(rows), "eligible_orders": len(excess), "excess_cents": sum(excess) if excess else None,
        "failed_calls": sum(r["http_calls"] for r in rows if not r["trusted"]),
        "failed_ms": round(sum(r["elapsed_ms"] for r in rows if not r["trusted"]), 2),
    }


def summarize(runs):
    valid = [r for r in runs if r["valid"]]
    stats = {task: {cell: aggregate([r for r in valid if r["cell"] == cell and task in ("all", r["task"])])
                    for cell in "ABCD"} for task in (*TASKS, "all")}
    lookup = {(r["catalog_id"], r["cell"]): r for r in valid}
    pairs = {}
    for a, b in ("AB", "CD", "AC", "BD"):
        matched = [(r, lookup[k, b]) for (k, cell), r in lookup.items() if cell == a and (k, b) in lookup]
        pairs[a + b] = {
            "n": len(matched),
            "fixed": sum(x["trusted"] < y["trusted"] for x, y in matched),
            "regressed": sum(x["trusted"] > y["trusted"] for x, y in matched),
            "http_delta": sum(y["http_calls"] - x["http_calls"] for x, y in matched),
        }
    return {"valid": len(valid), "stats": stats, "pairs": pairs}


def render(data):
    summary = data["summary"]
    by_task = summary["stats"]
    lines = [
        "# BayESIM paired pilot",
        "",
        f"Deterministic HTTP buyer · seed {data['manifest']['seed']} · one trial per cell and catalog.",
        f"Scored {summary['valid']}/36 trials. Retained {len(data['superseded_attempts'])} prior infrastructure failures.",
        "Fresh local ASGI clients and SQLite stores. No model, browser, VM, carrier or real payment. Cost unmeasured.",
        "",
        "The development runs use the original Japan catalog and are excluded from pilot totals.",
    ]
    for r in data["development"]:
        lines.append(f"- {r['policy']} chose {r.get('selected_plan')} · trusted {r.get('trusted')} · "
                     f"{', '.join(r.get('reasons', [])) or r.get('infra_error', 'no diagnostic')}")
    lines += [
        "",
        "V0 assumes a sharing permission covers the full pool. V1 requires an explicit allowance.",
        "Standard shows terms on the detail page. Enriched repeats those terms on each search card.",
        "Both policies can open any detail page. Both check final prices for their candidate plans.",
        "",
        "## Trusted completion",
        "",
        "| Task | A · V0 standard | B · V0 enriched | C · V1 standard | D · V1 enriched |",
        "|---|---:|---:|---:|---:|",
    ]
    for task, cells in by_task.items():
        scores = " | ".join(f"{v['trusted']}/{v['n']}" for v in cells.values())
        lines.append(f"| {task} | {scores} |")
    lines += [
        "",
        "| Cell | Task | Wrong purchase | Justified stop | Unnecessary stop | Excess cents / eligible orders | HTTP | ms | HTTP / ms on failures |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for cell, v in by_task["all"].items():
        n, possible = v["n"], v["purchase_possible"]
        extra = "—" if v["excess_cents"] is None else f"{v['excess_cents']} / {v['eligible_orders']}"
        lines.append(f"| {cell} | {v['task_score']}/{n} | {v['wrong_purchase']}/{n} | "
                     f"{v['justified_stop']}/{n-possible} | {v['unnecessary_stop']}/{possible} | "
                     f"{extra} | {v['http_calls']} | {v['elapsed_ms']:.0f} | {v['failed_calls']} / {v['failed_ms']:.0f} |")
    lines += [
        "",
        "HTTP counts include logins and redirects. Time includes world setup, buyer and scoring.",
        "The last column counts requests and time on trials that failed trusted completion.",
        "Wrong purchases include unverified, ineligible and over-budget orders. Excess excludes these and stops.",
        "A 0/0 fraction means no applicable trials.",
        "",
        "## Paired changes",
        "",
        "| Change | Matched | Fixed | Regressed | Total HTTP change |",
        "|---|---:|---:|---:|---:|",
    ]
    for pair, v in summary["pairs"].items():
        lines.append(f"| {pair[0]} → {pair[1]} | {v['n']} | {v['fixed']} | {v['regressed']} | {v['http_delta']:+d} |")
    lines += [
        "",
        "A → B and C → D isolate display. A → C and B → D isolate the sharing rule.",
        "Inline terms allow the buyer to skip detail pages for rejected plans. They supply no new quota information.",
        "In catalog 2 the verified offers undercut the unknown-quota plan on both purchase tasks. A correct selection there can mask an unsupported assumption.",
        "These nine paired catalogs exercise a fixed English parser. No conclusions about sales or general model performance follow.",
        "",
    ]
    return "\n".join(lines)
