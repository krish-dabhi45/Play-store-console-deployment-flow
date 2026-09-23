"""Deterministic Data Safety CSV renderer (Play Console Help answer/10787469).

Google's Data Safety form is ONE global questionnaire per package name, "agnostic
to usage, app version, region, and user age" — the same set of questions for every
app; only the answers differ. Its questions and their machine-readable ids exist
ONLY in the CSV the operator exports from Play Console (App content -> Data safety
-> Export to CSV). No API returns them: androidpublisher exposes a single
write-only method, applications.dataSafety, that takes the whole CSV as a string.

So this module NEVER invents a question id. It takes:
  * the operator's exported CSV as the TEMPLATE (the question structure), and
  * an `answers` map keyed by that template's own ids (the values),
and writes the values into the "Response value" column, leaving every other cell
of every row exactly as the export had it. It is deterministic and never uses the
LLM: the answers are a legal declaration of what the app actually does with data,
owned by the operator, and Google holds the developer responsible for accuracy.

This module does NOT assume Google's value vocabulary (TRUE/FALSE vs Yes/No, etc.):
the operator's answer is written verbatim, and Google validates the token at
import. It enforces only what is format-independent and safe.

Fail-closed: rendering raises DataSafetyError (nothing is sent) if an answer keys a
row the template does not contain (a typo, or a stale export), or if any question
whose "Answer requirement" is exactly "required" (case-insensitive) is left blank
after the fill. Conditional (MAYBE_REQUIRED) requirements and choice cardinality
are Google's to enforce at import; a rejection there classifies as DATA_REJECTED
like any other store error.
"""
from __future__ import annotations

import csv
import io

from .listing_text import Finding

# Exact header names in Google's export. The first two are the machine-readable
# pair the importer keys on; the last two are what this module reads/writes.
QUESTION_ID = "Question ID (machine readable)"
RESPONSE_ID = "Response (machine readable)"
RESPONSE_VALUE = "Response value"
ANSWER_REQUIREMENT = "Answer requirement"

_REQUIRED = "required"                # an UNCONDITIONAL question's Answer requirement,
                                      # matched case-insensitively (MAYBE_REQUIRED is Google's)


class DataSafetyError(Exception):
    """Fail-closed halt: the CSV could not be rendered/validated, so nothing is
    sent. Carries one message per problem, in the order found."""

    def __init__(self, reasons: list[str]):
        self.reasons = list(dict.fromkeys(reasons))
        super().__init__("; ".join(self.reasons))


def _rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def _index(header: list[str]) -> dict[str, int]:
    """Column name -> position, matched STRIPPED: a real export carries stray
    spaces (and a BOM, stripped at read time), so every lookup goes through here
    rather than `header.index(name)`, which would miss ' Response (machine
    readable)' and raise a bare ValueError."""
    return {name.strip(): i for i, name in enumerate(header)}


def _columns(header: list[str], need: tuple[str, ...]) -> dict[str, int]:
    """Map required column name -> index, by header NAME (never position), so a
    template revision that reorders or adds columns still loads. Missing columns
    raise, listing exactly which."""
    idx = _index(header)
    missing = [c for c in need if c not in idx]
    if missing:
        raise DataSafetyError([f"the CSV is missing the column(s) {missing}; found "
                               f"{[h.strip() for h in header]}"])
    return {c: idx[c] for c in need}


def _key(question_id: str, response_id: str) -> str:
    """A row's answer key: the question id alone, or `question_id::response_id`
    when the question has one row per choice (a non-empty Response id)."""
    question_id, response_id = question_id.strip(), response_id.strip()
    return f"{question_id}::{response_id}" if response_id else question_id


def render(template_text: str, answers: dict[str, str]) -> str:
    """Fill the operator's exported template with `answers` and return the CSV text.

    `answers` maps a row key (see `_key`) to the value to write in the "Response
    value" column, VERBATIM (whatever token Google's form uses — this module does
    not assume one). Every key MUST match a row in the template. Raises
    DataSafetyError (nothing sent) on: an unusable column layout, an answer key that
    matches no row, or a "required" question left blank after the fill. Every cell
    except the written "Response value" is preserved as the export had it."""
    reasons: list[str] = []
    rows = _rows(template_text)
    if not rows:
        raise DataSafetyError(["the CSV is empty"])
    header, body = rows[0], rows[1:]
    need = (QUESTION_ID, RESPONSE_VALUE, ANSWER_REQUIREMENT)
    cols = _columns(header, need)          # raises on missing columns
    rid_idx = _index(header).get(RESPONSE_ID)   # absent => key on the question id alone
    qid_idx, val_idx, req_idx = cols[QUESTION_ID], cols[RESPONSE_VALUE], cols[ANSWER_REQUIREMENT]

    used: set[str] = set()
    for row in body:
        if not row or len(row) <= max(qid_idx, val_idx, req_idx):
            continue                       # blank/short trailing line: leave as-is
        qid = row[qid_idx]
        if not qid.strip():
            continue
        rid = row[rid_idx] if rid_idx is not None and rid_idx < len(row) else ""
        key = _key(qid, rid)
        if key in answers:
            row[val_idx] = answers[key].strip()    # verbatim; Google validates the token
            used.add(key)

    unknown = [k for k in answers if k not in used]
    if unknown:
        reasons.append(f"these answer keys match no row in the template (typo, or the "
                       f"export is stale — re-export it): {sorted(unknown)}")

    # Fail-closed completeness on the FILLED result.
    reasons += [f.message for f in _completeness(header, body, cols)]
    if reasons:
        raise DataSafetyError(reasons)

    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows([header, *body])
    return buf.getvalue()


def _completeness(header: list[str], body: list[list[str]], cols: dict[str, int]) -> list[Finding]:
    """A 'required' question left blank is the one incompleteness that is safe to
    assert without knowing Google's value vocabulary or conditional logic."""
    qid_idx, val_idx, req_idx = cols[QUESTION_ID], cols[RESPONSE_VALUE], cols[ANSWER_REQUIREMENT]
    out: list[Finding] = []
    for row in body:
        if not row or len(row) <= max(qid_idx, val_idx, req_idx) or not row[qid_idx].strip():
            continue
        if row[req_idx].strip().lower() == _REQUIRED and not row[val_idx].strip():
            out.append(Finding("data_safety.csv", "required_blank",
                               f"required question {row[qid_idx].strip()!r} has no Response value "
                               f"— a required declaration may not be left blank"))
    return out


def completeness_findings(text: str) -> list[Finding]:
    """Check an already-filled CSV: every 'required' question has a Response value.
    Returns [] — without complaining — if the export lacks the value/requirement
    columns needed to judge (the shape check owns 'is this even a Data Safety CSV')."""
    rows = _rows(text)
    if not rows:
        return []
    header, body = rows[0], rows[1:]
    idx = _index(header)
    need = (QUESTION_ID, RESPONSE_VALUE, ANSWER_REQUIREMENT)
    if not set(need) <= idx.keys():
        return []
    cols = {c: idx[c] for c in need}
    return _completeness(header, body, cols)
