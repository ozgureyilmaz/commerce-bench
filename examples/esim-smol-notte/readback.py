"""Read a saved private trial back from TraceRoot and Notte, without uploading it again."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
import logging
import os
import tempfile
from pathlib import Path

from dotenv import dotenv_values
from notte_sdk import NotteClient
from traceroot_harbor.client import trace_summary
from traceroot_harbor.importer import job_connection
from traceroot_harbor.jobdir import read_job
from traceroot_harbor.plan import build_plan
from traceroot_harbor.spans import build_trace
from traceroot_harbor.verify import VerifyReport, verify_partition

def save_readback(job_dir, details):
    # Write a new private inode even if an earlier output was world-readable.
    with tempfile.NamedTemporaryFile(mode="w", dir=job_dir, delete=False) as tmp:
        json.dump(details, tmp, indent=2)
        tmp.write("\n")
    os.replace(tmp.name, job_dir / "readback.json")
    public_fields = ("status", "scored_count", "errors", "checks_passed", "checks_total",
                     "scores", "notte_closed", "model", "model_calls", "remote_browser_spans")
    print(json.dumps({k: details[k] for k in public_fields if k in details}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", type=Path)
    args = parser.parse_args()
    job_dir = args.job.resolve(strict=True)
    keys = dotenv_values(".env", interpolate=False)
    os.environ.update(TRACEROOT_API_KEY=keys["TRACEROOT_API_KEY"],
                      TRACEROOT_HOST_URL="https://app.traceroot.ai")
    job = read_job(job_dir)
    part, = build_plan(job).partitions
    item, = part.trials
    local = item.trial.dir
    links = json.loads((local / "verifier/links.json").read_text())
    local_grade = json.loads((local / "verifier/grade.json").read_text())
    report = VerifyReport()
    with job_connection(job) as (client, state):
        run_id = state.partition(part.key).get("run_id")
        if not run_id:
            raise SystemExit("TraceRoot has no saved synchronization for this job.")
        verify_partition(client, part, run_id, report,
                         {item.trace_id: build_trace(item.trial)}, wait_seconds=30)
        run = client.read_run(run_id)
        trace = client.get_trace(item.trace_id)
    if not trace:
        raise SystemExit("Missing TraceRoot trace")
    spans = trace["spans"]
    summary = trace_summary(trace)
    scores = {s["name"]: s["value"] for s in run["scores"] if s["name"] in
              {"task_completion", "trusted_completion", "reward"}}
    names = [str(s.get("name","")) for s in spans]
    kinds = Counter(str(s.get("kind",s.get("span_type","unknown"))) for s in spans)
    expected = links["notte.session_sha256"]
    with NotteClient(api_key=keys["NOTTE_API_KEY"], server_url="https://api.notte.cc") as notte:
        sessions = notte.sessions.list(page_size=30, only_active=False)
        session = next((s for s in sessions if sha256(s.session_id.encode()).hexdigest() == expected), None)
        if session is None:
            raise SystemExit("Matching Notte session missing from recent history")
        closed = session.status == "closed"
    details = {"job":job.name, "model":links["meta.returned_models"], "model_calls":links["meta.calls"],
               "notte_closed":closed, "notte_seconds":session.duration.total_seconds(),
               "run_id":run_id, "trace_id":item.trace_id, "evaluation_name":part.evaluation_name,
               "status":run["status"],"scored_count":run["scored_count"],"errors":run["errored_count"],
               "checks_passed":sum(c.ok for c in report.checks), "checks_total":len(report.checks),
               "scores":scores, "span_stats":summary,"span_kinds":dict(kinds),
               "remote_browser_spans":sum("browser_" in n for n in names)}
    save_readback(job_dir, details)
    if (report.exit_code or not closed or run["status"]!="completed" or run["scored_count"]!=1
            or run["errored_count"] or len(scores)!=3 or not all(local_grade[k]==v for k,v in scores.items())
            or scores.get("trusted_completion")!=1):
        raise SystemExit("Live trial did not pass every independent check.")


if __name__ == "__main__":
    logging.disable(logging.INFO)
    main()
