"""Front gate: runs on the raw input file before any LLM call, so a bad input
costs zero LLM budget. It rejects; it never fixes or defaults. Every finding is
collected before raising InputBlocked."""
from __future__ import annotations

import csv
import io
import json
import struct
import sys
from pathlib import Path

from pydantic import ValidationError as PydanticError

from .config import DeployConfig
from .data_safety import DataSafetyError, completeness_findings, render
from .errors import InputBlocked
from .listing_text import Finding
from .artifacts import bundle_findings, image_findings
from .spec import IMAGE_MAX, PlayInput, Release

# The columns Google's Data Safety export carries (Play Console Help
# answer/10787469). These two are the machine-readable pair the importer reads;
# the others in the template are labels for the human and are not required here,
# so a template revision that adds or renames a label column still loads.
DATA_SAFETY_REQUIRED_COLUMNS = ("Question ID (machine readable)", "Response (machine readable)")


def data_safety_findings(path: str, answers: dict[str, str] | None = None) -> list[Finding]:
    """Front-gate the operator's exported Data Safety CSV, BEFORE any LLM spend.

    Question ids come only from the operator's export; this repo never invents
    them. Two modes: with `answers`, the file is the TEMPLATE and the deterministic
    fill (deploy/data_safety.render) is dry-run so an unknown key or a required
    question left blank halts here, not at Google; without `answers`, the file is
    sent as-is and every required question must at least be answered."""
    field = "data_safety.csv_path"
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError:
        return [Finding(field, "csv.missing", f"{path!r} does not exist")]
    except UnicodeDecodeError:
        return [Finding(field, "csv.encoding", f"{path!r} is not UTF-8 text")]
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as e:
        return [Finding(field, "csv.unparsable", f"{path!r}: {e}")]
    if not rows:
        return [Finding(field, "csv.empty", f"{path!r} is empty")]
    header = [c.strip() for c in rows[0]]
    missing = [c for c in DATA_SAFETY_REQUIRED_COLUMNS if c not in header]
    if missing:
        return [Finding(field, "csv.columns",
                        f"{path!r} is missing the column(s) {missing} — export it from Play "
                        f"Console (App content -> Data safety -> Export to CSV) and fill that "
                        f"file in; found {header}")]
    if len(rows) < 2 or not any(any(c.strip() for c in r) for r in rows[1:]):
        return [Finding(field, "csv.no_answers",
                        f"{path!r} has the header but no answered rows")]
    if answers:
        try:
            render(text, answers)                 # dry run: fill + fail-closed validate
        except DataSafetyError as e:
            return [Finding(field, "csv.render", m) for m in e.reasons]
        return []
    return completeness_findings(text)            # sent as-is: required must be answered



def data_safety_gap(inp: PlayInput) -> str | None:
    """The one Data safety state that leaves the console form BLANK, as a note for
    the operator — or None. By default the app stage answers the form "No" (the app
    collects/shares no required user data) and saves it. Only an explicit
    `app_content.collects_user_data: true` turns that off — and then the real answers
    need the console export (`data_safety.csv_path`), because the form's question ids
    exist only there. Opted in but with no export is the gap; it is said at
    validation, before manufacture, not found at the end of a run."""
    if inp.app_content.collects_user_data and not inp.data_safety.csv_path:
        return ("app_content.collects_user_data is true but data_safety.csv_path is not set, "
                "so Data safety will be LEFT UNSET: the default 'No' declaration is switched "
                "off and the real answers need the console export's question ids. Export it "
                "once (Play Console -> App content -> Data safety -> Export to CSV), set "
                "data_safety.csv_path to that file and data_safety.answers to your answers; "
                "the run then fills and sends it. Google blocks review until Data safety is "
                "complete.")
    return None


_STATUSES = ("draft", "inProgress", "halted", "completed")
_IMAGE_ORDER = ("icon", "featureGraphic", "phoneScreenshots", "sevenInchScreenshots",
                "tenInchScreenshots")


def _value_findings(raw: dict, cfg: DeployConfig, skip: set[str]) -> list[Finding]:
    """Every check that needs only the raw values, not a schema-valid model: track pin,
    rollout rule, bundle, Data Safety CSV, and each image. It runs even when the schema
    fails, so ONE validation reports every problem instead of the schema errors first
    and the rest only after those are fixed. A field the schema already flagged (in
    `skip`) is not checked again, so nothing is reported twice."""
    def sect(name: str) -> dict:
        v = raw.get(name)
        return v if isinstance(v, dict) else {}

    def ok(field: str) -> bool:
        return not any(field == s or field.startswith(s + ".") or s.startswith(field + ".")
                       for s in skip)

    findings: list[Finding] = []
    rel = sect("release")
    track = rel.get("track", "internal")
    if ok("release.track") and cfg.target_track and track != cfg.target_track:
        findings.append(Finding("release.track", "spec.track_mismatch",
                                f"input targets track {track!r} but PLAY_TARGET_TRACK "
                                f"pins {cfg.target_track!r}"))
    status = rel.get("status", "completed")
    if ok("release.user_fraction") and ok("release.status") and status in _STATUSES:
        try:
            Release(version_codes=[1], status=status, user_fraction=rel.get("user_fraction"))
        except PydanticError as e:
            findings += [Finding("release.user_fraction", "release.rollout",
                                 err["msg"].removeprefix("Value error, ")) for err in e.errors()]
    aab = rel.get("aab_path")
    if isinstance(aab, str) and aab and ok("release.aab_path"):
        findings += bundle_findings(aab)
    ds = sect("data_safety")
    csv_path, answers = ds.get("csv_path"), ds.get("answers")
    if isinstance(csv_path, str) and csv_path:
        if ok("data_safety.csv_path") and ok("data_safety.answers"):
            findings += data_safety_findings(csv_path, answers if isinstance(answers, dict) else None)
    elif answers and ok("data_safety.answers"):
        findings.append(Finding("data_safety.answers", "answers.no_template",
                                "data_safety.answers were given but data_safety.csv_path is not "
                                "set — export the Data Safety CSV from Play Console and point "
                                "csv_path at it; the answers fill that template"))
    media = sect("media")
    for image_type in _IMAGE_ORDER:
        if not ok(f"media.{image_type}"):
            continue
        v = media.get(image_type)
        paths = [v] if isinstance(v, str) else (v if isinstance(v, list) else [])
        paths = [x for x in paths if isinstance(x, str) and x]
        if len(paths) > IMAGE_MAX[image_type]:
            findings.append(Finding(f"media.{image_type}", "image.count",
                                    f"{len(paths)} files > max {IMAGE_MAX[image_type]}"))
        for x in paths:
            findings += image_findings(image_type, x)
    return findings


# What a pattern mismatch MEANS, per field — Pydantic's own text is the raw regex,
# which tells an operator nothing about what to type.
_PATTERN_HELP = {
    "app.package_name": "must look like com.company.app — two or more dot-separated parts, "
                        "each starting with a letter, using only letters, digits and _",
    "contact.email": "must be an email address, e.g. support@company.com",
    "app.app_id": "must be digits only — the number in the app's console URL (…/app/<id>/)",
}


def _readable(err: dict) -> str:
    field = ".".join(str(p) for p in err["loc"])
    if err.get("type") == "string_pattern_mismatch":
        return _PATTERN_HELP.get(field, "has an invalid format")
    if err.get("type") == "missing" or (
            err.get("type") == "string_too_short" and (err.get("ctx") or {}).get("min_length") == 1):
        return "is required"           # an empty form field arrives as "", not absent
    return err["msg"]


def validate_input(raw: dict, cfg: DeployConfig) -> PlayInput:
    raw_dict = raw if isinstance(raw, dict) else {}
    try:
        inp = PlayInput.model_validate(raw)
    except PydanticError as e:
        schema = [Finding(".".join(str(p) for p in err["loc"]) or "input", "schema", _readable(err))
                  for err in e.errors()]
        raise InputBlocked(schema + _value_findings(raw_dict, cfg, {f.field for f in schema})) from None

    findings = _value_findings(raw_dict, cfg, set())
    gap = data_safety_gap(inp)
    if gap:
        print(f"note: {gap}", file=sys.stderr)   # a warning, not a block: listing-only runs stay legal
    if findings:
        raise InputBlocked(findings)
    return inp


def load_input(path: str, cfg: DeployConfig) -> PlayInput:
    p = Path(path)
    if not p.is_file():
        raise InputBlocked([Finding("input", "missing", f"{path} does not exist")])
    try:
        raw = json.loads(p.read_text())
    except ValueError as e:
        raise InputBlocked([Finding("input", "not_json", str(e))]) from None
    return validate_input(raw, cfg)
