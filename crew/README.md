# ESAM crew (CrewAI)

Runs ESAM work without an interactive AI assistant session: an environment check, then pipelines of three agents
(Triage → Researcher/Author → SE Reviewer) that use **only** tested `esamkit` functions as tools.
Same 5-file structure as the RTOS crew (`aidev/crew/`): `main.py`, `crew.py`, `custom_tools.py`,
`config/agents.yaml`, `config/tasks.yaml`.

```bash
pip install -r requirements-crew.txt          # once; CrewAI 1.15.x (see the file for why not 1.10.1)
python -m esamkit.environment                 # step 0 probes only (no agent, no tokens)
python -m crew.main env                       # step 0 with the Environment Engineer agent
python -m esamkit.usage                       # tokens per model, calls per tool, last 7 days

python -m crew.main review path/to/STD-BRK-001.md   # Pipeline A: A1 + A2, then STOP for the SE
python -m crew.main review path/to/SRS-PWR-001.doc  # Word (.docx, .doc) works the same way
python -m crew.main review topology.png --set id=ICD-BRK-003 --set name="Brake bus topology" \
                           --set revision=A --set attached_to=SUB-BRK-ECU     # a picture diagram
python -m crew.main inbox                           # the same for every document in work/inbox/
python -m crew.main runs                            # runs and their state
python -m crew.main approve <run>                   # the SE's decision: A3 ingest + A4 verify
python -m crew.main reject <run> --note "why"
python -m crew.main undo <run>                      # reverse an ingest exactly
python -m crew.main ask "Which brake requirements have no test?"

python -m esamkit.standards                         # the standards library
python -m esamkit.standards show "MIL-STD-882E 4.4.2"
python -m crew.main author data/briefs/SRS-ENG-001.yaml   # Pipeline B → work/drafts/

python -m crew.main graph status                    # is the graph in step with the baseline?
python -m crew.main graph reload                    # rebuild the graph from the baseline and its documents
python -m crew.main graph reset --yes               # empty the graph

python -m crew.main baseline show                   # the vehicle tree: ids, names, WBS codes, documents
python -m crew.main baseline add system "Fire Control"      # add to the baseline without editing YAML

python -m crew.main ontology show                   # value sets, classes, document types, rules
python -m crew.main ontology add attribute Subsystem supplier      # change the ontology without editing YAML

python -m crew.main ingest status                   # is the search store in step with the baseline's documents?
python -m crew.main ingest reload                   # read, chunk, embed and store every listed document again
python -m crew.main ingest reload --with-graph      # ... and rebuild the graph afterwards

python -m crew.main tasks add review work/inbox/STD-BRK-001.md     # queue work in PostgreSQL
python -m crew.main tasks list
python -m crew.main worker [--once | --drain]                     # process the list
```

| Step | Status |
|---|---|
| 0. Environment: profiles, probes, capabilities, usage ledger, Environment Engineer | ✅ |
| 1. Pipeline A (ontology → document review → **stop for SE approval** → ingest → verify), interactive + inbox modes | ✅ |
| 2. Standards library (MIL-STD-882E) + Pipeline B (SRS authoring, verified, certification evidence pack) | ✅ |
| 3. Task list in the database + worker | ✅ |
| 4. Cockpit Tasks tab | ✅ |

## Step 0: environments

A profile in `config/environments/<name>.yaml` declares what a place offers; `ESAM_ENV=<name>` or `--env`
selects it. Shipped: `local` (this laptop), `pilot-il5` (gateway GPT-5.1 + Nemotron, VM-1 PostgreSQL,
air-gapped; template), `full-janusgraph` (template).

| Probe | Checks | Never does |
|---|---|---|
| host | CPU (warns without AVX2: the local-embedding SIGILL), cores, RAM, Python | |
| files | baseline, ontology, documents; baseline vs ontology | |
| database | connect, PostgreSQL + pgvector versions, latency; DSN shown masked | print the password |
| vector | chunks per collection; the collection's embedding model matches the profile's | load the model |
| graph | PostgreSQL CTE tables and counts; JanusGraph reachability (reported *not implemented in this build*) | |
| embeddings | local: model staged on disk, size, dimension. Endpoint: one real embedding call, dimension | load the local model; contact a public host from an air-gapped profile |
| llm.\<role\> | key variable set; endpoint lists the model; the same for each fallback (warns when only a fallback is usable) | spend tokens; contact a public host from an air-gapped profile |
| crewai | installed version; telemetry and memory off | |

**Capabilities**: each crew tool lists the services it needs (`TOOL_NEEDS` in `esamkit/environment.py`);
a tool is handed to agents only if all of them are OK. **Secrets**: profiles name environment variables,
never values. **Telemetry**: CrewAI/OpenTelemetry telemetry is switched off; crew memory is off (it needs
an embeddings API the pilot doesn't have).

**Usage ledger** (`esamkit/usage.py`): one row per LLM call (model, agent, tokens), tool call (duration,
success) and run, in PostgreSQL `esam_usage` or `work/usage/usage.jsonl` when there is no database. Cost is
shown only if a profile has `llm.pricing` with your own rates.

Run folders: `work/runs/<timestamp>_<name>/` (gitignored).

### Model endpoints: fallbacks and the Responses API

A role in the profile has one primary endpoint and, optionally, fallbacks:

```yaml
llm:
  roles:
    reasoning:
      model: gpt-5.1
      model_env: ESAM_REASONING_MODEL          # when this variable is set in .env it replaces the line above
      base_url_env: ESAM_REASONING_BASE_URL
      api_key_env: ESAM_REASONING_API_KEY
      api: chat                                # chat | responses | auto (chat, then responses on the same endpoint)
      api_env: ESAM_REASONING_API
      fallbacks_env: ESAM_REASONING_FALLBACK   # numbered variables in .env, see below
    coding:                                    # its own endpoint: nothing is shared with reasoning
      model: nemotron-4-15b
      model_env: ESAM_CODING_MODEL
      base_url_env: ESAM_CODING_BASE_URL
      api_key_env: ESAM_CODING_API_KEY
      api_env: ESAM_CODING_API
      fallbacks_env: ESAM_CODING_FALLBACK
```

**The environment file and the profiles.** Any profile key may have a sibling `<key>_env` naming a variable;
when that variable is set (in `esam/.env` or the environment) it is used, otherwise the value written in the
profile. The shipped profiles name exactly the variables in `.env.example`, so `.env` is the one place to set
URLs, models and keys, and `python -m crew.main env` shows what is in effect:

| Role | Variables | Notes |
|---|---|---|
| `reasoning` (all the crew's agents, lessons 05/06) | `ESAM_REASONING_BASE_URL`, `_API_KEY`, `_MODEL`, `_API`, `ESAM_REASONING_FALLBACK_<n>_BASE_URL` / `_API_KEY` / `_MODEL` / `_API` | `ESAM_CHAT_*` is the older name and is still read |
| `coding` (the model approved for writing code) | `ESAM_CODING_BASE_URL`, `_API_KEY`, `_MODEL`, `_API`, `ESAM_CODING_FALLBACK_<n>_…` | Separate from reasoning: no URL or key is shared. Off when it has no model. `crew.crew.coding_llm(profile)` returns its model; no agent of this crew writes code yet |
| `vision` (describes picture diagrams) | `ESAM_VISION_MODEL`, `_BASE_URL`, `_API_KEY`, `_API`, `ESAM_VISION_FALLBACK_<n>_…` | Off until `ESAM_VISION_MODEL` is set. What it leaves unset comes from reasoning |

A fallback states only what differs from the role's primary endpoint (`ESAM_REASONING_FALLBACK_1_API=responses`
is the same endpoint over the Responses API). `ESAM_GATEWAY_URL` / `ESAM_GATEWAY_KEY`, which used to serve both
roles, are still read for whichever of the two has no URL or key of its own. Also set from `.env`:
`ESAM_COLLECTION`, `ESAM_DIAGRAMS`, `ESAM_EMBED_MODEL`, `ESAM_EMBED_BASE_URL`, `ESAM_EMBED_API_KEY`,
`ESAM_EMBED_MODEL_DIR`, `ESAM_PG_DSN`, `ESAM_GREMLIN_URL`. A profile may still list `fallbacks:` itself.

With one route the crew uses a plain CrewAI `LLM` (`api: responses` selects CrewAI's Responses API support).
With several it uses `FailoverLLM` (`crew/llm.py`): a call that fails because the endpoint is unreachable, does
not offer that API or model (404/405), is overloaded (408/429/5xx) or rejects the key is made again on the next
route, and the failed route is skipped for `ESAM_LLM_FAILOVER_COOLDOWN` seconds (300). Errors that would repeat
anywhere (context too long, content filter) are raised unchanged. Which routes served a run is printed at the
end of it. A fallback whose URL or key variable is unset is left out and reported by `python -m crew.main env`.
With no fallback variable set a role has one route and nothing changes.

## The graph: status, reload, reset

The graph is derived: its structure comes from the baseline, its requirements and test cases from the SRS and
STD documents the baseline lists. `crew/graph_admin.py` rebuilds or empties it without an agent, a model or
the lessons folder (it replaces `lessons/04_graph/load_graph.py --reset` for day-to-day use).

| Command | Does |
|---|---|
| `graph status` | Counts by kind, and whether the graph holds exactly what the baseline and documents say; lists what is missing or extra. Exit code 1 when out of step |
| `graph reload` | Reads and checks everything first (the baseline loads, passes the ontology check, documents are readable), then empties the graph and loads it. A baseline with errors is refused and the graph is left as it was; `--force` loads one that only fails the ontology check |
| `graph reset --yes` | Empties the graph and leaves it empty until the next `reload` |

Use `reload` after editing the baseline by hand, after a `git checkout`, after restoring a database, or when
health check 5 says "reload the graph". None of the three touches the baseline, the documents or the search
store. All take `--env <profile>`; `python -m crew.graph_admin …` is the same without the crew's other
dependencies.

## Suggested traces: suggest, confirm, reject, decisions

A document states a trace on a requirement's `Traces to:` line. When it doesn't, a software requirement is
joined to no system requirement. `traces suggest` lists those requirements with the system requirements they
most likely trace to, ranked by wording with the local embedding model (no chat model; nothing leaves the
machine), and the evidence for each: numbers with units both state, terms both use, a shared subsystem.

```bash
python -m crew.main traces suggest [--k 3] [--min-score 0.3] [--only SRS-BRK-001]
python -m crew.main traces confirm SW-SRS-DCL-022 SYS-SSDD-SUSP-042 [--note "..."]
python -m crew.main traces reject  SW-SRS-DCL-022 SYS-SSDD-SUSP-044 [--note "..."]
python -m crew.main traces decisions
```

A suggestion is never a link. `confirm` and `reject` write the SE's decision, with who and when, to
`data/traceability/decisions.yaml` (`ESAM_TRACE_DECISIONS`) and rebuild that document's traceability. A
confirmed trace is a `TRACES_TO` link marked `origin: se_decision`, kept through every `graph reload`; a rejected
pair is not suggested again. A trace must go one level up (software to system).

The score ranks the candidates of one requirement; it does not say a trace exists. On the synthetic documents,
with their stated traces hidden, the true parent was among the first three for 9 of 11 requirements (first for
4). A requirement whose parent is written nowhere still gets candidates, all wrong; a derived requirement
("shall not allocate memory dynamically") traces by a design decision that wording cannot find.

## Suggested test links: tests suggest, confirm, reject, decisions

An STD states what a test case verifies on its `Verifies:` line. When the line is missing, or cites an id no SRS
or SSDD defines, the test verifies nothing in the graph. `tests suggest` lists two things, ranked the same way as
traces (local embedding model, the test's title and pass criteria against the requirement's text):

- test cases linked to no requirement, with their likeliest requirements;
- untested requirements that a test case, already linked to something else, seems to check too.

Two kinds of evidence are exact and rank first: the test cites the requirement's `Original id:` (kept by
`restructure`), or the requirement's id without its level marker (`SRS-BRK-030` for `SW-SRS-BRK-030`). A test is
matched only with requirements of what its STD is attached to, what that is part of, and what is part of it.
Requirements verified only by analysis or inspection (`Verification: A` or `I`) need no test case.

```bash
python -m crew.main tests suggest [--k 3] [--only STD-BRK-001]
python -m crew.main tests confirm TC-BRK-021 SW-SRS-BRK-031 [--note "..."]    # the test case first
python -m crew.main tests reject  TC-BRK-021 SW-SRS-BRK-031 [--note "..."]
python -m crew.main tests decisions                                           # traces and test links
```

Decisions go in the same `decisions.yaml`, marked `link: verifies`. A confirmed one is a `VERIFIES` link marked
`origin: se_decision`, kept through every `graph reload`, and the requirement stops showing as untested in the
health report. On the synthetic STD with its `Verifies:` lines hidden, the right requirement was first for all 4
tests (scores 0.66-0.82). Requirements no test verifies scored at most 0.61 against the same tests, which is why an
untested requirement is offered a test only at 0.6 or more. Four tests are a small sample.

## Post-ingest analysis: analyze

After a document is ingested, `analyze` reports which links can be suggested and what is still unwritten. Every
approved ingest runs it for its document and writes `analysis/analysis.md` into the run folder. On its own:

```bash
python -m crew.main analyze                  # the whole graph
python -m crew.main analyze SRS-BRK-001      # what involves one document
```

It writes `work/analysis/<time>[_<document>]/analysis.md` (and `analysis.json`) with four sections:

1. **Suggested test links**: as `tests suggest`.
2. **Suggested traces**: as `traces suggest`, with a note on each requirement whose parent is probably not written.
3. **Gaps to write**: what no link can fix, because the other end does not exist yet:
   - requirements whose parent is probably not written (nothing a level above is allocated to their subsystem
     or anything it is part of: on the synthetic documents, the dashboard, whose system has no SSDD);
   - system requirements no software requirement sits under, where software is part of what they are
     allocated to (on the synthetic documents, `SYS-SSDD-SUSP-043`, the brake ECU's power-up self-test: no
     requirement in `SRS-BRK-001` covers it);
   - requirements that need a test and have none, not even a likely one;
   - test cases citing requirements that do not exist.
4. **Drafted briefs**: for each software subsystem (`os_class`) with no SRS, a Pipeline B brief in `briefs/` with
   the document id, its sources and the system requirements it must cover filled in. The safety assessment is
   left empty for the SE and the system safety engineer, and the brief is marked `status: draft`: `author`
   refuses it until the SE completes the assessment and removes that line.

It changes nothing. Links are decided with `tests` and `traces`; a gap is closed by writing the requirement or test,
in a new revision of the document (Pipeline A) or, for a missing SRS, from the brief (Pipeline B). No chat model is
used: nothing leaves the machine.

## The vehicle baseline: show, check, standard, add, set, remove, undo

`crew/baseline_admin.py` adds to `data/baseline/vehicle_decomposition.yaml` from simple inputs: a name, and
where it goes. No agent and no model; the work is in `esamkit/baseline_edit.py`.

```bash
python -m crew.main baseline show
python -m crew.main baseline standard
python -m crew.main baseline add system "Fire Control"
python -m crew.main baseline add subsystem "Turret Drive Controller (TDC)" --in SYS-FC --safety-critical yes --os rtos --alias "turret ECU"
python -m crew.main baseline add function "Turret slew control" --in SUB-TDC --description "Drives the turret to the commanded bearing."
python -m crew.main baseline add vehicle "SYNTH-MTV Medium Tactical Vehicle"
python -m crew.main baseline add variant "Ambulance" --in FAM-001
python -m crew.main baseline show SUB-TDC
python -m crew.main baseline set SUB-TDC --name "Turret Drive Unit" --set supplier=Acme
python -m crew.main baseline set SUB-TDC --in SYS-VETR
python -m crew.main baseline remove FN-TDC-TSC
python -m crew.main baseline undo
python -m crew.main baseline history
python -m crew.main baseline check
```

| You add | It goes in (`--in`) | Worked out when left out | Options |
|---|---|---|---|
| `vehicle` | nothing (the top) | id `V-002`, WBS `1.0`; its family `FAM-002` (`1.1`) and lead variant `VAR-002` (`1.1.1`) come with it | `--family-name`, `--variant-name`, `--bare` (the vehicle alone) |
| `family` | a vehicle | id `FAM-00n`; WBS `1.1` (Family of Vehicles), then `1.2` (Secondary Vehicle) | `--wbs` |
| `variant` | a family | id `VAR-00n`; WBS `1.1.1` and role `lead` for the first, `1.1.2`, `1.1.3` … and `derivative` after | `--role`, `--wbs` |
| `system` | a variant | id from the name (`SYS-FC`); the WBS number the standard gives that name, `universality: universal` | `--wbs`, `--universality` |
| `subsystem` | a system | id from the name (`SUB-TDC`; an acronym in brackets is used as it is) | `--safety-critical yes\|no` (**required**), `--alias` (repeatable), `--os`, `--safety-classification`, `--j1939-address` |
| `function` | a subsystem | id from the subsystem's code and the name (`FN-TDC-TSC`) | `--description`, `--safety-classification` |

For all of them: `--in` may be left out when only one entry could be meant (one variant, say), otherwise the
command lists the choices; `--id` gives the id yourself; `--set key=value` sets any other attribute the ontology
has for that kind of entry; `--dry-run` shows the lines and writes nothing; `--no-reload-graph` leaves the graph
as it is.

- **What is added is told which documents it needs.** After a system, subsystem, variant or vehicle is written, the
  command lists what the ontology's rules require of it and whether it is there: `SSDD  MISSING`, `has
  SSDD-SUSP-001`, or `covered by SSDD-LTV-001 (on V-001)` when what it is part of has one. Every system and
  every variant needs an SSDD; a subsystem needs what its attributes bring (software: SRS and SDD;
  safety-critical software: STD; an interface: ICD). `baseline show ID` says the same for any entry. The entry
  is not refused for lacking them: the health report (check 1, and the roll-up, where a system and the vehicle
  now count their own documents) and the Cockpit ("System-level documents") list them as missing until they
  are ingested with `python -m crew.main review <file>`. One function decides it for all of them:
  `esamkit.coverage.document_needs`.
- **The file stays yours.** The entry is written as text at the end of the list it belongs to, in the form an SE
  would type. No other line moves and every comment stays, so `git diff` shows exactly the addition.
- **Checked before it is written.** The result must be valid YAML, the entry must sit where it was meant to, the
  ontology check must find no new error (id form, duplicate id, WBS nesting, allowed values), the WBS code must
  follow the standard, and the baseline must load. Otherwise nothing is written and the reason is printed.
- **WBS codes follow MIL-STD-881F Appendix G** (the G.3 table, held in the ontology as `wbs_standard`;
  `python -m crew.main baseline standard` prints it):

  | Code | The standard's element | In the baseline |
  |---|---|---|
  | `1.0` | Ground Vehicle System | a vehicle: always `1.0` |
  | `1.1`, `1.2` | Family of Vehicles, Secondary Vehicle | a family. There is no third: `1.3`–`1.13` are the common elements (Systems Engineering, Program Management, Test, Training, Data …), which are not parts of the vehicle |
  | `1.1.1` | Lead Variant | the family's first variant, role `lead` |
  | `1.1.2` … | Variant 2…n | the other variants |
  | `1.1.n.1`–`.14` | Integration/Assembly/Test/Checkout, Hull/Frame/Body/Cab, System Survivability, Turret Assembly, Suspension/Steering, Vehicle Electronics, Power Package/Drive Train, Auxiliary Automotive, Fire Control, Armament, Automatic Ammunition Handling, Navigation and Remote Piloting Systems, Special Equipment, Communications | a system **of that name** (or a part of it: "Hull", "Drive Train", "Turret") |
  | `1.1.n.15` | Software Release 1…n | a system whose name says software release |
  | `1.1.n.16` … | Other Subsystems 1…n (Specify) | any system the table does not name: `16`, `17`, … |

  So `add system "Fire Control"` gets `1.1.1.9` and `add system "Recovery Crane"` gets `1.1.1.16`, with a note
  saying which rule applied. If the standard's number for a name is already taken, the command names the system
  that has it and suggests adding yours as a subsystem of it. `--wbs` is still accepted (a whole code or its last
  number) but a code that departs from the table is refused: a number from 1 to 14 under another name, a named
  element placed at 16 or above, a family at `1.3`, a lead variant that is not `.1`, a number used twice.
  Subsystems and functions have no WBS code of their own.
- **`baseline check`** reports the same departures in a baseline typed by hand, as warnings (the baseline still
  loads). A candidate system read from a diagram that has no code yet is passed over.
- **Where the standard gives no number**, ESAM does this, and says so when it applies: further "Other
  Subsystems" are numbered 16, 17, …; a second software release needs `--wbs` (the table writes "1…n"); a
  Secondary Vehicle (`1.2`) is given variants `1.2.1` … with the same element numbers, because the G.3 table
  does not break it down (it points to a note at G.4.3, which is not in `docs/reference/`). Equipment Kits
  (`1.1.3` in the table, after the variants) are not held in the baseline.
- **More than one vehicle.** The first vehicle stays under `vehicle:`; others are listed under `vehicles:`,
  written the same way. Each is a ground vehicle system of its own, so each WBS starts at `1.0` and the codes
  repeat from one vehicle to the next. Ids, not WBS codes, tell their entries apart.
- **`set ID …` changes an entry that is already there**, with the same checks as `add`:

  | Option | Does |
  |---|---|
  | `--name "…"` | renames it (a system at a standard WBS number can only take a name the standard gives that number) |
  | the attribute options of `add`, `--set key=value` | sets attributes; `--alias` replaces the list |
  | `--unset key` | takes an attribute off (a required one is refused) |
  | `--wbs CODE` | family, variant, system: a new code; the codes of what is under it follow |
  | `--id NEW-ID` | a new id; `from:` / `to:` in interfaces and `attached_to:` of documents follow. Documents that mention the old id in their text are not changed |
  | `--in PARENT` | moves it, with everything under it, to another parent of the right kind; a system keeps its number under the new variant's code |
  | on a document: `--name`, `--attached-to ID`, `--part "1 of 2"`, `--unset part` | only those fields of its line are rewritten |

  `show ID` prints one entry with its attributes, parent, children, documents and interfaces. A requirement or a
  test case is refused with the reason: it is read out of its document, so the document is what changes
  (`review` / `approve`), and the graph follows. Interfaces are still typed in the file.
- **`remove`** takes out an entry only when nothing is under it, no document is attached to it and no interface
  uses it. Documents leave through the intake pipeline's undo, not here.
- **`undo`** takes the last `add` or `remove` back, putting the file exactly as it was; run it again for the
  change before. `history` lists what can be undone. It is refused when the file was edited since (`--force`
  restores the earlier file anyway). `--dry-run` and `--no-reload-graph` work here too.
- **The graph follows every change.** After `add`, `set`, `remove` and `undo` on the baseline, and after every
  change to the ontology (`ontology add | set | remove | undo`), the graph is reloaded from the files, so the
  Cockpit, questions and reviews never work from an older baseline. A new subsystem shows at once in the
  coverage report with the documents it still needs. `--dry-run` and a refused change reload nothing.
  `--no-reload-graph` leaves the graph alone for one command, `ESAM_GRAPH_AUTO_RELOAD=0` for all (then
  `--reload-graph` or `python -m crew.main graph reload`). If the graph store can't be reached the change is
  still written and the command says the graph was not reloaded; if the reload is refused (the baseline fails
  the ontology check) the command says so and exits 1. The search store is not touched: it holds documents.
  A file edited by hand still needs `python -m crew.main graph reload`.

Interfaces and documents are not added here: interfaces are still typed into the YAML, documents arrive through
`review` / `approve`.

## Answering questions instead: `baseline edit`, `ontology edit`

```bash
python -m crew.main baseline edit      # add, change, remove, look, undo: from a menu
python -m crew.main ontology edit      # rules, document types, attributes, values, words: from a menu
```

`crew/interactive.py` asks one question at a time and builds the command for you. No agent, no model, no
extra packages (plain terminal input; colour when the terminal has it, off with `NO_COLOR=1`).

- **Only what is allowed is offered.** Parents, classes, value sets, document types and rules are numbered
  lists read from the files as they are now; a number or the id itself picks one. For a new entry, what the
  ontology requires of it is asked (a subsystem: is it safety-critical?), and its optional attributes are one
  list to pick from. An enum shows its values with their meanings.
- **Preview, then confirm.** The lines that would be written are shown first (the command's own `--dry-run`).
  Only `y` writes. A change the command refuses is refused here with the same reason, and no question follows.
- **Keys.** Enter skips an optional answer; `x` leaves the action and writes nothing; `q` at the menu, or
  Ctrl-D, ends the session.
- **The same commands underneath.** Every change runs `baseline add | set | remove | undo` or `ontology add |
  set | remove | undo`, so the checks, the undo history and the output are the same, and the equivalent command
  line is printed after each change. The menus cover what those commands cover; `--force`, `--wbs` on a new
  entry and `--no-reload-graph` remain command-line options. The graph is reloaded after each change made in a
  session, baseline or ontology.

## The ontology: show, check, add, set, remove, undo

`crew/ontology_admin.py` changes `data/ontology/esam_ontology.yaml` from the command line. No agent and no
model; the work is in `esamkit/ontology_edit.py`.

```bash
python -m crew.main ontology show                # all of it; or: show rules | documents | words | Subsystem | os_class
python -m crew.main ontology check               # the ontology's own consistency, and the baseline against it

python -m crew.main ontology add value os_class hypervisor "Separation kernel hosting several partitions"
python -m crew.main ontology add value supplier_tier tier1 "Delivers to the prime" --new-set
python -m crew.main ontology add attribute Subsystem supplier --description "Who builds it"
python -m crew.main ontology add attribute Subsystem tier --type enum --values supplier_tier
python -m crew.main ontology add document-type sss "System/Subsystem Specification" --attaches-to Vehicle System
python -m crew.main ontology add rule --when software has_interfaces --require icd --why "Interfaced software has an ICD."
python -m crew.main ontology add rule --applies-to System --require ssdd --why "Each system has a design description."
python -m crew.main ontology add word software bootloader
python -m crew.main ontology add answer icd "can bus" "baud rate"
python -m crew.main ontology add synonym icd "interface sheet"

python -m crew.main ontology set attribute Subsystem j1939_source_address --max 255
python -m crew.main ontology set attribute Subsystem os_class --required yes

python -m crew.main ontology remove value os_class hypervisor
python -m crew.main ontology remove attribute Subsystem supplier
python -m crew.main ontology remove document-type sss
python -m crew.main ontology remove rule 4
python -m crew.main ontology remove word software bootloader

python -m crew.main ontology undo
python -m crew.main ontology history
```

| What | `add` | `set` | `remove` |
|---|---|---|---|
| `value` | a value and its meaning in a value set; `--new-set` starts a set | | refused while it is the set's last value or the baseline uses it |
| `attribute` | on a class: `--type text\|integer\|boolean\|enum\|text_list`, `--values SET`, `--pattern`, `--min`, `--max`, `--required`, `--description` | the same options; only what you give changes, `--required yes\|no`, `--pattern ""` takes the pattern off | refused while baseline entries have it |
| `document-type` | code and name, `--standard`, `--answers`, `--synonyms`, `--attaches-to`; its code joins the form of a document id (`ICD\|SRS\|…`) | | refused while a document of the type is listed or a rule requires it |
| `rule` | `--when` (`software`, `has_interfaces`, `safety_critical`), `--require` (document types), `--why` | | by its number in `ontology show rules` |
| `word` | words that mark the subject of a "shall" as `software` or `system` | | |
| `answer`, `synonym` | words in a question that point to a document type; other names for it | | |

- **Rules cover subsystems, systems, variants and vehicles.** A rule is about subsystems unless `--applies-to System`
  (or `Vehicle`) says otherwise; `--when` may then be left out, meaning every system. The shipped rules require
  an SSDD of every system and every variant. A condition on a system or variant holds when it holds for a
  subsystem under it (`--applies-to System --when safety_critical`: systems with a safety-critical subsystem).
  A rule that could never be met is refused: one about a class documents cannot be attached to, or requiring
  a type that cannot be attached to that class (an ICD of every system, while ICDs attach to subsystems only).
- **The file stays yours.** Only the line or block concerned is added, rewritten or taken out; every other line
  and every comment stays, so `git diff` shows exactly the change.
- **Checked before it is written.** The result must be valid YAML, the change must be where it was meant to be,
  and the ontology's own check must find nothing new (an unknown value set, a rule for an unknown document type …).
- **The baseline is checked against the result.** A change that would make the baseline fail (an attribute made
  required that entries lack, a value removed that entries use) is refused with the entries named. `--force`
  writes it anyway and lists what now fails, for when the baseline is fixed next.
- **The version goes up one step** (`0.15` → `0.16`) with each change; `--keep-version` leaves it. `--dry-run`
  shows the change and writes nothing.
- **`undo`** takes the last change back (the version with it); run it again for the one before. `history` lists
  what can be undone. It is refused when the file was edited since, or when a baseline entry now uses what the
  change added; `--force` restores the earlier file anyway.
- **A new attribute is usable at once.** `baseline add subsystem "…" --set supplier=Acme` accepts it, the
  ontology check validates it, and for systems, subsystems and functions the graph loader copies it onto the
  vertex at the next `graph reload` (the loader now copies every attribute an entry has, not a fixed list).
- **A new document type** is recognised by the intake pipeline and the coverage report through the ontology; a
  rule makes it required. A type ESAM reads requirements or test cases out of (SRS, STD) needs code as well.
- **Not from here:** classes and relationships (ESAM's code knows the ones there are), the `wbs_standard` table,
  id forms other than the document id, the `placement` section. Edit those in the file, then `ontology check`.

## The search store: status, reload, reset

The search store (the embedded chunks) is derived too: every chunk comes from a document the baseline lists.
`crew/ingest_admin.py` re-ingests those documents or empties the store without an agent, a chat model or the
lessons folder (it replaces `lessons/03_vector_store/ingest.py` for day-to-day use). The embedding model is called.

| Command | Does |
|---|---|
| `ingest status` | Chunks stored per document against what a reload would store, chunks of documents the baseline no longer lists, and the embedding model the store was built with. Compares counts only, so reload after editing a document. Exit code 1 when out of step. No model is loaded |
| `ingest reload` | Reads and chunks every listed document first and asks the embedding model for one vector; only then replaces the documents one at a time (old chunks out, new chunks in), and removes chunks of documents the baseline no longer lists. A listed document whose file is missing stops it before anything changes; `--force` skips that document |
| `ingest reload --only ID …` | The same for the named documents; nothing else is touched |
| `ingest reload --fresh` | Empties the store first. Needed after changing the embedding model or its dimension, which the store otherwise refuses (`ModelMismatchError`) |
| `ingest reload --with-graph` | Runs `graph reload` afterwards: both derived stores rebuilt in one command |
| `ingest reset --yes` | Empties the store and leaves it empty until the next `reload` |

If the embedding endpoint fails part-way, the reload stops and says which documents were stored again and which
are still as they were; each document is whole either way. Run it again. Documents in `data/documents/` that the
baseline does not list are reported and not stored: bring those in through the intake pipeline (`review` /
`approve`). `python -m crew.ingest_admin …` is the same without the crew's other dependencies.

## Step 1: Pipeline A (a document → verified ingestion)

Every pipeline command first runs the step 0 probes (no tokens) and refuses to start if a tool it needs is
disabled in this environment.

| Step | Agent | Tools | Decides |
|---|---|---|---|
| A1 ontology check | Triage | `ontology_check`, `ontology_lookup`, `check_coverage` | the tool: the findings adding the document would introduce; ONTOLOGY OK/FAIL |
| A2 document review | Researcher | `review_document`, `verified_by`, `search_documents`, `walk_graph` | the agent compares each test case's pass criteria with the requirement it verifies (MATCHES / STRICTER / WEAKER / UNCLEAR) |
| A2 approval request | SE Reviewer | `ontology_check`, `review_document` | RECOMMENDATION: INGEST / DO NOT INGEST |
| **STOP** | **the SE** | `approve` / `reject` | **a person; nothing is ingested before this** |
| A3 ingest | Researcher | `ingest_document` | the tool refuses without a recorded approval, and re-runs the ontology check first |
| A4 verify | SE Reviewer | `verify_ingestion`, `health_report` | the tool: chunks stored, attached in the graph, test cases + VERIFIES links, search finds it, health before vs after; two results: Ingestion SUCCEEDED / FAILED and Health verification PASSED / BLOCKED |

**After an approval there are two results, and they are reported apart.**

| Result | The question | Decided by |
|---|---|---|
| **Ingestion**: SUCCEEDED / FAILED | Is the document in? | chunks stored, attached in the graph, its requirements or test cases and their links present, found by search |
| **Health verification**: PASSED / BLOCKED | Is the baseline healthy with it in? | the health report's integrity check (check 5); the findings the ingest closed and opened and the roll-up change are listed with it |

So a document can be ingested successfully while health verification is blocked, for instance when the
integrity check was already failing before the ingest (the line says so). A finding the ingest opens, such as a
new requirement with no test yet, is listed and is not a failure. The two lines end the terminal output and
head `verification_report.md`:

```
Ingestion:           SUCCEEDED  STD-BRK-001 is in the baseline, the search store and the graph (5 of 5 checks)
Health verification: PASSED     the integrity check passes; findings closed: 1, opened: 0; SYS-SUSP 60% -> 80%
```

The run's state follows: `verified` (both), `ingested_health_blocked` (the document is in, health is blocked) or
`ingestion_failed`. `python -m crew.main undo <run>` reverses an ingest whose health is blocked.

**An ingest that does not go through leaves nothing behind.** The ingest is all or nothing: if a step fails (the
embeddings endpoint refuses the text, the database is gone), everything done so far is put back, the baseline
YAML first, then the document file and its Word original, then the chunks and the graph if they were touched.
A new document is then not in the baseline YAML; a new revision leaves the previous one where it was. The run
becomes `ingest_refused`, and the report says why, what was put back and anything that could not be:

```
Ingestion:           REFUSED    reading and embedding the document failed (EndpointError: ... max input length is 8192 tokens)
Undone:              YES        the baseline YAML is as it was before (STD-BRK-001 is not in it); the document file was removed; ...
Health verification: NOT RUN    there is nothing to verify
Fix the cause, then approve again:  python -m crew.main approve <run> --by <you>
```

Such a run can be approved again (or rejected), from the command line or the Cockpit. An ingest that runs but
fails its verification (`ingestion_failed`) is undone automatically in the same way, and the report adds an
`Undone:` line.

**Every document type is reviewed, not only test descriptions.** Whatever arrives in `work/inbox/` is found, read,
classified by its id and header, checked against the ontology and then reviewed. `review_document` reads the text
and sets it against the baseline and the graph, with no model involved; the Researcher reports those facts and
judges the wording. A type the ontology does not have (say `OCD-…`) is stopped at the ontology check; add it with
`ontology add document-type` and it is reviewed like the rest.

| Type | What the review sets against the baseline and the graph |
|---|---|
| every type | Has it sections and text? Every system, subsystem and function id it names is in the baseline; every document and requirement it cites exists. Requirements already derived from it (`SOURCED_FROM`) with the sections they cite: a new revision that no longer has a cited section is an issue |
| `srs` | Every requirement with its level (system / software), what it traces to and the documents it cites, duplicates, missing "shall" |
| `std` | Every test case with its method and pass criteria beside the text of each requirement it verifies; what stays untested |
| `icd` | The owner's interfaces in the baseline and whether the text defines each message; messages (PGNs) it defines that the baseline has no interface for. An interface the baseline says this document defines, and it does not mention, is an issue |
| `sdd` | The subsystem's functions the design mentions and does not; which of the subsystem's requirements it cites |
| `ssdd` | The systems and subsystems under what it is attached to (a system, or the vehicle) that it mentions and does not |
| `stp` | Which of the subsystem's requirements the plan speaks of, which it does not, and which have no test today |
| `str` | A result per test case (pass / fail / not run) with the requirements each verifies; requirements with a failed test; test cases of the subsystem with no result. A result for a test case no STD defines is an issue |

"Issues" are what makes a document wrong about the baseline; the other lists are for the reviewer to weigh (a
design need not name every function). A failed test in a test report does not stop its ingestion: the report is
a fact, and the approval request says which requirements it leaves failed.

**Against the type's specification.** The standards library holds the MIL-STD-498 data item description (DID)
of every type reviewed, and the review returns `specification`: per DID, its top-level paragraphs and the heading
of the document named like each, with `not_found` for those with none.

| Type | DID | Top-level paragraphs it gives the document |
|---|---|---|
| SRS | DI-IPSC-81433A | Scope, Referenced documents, Requirements, Qualification provisions, Requirements traceability, Notes |
| SDD | DI-IPSC-81435 | Scope, Referenced documents, CSCI-wide design decisions, CSCI architectural design, CSCI detailed design, Requirements traceability, Notes |
| SSDD | DI-IPSC-81432 | Scope, Referenced documents, System-wide design decisions, System architectural design, Requirements traceability, Notes |
| ICD | DI-IPSC-81434 (IRS) and DI-IPSC-81436 (IDD) | IRS: Scope, Referenced documents, Requirements, Qualification provisions, Requirements traceability, Notes. IDD: Scope, Referenced documents, Interface design, Requirements traceability, Notes |
| STP | DI-IPSC-81438 | Scope, Referenced documents, Software test environment, Test identification, Test schedules, Requirements traceability, Notes |
| STD | DI-IPSC-81439 | Scope, Referenced documents, Test preparations, Test descriptions, Requirements traceability, Notes |
| STR | DI-IPSC-81440 | Scope, Referenced documents, Overview of test results, Detailed test results, Test log, Notes |

This list is advice, never an issue, and it does not stop an approval: the DIDs let the contract allow developer
format, and a document may cover a paragraph under another name. The match is on the words of the headings (a
comparison ESAM defines, not a rule of the DID), and only the top-level paragraphs are compared. The review
agents are told to say, from the text, whether each paragraph without a heading is covered elsewhere, and can
quote what a paragraph must contain with `standard_clause` (`DI-IPSC-81439 4.x.y.4`).

**Word documents and pictures.** `review` and `inbox` take `.md .txt .docx .doc .rtf` and picture files.
The file is converted to markdown once, when it arrives (`esamkit/readers.py`); the agents review that
markdown, the approval request says it was converted and by what, and lists every picture with how it was
read (described by a model: compare with the picture; not described: its content is not searchable). On
approval the markdown becomes `data/documents/<ID>.md` and the delivered file is kept as
`data/documents/originals/<ID>.<ext>`; `undo` removes both. A picture states nothing about itself, so it
needs `--set id=…` (and normally `name`, `revision`, `attached_to`). `documents.diagrams` in the profile
(`auto | local | off`) decides whether pictures may go to the vision role's model; the pilot templates say
`local`. Pictures are numbered in the order they stand in the document, including floating pictures, pictures
in table cells and diagrams drawn with Word shapes (their text is read as "text in the drawing"); pictures in
page headers and footers are left out. Two delivered `.doc` files of this kind are part of the sample corpus
(`data/documents/originals/SSDD-SUSP-001.doc`, `SSDD-PWR-001.doc`, both already ingested as revision A);
`python -m esamkit.readers <file>` prints what the pipeline reads from one.

What the document must state: its id and name, its revision and what it is attached to. ESAM's own layout is
a title line `# <ID> — <name>` and the table `| Document | Type | Revision | Subsystem |`. The layouts authors
use in Word are read too:

| In the document | Read as |
|---|---|
| Title `SRS-BRK-001 — Name`, `SRS-BRK-001: Name` or `Name (SRS-BRK-001)` (the Title style, or the first line) | id and name |
| A title block, one label and its value per table row (`Document \| STP-BRK-001`, `Revision \| B`, `Subsystem \| SUB-BRK-ECU`) | the fields; the name is the title |
| A row of labels with the values under it (`Doc No. \| Rev \| Attached to`) | the fields |
| Lines such as `Revision: B`, `Subsystem: SUB-BRK-ECU` at the start of the document | the fields |

Labels: Document / Document No. / Doc No.; Revision / Rev / Issue / Version; Subsystem / System / Variant /
Attached to; Part / Volume. The type comes from the id (`SRS-…`). Missing fields are ontology findings; the SE
can supply them with `--set revision=A --set attached_to=SUB-…`.

**Requirements the document states another way.** ESAM reads a requirement only as
`- **SW-SRS-BRK-010** The software shall …`. A document that states its requirements in a table, as numbered
paragraphs (`REQ-012: The software shall …`, `3.2.1 The software shall …`) or in plain sentences is ingested as
text but gives the graph no requirements. The review says so ("6 requirement statement(s) are written in another
layout … and are not read as requirements"), and `restructure` drafts them:

```
python -m crew.main restructure work/inbox/SRS-PWR-002.doc    # a file, before it is ingested
python -m crew.main restructure SRS-PWR-002                   # or a document already in the baseline
python -m crew.main restructure SRS-PWR-002 --choose          # accept or leave out each statement
python -m crew.main restructure SRS-PWR-002 --dry-run         # show what would be drafted; write nothing
```

It extracts; it does not write requirements, and it uses no model:

- Each drafted requirement is the document's own sentence, word for word. A statement that says "must" or
  "will" is drafted as it stands and flagged for the SE.
- Nothing in the document is changed or removed. The drafted lines are inserted after the table or paragraph
  they come from, under the document's own section; the header's revision is the one line updated. Both are
  proved by a check before anything is written.
- The document's own id is kept (`Original id: PDU-REQ-001`), with the verification method, safety and
  traces of a requirements table where it has those columns.
- Ids are `SW-SRS-<code>-NNN` in an SRS and `SYS-SSDD-<code>-NNN` in an SSDD, numbered 010, 020, … and never
  one already in use. (Requirement numbers run 010–99999.)
- In running text only "shall" marks a requirement; "must" and "will" count where the document itself marks
  the statement, by an id or a requirements table.

The result is a candidate in `work/drafts/<ID>_restructured/`, with `restructure_report.md` setting each
drafted line beside its source. It enters the baseline only through `review` and your `approve`. What the
candidate still lacks (a system requirement for a software requirement, a verification method) is for the
review to report, not for `restructure` to make up.

**Documents with thousands of requirements.**

- *Ids.* Requirement and test-case numbers have three to five digits: `SW-SRS-BRK-010` up to
  `SW-SRS-BRK-99999` (001–009 remain document numbers). `restructure` numbers in tens while they fit and
  one after another beyond that.
- *Speed.* Reading, reviewing and loading are linear in the size of the document: a corpus with 5,000
  software requirements, 500 system requirements and 4,750 test cases is read in 0.2 s, reviewed in 4–6 s
  per document and loaded into the graph in well under a second, before the database's own time. Rows go to
  PostgreSQL in batches, not one statement each. Embedding is the slow step (one vector per chunk, about
  1,250 chunks for the 5,000-requirement SRS); the previous revision stays searchable until the new vectors
  are ready.
- *What the agents read.* A review of 5,000 requirements is 2 MB of JSON, more than a model can take in. A
  tool's result is cut for the agent: a `summary` of counts first, issues of one kind counted together with
  example ids ("`<id>`: no system requirement above it", 3,000), and each long list cut to its first 40 items
  with a line saying how many there are in all. The whole result is kept in the run folder (`review.json`,
  `tool_<name>_<n>.json`) for the SE and for the steps that follow; nothing is dropped from the checks.
- *The Cockpit.* A graph of 10,000 vertices opens in about 3 s. The requirement columns of the Graph tab
  are then very long; use the outline and the search to get to one.

**Legacy `.doc` files.** A `.doc` is read through LibreOffice when it is installed and by the built-in reader
otherwise (`ESAM_DOC_CONVERTER`). The two are cross-checked: if LibreOffice's conversion has fewer table rows
than the file holds (it can flatten a table into a line of text), the built-in reader's text is used and the
conversion note says so. Word's lock files (`~$name.doc`) are skipped, and the extension may be in any case.
A password-protected `.doc` cannot be read; the message says so.

**Documents with many pictures.** The slow part of a picture is waiting, for the vision model or for the OCR
program, so the pictures of a document are read several at a time before its text is written:

| Setting | Effect |
|---|---|
| `ESAM_PICTURE_WORKERS` (default 4) | how many pictures are read at once. Raise it for very large documents if the vision endpoint allows that many requests; `1` reads one by one |
| `ESAM_PICTURE_MIN_SIDE` (default 32) | pictures that cannot hold a diagram are not analysed: smaller than this many pixels on the short side (icons, bullets), thin lines, blank images. The text says "Not analysed: too small to hold a diagram (24×24 px)", and one conversion note gives the count. `0` analyses everything |
| `ESAM_PICTURE_MODEL_LIMIT` (default 0 = none) | at most this many pictures of one document go to the vision model, the largest first; the others are read locally (OCR). Bounds the time and cost of a document with hundreds of figures |
| `ESAM_DIAGRAMS=local` | no picture goes to a model: only text found in the picture (OCR, SVG labels, Word shapes). Much faster than a model call per picture |
| `ESAM_DIAGRAMS=off` | pictures are not looked at; only their name and caption are kept |

Each different picture is read once: a logo on every page costs one read, and results are kept by picture
content in `work/cache/diagrams/` (model descriptions and OCR text), so reviewing the same document again, a
new revision with the same figures, or the ingest after approval, does not read them again. With a model
that takes 2 s per picture, a document of 180 pictures (121 different) took 242 s one by one, 62 s with 4 at
a time and 32 s with 8.

In a very large document most pictures are decoration. In a test document of 1,300 pictures (300 diagrams, a
repeated logo, 900 icons, rules and blank images) the model was asked about 301 pictures in place of 773, and
local OCR took 31 s in place of 56 s. The approval request then lists pictures by kind with their numbers
("301 pictures were described by a model (pictures 1, 5, 9 ...)") once there are more than 20 to check.

**A damaged or incomplete `.doc`.** A `.doc` is a small file system: a header, an allocation table, a directory
and the document's streams. When the allocation table is damaged or missing, the built-in reader finds the
directory itself and reads each stream as one piece; the conversion note then says "the file's allocation table
is damaged ... check the text against the original". When no document can be found at all, the review is
refused with the facts ("the .doc file has no directory: 6000 bytes, 10 sectors ..., the directory should start
in sector 39, which is past the end of the file"), and a file that is mostly zero bytes is called what it
usually is: only partly downloaded or copied. To see what a file holds, without any of its text:

```
python -m esamkit.word_doc path/to/file.doc
```

**A review cannot hang on reading a file.** `review` and `inbox` print each slow step as it starts, with the
time since the file was opened:

```
Reading SSDD-SUSP-001.doc ...
  [  0.0 s] LibreOffice converting .doc to docx (limit 60 s)
  [  0.5 s] checking the conversion against the built-in .doc reader
  [  0.5 s] picture 1 (image1.png, 30 KB)
  [  0.6 s] asking the vision model gpt-5.1 to describe a picture (up to 120 s per endpoint)
Converted SSDD-SUSP-001.doc to markdown in 9.8 s (...); 6 picture(s).
```

LibreOffice gets `ESAM_SOFFICE_TIMEOUT` seconds per file (default 60). If it has not finished by then it is
ended, together with everything it started, the built-in reader reads the file instead, the conversion note
says so, and LibreOffice is not tried again in that run. It is started with no terminal input, so a question
it might ask (a password, document recovery) cannot wait for an answer. To leave LibreOffice out altogether:
`ESAM_DOC_CONVERTER=builtin`. Each vision-model call is limited by `ESAM_LLM_TIMEOUT`; `ESAM_DIAGRAMS=local`
sends no picture to a model.

**What `inbox` does with a file it cannot review.** A file moves to `work/inbox/done/` only once its review
has run. One that could not be read, or that does not say what it is, stays in the inbox with the reason
printed, and the command ends with a count of both and exit code 1. Review such a file alone with
`python -m crew.main review <file> --set id=… --set name=… --set revision=… --set attached_to=…`.

**Populating the vehicle baseline from a diagram.** An architecture or block diagram shows which systems the vehicle
has and which subsystems sit in each. As an option, a picture that is ingested (a picture file, or one inside a Word
document) is also analysed for that, and what the baseline lacks is proposed or added:

| Mode | What happens |
|---|---|
| `off` (default) | Pictures are only described, as before |
| `propose` | The systems and subsystems the diagram shows that the baseline lacks are listed in the review (and in the run's `baseline_proposal.md`). Nothing is changed |
| `apply` | As `propose`; when the SE approves the run they are written to the baseline as candidates. `undo` takes them out again |

```bash
python -m crew.main review architecture.png --set id=SSDD-LTV-002 --set name="Vehicle architecture" \
       --set revision=A --set attached_to=V-001 --diagram-baseline propose
python -m crew.main approve <run> --apply-baseline        # add what a propose run listed
python -m crew.main approve <run> --no-apply-baseline     # ingest only, whatever the mode was
python -m esamkit.diagram_baseline architecture.png       # the proposal for one file, outside a pipeline (--apply to write it)
```

Set it per run with `--diagram-baseline`, or as the default with `ESAM_DIAGRAM_BASELINE` in `.env`
(`documents.diagram_baseline` in a profile). What to expect:

- **It uses the vision model**, with one more call per picture than a description, and only under the same
  conditions: `ESAM_VISION_MODEL` set and `ESAM_DIAGRAMS=auto`. Otherwise nothing is sent and the review says the
  picture was not analysed.
- **Existing entries are never changed.** The model is given the baseline's systems and subsystems; a name the
  picture shows that matches one by id, name or alias is left alone. A subsystem the picture puts under a
  different system than the baseline is reported, not moved.
- **Additions are candidates.** Each gets an id in the ontology's form (`SYS-…`, `SUB-…`), `status: candidate` and
  `derived_from: "<document> picture <n> (<file>)"`. The health report lists them under *Awaiting SE review* until
  an SE checks them and deletes the `status` line.
- **ESAM does not invent what the picture does not say.** A new system gets a WBS code only if the picture prints
  one (a candidate without it is a warning, for the SE to fill in). A new subsystem is written
  `safety_critical: true` unless the picture says otherwise, so an unreviewed unit is held to the stricter rules
  until an SE decides. A subsystem the picture does not place in a system is listed, not added.
- **The file stays yours.** Entries are inserted as text where they belong; no existing line moves. If the result
  would not load or would fail the ontology check, the baseline is left exactly as it was and the document is
  still ingested.
- The document itself must be attached to something already in the baseline: it cannot be attached to a
  subsystem its own diagram proposes.

**Several documents of one type; documents in parts.** A subsystem (or a system or the variant, for an SSDD) may have more
than one document of a type. Each is its own baseline entry with its own id (`SSDD-LTV-001`, `SSDD-LTV-002`, …;
ids run 001–009 per type and owner code) and is reviewed, approved, ingested and undone on its own: a document
replaces another only when it has the **same id** at a later revision. When they are parts of one document,
each says which part it is with a `Part` column in its header table (`2 of 3`), or `--set part="2 of 3"`:

```
| Document | Type | Revision | System | Part |
|---|---|---|---|---|
| SSDD-LTV-002 | SSDD | A | V-001 | 2 of 3 |
```

The ontology check then knows the set: a missing part is a warning (parts can arrive in any order, and the
approval request says which are still missing), two documents claiming the same part is an error. Requirements
split over several SRS parts all land on the subsystem. The required-documents rules are met by any document of
the type; an incomplete set shows as a warning in health check 5 and beside the document in the Cockpit.
Documents without `part` (two ICDs for one ECU) are simply two documents.

**System requirements and software requirements.** The **document** decides which a requirement is
(the ontology's `requirement_classification.stated_in`):

| Stated in | Id | It is | Belongs to |
|---|---|---|---|
| an **SSDD**, the system's or the variant's | `SYS-SSDD-SUSP-040` | a **system** requirement: what a system or the variant must do, whatever mix of hardware and software does it | what the SSDD is attached to (a system, or the variant) |
| an **SRS** | `SW-SRS-BRK-060` | a **software** requirement: what the software itself must do | the SRS's subsystem |

A system requirement is made only from an SSDD. An SRS holds software requirements only.

```
in SSDD-SUSP-001:
- **SYS-SSDD-SUSP-040** The Brake Control ECU shall prevent sustained lock-up of any braked wheel during service braking at speeds above 8 km/h.
  Safety: SwCI 1 | Verification: T, A | Traces to: SW-SRS-BRK-010, SW-SRS-BRK-011

in SRS-BRK-001:
- **SW-SRS-BRK-012** The software shall support a crew-selectable off-road ABS mode ...
  Traces to: SYS-SSDD-SUSP-040
```

**The form does not have to be exact.** The lines above are how ESAM writes a requirement, and the reader
accepts what a word processor or a person makes of them: another bullet (`*`, `+`, `•`, `1.`, `a)`) or none, the
id not in bold or in `__bold__` or brackets, in lower case, or with underscores or non-breaking hyphens
(`SW_SRS_BRK_010`), a colon or dash after the id, extra indentation. The attribute line may be unindented or
follow a blank line, use `;` or `,` between attributes, `=` or ` - ` for the colon, bold keys, the method as a
word (`Test`), or other names (`Parent:`, `Verification method:`, `Qualification method:`, `SwCI:`,
`Derived from:`); it may also end the requirement's own line. A line without bold round its id is read only when
it says shall, must or will, and an unindented attribute line only when its values look like values
(`Verification: see table 4` stays a sentence). The review lists the requirements it read this way
(`read_loosely`, and a note with the line numbers) so the SE can confirm them. Requirements in a table, under
numbered paragraphs or with another id (`REQ-012`) are not read; `restructure` drafts those.

**A software requirement traces to a system requirement** and sits one level below it. The ontology gives
the order (`requirement_classification.order: [system, software]`; `tier` 1 and 2). The two are joined by one
`TRACES_TO` link, software requirement → system requirement (`SW-SRS-BRK-012 —TRACES_TO→ SYS-SSDD-SUSP-040`),
and **either document may state it** on a `Traces to:` line: the software
requirement names its system requirement, or the system requirement names the SRS requirements that implement
it (both shown above). A document reloaded on its own gets back the links the other document states.

| Reported | Where |
|---|---|
| A requirement in the wrong document: a `SYS-` id, `Level: system` or a system subject ("The Brake Control ECU shall") in an SRS; the reverse in an SSDD. The message says where it belongs | the document review (an issue); the check of a drafted SRS (an error; a warning when only the wording says so) |
| A software requirement joined to no system requirement that exists (`without_parent`) | the review of the SRS (an issue each), the check of a drafted SRS (an error), health check 4, the Cockpit's flow-down summary |
| A system requirement no software requirement sits under (`traced_by` empty) | the review of the SSDD, health check 4's flow-down summary, the Cockpit |
| A trace to another requirement of the same level, or to one that does not exist | the review |

The examples: `SSDD-SUSP-001.md` section 6 states `SYS-SSDD-SUSP-040` … `044` (and its Word original,
`originals/SSDD-SUSP-001.doc`, has the same section). `SRS-BRK-001.md` and `SRS-DCL-001.md` hold software
requirements only. Every brake requirement sits under one of the five; `SYS-SSDD-SUSP-043` is deliberately left
with nothing under it. The cluster's two brake warning requirements sit under `SYS-SSDD-SUSP-044`; its other
five have **no system requirement**, because the Vehicle Electronics system has no SSDD to state one. That gap
is shown on purpose: the review of `SRS-DCL-001` and the health report list them.

Each requirement in the graph carries `level`, `tier` and `level_source: document`, is `SPECIFIED_IN` its
document and `ALLOCATED_TO` what that document is attached to. An SSDD without requirement lines is still a
design description: the review says so and raises nothing.

**From a requirement back to the document it came from.** A document named on a `Traces to:` line, with or
without a section (`SSDD-SUSP-001 §4`, `ICD-BRK-001 §3.1`, `SSDD-PWR-001`), becomes a `SOURCED_FROM` link from the
requirement to that document, carrying the sections cited. A software requirement can so point at the section
of a design description or an ICD it was written from, beside the system requirement it sits under, and a
system requirement at the ICD it was derived from:

```
- **SW-SRS-BRK-031** The software shall set the amber warning lamp request in EBC1 whenever
  anti-lock modulation is unavailable.
  Traces to: SYS-SSDD-SUSP-042, SSDD-SUSP-001 §4
```

gives `SW-SRS-BRK-031 —TRACES_TO→ SYS-SSDD-SUSP-042` and `—SOURCED_FROM→ SSDD-SUSP-001` (§4), beside its
`ALLOCATED_TO → SUB-BRK-ECU`. `verified_by SSDD-SUSP-001` (the crew tool) lists the requirements derived from a
document, and the Cockpit shows "Source documents" on the requirement and "Requirements that cite it as a source" on the
document.

- A link is made only to a document the baseline lists; one cited but not ingested yet is reported by the review
  and by health check 4, and linked at the next graph reload after it is. A requirement id or a safety function
  on a `Traces to:` line are not sources.
- **A source from the wrong part of the vehicle is pointed out.** A system-level or variant-level document
  describes what is under it, so citing one the subsystem is *not* under (the power package's SSDD for the driver
  display) gets a warning from the brief check, an issue in the SRS review and a finding in health check 4, each
  naming where the document is attached and where the subsystem sits. The link is still made: the SE decides.
  The variant's own SSDD never warns (everything in the variant is under it), nor does a document attached to another
  subsystem (a receiver rightly cites the sender's ICD).
- **Worked example: the variant-level SSDD.** `SSDD-LTV-001` (one of lesson 06's staged documents) states the
  engine controller's system requirements in its section 7 (`SYS-SSDD-LTV-040` … `043`, allocated to `VAR-001`).
  The authoring example (`data/briefs/SRS-ENG-001.yaml`) lists it as a source, and the reference draft
  (`tests/fixtures/SRS-ENG-001_reference.md`) holds software requirements that sit under them:

  ```
  - **SW-SRS-ENG-021** If no EBC1 frame is received for 300 ms, the software shall set a lost-communication trouble code in DM1.
    Safety: SwCI 2 | Timing: 300 ms timeout | Verification: T | Traces to: SSF-ENG-03, ICD-ENG-001 §2.1, SYS-SSDD-LTV-041 | Basis: MIL-STD-882E B.2.2.5a
  ```

  Ingest the SSDD first (`python -m crew.main review lessons/06_missing_document/staged/SSDD-LTV-001.md`, then
  `approve`): its system requirements must be in the graph before an SRS can sit under them.

The review of an SRS lists its software requirements with the system requirement each sits under; the review of
an SSDD lists its system requirements with the SRS requirements under each.

The wording cross-check reads an optional `Level: system` / `Level: software` on the attribute line and the
subject of the "shall" ("… the software shall" reads as software, "The Brake Control ECU shall" as system; a
software word wins). The markers and the word lists are in the ontology (`requirement_classification` in
`data/ontology/esam_ontology.yaml`). Test cases cite either kind on their `Verifies:` line, and the Cockpit's
requirement coverage counts the two apart, each under what it is allocated to.

**System-level documents (SSDD).** Every document type is attached to a subsystem except the SSDD, which the
ontology lets sit on the vehicle system, one system or a subsystem (`document_types.ssdd.attaches_to:
[Vehicle, System, Subsystem]` in `data/ontology/esam_ontology.yaml`). The last header column then holds
`V-001` or `SYS-…` and may be headed System, Vehicle or Attached to. A sample to try:
`python -m crew.main review lessons/06_missing_document/staged/SSDD-LTV-001.md`. Its chunks carry the
owner's own WBS code (`1.0` for the vehicle) and the graph gets `V-001 ─HAS_ARTIFACT→ SSDD-LTV-001`.
To let another type sit higher up, add `attaches_to` to that type; the class must also be in
`relationships.HAS_ARTIFACT.from`.

**What "ingest" changes**: copies the file into `data/documents/`, appends one line to the baseline's
`artifacts:` (as text, so the YAML's comments survive), stores the chunks, and reloads the graph with its
traceability. A later revision replaces the earlier file and line (kept in the run's `replaced/`). Each ingest
writes `manifest.json`; `undo` reverses exactly that. These are real edits to the SE baseline: review them
with `git diff` and commit them, or `undo`.

**Approving against the recommendation** needs `--against-recommendation` and a `--note`; it is recorded.
Ontology errors can't be approved past: the document is fixed and reviewed again.

Run folder of an intake: `state.json` (state, entry, ontology result, review, approval, health before/after,
verification), `incoming/<ID>.md` (and `incoming/original/<file>` when it was converted), one `.md` per task, `approval_request.md`, `manifest.json`,
`verification_report.md`. Inbox originals move to `work/inbox/done/` once reviewed (a second file of the same
name is kept as `<name>-2.<ext>`); a file that could not be reviewed stays in the inbox.

**Interactive** (`ask`): Triage pins down the entities and the documents that would answer (present or
MISSING), the Researcher answers from tools only with citations, the SE Reviewer re-runs the coverage and
traceability checks and keeps the MISSING section. Read-only: `ask` never changes anything.

## Step 2: standards library and Pipeline B (an SRS from an SE's brief)

**Standards library** (`data/standards/`, `esamkit/standards.py`): only clauses ESAM holds can be cited.

| Standard | Held | From |
|---|---|---|
| MIL-STD-882E (2012) | 74 clauses: 3.2 definitions, section 4 with Tables I–VI, Appendix B | `pdftotext` of the public PDF; `python -m esamkit.standards extract-882e <pdf>` rebuilds it and refuses a PDF with a different SHA-256 |
| DI-IPSC-81433A (1999) | Full text, 39 clauses (the SRS outline + the DID's instructions as I.0–I.4) | Transcribed from the scanned PDF (no text layer) |
| DI-IPSC-81432 SSDD, -81434 IRS, -81435 SDD, -81436 IDD, -81438 STP, -81439 STD, -81440 STR (1994) | Full text of each, 14 to 34 clauses (the document's outline + the form's blocks as I.3, I.7, I.10.1, I.10.2) | `pdftotext` of the PDF version (text layer; Distribution Statement A); `python -m esamkit.standards extract-did docs/<number>.pdf` rebuilds one and refuses a PDF with a different SHA-256. These are the 1994 issues: the 1999 revisions (…A) superseded them, are scans, and are not held |
| ISO/IEC/IEEE 29148 (2018) | Name and its requirement characteristics only | Copyrighted: no text |

Tables I, IV, V and VI are also held as data (`library.yaml`), and `tests/test_standards.py` checks every Table V
cell against the extracted text. `resolve("<standard> <clause>")` never returns a near miss. Change 1 of 882E (2023)
is not held.

**Pipeline B** (`python -m crew.main author <brief.yaml>`): the SE's brief names the document, its sources and the
safety assessment (severity and control category per safety-significant function). ESAM computes the SwCI and never
assesses safety itself.

**In a drafted SRS.** The draft holds software requirements only, ids `SW-SRS-<code>-0NN`, and
every one lists in its `Traces to` a system requirement the graph already holds. `read_brief` gives the
authoring agents the system requirements the SSDDs state (`system_requirements`: those of what the subsystem
is part of first), and the check's error message offers them again. The agents are told never to write a
system requirement into the draft, and not to invent or borrow a parent: a software requirement with no
supported system requirement is reported to the SE, who adds the system requirement to the SSDD. The check
(`check_srs`) holds the draft to it:

| Finding | Level |
|---|---|
| An id that is not this document's (`SW-SRS-<code>-010` … `-099`) | error |
| A requirement marked as a system requirement (a `SYS-` id), or with `Level: system`: an SRS holds software requirements only | error |
| A requirement worded as a system requirement ("The Engine Control Module shall") under a software id | warning |
| `Level:` that is neither `system` nor `software` | error |
| An id with no marker: accepted as a software requirement and asked to take `SW-` | warning |
| A software requirement whose `Traces to` names no system requirement the graph holds, with the ones available | error |
| A trace to another requirement of the same SRS | error |

`traceability_matrix.csv` has a `level` column and the evidence index counts the requirements.
`tests/fixtures/SRS-ENG-001_reference.md` is a draft in this form that passes.

| Step | Agent | Tools | Decides |
|---|---|---|---|
| brief check | (none) | `esamkit.srs.check_brief` | SwCI per SSF (Table V); brief vs baseline (e.g. 882E 3.2.31) |
| B1 gather basis | Triage | `read_brief`, `read_source`, `check_coverage`, `walk_graph`, `search_standards`, `standard_clause`, `ontology_lookup` | |
| B2 draft | Researcher | `read_brief`, `read_source`, `standard_clause`, `search_standards`, `save_draft`, `check_draft` | every save is linted at once (`esamkit.srs.check_srs`); errors must reach 0 |
| B3 verify | SE Reviewer | `check_draft`, `read_source`, `standard_clause`, `save_draft` | the lint; the agent confirms values against sources and that each cited clause *supports* the requirement; VERDICT |
| B4 evidence pack | SE Reviewer | `build_evidence_pack` | the pack; the runner rebuilds it from the final draft regardless |

Output in `work/drafts/<doc>_<timestamp>/`: the candidate SRS, `compliance_matrix.md`, `traceability_matrix.csv`,
`lint.md`/`lint.json`, `evidence_pack.md` (provenance and open items) and `se_reviewer_memo.md`. The draft enters
the baseline only through Pipeline A (`review` → SE `approve`). The pack is supporting evidence; certification is
the certifying authority's decision.

## Step 3: the task list (PostgreSQL) and the worker

`esam_tasks` holds queued crew work; `python -m crew.main worker` claims the highest-priority, oldest task, runs the
same command an SE would, and records the outcome. Several workers can run at once: a claim is
`UPDATE … WHERE id = (SELECT … FOR UPDATE SKIP LOCKED)`, so no two take the same task (`tests/test_tasks.py`).

| Kind | Runs | Ends as |
|---|---|---|
| `review <file>` | Pipeline A, A1 + A2 | `done`, outcome "awaiting SE approval: crew.main approve <run>" |
| `approve <run> [--note]` | A3 ingest + A4 verify | `done` (ingested and health passed) or `failed`; the outcome says which of the two results failed |
| `author <brief>` | Pipeline B | `done` with lint counts, reviewer verdict and the evidence pack path |
| `ask "<question>"` | the interactive crew | `done` with the answer file |
| `env` | step 0 with the Environment Engineer | `done` (GREEN LIGHT) or `failed` (NOT READY) |

**The worker never approves.** A review ends waiting for a person. An `approve` task is the SE's own decision,
queued by them and recorded with their login (`--by`); the same refusals apply as for `crew.main approve`
(no approval against the reviewer's recommendation without `--against-recommendation` and a note).

Each task records its worker, attempts, start and finish times, the run id (whose folder and usage-ledger rows
hold the detail), a one-line outcome, and on failure the reason and traceback. A refusal (`sys.exit` in a
command, e.g. "NOT READY: this environment disables save_draft") fails the task with that reason; the worker
carries on. `tasks cancel <id>` removes a queued task; `tasks requeue <id>` puts back a failed one, or one left
`running` by a worker that was stopped.

**Clearing the history.** Finished tasks (done, failed, cancelled) stay in the list until they are cleared:

```
python -m crew.main tasks clear                      # how many would be removed; removes nothing
python -m crew.main tasks clear --yes                # remove every finished task
python -m crew.main tasks clear --status failed --yes
python -m crew.main tasks clear --older-than 30 --yes    # only those finished more than 30 days ago
python -m crew.main tasks clear --yes --reset-numbers    # and start the task numbers again
```

`--reset-numbers` restarts the numbering: with no task left in the list, the next task is number 1. Tasks that
are still queued or running keep their numbers, so with any left the numbering continues after the highest of
them; a number is never given twice. Without the option, numbers keep counting up after a clear.

Queued and running tasks are never removed, and the run folders in `work/runs/` (reports, logs) are not touched,
so *Recent runs* in the Cockpit still shows them. The Cockpit's Tasks tab has the same thing as **Clear history…**
under the task list, with a box to tick for restarting the numbers. A cleared task cannot be brought back.

## Run logs (same mechanism as the aidev RTOS crew)

Every command that runs agents or changes the stores (`env`, `review`/`inbox`, `approve`, `undo`, `author`, `ask`,
and the same commands run by the worker) captures everything it prints, CrewAI's agent and tool panels included:

| File (in the run folder) | What |
|---|---|
| `terminal.log` | the raw output, ANSI colour codes kept (`TeeLogger`, as in `aidev/crew/main.py`) |
| `terminal.html` | the same rendered by `ansi2html` (dark background); the Cockpit links to it |
| `error.log` | on a failure: the traceback, or the reason a command stopped |
| `terminal_<command>.log/.html` | a second command on the same run (`approve`, `undo`) |

Capture starts in `work/logs/` and moves into the run folder when the command ends (the folder is named after the
run, so it exists only part-way through). A command that stops before making a run keeps its log in `work/logs/`.
Colours appear when run from a terminal; output piped to a file is plain, as in the aidev crew.

## Step 4: the Cockpit Tasks tab

`uvicorn cockpit.app:app --port 8080`, tab **Tasks**:

- **Waiting for your decision**: reviews stopped for SE approval (the count shows on the tab), with the approval
  request and the run log. *Approve* queues an `approve` task under the name the SE typed (a worker ingests and
  verifies); *Reject* needs a note and records it at once. Approving against the reviewer's recommendation needs the
  box ticked and a note, as on the command line.
- **Task list**: every task with its status, who added it, the outcome, a link to its run log, and *Cancel* while queued.
- **Recent runs**: each run folder with its state, reviewer verdict, lint counts, decision, and links to the terminal
  log, the reports and the evidence pack.
- **Add a task**: ask a question, review a document (from `work/inbox/` or lesson 06's staged files), draft an SRS
  from a brief in `data/briefs/`, check the environment. Only files the Cockpit lists can be queued; run files are
  served only from `work/runs/` and `work/drafts/` (no `..`, only `.html .md .json .log .csv`).
- In a snapshot the tab is read-only.

The Cockpit listens on 127.0.0.1 here. Before others can reach it (the pilot), these endpoints need the pilot's
sign-on: a decision records the name typed, and nothing checks who the person is.
