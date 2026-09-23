"""Manufacture: play_input.json -> DeploymentSpec (PRD §9). Self-contained —
the LLM client (deploy/llm.py) and the parse/validate/repair loop + field checks
(deploy/listing_text.py) live in THIS repo, so the flow ships without any other
pipeline on the path.

  LLM (one agent, one call per locale): title, shortDescription, fullDescription,
      release notes — prose only, held to Play's limits + policy by a validator;
      every rejection is fed back and the model regenerates (repair loop).
  Deterministic: package, contact details, track, version codes, status,
      rollout, images — copied from the input file, never generated. The Data
      Safety CSV is the operator's own Play Console export, passed through byte
      for byte; unset when they supply none.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from pydantic import ValidationError as PydanticError

from .aggregator import aggregate
from .config import OUTPUT_DIR, DeployConfig
from .data_safety import DataSafetyError
from .errors import PipelineHalt
from .listing_text import (
    Finding,
    check_ai_residue,
    check_banned_words,
    check_budget_use,
    check_char_limit,
    check_curse_words,
    check_deceptive_claims,
    check_generic_copy,
    check_invented_audience,
    check_lines_traceable,
    content_roots,
    fit_text_to_char_limit,
    run_agent,
    strip_markdown,
)
from .llm import NvidiaClient, NvidiaError
from .spec import (
    FULL_DESCRIPTION_MAX,
    RELEASE_NOTES_MAX,
    SHORT_DESCRIPTION_MAX,
    TITLE_MAX,
    AppDetails,
    DataSafety,
    DeploymentSpec,
    Listing,
    PlayInput,
    Release,
    TrackSpec,
)
from .validate import ValidationHalt, title_rules, validate_spec

# Floors: ours, not Google's. An unspent character is search surface forfeited.
TITLE_MIN = 20                                      # of 30
SHORT_DESCRIPTION_MIN = 60                          # of 80
FULL_DESCRIPTION_MIN = 700                          # of 4000

# The answer keys are "description" / "whatsNew", not Play's "fullDescription" / "releaseNotes", on purpose: listing_text.parse_json scrubs every string and
# keeps line breaks ONLY for keys in MULTILINE_FIELDS ({description, whatsNew}).

PLAY_CONTENT = f"""You write one Google Play store listing as JSON, in the language of the given locale, from the app input the user supplies. It is the text people read in Play search results and on the store page, and the text Play search indexes. Write it for them: what the app does and what they get from it, in plain words. Every line must be true of this app and no other.

SOURCE
1. Every fact comes from the input: features, prices, limits, platforms, integrations. Never invent a feature, integration, platform, price, award, rating, user count or testimonial, and never name a group of people or a setting the input does not name (students, professionals, teams, study, school, office).

LENGTH (Play Console rejects text over the caps; the minimums are ours, because unused characters are search text given away)
2. title: {TITLE_MIN}-{TITLE_MAX} characters.
3. shortDescription: {SHORT_DESCRIPTION_MIN}-{SHORT_DESCRIPTION_MAX} characters.
4. description: {FULL_DESCRIPTION_MIN}-{FULL_DESCRIPTION_MAX} characters.
5. whatsNew: at most {RELEASE_NOTES_MAX} characters, and only when a changelog is supplied; otherwise an empty string.

TITLE (Play metadata policy)
6. The app's registered name plus the words a user would type to find this kind of app, readable as a phrase, like "Relay: Habit Tracker" and not "Habit, Streak, Tracker". It says what the app does.
7. No ranking, price or promotional term (best, top, #1, popular, new, free, no ads, sale, discount, cash back, 10% off, limited time, editor's choice, app of the year). No word used twice: the 30 characters hold the most search words when none repeats. No emoji or emoticons, no repeated special characters (!!, ??), no ALL CAPS unless the registered name is written that way.

SHORT DESCRIPTION
8. One sentence: the app's core purpose and its biggest concrete benefit, from the input, in simple words. Use at least one of the title's search words in it. No price, no call to action.

DESCRIPTION
9. First sentence: what the app does and for whom, using at least one of the title's search words. Do not repeat the shortDescription sentence anywhere in the description.
10. Then one line per real feature, each starting with "- " and naming the behaviour in the input's own words: what the user does and what the app does in return. When the input names an audience, end with one line saying who the app is for, in the input's words; when it names none, end with the last feature line.
11. Everyday sentences, not a keyword list, and no word repeated to rank: Play rejects repetitive or unrelated keywords.
12. No rank or superiority claim: #1, number one, best ever, top-rated, award-winning, most popular, world's first, millions of users.

WHATSNEW
13. One "- " line per supplied changelog entry, written from that entry's words only.

NO GENERIC COPY
14. Banned words: seamless, effortless, elevate, unleash, unlock, empower, revolutionary, game-changer, cutting-edge, state-of-the-art, robust, powerful, intuitive.
15. Generic phrases, true of any app: easy to use, user-friendly, all-in-one, everything you need, stay organized, boost your productivity, take control, like never before, must-have, perfect for everyone, download now, install now, try it now, join millions. Name the actual behaviour instead.

NO AI RESIDUE (copy with any of these is rejected as AI-generated and sent back for a rewrite)
16. No dash between words or clauses: no em dash, no spaced en dash, no double hyphen, no spaced hyphen. Use a comma, colon, full stop or parentheses. A hyphen belongs only inside a word (one-time) and as the "- " that starts a line.
17. Plain text only: no asterisks for bold or bullets, no "#" headings, no backticks, no bracketed link syntax. Play shows them as literal characters.
18. No placeholder in square or curly brackets, no TODO, no chatbot phrasing (Certainly!, Here is your listing).
19. Stock phrases: delve, look no further, to the next level, a testament to, embark on, harness the power, in the realm of, at your fingertips, treasure trove, fast-paced world, whether you're a.
20. No emoji anywhere.

OUTPUT
21. Return only one JSON object with exactly these keys, with no text before or after it and no code fences:
{{"title": "", "shortDescription": "", "description": "", "whatsNew": ""}}"""

_FIELDS = {"title": TITLE_MAX, "shortDescription": SHORT_DESCRIPTION_MAX,
           "description": FULL_DESCRIPTION_MAX, "whatsNew": RELEASE_NOTES_MAX}
_FLOORS = {"title": TITLE_MIN, "shortDescription": SHORT_DESCRIPTION_MIN,
           "description": FULL_DESCRIPTION_MIN}
_TRIMMABLE = ("shortDescription", "description", "whatsNew")  # prose; the title is a name, never cut


def build_user(inp: PlayInput, locale: str) -> str:
    c = inp.concept
    lines = [f"Locale: {locale}. Write every field in this locale's language."]
    if inp.app.name.strip():
        lines.append(f"The app's registered name is '{inp.app.name.strip()}'. The title must "
                     f"contain it; add the strongest search term a user would actually type.")
    lines.append(f"App pitch: {c.pitch}")
    # Only fields the input carries: an empty "Features:" line tells the model the
    # app has none, and the model then invents feature bullets from the pitch.
    for label, value in (("Features", ", ".join(c.features)), ("Audience", c.audience),
                         ("Tone", c.tone), ("Category", inp.app.category)):
        if value.strip():
            lines.append(f"{label}: {value}")
    changelog = [x for x in c.changelog if x.strip()]
    if changelog:
        lines.append("Changes in this version (write whatsNew from exactly these, no invented "
                     "items): " + "; ".join(changelog))
    else:
        lines.append("First release with no changelog: leave whatsNew empty.")
    return "\n".join(lines)


def _english(locale: str) -> bool:
    return locale.lower().split("-")[0] == "en"


def _normalized(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def validate_listing(data, inp: PlayInput, locale: str | None = None) -> tuple[dict, list[Finding]]:
    """The repair loop's gate. Deterministic fixes first (strip markdown, trim prose:
    never a new word); everything else becomes a Finding fed back to the model."""
    if not isinstance(data, dict):
        return {}, [Finding("listing", "not_object", "expected a JSON object")]
    findings: list[Finding] = []
    data = {k: strip_markdown(data[k]) if isinstance(data.get(k), str) else "" for k in _FIELDS}

    for key in ("title", "shortDescription", "description"):
        if not data[key].strip():
            findings.append(Finding(f"listing.{key}", "missing", f"{key} missing or empty"))
    has_changelog = any(x.strip() for x in inp.concept.changelog)
    if has_changelog and not data["whatsNew"].strip():
        findings.append(Finding("listing.whatsNew", "missing",
                                "whatsNew is required: write it from the supplied changelog"))
    if not has_changelog and data["whatsNew"].strip():
        findings.append(Finding("listing.whatsNew", "invented",
                                "no changelog was supplied, so whatsNew must be an empty string"))

    trimmed: dict[str, int] = {}          # field -> length the model wrote, before the cut
    for key in _TRIMMABLE:
        fitted = fit_text_to_char_limit(data[key], _FIELDS[key])
        if fitted != data[key]:
            trimmed[key] = len(data[key])
        data[key] = fitted

    for key, cap in _FIELDS.items():
        field = f"listing.{key}"
        findings += check_char_limit(field, data[key], cap)
        findings += check_curse_words(field, data[key])
        findings += check_banned_words(field, data[key])
        findings += check_ai_residue(field, data[key])
        findings += check_generic_copy(field, data[key])
        if key != "title":                        # the title has title_rules' promo list
            findings += check_deceptive_claims(field, data[key])
        if key in _FLOORS and data[key].strip():
            floor = _FLOORS[key]
            if key not in trimmed:
                findings += check_budget_use(field, data[key], floor, cap)
            elif len(data[key]) < floor:
                findings.append(Finding(
                    field, "trimmed_below_floor",
                    f"{trimmed[key]} chars was over the {cap} cap, and trimming it at a sentence "
                    f"or word boundary left only {len(data[key])}, under the {floor} minimum. "
                    f"Write it between {floor} and {cap} characters so nothing is cut"))
    brand = inp.app.name.strip()
    if brand and data["title"].strip() and brand.lower() not in data["title"].lower():
        findings.append(Finding("listing.title", "name_missing",
                                f"the title must contain the app's registered name {brand!r}"))
    findings += [Finding("listing.title", e.code, e.message) for e in title_rules(data["title"], brand)]

    short, desc = data["shortDescription"], data["description"]
    if _normalized(short) and _normalized(short) in _normalized(desc):
        findings.append(Finding("listing.description", "repeats_short_description",
                                "the description repeats the shortDescription sentence; Play's store "
                                "listing guidance says not to. Open with a different sentence"))

    # Word-matching checks: root() and the stopword list are English, and the input
    # is written in the default locale's language, so they run only when both are English.
    locale = locale or inp.app.default_locale
    if _english(locale) and _english(inp.app.default_locale):
        c = inp.concept
        said = " ".join([inp.app.name, c.pitch, *c.features, c.audience, *c.changelog])
        for key in ("title", "shortDescription", "description", "whatsNew"):
            findings += check_invented_audience(f"listing.{key}", data[key], said)
        findings += check_lines_traceable(
            "listing.description", desc,
            content_roots(" ".join([c.pitch, *c.features, c.audience, *c.changelog])))
        findings += check_lines_traceable("listing.whatsNew", data["whatsNew"],
                                          content_roots(" ".join(c.changelog)))
        # The title's search term (its words beyond the registered name) must recur in
        # the short description and the description's first sentence, so the listing
        # "reinforces what your app is about" (Play search guidance, answer/4448378).
        term = content_roots(data["title"]) - content_roots(brand)
        first = re.split(r"(?<=[.!?])\s+", desc.strip(), maxsplit=1)[0] if desc.strip() else ""
        for key, text in (("shortDescription", short), ("description", first)):
            if term and text.strip() and not content_roots(text) & term:
                where = "the shortDescription" if key == "shortDescription" else "the description's first sentence"
                findings.append(Finding(
                    f"listing.{key}", "search_term_missing",
                    f"{where} uses none of the title's search words ({', '.join(sorted(term))}); "
                    f"repeat the main one so the listing reinforces what the app is about"))
    return data, findings


async def content_node(client, cfg: DeployConfig, inp: PlayInput, locale: str) -> dict:
    """One locale's listing: {"content": {...}} or {"findings": [...]}, never a default."""
    value, feedback = await run_agent(
        client, f"play_content[{locale}]", PLAY_CONTENT, build_user(inp, locale),
        cfg.llm_temperature_content, cfg.llm_max_attempts, lambda d: validate_listing(d, inp, locale))
    if value is None:
        return {"findings": [Finding(f"listing[{locale}]", "repair_exhausted", feedback or "")]}
    return {"content": value}


async def manufacture_prose(cfg: DeployConfig, inp: PlayInput, client) -> dict[str, dict]:
    """The LLM stage — listing prose ONLY. One content node per locale, joined:
    every finding from every node ends in ONE PipelineHalt; otherwise it returns
    `{locale: {title, shortDescription, description, whatsNew}}`. It adds none of the
    deploy facts — that is the aggregator's job (deploy/aggregator.py)."""
    locales = inp.all_locales
    try:
        outs = await asyncio.gather(*(content_node(client, cfg, inp, loc) for loc in locales))
    except NvidiaError as e:
        raise PipelineHalt("manufacture", [f"LLM call failed: {e}"]) from e
    findings = [f for out in outs for f in out.get("findings", [])]
    if findings:
        raise PipelineHalt("manufacture", [f"{f.field}: {f.message}" for f in findings])
    return {loc: out["content"] for loc, out in zip(locales, outs)}


def build_spec(cfg: DeployConfig, inp: PlayInput, prose: dict[str, dict]) -> DeploymentSpec:
    """Hand the prose to the aggregator (deploy/aggregator.py), then the second
    gate (validate_spec). Any aggregation or validation failure becomes ONE
    PipelineHalt, so nothing partial is ever written or deployed."""
    try:
        spec = aggregate(inp, prose)
    except PydanticError as e:
        raise PipelineHalt("manufacture", [f"spec: {e}"]) from e
    except DataSafetyError as e:
        raise PipelineHalt("manufacture", [f"data_safety: {reason}" for reason in e.reasons]) from e
    try:
        validate_spec(cfg, spec)
    except ValidationHalt as e:
        raise PipelineHalt("manufacture", [f"{err.code}: {err.message}" for err in e.errors]) from e
    return spec


async def manufacture_async(cfg: DeployConfig, inp: PlayInput, client) -> DeploymentSpec:
    """LLM prose -> the aggregator -> a validated DeploymentSpec."""
    prose = await manufacture_prose(cfg, inp, client)
    return build_spec(cfg, inp, prose)


def default_out(spec: DeploymentSpec):
    """One stored result per app and version."""
    return OUTPUT_DIR / f"{spec.package_name}-{spec.track.release.version_codes[0]}.json"


def build_llm_client(cfg: DeployConfig) -> NvidiaClient:
    """Raised, not warned: a missing key would otherwise surface as a 401 minutes in."""
    if not cfg.nvidia_api_key:
        raise PipelineHalt("manufacture", ["NVIDIA_API_KEY is empty - manufacture runs on NVIDIA. Set it in .env."])
    if not cfg.nvidia_model or cfg.nvidia_model == "Your_Model_Here":
        raise PipelineHalt("manufacture", [f"NVIDIA_MODEL is not set (got {cfg.nvidia_model!r}). Set it in .env."])
    return NvidiaClient(cfg.nvidia_api_key, cfg.nvidia_base_url, cfg.nvidia_model,
                        temperature=cfg.llm_temperature_content,
                        request_timeout=cfg.llm_request_timeout,
                        max_tokens=cfg.llm_max_tokens, rpm=cfg.nvidia_rpm,
                        retry_backoff_seconds=cfg.llm_retry_backoff_seconds,
                        retry_backoff_cap_seconds=cfg.llm_retry_backoff_cap_seconds)


def manufacture(cfg: DeployConfig, inp: PlayInput, client=None) -> DeploymentSpec:
    async def go():
        c = client or build_llm_client(cfg)
        try:
            return await manufacture_async(cfg, inp, c)
        finally:
            if client is None:
                await c.aclose()
    return asyncio.run(go())
