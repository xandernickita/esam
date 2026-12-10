#!/usr/bin/env python3
"""
ESAM crew runner. (Full guide: crew/README.md.)

    python -m crew.main env [--env pilot-il5]           # check the environment

    # Pipeline A: a document (markdown, Word or a picture) -> reviewed -> approved -> ingested
    python -m crew.main review path/to/STD-BRK-001.md   # ontology check and review, then stop
    python -m crew.main review topology.png --set id=ICD-BRK-003 --set name="Brake bus topology" \
                                            --set revision=A --set attached_to=SUB-BRK-ECU
    python -m crew.main inbox                           # review every file in work/inbox/
    python -m crew.main runs                            # runs and their state
    python -m crew.main approve <run> [--note ...]      # ingest and verify
    python -m crew.main reject <run> --note "why"
    python -m crew.main undo <run>                      # reverse an ingest

    # Requirements a document states in a table, numbered paragraphs or prose, drafted in ESAM's form
    python -m crew.main restructure SRS-PWR-001 [--choose] [--dry-run]   # a candidate in work/drafts/, then review + approve

    # Pipeline B: an SRS drafted from an SE's brief, into work/drafts/
    python -m crew.main author data/briefs/SRS-ENG-001.yaml

    # A question answered by the agents
    python -m crew.main ask "Which brake requirements have no test?"

    # The task list and its worker
    python -m crew.main tasks add review|approve|author|ask ...
    python -m crew.main tasks list | show <id> | cancel <id> | requeue <id>
    python -m crew.main tasks clear [--status failed] [--older-than DAYS] [--reset-numbers] --yes   # remove finished tasks
    python -m crew.main worker [--once]

    # Admin commands: no agent, no model
    python -m crew.main graph status | reload | reset --yes
    python -m crew.main traces suggest | confirm REQ PARENT | reject REQ PARENT | decisions   # suggested traces
    python -m crew.main tests suggest | confirm TC REQ | reject TC REQ | decisions          # suggested test links
    python -m crew.main analyze [DOCUMENT]          # after an ingest: suggested links, gaps to write, draft briefs
    python -m crew.main baseline edit | show [ID] | check | standard | add <kind> "Name" ... | set ID ... | remove ID | undo | history
    python -m crew.main ontology edit | show | check | add <kind> ... | set attribute ... | remove <kind> ... | undo | history
    python -m crew.main ingest status | reload [--only ID ...] [--fresh] [--with-graph] | reset --yes

    # Read a diagram's systems and subsystems into the baseline
    python -m crew.main review architecture.png --set id=SSDD-LTV-002 ... --diagram-baseline propose|apply

Every run gets a folder work/runs/<timestamp>_<name>/ with the environment
report, the agents' output and a usage summary. Every model call and tool
call goes to the usage ledger (the database, or work/usage/usage.jsonl).
"""

import argparse
import getpass
import json
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from esamkit.environment import apply_telemetry, inspect, load_profile, resolve  # noqa: E402
from esamkit.usage import UsageLedger  # noqa: E402

from crew import analysis_admin, baseline_admin, graph_admin, ingest_admin, ontology_admin, traces_admin  # noqa: E402
from crew.terminal_log import logged  # noqa: E402

RUNS = ROOT / "work" / "runs"
LOGS = ROOT / "work" / "logs"            # a command's log before its run folder exists
LAST_RUN: dict = {}      # the run the current command made (its log goes there; the worker records it)
INBOX = ROOT / "work" / "inbox"
DRAFTS = ROOT / "work" / "drafts"


def new_run(name: str, environment: str) -> tuple[str, Path, UsageLedger]:
    run_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{name}"
    LAST_RUN.update(run_id=run_id, folder=RUNS / run_id)
    folder = RUNS / run_id
    folder.mkdir(parents=True, exist_ok=True)
    profile = load_profile(environment)
    want_db = (profile.get("usage") or {}).get("sink", "file") == "database"
    return run_id, folder, UsageLedger(run_id, profile["name"], dsn=resolve(profile)["dsn"] if want_db else None)


def record_crew_usage(ledger: UsageLedger, result, model: str, agent: str) -> dict:
    u = getattr(result, "token_usage", None)
    if not u:
        return {}
    usage = {"prompt_tokens": u.prompt_tokens, "completion_tokens": u.completion_tokens,
             "total_tokens": u.total_tokens, "requests": u.successful_requests}
    ledger.record("llm", agent=agent, model=model, prompt_tokens=u.prompt_tokens,
                  completion_tokens=u.completion_tokens, calls=max(1, u.successful_requests))
    return usage


@logged("env", LAST_RUN, LOGS)
def cmd_env(args) -> int:
    profile = load_profile(args.env)
    apply_telemetry(profile)
    report = inspect(args.env, network=not args.no_network)
    run_id, folder, ledger = new_run("environment", profile["name"])
    (folder / "environment.json").write_text(json.dumps(report, indent=1, default=str))
    print(f"Run {run_id}  (usage → {ledger.sink})\n")
    for p in report["probes"]:
        print(f"  {p['name']:<14} {p['status']:<15} {p['detail']}")
    if not report["capabilities"]["agents_can_run"]:
        print("\nNo reasoning model is available, so the Environment Engineer can't run. "
              f"Fix the llm.reasoning probe above. Report saved in {folder}")
        return 1

    from crew.crew import EsamCrew

    t = time.perf_counter()
    esam_crew = EsamCrew(profile["name"], ledger, report)
    crew = esam_crew.environment_crew()
    result = crew.kickoff(inputs={"environment": profile["name"],
                                  "needed_tools": ", ".join(report["capabilities"]["enabled"]) or "none"})
    usage = record_crew_usage(ledger, result, resolve(profile)["roles"]["reasoning"]["model"], "environment_engineer")
    routes = endpoint_report(esam_crew.llm)
    ledger.record("run", duration_ms=round((time.perf_counter() - t) * 1000),
                  detail={"command": "env", **usage, **({"endpoints": routes} if routes else {})})
    (folder / "environment_report.md").write_text(str(result.raw))
    print(f"\n{result.raw}\n\nSaved: {folder}\nUsage: {usage}")
    return 0 if "GREEN LIGHT" in str(result.raw) else 1


# ── Pipelines ───────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def prepare(env: str | None, pipeline: str):
    """Step 0 before every pipeline: the probes (no tokens). Returns
    (profile, report, crew) or exits with the reason the pipeline can't run."""
    from crew.crew import EsamCrew

    profile = load_profile(env)
    apply_telemetry(profile)
    report = inspect(env)
    if not report["capabilities"]["agents_can_run"]:
        sys.exit("NOT READY: no reasoning model. Run `python -m crew.main env` for the fixes.")
    return profile, report, EsamCrew


def check_tools(crew, pipeline: str) -> None:
    missing = crew.missing_tools(pipeline)
    if missing:
        sys.exit(f"NOT READY: this environment disables {', '.join(missing)}, which the {pipeline} pipeline needs. "
                 "Run `python -m esamkit.environment` to see why.")


def kickoff(crew, pipeline: str, wb, folder: Path, ledger: UsageLedger, inputs: dict) -> str:
    t = time.perf_counter()
    c = crew.pipeline_crew(pipeline, wb, folder)
    result = c.kickoff(inputs=inputs)
    for spec_name, out in zip(crew.PIPELINES[pipeline]["tasks"], result.tasks_output):
        (folder / f"{spec_name}.md").write_text(str(out.raw))
    usage = record_crew_usage(ledger, result, crew.llm.model.removeprefix("openai/"), f"crew:{pipeline}")
    routes = endpoint_report(crew.llm)
    ledger.record("run", duration_ms=round((time.perf_counter() - t) * 1000),
                  detail={"command": pipeline, **usage, **({"endpoints": routes} if routes else {})})
    print(f"\nUsage: {usage}")
    return str(result.raw)


def endpoint_report(llm) -> dict:
    """Which model endpoints served the run and which failed, when the profile
    lists fallbacks (crew/llm.py). Empty for a single endpoint."""
    summary = getattr(llm, "failover_summary", None)
    if summary is None:
        return {}
    rep = summary()
    if rep["failures"]:
        print("\nModel endpoints:")
        for name, calls in rep["served"].items():
            print(f"  served {calls:>3} call(s): {name}")
        for f in rep["failures"]:
            print(f"  FAILED: {f['route']}: {f['error'][:160]}")
    return rep


def find_run(run: str) -> Path:
    hits = sorted(p for p in RUNS.glob(f"*{run}*") if (p / "state.json").exists())
    if len(hits) != 1:
        sys.exit(f"{len(hits)} runs match {run!r}" + (": " + ", ".join(h.name for h in hits) if hits else ""))
    return hits[0]


def _workbench(profile: dict, folder: Path, state: dict):
    from crew.custom_tools import Workbench
    from esamkit.environment import settings_for
    return Workbench(settings_for(profile), folder, state)


def _parse_sets(pairs: list[str]) -> dict:
    out = {}
    for pair in pairs or []:
        key, _, value = pair.partition("=")
        if key not in ("id", "name", "type", "revision", "attached_to", "part") or not value:
            sys.exit(f"--set {pair!r}: use id=, name=, type=, revision=, attached_to= or part= (e.g. part='2 of 3')")
        out[key] = value
    return out


@logged("review", LAST_RUN, LOGS)
def review_one(path: Path, args) -> int:
    import tempfile

    from esamkit.environment import settings_for
    from esamkit.intake import conversion_attention, receive
    from esamkit.readers import UnsupportedDocument

    # Read the file once, before the run exists: a Word or picture file becomes
    # markdown here (its diagrams described), and that markdown is what the
    # agents review and the SE approves.
    from esamkit import proc

    with tempfile.TemporaryDirectory(prefix="esam-incoming-") as tmp:
        started = time.monotonic()
        print(f"Reading {path.name} ...", flush=True)
        try:
            # Every step that can take long (LibreOffice, each picture, each model call) says so as it starts.
            with proc.reporting(lambda text: print(f"  [{time.monotonic() - started:5.1f} s] {text}", flush=True)):
                got = receive(path, Path(tmp) / "incoming", settings_for(load_profile(args.env)), _parse_sets(args.set),
                              diagram_baseline=getattr(args, "diagram_baseline", None))
        except UnsupportedDocument as e:
            print(f"{path.name}: {e}")
            return 1
        entry = got["entry"]
        if not entry.get("id"):
            print(f"{path.name}: ESAM can't tell what this document is: it found no document id. Give it a title "
                  "'<ID> — <name>' (a '# <ID> — <name>' line in markdown; the Title or first line in Word), or a "
                  "header with a 'Document' field (a table, or a 'Document: <ID>' line). Or say it here: "
                  f"python -m crew.main review {path} --set id=... --set name=...")
            return 1
        print(f"Read {path.name} as {entry['id']} in {time.monotonic() - started:.1f} s. Checking the environment ...", flush=True)
        profile, report, EsamCrew = prepare(args.env, "review")
        run_id, folder, ledger = new_run(f"review_{entry['id']}", profile["name"])
        crew = EsamCrew(profile["name"], ledger, report)
        check_tools(crew, "review")
        shutil.copytree(Path(tmp) / "incoming", folder / "incoming")
    state = {"run_id": run_id, "kind": "intake", "state": "reviewing", "created": _now(),
             "environment": profile["name"], "source": str(path), "document": got["document"], "entry": entry}
    if got["conversion"]:
        state.update(original=got["original"], conversion=got["conversion"])
        (folder / "conversion.json").write_text(json.dumps(got["conversion"], indent=1, ensure_ascii=False))
        print(f"Converted {path.name} to markdown in {time.monotonic() - started:.1f} s ({got['conversion']['converter']}); "
              f"{len(got['conversion']['pictures'])} picture(s). The review is of {folder / got['document']}.")
        for line in conversion_attention(got["conversion"])[1:]:
            print(f"  {line}")
    if got["diagram_baseline"] != "off":
        # What the document's diagrams show. "apply" adds it when the SE approves; "propose" only reports.
        from esamkit.diagram_baseline import summary as proposal_summary
        lines = proposal_summary(got["baseline_proposal"]) or ["The document has no pictures to analyse."]
        state["diagram_baseline"] = {"mode": got["diagram_baseline"], "apply": got["diagram_baseline"] == "apply",
                                     "proposal": got["baseline_proposal"], "summary": lines}
        on_approval = ("On approval they are added to the baseline as candidates (python -m crew.main approve <run> "
                       "--no-apply-baseline to leave the baseline alone)." if got["diagram_baseline"] == "apply" else
                       "Nothing will be added (mode: propose). To add them on approval: approve <run> --apply-baseline.")
        (folder / "baseline_proposal.md").write_text(
            f"# Systems and subsystems read from the diagrams of {entry['id']}\n\n" + "\n".join(lines) + f"\n\n{on_approval}\n")
        print("Diagram analysis for the vehicle baseline:")
        for line in lines:
            print(f"  {line}")
        if (got["baseline_proposal"] or {}).get("additions"):
            print(f"  {on_approval}")
    wb = _workbench(profile, folder, state)
    wb.save()
    print(f"Run {run_id}: reviewing {entry['id']} (usage → {ledger.sink}). The agents start now; a model call can take "
          "a while, and each agent prints as it works.", flush=True)
    out = kickoff(crew, "review", wb, folder, ledger,
                  {"document": f"{entry['id']} ({entry.get('name', path.name)})", "run_id": run_id,
                   "request": f"review {entry['id']} for ingestion", "environment": profile["name"]})
    m = re.search(r"RECOMMENDATION:\s*(DO NOT INGEST|INGEST)", out)
    state.update(state="awaiting_approval", recommendation=m[1] if m else "none given")
    wb.save()
    (folder / "approval_request.md").write_text(out)
    print(f"\n{out}\n\nSTOPPED for SE approval. Read {folder / 'approval_request.md'}, then:\n"
          f"  python -m crew.main approve {run_id}\n  python -m crew.main reject {run_id} --note \"why\"")
    return 0


def cmd_review(args) -> int:
    path = Path(args.file).resolve()
    if not path.is_file():
        sys.exit(f"no such file: {path}")
    return review_one(path, args)


def cmd_inbox(args) -> int:
    from esamkit.readers import SUPPORTED, document_files

    from esamkit.intake import sweep_inbox

    INBOX.mkdir(parents=True, exist_ok=True)
    if not document_files(INBOX):
        print(f"Inbox is empty: drop documents ({', '.join(SUPPORTED)}) into {INBOX}")
        return 0
    out = sweep_inbox(INBOX, lambda f: review_one(f, args))
    print(f"\nInbox: {len(out['reviewed'])} reviewed and moved to {INBOX / 'done'}"
          + (f"; {len(out['left'])} NOT reviewed and left in the inbox: {', '.join(out['left'])}. The reason is printed "
             "above for each; fix the file, or review it alone with what it does not state: "
             "python -m crew.main review <file> --set id=... --set revision=... --set attached_to=..." if out["left"] else "."))
    return out["rc"]


def cmd_runs(args) -> int:
    rows = [json.loads((p / "state.json").read_text()) for p in sorted(RUNS.glob("*")) if (p / "state.json").exists()]
    if not rows:
        print("No pipeline runs yet.")
    for s in rows:
        print(f"  {s['run_id']:<44} {s['state']:<20} {s.get('entry', {}).get('id', ''):<13} "
              f"recommendation: {s.get('recommendation', '-')}")
    return 0


@logged("approve", LAST_RUN, LOGS)
def cmd_approve(args) -> int:
    folder = find_run(args.run)
    LAST_RUN.update(run_id=folder.name, folder=folder)
    state = json.loads((folder / "state.json").read_text())
    from esamkit.runs import awaits_decision
    if state["state"] == "ingest_refused" and awaits_decision(folder, state):
        state["state"] = "awaiting_approval"            # a refused ingest was undone, so it can be approved again
        state.pop("ingest_refusal", None)
    if state["state"] != "awaiting_approval":
        sys.exit(f"{state['run_id']} is {state['state']}, not awaiting approval.")
    if state.get("recommendation") != "INGEST" and not args.against_recommendation:
        sys.exit(f"The SE Reviewer recommended {state.get('recommendation')!r}. To approve anyway, add "
                 "--against-recommendation and a --note saying why.")
    LAST_RUN.update(run_id=state["run_id"], folder=folder)
    profile, report, EsamCrew = prepare(args.env or state["environment"], "ingest")
    run_id, ledger = state["run_id"], new_run_ledger(state, profile)
    crew = EsamCrew(profile["name"], ledger, report)
    check_tools(crew, "ingest")
    state["approval"] = {"decision": "approved", "by": args.by, "at": _now(), "note": args.note,
                         "against_recommendation": state.get("recommendation") != "INGEST"}
    if getattr(args, "apply_baseline", None) is not None:        # the SE's choice overrides the run's mode
        if args.apply_baseline and not state.get("diagram_baseline"):
            sys.exit("--apply-baseline: this run did not analyse its diagrams. Review the document again with "
                     "--diagram-baseline propose (or apply).")
        if state.get("diagram_baseline"):
            state["diagram_baseline"]["apply"] = bool(args.apply_baseline)
    if (state.get("diagram_baseline") or {}).get("apply"):
        state["approval"]["baseline_additions_approved"] = [
            a["id"] for a in (state["diagram_baseline"].get("proposal") or {}).get("additions") or []]
    wb = _workbench(profile, folder, state)
    wb.save()
    entry = state["entry"]
    out = kickoff(crew, "ingest", wb, folder, ledger,
                  {"document": f"{entry['id']} ({entry.get('name', '')})", "run_id": run_id,
                   "request": f"ingest and verify {entry['id']}", "environment": profile["name"]})
    if state["state"] == "awaiting_approval":           # the ingest tool refused
        state["state"] = "ingest_refused"
    _undo_a_failed_ingestion(wb, folder, state)
    lines = _verification_lines(state)
    (folder / "verification_report.md").write_text("```\n" + "\n".join(lines) + "\n```\n\n" + out)
    analysis = _analyse_after_ingest(wb, folder, state) if state["state"] == "verified" else ""
    wb.save()
    print(f"\n{out}\n\n" + "\n".join(lines) + f"\n\nRun {run_id}: {state['state'].replace('_', ' ')}. "
          f"Report: {folder / 'verification_report.md'}" + (f"\n{analysis}" if analysis else ""))
    return 0 if state["state"] == "verified" else 1


def _analyse_after_ingest(wb, folder: Path, state: dict) -> str:
    """The post-ingest analysis of the document just ingested (crew/analysis_admin.py), into the run folder.
    It only reports, so a failure here never fails the approval: it is noted and the command can be run again."""
    doc = state["entry"]["id"]
    try:
        result = analysis_admin.write_report(wb.graph.snapshot(), wb.emb.embed_documents, wb.s, folder / "analysis", doc)
    except Exception as e:                                   # noqa: BLE001
        state["analysis"] = {"error": f"{type(e).__name__}: {e}"}
        return f"Post-ingest analysis failed ({type(e).__name__}: {e}). Run it again: python -m crew.main analyze {doc}"
    state["analysis"] = {"report": str(folder / "analysis" / "analysis.md"), "briefs": [b["path"] for b in result["briefs"]]}
    return analysis_admin.summary(result) + f"\nAnalysis: {folder / 'analysis' / 'analysis.md'}"


def _undo_a_failed_ingestion(wb, folder: Path, state: dict) -> None:
    from esamkit.intake import undo_failed_ingestion
    undo_failed_ingestion(state, folder, wb.store, wb.graph, wb.emb, wb.s)


def _verification_lines(state: dict) -> list[str]:
    from esamkit.runs import verification_lines
    return verification_lines(state)


def new_run_ledger(state: dict, profile: dict) -> UsageLedger:
    """The usage of an approval continues its run's record."""
    want_db = (profile.get("usage") or {}).get("sink", "file") == "database"
    return UsageLedger(state["run_id"], profile["name"], dsn=resolve(profile)["dsn"] if want_db else None)


def cmd_reject(args) -> int:
    from esamkit.runs import reject

    try:
        state = reject(find_run(args.run).name, args.by, args.note)
    except (LookupError, ValueError) as e:
        sys.exit(str(e))
    print(f"Rejected {state['run_id']}. Nothing was ingested.")
    return 0


@logged("undo", LAST_RUN, LOGS)
def cmd_undo(args) -> int:
    from esamkit.intake import undo

    folder = find_run(args.run)
    LAST_RUN.update(run_id=folder.name, folder=folder)
    state = json.loads((folder / "state.json").read_text())
    if not (folder / "manifest.json").exists() or state["state"] == "undone" or state.get("undo"):
        sys.exit(f"{state['run_id']} is {state['state']}: nothing to undo.")
    profile = load_profile(args.env or state["environment"])
    wb = _workbench(profile, folder, state)
    manifest = json.loads((folder / "manifest.json").read_text())
    res = undo(manifest, wb.store, wb.graph, wb.emb if manifest.get("previous_file") else None, wb.s)
    state.update(state="undone", undo={"by": args.by, "at": _now(), **res})
    wb.save()
    print(f"Undone {state['run_id']}: {json.dumps(res, default=str)}")
    return 0


def cmd_graph(args) -> int:
    """Reload or reset the graph (crew/graph_admin.py). No agent, no model."""
    return graph_admin.run(args)


def cmd_traces(args) -> int:
    """Suggested traces: list, confirm, reject (crew/traces_admin.py). No agent, no chat model."""
    return traces_admin.run(args)


def cmd_tests(args) -> int:
    """Suggested test links: list, confirm, reject (crew/traces_admin.py). No agent, no chat model."""
    return traces_admin.run_tests(args)


def cmd_analyze(args) -> int:
    """Post-ingest analysis (crew/analysis_admin.py). No agent, no chat model."""
    return analysis_admin.run(args)


def cmd_baseline(args) -> int:
    """Show, check or edit the vehicle baseline (crew/baseline_admin.py). No agent, no model."""
    return baseline_admin.run(args)


def cmd_ontology(args) -> int:
    """Show, check or change the ontology (crew/ontology_admin.py). Not a pipeline: no agent, no model."""
    return ontology_admin.run(args)


def cmd_ingest(args) -> int:
    """Reload or reset the search store (crew/ingest_admin.py). No agent, no chat model."""
    return ingest_admin.run(args)


@logged("author", LAST_RUN, LOGS)
def cmd_author(args) -> int:
    from crew.custom_tools import _authoring, build_pack

    brief_path = Path(args.brief).resolve()
    if not brief_path.is_file():
        sys.exit(f"no such brief: {brief_path}")
    doc = (yaml.safe_load(brief_path.read_text()) or {}).get("document") or {}
    if not doc.get("id"):
        sys.exit(f"{brief_path.name}: the brief needs document.id")
    profile, report, EsamCrew = prepare(args.env, "author")
    run_id, folder, ledger = new_run(f"author_{doc['id']}", profile["name"])
    crew = EsamCrew(profile["name"], ledger, report)
    check_tools(crew, "author")
    shutil.copy2(brief_path, folder / "brief.yaml")
    state = {"run_id": run_id, "kind": "author", "state": "drafting", "created": _now(), "environment": profile["name"],
             "brief": str(folder / "brief.yaml"), "entry": {"id": doc["id"]}, "model": crew.llm.model,
             "drafts": str(DRAFTS / f"{doc['id']}_{run_id.split('_author')[0]}")}
    wb = _workbench(profile, folder, state)
    wb.save()
    _, assessment, _, _ = _authoring(wb)
    print(f"Run {run_id}: drafting {doc['id']} (CSCI {assessment['csci_swci'] or 'no SSFs'}; usage → {ledger.sink})")
    for f in assessment["findings"]:
        print(f"  brief {f['level']}: {f['where']}: {f['message']}")
    if not assessment["ok"]:
        state["state"] = "brief_rejected"
        wb.save()
        print("The brief has errors; fix them before drafting.")
        return 1
    out = kickoff(crew, "author", wb, folder, ledger,
                  {"document": f"{doc['id']} ({doc.get('name', '')})", "run_id": run_id,
                   "request": f"draft {doc['id']} for {doc.get('subsystem')}", "environment": profile["name"]})
    if not (folder / "draft.md").exists():
        state["state"] = "no_draft"
        wb.save()
        print(f"\n{out}\n\nNo draft was saved.")
        return 1
    files = build_pack(wb)                      # always from the final draft
    review = folder / "b3_verify_srs.md"
    if review.exists():
        shutil.copy2(review, Path(state["drafts"]) / "se_reviewer_memo.md")
    m = re.search(r"VERDICT:\s*(READY FOR SE REVIEW|NOT READY)", review.read_text() if review.exists() else "")
    state.update(state="candidate", verdict=m[1] if m else "none given", recommendation=m[1] if m else "-")
    wb.save()
    lint = state["final_lint"]
    print(f"\n{out}\n\nCandidate draft: {files['draft']}\nEvidence pack:   {files['evidence_pack']}\n"
          f"Lint: {lint['errors']} errors, {lint['warnings']} warnings. Reviewer verdict: {state['verdict']}.\n"
          f"Next: python -m crew.main review {files['draft']}")
    return 0 if lint["errors"] == 0 else 1


@logged("ask", LAST_RUN, LOGS)
def cmd_ask(args) -> int:
    profile, report, EsamCrew = prepare(args.env, "ask")
    run_id, folder, ledger = new_run("ask", profile["name"])
    crew = EsamCrew(profile["name"], ledger, report)
    check_tools(crew, "ask")
    wb = _workbench(profile, folder, {})
    (folder / "question.txt").write_text(args.question)
    out = kickoff(crew, "ask", wb, folder, ledger, {"request": args.question, "environment": profile["name"],
                                                    "document": "", "run_id": run_id})
    (folder / "answer.md").write_text(out)
    print(f"\n{out}\n\nSaved: {folder}")
    return 0


def cmd_restructure(args) -> int:
    """Draft, in ESAM's form, the requirements a document states another way (esamkit/restructure.py).
    No agent, no model. The result is a candidate for `review` and the SE's `approve`."""
    from esamkit import restructure as rs
    from esamkit.environment import load_profile, settings_for

    def choose(st) -> bool:
        print(f"\n  line {st.line} ({st.layout}{', ' + st.own_id if st.own_id else ''}){'  ⚠ ' + '; '.join(st.flags) if st.flags else ''}"
              f"\n    {st.text}")
        try:
            return input("  Draft this as a requirement? [Y/n] ").strip().lower() not in ("n", "no")
        except EOFError:
            return True

    try:
        res = rs.run(args.target, settings_for(load_profile(args.env)), DRAFTS, choose if args.choose else None,
                     args.revision, args.dry_run)
    except rs.RestructureError as e:
        print(f"restructure: {e}")
        return 1
    print(rs.describe(res, args.dry_run))
    return 0


# ── The task list ───────────────────────────────────────────────────────────

def _queue(env: str | None = None):
    from esamkit.tasks import TaskQueue
    profile = load_profile(env)
    try:
        return TaskQueue(resolve(profile)["dsn"]), profile
    except Exception as e:
        sys.exit(f"The task list needs the profile's database: {type(e).__name__}: {e}")


def _outcome(rc: int) -> dict:
    """What a finished command left in its run folder, in one line for people."""
    run_id, folder = LAST_RUN.get("run_id", ""), LAST_RUN.get("folder")
    state = json.loads((folder / "state.json").read_text()) if folder and (folder / "state.json").exists() else {}
    s, line = state.get("state", ""), f"exit {rc}"
    if s == "awaiting_approval":
        line = f"awaiting SE approval (recommendation: {state.get('recommendation')}): crew.main approve {run_id}"
    elif s in ("verified", "ingested_health_blocked", "ingestion_failed"):
        line = {"verified": "ingested; health verification passed",
                "ingested_health_blocked": f"ingested; health verification BLOCKED: crew.main undo {run_id} reverses the ingest",
                "ingestion_failed": "ingestion FAILED and was undone: the document is not in the baseline" if state.get("undo")
                                    else f"ingestion FAILED: crew.main undo {run_id}"}[s]
    elif s == "ingest_refused" and state.get("ingest_refusal"):
        r = state["ingest_refusal"]
        line = (f"ingest REFUSED ({r['reason'][:160]}); " + ("undone: the document is not in the baseline. " if r["clean"]
                else "NOT fully undone, see the verification report. ") + f"Fix the cause, then: crew.main approve {run_id}")
    elif s in ("verification_failed", "ingest_refused", "rejected", "undone"):
        line = s.replace("_", " ")
    elif s == "candidate":
        lint = state.get("final_lint", {})
        line = (f"candidate draft, {lint.get('errors')} errors / {lint.get('warnings')} warnings, reviewer: "
                f"{state.get('verdict')}; pack: {(state.get('evidence_pack') or {}).get('evidence_pack', '')}")
    elif folder and (folder / "answer.md").exists():
        line = f"answer: {folder / 'answer.md'}"
    elif folder and (folder / "environment_report.md").exists():
        line = "GREEN LIGHT" if rc == 0 else "NOT READY"
    return {"ok": rc == 0, "run_id": run_id, "outcome": line,
            "result": {**{k: state.get(k) for k in ("state", "recommendation", "verdict", "final_lint", "evidence_pack") if k in state},
                       **({"ingestion": state["verification"]["ingestion"]["ok"], "health": state["verification"]["health"]["ok"]}
                          if "ingestion" in (state.get("verification") or {}) else {})}}


def _handlers() -> dict:
    ns = argparse.Namespace

    def run(fn, task, **kw):
        return _outcome(fn(ns(env=task["environment"] or None, **kw)))

    def review(task):
        path = Path(task["payload"]["file"])
        return _outcome(review_one(path if path.is_absolute() else ROOT / path,
                                   ns(env=task["environment"] or None, set=task["payload"].get("set") or [])))

    return {
        "review": review,
        "approve": lambda t: run(cmd_approve, t, run=t["payload"]["run"], by=t["created_by"],
                                 note=t["payload"].get("note", ""),
                                 against_recommendation=t["payload"].get("against_recommendation", False)),
        "author": lambda t: run(cmd_author, t, brief=t["payload"]["brief"]),
        "ask": lambda t: run(cmd_ask, t, question=t["payload"]["question"]),
        "env": lambda t: run(cmd_env, t, no_network=False),
    }


def cmd_tasks(args) -> int:
    from esamkit.tasks import KINDS

    q, profile = _queue(args.env)
    if args.action == "add":
        if not args.rest or args.rest[0] not in KINDS:
            sys.exit(f"tasks add <kind> ...: kind is one of {', '.join(KINDS)}")
        args.kind, arg = args.rest[0], " ".join(args.rest[1:])
        if not arg and args.kind != "env":
            sys.exit(f"tasks add {args.kind} needs its argument (a file, brief, run id or question)")
        payload = {"review": lambda: {"file": arg, "set": args.set or []}, "author": lambda: {"brief": arg},
                   "ask": lambda: {"question": arg}, "env": lambda: {},
                   "approve": lambda: {"run": arg, "note": args.note,
                                       "against_recommendation": args.against_recommendation}}[args.kind]()
        for key in ("file", "brief"):
            if key in payload and not (ROOT / payload[key]).exists() and not Path(payload[key]).exists():
                sys.exit(f"no such file: {payload[key]}")
        tid = q.add(args.kind, payload, created_by=args.by, priority=args.priority, environment=args.env or "")
        print(f"Task {tid} queued: {args.kind} {arg}. Run `python -m crew.main worker` to process the list.")
        return 0
    if args.action == "list":
        rows = q.list(args.status)
        if not rows:
            print("No tasks.")
        for r in rows:
            what = r["payload"].get("file") or r["payload"].get("brief") or r["payload"].get("run") or r["payload"].get("question", "")
            print(f"  {r['id']:>4}  {r['status']:<9} {r['kind']:<8} {str(what)[:46]:<46} {r['outcome'][:70]}")
        return 0
    if args.action == "clear":
        from esamkit.tasks import clear_history
        try:
            text, rc = clear_history(q, args.status, args.older_than, args.yes, args.reset_numbers)
        except ValueError as e:
            sys.exit(f"tasks clear: {e}")
        print(text)
        return rc
    task = q.get(int(args.rest[0])) if args.rest and args.rest[0].isdigit() else None
    if task is None:
        sys.exit(f"no task {' '.join(args.rest)}")
    if args.action == "show":
        print(json.dumps(task, indent=1, default=str))
        return 0
    ok = q.cancel(task["id"]) if args.action == "cancel" else q.requeue(task["id"])
    print(f"Task {task['id']}: {args.action} {'done' if ok else 'not possible (status ' + task['status'] + ')'}")
    return 0 if ok else 1


def cmd_worker(args) -> int:
    from esamkit.tasks import process_one, worker_name

    q, _ = _queue(args.env)
    handlers, me = _handlers(), worker_name()
    if args.kinds:
        handlers = {k: v for k, v in handlers.items() if k in args.kinds}
    print(f"Worker {me}: kinds {', '.join(handlers)}; {'one task' if args.once else f'polling every {args.poll} s (Ctrl-C stops)'}")
    done = 0
    try:
        while True:
            task = process_one(q, handlers, me)
            if task is None:
                if args.once or (args.drain and done):
                    break
                time.sleep(args.poll)
                continue
            done += 1
            print(f"\nTask {task['id']} {task['kind']}: {task['status']}: {task['outcome']}")
            if args.once:
                break
    except KeyboardInterrupt:
        print("\nStopped. A task left 'running' can be put back with `tasks requeue <id>`.")
    print(f"Worker {me}: {done} task(s) processed.")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="ESAM crew runner")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_, env=True):
        p = sub.add_parser(name, help=help_)
        p.set_defaults(fn=fn)
        if env:
            p.add_argument("--env", default=None, help="environment profile (default: ESAM_ENV or local)")
        return p

    e = add("env", cmd_env, "step 0: check the environment")
    e.add_argument("--no-network", action="store_true", help="don't contact model endpoints in the probes")
    for name, fn, help_ in (("review", cmd_review, "A1+A2 on one document, then stop for approval"),
                            ("inbox", cmd_inbox, "review every document in work/inbox/")):
        p = add(name, fn, help_)
        if name == "review":
            p.add_argument("file")
        p.add_argument("--set", action="append", metavar="KEY=VALUE",
                       help="supply a field the document doesn't state (revision=A, attached_to=SUB-...)")
        p.add_argument("--diagram-baseline", choices=["off", "propose", "apply"], default=None,
                       help="analyse the document's picture diagrams for systems and subsystems: propose = list what "
                            "the baseline lacks; apply = also add them, as candidates, when the run is approved "
                            "(default: ESAM_DIAGRAM_BASELINE / the profile's documents.diagram_baseline, normally off)")
    add("runs", cmd_runs, "list pipeline runs", env=False)
    for name, fn in (("approve", cmd_approve), ("reject", cmd_reject), ("undo", cmd_undo)):
        p = add(name, fn, f"{name} a run")
        p.add_argument("run", help="run id (or a unique part of it)")
        p.add_argument("--by", default=getpass.getuser(), help="who decides (default: your login)")
        p.add_argument("--note", default="", required=(name == "reject"))
        if name == "approve":
            p.add_argument("--against-recommendation", action="store_true")
            p.add_argument("--apply-baseline", dest="apply_baseline", action="store_true", default=None,
                           help="add the systems and subsystems the run read from the diagrams to the baseline")
            p.add_argument("--no-apply-baseline", dest="apply_baseline", action="store_false",
                           help="ingest the document but leave the vehicle baseline's structure alone")
    rs_ = add("restructure", cmd_restructure, "draft, in ESAM's form, the requirements a document states another way")
    rs_.add_argument("target", help="a document id in the baseline (SRS-PWR-001) or a file")
    rs_.add_argument("--choose", action="store_true", help="ask about each statement before drafting it")
    rs_.add_argument("--revision", default=None, help="the candidate's revision (default: the one after the current)")
    rs_.add_argument("--dry-run", action="store_true", help="show what would be drafted; write nothing")

    tk = add("tasks", cmd_tasks, "the task list: add, list, show, cancel, requeue, clear (remove the history)")
    tk.add_argument("action", choices=["add", "list", "show", "cancel", "requeue", "clear"])
    tk.add_argument("rest", nargs="*", help="add: <kind> <file | brief | run id | question>;  show/cancel/requeue: <task id>")
    tk.add_argument("--by", default=getpass.getuser(), help="who adds it (an approve task records this person)")
    tk.add_argument("--note", default="")
    tk.add_argument("--priority", type=int, default=0)
    tk.add_argument("--status", default=None, help="list: only this status;  clear: only done, failed or cancelled")
    tk.add_argument("--older-than", type=float, default=None, metavar="DAYS", help="clear: only tasks finished more than DAYS ago")
    tk.add_argument("--yes", action="store_true", help="clear: remove them (without it, only the count is shown)")
    tk.add_argument("--reset-numbers", action="store_true",
                    help="clear: also start task numbers again (the next task is 1 when none is left in the list)")
    tk.add_argument("--set", action="append", metavar="KEY=VALUE")
    tk.add_argument("--against-recommendation", action="store_true")
    w = add("worker", cmd_worker, "process the task list")
    w.add_argument("--once", action="store_true", help="one task, then stop")
    w.add_argument("--drain", action="store_true", help="stop when the list is empty")
    w.add_argument("--poll", type=float, default=10.0)
    w.add_argument("--kinds", nargs="*", help="only these kinds")
    b = add("author", cmd_author, "Pipeline B: draft an SRS from an SE's brief, verified, with an evidence pack")
    b.add_argument("brief")
    g = add("graph", cmd_graph, "the graph: status, reload (rebuild from the baseline), reset (empty it)")
    graph_admin.add_arguments(g)
    tr = add("traces", cmd_traces, "suggested traces for requirements with no parent: suggest, confirm, reject, decisions")
    traces_admin.add_arguments(tr)
    te = add("tests", cmd_tests, "suggested test links: test cases linked to nothing, untested requirements a test seems to check")
    traces_admin.add_test_arguments(te)
    an = add("analyze", cmd_analyze, "after an ingest: suggested test links and traces, gaps to write, draft briefs for software with no SRS")
    analysis_admin.add_arguments(an)
    bl = add("baseline", cmd_baseline, "the vehicle baseline: show, check, add (vehicle, system, subsystem, function ...), remove")
    baseline_admin.add_arguments(bl)
    on = add("ontology", cmd_ontology, "the ontology: show, check, add / set / remove (values, attributes, document types, rules, words)")
    ontology_admin.add_arguments(on)
    i = add("ingest", cmd_ingest, "the search store: status, reload (re-ingest the baseline's documents), reset (empty it)")
    ingest_admin.add_arguments(i)
    a = add("ask", cmd_ask, "answer a question with the three agents")
    a.add_argument("question")
    args = ap.parse_args()
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
