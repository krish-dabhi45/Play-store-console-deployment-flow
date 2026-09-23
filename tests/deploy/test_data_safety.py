"""deploy/data_safety.py — the deterministic Data Safety CSV renderer.

The TEMPLATE below is a SYNTHETIC fixture: its question ids (DS_*) are invented for
this test and are NOT Google's real ids. The renderer is template-driven — it reads
whatever export it is given and never hardcodes an id — so exercising the fill /
validate / fail-closed logic here proves the behavior on a real Play Console export,
whose ids live only in that export.
"""
import csv
import io

import pytest

from deploy.data_safety import DataSafetyError, completeness_findings, render

HEADER = ("Question ID (machine readable),Response (machine readable),Response value,"
          "Answer requirement,Human-friendly question label")

TEMPLATE = "\n".join([
    HEADER,
    "DS_COLLECTS,,,REQUIRED,Does your app collect or share required user data?",
    "DS_LOC_APPROX,DS_COLLECTED,,MAYBE_REQUIRED,Approximate location — collected",
    "DS_LOC_APPROX,DS_SHARED,,MAYBE_REQUIRED,Approximate location — shared",
    "DS_ENCRYPT_TRANSIT,,,REQUIRED,Is all user data encrypted in transit?",
]) + "\n"

GOOD = {
    "DS_COLLECTS": "Yes",                  # verbatim: this module never assumes a value vocabulary
    "DS_LOC_APPROX::DS_COLLECTED": "Yes",
    "DS_LOC_APPROX::DS_SHARED": "No",
    "DS_ENCRYPT_TRANSIT": "Yes",
}


def _cells(csv_text):
    return {(r[0], r[1]): r[2] for r in list(csv.reader(io.StringIO(csv_text)))[1:] if r and r[0]}


def test_render_writes_the_value_verbatim_into_only_the_response_value_column():
    out = render(TEMPLATE, GOOD)
    cells = _cells(out)
    assert cells[("DS_COLLECTS", "")] == "Yes"
    assert cells[("DS_LOC_APPROX", "DS_COLLECTED")] == "Yes"
    assert cells[("DS_LOC_APPROX", "DS_SHARED")] == "No"
    assert cells[("DS_ENCRYPT_TRANSIT", "")] == "Yes"       # verbatim, no re-encoding
    rows = list(csv.reader(io.StringIO(out)))
    assert rows[1][3] == "REQUIRED" and rows[1][4] == "Does your app collect or share required user data?"


def test_render_rejects_an_answer_key_that_matches_no_row():
    with pytest.raises(DataSafetyError, match="match no row"):
        render(TEMPLATE, {**GOOD, "DS_TYPO": "Yes"})


def test_render_is_fail_closed_when_a_REQUIRED_question_is_unanswered():
    answers = {k: v for k, v in GOOD.items() if k != "DS_ENCRYPT_TRANSIT"}
    with pytest.raises(DataSafetyError, match="has no Response value"):
        render(TEMPLATE, answers)


def test_render_raises_when_a_needed_column_is_absent():
    no_value_col = "Question ID (machine readable),Answer requirement\nDS_X,REQUIRED\n"
    with pytest.raises(DataSafetyError, match="missing the column"):
        render(no_value_col, {"DS_X": "TRUE"})


def test_render_output_reparses_and_stays_complete():
    assert completeness_findings(render(TEMPLATE, GOOD)) == []


def test_completeness_flags_a_required_blank_in_an_as_is_file():
    filled = TEMPLATE.replace("DS_COLLECTS,,,REQUIRED", "DS_COLLECTS,,TRUE,REQUIRED")
    codes = [f.code for f in completeness_findings(filled)]
    assert "required_blank" in codes


def test_completeness_passes_a_fully_answered_file():
    assert completeness_findings(render(TEMPLATE, GOOD)) == []


def test_completeness_is_silent_when_the_columns_to_judge_are_absent():
    minimal = "Question ID (machine readable),Response (machine readable)\nDS_X,\n"
    assert completeness_findings(minimal) == []


def test_columns_are_matched_stripped_so_a_padded_header_still_loads():
    """A real Play Console export carries stray spaces in the header. Matching names
    stripped but indexing the RAW header raised a bare ValueError, which crashed the
    run instead of failing closed."""
    padded = ("Question ID (machine readable), Response (machine readable) ,Response value,"
              " Answer requirement ,Human-friendly question label\n"
              "DS_A,DS_X,,Required,a question\n")
    out = render(padded, {"DS_A::DS_X": "Yes"})
    assert "DS_A,DS_X,Yes,Required,a question" in out
    assert completeness_findings(out) == []
