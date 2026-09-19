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
from pathlib import Path

from pydantic import ValidationError as PydanticError

from .config import OUTPUT_DIR, DeployConfig
from .errors import PipelineHalt
from .listing_text import (
    Finding,
    check_banned_words,
    check_budget_use,
    check_char_limit,
    check_curse_words,
    fit_text_to_char_limit,
    run_agent,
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

PLAY_CONTENT = f"""You are a Google Play store listing copywriter. You write one Google Play store listing in JSON, from the supplied app description, in the language of the given locale.

CORE DIRECTIVES
1.  **Input is Absolute Truth:** Every factual claim - features, pricing, permissions, compatibility - comes strictly from the provided input. Never invent a feature, an integration, a platform, a price, an award, a rating or a download count.
2.  **Hard Limits:** Google Play Console rejects anything over these caps:
    *   `title`: {TITLE_MIN}-{TITLE_MAX} characters.
    *   `shortDescription`: {SHORT_DESCRIPTION_MIN}-{SHORT_DESCRIPTION_MAX} characters.
    *   `description`: {FULL_DESCRIPTION_MIN}-{FULL_DESCRIPTION_MAX} characters.
    *   `whatsNew`: at most {RELEASE_NOTES_MAX} characters, and only when a changelog is supplied.
3.  **Play Metadata Policy:** The title contains no ranking, price or promotional term (best, top, #1, popular, new, free, sale, discount, cash back, 10% off, limited time, editor's choice, app of the year), no ALL CAPS unless it is the app's registered name, no repeated special characters (!!, **) and no emoji. No emoji anywhere. No keyword lists or repeated keywords, and no unattributed or anonymous user testimonials - Play treats them as spam.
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


def build_user(inp: PlayInput, locale: str) -> str:
    c = inp.concept
    lines = [f"Locale: {locale} - write every field in this locale's language."]
    if inp.app.name.strip():
        lines.append(f"The app's registered name is '{inp.app.name.strip()}' - the title must "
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
        lines.append("First release with no changelog - leave whatsNew empty.")
    return "\n".join(lines)


def validate_listing(data, inp: PlayInput) -> tuple[dict, list[Finding]]:
    """The repair loop's gate. Deterministic fixes first (only trims prose, never
    invents); everything else becomes a Finding fed back to the model."""
    if not isinstance(data, dict):
        return {}, [Finding("listing", "not_object", "expected a JSON object")]
    findings: list[Finding] = []
    data = {k: data.get(k) if isinstance(data.get(k), str) else "" for k in _FIELDS}

    for key in ("title", "shortDescription", "description"):
        if not data[key].strip():
            findings.append(Finding(f"listing.{key}", "missing", f"{key} missing or empty"))
    has_changelog = any(x.strip() for x in inp.concept.changelog)
    if has_changelog and not data["whatsNew"].strip():
        findings.append(Finding("listing.whatsNew", "missing",
                                "whatsNew is required - write it from the supplied changelog"))
    if not has_changelog and data["whatsNew"].strip():
        findings.append(Finding("listing.whatsNew", "invented",
                                "no changelog was supplied - whatsNew must be an empty string"))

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


async def content_node(client, cfg: DeployConfig, inp: PlayInput, locale: str) -> dict:
    """One locale's listing: {"content": {...}} or {"findings": [...]}, never a default."""
    value, feedback = await run_agent(
        client, f"play_content[{locale}]", PLAY_CONTENT, build_user(inp, locale),
        cfg.llm_temperature_content, cfg.llm_max_attempts, lambda d: validate_listing(d, inp))
    if value is None:
        return {"findings": [Finding(f"listing[{locale}]", "repair_exhausted", feedback or "")]}
    return {"content": value}


def assemble(inp: PlayInput, prose: dict[str, dict]) -> DeploymentSpec:
    """Deterministic: LLM prose per locale + input-file facts -> DeploymentSpec."""
    r = inp.release
    media = inp.media.by_type()
    # Verbatim: Google's importer reads question ids this repo cannot produce, so
    # the operator's export is sent exactly as written or not at all.
    csv_path = inp.data_safety.csv_path
    data_safety = (DataSafety(safety_labels_csv=Path(csv_path).read_text(encoding="utf-8-sig"))
                   if csv_path else None)
    return DeploymentSpec(
        package_name=inp.app.package_name,
        app_name=inp.app.name,
        aab_path=r.aab_path,
        details=AppDetails(contact_email=inp.contact.email, contact_website=inp.contact.website,
                           contact_phone=inp.contact.phone, default_language=inp.app.default_locale),
        listings={loc: Listing(locale=loc, title=p["title"], short_description=p["shortDescription"],
                               full_description=p["description"]) for loc, p in prose.items()},
        images={inp.app.default_locale: media} if media else {},
        track=TrackSpec(track=r.track, release=Release(
            version_codes=r.version_codes, status=r.status, user_fraction=r.user_fraction,
            release_notes={loc: p["whatsNew"] for loc, p in prose.items() if p["whatsNew"]})),
        data_safety=data_safety,
    )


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
