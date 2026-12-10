"""
Post-ingest analysis: after a document is ingested, what links can be
suggested and what is still unwritten.

    python -m crew.main analyze                  # the whole graph
    python -m crew.main analyze SRS-BRK-001      # what involves one document
    (also run after every approved ingest; its report is in the run folder)

No chat model, and nothing leaves the machine: the only model is the local
embedding model search uses. It reports four things, and changes nothing:

  1 suggested test links   a test case linked to no requirement, and a
                           requirement that a test case seems to check
                           without citing it (esamkit/suggested_test_links.py)
  2 suggested traces       a requirement with no parent and its likeliest
                           parents (esamkit/trace_suggestions.py)
  3 gaps to write          what no link can fix, because the other end is
                           not written:
                             - requirements whose parent is probably not
                               written: nothing a level above is allocated to
                               what they are allocated to, or anything it is
                               part of;
                             - system requirements no software requirement
                               sits under, where software is part of what they
                               are allocated to (a requirement is probably
                               missing from that software's SRS; the closest
                               software requirements were tried and are not
                               shown: on the synthetic documents the closest
                               one, 0.68, was unrelated);
                             - requirements that need a test and have none,
                               not even a likely one;
                             - test cases citing requirements that do not exist.
  4 drafted briefs         for software with no SRS at all, a Pipeline B brief
                           (esamkit/srs.py) with its document, sources and
                           the system requirements to cover filled in, and the
                           safety assessment left for the SE. It is marked
                           `status: draft`, and `author` refuses it until the
                           SE completes the assessment and removes the mark.

Every link it suggests is decided by an SE (traces / tests confirm|reject,
esamkit/trace_decisions.py). A gap is decided by writing the requirement or
test: through a new revision of the document (Pipeline A), or for a missing
SRS, through the brief (Pipeline B).
"""

from __future__ import annotations

import datetime as _dt
import re

import yaml

from . import trace_decisions as td
from .suggested_test_links import family, needs_a_test, suggest_test_links
from .trace_suggestions import suggest as suggest_traces
from .traceability import classification_rules, flow_links, level_above, level_of_document, stated_in, without_parent


def snapshot_of(baseline, extracted) -> dict:
    """A graph snapshot ({"vertices", "edges"}, as GraphStore.snapshot gives)
    built from a baseline and traceability.extract(), without a graph store."""
    from .traceability import kept_links
    vertices = list(baseline.vertices) + list(extracted.vertices)
    known = {v.eid for v in vertices}
    reqs = {v.eid for v in vertices if v.label == "Requirement"}
    docs = {v.eid for v in vertices if v.label == "DesignArtifact"}
    edges = list(baseline.edges) + kept_links(extracted.edges, known, reqs, docs)
    return {"vertices": [{"eid": v.eid, "label": v.label, "props": dict(v.props)} for v in vertices],
            "edges": [{"from_eid": e.from_eid, "to_eid": e.to_eid, "type": e.type, "props": dict(e.props)} for e in edges]}


def analyze(snapshot: dict, embed, decisions: list[dict] | None = None, document: str | None = None,
            k: int = 3, rules: dict | None = None) -> dict:
    """The analysis of the graph `snapshot`, or of what involves `document` in it.
    `embed`: texts -> vectors; `decisions`: the SE's decisions (rejected pairs
    are not suggested again). See the module docstring for what it holds."""
    rules = rules or classification_rules()
    decisions = decisions or []
    V = {v["eid"]: v for v in snapshot["vertices"]}
    reqs = {e: dict(v["props"]) for e, v in V.items() if v["label"] == "Requirement"}
    part_of = {e["from_eid"]: e["to_eid"] for e in snapshot["edges"] if e["type"] == "PART_OF"}
    attached = {}                                               # document -> what it is attached to
    for e in snapshot["edges"]:
        if e["type"] == "HAS_ARTIFACT":
            attached[e["to_eid"]] = e["from_eid"]

    tests = suggest_test_links(snapshot, embed, rejected=td.verifies_pairs(decisions, td.REJECTED), k=k)
    traces = suggest_traces(reqs, embed, rejected=td.pairs(decisions, td.REJECTED), k=k, rules=rules) if reqs else []
    gaps = _gaps(snapshot, V, reqs, part_of, attached, tests, rules)
    briefs = _briefs(V, reqs, part_of, attached, gaps, rules)

    if document:
        mine = lambda d: d == document  # noqa: E731
        near = family(attached.get(document), part_of)
        rdoc = lambda r: reqs.get(r, {}).get("source_artifact")  # noqa: E731
        tdoc = lambda t: V.get(t, {}).get("props", {}).get("source_artifact")  # noqa: E731
        tests = {"unlinked_tests": [x for x in tests["unlinked_tests"] if mine(x["document"])
                                    or any(mine(c["document"]) for c in x["candidates"])],
                 "untested": [x for x in tests["untested"] if mine(rdoc(x["requirement"]))
                              or any(mine(c["document"]) for c in x["candidates"])]}
        traces = [x for x in traces if mine(rdoc(x["requirement"])) or any(mine(rdoc(c["parent"])) for c in x["candidates"])]
        gaps = {"parent_not_written": [g for g in gaps["parent_not_written"] if any(mine(rdoc(r)) for r in g["requirements"])],
                "nothing_below": [g for g in gaps["nothing_below"] if mine(rdoc(g["requirement"]))
                                  or any(mine(s.get("srs")) for s in g["software_below"])],
                "no_test": [g for g in gaps["no_test"] if mine(rdoc(g["requirement"]))],
                "tests_citing_unknown": [g for g in gaps["tests_citing_unknown"] if mine(tdoc(g["test_case"]))],
                "no_srs": [g for g in gaps["no_srs"] if g["subsystem"] in near]}
        briefs = [b for b in briefs if b["subsystem"] in near]
    return {"document": document, "at": _dt.datetime.now().isoformat(timespec="seconds"),
            "tests": tests, "traces": traces, "gaps": gaps, "briefs": briefs,
            "counts": {"requirements": len(reqs), "test_cases": sum(v["label"] == "TestCase" for v in V.values())}}


# ── Gaps ────────────────────────────────────────────────────────────────────

def _above(node: str | None, part_of: dict[str, str]) -> list[str]:
    out, cur = [node] if node else [], node
    while cur in part_of:
        cur = part_of[cur]
        out.append(cur)
    return out


def _is_software(props: dict) -> bool:
    return bool(props.get("os_class"))


def _gaps(snapshot, V, reqs, part_of, attached, tests, rules) -> dict:
    links = flow_links(reqs, rules)
    parents: dict[str, list[str]] = {}
    children: dict[str, list[str]] = {}
    for lower, upper in links:
        parents.setdefault(lower, []).append(upper)
        children.setdefault(upper, []).append(lower)
    srs_type = stated_in(rules).get("software", "srs")
    srs_of = {}                                                   # subsystem -> its SRS
    for doc, owner in attached.items():
        if V.get(doc, {}).get("props", {}).get("artifact_type") == srs_type:
            srs_of.setdefault(owner, doc)
    software = {e for e, v in V.items() if v["label"] == "Subsystem" and (_is_software(v["props"]) or e in srs_of)}

    # Requirements whose parent is probably not written.
    by_owner: dict[str, list[str]] = {}
    for r in without_parent(reqs, rules=rules):
        by_owner.setdefault(reqs[r].get("subsystem") or "?", []).append(r)
    parent_not_written = []
    for owner, rs in sorted(by_owner.items()):
        chain = _above(owner, part_of)
        wanted = {level_above(reqs[r].get("level"), rules) for r in rs}
        if any(p.get("level") in wanted and p.get("subsystem") in chain for p in reqs.values()):
            continue                                              # a parent is written for this part of the vehicle
        siblings = sorted({u for r, p in reqs.items() if p.get("subsystem") == owner for u in parents.get(r, [])})
        parent_not_written.append({"allocated_to": owner, "chain": chain, "requirements": sorted(rs),
                                   "siblings_trace_to": [{"requirement": u, "allocated_to": reqs[u].get("subsystem")}
                                                         for u in siblings]})

    # System requirements with nothing below, where software is part of what they are allocated to.
    nothing_below = []
    childless = [r for r, p in sorted(reqs.items())
                 if p.get("level") and any(level_above(q.get("level"), rules) == p["level"] for q in reqs.values())
                 and r not in children]
    for r in childless:
        below = sorted(s for s in software if reqs[r].get("subsystem") in _above(s, part_of))
        if not below:
            continue
        nothing_below.append({"requirement": r, "text": reqs[r].get("text", ""), "allocated_to": reqs[r].get("subsystem"),
                              "software_below": [{"subsystem": s, "srs": srs_of.get(s)} for s in below]})
    # Requirements that need a test, with no test case and no likely one.
    tested = {e["to_eid"] for e in snapshot["edges"] if e["type"] == "VERIFIES"}
    likely = {x["requirement"] for x in tests["untested"]} | {c["requirement"] for x in tests["unlinked_tests"]
                                                               for c in x["candidates"]}
    no_test = [{"requirement": r, "level": p.get("level"), "allocated_to": p.get("subsystem"),
                "document": p.get("source_artifact"), "verification": p.get("verification") or []}
               for r, p in sorted(reqs.items()) if r not in tested and r not in likely and needs_a_test(p)]

    citing_unknown = [{"test_case": x["test_case"], "document": x["document"], "cites": x["cites_unknown"]}
                      for x in tests["unlinked_tests"] if x["cites_unknown"]]
    citing_unknown += [{"test_case": e, "document": v["props"].get("source_artifact"),
                        "cites": [c for c in v["props"].get("verifies") or [] if c not in reqs]}
                       for e, v in sorted(V.items()) if v["label"] == "TestCase"
                       and any(c not in reqs for c in v["props"].get("verifies") or [])
                       and e not in {x["test_case"] for x in tests["unlinked_tests"]}]

    no_srs = [{"subsystem": s, "name": V[s]["props"].get("name", s), "os_class": V[s]["props"].get("os_class")}
              for s in sorted(software) if s not in srs_of]
    return {"parent_not_written": parent_not_written, "nothing_below": nothing_below, "no_test": no_test,
            "tests_citing_unknown": sorted(citing_unknown, key=lambda x: x["test_case"]), "no_srs": no_srs}


# ── Briefs for Pipeline B ───────────────────────────────────────────────────

INTERFACE_DOCUMENTS = {"icd", "irs"}

def _code(subsystem: str) -> str:
    """The code a subsystem's documents use: SUB-ENG-ECM -> ENG, SUB-DCL -> DCL."""
    parts = [p for p in subsystem.split("-") if p and p != "SUB"]
    return parts[0] if parts else subsystem


def _briefs(V, reqs, part_of, attached, gaps, rules) -> list[dict]:
    out = []
    ssdd_type = stated_in(rules).get("system", "ssdd")
    for g in gaps["no_srs"]:
        sub = g["subsystem"]
        chain = _above(sub, part_of)
        n, doc_id = 1, f"SRS-{_code(sub)}-001"
        while doc_id in V:
            n += 1
            doc_id = f"SRS-{_code(sub)}-{n:03d}"
        kind = lambda d: str(V[d]["props"].get("artifact_type") or "").lower()  # noqa: E731
        # What an SRS derives from: the interface documents of the subsystem, and the system design of what it is part of.
        sources = sorted(d for d, owner in attached.items()
                         if (owner == sub and kind(d) in INTERFACE_DOCUMENTS) or (owner in chain[1:] and kind(d) == ssdd_type))
        cover = sorted(r for r, p in reqs.items() if p.get("level") == level_of_document(ssdd_type, rules)
                       and p.get("subsystem") in chain)
        brief = {
            "status": "draft",
            "document": {"id": doc_id, "name": f"{g['name']} Software Requirements", "revision": "A", "subsystem": sub},
            "operating_system": g["os_class"],
            "sources": [{"id": d} for d in sources],
            "system_requirements_to_cover": [{"id": r, "text": reqs[r].get("text", "")} for r in cover],
            "safety_assessment": {"assessed_by": "", "functions": []},
            "notes": f"Drafted by ESAM's post-ingest analysis: {sub} is software ({g['os_class']}) and no SRS is attached to it.",
        }
        out.append({"subsystem": sub, "document": doc_id, "brief": brief, "yaml": brief_yaml(brief)})
    return out


BRIEF_HEADER = """\
# ─────────────────────────────────────────────────────────────────────────────
# DRAFT SE AUTHORING BRIEF for Pipeline B, drafted by ESAM's post-ingest analysis
# (python -m crew.main analyze). ESAM filled in the document, its sources and the
# system requirements it must cover. It did NOT make the safety assessment, and
# never does. Before running  python -m crew.main author <this file>  the SE:
#   1. checks the document id, name, sources and operating system;
#   2. with the system safety engineer, lists each safety-significant function
#      under safety_assessment.functions: id, name, hazard, severity
#      (MIL-STD-882E Table I), control_category (Table IV), rationale;
#      see data/briefs/SRS-ENG-001.yaml for a complete example;
#   3. removes the line `status: draft`. Until then `author` refuses this brief.
# ─────────────────────────────────────────────────────────────────────────────
"""


def brief_yaml(brief: dict) -> str:
    return BRIEF_HEADER + yaml.safe_dump(brief, sort_keys=False, allow_unicode=True, width=110)


# ── The report ──────────────────────────────────────────────────────────────

def _cut(text: str, n: int = 110) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def render(result: dict) -> str:
    """The analysis as markdown, for the run folder and the terminal."""
    t, g = result["tests"], result["gaps"]
    scope = f"what involves {result['document']}" if result["document"] else "the whole graph"
    L = [f"# Post-ingest analysis: {scope}", "",
         f"{result['at']}. {result['counts']['requirements']} requirements, {result['counts']['test_cases']} test cases in the graph.",
         "Everything below is a suggestion or a finding. Nothing here is a link until an SE confirms it.", "",
         "| | |", "|---|---|",
         f"| Test cases linked to no requirement | {len(t['unlinked_tests'])} |",
         f"| Untested requirements a test seems to check | {len(t['untested'])} |",
         f"| Requirements with no parent, with candidates | {len(result['traces'])} |",
         f"| Requirements whose parent is probably not written | {sum(len(x['requirements']) for x in g['parent_not_written'])} |",
         f"| System requirements with no software requirement under them | {len(g['nothing_below'])} |",
         f"| Requirements needing a test, with none | {len(g['no_test'])} |",
         f"| Test cases citing requirements that do not exist | {len(g['tests_citing_unknown'])} |",
         f"| Software with no SRS (brief drafted) | {len(result['briefs'])} |", ""]

    L += ["## 1. Suggested test links", ""]
    if not (t["unlinked_tests"] or t["untested"]):
        L += ["None.", ""]
    for x in t["unlinked_tests"]:
        cited = f" Its Verifies line reads \"{_cut(x['verifies_as_written'], 60)}\"." if x["verifies_as_written"] else " It has no Verifies line."
        L += [f"**{x['test_case']}** ({x['document']}) {_cut(x['name'], 80)}: linked to no requirement.{cited}"]
        L += [f"- {c['requirement']} {c['score']:.2f}{' (exact)' if c['exact'] else ''}: {_cut(c['text'])}  \n"
              f"  {'; '.join(c['reasons'])}" for c in x["candidates"]] or ["- no candidate"]
        L += [""]
    for x in t["untested"]:
        L += [f"**{x['requirement']}** ({x['level']}, {x['subsystem']}): no test case verifies it. {_cut(x['text'])}"]
        L += [f"- {c['test_case']} ({c['document']}) {c['score']:.2f}{' (exact)' if c['exact'] else ''}: {_cut(c['text'])}  \n"
              f"  {'; '.join(c['reasons'])}" for c in x["candidates"]]
        L += [""]
    if t["unlinked_tests"] or t["untested"]:
        L += ["Decide: `python -m crew.main tests confirm <TEST CASE> <REQUIREMENT>` or `tests reject <TEST CASE> <REQUIREMENT> --note \"why\"`.", ""]

    L += ["## 2. Suggested traces", ""]
    if not result["traces"]:
        L += ["None.", ""]
    unwritten = {r for x in g["parent_not_written"] for r in x["requirements"]}
    for x in result["traces"]:
        flag = " Its parent is probably not written (section 3): these candidates may all be wrong." if x["requirement"] in unwritten else ""
        L += [f"**{x['requirement']}** ({x['level']}, {x['subsystem']}): no parent.{flag} {_cut(x['text'])}"]
        L += [f"- {c['parent']} {c['score']:.2f}: {_cut(c['text'])}  \n  {'; '.join(c['reasons'][1:]) or 'no shared numbers or terms'}"
              for c in x["candidates"]] + [""]
    if result["traces"]:
        L += ["A score ranks the candidates of one requirement; it does not say a trace exists. "
              "Decide: `python -m crew.main traces confirm <REQUIREMENT> <PARENT>` or `traces reject ...`.", ""]

    L += ["## 3. Gaps to write", ""]
    if not any(g.values()):
        L += ["None.", ""]
    for x in g["parent_not_written"]:
        others = "; ".join(f"{s['requirement']} ({s['allocated_to']})" for s in x["siblings_trace_to"])
        L += [f"- **Parent probably not written** for {len(x['requirements'])} requirement(s) of {x['allocated_to']}: "
              f"{', '.join(x['requirements'])}. No requirement a level above is allocated to {' or '.join(x['chain'])}."
              + (f" Other {x['allocated_to']} requirements trace to {others}: check whether these belong there too." if others else
                 " Write the system requirements (an SSDD), then trace these to them.")]
    for x in g["nothing_below"]:
        where = ", ".join(f"{s['subsystem']}" + (f" ({s['srs']})" if s["srs"] else " (no SRS)") for s in x["software_below"])
        L += [f"- **No software requirement under {x['requirement']}** ({x['allocated_to']}): {_cut(x['text'])} "
              f"Software part of it: {where}. If that software carries it, a requirement is missing from its SRS."]
    if g["no_test"]:
        by: dict[str, list[str]] = {}
        for x in g["no_test"]:
            by.setdefault(f"{x['allocated_to']} ({x['document']})", []).append(x["requirement"])
        for where, rs in by.items():
            L += [f"- **No test case** for {len(rs)} requirement(s) of {where}: {', '.join(rs)}."]
    for x in g["tests_citing_unknown"]:
        L += [f"- **{x['test_case']}** ({x['document']}) cites {', '.join(x['cites'])}, which no SRS or SSDD defines."]
    for x in g["no_srs"]:
        L += [f"- **No SRS** for {x['subsystem']} ({x['name']}, {x['os_class']}). A draft brief is in section 4."]
    L += [""]

    L += ["## 4. Drafted briefs", ""]
    if not result["briefs"]:
        L += ["None: every software subsystem has an SRS.", ""]
    for b in result["briefs"]:
        L += [f"**{b['document']}** for {b['subsystem']}: `{b.get('path', 'briefs/' + b['document'] + '.yaml')}`. "
              "The SE completes the safety assessment and removes `status: draft`, then runs "
              f"`python -m crew.main author <that file>`.", ""]
    return "\n".join(L)
