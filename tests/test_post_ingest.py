"""Post-ingest analysis: suggested test links, gaps to write, draft briefs.

Nothing here becomes a link until an SE confirms it; a confirmed test link is a
VERIFIES link marked origin: se_decision; a drafted brief is refused by
Pipeline B until the SE completes it."""

import argparse
import dataclasses
import json
import re

import pytest
import yaml

from crew import analysis_admin, traces_admin
from esamkit import trace_decisions as td
from esamkit.baseline import load_baseline
from esamkit.config import settings
from esamkit.ontology import default_ontology
from esamkit.post_ingest import analyze, render, snapshot_of
from esamkit.srs import check_brief, load_brief
from esamkit.standards import default_library
from esamkit.suggested_test_links import family, needs_a_test, suggest_test_links
from esamkit.traceability import extract, load_traceability

VOCAB = ["wheel", "lock", "pressure", "release", "loop", "jitter", "lamp", "amber", "fault", "ebc1", "telltale",
         "self-test", "gauges", "memory"]


def embed(texts):
    """Bag of words over a small vocabulary: enough to rank like a real model."""
    return [[float(text.lower().count(w)) + 0.01 for w in VOCAB] for text in texts]


def v(eid, label, **props):
    return {"eid": eid, "label": label, "props": {"id": eid, **props}}


def e(a, b, t):
    return {"from_eid": a, "to_eid": b, "type": t, "props": {}}


def snapshot(*, tests=(), verifies=(), extra=()):
    """The brake ECU (software, with an SRS and an STD) under its system, and the dashboard elsewhere."""
    vertices = [
        v("VAR-001", "Variant"), v("SYS-SUSP", "System"), v("SYS-VETR", "System"),
        v("SUB-BRK-ECU", "Subsystem", os_class="rtos", name="Brake Control ECU"),
        v("SUB-DCL", "Subsystem", os_class="gpos", name="Driver Cluster"),
        v("SRS-BRK-001", "DesignArtifact", artifact_type="srs"), v("STD-BRK-001", "DesignArtifact", artifact_type="std"),
        v("SSDD-SUSP-001", "DesignArtifact", artifact_type="ssdd"), v("SRS-DCL-001", "DesignArtifact", artifact_type="srs"),
        v("SYS-SSDD-SUSP-040", "Requirement", level="system", subsystem="SYS-SUSP", source_artifact="SSDD-SUSP-001",
          text="The ECU shall prevent wheel lock.", verification=["T"]),
        v("SYS-SSDD-SUSP-043", "Requirement", level="system", subsystem="SYS-SUSP", source_artifact="SSDD-SUSP-001",
          text="The ECU shall complete its self-test within 500 ms.", verification=["T"]),
        v("SW-SRS-BRK-010", "Requirement", level="software", subsystem="SUB-BRK-ECU", source_artifact="SRS-BRK-001",
          text="The software shall run the loop every 5 ms with jitter under 0.5 ms.", traces_to=["SYS-SSDD-SUSP-040"]),
        v("SW-SRS-BRK-011", "Requirement", level="software", subsystem="SUB-BRK-ECU", source_artifact="SRS-BRK-001",
          text="The software shall release wheel pressure within 15 ms of wheel lock.", traces_to=["SYS-SSDD-SUSP-040"],
          original_id="REQ-012"),
        v("SW-SRS-BRK-031", "Requirement", level="software", subsystem="SUB-BRK-ECU", source_artifact="SRS-BRK-001",
          text="The software shall set the amber lamp request on a fault.", traces_to=["SYS-SSDD-SUSP-040"]),
        v("SW-SRS-BRK-022", "Requirement", level="software", subsystem="SUB-BRK-ECU", source_artifact="SRS-BRK-001",
          text="The software shall not allocate memory dynamically.", traces_to=["SYS-SSDD-SUSP-040"], verification=["I"]),
        v("SW-SRS-DCL-020", "Requirement", level="software", subsystem="SUB-DCL", source_artifact="SRS-DCL-001",
          text="The software shall light the amber telltale on a fault lamp request."),
        *[v(t, "TestCase", source_artifact="STD-BRK-001", **p) for t, p in tests], *extra]
    edges = [e("SYS-SUSP", "VAR-001", "PART_OF"), e("SYS-VETR", "VAR-001", "PART_OF"),
             e("SUB-BRK-ECU", "SYS-SUSP", "PART_OF"), e("SUB-DCL", "SYS-VETR", "PART_OF"),
             e("SUB-BRK-ECU", "SRS-BRK-001", "HAS_ARTIFACT"), e("SUB-BRK-ECU", "STD-BRK-001", "HAS_ARTIFACT"),
             e("SYS-SUSP", "SSDD-SUSP-001", "HAS_ARTIFACT"), e("SUB-DCL", "SRS-DCL-001", "HAS_ARTIFACT"),
             *[e(t, r, "VERIFIES") for t, r in verifies]]
    return {"vertices": vertices, "edges": edges}


TC010 = ("TC-BRK-010", {"name": "Loop period and jitter", "pass_criteria": "loop 5 ms, jitter 0.5 ms or less",
                        "verifies": ["SW-SRS-BRK-010"], "verifies_as_written": "SW-SRS-BRK-010."})
TC_NONE = ("TC-BRK-011", {"name": "Pressure release on wheel lock", "pass_criteria": "pressure release within 15 ms",
                          "verifies": [], "verifies_as_written": ""})
TC021 = ("TC-BRK-021", {"name": "Fault fallback", "pass_criteria": "fallback in 20 ms; amber lamp request set on the fault",
                        "verifies": ["SW-SRS-BRK-021"], "verifies_as_written": "SW-SRS-BRK-021."})


# ── Suggested test links ─────────────────────────────────────────────────────

def test_a_test_linked_to_nothing_is_offered_its_requirement_first():
    found = suggest_test_links(snapshot(tests=[TC010, TC_NONE], verifies=[("TC-BRK-010", "SW-SRS-BRK-010")]), embed)
    [x] = found["unlinked_tests"]
    assert x["test_case"] == "TC-BRK-011" and x["verifies_as_written"] == "" and x["cites_unknown"] == []
    first = x["candidates"][0]
    assert first["requirement"] == "SW-SRS-BRK-011" and not first["exact"]
    assert first["reasons"][0].startswith("similar wording (") and "both state 15 ms" in first["reasons"]
    assert all(c["requirement"] != "SW-SRS-DCL-020" for c in x["candidates"])     # another subsystem's: out of scope


@pytest.mark.parametrize("written, cited, why", [
    ("REQ-012.", [], "the test cites REQ-012, this requirement's original id"),
    ("SRS-BRK-011.", ["SRS-BRK-011"], "the test cites SRS-BRK-011: this requirement's id without its level marker")])
def test_exact_evidence_ranks_first_whatever_the_wording(written, cited, why):
    odd = ("TC-BRK-099", {"name": "Loop period and jitter", "pass_criteria": "loop 5 ms", "verifies": cited,
                          "verifies_as_written": written})
    [x] = suggest_test_links(snapshot(tests=[odd]), embed)["unlinked_tests"]
    assert x["cites_unknown"] == cited
    first = x["candidates"][0]
    assert first["requirement"] == "SW-SRS-BRK-011" and first["exact"] and first["reasons"][0] == why  # though worded like BRK-010


def test_an_untested_requirement_is_offered_a_linked_test_that_checks_it():
    brk021 = v("SW-SRS-BRK-021", "Requirement", level="software", subsystem="SUB-BRK-ECU", source_artifact="SRS-BRK-001",
               text="The software shall fall back to conventional braking on a fault.", traces_to=["SYS-SSDD-SUSP-040"])
    snap = snapshot(tests=[TC010, TC021, TC_NONE], extra=[brk021],
                    verifies=[("TC-BRK-010", "SW-SRS-BRK-010"), ("TC-BRK-021", "SW-SRS-BRK-021")])
    found = suggest_test_links(snap, embed, min_score=0.5)
    untested = {x["requirement"]: [c["test_case"] for c in x["candidates"]] for x in found["untested"]}
    assert untested.get("SW-SRS-BRK-031") == ["TC-BRK-021"]                     # checks the amber lamp, cites another id
    assert "SW-SRS-BRK-022" not in untested                                     # verified by inspection: no test needed
    assert all("TC-BRK-011" not in ts for ts in untested.values())              # linked to nothing: offered in the other list
    assert suggest_test_links(snap, embed, min_score=0.999)["untested"] == []


def test_a_rejected_test_link_is_not_suggested_again():
    snap = snapshot(tests=[TC_NONE])
    rejected = {("TC-BRK-011", "SW-SRS-BRK-011")}
    [x] = suggest_test_links(snap, embed, rejected=rejected)["unlinked_tests"]
    assert "SW-SRS-BRK-011" not in [c["requirement"] for c in x["candidates"]]


def test_which_requirements_need_a_test_and_the_family_of_a_node():
    assert needs_a_test({}) and needs_a_test({"verification": ["T", "A"]}) and needs_a_test({"verification": ["D"]})
    assert not needs_a_test({"verification": ["A"]}) and not needs_a_test({"verification": ["I", "A"]})
    part_of = {"SUB-BRK-ECU": "SYS-SUSP", "SYS-SUSP": "VAR-001", "SUB-DCL": "SYS-VETR", "SYS-VETR": "VAR-001"}
    assert family("SYS-SUSP", part_of) == {"SYS-SUSP", "VAR-001", "SUB-BRK-ECU"}
    assert family(None, part_of) == set()


# ── Decisions on test links ──────────────────────────────────────────────────

def test_test_link_decisions_sit_beside_trace_decisions(tmp_path):
    path = tmp_path / "decisions.yaml"
    td.record(path, "SW-SRS-BRK-011", "SYS-SSDD-SUSP-040", td.CONFIRMED, "ana", today="2026-12-10")
    td.record_verifies(path, "TC-BRK-021", "SW-SRS-BRK-031", td.CONFIRMED, "ana", score=0.66, today="2026-12-10")
    td.record_verifies(path, "TC-BRK-021", "SW-SRS-BRK-031", td.REJECTED, "bo", "lamp only", today="2026-12-11")
    decisions = td.load(path)
    assert td.pairs(decisions, td.CONFIRMED) == {("SW-SRS-BRK-011", "SYS-SSDD-SUSP-040")}
    assert td.verifies_pairs(decisions, td.REJECTED) == {("TC-BRK-021", "SW-SRS-BRK-031")}
    assert len(decisions) == 2 and decisions[1]["link"] == "verifies" and decisions[1]["note"] == "lamp only"
    assert yaml.safe_load(path.read_text())["decisions"][0] == {
        "requirement": "SW-SRS-BRK-011", "parent": "SYS-SSDD-SUSP-040", "decision": "confirmed", "by": "ana",
        "at": "2026-12-10", "note": ""}                                          # an older trace entry, unchanged


@pytest.fixture
def documents(tmp_path):
    """The synthetic documents and baseline plus the lesson STD, its first test's Verifies line removed."""
    import shutil
    docs = tmp_path / "documents"
    shutil.copytree(settings.documents_dir, docs)
    std = (settings.documents_dir.parent.parent / "lessons" / "06_missing_document" / "staged" / "STD-BRK-001.md").read_text()
    (docs / "STD-BRK-001.md").write_text(re.sub(r"^Verifies: SW-SRS-BRK-010\.\n", "", std, flags=re.M))
    base = yaml.safe_load(settings.baseline_yaml.read_text())
    base["artifacts"].append({"id": "STD-BRK-001", "name": "Brake Control ECU Software Test Description", "type": "std",
                              "revision": "A", "attached_to": "SUB-BRK-ECU", "file": "STD-BRK-001.md"})
    (tmp_path / "baseline.yaml").write_text(yaml.safe_dump(base, sort_keys=False))
    s = dataclasses.replace(settings, documents_dir=docs, baseline_yaml=tmp_path / "baseline.yaml",
                            trace_decisions_yaml=tmp_path / "decisions.yaml")
    return s


def test_a_confirmed_test_link_is_applied_when_the_documents_are_read(documents):
    s = documents
    base = load_baseline(s.baseline_yaml)
    plain = extract(base, s.documents_dir)
    tc = {x.eid: x.props for x in plain.vertices if x.label == "TestCase"}
    assert tc["TC-BRK-010"]["verifies"] == [] and tc["TC-BRK-011"]["verifies_as_written"] == "SW-SRS-BRK-011."
    td.record_verifies(s.trace_decisions_yaml, "TC-BRK-010", "SW-SRS-BRK-010", td.CONFIRMED, "ana", today="2026-12-10")
    ex = extract(base, s.documents_dir, decisions=td.load(s.trace_decisions_yaml))
    tc = {x.eid: x.props for x in ex.vertices if x.label == "TestCase"}
    assert tc["TC-BRK-010"]["verifies"] == ["SW-SRS-BRK-010"] and tc["TC-BRK-010"]["verifies_confirmed_by_se"] == ["SW-SRS-BRK-010"]
    link = next(x for x in ex.edges if (x.from_eid, x.to_eid, x.type) == ("TC-BRK-010", "SW-SRS-BRK-010", "VERIFIES"))
    assert link.props == {"origin": "se_decision", "by": "ana", "at": "2026-12-10"}


# ── The command line, over a stand-in graph store ────────────────────────────

from tests.test_trace_suggestions import Graph  # noqa: E402


def targs(action, *pair, **kw):
    return argparse.Namespace(action=action, pair=list(pair), k=kw.get("k", 3), only=kw.get("only"), by="ana",
                              note=kw.get("note", ""), env=None)


@pytest.fixture
def graph(documents, monkeypatch, tmp_path):
    base = load_baseline(documents.baseline_yaml)
    g = Graph(list(base.vertices))
    g.edges = list(base.edges)
    load_traceability(g, base, documents.documents_dir)
    monkeypatch.setattr(traces_admin, "TEST_SUGGESTIONS", tmp_path / "test_links.json")
    return g


def test_tests_suggest_confirm_reject_from_the_command_line(graph, documents, capsys):
    s = documents
    assert traces_admin.run_tests(targs("suggest"), graph, s, embed=embed) == 0
    saved = json.loads(traces_admin.TEST_SUGGESTIONS.read_text())
    out = capsys.readouterr().out
    assert "TC-BRK-010" in [x["test_case"] for x in saved["unlinked_tests"]] and "none is a link until an SE confirms it" in out
    link = ("TC-BRK-010", "SW-SRS-BRK-010", "VERIFIES")
    assert link not in {(x.from_eid, x.to_eid, x.type) for x in graph.edges}    # a suggestion only

    assert traces_admin.run_tests(targs("confirm", "TC-BRK-010", "SW-SRS-BRK-010"), graph, s) == 0
    made = [x for x in graph.edges if (x.from_eid, x.to_eid, x.type) == link]
    assert len(made) == 1 and made[0].props["origin"] == "se_decision"
    score = next(c["score"] for x in saved["unlinked_tests"] if x["test_case"] == "TC-BRK-010"
                 for c in x["candidates"] if c["requirement"] == "SW-SRS-BRK-010")
    assert td.load(s.trace_decisions_yaml)[0]["score"] == score
    assert "1 of them confirmed by an SE" in capsys.readouterr().out

    assert traces_admin.run_tests(targs("reject", "TC-BRK-010", "SW-SRS-BRK-010", note="wrong"), graph, s) == 0
    assert link not in {(x.from_eid, x.to_eid, x.type) for x in graph.edges}
    assert traces_admin.run_tests(targs("decisions"), graph, s) == 0
    assert "test   rejected  TC-BRK-010 verifies SW-SRS-BRK-010" in capsys.readouterr().out


def test_tests_confirm_checks_the_ids(graph, documents, capsys):
    s = documents
    assert traces_admin.run_tests(targs("confirm", "SW-SRS-BRK-010", "TC-BRK-010"), graph, s) == 1
    assert "the test case comes first" in capsys.readouterr().out
    assert traces_admin.run_tests(targs("confirm", "TC-BRK-010", "SW-SRS-BRK-999"), graph, s) == 1
    assert td.load(s.trace_decisions_yaml) == []


# ── The analysis ─────────────────────────────────────────────────────────────

def test_the_analysis_finds_links_and_gaps():
    extra = [v("SUB-ENG-ECM", "Subsystem", os_class="rtos", name="Engine Control Module"),
             v("SYS-PWR", "System"), v("SSDD-PWR-001", "DesignArtifact", artifact_type="ssdd"),
             v("ICD-ENG-001", "DesignArtifact", artifact_type="icd"), v("SRS-ENG-001", "DesignArtifact", artifact_type="sdd"),
             v("SYS-SSDD-PWR-040", "Requirement", level="system", subsystem="SYS-PWR", source_artifact="SSDD-PWR-001",
               text="The ECM shall reduce torque on request.")]
    snap = snapshot(tests=[TC010, TC_NONE, ("TC-BRK-050", {"name": "Odd", "pass_criteria": "", "verifies": ["SW-SRS-BRK-050"],
                                                             "verifies_as_written": "SW-SRS-BRK-050."})],
                    verifies=[("TC-BRK-010", "SW-SRS-BRK-010")], extra=extra)
    snap["edges"] += [e("SYS-PWR", "VAR-001", "PART_OF"), e("SUB-ENG-ECM", "SYS-PWR", "PART_OF"),
                      e("SYS-PWR", "SSDD-PWR-001", "HAS_ARTIFACT"), e("SUB-ENG-ECM", "ICD-ENG-001", "HAS_ARTIFACT"),
                      e("SUB-ENG-ECM", "SRS-ENG-001", "HAS_ARTIFACT")]
    r = analyze(snap, embed)
    g = r["gaps"]
    assert [x["test_case"] for x in r["tests"]["unlinked_tests"]] == ["TC-BRK-011", "TC-BRK-050"]
    [unwritten] = g["parent_not_written"]
    assert unwritten["allocated_to"] == "SUB-DCL" and unwritten["requirements"] == ["SW-SRS-DCL-020"]
    assert "SYS-VETR" in unwritten["chain"]
    assert [x["requirement"] for x in g["nothing_below"]] == ["SYS-SSDD-PWR-040", "SYS-SSDD-SUSP-043"]
    assert g["nothing_below"][1]["software_below"] == [{"subsystem": "SUB-BRK-ECU", "srs": "SRS-BRK-001"}]
    assert {"requirement": "SW-SRS-DCL-020"} .items() <= next(x for x in g["no_test"] if x["requirement"] == "SW-SRS-DCL-020").items()
    assert "SW-SRS-BRK-022" not in [x["requirement"] for x in g["no_test"]]              # inspection
    assert "SW-SRS-BRK-011" not in [x["requirement"] for x in g["no_test"]]              # a likely test exists
    assert g["tests_citing_unknown"] == [{"test_case": "TC-BRK-050", "document": "STD-BRK-001", "cites": ["SW-SRS-BRK-050"]}]

    [brief] = r["briefs"]
    assert brief["subsystem"] == "SUB-ENG-ECM" and brief["document"] == "SRS-ENG-002"   # SRS-ENG-001 is taken
    b = brief["brief"]
    assert b["status"] == "draft" and b["safety_assessment"] == {"assessed_by": "", "functions": []}
    assert b["sources"] == [{"id": "ICD-ENG-001"}, {"id": "SSDD-PWR-001"}]
    assert b["system_requirements_to_cover"] == [{"id": "SYS-SSDD-PWR-040", "text": "The ECM shall reduce torque on request."}]
    assert brief["yaml"].startswith("# ───") and yaml.safe_load(brief["yaml"]) == b

    md = render(r)
    assert "Nothing here is a link until an SE confirms it" in md and "**Parent probably not written**" in md
    assert "tests confirm <TEST CASE> <REQUIREMENT>" in md and "**SRS-ENG-002** for SUB-ENG-ECM" in md


def test_the_analysis_of_one_document_keeps_what_involves_it():
    snap = snapshot(tests=[TC010, TC_NONE], verifies=[("TC-BRK-010", "SW-SRS-BRK-010")])
    r = analyze(snap, embed, document="SRS-DCL-001")
    assert r["tests"]["unlinked_tests"] == [] and r["gaps"]["nothing_below"] == []
    assert [x["allocated_to"] for x in r["gaps"]["parent_not_written"]] == ["SUB-DCL"]
    assert {x["requirement"] for x in r["gaps"]["no_test"]} == {"SW-SRS-DCL-020"}
    r = analyze(snap, embed, document="STD-BRK-001")
    assert [x["test_case"] for x in r["tests"]["unlinked_tests"]] == ["TC-BRK-011"]


def test_rejected_decisions_are_respected_by_the_analysis():
    snap = snapshot(tests=[TC_NONE])
    decisions = [{"link": "verifies", "test_case": "TC-BRK-011", "requirement": "SW-SRS-BRK-011", "decision": "rejected"}]
    [x] = analyze(snap, embed, decisions)["tests"]["unlinked_tests"]
    assert "SW-SRS-BRK-011" not in [c["requirement"] for c in x["candidates"]]


def test_the_analysis_runs_on_the_synthetic_documents(documents):
    s = documents
    base = load_baseline(s.baseline_yaml)
    r = analyze(snapshot_of(base, extract(base, s.documents_dir)), embed)
    assert "TC-BRK-010" in [x["test_case"] for x in r["tests"]["unlinked_tests"]]
    assert any(x["allocated_to"] == "SUB-DCL" for x in r["gaps"]["parent_not_written"])     # the dashboard's SSDD is not written
    assert "SYS-SSDD-SUSP-043" in [x["requirement"] for x in r["gaps"]["nothing_below"]]   # the self-test has no software requirement
    assert r["briefs"] == []                                                              # every software subsystem has an SRS


def test_analyze_writes_the_report_and_the_briefs(documents, tmp_path, capsys):
    s = documents
    base = load_baseline(s.baseline_yaml)
    g = Graph(list(base.vertices))
    g.edges = list(base.edges)
    load_traceability(g, base, s.documents_dir)
    folder = tmp_path / "out"
    a = argparse.Namespace(document="STD-BRK-001", k=3, env=None)
    assert analysis_admin.run(a, g, s, embed=embed, folder=folder) == 0
    assert (folder / "analysis.md").read_text().startswith("# Post-ingest analysis: what involves STD-BRK-001")
    assert json.loads((folder / "analysis.json").read_text())["document"] == "STD-BRK-001"
    assert "Analysis: 1 test case(s) linked to nothing" in capsys.readouterr().out
    assert analysis_admin.run(argparse.Namespace(document="NOPE-001", k=3, env=None), g, s, embed=embed, folder=folder) == 1


# ── Pipeline B refuses a draft brief ─────────────────────────────────────────

def test_a_drafted_brief_is_refused_until_the_se_completes_it(tmp_path):
    brief = yaml.safe_load((settings.documents_dir.parent / "briefs" / "SRS-ENG-001.yaml").read_text())
    brief["sources"] = [{"id": x["id"], "file": str(settings.documents_dir.parent.parent / x["file"])} for x in brief["sources"]]
    path = tmp_path / "brief.yaml"
    path.write_text(yaml.safe_dump({"status": "draft", **brief}))
    a = check_brief(load_brief(path), default_library(), default_ontology())
    assert not a["ok"] and any(f["rule"] == "brief" and "status: draft" in f["message"] for f in a["findings"])
    path.write_text(yaml.safe_dump({**brief, "safety_assessment": {"assessed_by": "", "functions": []}}))
    a = check_brief(load_brief(path), default_library(), default_ontology())
    assert not any(f["rule"] == "brief" for f in a["findings"])
    assert any(f["rule"] == "safety assessment" and "no safety-significant functions" in f["message"] for f in a["findings"])


# ── Postgres: a reload keeps a confirmed test link ───────────────────────────

def test_graph_reload_applies_confirmed_test_links(pg_dsn, documents):
    from esamkit.graphstores.postgres_cte import PostgresCTEGraphStore

    s = documents
    base = load_baseline(s.baseline_yaml)
    g = PostgresCTEGraphStore(pg_dsn)
    g.reset()
    g.load(base)
    before = load_traceability(g, base, s.documents_dir)
    assert "SW-SRS-BRK-010" in {r["eid"] for r in g.untested_requirements()}
    td.record_verifies(s.trace_decisions_yaml, "TC-BRK-010", "SW-SRS-BRK-010", td.CONFIRMED, "ana")
    g.reset()
    g.load(base)
    after = load_traceability(g, base, s.documents_dir, decisions_path=s.trace_decisions_yaml)
    assert after["verifies"] == before["verifies"] + 1 and after["verifies_confirmed_by_se"] == 1
    edge = next(x for x in g.snapshot()["edges"] if (x["from_eid"], x["to_eid"], x["type"]) == ("TC-BRK-010", "SW-SRS-BRK-010", "VERIFIES"))
    assert edge["props"]["origin"] == "se_decision"
    assert "SW-SRS-BRK-010" not in {r["eid"] for r in g.untested_requirements()}
