"""
Traceability: requirements and test cases as vertices of the graph.

The baseline lists documents. This module reads the requirements out of each
SRS and SSDD and the test cases out of each STD (no AI), and adds:

    Requirement ──SPECIFIED_IN──► its document (SRS or SSDD)
    Requirement ──ALLOCATED_TO──► what that document is attached to
    Requirement ──TRACES_TO──► Requirement   (software -> system)
    Requirement ──SOURCED_FROM──► a document named on its `Traces to:` line
    TestCase    ──SPECIFIED_IN──► its STD
    TestCase    ──VERIFIES──────► Requirement

Levels. The document decides a requirement's level:

    SSDD -> system requirement     SYS-SSDD-SUSP-040
    SRS  -> software requirement   SW-SRS-BRK-010   (SRS-BRK-011 is accepted)

The id, a `Level:` attribute and the wording ("the software shall") are
cross-checks. When one disagrees with the document it is kept as
`level_expected`, and the review reports a requirement in the wrong document.

Tracing. A software requirement sits one level below a system requirement.
The link is written on the `Traces to:` line of either one and always stored
software -> system.

Sources. A document on a `Traces to:` line ("SSDD-LTV-001 §4") becomes a
SOURCED_FROM link with the sections cited. A document that is not in the
baseline yet is reported (`sources_not_in_graph`) and linked once it is.

Reloading. Every vertex records `source_artifact`, so reloading a document
first removes what its previous revision contributed.

What it reads:

    in an SSDD:
    - **SYS-SSDD-SUSP-040** The Suspension/Steering system shall prevent wheel lock-up ...
      Verification: T | Traces to: SW-SRS-BRK-010

    in an SRS:
    - **SW-SRS-BRK-060** The software shall release brake pressure ...
      (continuation lines indented)
      Verification: T | Traces to: SYS-SSDD-SUSP-040

    in an STD:
    ## TC-BRK-011 — Pressure release time on incipient wheel lock-up
    Verifies: SW-SRS-BRK-011.
    Method: Test.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

from .baseline import Baseline, Edge, Vertex
from .graphstores.base import GraphStore
from .readers import read_document

# An id: letters, one or more middle parts, three digits. SRS-BRK-011, TC-BRK-011, SYS-SSDD-SUSP-040.
ID_FORM = r"[A-Z]+(?:-[A-Z0-9]+)+?-\d{3,5}"
_REQ_LINE = re.compile(rf"^- \*\*(?P<id>{ID_FORM})\*\*\s*(?P<text>.*)$")
_SECTION = re.compile(r"^#{2,6}\s+(?P<title>.+)$")
_TC_HEAD = re.compile(r"^#{2,6}\s+(?P<id>TC-[A-Z0-9]+-\d{3,5})\s*[—–-]\s*(?P<title>.+)$")
_FIELD = re.compile(r"^(?P<key>Verifies|Method|Steps|Pass criteria):\s*(?P<value>.*)$", re.I)
_ID = re.compile(rf"\b{ID_FORM}\b")
# A requirement id ends in 010-99999 (three to five digits); 001-009 are documents.
_REQUIREMENT = re.compile(r"^((SYS|SW)-)?(SRS|SSDD)-[A-Z0-9]+-(?:0[1-9]\d|[1-9]\d{2,4})$")
# A document on a Traces to: line, with an optional section: "SSDD-LTV-001 §4".
_DOC_REF = re.compile(rf"(?P<doc>{ID_FORM})(?:\s*§\s*(?P<sec>\d+(?:\.\d+)*))?")
# The attribute line under a requirement:
#   Safety: SwCI 2 | Timing: 20 ms max | Verification: T | Traces to: SSF-ENG-01 | Basis: MIL-STD-882E 4.4.2
# `Original id:` is the id the source document gave it (esamkit/restructure.py). Other names a document may
# use for the same thing are read too ("Parent:", "Verification method:", "Derived from:").
_KEYS = {"safety": "safety", "swci": "safety", "criticality": "safety", "timing": "timing",
         "verification": "verification", "verification method": "verification", "qualification method": "verification",
         "traces to": "traces_to", "trace to": "traces_to", "traced to": "traces_to", "trace": "traces_to",
         "traceability": "traces_to", "parent": "traces_to", "parent requirement": "traces_to", "derived from": "traces_to",
         "basis": "basis", "level": "level", "original id": "original_id"}
_KEY = "(?:" + "|".join(k.replace(" ", r"\s+") for k in sorted(_KEYS, key=len, reverse=True)) + ")"
_EXACT_KEYS = {"safety", "timing", "verification", "traces to", "basis", "level", "original id"}
_B = r"(?:\*\*|__)?"                                                 # a bold marker, or none
# Key, then ":" (or "=", or a dash with spaces round it), then the value. Bold keys are accepted.
_ATTR = re.compile(rf"^{_B}(?P<key>{_KEY})\s*{_B}\s*(?P<sep>:|=|\s[-–—]\s)\s*{_B}\s*(?P<value>.*)$", re.I)
_NEXT_ATTR = re.compile(rf"\s*[;,]\s*(?={_B}{_KEY}\s*{_B}\s*[:=])", re.I)     # "Verification: T; Traces to: …"
_ATTR_START = re.compile(rf"(?:(?<=[.;|)])|^)\s*{_B}{_KEY}\s*{_B}\s*[:=]", re.I)
_LISTS = {"traces_to", "basis", "verification"}


def read_attributes(line: str) -> dict | None:
    """The attributes on one attribute line, or None if it isn't one."""
    parts = [q.strip() for p in line.strip().split("|") for q in _NEXT_ATTR.split(p.strip())]
    found = [_ATTR.match(p) for p in parts]
    if not parts or not all(found):
        return None
    out = {}
    for m in found:
        key, value = _KEYS[" ".join(m["key"].lower().split())], m["value"].strip().rstrip(".")
        if key in _LISTS:           # both lines on one requirement add up
            values = [v.strip() for v in re.split(r"[,;/]" if key == "verification" else r"[,;]", value) if v.strip()]
            if key == "verification":   # "Test" is T
                values = [_METHOD_WORDS.get(v.lower(), v) for v in values]
            out[key] = out.get(key, []) + [v for v in dict.fromkeys(values) if v not in out.get(key, [])]
        else:
            out[key] = value
    return out


_METHOD_WORDS = {"test": "T", "analysis": "A", "inspection": "I", "demonstration": "D"}
_PLAUSIBLE = {"verification": re.compile(r"^(?:[IADT]|test|analysis|inspection|demonstration)$", re.I),
              "traces_to": re.compile(r"\d"), "basis": re.compile(r"\d"), "timing": re.compile(r"\d"),
              "safety": re.compile(r"\d|swci|none|n/a", re.I), "level": re.compile(r"^(system|software)\b", re.I)}


def _plausible(attrs: dict) -> bool:
    """Do the values look like attribute values? Asked of a line that is not indented under its requirement,
    so that a paragraph such as "Verification: see section 4" is not taken for one."""
    return all(all(rule.search(v) for v in (value if isinstance(value, list) else [value]))
               for key, value in attrs.items() if (rule := _PLAUSIBLE.get(key)))


def _exact_attributes(line: str) -> bool:
    """Is this attribute line in the documented form: two-space indent, `Key: value | Key: value`?"""
    return line.startswith("  ") and all(
        (m := re.match(r"^([A-Za-z ]+): ", p.strip())) and m[1].lower() in _EXACT_KEYS for p in line.split("|"))


def _attributes_at_end(text: str) -> tuple[str, dict | None]:
    """A requirement written with its attributes on the same line: (the text, the attributes or None)."""
    for m in _ATTR_START.finditer(text):
        if m.start() and (attrs := read_attributes(text[m.start():])) is not None:
            return text[:m.start()].rstrip(" |;"), attrs
    return text, None


# A requirement line that is not exactly `- **ID** text` but plainly means it: another bullet (*, +, •, 1.),
# no bullet, no bold or __bold__, the id in brackets, lower case, or with the dashes a word processor puts in
# ("SW‑SRS‑BRK‑010", "SW_SRS_BRK_010"), a colon or dash after the id, extra indentation.
_DASH = "-_‐‑‒–−"
_LOOSE_ID = rf"(?:(?:SYS|SW)[{_DASH}])?(?:SRS|SSDD)[{_DASH}][A-Z0-9]+[{_DASH}]\d{{3,5}}"
_LOOSE_LINE = re.compile(
    rf"^\s*(?:(?P<bullet>[-*+•·▪◦‣○–—]|\(?\d{{1,4}}[.)]|\(?[a-z][.)])\s*)?(?P<open>\*\*|__)?\s*\[?(?P<id>{_LOOSE_ID})\]?\s*[:.]?\s*"
    rf"(?P<close>\*\*|__)?\s*(?P<text>.*)$", re.I)
_LEAD = re.compile(r"^[:.)—–-]+\s+")
_MODAL = re.compile(r"\b(shall|must|will)\b", re.I)


def requirement_line(line: str) -> tuple[str, str, bool] | None:
    """(id, text, written exactly) when the line starts a requirement, else None.
    A line without bold round its id counts only when it says shall, must or will."""
    if m := _REQ_LINE.match(line):
        text = _LEAD.sub("", m["text"])
        return m["id"], text, text == m["text"]
    m = _LOOSE_LINE.match(line)
    if not m or _SECTION.match(line) or line.lstrip().startswith(("|", ">")):
        return None
    rid = re.sub(f"[{_DASH}]", "-", m["id"]).upper()
    text = _LEAD.sub("", m["text"].strip())
    if not _REQUIREMENT.match(rid) or not (m["open"] or _MODAL.search(text)):
        return None
    if m["open"] and not m["close"] and text.endswith(m["open"]):   # the whole line in bold
        text = text[:-len(m["open"])].rstrip()
    return rid, text, False


@dataclass
class Extracted:
    vertices: list[Vertex] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    loose: list[dict] = field(default_factory=list)   # requirements read from a line not in the exact form


def _short(text: str, n: int = 90) -> str:
    first = re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]
    return first if len(first) <= n else first[: n - 1].rstrip() + "…"


LEVELS = ("system", "software")
_LEVEL_WORDS = {"system": "system", "sys": "system", "software": "software", "sw": "software"}
DEFAULT_CLASSIFICATION = {"order": ["system", "software"], "stated_in": {"system": "ssdd", "software": "srs"}, "id_marker": {"system": "SYS", "software": "SW"}, "unmarked": "system", "default": "software", "subjects": {
    "software": ["software", "firmware", "csci", "application", "program", "code", "algorithm", "task"],
    "system": ["system", "subsystem", "vehicle", "ecu", "unit", "module", "controller", "hardware", "equipment"]}}


def classification_rules() -> dict:
    """The ontology's `requirement_classification`, or the built-in one if it cannot be read."""
    try:
        from .ontology import default_ontology
        rules = default_ontology().requirement_classification()
        return rules if rules["subjects"] and rules["id_marker"] else {**DEFAULT_CLASSIFICATION, **{k: v for k, v in rules.items() if v}}
    except Exception:
        return DEFAULT_CLASSIFICATION


def level_above(level: str | None, rules: dict | None = None) -> str | None:
    """The level one above `level`: "system" for "software", None for the top."""
    order = (rules or classification_rules()).get("order") or list(LEVELS)
    return order[order.index(level) - 1] if level in order and order.index(level) > 0 else None


def tier(level: str | None, rules: dict | None = None) -> int | None:
    """How deep a level is: 1 system, 2 software."""
    order = (rules or classification_rules()).get("order") or list(LEVELS)
    return order.index(level) + 1 if level in order else None


def stated_in(rules: dict | None = None) -> dict[str, str]:
    """{level: document type that states it}: {"system": "ssdd", "software": "srs"}."""
    return (rules or classification_rules()).get("stated_in") or DEFAULT_CLASSIFICATION["stated_in"]


def level_of_document(doc_type: str | None, rules: dict | None = None) -> str | None:
    """The level a document type states: "ssdd" -> "system", "srs" -> "software"."""
    return next((level for level, t in stated_in(rules).items() if t == str(doc_type or "").lower()), None)


def flow_links(requirements: dict[str, dict], rules: dict | None = None) -> list[tuple[str, str]]:
    """Every (lower, upper) pair among `requirements` {id: props}: a requirement and the one
    a level above that it sits under. Either of the two may name the other on its Traces to: line."""
    rules = rules or classification_rules()
    level = {i: p.get("level") for i, p in requirements.items()}
    out = {}
    for i, p in requirements.items():
        for other in dict.fromkeys(x for ref in p.get("traces_to") or [] for x in _ID.findall(ref)):
            if other == i or other not in level:
                continue
            if level[other] == level_above(level[i], rules):
                out[(i, other)] = True                      # written on the lower requirement
            elif level[i] == level_above(level[other], rules):
                out[(other, i)] = True                      # written on the upper requirement
    return sorted(out)


def parents_of(requirement_id: str, requirements: dict[str, dict], rules: dict | None = None) -> list[str]:
    """The requirements `requirement_id` sits under, among `requirements` {id: props}."""
    return [upper for lower, upper in flow_links(requirements, rules) if lower == requirement_id]


def without_parent(requirements: dict[str, dict], others: dict[str, dict] | None = None, rules: dict | None = None) -> list[str]:
    """Requirements that should sit under one of the level above but are joined to none
    (in practice: software requirements with no system requirement).
    `others`: every other requirement that exists, {id: props}."""
    rules = rules or classification_rules()
    everything = {**(others or {}), **requirements}
    has = {lower for lower, _ in flow_links(everything, rules)}
    return sorted(i for i, p in requirements.items() if level_above(p.get("level"), rules) and i not in has)


def stated_level(value: str | None) -> str | None:
    """`Level:` as written -> "system" | "software", or None when it is neither."""
    return _LEVEL_WORDS.get(re.sub(r"\s+requirement$", "", str(value or "").strip().lower()))


def shall_subject(text: str) -> str:
    """Who shall: the words just before the first "shall".
    "On detection of a fault, the software shall revert ..." -> "the software"."""
    m = re.search(r"^(?P<before>.*?)\bshall\b", text, re.I | re.S)
    if not m:
        return ""
    clause = re.split(r"[,;:]", m["before"])[-1]
    return " ".join(clause.lower().split())


def _doc_tokens(rules: dict | None = None) -> dict[str, str]:
    """{document part of a requirement id: level}: {"SSDD": "system", "SRS": "software"}."""
    return {str(t).upper(): level for level, t in stated_in(rules).items()}


def id_parts(requirement_id: str, rules: dict | None = None) -> tuple[str | None, str]:
    """(marker, id without it): "SYS-SSDD-SUSP-040" -> ("SYS", "SSDD-SUSP-040");
    "SRS-BRK-011" -> (None, "SRS-BRK-011")."""
    parts = str(requirement_id).upper().split("-")
    rules = rules or classification_rules()
    if len(parts) == 4 and parts[1] in _doc_tokens(rules) and parts[0] in set(rules["id_marker"].values()):
        return parts[0], "-".join(parts[1:])
    return None, str(requirement_id).upper()


def level_of_id(requirement_id: str, rules: dict | None = None) -> str | None:
    """The level an id announces: SYS- system, SW- software; with no marker, the level
    of the document type it names. None when it is neither."""
    rules = rules or classification_rules()
    marker, plain = id_parts(requirement_id, rules)
    if marker:
        return next(level for level, m in rules["id_marker"].items() if m == marker)
    m = re.fullmatch(r"([A-Z]+)-[A-Z0-9]+-\d{3,5}", plain)
    return _doc_tokens(rules).get(m[1]) if m else None


def id_for(requirement_id: str, level: str, rules: dict | None = None) -> str:
    """The id marked for a level: id_for("SRS-BRK-050", "software") -> "SW-SRS-BRK-050"."""
    rules = rules or classification_rules()
    marker, plain = rules["id_marker"].get(level), id_parts(requirement_id, rules)[1]
    return f"{marker}-{plain}" if marker and plain.split("-")[0] in _doc_tokens(rules) else str(requirement_id)


def classify(text: str, attrs: dict | None = None, rules: dict | None = None, requirement_id: str | None = None) -> tuple[str, str]:
    """(level, how it was decided) for one requirement. In order: "id" (when
    `requirement_id` is given and announces a level), "stated" (its `Level:`),
    "wording" (the subject of its shall), "assumed" (the default). A software
    word in the subject wins: "the ECU software shall" is software."""
    rules = rules or classification_rules()
    if requirement_id and (by_id := level_of_id(requirement_id, rules)):
        return by_id, "id"
    said = stated_level((attrs or {}).get("level"))
    if said:
        return said, "stated"
    subject = shall_subject(text)
    for level in ("software", *[k for k in rules["subjects"] if k != "software"]):
        if any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", subject) for w in rules["subjects"].get(level, [])):
            return level, "wording"
    return rules["default"], "assumed"


def read_requirements(text: str, artifact_id: str, subsystem: str, rules: dict | None = None,
                      doc_type: str = "srs") -> Extracted:
    """The requirements in an SRS (software) or an SSDD (system). The document type
    sets `level`. If the id, the `Level:` line or the wording says the other level,
    `level_expected` and `level_expected_by` record it for the review.
    `subsystem` is what the document is attached to."""
    out, section, cur = Extracted(), "", None
    rules = rules or classification_rules()
    of_document = level_of_document(doc_type, rules)

    def close():
        if cur:
            body = " ".join(cur["lines"]).strip()
            level, how = (of_document, "document") if of_document else classify(body, cur["attrs"], rules, cur["id"])
            attrs = {k: v for k, v in cur["attrs"].items() if k != "level"}
            said, said_by = classify(body, cur["attrs"], rules)  # the cross-checks
            if cur["attrs"].get("level") and said_by != "stated":
                attrs["level_as_written"] = cur["attrs"]["level"]  # e.g. "Level: hardware"
            by_id = level_of_id(cur["id"], rules)
            if how == "document" and id_parts(cur["id"], rules)[0] and by_id != level:
                attrs.update(level_expected=by_id, level_expected_by="id")  # a SYS- id in an SRS, or a SW- id in an SSDD
            elif how in ("id", "document") and said_by in ("stated", "wording") and said != level:
                attrs.update(level_expected=said, level_expected_by=said_by)
            out.vertices.append(Vertex("Requirement", {
                "id": cur["id"], "name": _short(body), "text": body, "level": level, "level_source": how,
                "tier": tier(level, rules), "section": cur["section"], "source_artifact": artifact_id, "subsystem": subsystem, **attrs}))
            out.edges += [Edge(cur["id"], artifact_id, "SPECIFIED_IN"), Edge(cur["id"], subsystem, "ALLOCATED_TO")]
            # Requirement ids on the Traces to: line. Stored software -> system, whichever side wrote it.
            named = [p for p in dict.fromkeys(p for ref in cur["attrs"].get("traces_to", []) for p in _ID.findall(ref))
                     if p != cur["id"]]
            if level_above(level, rules):
                out.edges += [Edge(cur["id"], p, "TRACES_TO") for p in named]
            else:
                out.edges += [Edge(p, cur["id"], "TRACES_TO") for p in named
                              if _REQUIREMENT.match(p) and level_above(level_of_id(p, rules), rules) == level]
            # Documents on the Traces to: line, with the sections cited.
            cited: dict[str, list[str]] = {}
            for ref in cur["attrs"].get("traces_to", []):
                if (m := _DOC_REF.fullmatch(ref.strip())) and m["doc"] != artifact_id and not _REQUIREMENT.match(m["doc"]):
                    cited.setdefault(m["doc"], [])
                    if m["sec"] and m["sec"] not in cited[m["doc"]]:
                        cited[m["doc"]].append(m["sec"])
            out.edges += [Edge(cur["id"], doc, "SOURCED_FROM", {"sections": secs}) for doc, secs in cited.items()]

    def loose(what: str, n: int):
        if not any(x["id"] == cur["id"] and x["what"] == what for x in out.loose):
            out.loose.append({"id": cur["id"], "line": n, "what": what})

    lines = text.splitlines()
    for n, line in enumerate(lines, 1):
        if m := _SECTION.match(line):
            close(); cur = None
            section = m["title"].strip()
        elif found := requirement_line(line):
            close()
            rid, body, exact = found
            body, inline = _attributes_at_end(body)
            cur = {"id": rid, "lines": [body], "section": section, "attrs": dict(inline or {})}
            if not exact:
                loose("requirement line", n)
            if inline:
                loose("attributes on the requirement's own line", n)
        elif cur and line.strip() and (attrs := read_attributes(line)) is not None \
                and (line.startswith(("  ", "\t")) or _plausible(attrs)):               # however it is indented
            for key, value in attrs.items():                                           # two lines of one requirement add up
                cur["attrs"][key] = cur["attrs"].get(key, []) + [v for v in value if v not in cur["attrs"].get(key, [])] \
                    if key in _LISTS else value
            if not _exact_attributes(line):
                loose("attribute line", n)
        elif cur and line.startswith(("  ", "\t")) and line.strip():
            body, inline = _attributes_at_end(line.strip())
            cur["lines"].append(body)
            if inline:
                cur["attrs"].update(inline)
                loose("attributes at the end of the text", n)
        elif cur and not line.strip():
            # one blank line before the attribute line is still that requirement's
            after = read_attributes(lines[n]) if n < len(lines) and lines[n].strip() else None
            if after is None or cur["attrs"] or not _plausible(after):
                close(); cur = None
    close()
    return out


def read_test_cases(text: str, artifact_id: str) -> Extracted:
    out, cur = Extracted(), None

    def close():
        if cur:
            refs = _ID.findall(cur["fields"].get("verifies", ""))
            out.vertices.append(Vertex("TestCase", {
                "id": cur["id"], "name": cur["title"], "method": cur["fields"].get("method", "").rstrip("."),
                "verifies": refs, "verifies_as_written": cur["fields"].get("verifies", "").strip(),
                "pass_criteria": cur["fields"].get("pass criteria", ""), "source_artifact": artifact_id}))
            out.edges.append(Edge(cur["id"], artifact_id, "SPECIFIED_IN"))
            out.edges += [Edge(cur["id"], r, "VERIFIES") for r in refs]

    key = None
    for line in text.splitlines():
        if m := _TC_HEAD.match(line):
            close()
            cur, key = {"id": m["id"], "title": m["title"].strip(), "fields": {}}, None
        elif _SECTION.match(line):
            close(); cur = None
        elif line.lstrip().startswith(">"):
            continue  # a quoted note or a figure block
        elif cur and (m := _FIELD.match(line.strip())):
            key = m["key"].lower()
            cur["fields"][key] = m["value"].strip()
        elif cur and key and line.strip():
            cur["fields"][key] += " " + line.strip()      # a field continued on the next line
    close()
    return out


def extract(baseline: Baseline, documents_dir: Path, only: set[str] | None = None,
            decisions: list[dict] | None = None) -> Extracted:
    """Requirements and test cases from every SRS, SSDD and STD in the baseline
    (or only the artifact ids in `only`), with the traces an SE confirmed
    (`decisions`, esamkit/trace_decisions.py) added to their requirements."""
    out, rules = Extracted(), classification_rules()
    for rel, facts in baseline.artifact_index().items():
        if only is not None and facts["artifact_id"] not in only:
            continue
        path = documents_dir / rel
        if not path.exists():
            continue
        t = facts["artifact_type"]
        if level_of_document(t, rules):
            part = read_requirements(read_document(path), facts["artifact_id"], facts["subsystem_id"], rules, t)
        elif t == "std":
            part = read_test_cases(read_document(path), facts["artifact_id"])
        else:
            continue
        out.vertices += part.vertices
        out.edges += part.edges
    if decisions:
        from .trace_decisions import apply
        apply(out.vertices, out.edges, decisions)
    return out


def kept_links(edges: list[Edge], known: set[str], requirement_ids: set[str], document_ids: set[str]) -> list[Edge]:
    """The links that go into the graph, each once: both ends exist, a TRACES_TO
    joins two requirements and a SOURCED_FROM ends at a document."""
    kept = [e for e in edges if e.to_eid in known and e.from_eid in known
            and (e.type != "TRACES_TO" or (e.to_eid in requirement_ids and e.from_eid in requirement_ids))
            and (e.type != "SOURCED_FROM" or e.to_eid in document_ids)]
    seen: set = set()
    return [e for e in kept if not ((key := (e.from_eid, e.type, e.to_eid)) in seen or seen.add(key))]


def load_traceability(graph: GraphStore, baseline: Baseline, documents_dir: Path,
                      only: set[str] | None = None, decisions_path: Path | None = None) -> dict:
    """Replace what the given documents contribute to the graph. A link to a
    requirement that does not exist (a typo in a test) is not stored; it is
    returned in `unresolved`. Returns counts and the unresolved references.
    `decisions_path`: the SE's trace decisions (settings.trace_decisions_yaml)."""
    from .trace_decisions import load as load_decisions
    decisions = load_decisions(decisions_path)
    ex = extract(baseline, documents_dir, only, decisions)
    if only is not None:
        # A link to one of these requirements may be written in a document that is not being reloaded: read those too.
        mine = {v.eid for v in ex.vertices}
        have = {(e.from_eid, e.type, e.to_eid) for e in ex.edges}
        ex.edges += [e for e in extract(baseline, documents_dir, decisions=decisions).edges if e.type in ("TRACES_TO", "VERIFIES")
                     and (e.from_eid in mine or e.to_eid in mine) and (e.from_eid, e.type, e.to_eid) not in have]
    sources = {v.props["source_artifact"] for v in ex.vertices} | (only or set())
    for src in sources:
        graph.remove_derived(src)
    known = ({v.eid for v in baseline.vertices} | {v.eid for v in ex.vertices}
             | graph.existing_ids("Requirement") | graph.existing_ids("DesignArtifact"))
    requirement_ids = {v.eid for v in ex.vertices if v.label == "Requirement"} | graph.existing_ids("Requirement")
    document_ids = {v.eid for v in baseline.vertices if v.label == "DesignArtifact"} | graph.existing_ids("DesignArtifact")
    edges = kept_links(ex.edges, known, requirement_ids, document_ids)
    doc_form = _document_form()
    not_in_graph = [{"requirement": e.from_eid, "cites": e.to_eid} for e in ex.edges
                    if e.type == "SOURCED_FROM" and e.to_eid not in document_ids and doc_form.match(e.to_eid)]
    unresolved = [{"test_case": e.from_eid, "cites": e.to_eid} for e in ex.edges
                  if e.type == "VERIFIES" and e.to_eid not in known]
    graph.load(Baseline(metadata={}, vertices=ex.vertices, edges=edges, artifacts=[]))
    by_level = lambda level: sum(v.label == "Requirement" and v.props.get("level") == level for v in ex.vertices)  # noqa: E731
    return {"requirements": sum(v.label == "Requirement" for v in ex.vertices),
            "system_requirements": by_level("system"), "software_requirements": by_level("software"),
            "traces": sum(e.type == "TRACES_TO" for e in edges),
            "traces_confirmed_by_se": sum(e.type == "TRACES_TO" and e.props.get("origin") == "se_decision" for e in edges),
            "sourced": sum(e.type == "SOURCED_FROM" for e in edges), "sources_not_in_graph": not_in_graph,
            "test_cases": sum(v.label == "TestCase" for v in ex.vertices),
            "verifies": sum(e.type == "VERIFIES" for e in edges),
            "verifies_confirmed_by_se": sum(e.type == "VERIFIES" and e.props.get("origin") == "se_decision" for e in edges),
            "unresolved": unresolved}


# ── Requirements and the documents they were derived from ────────────────────

def _document_form() -> "re.Pattern":
    """The form of a document id (the ontology's DesignArtifact.id_pattern)."""
    try:
        from .ontology import default_ontology
        return re.compile(default_ontology().classes["DesignArtifact"]["id_pattern"])
    except Exception:
        return re.compile(r"^(ICD|SRS|SDD|SSDD|STD|STP|STR)-[A-Z0-9]+-00[1-9]$")


def sources_of(snapshot: dict, requirement_id: str) -> list[dict]:
    """The documents a requirement was derived from: [{"document", "name", "type", "attached_to", "sections"}]."""
    V = {v["eid"]: v for v in snapshot["vertices"]}
    owner = {e["to_eid"]: e["from_eid"] for e in snapshot["edges"] if e["type"] == "HAS_ARTIFACT"}
    return [{"document": e["to_eid"], "name": V.get(e["to_eid"], {}).get("props", {}).get("name", ""),
             "type": V.get(e["to_eid"], {}).get("props", {}).get("artifact_type", ""),
             "attached_to": owner.get(e["to_eid"]), "sections": list(e.get("props", {}).get("sections") or [])}
            for e in snapshot["edges"] if e["type"] == "SOURCED_FROM" and e["from_eid"] == requirement_id]


def derived_from(snapshot: dict, document_id: str) -> list[dict]:
    """The requirements derived from a document:
    [{"requirement", "level", "text", "sections", "allocated_to", "specified_in"}], by requirement id."""
    V = {v["eid"]: v for v in snapshot["vertices"]}
    out = []
    for e in snapshot["edges"]:
        if e["type"] == "SOURCED_FROM" and e["to_eid"] == document_id:
            p = V.get(e["from_eid"], {}).get("props", {})
            out.append({"requirement": e["from_eid"], "level": p.get("level"), "text": p.get("text", ""),
                        "sections": list(e.get("props", {}).get("sections") or []),
                        "allocated_to": p.get("subsystem"), "specified_in": p.get("source_artifact")})
    return sorted(out, key=lambda r: r["requirement"])
