"""Manufacture: play_input.json -> DeploymentSpec (PRD §9), on the ASC
pipeline's own machinery — its NVIDIA client + key pool, its parse/validate/
repair loop (agent_loop.run_agent), and its semantic validators. Nothing here is
a second LLM stack.

  LLM (one agent, one call per locale): title, shortDescription, fullDescription,
      release notes — prose only, held to Play's limits + policy by a validator;
      every rejection is fed back and the model regenerates (repair loop).
  Deterministic: package, contact details, track, version codes, status,
      rollout, images, Data Safety CSV — copied from the input file, never generated.
"""
from __future__ import annotations

import asyncio
import csv
import io

from asc_pipeline.generation.agent_loop import run_agent
from asc_pipeline.generation.content_generator import _fit_text_to_char_limit
from asc_pipeline.generation.llm.nvidia_client import NvidiaClient
from asc_pipeline.generation.llm.pool import KeyPool
from asc_pipeline.validators import limits as asc_limits
from asc_pipeline.validators import semantic
from pydantic import ValidationError as PydanticError

from .config import DeployConfig
from .spec import (
    FULL_DESCRIPTION_MAX,
    RELEASE_NOTES_MAX,
    SHORT_DESCRIPTION_MAX,
    TITLE_MAX,
    AppDetails,
    DataCollectionFact,
    DataSafety,
    DeploymentSpec,
    Listing,
    PlayInput,
    Release,
    TrackSpec,
)
from .validate import title_rules, validate_spec

# Floors: ours, not Google's — mirror the ASC pipeline's (asc limits.py). An
# unspent character is search surface the listing forfeits.
TITLE_MIN = asc_limits.NAME_MIN_CHARS               # 20 of 30
SHORT_DESCRIPTION_MIN = 60                          # of 80
FULL_DESCRIPTION_MIN = asc_limits.DESCRIPTION_MIN_CHARS  # 700 of 4000

# The answer keys are "description" / "whatsNew", not Play's "fullDescription" /
# "releaseNotes", on purpose: asc's parse_json scrubs every string and keeps line
# breaks ONLY for keys in semantic.MULTILINE_FIELDS ({description, whatsNew,
# reviewNotes}). Under Play's names every paragraph and bullet would be
# flattened into one line.
PLAY_CONTENT = f"""You are a Google Play store listing copywriter. You write one Google Play store listing in JSON, from the supplied app description, in the language of the given locale.

CORE DIRECTIVES
1.  **Input is Absolute Truth:** Every factual claim - features, pricing, permissions, compatibility - comes strictly from the provided input. Never invent a feature, an integration, a platform, a price, an award, a rating or a download count.
2.  **Hard Limits:** Google Play Console rejects anything over these caps:
    *   `title`: {TITLE_MIN}-{TITLE_MAX} characters.
    *   `shortDescription`: {SHORT_DESCRIPTION_MIN}-{SHORT_DESCRIPTION_MAX} characters.
    *   `description`: {FULL_DESCRIPTION_MIN}-{FULL_DESCRIPTION_MAX} characters.
    *   `whatsNew`: at most {RELEASE_NOTES_MAX} characters, and only when a changelog is supplied.
3.  **Play Metadata Policy:** The title contains no ranking, price or promotional term (best, top, #1, free, sale, discount) and no emoji. No emoji anywhere. No keyword lists or repeated keywords - Play treats them as spam.
4.  **No Vague Language:** Banned words: seamless, effortless, elevate, unleash, unlock, empower, revolutionary, game-changer, cutting-edge, state-of-the-art, robust, powerful, intuitive. Name the actual behaviour instead of praising it.
5.  **JSON Output Only:** Return ONLY a valid JSON object. No preamble, no markdown, no trailing text.

FIELD REQUIREMENTS
*   **title:** The app's name and the strongest search term a user would actually type, readable as a phrase - "Relay: Habit Tracker", not "Habit, Streak, Tracker".
*   **shortDescription:** One sentence with the single strongest concrete benefit from the input. No price, no call to action.
*   **description:** An opening paragraph stating what the app does and for whom, then one line per real feature from the input, each starting with "- ", then a closing line naming the audience. Front-load the first sentence.
*   **whatsNew:** Written only from the supplied changelog lines, one "- " line per change. Empty string when no changelog is supplied.

VALIDATION CHECKLIST
*   Every claim traceable to a line of the input.
*   No banned filler words, no promo terms or emoji in the title.
*   ASCII punctuation only (-, ", ').
*   JSON parses without error.

OUTPUT SCHEMA
{{"title": "", "shortDescription": "", "description": "", "whatsNew": ""}}"""

_FIELDS = {"title": TITLE_MAX, "shortDescription": SHORT_DESCRIPTION_MAX,
           "description": FULL_DESCRIPTION_MAX, "whatsNew": RELEASE_NOTES_MAX}
_FLOORS = {"title": TITLE_MIN, "shortDescription": SHORT_DESCRIPTION_MIN,
           "description": FULL_DESCRIPTION_MIN}
_TRIMMABLE = ("shortDescription", "description", "whatsNew")  # prose; the title is a name, never cut

# ponytail: lossless placeholder, NOT Google's schema. Google's CSV (Help Center
# 10787469) is a fixed questionnaire keyed by Google question ids (columns:
# Question ID, Response, Response value, Answer requirement, label); mapping
# facts onto those ids needs the template exported from Play Console (App
# content -> Data safety -> Export to CSV). Until then Google rejects this CSV
# (400 -> DATA_REJECTED -> halt, nothing changed) instead of accepting a wrong
# legal declaration.
DATA_SAFETY_CSV_HEADER = "data_type,collected,shared,purpose,optional"


class ManufactureError(RuntimeError):
    pass


def build_user(inp: PlayInput, locale: str) -> str:
    c = inp.concept
    lines = [f"Locale: {locale} - write every field in this locale's language.",
             f"App pitch: {c.pitch}"]
    # Only fields the input carries: an empty "Features:" line tells the model the
    # app has none, and it then mines bullets out of the pitch (seen in the ASC pipeline).
    for label, value in (("Features", ", ".join(c.features)), ("Audience", c.audience),
                         ("Tone", c.tone), ("Category", inp.app.category)):
        if value.strip():
            lines.append(f"{label}: {value}")
    changelog = [x for x in c.changelog if x.strip()]
    if changelog:
        lines.append("Changes in this version (write whatsNew from exactly these, no invented "
                     "items): " + "; ".join(changelog))
    else:
        lines.append("First release with no changelog - leave whatsNew empty.")
    return "\n".join(lines)


def validate_listing(data, inp: PlayInput) -> tuple[dict, list[semantic.Finding]]:
    """The repair loop's gate. Deterministic fixes first (only trims prose, never
    invents); everything else becomes a Finding fed back to the model."""
    if not isinstance(data, dict):
        return {}, [semantic.Finding("listing", "not_object", "expected a JSON object")]
    findings: list[semantic.Finding] = []
    data = {k: data.get(k) if isinstance(data.get(k), str) else "" for k in _FIELDS}

    for key in ("title", "shortDescription", "description"):
        if not data[key].strip():
            findings.append(semantic.Finding(f"listing.{key}", "missing", f"{key} missing or empty"))
    has_changelog = any(x.strip() for x in inp.concept.changelog)
    if has_changelog and not data["whatsNew"].strip():
        findings.append(semantic.Finding("listing.whatsNew", "missing",
                                         "whatsNew is required - write it from the supplied changelog"))
    if not has_changelog and data["whatsNew"].strip():
        findings.append(semantic.Finding("listing.whatsNew", "invented",
                                         "no changelog was supplied - whatsNew must be an empty string"))

    trimmed = set()
    for key in _TRIMMABLE:
        fitted = _fit_text_to_char_limit(data[key], _FIELDS[key])
        if fitted != data[key]:
            trimmed.add(key)
        data[key] = fitted

    for key, cap in _FIELDS.items():
        field = f"listing.{key}"
        findings += semantic.check_char_limit(field, data[key], cap)
        findings += semantic.check_curse_words(field, data[key])
        findings += semantic.check_banned_words(field, data[key])
        findings += semantic.check_llm_noise(field, data[key])
        if key in _FLOORS and key not in trimmed and data[key].strip():
            findings += semantic.check_budget_use(field, data[key], _FLOORS[key], cap)
    findings += [semantic.Finding("listing.title", e.code, e.message) for e in title_rules(data["title"])]
    return data, findings


async def _one_locale(client, cfg: DeployConfig, inp: PlayInput, locale: str):
    return locale, await run_agent(
        client, f"play_content[{locale}]", PLAY_CONTENT, build_user(inp, locale),
        cfg.llm_temperature_content, cfg.llm_max_attempts, lambda d: validate_listing(d, inp))


def render_data_safety_csv(facts: list[DataCollectionFact]) -> str:
    """Pure function: facts -> CSV text, one row per fact, verbatim (PRD §9.5b)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(DATA_SAFETY_CSV_HEADER.split(","))
    for f in facts:
        w.writerow([f.data_type, str(f.collected).upper(), str(f.shared).upper(),
                    "|".join(f.purpose), str(f.optional).upper()])
    return buf.getvalue()


def assemble(inp: PlayInput, prose: dict[str, dict]) -> DeploymentSpec:
    """Deterministic: LLM prose per locale + input-file facts -> DeploymentSpec."""
    r = inp.release
    media = inp.media.by_type()
    return DeploymentSpec(
        package_name=inp.app.package_name,
        aab_path=r.aab_path,
        details=AppDetails(contact_email=inp.contact.email, contact_website=inp.contact.website,
                           contact_phone=inp.contact.phone, default_language=inp.app.default_locale),
        listings={loc: Listing(locale=loc, title=p["title"], short_description=p["shortDescription"],
                               full_description=p["description"]) for loc, p in prose.items()},
        images={inp.app.default_locale: media} if media else {},
        track=TrackSpec(track=r.track, release=Release(
            version_codes=r.version_codes, status=r.status, user_fraction=r.user_fraction,
            release_notes={loc: p["whatsNew"] for loc, p in prose.items() if p["whatsNew"]})),
        data_safety=DataSafety(safety_labels_csv=render_data_safety_csv(inp.data_safety.collected)),
    )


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


def build_llm_client(cfg: DeployConfig) -> NvidiaClient:
    """Same construction as the ASC orchestrator's build_nvidia_client. Raised,
    not warned: a missing key would otherwise surface as a 401 minutes in."""
    if not cfg.nvidia_api_key:
        raise ManufactureError("NVIDIA_API_KEY is empty - manufacture runs on NVIDIA. Set it in .env.")
    if not cfg.nvidia_model or cfg.nvidia_model == "Your_Model_Here":
        raise ManufactureError(f"NVIDIA_MODEL is not set (got {cfg.nvidia_model!r}). Set it in .env.")
    return NvidiaClient(KeyPool([cfg.nvidia_api_key], rpm=cfg.nvidia_rpm), cfg.nvidia_base_url,
                        cfg.nvidia_model, temperature=cfg.llm_temperature_content,
                        request_timeout=cfg.llm_request_timeout)


def manufacture(cfg: DeployConfig, inp: PlayInput, client=None) -> DeploymentSpec:
    async def go():
        c = client or build_llm_client(cfg)
        try:
            return await manufacture_async(cfg, inp, c)
        finally:
            if client is None:
                await c.aclose()
    return asyncio.run(go())
