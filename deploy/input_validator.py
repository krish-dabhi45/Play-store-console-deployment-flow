"""Front gate: runs on the raw input file before any LLM call, so a bad input
costs zero LLM budget. It rejects; it never fixes or defaults. Every finding is
collected before raising InputBlocked."""
from __future__ import annotations

import csv
import io
import json
import struct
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



def validate_input(raw: dict, cfg: DeployConfig) -> PlayInput:
    try:
        inp = PlayInput.model_validate(raw)
    except PydanticError as e:
        raise InputBlocked([
            Finding(".".join(str(p) for p in err["loc"]) or "input", "schema", err["msg"])
            for err in e.errors()]) from None

    findings: list[Finding] = []
    r = inp.release
    if cfg.target_track and r.track != cfg.target_track:
        findings.append(Finding("release.track", "spec.track_mismatch",
                                f"input targets track {r.track!r} but PLAY_TARGET_TRACK "
                                f"pins {cfg.target_track!r}"))
    try:
        Release(version_codes=r.version_codes, status=r.status, user_fraction=r.user_fraction)
    except PydanticError as e:
        findings += [Finding("release.user_fraction", "release.rollout",
                             err["msg"].removeprefix("Value error, ")) for err in e.errors()]
    if r.aab_path:
        findings += bundle_findings(r.aab_path)
    if inp.data_safety.csv_path:
        findings += data_safety_findings(inp.data_safety.csv_path, inp.data_safety.answers)
    elif inp.data_safety.answers:
        findings.append(Finding("data_safety.answers", "answers.no_template",
                                "data_safety.answers were given but data_safety.csv_path is not "
                                "set — export the Data Safety CSV from Play Console and point "
                                "csv_path at it; the answers fill that template"))
    for image_type, paths in inp.media.by_type().items():
        if len(paths) > IMAGE_MAX[image_type]:
            findings.append(Finding(f"media.{image_type}", "image.count",
                                    f"{len(paths)} files > max {IMAGE_MAX[image_type]}"))
        for p in paths:
            findings += image_findings(image_type, p)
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
