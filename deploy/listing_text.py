"""Deterministic text machinery + the LLM repair loop for manufacture.py.

Contains only what manufacture.py uses: the JSON parse/scrub, the field checks
(length, budget, curse words, banned filler, LLM artifacts), the sentence-boundary
trimmer, and run_agent (parse -> validate -> error-fed regeneration).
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
# Em dash (U+2014), en dash (U+2013) and horizontal bar (U+2015) are deliberately
# NOT folded: the dash is the construction check_ai_residue rejects, and folding it
# to "-" only disguised it as "word - word".
_TYPOGRAPHIC = {
    0x2010: "-", 0x2011: "-", 0x2012: "-", 0x2212: "-",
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
                        f"only {n} of {cap} chars used (write at least {minimum}); "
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
                        f"banned vague/filler wording: {', '.join(hits)}; rewrite the "
                        f"sentence with a concrete detail from the input instead")]
    return []


# ---------------------------------------------------------------- AI residue
# What an LLM leaves in copy and a person writing a store listing does not. Each
# entry is (what it is, pattern). A hit is rejected, never edited: in the repair
# loop the model rewrites the sentence, and validate_spec refuses a spec (a
# hand-edited one too) that still carries it. The feedback text itself uses no
# dash, so it does not teach the construction it rejects.
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
_APOS = "['\u2019]"
_AI_RESIDUE: tuple[tuple[str, re.Pattern], ...] = (
    ("em dash", re.compile("[\u2014\u2015\u2E3A\u2E3B]")),
    ("spaced en dash used as a dash", re.compile("\\s\u2013\\s")),
    ("double hyphen used as a dash", re.compile(r"(?<=\w)[ \t]?--[ \t]?(?=\w)")),
    # "word - word": the em dash typed as ASCII. A "- " feature bullet starts its
    # line, so it never has a non-space character before it on the same line.
    ("spaced hyphen used as a dash", re.compile(r"(?<=\S)[ \t]+-[ \t]+(?=\S)")),
    ("chatbot phrasing", re.compile(
        rf"\bas an ai\b|\blanguage model\b|\bi hope this helps\b|\bcertainly!|^[ \t]*sure[,!]"
        rf"|\bhere(?:{_APOS}s| is) (?:the|your|an?) (?:updated |revised |rewritten |final )?"
        rf"(?:store )?(?:listing|description|title|copy|json)\b"
        rf"|\bi can(?:not|{_APOS}t) (?:help|assist)\b|\bas of my (?:last |knowledge |training )",
        re.IGNORECASE | re.MULTILINE)),
    ("markdown, which Play shows as literal characters", re.compile(
        r"\*\*[^*\n]+\*\*|__[^_\n]+__|`[^`\n]+`|^[ \t]{0,3}#{1,6}[ \t]|^[ \t]*\*[ \t]"
        r"|\[[^\]\n]+\]\([^)\n]+\)", re.MULTILINE)),
    ("unfilled placeholder", re.compile(
        r"\[[^\]\n]{1,40}\]|\{\{?[^{}\n]{1,40}\}?\}|<[^<>\n]{1,40}>|\b(?:TODO|TBD|FIXME|XXX)\b"
        r"|(?i:\blorem ipsum\b)")),
    ("stock LLM phrase", re.compile(
        rf"\bdelv(?:e|es|ed|ing)\b|\btapestry of\b|\blook no further\b|\bfast[\s-]paced world\b"
        rf"|\bto the next level\b|\ba testament to\b|\bembark(?:s|ed|ing)? on\b"
        rf"|\bnavigat\w* the complexities\b|\bharness(?:es|ed|ing)? the power\b|\bin the realm of\b"
        rf"|\bit{_APOS}?s (?:important|worth) (?:to note|noting)\b|\btreasure trove\b"
        rf"|\bat your fingertips\b|\bwhether you{_APOS}re an?\s"
        rf"|\bnot just an? \w+[^.!?\n]{{0,40}}?[,;:]\s*(?:it{_APOS}s|it is)\b",
        re.IGNORECASE)),
    ("emoji", EMOJI),
)


def _snippet(text: str, m: re.Match, pad: int = 14) -> str:
    return '"' + " ".join(text[max(0, m.start() - pad):m.end() + pad].split()) + '"'


def check_ai_residue(field: str, text: str) -> Findings:
    """One finding naming every kind of AI residue in `text`, each with where it
    sits. The title's emoji is title_rules' finding, so it is not repeated here."""
    if not text:
        return []
    kinds = []
    for name, pattern in _AI_RESIDUE:
        if name == "emoji" and field.endswith("title"):
            continue
        hits = [_snippet(text, m) for m in pattern.finditer(text)]
        if hits:
            more = f" and {len(hits) - 3} more" if len(hits) > 3 else ""
            kinds.append(f"{name}: {', '.join(hits[:3])}{more}")
    if not kinds:
        return []
    return [Finding(field, "ai_generated",
                    "reads as AI-generated: " + "; ".join(kinds) + ". Rewrite those sentences: "
                    "a comma, colon, full stop or parentheses instead of a dash; plain text instead "
                    "of markdown; a concrete detail from the input instead of a stock phrase or "
                    "placeholder")]


# ------------------------------------------------------ Play listing quality
# Mechanical markdown the model sometimes emits, removed without changing a word:
# Play shows it as literal characters. Anything that needs rewording (a dash, a
# stock phrase) is rejected by check_ai_residue instead, never edited here.
_MARKDOWN_FIXES = (
    (re.compile(r"\*\*([^*\n]+)\*\*|__([^_\n]+)__"), lambda m: m.group(1) or m.group(2)),
    (re.compile(r"`([^`\n]+)`"), r"\1"),
    (re.compile(r"\[([^\]\n]+)\]\(([^)\n]+)\)"), r"\1 (\2)"),
    (re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.MULTILINE), ""),
    (re.compile(r"^[ \t]*\*[ \t]+", re.MULTILINE), "- "),
)


def strip_markdown(text: str) -> str:
    for pattern, repl in _MARKDOWN_FIXES:
        text = pattern.sub(repl, text)
    return text


# Copy that is true of any app says nothing about this one ("non-descriptive"
# metadata, Play Metadata policy answer/9898842). Phrases, matched whole.
GENERIC_PHRASES = (
    "easy to use", "easy-to-use", "user-friendly", "user friendly", "all-in-one", "all in one",
    "everything you need", "stay organized", "boost your productivity", "take control",
    "like never before", "must-have", "perfect for everyone", "download now", "install now",
    "try it now", "try it today", "join millions")
_GENERIC = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(p) for p in GENERIC_PHRASES) + r")(?!\w)",
                      re.IGNORECASE)

# Rank or superiority claims in a description: the policy's "deceptive claims like
# 'best game ever'" (answer/9898842). The title has its own list in validate.py.
DECEPTIVE_CLAIMS = ("#1", "number one", "best ever", "top-rated", "award-winning",
                    "most popular", "world's first", "millions of users")
_DECEPTIVE = re.compile(
    r"#\s?1\b|\bnumber\s?(?:one|1)\b|\bbest\b[^.!?\n]{0,30}?\bever\b|\btop[\s-]rated\b"
    r"|\baward[\s-]winning\b|\bmost popular\b|\bworld['\u2019]?s (?:first|best|leading)\b"
    r"|\bmillions of (?:users|people|downloads)\b", re.IGNORECASE)


def check_generic_copy(field: str, text: str) -> Findings:
    hits = sorted({m.group(0).lower() for m in _GENERIC.finditer(text or "")})
    if hits:
        return [Finding(field, "generic_copy",
                        f"generic claim true of any app: {', '.join(hits)}. Replace it with what "
                        f"this app actually does, taken from the input")]
    return []


def check_deceptive_claims(field: str, text: str) -> Findings:
    hits = sorted({m.group(0).lower() for m in _DECEPTIVE.finditer(text or "")})
    if hits:
        return [Finding(field, "deceptive_claim",
                        f"rank or superiority claim Play's metadata policy rejects: {', '.join(hits)}. "
                        f"State the feature instead")]
    return []


# Function words and words every listing shares: a line whose only link to the
# input is one of these is not traceable to it.
_STOPWORDS = frozenset("""
a an the and or but nor of to in on at by for with from as into onto out up down over off
about via per than then when while who whom what which how where why there here this that
these those it its is are was were be been being has have had do does did can could will
would should may might must shall not no yes so if also just only more most each every any
all some one ones you your yours we our us they their them he she his her i me my app apps
use uses used using get gets got set sets""".split())


def content_roots(text: str) -> set[str]:
    """Roots of the words that carry meaning (English: root() strips English suffixes)."""
    return {root(w) for w in words(text) if len(w) >= 3 and w not in _STOPWORDS}


def check_lines_traceable(field: str, text: str, source_roots: set[str]) -> Findings:
    """Every "- " line must reuse at least one content word of the input: a line with
    none is invented or generic. Only meaningful when both are in English."""
    bad = [ln.strip() for ln in (text or "").splitlines()
           if ln.strip().startswith("- ") and not (content_roots(ln) & source_roots)]
    if bad:
        return [Finding(field, "not_from_input",
                        "these lines name nothing from the input: " + "; ".join(f'"{b}"' for b in bad[:4])
                        + ". Write each line from a specific feature in the input, using its words")]
    return []


# People and settings a listing may name only when the input names them first:
# the audiences and use cases a model most often invents to fill "who it is for"
# (a live run on 2026-09-23 wrote "students and professionals" and "study
# sessions" for an input with no audience at all). Every form is listed, so no
# stemming guesswork decides a match.
AUDIENCE_WORDS = frozenset("""
student students study studies studying school schools exam exams classroom classrooms
teacher teachers professional professionals office offices workplace workplaces
freelancer freelancers entrepreneur entrepreneurs business businesses team teams
family families parent parents kid kids child children developer developers designer
designers writer writers creator creators gamer gamers athlete athletes beginner beginners
expert experts everyone anyone""".split())


def check_invented_audience(field: str, text: str, input_text: str) -> Findings:
    said = words(input_text)
    said_roots = {root(w) for w in said}
    hits = sorted({w for w in words(text)
                   if w in AUDIENCE_WORDS and w not in said and root(w) not in said_roots})
    if hits:
        return [Finding(field, "invented_audience",
                        f"names people or settings the input does not: {', '.join(hits)}. Say only "
                        f"who and what the input states; with no audience in the input, name none")]
    return []


def fit_text_to_char_limit(text: str, max_chars: int) -> str:
    """Trim prose to a char cap WITHOUT inventing words — drop whole trailing
    sentences first so the result still reads as finished copy; only if even the
    first sentence overflows, cut at the last word boundary that fits. An LLM
    cannot reliably count characters, so this makes the cap deterministic instead
    of looping the repair loop on a length it keeps missing.

    Each kept sentence keeps the separator it had — a paragraph break, a line break
    or a space — so a trimmed description keeps its "- " feature lines on their own
    lines instead of running them into one paragraph."""
    if not text or len(text) <= max_chars:
        return text
    pieces = re.split(r"(?<=[.!?])(\s+)", text.strip())     # sentence, separator, sentence, …
    kept, sep = "", ""
    for i in range(0, len(pieces), 2):
        candidate = kept + sep + pieces[i] if kept else pieces[i]
        if len(candidate) > max_chars:
            break
        kept = candidate
        sep = pieces[i + 1] if i + 1 < len(pieces) else ""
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
