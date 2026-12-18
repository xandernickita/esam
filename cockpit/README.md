# ESAM SE Cockpit (learning build)

The web front end Systems Engineers use. It follows the SE Cockpit sketched in
`ESAM_Phase0_Execution_Guide.md` (Step 12), but is built on `esamkit` (the tested
graph and vector stores) rather than its own SQL, and is grown one tab at a time.

| Tab | Shows | Status |
|---|---|---|
| **Dashboard** | Node/link counts; document coverage per subsystem (every document of a type is listed, with its part and any missing parts for a multi-part document), using the **ontology's rules** for what each subsystem must have (missing documents on safety-critical subsystems in red; "not required" where no rule applies); **system-level documents**: those attached to a variant or to one system (an SSDD; which types may is the ontology's `attaches_to`, shown on the Ontology tab), with what they are attached to and its WBS code; interfaces with confirmed/candidate status; **Checks**: the latest run of each automated check (lesson 06's missing-document test), with before/after answers | ✅ |
| **Graph** | The baseline three ways: **Tree** (collapsible outline), **Tree + interfaces** (left-to-right tree with the J1939 links drawn as arcs across it), **Network** (force-directed, draggable). Click any node for where it sits, its properties, what it contains, its interfaces and its document gaps. | ✅ |
| **Requirements** (Dashboard) | Five headline numbers, then the **flow-down table**: each SSDD, each system requirement it states, and beside it the software requirements (from the SRSs) that trace to it, with their subsystem and whether a test case verifies them. A system requirement with nothing tracing to it is marked, and software requirements that trace to nothing are boxed underneath, by SRS, with the likely reason ("Vehicle Electronics has no SSDD that states system requirements"). Below: per system, variant or subsystem how many requirements a test case verifies, and the untested list | ✅ |
| **Ontology** | The SE vocabulary file: its path (with a copy button), version, owner, whether the baseline passes it, and its document types, rules, classes, links, allowed values and placement. Warns when the file has changed since the Cockpit loaded it | ✅ |
| **Needs attention** (Dashboard, top) | What someone has to act on, most urgent first, each with a count, a few ids and a **Show** button that goes to it: the integrity check failing (blocks approval); runs waiting for a decision; tasks that failed; suggested traces to decide; required documents missing on safety-critical items; candidate interfaces; and, from the latest whole-baseline `esam analyze`, the gaps to write and the draft briefs (marked out of date when the baseline's requirement or test counts have changed since). A row with nothing in it is left out. The rows are decided by the server (`cockpit/attention.py`) | ✅ |
| **Health report** (Dashboard) | The six checks in SE manual §5.2: required documents (rules), interfaces, awaiting review, traceability, integrity (blocks approval), roll-up up the tree | ✅ |
| Query | Natural-language questions via the lesson 05 hybrid | planned |
| Baseline | Diff Matrix, Approve and Lock | planned |

## Run it

```bash
cd /home/dev/Documents/kirahi/aidev/esam
source .venv/bin/activate
docker compose up -d --wait                  # the database
python -m crew.main cockpit --worker         # prints the address; Ctrl+C stops it and the worker
```

It takes the first free port from 8765 (8080 is often taken on work machines; `--port N` chooses one) and, with
`--worker`, runs a worker alongside so tasks queued here are done. The page alone, as before:
`uvicorn cockpit.app:app --port 8765`.

The graph must be loaded first (`python lessons/04_graph/load_graph.py`). It already is if you've done lesson 04.

## Suggested traces

A requirement that no document joins to a parent can be given one here. Under **Add a task**, "Suggest traces for
requirements with no parent" queues the job for a worker (every document, or the requirements of one). When it
is done the **Suggested traces** panel shows each such requirement with its likeliest parents: the wording score,
the numbers and terms both state, and whether both sit on the same subsystem. **Confirm** makes the link (it is
in the graph, and in the Graph tab, at once); **Reject** keeps the pair from being suggested again; a note is
optional. **Undo**, on the card or in the list of every decision, takes either back. The score only ranks the
candidates of one requirement: when none fits, the parent may not be written yet, and the right decision is to
reject.

For a large backlog, "Preview automatic linking" and "Link requirements automatically" (also under **Add a
task**, with how sure a link has to be) link the clear cases as one batch without asking. The panel shows the
last preview, with how often the rule picked the stated parent on this baseline, and every batch with an
**Undo batch** button; each automatic link is also in the list of decisions, marked as automatic, with its own
**Undo**. Automatic links count as traces at once and the Graph tab marks them "linked automatically".
`POST /api/traces/undo-batch` is the endpoint. `POST /api/traces/decide` and `/api/traces/undo` are the endpoints; `crew.main traces` does the same
from the command line.

**What a task is doing.** A "Suggest traces" or "Link requirements automatically" task says each stage and each
link while the worker runs it, the same lines `crew.main traces` prints. In the task list the row shows the
latest line while it runs, and **show output** opens all of it; an open output follows the task by itself and is
kept after the task has finished. The worker writes it to `work/tasks/<task>.log` (and to its own terminal);
`GET /api/tasks/{id}/output?after=N` is the endpoint. Clearing the task list removes the output of the tasks
it removes.

A confirmation is checked: after the document's traces are rebuilt, the link has to be in the graph. If it is
not (the document is not in the baseline, its file is missing, or it no longer states the requirement) the
confirmation is not kept, the card comes back and says why. The same check runs on every link of a batch and
of an automatic run; the ones that could not be linked stay to decide and are counted in the result.

A card closes the moment you decide it: on **Confirm**, on **None of these** (rejects every candidate left), or when
its last candidate is rejected. The server records the decision afterwards; if that fails the card comes back
and says why. A rejected candidate leaves its card; it is in the list of every decision, where it can be undone.
The lists ("Decided in these suggestions", "Every decision") stay open or closed as you left them.

**Many requirements.** The panel never holds all of them: it shows a page of the suggestions still to decide,
the surest first, with the counts. Above the cards, choose a **Document** and a least **Score** to look at one
part; **Show more** brings the next cards. **Confirm the best suggestion of all N** confirms, for every
requirement the filter matches, its best candidate still to decide. It asks for a second click, records them
under your name as one batch (`bulk-...`), and the batch is listed under **Batches** with **Undo batch**.
These are your decisions, not automatic links. `GET /api/tasks?trace_document=&trace_min_score=&trace_limit=`
and `POST /api/traces/decide-many` are the endpoints.

## Decisions and their reasons

Every decision on a run is listed with who made it, when, and the reason they gave, in full:

- **Recent runs** shows it under the run's state: "Approved against the recommendation by T. Witt · …" or
  "Rejected by …", then `Reason: "…"`. A decision made without a note says "No reason was given."
- **The task list** shows the reason on an approval's row, and whether it goes against the recommendation.
- **A decision card** whose approval is queued or running shows the reason too, and a run that is waiting
  again (its ingest was refused and undone) shows the earlier decision.

A rejection always needs a reason, and so does an approval against the reviewer's recommendation; a plain
approval may have one. A run can be decided more than once; each decision is kept (`decisions` in the run's
`state.json`), and the list shows them in order. `crew.main approve --note` and `reject --note` record the
same thing.

## It follows changes by itself

The live page does not need reloading. Every few seconds it asks `GET /api/version`, which answers with two
short fingerprints (`cockpit/version.py`):

- **`data`**: the graph, the baseline file, the ontology file, the documents folder and the stored chunks. When
  it changes (an approved ingest, an undo, `graph reload`, a `baseline` or `ontology` command, a hand edit
  followed by a reload) the page fetches everything again and draws it in place. The tab, the view, the
  selection, folded branches and scroll positions are kept.
- **`work`**: the task list and the run folders. When only this changes, the Tasks tab and its count of waiting
  decisions are refreshed.

A change is acted on once the fingerprint has stopped moving, because a graph reload empties the graph before it
fills it; so a change shows after 4 to 10 seconds. The page does not draw again while you are typing in the finder,
and does not ask while its browser tab is hidden. A decision note you are writing is kept when the Tasks tab is
drawn again, cursor included. Once you approve, the run's card says the approval is waiting for a worker (or
being ingested), without the form, and goes when the run is done; the graph and the dashboard then show the
document. If the server or the database goes
away, the pill at the top says "Not connected", what was loaded stays on the page, and it catches up when they
are back. The server also reads the ontology file again when it changes, so an ontology edit needs no restart.
**Refresh** still fetches at once. A snapshot does not update.

## Hand someone a snapshot

```bash
python -m cockpit.export_snapshot            # -> var/cockpit/ESAM_Cockpit_snapshot.html
```

This writes one HTML file with the current graph baked in. It opens in any browser with no server, database
or network, and it does not update: re-export after each ingest.

## API

| Route | Returns |
|---|---|
| `GET /` | The page |
| `GET /api/health-report` | The six-check health report (also `python -m esamkit.health`) |
| `GET /api/ontology` | The ontology as loaded, its file path, and the baseline checked against it |
| `GET /api/health` | `{"status": "ok", "vertices": n, "edges": m}`, or 503 if the database is unreachable |
| `GET /api/cockpit?types=icd,sdd,srs,std` | Everything the page draws: the whole graph by entity id, which subsystems lack each document type, and the latest run of each check (`esam_runs` table), and the Needs attention rows. Sent compressed; the baseline's part is built once per change |
| `GET /api/attention` | The Needs attention rows alone (the page asks when a task or run changed and the baseline did not) |

## Air-gap notes

The page (`static/index.html`) loads nothing from the internet: no CDN, no web fonts, all script inline.
New dependencies: `fastapi` and `uvicorn` (pure Python wheels, a few MB); add them to the air-gap bundle.

## Differences from the Phase 0 guide's sketch (on purpose)

1. **No SQL written by the LLM is executed.** The guide's `/api/query` runs whatever SQL GPT returns. The Query
   tab, when built, will have the model choose among the fixed, tested `GraphStore` / `VectorStore` calls instead.
2. **The tree is rebuilt correctly.** The guide's tree query returns each node as its own parent
   (`e.from_id AS parent_id` where `from_id` is the child).
3. **Approve will require authentication** and won't `git push` straight from a web request.
4. **One code path for queries:** the Cockpit calls `esamkit`, so the lessons, the tests and the Cockpit run the same SQL.

## Tasks tab

The crew's task list (`esam_tasks`), reviews waiting for an SE's decision (approve queues the ingest under the SE's
name; reject records the note), recent runs with links to their terminal logs, reports and evidence packs, and a form
to queue a question, a document review, an SRS draft or an environment check. A worker does the work:
`python -m crew.main worker`. Details: `crew/README.md`, step 4. Local only (127.0.0.1) until the pilot's sign-on
protects these endpoints.

**Large baselines.** The page stays quick and readable when documents state thousands of requirements or
test cases (a 10,000-vertex graph opens in under a second, with about 2,000 page elements):

- *Graph.* A document with more than 12 requirements or test cases is drawn as its document plus one stack
  ("+ 4,988 more software requirements"). Select a requirement or a test case and it is drawn with what it is
  linked to: the system requirement it traces to, the software requirements that trace to it, its test
  cases. Click a stack to open it: the next 24 entries are drawn (and the document is selected, so the panel lists them
  all); click what is left of the stack for the next 24. **Fold them into a stack** in the panel puts them back. A document of up to 400 entries can be drawn in full
  from its panel ("Draw all 137").
- *Find.* The box beside the view switch finds any node, folded or not, by id or by words in its text, and
  jumps to it.
- *Lists.* Every long list (a document's contents, requirements derived from one, untested requirements,
  software requirements with no system requirement) shows 25 at a time, with "Show 25 more" and a filter box.
- *Health report.* A check with more than 30 findings shows them by kind, with a count ("500 × system
  requirement: no test case verifies it"); open a kind to page through its findings.
- *Flow-down.* With more than 60 system requirements, each SSDD is one row saying how many it states and how
  many have no software requirement tracing to them; **Show** opens it 25 at a time, and a checkbox keeps only the
  ones with nothing tracing to them.

**Clear history…** under the task list removes every finished task (done, failed, cancelled) after a second
click; queued and running tasks and the run folders stay.

A run that was approved shows its two results apart: **ingestion** (is the document in) and **health
verification** (does the integrity check pass with it in). The state reads *ingested · health passed*,
*ingested · health blocked* or *ingestion failed*.

**Requirements on the Graph tab.** System requirements hang under their SSDD and software requirements under
their SRS. In *Tree + interfaces* a brown curve joins each software requirement to the system requirement it
traces to; click a requirement and its links and the requirements at their other end stand out. In *Tree*
each requirement row says `← SYS-SSDD-…` (what it traces to), `→ N software requirements`, or that it has
none. The details panel lists "Traces to system requirement" / "Software requirements that trace to it", and
for a document the system requirements it states with how many trace to each. The Ontology tab has a
*Requirement levels* section: which document states which level, the id form, and how the two are joined.
