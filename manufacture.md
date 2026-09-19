# Implementation guide — Play manufacture section (port of the ASC manufacture flow)

This file is written for **Claude Code** to execute. It ports the manufacture
flow of the App Store Connect pipeline (`/Users/mach/Research/Apps-store-connect-deployment-flow`,
commit `22521b4`) into this repo's `deploy/` package, adapted to what Google Play has.

**Every edit below has already been applied and tested.** On 2026-09-18 the
tasks were replayed, in order, on a clean copy of this repo at commit `9d1ad56`.
The suite was run after each task, and the result is the expected-result table
below. The final tree was compared file by file with the verified
implementation. If an edit does not apply exactly, the repo has changed since:
stop and report it.

---

## Rules for the implementing agent

1. **Work in** `/Users/mach/Research/Play-store-console-deployment-flow`.
2. **Before Task 1**, run `python3 -m pytest tests/deploy -q`. Expected last line:
   `95 passed, 1 skipped`. If it differs, stop and report. Do not start.
3. **Do the tasks in order, 1 → 8.** Each one leaves the suite green.
4. **How to apply an edit.** Each numbered step is one of:
   - **replace** — use the Edit tool with the OLD block as `old_string` and the
     NEW block as `new_string`, exactly as shown, whitespace included. The OLD
     block occurs exactly once in the file. If it occurs 0 or 2+ times, stop and report.
   - **delete** — Edit with the block as `old_string` and an empty `new_string`.
   - **append** — add the block at the end of the file. The file already ends
     with a newline; the block starts with two blank lines where Python needs them.
   - **create** — Write the file with exactly the content shown.
5. **After each task**, run `python3 -m pytest tests/deploy -q` and compare the
   passed/skipped counts with that task's **Check** line. If they differ, stop
   and report the failing test output. **Never edit a test to make it pass**, and
   never weaken an assertion.
6. **Do not**:
   - call NVIDIA, Google or any network API. Every test uses stub clients, and
     `tests/verify_llm_smoke.py` uses a local server on 127.0.0.1;
   - touch `playconsole/`, `tests/test_create_app.py`, `tests/test_app_content.py`,
     or anything under `deploy/executor/`;
   - add dependencies (everything here is stdlib or already in `requirements.txt`);
   - `git commit` or push, unless the user asks.
7. **Known baseline failures that are not yours.** `python3 -m pytest tests` (the
   whole tree) has 4 failures in `tests/test_create_app.py` before any change.
   `playconsole` code reads config fields `playconsole/config.py` does not
   define. Leave them alone; the scope here is `tests/deploy`.
8. **When done**, run the final verification at the end of this file and report
   its outputs to the user, verbatim.

---

## Context: what is being ported and why

### The ASC flow (source)

```
input.json
  │ Input Validator — BEFORE any LLM call          asc_pipeline/input_validator.py:16-71
  ▼
run_manufacture (LangGraph)                        asc_pipeline/generation/graph.py:103-129
  START ─┬─> agent1_content   LLM, whole listing, JSON
         ├─> agent3_privacy   LLM temp 0.0, classifier
         └─> normalizer       no LLM, pure transforms
  each node returns {"<key>": value} or {"findings": [...]}
  ─> aggregate: any finding → halt; else Submission (pydantic)   graph.py:59-100
  ▼
manufacture_stage: NvidiaError or findings → PipelineHalt        orchestrator.py:303-323
  ▼
output/<bundle>-<version>.json                                    __main__.py:200-215
```

The rules this port keeps, each stated in the ASC code:

1. A bad input costs zero LLM calls; the gate rejects and never defaults (`input_validator.py:1-3`).
2. Mechanical transforms are code, not agents (`field_normalizer.py:1-17`).
3. Agent = guardrail prompt + validator + repair loop (`prompts.py:1-10`).
4. Exhausted repair halts; it never defaults (`agent_loop.py:1-5`).
5. A trim never hides a field that ends up under its floor (`content_generator.py:321-331`).
6. Prompts are code: tests pin the prompt to the validator (`tests/test_prompt_contract.py`).
7. One stored result per app and version (`__main__.py:200-215`).

### Play facts the port relies on (verified 2026-09-18)

| Fact | Source |
|---|---|
| Writable listing fields: `title`, `shortDescription`, `fullDescription`, `video`; release notes are `LocalizedText{language,text}`; no keywords, subtitle, promotional text, review notes, copyright, rating or category field | `tests/deploy/androidpublisher_v3_discovery.json` (revision 20260916) |
| Title 30, short description 80, full description 4000 | [answer/9859152](https://support.google.com/googleplay/android-developer/answer/9859152) |
| Release notes "up to 500 Unicode characters per language" | [answer/9859348](https://support.google.com/googleplay/android-developer/answer/9859348) |
| Title may not contain ranking, price/promo or Play-program terms, ALL CAPS (unless brand), emoji, repeated special characters | [answer/9898842](https://support.google.com/googleplay/android-developer/answer/9898842) |
| Icon 512×512 32-bit PNG with alpha ≤1024 KB; feature graphic 1024×500 JPEG/24-bit PNG; phone screenshots 320–3840 px per side; tablet screenshots 1080–7680 px per side | [answer/9866151](https://support.google.com/googleplay/android-developer/answer/9866151) |
| Data Safety CSV = Google's questionnaire (columns `Question ID (machine readable)`, `Response (machine readable)`, `Response value`, `Answer requirement`, `Human-friendly question label`), template exported from Play Console | [answer/10787469](https://support.google.com/googleplay/android-developer/answer/10787469) |

### Defects in today's Play manufacture that the tasks fix (each reproduced)

| Defect | Fixed in |
|---|---|
| `cp .env.example .env` → every `deploy` command fails (`LLM_MAX_TOKENS` reads as `# output cap…`) | Task 1 |
| The shipped example halts `bundle.missing` only after 1 paid LLM call; `status: inProgress` without `user_fraction` likewise | Tasks 2, 5 |
| A bad input file → raw pydantic traceback, exit 1 | Tasks 2, 5 |
| A placeholder Data Safety CSV is posted first on every deploy; per the code's own comment Google rejects it | Task 3 |
| The model is never told the app's name, so it invents the brand in the title | Tasks 3, 5 |
| The title policy check misses popular, new, editor's choice, "cash back", "% off", "limited time", ALL CAPS, repeated special characters | Task 4 |
| A trimmed field can ship under its floor (87-char short description → 49 chars, floor 60, no finding) | Task 5 |
| Multi-locale failures and second-gate errors surface as separate, differently shaped errors | Task 5 |

### ASC pieces deliberately not ported

| ASC piece | Reason |
|---|---|
| keywords, subtitle, promotionalText, reviewNotes, ageRating, copyright, territories, price | no androidpublisher field (discovery doc) |
| purchase disclosure (`generation/disclosure.py`) | implements Apple Guideline 3.1.2; no equivalent Play rule was established |
| LangGraph | a flat fan-out + join; `asyncio.gather` + the node contract gives the same semantics with no new dependency |
| `KeyPool`, `name_ready` | Play makes one call per locale; the shell is created by `playconsole` before `deploy` runs |
| Agent-3 Privacy → Data Safety | blocked until the Console CSV template is exported; see "Out of scope" |
| exit codes 2/3/4/5 | Play's `deploy` already uses 3 = auth and 4 = declined; input and manufacture halts stay **2** |

## Expected test result after each task

| After | `python3 -m pytest tests/deploy -q` last line |
|---|---|
| baseline | `95 passed, 1 skipped` |
| Task 1 | `96 passed, 1 skipped` |
| Task 2 | `106 passed, 1 skipped` |
| Task 3 | `105 passed, 1 skipped` |
| Task 4 | `119 passed, 1 skipped` |
| Task 5 | `127 passed, 1 skipped` |
| Task 6 | `128 passed, 1 skipped` |
| Task 7 | `132 passed, 1 skipped` |
| Task 8 | `132 passed, 1 skipped` |

Timing (`in 0.3s`) varies; the passed/skipped counts must match exactly.

---

## Task 1 — Environment: `.env.example`, logging, LLM retry knobs

**Why.** `cp .env.example .env` currently breaks every `python -m deploy` command:
python-dotenv 1.2.2 reads `LLM_MAX_TOKENS=   # comment` as the value `# comment`,
and `load_config` fails with `int_parsing`. The CLI configures no logging, so the
repair loop's INFO lines never print. ASC reads `LLM_RETRY_BACKOFF_SECONDS` /
`LLM_RETRY_BACKOFF_CAP_SECONDS` (`asc_pipeline/config.py:87-88, 305-306`); Play
hardcodes them. ASC logging format: `asc_pipeline/__main__.py:714-715`.

**1. `.env.example` — replace:**

````ini
LLM_MAX_TOKENS=           # output cap; unset uses the model's default, which may truncate a full listing (a 4000-char description)
````

with:

````ini
# Output cap; unset uses the model's default, which may truncate a full listing (a 4000-char description).
LLM_MAX_TOKENS=
# HTTP retry backoff for the NVIDIA client: starts here, doubles per retry, capped.
LLM_RETRY_BACKOFF_SECONDS=2
LLM_RETRY_BACKOFF_CAP_SECONDS=30
````

**2. `deploy/config.py` — replace:**

````python
    llm_max_tokens: int | None = None       # output-token cap; unset = the model's own
                                            # default, which can truncate a full listing
````

with:

````python
    llm_max_tokens: int | None = None       # output-token cap; unset = the model's own
                                            # default, which can truncate a full listing
    llm_retry_backoff_seconds: float = 2.0
    llm_retry_backoff_cap_seconds: float = 30.0
````

**3. `deploy/config.py` — replace:**

````python
    "llm_max_tokens": "LLM_MAX_TOKENS",
}
````

with:

````python
    "llm_max_tokens": "LLM_MAX_TOKENS",
    "llm_retry_backoff_seconds": "LLM_RETRY_BACKOFF_SECONDS",
    "llm_retry_backoff_cap_seconds": "LLM_RETRY_BACKOFF_CAP_SECONDS",
}
````

**4. `deploy/manufacture.py` — replace:**

````python
                        request_timeout=cfg.llm_request_timeout,
                        max_tokens=cfg.llm_max_tokens)
````

with:

````python
                        request_timeout=cfg.llm_request_timeout,
                        max_tokens=cfg.llm_max_tokens,
                        retry_backoff_seconds=cfg.llm_retry_backoff_seconds,
                        retry_backoff_cap_seconds=cfg.llm_retry_backoff_cap_seconds)
````

**5. `deploy/cli.py` — replace:**

````python
import argparse
import json
import sys
````

with:

````python
import argparse
import json
import logging
import sys
````

**6. `deploy/cli.py` — replace:**

````python
def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
````

with:

````python
def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level="INFO", format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
````

**7. `tests/deploy/test_llm.py` — replace:**

````python
                       llm_temperature_content=0.3, llm_request_timeout=0, llm_max_tokens=4096)
    c = build_llm_client(cfg)
    try:
        assert c._url == "https://nim.example/v1/chat/completions"
        assert (c._api_key, c._model, c._temperature) == ("k-123", "vendor/m", 0.3)
        assert c._max_tokens == 4096 and c._http.timeout.read is None
````

with:

````python
                       llm_temperature_content=0.3, llm_request_timeout=0, llm_max_tokens=4096,
                       llm_retry_backoff_seconds=0.5, llm_retry_backoff_cap_seconds=4)
    c = build_llm_client(cfg)
    try:
        assert c._url == "https://nim.example/v1/chat/completions"
        assert (c._api_key, c._model, c._temperature) == ("k-123", "vendor/m", 0.3)
        assert c._max_tokens == 4096 and c._http.timeout.read is None
        assert (c._retry_backoff, c._retry_backoff_cap) == (0.5, 4)
````

**8. Create `tests/deploy/test_config.py`:**

````python
import shutil
from pathlib import Path

from deploy.config import load_config

ROOT = Path(__file__).parents[2]


def test_env_example_loads(tmp_path, monkeypatch):
    """`cp .env.example .env` must give a config that loads: python-dotenv reads
    `KEY=   # note` as the value '# note', so no empty key may carry an inline comment."""
    for k in ("LLM_MAX_TOKENS", "LLM_RETRY_BACKOFF_SECONDS", "LLM_RETRY_BACKOFF_CAP_SECONDS"):
        monkeypatch.delenv(k, raising=False)
    shutil.copy(ROOT / ".env.example", tmp_path / ".env")
    cfg = load_config(str(tmp_path / ".env"))
    assert cfg.llm_max_tokens is None
    assert (cfg.llm_retry_backoff_seconds, cfg.llm_retry_backoff_cap_seconds) == (2.0, 30.0)
````

**Check.** `python3 -m pytest tests/deploy -q` → `96 passed, 1 skipped`

---

## Task 2 — Halt types and the front gate (`deploy/input_validator.py`)

**Why.** ASC rule: a bad input costs zero LLM budget. The front gate rejects before any
call and never fixes or defaults (`asc_pipeline/input_validator.py:1-3, 16-71`).
Play today checks the bundle, images and rollout only after every locale has been
generated. The halt types are copied from `asc_pipeline/halt.py:20-44`. Image
rules come from Play Help answer/9866151 (fetched 2026-09-18): icon 512x512
32-bit PNG with alpha, ≤1024 KB; feature graphic 1024x500, JPEG or 24-bit PNG;
phone screenshots 320–3840 px per side; tablet screenshots 1080–7680 px per side.
The module is not wired into the CLI until Task 5.

**1. `deploy/errors.py` — replace:**

````python
TRANSIENT_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
````

with:

````python
from .listing_text import Finding

TRANSIENT_STATUSES = frozenset({408, 429, 500, 502, 503, 504})


class InputBlocked(Exception):
    """The front gate rejected the input file; no LLM call was made."""

    def __init__(self, findings: list[Finding]):
        self.findings = findings
        super().__init__("; ".join(f"{f.field}: {f.message}" for f in findings))


class PipelineHalt(Exception):
    """A stage halted for a human. Reasons are de-duplicated, order kept."""

    def __init__(self, stage: str, reasons: list[str]):
        self.stage = stage
        self.reasons = list(dict.fromkeys(reasons))
        if len(self.reasons) == 1:
            super().__init__(f"halt at {stage}: {self.reasons[0]}")
        else:
            numbered = "\n".join(f"  {i}. {r}" for i, r in enumerate(self.reasons, 1))
            super().__init__(f"halt at {stage} — {len(self.reasons)} blockers, "
                             f"fix them in this order:\n{numbered}")
````

**2. Create `deploy/input_validator.py`:**

````python
"""Front gate: runs on the raw input file before any LLM call, so a bad input
costs zero LLM budget. It rejects; it never fixes or defaults. Every finding is
collected before raising InputBlocked."""
from __future__ import annotations

import json
import struct
from pathlib import Path

from pydantic import ValidationError as PydanticError

from .config import DeployConfig
from .errors import InputBlocked
from .listing_text import Finding
from .spec import IMAGE_MAX, PlayInput, Release

_PNG, _JPEG = b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"
_PNG_RGB, _PNG_RGBA = 2, 6

# Play Console Help answer/9866151 (fetched 2026-09-18).
ICON_SIZE = (512, 512)
ICON_MAX_BYTES = 1024 * 1024
FEATURE_GRAPHIC_SIZE = (1024, 500)
SCREENSHOT_SIDES = {"phoneScreenshots": (320, 3840),
                    "sevenInchScreenshots": (1080, 7680),
                    "tenInchScreenshots": (1080, 7680)}


def image_info(data: bytes) -> tuple[str, int, int, int | None, int | None] | None:
    """(format, width, height, png bit depth, png colour type) from the file
    bytes; None if it is neither a PNG nor a JPEG with a readable size."""
    if data.startswith(_PNG) and data[12:16] == b"IHDR" and len(data) >= 26:
        width, height = struct.unpack(">II", data[16:24])
        return "png", width, height, data[24], data[25]
    if data.startswith(_JPEG):
        i = 2
        while i + 9 <= len(data):
            if data[i] != 0xFF:
                return None
            marker = data[i + 1]
            if marker == 0xFF:
                i += 1
                continue
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack(">HH", data[i + 5:i + 9])
                return "jpeg", width, height, None, None
            if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                i += 2
                continue
            (length,) = struct.unpack(">H", data[i + 2:i + 4])
            i += 2 + length
    return None


def _image_findings(image_type: str, path: str) -> list[Finding]:
    field = f"media.{image_type}"
    try:
        data = Path(path).read_bytes()
    except OSError:
        return [Finding(field, "image.missing", f"{path!r} does not exist")]
    info = image_info(data)
    if info is None:
        return [Finding(field, "image.format", f"{path!r} is not a PNG or JPEG")]
    fmt, w, h, depth, colour = info
    out = []
    if image_type == "icon":
        if (w, h) != ICON_SIZE:
            out.append(Finding(field, "image.dimensions", f"{path!r} is {w}x{h}; the icon must be 512x512"))
        if (fmt, depth, colour) != ("png", 8, _PNG_RGBA):
            out.append(Finding(field, "image.color",
                               f"{path!r}: the icon must be a 32-bit PNG with alpha (RGBA, 8 bits per channel)"))
        if len(data) > ICON_MAX_BYTES:
            out.append(Finding(field, "image.too_large",
                               f"{path!r} is {len(data)} bytes; the icon max is {ICON_MAX_BYTES}"))
        return out
    if image_type == "featureGraphic":
        if (w, h) != FEATURE_GRAPHIC_SIZE:
            out.append(Finding(field, "image.dimensions",
                               f"{path!r} is {w}x{h}; the feature graphic must be 1024x500"))
    else:
        lo, hi = SCREENSHOT_SIDES[image_type]
        if min(w, h) < lo or max(w, h) > hi:
            out.append(Finding(field, "image.dimensions",
                               f"{path!r} is {w}x{h}; each side must be {lo}-{hi} px"))
    if fmt == "png" and (depth, colour) != (8, _PNG_RGB):
        out.append(Finding(field, "image.color",
                           f"{path!r}: must be JPEG or a 24-bit PNG with no alpha (RGB, 8 bits per channel)"))
    return out


def validate_input(raw: dict, cfg: DeployConfig) -> PlayInput:
    try:
        inp = PlayInput.model_validate(raw)
    except PydanticError as e:
        raise InputBlocked([
            Finding(".".join(str(p) for p in err["loc"]) or "input", "schema", err["msg"])
            for err in e.errors()]) from None

    findings: list[Finding] = []
    if cfg.package_name and inp.app.package_name != cfg.package_name:
        findings.append(Finding("app.package_name", "spec.package_mismatch",
                                f"input targets {inp.app.package_name!r} but PLAY_PACKAGE_NAME "
                                f"pins {cfg.package_name!r}"))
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
    if r.aab_path and not Path(r.aab_path).is_file():
        findings.append(Finding("release.aab_path", "bundle.missing", f"{r.aab_path!r} does not exist"))
    for image_type, paths in inp.media.by_type().items():
        if len(paths) > IMAGE_MAX[image_type]:
            findings.append(Finding(f"media.{image_type}", "image.count",
                                    f"{len(paths)} files > max {IMAGE_MAX[image_type]}"))
        for p in paths:
            findings += _image_findings(image_type, p)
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
````

**3. Create `tests/deploy/test_input_validator.py`:**

````python
"""Front gate: every check runs before any LLM call, and every finding is reported."""
import json
import struct
from pathlib import Path

import pytest

from deploy.config import DeployConfig
from deploy.errors import InputBlocked
from deploy.input_validator import image_info, load_input, validate_input

EXAMPLE = Path(__file__).parents[2] / "examples" / "relay-habit-tracker.play.json"


def png(w, h, colour=2, depth=8):
    ihdr = struct.pack(">IIBBBBB", w, h, depth, colour, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\0\0\0\0"


def jpeg(w, h):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0" + b"\1\1\0\0\1\0\1\0\0"
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\1\x11\0"
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


@pytest.fixture
def raw(tmp_path):
    aab = tmp_path / "app-release.aab"
    aab.write_bytes(b"aab")
    r = json.loads(EXAMPLE.read_text())
    r["release"]["aab_path"] = str(aab)
    return r


def blocked(raw, cfg=None) -> dict[str, str]:
    with pytest.raises(InputBlocked) as e:
        validate_input(raw, cfg or DeployConfig())
    return {f.code: f.field for f in e.value.findings}


def test_valid_example_passes(raw):
    assert validate_input(raw, DeployConfig()).app.package_name == "bz.relay.app"


def test_schema_error_is_a_finding_not_a_traceback(raw):
    raw["app"]["unknown"] = "x"
    assert blocked(raw) == {"schema": "app.unknown"}


def test_missing_file_and_bad_json_are_findings(tmp_path):
    with pytest.raises(InputBlocked, match="does not exist"):
        load_input(str(tmp_path / "nope.json"), DeployConfig())
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    with pytest.raises(InputBlocked) as e:
        load_input(str(bad), DeployConfig())
    assert e.value.findings[0].code == "not_json"


def test_in_progress_without_fraction_is_blocked(raw):
    raw["release"]["status"] = "inProgress"
    assert blocked(raw) == {"release.rollout": "release.user_fraction"}


def test_safety_pins_are_checked(raw):
    codes = blocked(raw, DeployConfig(package_name="com.other.app", target_track="beta"))
    assert codes == {"spec.package_mismatch": "app.package_name", "spec.track_mismatch": "release.track"}


def test_icon_must_be_512_rgba_png(raw, tmp_path):
    good, small, rgb = tmp_path / "i.png", tmp_path / "s.png", tmp_path / "r.png"
    good.write_bytes(png(512, 512, colour=6))
    small.write_bytes(png(256, 256, colour=6))
    rgb.write_bytes(png(512, 512, colour=2))
    raw["media"]["icon"] = str(good)
    validate_input(raw, DeployConfig())
    raw["media"]["icon"] = str(small)
    assert blocked(raw) == {"image.dimensions": "media.icon"}
    raw["media"]["icon"] = str(rgb)
    assert blocked(raw) == {"image.color": "media.icon"}


def test_screenshot_with_alpha_is_blocked(raw, tmp_path):
    shot = tmp_path / "s.png"
    shot.write_bytes(png(1080, 1920, colour=6))
    raw["media"]["phoneScreenshots"] = [str(shot)]
    assert blocked(raw) == {"image.color": "media.phoneScreenshots"}


def test_screenshot_sides_and_jpeg_size_are_read(raw, tmp_path):
    ok, tiny = tmp_path / "ok.jpg", tmp_path / "tiny.jpg"
    ok.write_bytes(jpeg(1080, 1920))
    tiny.write_bytes(jpeg(200, 400))
    assert image_info(ok.read_bytes()) == ("jpeg", 1080, 1920, None, None)
    raw["media"]["phoneScreenshots"] = [str(ok)]
    validate_input(raw, DeployConfig())
    raw["media"]["phoneScreenshots"] = [str(tiny)]
    assert blocked(raw) == {"image.dimensions": "media.phoneScreenshots"}


def test_feature_graphic_must_be_1024x500(raw, tmp_path):
    fg = tmp_path / "fg.jpg"
    fg.write_bytes(jpeg(1024, 512))
    raw["media"]["featureGraphic"] = str(fg)
    assert blocked(raw) == {"image.dimensions": "media.featureGraphic"}


def test_every_finding_is_reported_not_just_the_first(raw, tmp_path):
    raw["release"]["aab_path"] = "build/nope.aab"
    raw["release"]["status"] = "inProgress"
    raw["media"]["icon"] = str(tmp_path / "missing.png")
    txt = tmp_path / "shot.png"
    txt.write_text("not an image")
    raw["media"]["phoneScreenshots"] = [str(txt)]
    assert set(blocked(raw)) == {"bundle.missing", "release.rollout", "image.missing", "image.format"}
````

**Check.** `python3 -m pytest tests/deploy -q` → `106 passed, 1 skipped`

---

## Task 3 — Spec: registered app name, Data Safety off until mapped

**Why.** `PlayInput.app` has no name, so the model invents the title's brand; ASC carries
`app.name` (`asc_pipeline/raw_input.py:68`, max 30). `DeploymentSpec.app_name` is
a passthrough (like ASC `Submission.bundle_id`), never pushed, used by
`title_rules` in Task 4. The Data Safety CSV is a placeholder that the code's own
comment says Google rejects. `deploy` posts it before any edit op
(`deploy/executor/apply.py:121-129`), so a manufactured spec cannot deploy.
Setting `data_safety` to `None` makes `make_plan` skip that op
(`deploy/executor/plan.py:63`). The real mapping needs the CSV template exported
from Play Console (App content → Data safety → Export to CSV). It is out of
scope here.

**1. `deploy/spec.py` — replace:**

````python
    package_name: str = Field(min_length=1)
    aab_path: str | None = None
    details: AppDetails
````

with:

````python
    package_name: str = Field(min_length=1)
    app_name: str = ""   # passthrough from PlayInput.app.name; never pushed, used by title_rules
    aab_path: str | None = None
    details: AppDetails
````

**2. `deploy/spec.py` — replace:**

````python
    track: TrackSpec
    data_safety: DataSafety
````

with:

````python
    track: TrackSpec
    data_safety: DataSafety | None = None   # None until the Console CSV template is mapped
````

**3. `deploy/spec.py` — replace:**

````python
    package_name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$")
    default_locale
````

with:

````python
    package_name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$")
    name: str = Field(default="", max_length=30)   # the name the app shell was created with
    default_locale
````

**4. `deploy/manufacture.py` — replace:**

````python
      rollout, images, Data Safety CSV — copied from the input file, never generated.
````

with:

````python
      rollout, images — copied from the input file, never generated. Data Safety
      is left None until the Play Console CSV template is mapped.
````

**5. `deploy/manufacture.py` — replace:**

````python
import asyncio
import csv
import io
````

with:

````python
import asyncio
````

**6. `deploy/manufacture.py` — replace:**

````python
    AppDetails,
    DataCollectionFact,
    DataSafety,
    DeploymentSpec,
````

with:

````python
    AppDetails,
    DeploymentSpec,
````

**7. `deploy/manufacture.py` — delete this block** (it occurs exactly once):

````python
# ponytail: lossless placeholder, NOT Google's schema. Google's CSV (Help Center
# 10787469) is a fixed questionnaire keyed by Google question ids (columns:
# Question ID, Response, Response value, Answer requirement, label); mapping
# facts onto those ids needs the template exported from Play Console (App
# content -> Data safety -> Export to CSV). Until then Google rejects this CSV
# (400 -> DATA_REJECTED -> halt, nothing changed) instead of accepting a wrong
# legal declaration.
DATA_SAFETY_CSV_HEADER = "data_type,collected,shared,purpose,optional"
````

**8. `deploy/manufacture.py` — delete this block** (it occurs exactly once):

````python
def render_data_safety_csv(facts: list[DataCollectionFact]) -> str:
    """Pure function: facts -> CSV text, one row per fact, verbatim (PRD §9.5b)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(DATA_SAFETY_CSV_HEADER.split(","))
    for f in facts:
        w.writerow([f.data_type, str(f.collected).upper(), str(f.shared).upper(),
                    "|".join(f.purpose), str(f.optional).upper()])
    return buf.getvalue()
````

**9. `deploy/manufacture.py` — replace:**

````python
        package_name=inp.app.package_name,
        aab_path=r.aab_path,
````

with:

````python
        package_name=inp.app.package_name,
        app_name=inp.app.name,
        aab_path=r.aab_path,
````

**10. `deploy/manufacture.py` — replace:**

````python
            release_notes={loc: p["whatsNew"] for loc, p in prose.items() if p["whatsNew"]})),
        data_safety=DataSafety(safety_labels_csv=render_data_safety_csv(inp.data_safety.collected)),
    )
````

with:

````python
            release_notes={loc: p["whatsNew"] for loc, p in prose.items() if p["whatsNew"]})),
    )
````

**11. `tests/deploy/conftest.py` — replace:**

````python
from deploy.manufacture import render_data_safety_csv
from deploy.spec import (AppDetails, DataCollectionFact, DataSafety, DeploymentSpec, Listing,
                         Release, TrackSpec)
````

with:

````python
from deploy.spec import AppDetails, DataSafety, DeploymentSpec, Listing, Release, TrackSpec
````

**12. `tests/deploy/conftest.py` — replace:**

````python
    facts = [DataCollectionFact(data_type="App interactions", collected=True, shared=False,
                                purpose=["Analytics"], optional=False)]
    release =
````

with:

````python
    release =
````

**13. `tests/deploy/conftest.py` — replace:**

````python
        data_safety=DataSafety(safety_labels_csv=render_data_safety_csv(facts)),
````

with:

````python
        data_safety=DataSafety(safety_labels_csv="data_type,collected\nApp interactions,TRUE\n"),
````

**14. `tests/deploy/test_spec.py` — replace:**

````python
from deploy.manufacture import render_data_safety_csv
from deploy.spec import AppDetails, DataCollectionFact, DataSafety, Listing, Release
````

with:

````python
from deploy.spec import AppDetails, DataSafety, Listing, Release
````

**15. `tests/deploy/test_spec.py` — delete this block** (it occurs exactly once):

````python
def test_data_safety_csv_is_verbatim_facts():
    facts = [DataCollectionFact(data_type="Email, address", collected=True, shared=True,
                                purpose=["Account", "Analytics"], optional=True)]
    assert render_data_safety_csv(facts) == ('data_type,collected,shared,purpose,optional\n'
                                             '"Email, address",TRUE,TRUE,Account|Analytics,TRUE\n')
````

**16. `tests/deploy/test_manufacture.py` — replace:**

````python
    assert spec.data_safety.safety_labels_csv.splitlines()[1] == (
        "Other user-generated content,TRUE,FALSE,App functionality,FALSE")
````

with:

````python
    assert spec.data_safety is None                     # until the Console CSV template is mapped
````

**17. `tests/verify_llm_smoke.py` — replace:**

````python
    assert spec["data_safety"]["safety_labels_csv"].splitlines()[0] == (
        "data_type,collected,shared,purpose,optional")
````

with:

````python
    assert spec["data_safety"] is None
````

**Check.** `python3 -m pytest tests/deploy -q` → `105 passed, 1 skipped`

---

## Task 4 — Title policy to the letter of the Metadata policy

**Why.** Play Help answer/9898842 (fetched 2026-09-18) bars these in the title: ranking
terms ("App of the year", "#1", "Best of Play", "Popular"), price/promo terms
("10% off", "$50 cash back", "free for limited time only"), Play-program terms
("Editor's choice", "New"), ALL CAPS unless part of the brand name, emoji, and
repeated special characters. Today's `_TITLE_PROMO` misses popular, new, editor's
choice, "cash back" with a space, "% off" and "limited time", and there is no
caps or repeated-character rule. The registered name is exempt, so
"New York Transit" is not rejected as a promo (the same idea as ASC's
`_CONCRETE_DESPITE_ROOT`, `asc_pipeline/validators/semantic.py:322`).

**1. `deploy/validate.py` — replace:**

````python
# Play Metadata policy: no store-performance, ranking or price/promo claims in
# the title. [VERIFY vs the current policy page before widening or narrowing.]
_TITLE_PROMO = re.compile(
    r"(?i)(?<!\w)(best|top|#\s?1|number\s?(one|1)|free|sale|discount|cashback|"
    r"app of the year|million downloads)(?!\w)")
````

with:

````python
# Play Metadata policy, answer/9898842 (fetched 2026-09-18): no ranking, price,
# promotional or Play-program terms in the title.
_TITLE_PROMO = re.compile(
    r"(?i)(?<!\w)(best|top|#\s?1|number\s?(one|1)|popular|new|editor'?s\s?choice|"
    r"free|sale|discount|cash\s?back|\d+\s?%\s?off|limited\s+time|"
    r"app of the year|million downloads)(?!\w)")
_REPEATED_SPECIAL = re.compile(r"([^\w\s])\1")
````

**2. `deploy/validate.py` — replace:**

````python
def title_rules(title: str) -> list[ValidationError]:
    errors = []
    m = _TITLE_PROMO.search(title)
    if m:
        errors.append(ValidationError(
            "listing.title.promo_term",
            f"title {title!r} contains {m.group(0)!r} — Play's metadata policy bars "
            f"ranking/price/promo claims in the title"))
    if _EMOJI
````

with:

````python
def title_rules(title: str, brand: str = "") -> list[ValidationError]:
    """The registered app name (`brand`) is exempt from the term, caps and
    special-character rules: "New York Transit" is a name, not a promo."""
    errors = []
    rest = re.sub(re.escape(brand.strip()), " ", title, flags=re.I) if brand.strip() else title
    m = _TITLE_PROMO.search(rest)
    if m:
        errors.append(ValidationError(
            "listing.title.promo_term",
            f"title {title!r} contains {m.group(0)!r} — Play's metadata policy bars "
            f"ranking/price/promo claims in the title"))
    m = _REPEATED_SPECIAL.search(rest)
    if m:
        errors.append(ValidationError(
            "listing.title.repeated_special",
            f"title {title!r} repeats the special character {m.group(0)!r}"))
    letters = [c for c in rest if c.isalpha()]
    if len(letters) >= 4 and all(c.isupper() for c in letters):
        errors.append(ValidationError(
            "listing.title.all_caps",
            f"title {title!r} is in ALL CAPS; only the registered app name may be"))
    if _EMOJI
````

**3. `deploy/validate.py` — replace:**

````python
        errors += title_rules(listing.title)
````

with:

````python
        errors += title_rules(listing.title, spec.app_name)
````

**4. `deploy/manufacture.py` — replace:**

````python
3.  **Play Metadata Policy:** The title contains no ranking, price or promotional term (best, top, #1, free, sale, discount) and no emoji. No emoji anywhere. No keyword lists or repeated keywords - Play treats them as spam.
````

with:

````python
3.  **Play Metadata Policy:** The title contains no ranking, price or promotional term (best, top, #1, popular, new, free, sale, discount, cash back, 10% off, limited time, editor's choice, app of the year), no ALL CAPS unless it is the app's registered name, no repeated special characters (!!, **) and no emoji. No emoji anywhere. No keyword lists or repeated keywords, and no unattributed or anonymous user testimonials - Play treats them as spam.
````

**5. `tests/deploy/test_spec.py` — append at the end of the file:**

````python
@pytest.mark.parametrize("title", [
    "Best Habit Tracker", "Top Habit Tracker", "#1 Habit Tracker", "Popular Habit Tracker",
    "New Habit Tracker", "Editor's Choice Habits", "Free Habit Tracker", "Habit Tracker Sale",
    "Habits 10% Off", "Habits Cash Back", "Habits Limited Time", "Habits App of the Year"])
def test_each_policy_term_is_rejected(title):
    from deploy.validate import title_rules
    assert [e.code for e in title_rules(title)] == ["listing.title.promo_term"]


def test_brand_word_is_exempt_from_the_policy_terms():
    from deploy.validate import title_rules
    assert title_rules("New York Transit: Subway Map", brand="New York Transit") == []
    assert [e.code for e in title_rules("New York Transit: Subway Map")] == ["listing.title.promo_term"]


def test_all_caps_and_repeated_specials_are_rejected_unless_the_name():
    from deploy.validate import title_rules
    assert [e.code for e in title_rules("HABIT TRACKER")] == ["listing.title.all_caps"]
    assert title_rules("NASA: Space Photos", brand="NASA") == []
    assert [e.code for e in title_rules("Habits!! Tracker")] == ["listing.title.repeated_special"]
    assert title_rules("C++ Tutor: Learn Code", brand="C++ Tutor") == []
````

**Check.** `python3 -m pytest tests/deploy -q` → `119 passed, 1 skipped`

---

## Task 5 — Content node, one halt for every node, front gate wired, stored output

**Why.** This ports the ASC node contract and join. Each node returns `{"content": ...}` or
`{"findings": [...]}`, and the join turns every finding from every node into one
`PipelineHalt` (`asc_pipeline/generation/graph.py:59-100`,
`asc_pipeline/orchestrator.py:303-323`). An `NvidiaError` becomes
`PipelineHalt("manufacture", ["LLM call failed: ..."])`. Second-gate errors join
the same halt. It also adds:
- the registered-name prompt line (ASC `content_generator.py:55-66`);
- `trimmed_below_floor` (ASC `content_generator.py:321-331`). Reproduced gap: an
  87-char two-sentence short description trims to 49 chars, under the 60 floor,
  with no finding;
- the CLI running the front gate, so a bad input makes **zero** LLM calls;
- output stored at `output/<package>-<first version code>.json`, anchored to the
  repo (ASC `config.OUTPUT_DIR`, `__main__.py:200-215`).
`ManufactureError` is deleted. Exit code stays 2 for input and manufacture halts,
because Play's `deploy` already uses 3 = auth and 4 = declined.

**1. `deploy/config.py` — replace:**

````python
_TRACKS = {"internal", "alpha", "beta", "production"}
````

with:

````python
_TRACKS = {"internal", "alpha", "beta", "production"}
OUTPUT_DIR = Path(__file__).resolve().parents[1] / "output"   # repo-anchored, not cwd
````

**2. `.gitignore` — replace:**

````gitignore
spec.json
````

with:

````gitignore
spec.json
output/
````

**3. `deploy/manufacture.py` — replace:**

````python
from .config import DeployConfig
````

with:

````python
from .config import OUTPUT_DIR, DeployConfig
from .errors import PipelineHalt
````

**4. `deploy/manufacture.py` — replace:**

````python
from .llm import NvidiaClient
````

with:

````python
from .llm import NvidiaClient, NvidiaError
````

**5. `deploy/manufacture.py` — replace:**

````python
from .validate import title_rules, validate_spec
````

with:

````python
from .validate import ValidationHalt, title_rules, validate_spec
````

**6. `deploy/manufacture.py` — delete this block** (it occurs exactly once):

````python
class ManufactureError(RuntimeError):
    pass
````

**7. `deploy/manufacture.py` — replace:**

````python
    c = inp.concept
    lines = [f"Locale: {locale} - write every field in this locale's language.",
             f"App pitch: {c.pitch}"]
````

with:

````python
    c = inp.concept
    lines = [f"Locale: {locale} - write every field in this locale's language."]
    if inp.app.name.strip():
        lines.append(f"The app's registered name is '{inp.app.name.strip()}' - the title must "
                     f"contain it; add the strongest search term a user would actually type.")
    lines.append(f"App pitch: {c.pitch}")
````

**8. `deploy/manufacture.py` — replace:**

````python
    trimmed = set()
    for key in _TRIMMABLE:
        fitted = fit_text_to_char_limit(data[key], _FIELDS[key])
        if fitted != data[key]:
            trimmed.add(key)
        data[key] = fitted
````

with:

````python
    trimmed: dict[str, int] = {}          # field -> length the model wrote, before the cut
    for key in _TRIMMABLE:
        fitted = fit_text_to_char_limit(data[key], _FIELDS[key])
        if fitted != data[key]:
            trimmed[key] = len(data[key])
        data[key] = fitted
````

**9. `deploy/manufacture.py` — replace:**

````python
        if key in _FLOORS and key not in trimmed and data[key].strip():
            findings += check_budget_use(field, data[key], _FLOORS[key], cap)
    findings += [Finding("listing.title", e.code, e.message) for e in title_rules(data["title"])]
    return data, findings
````

with:

````python
        if key in _FLOORS and data[key].strip():
            floor = _FLOORS[key]
            if key not in trimmed:
                findings += check_budget_use(field, data[key], floor, cap)
            elif len(data[key]) < floor:
                findings.append(Finding(
                    field, "trimmed_below_floor",
                    f"{trimmed[key]} chars was over the {cap} cap, and trimming it at a sentence "
                    f"or word boundary left only {len(data[key])} - under the {floor} minimum. "
                    f"Write it between {floor} and {cap} characters so nothing is cut"))
    brand = inp.app.name.strip()
    if brand and data["title"].strip() and brand.lower() not in data["title"].lower():
        findings.append(Finding("listing.title", "name_missing",
                                f"the title must contain the app's registered name {brand!r}"))
    findings += [Finding("listing.title", e.code, e.message) for e in title_rules(data["title"], brand)]
    return data, findings
````

**10. `deploy/manufacture.py` — replace:**

````python
async def _one_locale(client, cfg: DeployConfig, inp: PlayInput, locale: str):
    return locale, await run_agent(
        client, f"play_content[{locale}]", PLAY_CONTENT, build_user(inp, locale),
        cfg.llm_temperature_content, cfg.llm_max_attempts, lambda d: validate_listing(d, inp))
````

with:

````python
async def content_node(client, cfg: DeployConfig, inp: PlayInput, locale: str) -> dict:
    """One locale's listing: {"content": {...}} or {"findings": [...]}, never a default."""
    value, feedback = await run_agent(
        client, f"play_content[{locale}]", PLAY_CONTENT, build_user(inp, locale),
        cfg.llm_temperature_content, cfg.llm_max_attempts, lambda d: validate_listing(d, inp))
    if value is None:
        return {"findings": [Finding(f"listing[{locale}]", "repair_exhausted", feedback or "")]}
    return {"content": value}
````

**11. `deploy/manufacture.py` — replace:**

````python
async def manufacture_async(cfg: DeployConfig, inp: PlayInput, client) -> DeploymentSpec:
    results = await asyncio.gather(*(_one_locale(client, cfg, inp, loc) for loc in inp.all_locales))
    failed = {loc: fb for loc, (value, fb) in results if value is None}
    if failed:
        raise ManufactureError("; ".join(f"[{loc}] repair loop exhausted: {fb}" for loc, fb in failed.items()))
    try:
        spec = assemble(inp, {loc: value for loc, (value, _) in results})
    except PydanticError as e:
        raise ManufactureError(f"manufactured spec failed the schema: {e}") from e
    validate_spec(cfg, spec)  # second gate (PRD §9.4)
    return spec
````

with:

````python
async def manufacture_async(cfg: DeployConfig, inp: PlayInput, client) -> DeploymentSpec:
    """Fan out one content node per locale, then join: every finding from every
    node ends in ONE PipelineHalt; otherwise assemble + the second gate."""
    locales = inp.all_locales
    try:
        outs = await asyncio.gather(*(content_node(client, cfg, inp, loc) for loc in locales))
    except NvidiaError as e:
        raise PipelineHalt("manufacture", [f"LLM call failed: {e}"]) from e
    findings = [f for out in outs for f in out.get("findings", [])]
    if findings:
        raise PipelineHalt("manufacture", [f"{f.field}: {f.message}" for f in findings])
    try:
        spec = assemble(inp, {loc: out["content"] for loc, out in zip(locales, outs)})
    except PydanticError as e:
        raise PipelineHalt("manufacture", [f"spec: {e}"]) from e
    try:
        validate_spec(cfg, spec)
    except ValidationHalt as e:
        raise PipelineHalt("manufacture", [f"{err.code}: {err.message}" for err in e.errors]) from e
    return spec


def default_out(spec: DeploymentSpec):
    return OUTPUT_DIR / f"{spec.package_name}-{spec.track.release.version_codes[0]}.json"
````

**12. `deploy/manufacture.py` — replace:**

````python
    if not cfg.nvidia_api_key:
        raise ManufactureError("NVIDIA_API_KEY is empty - manufacture runs on NVIDIA. Set it in .env.")
    if not cfg.nvidia_model or cfg.nvidia_model == "Your_Model_Here":
        raise ManufactureError(f"NVIDIA_MODEL is not set (got {cfg.nvidia_model!r}). Set it in .env.")
````

with:

````python
    if not cfg.nvidia_api_key:
        raise PipelineHalt("manufacture", ["NVIDIA_API_KEY is empty - manufacture runs on NVIDIA. Set it in .env."])
    if not cfg.nvidia_model or cfg.nvidia_model == "Your_Model_Here":
        raise PipelineHalt("manufacture", [f"NVIDIA_MODEL is not set (got {cfg.nvidia_model!r}). Set it in .env."])
````

**13. `deploy/cli.py` — replace:**

````python
import logging
import sys
````

with:

````python
import logging
import sys
from pathlib import Path
````

**14. `deploy/cli.py` — replace:**

````python
from .errors import ErrorClass, classify
````

with:

````python
from .errors import ErrorClass, InputBlocked, PipelineHalt, classify
````

**15. `deploy/cli.py` — replace:**

````python
from .spec import DeploymentSpec, PlayInput
````

with:

````python
from .input_validator import load_input
from .spec import DeploymentSpec
````

**16. `deploy/cli.py` — replace:**

````python
def cmd_manufacture(a: argparse.Namespace) -> int:
    from .llm import NvidiaError                            # lazy: pulls in httpx
    from .manufacture import ManufactureError, manufacture

    cfg = load_config(a.env)
    with open(a.input) as f:
        inp = PlayInput.model_validate_json(f.read())
    try:
        spec = manufacture(cfg, inp)
    except ValidationHalt as e:
        for err in e.errors:
            print(f"error: {err.code}: {err.message}", file=sys.stderr)
        return 2
    except ManufactureError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except NvidiaError as e:
        # bad key, wrong model id, rate limit outlasting the retries, truncation:
        # nothing was written, so this halts like any other data problem.
        print(f"error: LLM: {e}", file=sys.stderr)
        return 2
    with open(a.out, "w") as f:
        f.write(spec.model_dump_json(indent=2))
    print(a.out)
    return 0
````

with:

````python
def _print_blocked(e: InputBlocked) -> int:
    for f in e.findings:
        print(f"INPUT BLOCKED {f.field}: {f.message}", file=sys.stderr)
    return 2


def _print_halt(e: PipelineHalt) -> int:
    for r in e.reasons:
        print(f"{e.stage.upper()} HALT: {r}", file=sys.stderr)
    return 2


def cmd_manufacture(a: argparse.Namespace) -> int:
    from .manufacture import default_out, manufacture       # lazy: pulls in httpx

    cfg = load_config(a.env)
    try:
        spec = manufacture(cfg, load_input(a.input, cfg))
    except InputBlocked as e:
        return _print_blocked(e)
    except PipelineHalt as e:
        return _print_halt(e)
    out = Path(a.out) if a.out else default_out(spec)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(spec.model_dump_json(indent=2) + "\n")
    logging.getLogger(__name__).info("spec stored: %s", out)
    print(out)
    return 0
````

**17. `deploy/cli.py` — replace:**

````python
    m.add_argument("--out", default="spec.json")
````

with:

````python
    m.add_argument("--out", help="default: output/<package>-<first version code>.json in the repo")
````

**18. `tests/deploy/test_manufacture.py` — replace:**

````python
from deploy.manufacture import (PLAY_CONTENT, ManufactureError, build_llm_client, build_user,
                                manufacture)
````

with:

````python
from deploy.errors import PipelineHalt
from deploy.manufacture import PLAY_CONTENT, build_llm_client, build_user, manufacture
````

**19. `tests/deploy/test_manufacture.py` — replace:**

````python
    with pytest.raises(ManufactureError, match=r"\[en-US\] repair loop exhausted"):
````

with:

````python
    with pytest.raises(PipelineHalt, match=r"listing\[en-US\]: "):
````

**20. `tests/deploy/test_manufacture.py` — replace:**

````python
    with pytest.raises(ManufactureError, match=msg):
````

with:

````python
    with pytest.raises(PipelineHalt, match=msg):
````

**21. `tests/deploy/test_llm.py` — replace:**

````python
def test_manufacture_cli_reports_an_llm_failure_instead_of_a_traceback(tmp_path, monkeypatch, capsys):
    """A bad key/model surfaces as NvidiaError; the CLI must print it and exit 2."""
    import deploy.cli as cli
    from deploy.llm import NvidiaError as _NvidiaError

    inp = tmp_path / "in.json"
    inp.write_text((EXAMPLE_PATH).read_text())

    def boom(cfg, parsed_input):
        raise _NvidiaError("NVIDIA 401: b'{\"detail\":\"invalid api key\"}'")
    monkeypatch.setattr(cli, "load_config", lambda env: __import__(
        "deploy.config", fromlist=["DeployConfig"]).DeployConfig())
    monkeypatch.setattr("deploy.manufacture.manufacture", boom)
    out = tmp_path / "spec.json"
    code = cli.main(["manufacture", "--input", str(inp), "--out", str(out)])
    err = capsys.readouterr().err
    assert code == 2 and not out.exists()
    assert err.startswith("error: LLM:") and "invalid api key" in err
````

with:

````python
def test_manufacture_cli_reports_an_llm_failure_instead_of_a_traceback(tmp_path, monkeypatch, capsys):
    """A bad key/model surfaces as NvidiaError inside a node; the CLI prints one
    MANUFACTURE HALT line and exits 2, writing nothing."""
    import deploy.cli as cli
    from deploy.config import DeployConfig
    from deploy.llm import NvidiaError as _NvidiaError

    aab = tmp_path / "app-release.aab"
    aab.write_bytes(b"aab")
    raw = json.loads(EXAMPLE_PATH.read_text())
    raw["release"]["aab_path"] = str(aab)
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps(raw))

    class Boom:
        async def generate(self, *a, **k):
            raise _NvidiaError("NVIDIA 401: b'{\"detail\":\"invalid api key\"}'")

        async def aclose(self):
            pass
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig())
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: Boom())
    out = tmp_path / "spec.json"
    code = cli.main(["manufacture", "--input", str(inp), "--out", str(out)])
    err = capsys.readouterr().err
    assert code == 2 and not out.exists()
    assert "MANUFACTURE HALT: LLM call failed: NVIDIA 401" in err and "invalid api key" in err
````

**22. `tests/deploy/test_manufacture.py` — append at the end of the file:**

````python
# ------------------------------------------------------------------ registered app name

def test_prompt_carries_the_registered_name(inp):
    named = inp.model_copy(update={"app": inp.app.model_copy(update={"name": "Relay"})})
    lines = build_user(named, "en-US").splitlines()
    assert lines[1] == ("The app's registered name is 'Relay' - the title must contain it; "
                        "add the strongest search term a user would actually type.")


def test_empty_name_keeps_the_prompt_unchanged(inp):
    assert build_user(inp, "en-US").splitlines()[1].startswith("App pitch: ")


def test_title_without_the_registered_name_regenerates(cfg, inp):
    named = inp.model_copy(update={"app": inp.app.model_copy(update={"name": "Relay"})})
    llm = ScriptedLLM({**GOOD, "title": "Habit Tracker: Streaks & Skips"}, GOOD)
    spec = manufacture(cfg, named, client=llm)
    assert "must contain the app's registered name 'Relay'" in llm.calls[1]["feedback"]
    assert spec.app_name == "Relay"


# ------------------------------------------------------------------ trim + floor

def test_trimmed_short_description_under_floor_regenerates(cfg, inp):
    short = "Tick a habit done or skip it with a reason today. Streaks survive skips but not misses."
    llm = ScriptedLLM({**GOOD, "shortDescription": short}, GOOD)
    manufacture(cfg, inp, client=llm)
    fb = llm.calls[1]["feedback"]
    assert "listing.shortDescription: 87 chars was over the 80 cap" in fb
    assert "left only 49 - under the 60 minimum" in fb


# ------------------------------------------------------------------ one halt for every node

def test_two_failing_locales_are_both_named_in_one_halt(cfg, inp):
    multi = inp.model_copy(update={"app": inp.app.model_copy(update={"locales": ["de-DE"]})})
    bad = {**GOOD, "title": "x"}
    with pytest.raises(PipelineHalt) as e:
        manufacture(DeployConfig(llm_max_attempts=1), multi, client=ScriptedLLM(bad, bad))
    assert [r.split(":")[0] for r in e.value.reasons] == ["listing[en-US]", "listing[de-DE]"]


def test_second_gate_errors_join_the_same_halt(inp):
    pinned = DeployConfig(llm_max_attempts=1, package_name="com.other.app")
    with pytest.raises(PipelineHalt) as e:
        manufacture(pinned, inp, client=ScriptedLLM(GOOD))
    assert e.value.stage == "manufacture"
    assert e.value.reasons[0].startswith("spec.package_mismatch: ")


# ------------------------------------------------------------------ CLI

class CountingClient(ScriptedLLM):
    async def aclose(self):
        pass


def _cli_input(tmp_path, inp) -> str:
    path = tmp_path / "in.json"
    path.write_text(inp.model_dump_json())
    return str(path)


def test_cli_blocks_a_missing_aab_with_zero_llm_calls(tmp_path, inp, monkeypatch, capsys):
    import deploy.cli as cli
    llm = CountingClient()
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig())
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: llm)
    bad = inp.model_copy(update={"release": inp.release.model_copy(update={"aab_path": "build/nope.aab"})})
    code = cli.main(["manufacture", "--input", _cli_input(tmp_path, bad)])
    assert code == 2 and llm.calls == []
    assert "INPUT BLOCKED release.aab_path: 'build/nope.aab' does not exist" in capsys.readouterr().err


def test_cli_stores_spec_under_output_by_package_and_version(tmp_path, inp, monkeypatch, capsys):
    import deploy.cli as cli
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig())
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: CountingClient(GOOD))
    monkeypatch.setattr("deploy.manufacture.OUTPUT_DIR", tmp_path / "output")
    assert cli.main(["manufacture", "--input", _cli_input(tmp_path, inp)]) == 0
    out = tmp_path / "output" / "bz.relay.app-1.json"
    assert capsys.readouterr().out.strip() == str(out)
    assert json.loads(out.read_text())["listings"]["en-US"]["title"] == GOOD["title"]
````

**Check.** `python3 -m pytest tests/deploy -q` → `127 passed, 1 skipped`

---

## Task 6 — Standalone content command

**Why.** This mirrors `asc-pipeline agent1` (`asc_pipeline/__main__.py:283-328`): run the one
listing agent alone and print the listing plus how much of each field's budget it
used. It reads the input file rather than prompting like ASC, because Play has a
single input file and the command must see exactly what `manufacture` sees.

**1. `deploy/cli.py` — replace:**

````python
import argparse
import json
````

with:

````python
import argparse
import asyncio
import json
````

**2. `deploy/cli.py` — replace:**

````python
    print(out)
    return 0
````

with:

````python
    print(out)
    return 0


_SPEND = (("title", "20-30"), ("shortDescription", "60-80"),
          ("description", "700-4000"), ("whatsNew", "<=500, changelog only"))


def cmd_content(a: argparse.Namespace) -> int:
    """The content agent alone, for one locale: listing JSON + a spend table."""
    from .llm import NvidiaError
    from .manufacture import build_llm_client, content_node

    cfg = load_config(a.env)
    try:
        inp = load_input(a.input, cfg)
    except InputBlocked as e:
        return _print_blocked(e)
    locale = a.locale or inp.app.default_locale
    if locale not in inp.all_locales:
        print(f"INPUT BLOCKED locale: {locale!r} is not one of {inp.all_locales}", file=sys.stderr)
        return 2

    async def go():
        client = build_llm_client(cfg)
        try:
            return await content_node(client, cfg, inp, locale)
        finally:
            await client.aclose()
    try:
        out = asyncio.run(go())
    except PipelineHalt as e:
        return _print_halt(e)
    except NvidiaError as e:
        return _print_halt(PipelineHalt("manufacture", [f"LLM call failed: {e}"]))
    if "findings" in out:
        return _print_halt(PipelineHalt("manufacture", [f"{f.field}: {f.message}" for f in out["findings"]]))
    print(json.dumps(out["content"], indent=2, ensure_ascii=False))
    print(f"\n{'field':>16}  {'chars':>5}   target")
    for field, target in _SPEND:
        print(f"{field:>16}  {len(out['content'][field]):>5}   {target}")
    return 0
````

**3. `deploy/cli.py` — replace:**

````python
    m.set_defaults(func=cmd_manufacture)
````

with:

````python
    m.set_defaults(func=cmd_manufacture)

    c = sub.add_parser("content", help="run the content agent alone for one locale, print listing + spend")
    c.add_argument("--input", required=True, help="path to play_input.json")
    c.add_argument("--locale", help="default: app.default_locale")
    c.set_defaults(func=cmd_content)
````

**4. `tests/deploy/test_manufacture.py` — append at the end of the file:**

````python
def test_content_command_prints_listing_and_spend(tmp_path, inp, monkeypatch, capsys):
    import deploy.cli as cli
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig())
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: CountingClient(GOOD))
    assert cli.main(["content", "--input", _cli_input(tmp_path, inp)]) == 0
    out = capsys.readouterr().out
    assert json.loads(out[:out.index("\n\n")])["title"] == GOOD["title"]
    assert f"           title  {len(GOOD['title']):>5}   20-30" in out
````

**Check.** `python3 -m pytest tests/deploy -q` → `128 passed, 1 skipped`

---

## Task 7 — Prompt contract tests

**Why.** Ports `asc_pipeline/tests/test_prompt_contract.py`. The prompt's numbers, banned
words and title terms must be the validator's, or a live run halts on a rule the
model was never shown. This is test-only; it locks the Task 4 prompt text.

**1. Create `tests/deploy/test_prompt_contract.py`:**

````python
"""The prompt is code: its numbers, banned words and policy terms must be the
validator's, or a live run halts on a rule the model was never shown."""
import re

from deploy.listing_text import check_banned_words
from deploy.manufacture import (FULL_DESCRIPTION_MAX, FULL_DESCRIPTION_MIN, PLAY_CONTENT,
                                SHORT_DESCRIPTION_MAX, SHORT_DESCRIPTION_MIN, TITLE_MAX,
                                TITLE_MIN)
from deploy.validate import title_rules


def _range(prompt: str, label: str) -> tuple[int, int]:
    m = re.search(rf"{label}[^\n]*?(\d+)-(\d+)", prompt)
    assert m, f"{label}: the prompt states no range"
    return int(m.group(1)), int(m.group(2))


def test_prompt_asks_for_every_field_assemble_ships():
    for field in ("title", "shortDescription", "description", "whatsNew"):
        assert f'"{field}"' in PLAY_CONTENT, f"{field} is missing from the output schema"


def test_prompt_ranges_sit_inside_the_validator_ranges():
    for label, floor, cap in (("`title`", TITLE_MIN, TITLE_MAX),
                              ("`shortDescription`", SHORT_DESCRIPTION_MIN, SHORT_DESCRIPTION_MAX),
                              ("`description`", FULL_DESCRIPTION_MIN, FULL_DESCRIPTION_MAX)):
        low, high = _range(PLAY_CONTENT, label)
        assert floor <= low <= high <= cap, f"{label}: prompt {low}-{high}, validator {floor}-{cap}"


def test_every_banned_word_in_the_prompt_is_banned_by_the_validator():
    line = re.search(r"Banned words:([^\n.]*)", PLAY_CONTENT)
    assert line, "the prompt no longer lists the banned words"
    for word in (w.strip(" .") for w in line.group(1).split(",")):
        assert check_banned_words("f", f"a {word} thing"), f"prompt bans {word!r}, validator accepts it"


def test_every_title_policy_term_in_the_prompt_is_rejected_by_title_rules():
    line = re.search(r"promotional term \(([^)]*)\)", PLAY_CONTENT)
    assert line, "the prompt no longer lists the title policy terms"
    for term in (t.strip() for t in line.group(1).split(",")):
        assert any(e.code == "listing.title.promo_term" for e in title_rules(f"Relay {term} Tracker")), \
            f"prompt bans {term!r} in the title, title_rules accepts it"
````

**Check.** `python3 -m pytest tests/deploy -q` → `132 passed, 1 skipped`

---

## Task 8 — README

**Why.** The README's deploy section still describes `-> spec.json`, `error: LLM: …` and a copied Data Safety CSV.

**1. `README.md` — replace:**

````markdown
python -m deploy manufacture --input examples/relay-habit-tracker.play.json   # -> spec.json
````

with:

````markdown
python -m deploy manufacture --input examples/relay-habit-tracker.play.json   # -> output/bz.relay.app-1.json
python -m deploy content --input examples/relay-habit-tracker.play.json       # content agent alone, one locale
````

**2. `README.md` — replace:**

````markdown
python -m deploy plan   --spec spec.json          # read-only diff
python -m deploy deploy --spec spec.json [--yes]  # validate (dry run) -> commit
````

with:

````markdown
python -m deploy plan   --spec output/bz.relay.app-1.json          # read-only diff
python -m deploy deploy --spec output/bz.relay.app-1.json [--yes]  # validate (dry run) -> commit
````

**3. `README.md` — replace:**

````markdown
Any NVIDIA failure (bad key, retired model, rate limit outlasting the retries,
truncated answer) stops `manufacture` with `error: LLM: …` and exit 2; nothing is
written.
````

with:

````markdown
The input file is checked before any LLM call (`deploy/input_validator.py`): a
schema error, a missing `aab_path`, an invalid rollout, or an image of the wrong
size or colour format prints one `INPUT BLOCKED <field>: <message>` line each and
exits 2. Any NVIDIA failure (bad key, retired model, rate limit outlasting the
retries, truncated answer) or an exhausted repair loop prints
`MANUFACTURE HALT: <reason>` lines and exits 2; nothing is written.
````

**4. `README.md` — replace:**

````markdown
package, contact details, track, version codes, rollout, images and the Data Safety
CSV are copied verbatim from the input file.
````

with:

````markdown
package, contact details, track, version codes, rollout and images are copied
verbatim from the input file. Data Safety is not sent (`data_safety: null` in the
spec) until the Play Console CSV template is mapped.
````

**5. `README.md` — replace:**

````markdown
`app` (package_name, default_locale, locales,
category)
````

with:

````markdown
`app` (package_name, name — the name the shell was created with, default_locale,
locales, category)
````

**Check.** `python3 -m pytest tests/deploy -q` → `132 passed, 1 skipped`

---

## Final verification

Run all of these and report every output to the user verbatim.

```bash
python3 -m pytest tests/deploy -q                      # last line: 132 passed, 1 skipped
python3 tests/verify_llm_smoke.py                      # last line starts: VERIFIED: real CLI over 127.0.0.1:
grep -rn "ManufactureError\|render_data_safety_csv\|DATA_SAFETY_CSV_HEADER" deploy tests   # no output
python3 -m deploy manufacture --input examples/relay-habit-tracker.play.json; echo "exit=$?"
```

The last command must print, with **no** LLM call made:

```
INPUT BLOCKED release.aab_path: 'build/app-release.aab' does not exist
exit=2
```

That is correct: the example points at a bundle that is not in the repo, and
the front gate now stops it before spending a call. Do **not** create
`build/app-release.aab` to make it pass, and do not run manufacture with a real
key unless the user asks.

## Out of scope — do not implement

| Item | Why it is out of scope | What unblocks it |
|---|---|---|
| Real Data Safety mapping (ASC Agent-3's slot) | Google's CSV is keyed by question ids that exist only in the template exported from Play Console. Nothing in this repo or the API defines them, so any mapping would be invented | A human exports the template (Play Console → App content → Data safety → Export to CSV) and commits it as `deploy/resources/data_safety_template.csv` |
| `playconsole/__main__.py` calls `asyncio.run` without `import asyncio`; `playconsole/config.py` lacks fields `create_app.py` and `quota_guard.py` read | a separate package; causes the 4 baseline failures in `tests/test_create_app.py` | a separate task |
| The 8-screenshots-per-type cap (`deploy/spec.py:31`, marked `[VERIFY]`) | the Help pages fetched state only the minimums | a real upload of 9 screenshots |
| Description rules "repetitive keywords" and "unattributed testimonials" | the policy gives no mechanical threshold; they are in the prompt (Task 4) and deliberately not validated | a threshold stated by Google |

## Report to the user when finished

- The final verification outputs, verbatim.
- `git status --short` (the files changed must be exactly: `.env.example`,
  `.gitignore`, `README.md`, `deploy/cli.py`, `deploy/config.py`,
  `deploy/errors.py`, `deploy/manufacture.py`, `deploy/spec.py`,
  `deploy/validate.py`, `tests/deploy/conftest.py`, `tests/deploy/test_llm.py`,
  `tests/deploy/test_manufacture.py`, `tests/deploy/test_spec.py`,
  `tests/verify_llm_smoke.py`, plus the new `deploy/input_validator.py`,
  `tests/deploy/test_config.py`, `tests/deploy/test_input_validator.py`,
  `tests/deploy/test_prompt_contract.py`, and this guide, `MANUFACTURE.md`, if it
  is not committed yet).
- Any step that did not apply exactly, and where you stopped.
