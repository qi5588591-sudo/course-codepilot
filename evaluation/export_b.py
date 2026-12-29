"""Read-only accounting and scored observation export. No credentials or HTTP requests."""
import csv
import json
import math
from collections import Counter
from statistics import median

from evaluation.acceptance_b import DATA, check_evidence, rowpath, schedule
from evaluation.meter import Ledger
from evaluation.protocol import RESULTS, read_json, write_json


def csv_file(path, data):
    if not data:
        return
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(data[0]))
        writer.writeheader()
        writer.writerows(data)


def totals(calls):
    return dict(calls=len(calls), input_tokens=sum(c.get("usage", {}).get("prompt_tokens", 0) for c in calls),
                output_tokens=sum(c.get("usage", {}).get("completion_tokens", 0) for c in calls),
                hit_tokens=sum(c.get("usage", {}).get("prompt_cache_hit_tokens", 0) for c in calls),
                model_ms=sum(c.get("duration_ms", 0) for c in calls),
                estimated_cny=round(sum(c.get("estimated_cny", 0) for c in calls), 8),
                conservative_cny=round(sum(c["charged"] for c in calls) / 1e6, 6))


def observations(row, calls):
    slot = row["slot"]
    key, _, arm = slot.rpartition("-")
    if not key:
        key, arm = slot, ""
    family = DATA[key]["kind"] if key in DATA else {"F": "feature", "P": "project", "W": "workflow"}[key[0]]
    base = dict(case=key, family=family, arm=arm, task=row.get("task", ""), language=row.get("language", "python"),
                status=row["status"], test_sha256=row.get("test_sha256") or row.get("validation", {}).get("tests_sha256", ""),
                elapsed_ms=row["duration_ms"]-row.get("C", {}).get("extra_ms", 0),
                context_estimate=row.get("context_tokens"), repairs=0, api_reuse=row.get("reused_api"), selected=len(row.get("selected", [])) if family == "project" else None,
                relevant=None, gold=None, cited=None, in_range=None, completed=row.get("completed"),
                dependency_changed=row.get("dependency_changed"))
    if family == "project":
        base.update(relevant=len(set(row["selected"]) & set(row["gold"])), gold=len(row["gold"]))
    if family in ("project", "workflow"):
        snapshot = row["snapshot"]
        base.update(repairs=snapshot["rounds"],
                    cited=sum(len(c.get("output", {}).get("citations", [])) for c in calls),
                    in_range=sum(len(step.get("output", {}).get("citations", [])) for step in snapshot["steps"]))
    if family in ("generate", "fix") and arm == "B":
        yield {**base, **totals(calls[:1])}
        # C reuses B. Only the marginal work is counted here so totals cannot double-count B.
        yield {**base, "arm": "C", "status": row["C"]["status"], "repairs": row["C"]["repairs"],
               "elapsed_ms": row["C"].get("extra_ms", 0), **totals(calls[1:])}
    else:
        yield {**base, **totals(calls)}


def summarize(data, calls):
    summary = {**totals(calls), "observations": len(data), "groups": {},
               "pending": sum(c["state"] != "done" for c in calls),
               "invalid": sum("error" in c for c in calls)}
    latency = sorted(c["duration_ms"] for c in calls if "duration_ms" in c)
    if latency:
        summary.update(median_call_ms=median(latency), p95_call_ms=latency[math.ceil(.95*len(latency))-1])
    for family in ("generate", "fix", "python45", "project", "workflow", "feature"):
        kinds = ("generate", "fix") if family == "python45" else (family,)
        for arm in ("ABC" if family not in ("workflow", "feature") else [""]):
            selected = [r for r in data if r["family"] in kinds and r["arm"] == arm]
            if not selected:
                continue
            group = {"n": len(selected), "statuses": dict(Counter(r["status"] for r in selected))}
            if family != "feature":
                group["passed"] = group["statuses"].get("passed", 0)
            # C's end-to-end values include the common B answer, its validation and any feedback rounds.
            charged_rows = selected
            if arm == "C" and family != "project":
                initial = {r["case"]: r for r in data if r["family"] in kinds and r["arm"] == "B"}
                failures = [r for r in selected if initial[r["case"]]["status"] in ("syntax_error", "failed")]
                corrected = sum(r["status"] == "passed" for r in failures)
                defect_count = len(failures)
                group.update(eligible=defect_count, recovered=corrected,
                             recovery_rate=corrected/defect_count if defect_count else None,
                             mean_repairs=sum(r["repairs"] for r in failures)/defect_count if defect_count else None)
                charged_rows = selected + list(initial.values())
            group["mean"] = {field: round(sum(r[field] for r in charged_rows)/len(selected), 8) for field in (
                "input_tokens", "output_tokens", "model_ms", "elapsed_ms", "estimated_cny")}
            if family == "project":
                for field in ("api_reuse", "relevant", "gold", "selected", "cited", "in_range", "context_estimate"):
                    group[field] = sum(r[field] for r in selected)
            if family == "workflow":
                group["completed_and_passed"] = sum(r["completed"] and r["status"] == "passed" for r in selected)
            summary["groups"][family + arm] = group
    return summary


def export(root):
    path = root / "calls.sqlite3"
    if not path.exists():
        raise ValueError("没有可用的请求台账")
    ledger = Ledger(path)
    calls = ledger.rows()
    csv_file(root / "calls.csv", [
        {"id": c["id"], "started": c["started"], "state": c["state"], "action": c.get("action"),
         "incident": c.get("incident"),
         "invalid": "error" in c, **totals([c])} for c in calls])
    if any(c["state"] != "done" for c in calls):
        write_json(root / "summary.json", summarize([], calls))
        return
    check_evidence(root, ledger, require_pilot=False)
    pilot, rest = schedule()
    rows = [read_json(rowpath(root, slot)) for slot in pilot+rest if rowpath(root, slot).exists()]
    indexed = {c["id"]: c for c in calls}
    data = [v for row in rows for v in observations(row, [indexed[i] for i in row["calls"]])]
    csv_file(root / "observations.csv", data)
    with (root / "raw.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps({**r, "trace": [indexed[i] for i in r["calls"]]}, ensure_ascii=False) + "\n")
    summary = summarize(data, calls)
    summary.update(finished_slots=len(rows), expected_slots=len(pilot+rest),
                   unassigned_calls=len(calls)-sum(len(row["calls"]) for row in rows))
    write_json(root / "summary.json", summary)


if __name__ == "__main__":
    export(RESULTS)
