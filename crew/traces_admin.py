"""
Suggested traces and suggested test links: list them, confirm or reject them.
No agent, no chat model.

    python -m crew.main traces suggest                       # untraced requirements and their likeliest parents
    python -m crew.main traces suggest --k 5 --min-score 0.6 --only SRS-BRK-001
    python -m crew.main traces confirm SW-SRS-BRK-010 SYS-SSDD-SUSP-040 [--note "..."]
    python -m crew.main traces reject  SW-SRS-BRK-010 SYS-SSDD-SUSP-043 [--note "..."]
    python -m crew.main traces decisions                     # every decision so far
    (each takes --env <profile> and --by <who>)

`suggest` reads the requirements from the graph and ranks candidates with the
local embedding model (esamkit/trace_suggestions.py). It writes nothing but
work/traces/suggestions.json, for the record and for the Cockpit.

Test links, the same way (esamkit/suggested_test_links.py):

    python -m crew.main tests suggest                        # test cases linked to nothing; untested requirements a test seems to check
    python -m crew.main tests confirm TC-BRK-021 SW-SRS-BRK-031 [--note "..."]
    python -m crew.main tests reject  TC-BRK-021 SW-SRS-BRK-031 [--note "..."]
    python -m crew.main tests decisions

`confirm` and `reject` write the SE's decision to the decisions file
(settings.trace_decisions_yaml, data/traceability/decisions.yaml by default;
esamkit/trace_decisions.py), then rebuild the traceability of the
requirement's document (for a test link, the test case's STD) so the graph
shows it. A confirmed trace is a TRACES_TO link, a confirmed test link a
VERIFIES link, each marked "origin: se_decision"; a rejected one is never
suggested again.
"""

import argparse
import getpass
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from esamkit import trace_decisions as td  # noqa: E402
from esamkit.baseline import load_baseline  # noqa: E402
from esamkit.config import Settings  # noqa: E402
from esamkit.graphstores.base import GraphStore  # noqa: E402
from esamkit.traceability import classification_rules, level_above, load_traceability  # noqa: E402

SUGGESTIONS = ROOT / "work" / "traces" / "suggestions.json"
TEST_SUGGESTIONS = ROOT / "work" / "traces" / "test_links.json"


def requirements_in(graph: GraphStore) -> dict[str, dict]:
    """Every requirement in the graph: {id: props}."""
    return {v["eid"]: dict(v["props"]) for v in graph.snapshot()["vertices"] if v["label"] == "Requirement"}


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("action", choices=["suggest", "confirm", "reject", "decisions"])
    p.add_argument("pair", nargs="*", metavar="ID", help="confirm/reject: the requirement, then the parent")
    p.add_argument("--k", type=int, default=3, help="suggest: candidates per requirement (default 3)")
    p.add_argument("--min-score", type=float, default=0.3, help="suggest: lowest wording score shown (default 0.3)")
    p.add_argument("--only", default=None, help="suggest: only requirements of this document (SRS-BRK-001)")
    p.add_argument("--by", default=getpass.getuser(), help="confirm/reject: who decides (default: your login)")
    p.add_argument("--note", default="")


def run(args, graph: GraphStore | None = None, s: Settings | None = None, embed=None) -> int:
    if s is None:
        from esamkit.environment import load_profile, settings_for
        s = settings_for(load_profile(getattr(args, "env", None)))
    if args.action == "decisions":
        return _decisions(s)
    if graph is None:
        from esamkit.factory import get_graph_store
        try:
            graph = get_graph_store(s)
        except Exception as e:
            print(f"Can't open the graph store: {e}")
            return 1
    reqs = requirements_in(graph)
    if not reqs:
        print("The graph holds no requirements. Load it first: python -m crew.main graph reload")
        return 1
    if args.action == "suggest":
        if embed is None:
            from esamkit.factory import get_embedder
            embed = get_embedder(s).embed_documents
        return _suggest(args, reqs, s, embed)
    return _decide(args, reqs, graph, s)


def _suggest(args, reqs: dict, s: Settings, embed) -> int:
    from esamkit.trace_suggestions import suggest

    rejected = td.pairs(td.load(s.trace_decisions_yaml), td.REJECTED)
    found = suggest(reqs, embed, rejected=rejected, k=args.k, min_score=args.min_score)
    if args.only:
        found = [x for x in found if reqs[x["requirement"]].get("source_artifact") == args.only]
    SUGGESTIONS.parent.mkdir(parents=True, exist_ok=True)
    SUGGESTIONS.write_text(json.dumps(found, indent=1))
    if not found:
        print("No suggestions: every requirement that needs a parent has one, or no candidate scores "
              f"{args.min_score} or more.")
        return 0
    print(f"{len(found)} requirement(s) with no parent. Candidates, best first. The score ranks the candidates of one\n"
          "requirement; it does not say a trace exists (if none fits, the parent may not be written yet):\n")
    for x in found:
        print(f"{x['requirement']}  ({x['level']}, {x['subsystem']})\n    {x['text'][:160]}")
        for c in x["candidates"]:
            print(f"  -> {c['parent']}  {c['score']:.2f}  {c['text'][:110]}")
            print(f"       {'; '.join(c['reasons'][1:]) or 'no shared numbers or terms'}")
        print()
    print("These are suggestions only: none is a trace until an SE confirms it.\n"
          f"  python -m crew.main traces confirm {found[0]['requirement']} {found[0]['candidates'][0]['parent']}\n"
          f"  python -m crew.main traces reject  {found[0]['requirement']} {found[0]['candidates'][0]['parent']} --note \"why\"\n"
          f"Saved: {SUGGESTIONS}")
    return 0


def _decide(args, reqs: dict, graph: GraphStore, s: Settings) -> int:
    if len(args.pair) != 2:
        print(f"{args.action} takes two ids: the requirement, then the parent")
        return 2
    child, parent = args.pair
    for rid in (child, parent):
        if rid not in reqs:
            print(f"{rid} is not a requirement in the graph")
            return 1
    rules = classification_rules()
    if level_above(reqs[child].get("level"), rules) != reqs[parent].get("level"):
        print(f"{parent} ({reqs[parent].get('level')}) is not a level above {child} ({reqs[child].get('level')}): "
              "a trace runs from a requirement to one a level above it")
        return 1
    score = next((c["score"] for x in _saved() if x["requirement"] == child
                  for c in x["candidates"] if c["parent"] == parent), None)
    decision = td.CONFIRMED if args.action == "confirm" else td.REJECTED
    entry = td.record(s.trace_decisions_yaml, child, parent, decision, args.by, args.note, score)
    document = reqs[child].get("source_artifact")
    res = load_traceability(graph, load_baseline(s.baseline_yaml), s.documents_dir, only={document},
                            decisions_path=s.trace_decisions_yaml)
    print(f"{decision.capitalize()}: {child} -> {parent} (by {entry['by']}, {entry['at']}). Saved in {s.trace_decisions_yaml}.")
    print(f"Traceability of {document} rebuilt: {res['traces']} trace(s), "
          f"{res.get('traces_confirmed_by_se', 0)} of them confirmed by an SE.")
    return 0


def _decisions(s: Settings) -> int:
    loaded = td.load(s.trace_decisions_yaml)
    traces, tests = list(td.latest(loaded).values()), list(td.latest_verifies(loaded).values())
    if not (traces or tests):
        print(f"No decisions yet ({s.trace_decisions_yaml}).")
        return 0
    note = lambda d: f"  ({d['note']})" if d.get("note") else ""  # noqa: E731
    for d in traces:
        print(f"trace  {d['decision']:<9} {d['requirement']} -> {d['parent']}  by {d.get('by', '?')} on {d.get('at', '?')}{note(d)}")
    for d in tests:
        print(f"test   {d['decision']:<9} {d['test_case']} verifies {d['requirement']}  by {d.get('by', '?')} on {d.get('at', '?')}{note(d)}")
    return 0


def _saved(tests: bool = False):
    """The last suggestions written: traces (a list) or test links (a dict)."""
    try:
        return json.loads((TEST_SUGGESTIONS if tests else SUGGESTIONS).read_text())
    except (OSError, ValueError):
        return {} if tests else []


# ── Test links ──────────────────────────────────────────────────────────────

def add_test_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("action", choices=["suggest", "confirm", "reject", "decisions"])
    p.add_argument("pair", nargs="*", metavar="ID", help="confirm/reject: the test case, then the requirement")
    p.add_argument("--k", type=int, default=3, help="suggest: candidates per item (default 3)")
    p.add_argument("--only", default=None, help="suggest: only what involves this document (STD-BRK-001, SRS-BRK-001)")
    p.add_argument("--by", default=getpass.getuser(), help="confirm/reject: who decides (default: your login)")
    p.add_argument("--note", default="")


def run_tests(args, graph: GraphStore | None = None, s: Settings | None = None, embed=None) -> int:
    if s is None:
        from esamkit.environment import load_profile, settings_for
        s = settings_for(load_profile(getattr(args, "env", None)))
    if args.action == "decisions":
        return _decisions(s)
    if graph is None:
        from esamkit.factory import get_graph_store
        try:
            graph = get_graph_store(s)
        except Exception as e:
            print(f"Can't open the graph store: {e}")
            return 1
    snap = graph.snapshot()
    labels = {v["eid"]: v for v in snap["vertices"]}
    if not any(v["label"] == "TestCase" for v in labels.values()):
        print("The graph holds no test cases: ingest an STD first (python -m crew.main review <STD file>, then approve).")
        return 1
    if args.action == "suggest":
        if embed is None:
            from esamkit.factory import get_embedder
            embed = get_embedder(s).embed_documents
        return _suggest_tests(args, snap, s, embed)
    return _decide_test(args, labels, graph, s)


def _suggest_tests(args, snap: dict, s: Settings, embed) -> int:
    from esamkit.suggested_test_links import suggest_test_links

    rejected = td.verifies_pairs(td.load(s.trace_decisions_yaml), td.REJECTED)
    found = suggest_test_links(snap, embed, rejected=rejected, k=args.k)
    if args.only:
        doc = {v["eid"]: v["props"].get("source_artifact") for v in snap["vertices"]}
        found = {"unlinked_tests": [x for x in found["unlinked_tests"] if x["document"] == args.only
                                    or any(c["document"] == args.only for c in x["candidates"])],
                 "untested": [x for x in found["untested"] if doc.get(x["requirement"]) == args.only
                              or any(c["document"] == args.only for c in x["candidates"])]}
    TEST_SUGGESTIONS.parent.mkdir(parents=True, exist_ok=True)
    TEST_SUGGESTIONS.write_text(json.dumps(found, indent=1))
    if not (found["unlinked_tests"] or found["untested"]):
        print("No suggestions: every test case verifies a requirement, and no untested requirement looks checked by a test.")
        return 0
    first = None
    if found["unlinked_tests"]:
        print(f"{len(found['unlinked_tests'])} test case(s) linked to no requirement. Likeliest requirements, best first:\n")
    for x in found["unlinked_tests"]:
        said = f'Verifies line: "{x["verifies_as_written"]}"' if x["verifies_as_written"] else "no Verifies line"
        print(f"{x['test_case']}  ({x['document']}, {said})\n    {x['name'][:150]}")
        for c in x["candidates"]:
            first = first or (x["test_case"], c["requirement"])
            print(f"  -> {c['requirement']}  {c['score']:.2f}{'  EXACT' if c['exact'] else ''}  {c['text'][:100]}")
            print(f"       {'; '.join(r for r in c['reasons'] if not r.startswith('similar wording'))}")
        if not x["candidates"]:
            print("  (no candidate: the requirement it verifies may not be written yet)")
        print()
    if found["untested"]:
        print(f"{len(found['untested'])} untested requirement(s) that a test case seems to check without citing them:\n")
    for x in found["untested"]:
        print(f"{x['requirement']}  ({x['level']}, {x['subsystem']})\n    {x['text'][:150]}")
        for c in x["candidates"]:
            first = first or (c["test_case"], x["requirement"])
            print(f"  <- {c['test_case']}  {c['score']:.2f}{'  EXACT' if c['exact'] else ''}  {c['text'][:100]}")
            print(f"       {'; '.join(r for r in c['reasons'] if not r.startswith('similar wording'))}")
        print()
    print("These are suggestions only: none is a link until an SE confirms it. Check the test's steps and pass criteria\n"
          "against the requirement before confirming.")
    if first:
        print(f"  python -m crew.main tests confirm {first[0]} {first[1]}\n"
              f"  python -m crew.main tests reject  {first[0]} {first[1]} --note \"why\"")
    print(f"Saved: {TEST_SUGGESTIONS}")
    return 0


def _decide_test(args, V: dict, graph: GraphStore, s: Settings) -> int:
    if len(args.pair) != 2:
        print(f"{args.action} takes two ids: the test case, then the requirement")
        return 2
    test, requirement = args.pair
    if V.get(test, {}).get("label") != "TestCase":
        print(f"{test} is not a test case in the graph" + (" (it is a requirement: the test case comes first)"
                                                            if V.get(test, {}).get("label") == "Requirement" else ""))
        return 1
    if V.get(requirement, {}).get("label") != "Requirement":
        print(f"{requirement} is not a requirement in the graph")
        return 1
    saved = _saved(tests=True)
    score = next((c["score"] for x in saved.get("unlinked_tests", []) if x["test_case"] == test
                  for c in x["candidates"] if c["requirement"] == requirement), None)
    if score is None:
        score = next((c["score"] for x in saved.get("untested", []) if x["requirement"] == requirement
                      for c in x["candidates"] if c["test_case"] == test), None)
    decision = td.CONFIRMED if args.action == "confirm" else td.REJECTED
    entry = td.record_verifies(s.trace_decisions_yaml, test, requirement, decision, args.by, args.note, score)
    document = V[test]["props"].get("source_artifact")
    res = load_traceability(graph, load_baseline(s.baseline_yaml), s.documents_dir, only={document},
                            decisions_path=s.trace_decisions_yaml)
    print(f"{decision.capitalize()}: {test} verifies {requirement} (by {entry['by']}, {entry['at']}). "
          f"Saved in {s.trace_decisions_yaml}.")
    print(f"Traceability of {document} rebuilt: {res['verifies']} test link(s), "
          f"{res.get('verifies_confirmed_by_se', 0)} of them confirmed by an SE.")
    return 0
