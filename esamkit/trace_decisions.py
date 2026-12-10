"""
The SE's decisions on suggested traces and suggested test links.

A document states a trace on a requirement's `Traces to:` line. When it does
not, ESAM can suggest one (esamkit/trace_suggestions.py), and an SE confirms
or rejects the suggestion. The decision is kept here, in a file beside the
documents, not in the graph: the graph is rebuilt from the documents, and
every rebuild applies the confirmed decisions again (traceability.extract).

    decisions:
      - requirement: SW-SRS-BRK-010          # the lower requirement (software)
        parent: SYS-SSDD-SUSP-040            # the one it sits under (system)
        decision: confirmed                  # or rejected
        by: anickita
        at: "2026-12-10"
        note: ""
        score: 0.83                          # the suggestion's similarity, for the record

A confirmed trace is a TRACES_TO link like one a document states, marked
`origin: se_decision` with who and when. A rejected one is never suggested
again. A later decision on the same pair replaces the earlier one.

Test links (esamkit/test_suggestions.py) are kept in the same file, marked
`link: verifies`:

      - link: verifies
        test_case: TC-BRK-021                # the test case
        requirement: SW-SRS-BRK-031          # the requirement it verifies
        decision: confirmed
        by: anickita
        at: "2026-12-10"

A confirmed one is a VERIFIES link like one an STD's `Verifies:` line states,
marked `origin: se_decision`. An entry with no `link` is a trace.
"""

from __future__ import annotations

import datetime as _dt
from pathlib import Path

import yaml

CONFIRMED, REJECTED = "confirmed", "rejected"
VERIFIES = "verifies"
_HEADER = ("# The SE's decisions on suggested traces and test links (python -m crew.main traces / tests ...).\n"
           "# Written by ESAM; applied every time the graph is built. See esamkit/trace_decisions.py.\n")


def load(path: Path | str | None) -> list[dict]:
    """Every decision in the file, oldest first. No file: none."""
    if path is None or not Path(path).is_file():
        return []
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    out = []
    for d in data.get("decisions") or []:
        if not (isinstance(d, dict) and d.get("requirement") and d.get("decision") in (CONFIRMED, REJECTED)):
            continue
        if d.get("link") == VERIFIES and d.get("test_case"):
            out.append({**d, "test_case": str(d["test_case"]), "requirement": str(d["requirement"])})
        elif not d.get("link") and d.get("parent"):
            out.append({**d, "requirement": str(d["requirement"]), "parent": str(d["parent"])})
    return out


def _is_test_link(d: dict) -> bool:
    return d.get("link") == VERIFIES


def latest(decisions: list[dict]) -> dict[tuple[str, str], dict]:
    """The trace decision that stands for each (requirement, parent) pair: the last one written."""
    return {(d["requirement"], d["parent"]): d for d in decisions if not _is_test_link(d)}


def pairs(decisions: list[dict], decision: str) -> set[tuple[str, str]]:
    return {pair for pair, d in latest(decisions).items() if d["decision"] == decision}


def latest_verifies(decisions: list[dict]) -> dict[tuple[str, str], dict]:
    """The test-link decision that stands for each (test case, requirement) pair."""
    return {(d["test_case"], d["requirement"]): d for d in decisions if _is_test_link(d)}


def verifies_pairs(decisions: list[dict], decision: str) -> set[tuple[str, str]]:
    return {pair for pair, d in latest_verifies(decisions).items() if d["decision"] == decision}


def record(path: Path | str, requirement: str, parent: str, decision: str, by: str,
           note: str = "", score: float | None = None, today: str | None = None) -> dict:
    """Write a decision, replacing any earlier one on the same pair. Returns it."""
    if decision not in (CONFIRMED, REJECTED):
        raise ValueError(f"decision must be {CONFIRMED} or {REJECTED}")
    if requirement == parent:
        raise ValueError("a requirement cannot trace to itself")
    entry = {"requirement": requirement, "parent": parent, "decision": decision, "by": by,
             "at": today or _dt.date.today().isoformat(), "note": note}
    if score is not None:
        entry["score"] = round(float(score), 3)
    kept = [d for d in load(path) if _is_test_link(d) or (d["requirement"], d["parent"]) != (requirement, parent)]
    _write(path, kept + [entry])
    return entry


def record_verifies(path: Path | str, test_case: str, requirement: str, decision: str, by: str,
                    note: str = "", score: float | None = None, today: str | None = None) -> dict:
    """Write a decision on a suggested test link, replacing any earlier one on the same pair. Returns it."""
    if decision not in (CONFIRMED, REJECTED):
        raise ValueError(f"decision must be {CONFIRMED} or {REJECTED}")
    entry = {"link": VERIFIES, "test_case": test_case, "requirement": requirement, "decision": decision, "by": by,
             "at": today or _dt.date.today().isoformat(), "note": note}
    if score is not None:
        entry["score"] = round(float(score), 3)
    kept = [d for d in load(path) if not _is_test_link(d) or (d["test_case"], d["requirement"]) != (test_case, requirement)]
    _write(path, kept + [entry])
    return entry


def _write(path: Path | str, decisions: list[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(_HEADER + yaml.safe_dump({"decisions": decisions}, sort_keys=False, allow_unicode=True), encoding="utf-8")
    tmp.replace(path)


def apply(vertices: list, edges: list, decisions: list[dict]) -> list[tuple[str, str]]:
    """Add the confirmed traces of requirements, and the confirmed test links of
    test cases, among `vertices` (traceability.Extracted).

    The parent is added to the requirement's `traces_to`, as if its document
    named it, and listed in `traces_confirmed_by_se`; a TRACES_TO link marked
    with its origin is added. Whether the parent exists and sits a level above
    is checked where every trace is (traceability.kept_links, the review).
    Returns the (requirement, parent) and (test case, requirement) pairs applied."""
    from .baseline import Edge

    by_id = {v.eid: v for v in vertices if v.label == "Requirement"}
    applied = []
    for (child, parent), d in sorted(latest(decisions).items()):
        if d["decision"] != CONFIRMED or child not in by_id:
            continue
        props = by_id[child].props
        props["traces_to"] = list(dict.fromkeys([*(props.get("traces_to") or []), parent]))
        props["traces_confirmed_by_se"] = list(dict.fromkeys([*(props.get("traces_confirmed_by_se") or []), parent]))
        edges.append(Edge(child, parent, "TRACES_TO", {"origin": "se_decision", "by": d.get("by", ""),
                                                        "at": str(d.get("at", ""))}))
        applied.append((child, parent))
    tests = {v.eid: v for v in vertices if v.label == "TestCase"}
    for (test, requirement), d in sorted(latest_verifies(decisions).items()):
        if d["decision"] != CONFIRMED or test not in tests:
            continue
        props = tests[test].props
        props["verifies"] = list(dict.fromkeys([*(props.get("verifies") or []), requirement]))
        props["verifies_confirmed_by_se"] = list(dict.fromkeys([*(props.get("verifies_confirmed_by_se") or []), requirement]))
        edges.append(Edge(test, requirement, "VERIFIES", {"origin": "se_decision", "by": d.get("by", ""),
                                                         "at": str(d.get("at", ""))}))
        applied.append((test, requirement))
    return applied
