"""Deterministic text machinery + the LLM repair loop for manufacture.py.

Self-contained: this is the Play flow's own copy, so the pipeline ships without
the ASC repo on the path. Only what manufacture.py uses lives here — the JSON
parse/scrub, the field checks (length, budget, curse words, banned filler, LLM
artifacts), the sentence-boundary trimmer, and run_agent (parse -> validate ->
error-fed regeneration).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Callable, Protocol

log = logging.getLogger(__name__)

_CURSE_HASHES_PATH = Path(__file__).resolve().parent / "resources" / "curse_words_en_us.txt"


@dataclass(frozen=True)
class Finding:
    field: str
    code: str
    message: str


Findings = list[Finding]


# --------------------------------------------------------------- JSON parse + scrub

class ParseError(ValueError):
    pass


# Junk that survives inside a parsed string: chat-template control tokens, reasoning
# delimiters, zero-width/bidi marks, C0 controls (keeping \t \n \r).
_JUNK = re.compile(
    r"<\|[^|>]{0,64}\|>"
    r"|</?(?:think|thinking|reasoning|answer|response)>"
    r"|[​-‏‪-‮  ﻿]"
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"
)
# A line break double-escaped by structured output arrives as the two chars \ and n.
_ESCAPED_NL = re.compile(r"\\r\\n|\\n|\\r")
# LLM typography folded to ASCII (never deleted — that would destroy the sentence).
_TYPOGRAPHIC = {
    0x2010: "-", 0x2011: "-", 0x2012: "-", 0x2013: "-",
    0x2014: "-", 0x2015: "-", 0x2212: "-",
    0x2018: "'", 0x2019: "'", 0x201a: "'", 0x201b: "'",
    0x201c: '"', 0x201d: '"', 0x201e: '"', 0x201f: '"',
    0x2032: "'", 0x2033: '"', 0x00b4: "'", 0x02bc: "'",
    0x2026: "...",
    0x00a0: " ", 0x2007: " ", 0x2009: " ", 0x202f: " ",
    0x2022: "-", 0x2023: "-", 0x25aa: "-", 0x25cf: "-",
}
# The only genuinely multi-line listing fields; a newline anywhere else is noise.
MULTILINE_FIELDS = frozenset({"description", "whatsNew"})


def scrub(text: str, *, multiline: bool = False) -> str:
    """Strip model artifacts from one string. Single-line fields collapse all
    whitespace; multiline keeps paragraph breaks."""
    if not isinstance(text, str):
        return text
    text = _ESCAPED_NL.sub("\n", text).replace("\r\n", "\n").replace("\r", "\n")
    text = _JUNK.sub("", text).translate(_TYPOGRAPHIC)
    if multiline:
        lines = [ln.strip() for ln in text.split("\n")]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return " ".join(text.split())


def _clean(value, key: str | None = None):
    if isinstance(value, dict):
        return {k: _clean(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v, key) for v in value]
    if not isinstance(value, str):
        return value
    return scrub(value, multiline=key in MULTILINE_FIELDS)


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        lines = t.splitlines()[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        t = "\n".join(lines)
    return t


def _extract_json(text: str) -> dict | list | None:
    """Recover the JSON value embedded in surrounding prose — the reasoning-model
    case, where the answer object trails a wall of thinking. Longest decodable
    span from any '{'/'[' wins, so it picks the whole answer, not a fragment."""
    decoder = json.JSONDecoder()
    best: dict | list | None = None
    best_span = 0
    for i, ch in enumerate(text):
        if ch not in "{[":
            continue
        try:
            value, end = decoder.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(value, (dict, list)) and (end - i) > best_span:
            best, best_span = value, end - i
    return best


def parse_json(text: str) -> dict | list:
    stripped = _strip_fences(text)
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        data = _extract_json(stripped)
    if data is None:
        raise ParseError("no JSON object found in the output")
    if not isinstance(data, (dict, list)):
        raise ParseError(f"expected an object or list, got {type(data).__name__}")
    return _clean(data)


# --------------------------------------------------------------- field checks

@cache
def _curse_hash_set() -> frozenset[str]:
    return frozenset(
        line.strip() for line in _CURSE_HASHES_PATH.read_text().splitlines() if line.strip())


def check_char_limit(field: str, text: str, max_chars: int) -> Findings:
    n = len(text or "")
    if n > max_chars:
        return [Finding(field, "too_long", f"{n} chars > {max_chars} char limit")]
    return []


def check_budget_use(field: str, text: str, minimum: int, cap: int) -> Findings:
    """An unspent character is search surface the listing forfeits."""
    n = len(text or "")
    if n < minimum:
        return [Finding(field, "budget_underused",
                        f"only {n} of {cap} chars used (write at least {minimum}) — "
                        f"unused budget is search surface the app forfeits")]
    return []


def check_curse_words(field: str, text: str) -> Findings:
    """SHA-256 each unique token (split on whitespace and on non-word chars) and
    match the committed hash set (fastlane curse_words_rule.rb logic)."""
    if not text.strip():
        return []
    lowered = text.lower()
    depunct = "".join(c if c.isalnum() else " " for c in lowered).split()
    tokens = list(dict.fromkeys(lowered.split() + depunct))
    hits = [w for w in tokens if hashlib.sha256(w.encode("utf-8")).hexdigest() in _curse_hash_set()]
    if hits:
        return [Finding(field, "curse_words", f"found: {', '.join(hits)}")]
    return []


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


_SUFFIXES = ("ing", "ers", "er", "ed", "es", "ly", "ion", "ment", "s")


def root(word: str) -> str:
    """Morphological root so a word's inflections collapse to one form
    ('intuitively' -> 'intuitive'). Only has to be consistent, not correct."""
    w = word.lower()
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[: -len(suf)]
            break
    return w[:-1] if len(w) > 3 and w.endswith("e") else w


def check_llm_noise(field: str, text: str) -> Findings:
    """Backstop: fires only if a value reached the gate unscrubbed (built after
    parse time). scrub is idempotent, so the normal path is always empty."""
    if not isinstance(text, str) or not text:
        return []
    if scrub(text, multiline=field.rsplit(".", 1)[-1] in MULTILINE_FIELDS) != text:
        return [Finding(field, "llm_noise",
                        "contains model artifacts (em-dash, smart quotes, control tokens, "
                        "or stray whitespace) that must be scrubbed before push")]
    return []


BANNED_FILLER = (
    "seamless seamlessly effortless effortlessly elevate unleash unlock empower "
    "revolutionary revolutionize robust powerful intuitive").split()
_BANNED_ROOTS = frozenset(root(w) for w in BANNED_FILLER)
# "elevation" roots to the same as the marketing verb "elevate" but is a real
# measurement word — keep it.
_CONCRETE_DESPITE_ROOT = frozenset(("elevation", "elevations"))
_BANNED_PHRASES = re.compile(r"game[\s-]?chang\w*|cutting[\s-]?edge|state[\s-]?of[\s-]?the[\s-]?art",
                             re.IGNORECASE)


def check_banned_words(field: str, text: str) -> Findings:
    """Vague marketing filler ('seamless', 'game-changer') says nothing about the
    app. Rejects (the model rewrites the sentence), never edits."""
    if not text:
        return []
    hits = sorted({w for w in words(text)
                   if root(w) in _BANNED_ROOTS and w not in _CONCRETE_DESPITE_ROOT})
    hits += sorted({m.group(0).lower() for m in _BANNED_PHRASES.finditer(text)})
    if hits:
        return [Finding(field, "banned_filler",
                        f"banned vague/filler wording: {', '.join(hits)} — rewrite the "
                        f"sentence with a concrete detail from the input instead")]
    return []


def fit_text_to_char_limit(text: str, max_chars: int) -> str:
    """Trim prose to a char cap WITHOUT inventing words — drop whole trailing
    sentences first so the result still reads as finished copy; only if even the
    first sentence overflows, cut at the last word boundary that fits. An LLM
    cannot reliably count characters, so this makes the cap deterministic instead
    of looping the repair loop on a length it keeps missing."""
    if not text or len(text) <= max_chars:
        return text
    kept = ""
    for part in re.split(r"(?<=[.!?])\s+", text.strip()):
        candidate = f"{kept} {part}".strip() if kept else part
        if len(candidate) <= max_chars:
            kept = candidate
        else:
            break
    if kept:
        return kept
    clipped = text[:max_chars]
    if " " in clipped:
        clipped = clipped[:clipped.rfind(" ")]
    return clipped.rstrip(" ,;:-") or text[:max_chars]


# --------------------------------------------------------------- repair loop

class LLMClient(Protocol):
    async def generate(self, system_prompt: str, user_prompt: str,
                       repair_feedback: str | None = None,
                       temperature: float | None = None) -> str: ...


async def run_agent(client: LLMClient, name: str, system: str, user: str,
                    temperature: float | None, max_attempts: int,
                    parse_validate: Callable[[object], tuple[object, Findings]]):
    """Generate -> parse -> validate; on any failure feed the exact error back and
    regenerate. Returns (value, None) on success or (None, feedback) after the
    attempts run out — never a default. Rules broken on an earlier attempt are
    repeated in the feedback so a later rewrite can't silently undo an earlier fix."""
    feedback: str | None = None
    resolved: dict[str, str] = {}
    for attempt in range(1, max_attempts + 1):
        log.info("%s repair-loop attempt %d/%d", name, attempt, max_attempts)
        raw = await client.generate(system, user, feedback, temperature=temperature)
        try:
            data = parse_json(raw)
        except ParseError as e:
            feedback = f"output was not valid JSON: {e}. Return only the JSON object, no fences."
            log.warning("%s attempt %d: invalid JSON, will repair: %s", name, attempt, e)
            continue
        value, findings = parse_validate(data)
        if not findings:
            return value, None
        failing = {f"{f.field}:{f.code}": f"{f.field}: {f.message}" for f in findings}
        feedback = "; ".join(f"{f.field}: {f.message}" for f in findings)
        kept = [msg for key, msg in resolved.items() if key not in failing]
        if kept:
            feedback += (". Keep what you already fixed — these were rejected on an earlier "
                         "attempt and must not come back: " + "; ".join(kept))
        feedback += ". Return only the corrected JSON object, no prose or fences."
        resolved.update(failing)
        log.warning("%s attempt %d/%d: validation failed: %s", name, attempt, max_attempts, feedback)
    return None, feedback
