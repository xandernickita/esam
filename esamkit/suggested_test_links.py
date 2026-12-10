"""
Suggested test links: which requirement a test case verifies, when its STD
does not say so.

An STD states what a test case verifies on its `Verifies:` line. When the line
is missing, or cites an id that no SRS or SSDD defines (a typo, a renumbered
requirement, the source document's own numbering), the test verifies nothing
in the graph and its requirement shows as untested. This module suggests the
link, two ways:

  * a test case linked to no requirement: its likeliest requirements;
  * a requirement no test case verifies: the test cases, among those that
    verify something already, that look like they check it too (a test often
    checks more than it cites).

No chat model: candidates are ranked by how close their wording is, with the
local embedding model search uses (the test's title and pass criteria against
the requirement's text). Two kinds of evidence are exact and rank first:

  * the test cites the requirement's `Original id:` (kept by restructure), and
  * the test cites the requirement's id without its level marker
    ("SRS-BRK-011" for SW-SRS-BRK-011).

A test case is matched only with requirements allocated to what its STD is
attached to, to what that is part of, or to what is part of it: a brake ECU
test is not offered the dashboard's requirements. Requirements verified only
by analysis or inspection (Verification: A or I) need no test case and are
left out.

A suggestion is never a link. An SE confirms or rejects it
(esamkit/trace_decisions.py, `link: verifies`); only a confirmed one becomes a
VERIFIES link, and a rejected pair is not suggested again.

What the score is. On the synthetic STD (4 test cases, Verifies lines hidden),
the right requirement was first for all 4, scoring 0.66-0.82; requirements no
test verifies scored at most 0.61 against the same tests, apart from one real
find (TC-BRK-021 checks the amber lamp SW-SRS-BRK-031 asks for, without
citing it). Four tests are a small sample. Hence two floors: 0.3 for a test
linked to nothing (its requirement is almost always among the candidates),
0.6 for an untested requirement (most simply have no test written yet).
"""

from __future__ import annotations

import re


from .trace_suggestions import _quantities, _unit, _words
from .traceability import id_parts

NEEDS_A_TEST = {"T", "D"}         # Verification methods a test case carries out


def needs_a_test(props: dict) -> bool:
    """Is a test case expected for this requirement? Yes if its verification
    includes Test or Demonstration, or states no method."""
    methods = {str(m).strip().upper()[:1] for m in props.get("verification") or [] if str(m).strip()}
    return not methods or bool(methods & NEEDS_A_TEST)


def family(node: str | None, part_of: dict[str, str]) -> set[str]:
    """`node`, what it is part of, and what is part of it (PART_OF, both ways)."""
    if not node:
        return set()
    out, cur = {node}, node
    while cur in part_of:
        cur = part_of[cur]
        out.add(cur)
    children: dict[str, list[str]] = {}
    for child, parent in part_of.items():
        children.setdefault(parent, []).append(child)
    todo = [node]
    while todo:
        for c in children.get(todo.pop(), []):
            if c not in out:
                out.add(c)
                todo.append(c)
    return out


def _token_in(token: str, text: str) -> bool:
    return bool(token) and re.search(rf"(?<![A-Za-z0-9-]){re.escape(token)}(?![A-Za-z0-9-])", text, re.I) is not None


def _exact(test: dict, req_id: str, req: dict, known: set[str]) -> str | None:
    """The exact evidence that `test` means this requirement, or None."""
    written = test.get("verifies_as_written") or ""
    original = str(req.get("original_id") or "").strip()
    if original and original not in known and _token_in(original, written):
        return f"the test cites {original}, this requirement's original id"
    plain = id_parts(req_id)[1]
    for cited in test.get("verifies") or []:
        if cited not in known and cited != req_id and id_parts(cited)[1] == plain:
            return f"the test cites {cited}: this requirement's id without its level marker"
    return None


def suggest_test_links(snapshot: dict, embed, rejected: set[tuple[str, str]] = frozenset(), k: int = 3,
                  min_score: float = 0.6, min_score_unlinked: float = 0.3) -> dict:
    """Suggested VERIFIES links in the graph `snapshot` ({"vertices", "edges"}).

    `embed`: texts -> vectors (Embedder.embed_documents); `rejected`: (test
    case, requirement) pairs an SE turned down. Returns

        {"unlinked_tests": [{"test_case", "name", "document", "verifies_as_written",
                             "cites_unknown", "candidates": [...]}],
         "untested": [{"requirement", "text", "level", "subsystem", "candidates": [...]}]}

    A candidate is {"requirement" or "test_case", "text", "document", "score",
    "exact", "reasons"}; exact evidence first, then by score."""
    V = {v["eid"]: v for v in snapshot["vertices"]}
    reqs = {e: v["props"] for e, v in V.items() if v["label"] == "Requirement"}
    tests = {e: v["props"] for e, v in V.items() if v["label"] == "TestCase"}
    if not reqs or not tests:
        return {"unlinked_tests": [], "untested": []}
    part_of = {e["from_eid"]: e["to_eid"] for e in snapshot["edges"] if e["type"] == "PART_OF"}
    owner_of = {e["to_eid"]: e["from_eid"] for e in snapshot["edges"] if e["type"] == "HAS_ARTIFACT"}
    verified: dict[str, set[str]] = {}
    for e in snapshot["edges"]:
        if e["type"] == "VERIFIES" and e["to_eid"] in reqs:
            verified.setdefault(e["from_eid"], set()).add(e["to_eid"])
    known = set(reqs)

    scope = {t: family(owner_of.get(p.get("source_artifact")), part_of) for t, p in tests.items()}
    in_scope = lambda t, r: not scope[t] or reqs[r].get("subsystem") in scope[t]  # noqa: E731

    req_ids, test_ids = sorted(reqs), sorted(tests)
    req_text = {r: reqs[r].get("text") or reqs[r].get("name") or "" for r in req_ids}
    test_text = {t: ". ".join(x for x in (tests[t].get("name"), tests[t].get("pass_criteria")) if x) for t in test_ids}
    R = _unit(embed([req_text[r] for r in req_ids]))
    T = _unit(embed([test_text[t] for t in test_ids]))
    S = T @ R.T                                               # S[test, requirement]
    col = {r: j for j, r in enumerate(req_ids)}

    def candidate(t: str, r: str, s: float, exact: str | None, side: str) -> dict:
        reasons = [exact] if exact else []
        reasons.append(f"similar wording ({s:.2f})")
        if both := sorted(_quantities(test_text[t]) & _quantities(req_text[r])):
            reasons.append("both state " + ", ".join(both))
        if shared := sorted(_words(test_text[t]) & _words(req_text[r])):
            reasons.append("shared terms: " + ", ".join(shared[:6]))
        if reqs[r].get("verification"):
            reasons.append("verification: " + ", ".join(reqs[r]["verification"]))
        other = {"requirement": r, "text": req_text[r], "document": reqs[r].get("source_artifact")} if side == "requirement" \
            else {"test_case": t, "text": test_text[t], "document": tests[t].get("source_artifact")}
        return {**other, "score": round(s, 3), "exact": bool(exact), "reasons": reasons}

    def ranked(pairs: list[tuple[str, str]], floor: float, side: str) -> list[dict]:
        out = []
        for t, r in pairs:
            if (t, r) in rejected or not in_scope(t, r):
                continue
            s, exact = float(S[test_ids.index(t), col[r]]), _exact(tests[t], r, reqs[r], known)
            if exact or s >= floor:
                out.append(candidate(t, r, s, exact, side))
        out.sort(key=lambda c: (not c["exact"], -c["score"], c.get("requirement") or c.get("test_case")))
        return out[:k]

    unlinked = []
    for t in test_ids:
        if verified.get(t):
            continue
        cands = ranked([(t, r) for r in req_ids], min_score_unlinked, "requirement")
        unlinked.append({"test_case": t, "name": tests[t].get("name", ""), "document": tests[t].get("source_artifact"),
                         "verifies_as_written": tests[t].get("verifies_as_written", ""),
                         "cites_unknown": [x for x in tests[t].get("verifies") or [] if x not in known],
                         "candidates": cands})

    tested = {r for rs in verified.values() for r in rs}
    untested = []
    for r in req_ids:
        if r in tested or not needs_a_test(reqs[r]):
            continue
        # Only tests linked to something: a test linked to nothing is offered its requirements above.
        cands = ranked([(t, r) for t in test_ids if verified.get(t)], min_score, "test_case")
        if cands:
            untested.append({"requirement": r, "text": req_text[r], "level": reqs[r].get("level"),
                             "subsystem": reqs[r].get("subsystem"), "candidates": cands})
    untested.sort(key=lambda x: (not x["candidates"][0]["exact"], -x["candidates"][0]["score"], x["requirement"]))
    return {"unlinked_tests": unlinked, "untested": untested}
