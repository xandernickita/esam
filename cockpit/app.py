"""
The SE Cockpit: the web front end, built on esamkit.

    Dashboard   health report, graph counts, document coverage, requirements,
                interfaces, the last run of each check
    Graph       the baseline as a tree, a tree with interface arcs, a network
    Ontology    the SE vocabulary file, and whether the baseline passes it
    Tasks       the crew's task list, reviews waiting for an SE's decision,
                recent runs with their logs, and a form to queue work
                (done by a worker: python -m crew.main worker)

    uvicorn cockpit.app:app --port 8080        # from the project root
    open http://127.0.0.1:8080

The page (static/index.html) downloads nothing, so it works air-gapped. It
can also be written out as one file with the data baked in: export_snapshot.py.
"""

import json
import threading
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from fastapi import Body, Depends, FastAPI, HTTPException, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse

import yaml

from crew import analysis_admin
from cockpit import attention
from esamkit import runlog
from esamkit import runs as crew_runs
from esamkit.config import PROJECT_ROOT, settings
from esamkit.factory import get_graph_store
from esamkit.graphstores.base import GraphStore
from esamkit.health import health_report
from esamkit.coverage import document_needs
from esamkit.ontology import check_baseline, default_ontology

PAGE = Path(__file__).parent / "static" / "index.html"

# The document types the Dashboard checks: every type some ontology rule can
# require. Which of them each subsystem actually needs comes from the rules.
DOC_TYPES = default_ontology().required_types()
ONTOLOGY_LOADED_AT = datetime.now(timezone.utc)
_ONTOLOGY_FILE = {"seen": None, "problem": ""}


def current_ontology():
    """The ontology, read again when its file has changed, so an edit shows without restarting the Cockpit.
    A file that can't be read (half-written, a mistake in it) leaves the loaded version in use; the
    Ontology tab then says the file is newer than what is shown, and why."""
    global DOC_TYPES, ONTOLOGY_LOADED_AT
    from esamkit.ontology import load_ontology
    try:
        st = settings.ontology_yaml.stat()
        seen = (st.st_mtime_ns, st.st_size)
    except OSError:
        return default_ontology()
    if _ONTOLOGY_FILE["seen"] is None:
        _ONTOLOGY_FILE["seen"] = seen
    elif seen != _ONTOLOGY_FILE["seen"]:
        _ONTOLOGY_FILE["seen"] = seen
        try:
            load_ontology()                              # it reads: use it from now on, everywhere in this process
        except Exception as e:
            _ONTOLOGY_FILE["problem"] = f"{type(e).__name__}: {e}"
        else:
            default_ontology.cache_clear()
            DOC_TYPES = default_ontology().required_types()
            ONTOLOGY_LOADED_AT, _ONTOLOGY_FILE["problem"] = datetime.now(timezone.utc), ""
    return default_ontology()

# The page ships as a fragment (title, style, markup, script) so the very same
# file can be published as a snapshot; the server adds the document shell.
_SHELL = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
          '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
          '</head><body>{page}</body></html>')
_DATA_SLOT = '<script id="esam-data" type="application/json">null</script>'

app = FastAPI(title="ESAM SE Cockpit (learning build)")
# The page's payload is the whole graph: 8 MB of JSON at 13,000 entries, 0.4 MB compressed (level 5 is nearly
# as small as level 9 at a quarter of the time). Browsers ask for it compressed.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)


@lru_cache(maxsize=1)
def get_graph() -> GraphStore:
    # One connection for the process; tests override this dependency.
    return get_graph_store()


def get_runs_dsn() -> str:
    # The main database: run log and chunk counts. Tests point this elsewhere.
    return settings.pg_dsn


def last_runs(dsn: str) -> list[dict]:
    """The latest run of each check. A missing or unreachable run log just
    means "never run"; it must not take the Dashboard down."""
    try:
        return runlog.last_runs(dsn)
    except Exception:
        return []


def required_by_rules(snapshot: dict) -> dict[str, dict[str, list[str]]]:
    """{eid: {doc_type: [why, ...]}} from the ontology's rules: every subsystem, and every system and
    vehicle a rule names."""
    return {eid: {t: r["why"] for t, r in n["required"].items()}
            for eid, n in document_needs(snapshot, default_ontology()).items()}


def ontology_payload() -> dict:
    """The ontology as loaded, where it came from, and the baseline checked against it."""
    onto, path = current_ontology(), settings.ontology_yaml
    findings = onto.check_self() + check_baseline(onto, yaml.safe_load(settings.baseline_yaml.read_text()),
                                                  settings.documents_dir)
    modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    try:
        relative = str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        relative = str(path)
    return {
        "path": str(path),
        "relative_path": relative,
        "file_modified": modified.isoformat(timespec="seconds"),
        "loaded_at": ONTOLOGY_LOADED_AT.isoformat(timespec="seconds"),
        "changed_since_load": bool(_ONTOLOGY_FILE["problem"]),
        "load_problem": _ONTOLOGY_FILE["problem"],
        "data": onto.data,
        "check": [{"level": f.level, "where": f.where, "message": f.message} for f in findings],
    }


def health_of(graph: GraphStore, dsn: str) -> dict:
    """The six-check health report (esamkit/health.py). Chunk counts come
    straight from the database: no embedding model is loaded."""
    from esamkit.vectorstores.pgvector_store import chunk_counts

    try:
        chunks = chunk_counts(dsn, settings.collection)
    except Exception:
        chunks = {}
    return health_report(graph, current_ontology(), yaml.safe_load(settings.baseline_yaml.read_text()),
                         settings.documents_dir, chunks)


def collect(graph: GraphStore, doc_types: list[str], runs: list[dict] | None = None,
            dsn: str | None = None, tasks: bool = True) -> dict:
    """Everything the page draws, in one payload (also what a snapshot embeds). tasks=False leaves out the
    Tasks tab's part, which changes while a task runs (see the cache in front of /api/cockpit)."""
    onto = current_ontology()
    snapshot = graph.snapshot()
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "graph": snapshot,
        "doc_types": doc_types,
        "doc_type_names": {t: d.get("name", t) for t, d in onto.document_types.items()},
        "gaps": {t: [r["eid"] for r in graph.artifact_gaps(t)] for t in doc_types},
        "required": required_by_rules(snapshot),
        "needs": document_needs(snapshot, onto),  # per entry: has it, covered from above, or missing
        "trace": {"summary": graph.trace_summary(), "untested": graph.untested_requirements()},
        "rules": onto.rules.get("required_documents", []),
        "ontology": ontology_payload(),
        "health": health_of(graph, dsn or settings.pg_dsn),
        "runs": runs or [],
    }
    if tasks:                               # the whole payload: the Tasks tab's part, and what needs attention
        out["tasks"] = tasks_payload(dsn or settings.pg_dsn)
        out["attention"] = attention.rows_for(out, out["tasks"], analysis_admin.ANALYSIS)
    return out


def tasks_payload(dsn: str, trace_document: str = "", trace_min_score: float = 0.0, trace_limit: int = 8) -> dict:
    """The Tasks tab: the queue (if the database has one), runs, and what can be queued. The `trace_` arguments
    are the view of the suggested traces the page is looking at (a baseline can hold more than a page can)."""
    out = {"runs": crew_runs.list_runs(), "choices": crew_runs.choices(), "tasks": [], "queue": None, "traces": None}
    try:
        from esamkit import trace_work
        out["traces"] = trace_work.overview(settings, document=trace_document, min_score=trace_min_score,
                                            limit=max(1, min(int(trace_limit), 200)))
        out["choices"] = {**out["choices"], "requirement_documents": _requirement_documents()}
    except Exception as e:  # a decisions file that can't be read: the rest of the tab still shows
        out["traces"] = {"error": f"{type(e).__name__}: {e}", "suggestions": [], "decisions": [], "open": 0, "made_at": None, "undone": 0}
    try:
        from esamkit.tasks import TaskQueue
        out["tasks"] = TaskQueue(dsn).list(limit=50)
        from esamkit import task_output
        for t in out["tasks"]:                      # what a task said while it ran: how much, and the latest line
            if t["kind"] in ("traces", "autolink") and t["status"] != "queued":
                t["output"] = task_output.summary(t["id"])
        out["queue"] = "ok"
    except Exception as e:  # no database: runs still show
        out["queue"] = f"{type(e).__name__}: {e}"
    return out


def _requirement_documents() -> list[str]:
    """The baseline's documents that state requirements below the top level: the ones a `traces` task can be kept to."""
    from esamkit.baseline import load_baseline
    from esamkit.traceability import classification_rules, level_above, level_of_document
    rules = classification_rules()
    return sorted(a["id"] for a in load_baseline(settings.baseline_yaml).artifacts
                  if level_above(level_of_document(a.get("type"), rules), rules))


def render_page(data: dict | None = None, source: str = "live") -> str:
    """The page fragment. With `data`, it's baked in and the page never calls
    the API (a snapshot); without it, the page fetches /api/cockpit."""
    page = PAGE.read_text()
    if data is None:
        return page
    payload = json.dumps({**data, "source": source}, default=str)
    # "</" inside a <script> block would end it early; JSON allows "<\/".
    payload = payload.replace("</", "<\\/")
    assert page.count(_DATA_SLOT) == 1, "index.html must contain the data slot exactly once"
    return page.replace(_DATA_SLOT, f'<script id="esam-data" type="application/json">{payload}</script>')


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return _SHELL.format(page=render_page())


@app.get("/api/health")
def health(graph: GraphStore = Depends(get_graph)) -> dict:
    try:
        snap = graph.snapshot()
    except Exception as e:  # report, don't crash: this is what ops will poll
        raise HTTPException(status_code=503, detail=f"graph store unreachable: {e}") from e
    return {"status": "ok", "vertices": len(snap["vertices"]), "edges": len(snap["edges"])}


@app.get("/api/health-report")
def health_report_api(graph: GraphStore = Depends(get_graph), runs_dsn: str = Depends(get_runs_dsn)) -> dict:
    return health_of(graph, runs_dsn)


@app.get("/api/ontology")
def ontology() -> dict:
    return ontology_payload()


@app.get("/api/version")
def version(graph: GraphStore = Depends(get_graph), runs_dsn: str = Depends(get_runs_dsn)) -> dict:
    """Has anything the page shows changed? Asked by the page every few seconds (cockpit/version.py)."""
    from .version import version_of
    return version_of(graph, runs_dsn)


# The payload, kept until what it shows changes. Building it takes about a second at 13,000 entries and three
# at 38,000 (the health report and the graph snapshot, mostly), and every open page asks for it again after a
# change: one build serves them all. The key is /api/version's `data` fingerprint (the graph, the baseline, the
# ontology, the documents, the chunks) and the request. The runs and the Tasks tab's part are built every time:
# they are quick, and a running task changes them without changing any fingerprint.
_PAYLOAD: dict = {"key": None, "data": None, "attention": None}
_PAYLOAD_LOCK = threading.Lock()


def payload_key(graph: GraphStore, runs_dsn: str, doc_types: list[str]) -> tuple:
    from .version import version_of
    return (id(graph), runs_dsn, tuple(doc_types), version_of(graph, runs_dsn)["data"])


def _baseline_part(graph: GraphStore, runs_dsn: str, doc_types: list[str]) -> tuple[dict, dict]:
    """The payload's baseline part and its attention rows, built once per change (see _PAYLOAD)."""
    key = payload_key(graph, runs_dsn, doc_types)
    with _PAYLOAD_LOCK:                     # two pages asking at once after a change: one build
        if _PAYLOAD["key"] != key:
            _PAYLOAD["key"] = None
            data = collect(graph, doc_types, [], runs_dsn, tasks=False)
            _PAYLOAD.update(data=data, attention=attention.from_data(data), key=key)
        return _PAYLOAD["data"], _PAYLOAD["attention"]


def _attention(base: dict, tasks: dict) -> list[dict]:
    rows = attention.from_work(tasks, attention.latest_analysis(analysis_admin.ANALYSIS), base["counts"])
    return attention.ordered(base["rows"] + rows)


@app.get("/api/cockpit")
def cockpit(types: str = Query("", description="comma-separated document types; default: every type a rule can require"),
            graph: GraphStore = Depends(get_graph), runs_dsn: str = Depends(get_runs_dsn)) -> dict:
    current_ontology()
    doc_types = [t.strip().lower() for t in types.split(",") if t.strip()] or list(DOC_TYPES)
    data, base = _baseline_part(graph, runs_dsn, doc_types)
    tasks = tasks_payload(runs_dsn)
    return {**data, "runs": last_runs(runs_dsn), "tasks": tasks, "attention": _attention(base, tasks)}


@app.get("/api/attention")
def attention_api(graph: GraphStore = Depends(get_graph), runs_dsn: str = Depends(get_runs_dsn)) -> list[dict]:
    """The Needs attention rows alone: the page asks when a task or run changed but the baseline did not."""
    current_ontology()
    _, base = _baseline_part(graph, runs_dsn, list(DOC_TYPES))
    return _attention(base, tasks_payload(runs_dsn))


# ── Tasks tab ────────────────────────────────────────────────────────────────
# This build listens on 127.0.0.1 only. Before others can reach it, these
# endpoints need sign-on: an approval records the name the SE types, unchecked.

def _queue(dsn: str):
    from esamkit.tasks import TaskQueue
    try:
        return TaskQueue(dsn)
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"the task list needs the database: {e}") from e


@app.get("/api/tasks")
def tasks_api(trace_document: str = Query(""), trace_min_score: float = Query(0.0), trace_limit: int = Query(8),
              runs_dsn: str = Depends(get_runs_dsn)) -> dict:
    return tasks_payload(runs_dsn, trace_document, trace_min_score, trace_limit)


@app.post("/api/tasks")
def add_task(kind: str = Body(...), arg: str = Body(""), by: str = Body(...), note: str = Body(""),
             against_recommendation: bool = Body(False), priority: int = Body(0),
             level: str = Body("standard"), preview: bool = Body(False),
             runs_dsn: str = Depends(get_runs_dsn)) -> dict:
    by, arg = by.strip(), arg.strip()
    if not by:
        raise HTTPException(422, "say who is adding the task")
    if kind in ("review", "author"):
        allowed = crew_runs.choices()["documents" if kind == "review" else "briefs"]
        if arg not in allowed:
            raise HTTPException(422, f"{arg!r} is not one of the files the Cockpit offers for {kind}")
        payload = {"file": arg, "set": []} if kind == "review" else {"brief": arg}
    elif kind == "ask":
        if not arg:
            raise HTTPException(422, "type the question")
        payload = {"question": arg}
    elif kind == "env":
        payload = {}
    elif kind == "traces":          # suggest parents for requirements that have none; `arg` keeps it to one document
        if arg and arg not in _requirement_documents():
            raise HTTPException(422, f"{arg!r} is not a document of the baseline that states requirements with a parent level")
        payload = {"only": arg, "k": 3, "min_score": 0.3}
    elif kind == "autolink":        # link the clear cases as one batch; `level` says how sure; `preview` links nothing
        from esamkit import trace_work
        if arg and arg not in _requirement_documents():
            raise HTTPException(422, f"{arg!r} is not a document of the baseline that states requirements with a parent level")
        if level not in trace_work.RULES:
            raise HTTPException(422, f"the strictness is one of {', '.join(trace_work.RULES)}")
        payload = {"only": arg, "level": level, "preview": preview}
    elif kind == "approve":
        if not crew_runs.valid_run_id(arg):
            raise HTTPException(404, f"no run {arg!r}")
        state = crew_runs.read_state(crew_runs.RUNS / arg)
        if not crew_runs.awaits_decision(crew_runs.RUNS / arg, state):
            raise HTTPException(409, f"{arg} is {state.get('state')}, not awaiting approval")
        if state.get("recommendation") != "INGEST" and not (against_recommendation and note.strip()):
            raise HTTPException(409, f"the SE Reviewer recommended {state.get('recommendation')!r}: approving anyway "
                                     "needs 'against the recommendation' and a note saying why")
        payload = {"run": arg, "note": note.strip(), "against_recommendation": against_recommendation}
    else:
        raise HTTPException(422, f"unknown task kind {kind!r}")
    tid = _queue(runs_dsn).add(kind, payload, created_by=by, priority=priority)
    return {"id": tid, "kind": kind, "payload": payload}


@app.post("/api/traces/decide")
def decide_trace(requirement: str = Body(...), parent: str = Body(...), decision: str = Body(...), by: str = Body(...),
                 note: str = Body(""), graph: GraphStore = Depends(get_graph)) -> dict:
    """An SE confirms or rejects a suggested trace. A confirmed one becomes a TRACES_TO link at once (the
    traceability of the requirement's document is rebuilt); a rejected one is not suggested again."""
    from esamkit import trace_work
    try:
        return trace_work.decide(graph, settings, requirement.strip(), parent.strip(), decision, by, note)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@app.post("/api/traces/decide-many")
def decide_traces(decision: str = Body(...), by: str = Body(...), note: str = Body(""), document: str = Body(""),
                  min_score: float = Body(0.0), pairs: list | None = Body(None), graph: GraphStore = Depends(get_graph)) -> dict:
    """Decide many suggestions at once. With `pairs`: those (every candidate of one requirement, "none of
    these"). Without: the best undecided candidate of every open suggestion of `document` scoring `min_score`
    or more, as one batch that can be taken back whole."""
    from esamkit import trace_work
    try:
        return trace_work.decide_many(graph, settings, decision, by, note, document=document.strip(), min_score=min_score, pairs=pairs)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@app.post("/api/traces/undo-batch")
def undo_trace_batch(batch: str = Body(...), by: str = Body(...), graph: GraphStore = Depends(get_graph)) -> dict:
    """Take a whole automatic batch back: every link of it that still stands leaves the graph."""
    from esamkit import trace_work
    if not by.strip():
        raise HTTPException(422, "say who takes the batch back")
    try:
        return trace_work.undo_batch(graph, settings, batch.strip(), by)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@app.post("/api/traces/undo")
def undo_trace(requirement: str = Body(...), parent: str = Body(...), by: str = Body(...),
               graph: GraphStore = Depends(get_graph)) -> dict:
    """Take a decision back: a confirmed trace leaves the graph, a rejected pair can be suggested again."""
    from esamkit import trace_work
    if not by.strip():
        raise HTTPException(422, "say who takes the decision back")
    try:
        return trace_work.undo(graph, settings, requirement.strip(), parent.strip(), by)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@app.post("/api/tasks/{task_id}/cancel")
def cancel_task(task_id: int, runs_dsn: str = Depends(get_runs_dsn)) -> dict:
    if not _queue(runs_dsn).cancel(task_id):
        raise HTTPException(409, f"task {task_id} is not queued (only a queued task can be cancelled)")
    return {"id": task_id, "status": "cancelled"}


@app.post("/api/tasks/clear")
def clear_tasks(older_than_days: float | None = Body(None), reset_numbers: bool = Body(False),
                runs_dsn: str = Depends(get_runs_dsn)) -> dict:
    """Remove finished tasks (done, failed, cancelled). Queued and running tasks and the run folders stay.
    With `reset_numbers`, task numbers start again (the next task is 1 when none is left)."""
    if older_than_days is not None and older_than_days < 0:
        raise HTTPException(422, "older_than_days cannot be negative")
    q = _queue(runs_dsn)
    out = {"removed": q.clear(older_than_days=older_than_days)}
    if reset_numbers:
        out["numbers"] = q.reset_numbers()
    from esamkit.tasks import forget_output
    forget_output(q)
    return out


@app.get("/api/tasks/{task_id}/output")
def task_output_api(task_id: int, after: int = Query(0)) -> dict:
    """What the task has said so far, from line `after` on: each stage and each link of a traces or autolink
    task, written by the worker as it goes. Ask again with the returned `after` to follow a running task."""
    from esamkit import task_output
    return task_output.read(task_id, after=max(0, after))


@app.post("/api/runs/{run_id}/reject")
def reject_run(run_id: str, by: str = Body(...), note: str = Body(...)) -> dict:
    try:
        state = crew_runs.reject(run_id, by, note)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    return {"run_id": run_id, "state": state["state"], "approval": state["approval"]}


def _served(base: Path, *parts: str) -> Path:
    """A file under `base`, by plain names only (no '..', no hidden files)."""
    if any(not p or p.startswith(".") or "/" in p or "\\" in p for p in parts):
        raise HTTPException(404, "not found")
    f = base.joinpath(*parts).resolve()
    if not f.is_relative_to(base.resolve()) or not f.is_file() or f.suffix not in crew_runs.SHOWN:
        raise HTTPException(404, "not found")
    return f


@app.get("/runs/{run_id}/{name}")
def run_file(run_id: str, name: str):
    f = _served(crew_runs.RUNS, run_id, name)
    return FileResponse(f, media_type="text/html") if f.suffix == ".html" else PlainTextResponse(f.read_text(errors="replace"))


@app.get("/drafts/{folder}/{name}")
def draft_file(folder: str, name: str):
    f = _served(crew_runs.DRAFTS, folder, name)
    return PlainTextResponse(f.read_text(errors="replace"))
