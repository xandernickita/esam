"""
Post-ingest analysis (esamkit/post_ingest.py): suggested links and the gaps
still to write. No agent, no chat model; the local embedding model only.

    python -m crew.main analyze                  # the whole graph
    python -m crew.main analyze SRS-BRK-001      # what involves one document
    python -m crew.main analyze --k 5

It writes, in work/analysis/<time>[_<document>]/:

    analysis.md       the report: suggested test links, suggested traces, gaps, briefs
    analysis.json     the same, for the Cockpit and for the record
    briefs/*.yaml     a draft Pipeline B brief for each software subsystem with no SRS

It changes nothing else. Links are decided with `tests` and `traces`
(confirm / reject); gaps are closed by writing the requirement or test.

An approved ingest runs the same analysis for its document and writes the
report into its run folder (write_report below).
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from esamkit import trace_decisions as td  # noqa: E402
from esamkit.config import Settings  # noqa: E402
from esamkit.graphstores.base import GraphStore  # noqa: E402

ANALYSIS = ROOT / "work" / "analysis"


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("document", nargs="?", default=None, help="only what involves this document (SRS-BRK-001)")
    p.add_argument("--k", type=int, default=3, help="candidates per item (default 3)")


def write_report(snapshot: dict, embed, s: Settings, folder: Path, document: str | None = None, k: int = 3) -> dict:
    """Run the analysis and write analysis.md, analysis.json and briefs/ into `folder`. Returns the result."""
    from esamkit.post_ingest import analyze, render

    result = analyze(snapshot, embed, td.load(s.trace_decisions_yaml), document=document, k=k)
    folder.mkdir(parents=True, exist_ok=True)
    for b in result["briefs"]:
        path = folder / "briefs" / f"{b['document']}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(b["yaml"], encoding="utf-8")
        b["path"] = str(path)
    (folder / "analysis.md").write_text(render(result), encoding="utf-8")
    (folder / "analysis.json").write_text(json.dumps({**result, "briefs": [{k_: v for k_, v in b.items() if k_ != "yaml"}
                                                                          for b in result["briefs"]]}, indent=1, default=str))
    return result


def counts(result: dict) -> dict:
    """{"links": suggestions to decide, "gaps": gaps to write, "briefs": draft briefs} (also the Cockpit's)."""
    t, g = result["tests"], result["gaps"]
    return {"links": len(t["unlinked_tests"]) + len(t["untested"]) + len(result["traces"]),
            "gaps": (sum(len(x["requirements"]) for x in g["parent_not_written"]) + len(g["nothing_below"]) + len(g["no_test"])
                     + len(g["tests_citing_unknown"]) + len(g["no_srs"])),
            "briefs": len(result["briefs"])}


def summary(result: dict) -> str:
    """Two or three lines for the terminal."""
    t = result["tests"]
    c = counts(result)
    links, gaps = c["links"], c["gaps"]
    return (f"Analysis: {len(t['unlinked_tests'])} test case(s) linked to nothing, {len(t['untested'])} untested requirement(s) "
            f"a test seems to check, {len(result['traces'])} requirement(s) with no parent; {gaps} gap(s) to write"
            + (f", {len(result['briefs'])} draft brief(s)" if result["briefs"] else "") + "."
            + ("" if links or gaps else " Nothing to suggest."))


def run(args, graph: GraphStore | None = None, s: Settings | None = None, embed=None, folder: Path | None = None) -> int:
    if s is None:
        from esamkit.environment import load_profile, settings_for
        s = settings_for(load_profile(getattr(args, "env", None)))
    if graph is None:
        from esamkit.factory import get_graph_store
        try:
            graph = get_graph_store(s)
        except Exception as e:
            print(f"Can't open the graph store: {e}")
            return 1
    snapshot = graph.snapshot()
    if not any(v["label"] == "Requirement" for v in snapshot["vertices"]):
        print("The graph holds no requirements. Load it first: python -m crew.main graph reload")
        return 1
    if args.document and not any(v["eid"] == args.document for v in snapshot["vertices"]):
        print(f"{args.document} is not a document in the graph")
        return 1
    if embed is None:
        from esamkit.factory import get_embedder
        embed = get_embedder(s).embed_documents
    folder = folder or ANALYSIS / (datetime.now().strftime("%Y%m%d_%H%M%S") + (f"_{args.document}" if args.document else ""))
    result = write_report(snapshot, embed, s, folder, args.document, args.k)
    print((folder / "analysis.md").read_text())
    print(summary(result) + f"\nSaved: {folder / 'analysis.md'}")
    return 0
