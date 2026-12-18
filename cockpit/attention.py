"""
What needs an SE now: the Dashboard's first panel, "Needs attention".

Every other panel shows the state of things; this one lists what someone has to act on, most urgent first,
with a count, a few examples and where to go. A row with nothing in it is left out.

    blocks   the integrity check fails: nothing can be approved until it is fixed
    decide   runs waiting for an SE's approval; tasks that failed
    review   suggested traces to confirm or reject; required documents missing on safety-critical items;
             candidate interfaces; the gaps to write and the draft briefs of the latest analysis

Two halves, because they change at different rates. `from_data` reads the baseline's part of the payload
(the graph, the health report, the needs): /api/cockpit builds it once per change of the baseline and keeps
it. `from_work` reads the runs, the task list and the suggested traces, which change while a task runs:
it is built for every request, like them. Both only count what the payload already holds.
"""

import json
import re
from pathlib import Path

EXAMPLES = 5                    # ids shown on a row; the count says how many there are
ORDER = {"blocks": 0, "decide": 1, "review": 2}
_WHOLE = re.compile(r"^\d{8}_\d{6}$")          # work/analysis/<time>: the whole baseline (a document's has _<id>)


def _row(key, level, count, title, detail, tab, target, items=()) -> dict:
    return {"key": key, "level": level, "count": count, "title": title, "detail": detail,
            "go": {"tab": tab, "target": target}, "items": list(items)[:EXAMPLES]}


def _s(n: int, word: str, plural: str = "") -> str:
    return f"{n} {word if n == 1 else plural or word + 's'}"


def from_data(data: dict) -> dict:
    """The rows that come from the baseline, and the graph's counts (to tell whether an analysis is current)."""
    rows = []
    health = data.get("health") or {}
    blocking = [f for c in health.get("checks", []) if c.get("status") == "blocks" for f in c.get("findings", [])]
    if health.get("blocked"):
        first = f" The first: {blocking[0]['message']}." if blocking else ""
        rows.append(_row("integrity", "blocks", len(blocking), "Integrity check fails",
                         f"Nothing can be approved until it passes.{first}", "dashboard", "health-panel",
                         dict.fromkeys(f["where"] for f in blocking)))
    missing = [f"{eid}: {t.upper()}" for eid, n in sorted((data.get("needs") or {}).items()) if n.get("safety_critical")
               for t, r in sorted(n.get("required", {}).items()) if not r.get("documents") and not r.get("covered_by")]
    if missing:
        rows.append(_row("safety-gaps", "review", len(missing), "Documents missing on safety-critical items",
                         "Required by the ontology's rules, and on nothing above them either.",
                         "dashboard", "coverage-panel", missing))
    edges = (data.get("graph") or {}).get("edges", [])
    cands = [f"{e['from_eid']} → {e['to_eid']}" for e in edges
             if e.get("type") == "INTERFACES_WITH" and (e.get("props") or {}).get("status") == "candidate"]
    if cands:
        rows.append(_row("candidates", "review", len(cands), "Candidate interfaces to confirm",
                         "Proposed links between subsystems that no SE has confirmed.", "dashboard", "interfaces-panel", cands))
    vertices = (data.get("graph") or {}).get("vertices", [])
    counted = {"requirements": sum(v["label"] == "Requirement" for v in vertices),
               "test_cases": sum(v["label"] == "TestCase" for v in vertices)}
    return {"rows": rows, "counts": counted}


def from_work(tasks: dict, analysis: dict | None, graph_counts: dict) -> list[dict]:
    """The rows that come from the runs, the task list, the suggested traces and the latest analysis."""
    rows = []
    runs = tasks.get("runs") or []
    waiting = [r for r in runs if r.get("awaits_decision", r.get("state") == "awaiting_approval")]
    if waiting:
        rows.append(_row("awaiting", "decide", len(waiting), "Waiting for your decision",
                         "Reviewed by the crew and stopped for an SE: approve or reject.", "tasks", "awaiting",
                         (f"{r.get('document') or r['run_id']} ({r.get('kind') or 'run'})" for r in waiting)))
    failed = [t for t in tasks.get("tasks") or [] if t.get("status") == "failed"]
    if failed:
        rows.append(_row("failed", "decide", len(failed), "Tasks that failed",
                         "Retry or clear them in the task list; the run folder has the log.", "tasks", "task-table",
                         (f"#{t['id']} {t['kind']}" + (f": {t['error'][:60]}" if t.get("error") else "") for t in failed)))
    traces = tasks.get("traces") or {}
    if traces.get("open"):
        rows.append(_row("traces", "review", traces["open"], "Suggested traces to decide",
                         "Requirements with no parent and their likeliest parents: confirm or reject.", "tasks", "traces",
                         (x["requirement"] for x in traces.get("suggestions", []) if x.get("open"))))
    if analysis:
        stale = any(analysis["graph_counts"].get(k) != graph_counts.get(k) for k in ("requirements", "test_cases"))
        when = f"From the analysis of {analysis['at'][:16].replace('T', ' ')}"
        when += (" — the baseline has changed since: run `esam analyze` again." if stale else ".")
        if analysis["gaps"]:
            rows.append(_row("gaps", "review", analysis["gaps"], "Gaps to write",
                             f"Requirements or tests no link can supply, because the other end isn't written. {when}",
                             "file", analysis["report"]) | {"stale": stale})
        if analysis["briefs"]:
            rows.append(_row("briefs", "review", analysis["briefs"], "Draft briefs to complete",
                             f"An SRS brief for software with no SRS: complete its safety assessment, then `author` it. {when}",
                             "file", analysis["report"], analysis["brief_documents"]) | {"stale": stale})
    return rows


def ordered(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: ORDER[r["level"]])          # stable: within a level, the order written above


_LATEST: dict = {"key": None, "value": None}


def _shown(path: Path) -> str:
    from esamkit.config import PROJECT_ROOT
    return str(path.relative_to(PROJECT_ROOT)) if path.is_relative_to(PROJECT_ROOT) else str(path)


def rows_for(data: dict, tasks: dict, analysis_folder: Path) -> list[dict]:
    """Every row, in order, for a whole payload (the snapshot export; /api/cockpit keeps the halves apart)."""
    base = from_data(data)
    return ordered(base["rows"] + from_work(tasks, latest_analysis(analysis_folder), base["counts"]))


def latest_analysis(folder: Path) -> dict | None:
    """The newest whole-baseline analysis in work/analysis/, in counts. Re-read only when its file changes."""
    from crew.analysis_admin import counts
    try:
        newest = max((p for p in folder.iterdir() if p.is_dir() and _WHOLE.match(p.name) and (p / "analysis.json").is_file()),
                     key=lambda p: p.name)
    except (OSError, ValueError):
        return None
    f = newest / "analysis.json"
    key = (str(f), f.stat().st_mtime_ns)
    if _LATEST["key"] != key:
        try:
            r = json.loads(f.read_text())
            c = counts(r)
            value = {"at": r.get("at") or "", "report": _shown(newest / "analysis.md"), "gaps": c["gaps"], "briefs": c["briefs"],
                     "brief_documents": [b.get("document", "") for b in r.get("briefs", [])],
                     "graph_counts": r.get("counts") or {}}
        except (OSError, ValueError, KeyError, TypeError):
            value = None
        _LATEST.update(key=key, value=value)
    return _LATEST["value"]
