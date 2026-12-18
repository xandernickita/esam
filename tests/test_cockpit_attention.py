"""The Dashboard's Needs attention panel (cockpit/attention.py): what each row counts, their order, and
the latest analysis. No database except where the API is called."""

import json

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from cockpit import attention as A  # noqa: E402


@pytest.fixture(scope="module")
def client(pg_dsn, baseline):
    from cockpit.app import app, get_graph, get_runs_dsn
    from esamkit.graphstores.postgres_cte import PostgresCTEGraphStore
    g = PostgresCTEGraphStore(pg_dsn)
    g.reset()
    g.load(baseline)
    app.dependency_overrides[get_graph] = lambda: g
    app.dependency_overrides[get_runs_dsn] = lambda: pg_dsn
    yield TestClient(app)
    app.dependency_overrides.clear()


def _data(blocked=True, candidate=True, missing=True):
    return {
        "health": {"blocked": blocked, "checks": [
            {"id": 5, "status": "blocks" if blocked else "pass",
             "findings": [{"where": "SRS-BRK-001", "message": "has no searchable chunks"}] * (2 if blocked else 0)},
            {"id": 3, "status": "findings", "findings": [{"where": "X", "message": "a gap, not a block"}]}]},
        "needs": {"SUB-BRK-ECU": {"safety_critical": True, "required": {
                      "std": {"documents": [], "covered_by": []} if missing else {"documents": ["STD-BRK-001"], "covered_by": []},
                      "srs": {"documents": ["SRS-BRK-001"], "covered_by": []}}},
                  "SUB-DCL": {"safety_critical": False, "required": {"std": {"documents": [], "covered_by": []}}},
                  "SUB-ENG-ECM": {"safety_critical": True, "required": {"icd": {"documents": [], "covered_by": [{"document": "ICD-1", "on": "SYS"}]}}}},
        "graph": {"vertices": [{"eid": "R1", "label": "Requirement"}, {"eid": "T1", "label": "TestCase"}],
                  "edges": [{"from_eid": "A", "to_eid": "B", "type": "INTERFACES_WITH", "props": {"status": "candidate" if candidate else "confirmed"}}]},
    }


def test_rows_from_the_baseline():
    out = A.from_data(_data())
    rows = {r["key"]: r for r in out["rows"]}
    assert rows["integrity"]["level"] == "blocks" and rows["integrity"]["count"] == 2      # only a blocking check's findings
    assert rows["integrity"]["items"] == ["SRS-BRK-001"]                                   # each place once
    assert rows["safety-gaps"]["items"] == ["SUB-BRK-ECU: STD"]     # not a non-critical one; not one covered from above
    assert rows["candidates"]["items"] == ["A → B"]
    assert out["counts"] == {"requirements": 1, "test_cases": 1}
    assert A.from_data(_data(blocked=False, candidate=False, missing=False))["rows"] == []


def test_rows_from_the_work():
    tasks = {"runs": [{"run_id": "r1", "document": "SRS-DCL-001", "kind": "review", "awaits_decision": True},
                      {"run_id": "r2", "document": "SRS-BRK-001", "kind": "review", "awaits_decision": False}],
             "tasks": [{"id": 4, "kind": "env", "status": "failed", "error": "no model"}, {"id": 5, "kind": "ask", "status": "done"}],
             "traces": {"open": 12, "suggestions": [{"requirement": "SW-1", "open": True}, {"requirement": "SW-2", "open": False}]}}
    rows = {r["key"]: r for r in A.from_work(tasks, None, {})}
    assert rows["awaiting"]["count"] == 1 and rows["awaiting"]["items"] == ["SRS-DCL-001 (review)"]
    assert rows["failed"]["items"] == ["#4 env: no model"]
    assert rows["traces"]["count"] == 12 and rows["traces"]["items"] == ["SW-1"]     # the count is every open one
    assert A.from_work({"runs": [], "tasks": [], "traces": {"open": 0}}, None, {}) == []


def test_the_most_urgent_comes_first_and_examples_are_few():
    rows = A.ordered(A.from_data(_data())["rows"] + A.from_work(
        {"runs": [{"run_id": f"r{i}", "awaits_decision": True} for i in range(9)], "tasks": [], "traces": {}}, None, {}))
    assert [r["level"] for r in rows] == ["blocks", "decide", "review", "review"]
    assert rows[1]["count"] == 9 and len(rows[1]["items"]) == A.EXAMPLES


def _analysis(folder, name, document=None, req=1, gaps=2):
    (folder / name).mkdir(parents=True)
    (folder / name / "analysis.md").write_text("# report\n")
    (folder / name / "analysis.json").write_text(json.dumps({
        "document": document, "at": "2026-12-18T15:00:00", "tests": {"unlinked_tests": [], "untested": []}, "traces": [],
        "gaps": {"parent_not_written": [{"requirements": ["SW-1"] * gaps}], "nothing_below": [], "no_test": [],
                 "tests_citing_unknown": [], "no_srs": []},
        "briefs": [{"document": "SRS-ENG-001", "subsystem": "SUB-ENG-ECM"}], "counts": {"requirements": req, "test_cases": 1}}))


def test_the_latest_whole_baseline_analysis(tmp_path):
    assert A.latest_analysis(tmp_path / "none") is None
    _analysis(tmp_path, "20261201_100000", gaps=5)
    _analysis(tmp_path, "20261218_090000")
    _analysis(tmp_path, "20261218_120000_SRS-BRK-001", "SRS-BRK-001", gaps=9)      # one document's: not the baseline's
    a = A.latest_analysis(tmp_path)
    assert a["gaps"] == 2 and a["briefs"] == 1 and a["brief_documents"] == ["SRS-ENG-001"]
    rows = {r["key"]: r for r in A.from_work({}, a, {"requirements": 1, "test_cases": 1})}
    assert rows["gaps"]["count"] == 2 and not rows["gaps"]["stale"] and rows["gaps"]["go"]["tab"] == "file"
    assert rows["briefs"]["items"] == ["SRS-ENG-001"]
    stale = {r["key"]: r for r in A.from_work({}, a, {"requirements": 7, "test_cases": 1})}     # the baseline grew since
    assert stale["gaps"]["stale"] and "esam analyze" in stale["gaps"]["detail"]


def test_the_api_sends_the_rows_and_counts_the_baseline_once(client, monkeypatch):
    import cockpit.app as app
    seen = []
    real = A.from_data
    monkeypatch.setattr(A, "from_data", lambda d: seen.append(1) or real(d))
    app._PAYLOAD.update(key=None, data=None, attention=None)
    rows = client.get("/api/cockpit").json()["attention"]
    assert {r["key"] for r in rows} >= {"candidates"}          # the synthetic baseline has a candidate interface
    assert client.get("/api/attention").json() == rows
    assert len(seen) == 1                                       # the baseline's rows: once, until it changes
