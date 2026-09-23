"""App content after the app exists: the console pages the androidpublisher API has
no field for, written through the console's own endpoints from your signed-in
Chrome (same auth as create_app.py).

Everything that needs a build (bundle, store listing, releases) is the deploy/
pipeline's job over androidpublisher.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass

from .config import Config
from .create_app import PlayConsoleError, console_rpc

_BASE = "https://playconsoleapps-pa.clients6.google.com/v1/developers/"

APP_CATEGORIES = {
    "ART_AND_DESIGN": 59, "AUTO_AND_VEHICLES": 60, "BEAUTY": 61, "BOOKS_AND_REFERENCE": 30,
    "BUSINESS": 29, "COMICS": 18, "COMMUNICATION": 5, "DATING": 62, "EDUCATION": 31,
    "ENTERTAINMENT": 6, "EVENTS": 63, "FINANCE": 7, "FOOD_AND_DRINK": 64,
    "HEALTH_AND_FITNESS": 22, "HOUSE_AND_HOME": 65, "LIBRARIES_AND_DEMO": 35,
    "LIFESTYLE": 9, "MAPS_AND_NAVIGATION": 69, "MEDICAL": 23, "MUSIC_AND_AUDIO": 25,
    "NEWS_AND_MAGAZINES": 27, "PARENTING": 66, "PERSONALIZATION": 32, "PHOTOGRAPHY": 26,
    "PRODUCTIVITY": 12, "SHOPPING": 14, "SOCIAL": 15, "SPORTS": 20, "TOOLS": 16,
    "TRAVEL_AND_LOCAL": 33, "VIDEO_PLAYERS": 68, "WEATHER": 28,
    "GAME_ACTION": 38, "GAME_ADVENTURE": 39, "GAME_ARCADE": 40, "GAME_BOARD": 41,
    "GAME_CARD": 42, "GAME_CASINO": 43, "GAME_CASUAL": 44, "GAME_EDUCATIONAL": 45,
    "GAME_FAMILY": 46, "GAME_MUSIC": 47, "GAME_PUZZLE": 48, "GAME_RACING": 49,
    "GAME_ROLE_PLAYING": 50, "GAME_SIMULATION": 51, "GAME_SPORTS": 52, "GAME_STRATEGY": 53,
    "GAME_TRIVIA": 54, "GAME_WORD": 55,
    "APP_WITH_NO_CATEGORY": 57, "GAME_WITH_NO_CATEGORY": 58,
}
_CATEGORY_NAMES = {v: k for k, v in APP_CATEGORIES.items()}

AGE_BANDS = {"5_AND_UNDER": 1, "6_8": 2, "9_12": 3, "13_15": 4, "16_17": 5, "18_PLUS": 6}
_AGE_NAMES = {v: k for k, v in AGE_BANDS.items()}

_CAPTURED_BANDS = {4, 5, 6}

IARC_VERSION = "10.0"
IARC_NO_CONTENT_ANSWERS = [(1109, 2558), (1152, 2618), (1188, 2628), (1193, 2630), (1037, 2370),
                           (1194, 2632), (1195, 2334), (1375, 2940), (1196, 2223), (1197, 2634)]
IARC_STATES = {0: "UNSPECIFIED", 1: "EDITING", 2: "SEALED", 3: "ABANDONED", 4: "APPLIED"}

_TARGET_AUDIENCE_MASK = ["age_screen_present", "certified_ad_network", "children_laws_compliance",
                         "family_category", "family_opt_in", "supported_audience",
                         "target_age_bands"]


def category_code(category: str) -> int:
    key = (category or "").strip().upper()
    if key not in APP_CATEGORIES:
        raise PlayConsoleError(f"unknown category {category!r}; one of: "
                               + ", ".join(sorted(APP_CATEGORIES)))
    return APP_CATEGORIES[key]


def age_band_codes(age_bands: list[str]) -> list[int]:
    codes = []
    for b in age_bands:
        key = str(b).strip().upper().replace("-", "_").replace("+", "_PLUS")
        if key not in AGE_BANDS:
            raise PlayConsoleError(f"unknown age band {b!r}; one of: " + ", ".join(AGE_BANDS))
        codes.append(AGE_BANDS[key])
    if not codes:
        raise PlayConsoleError("at least one age band is required")
    if not set(codes) <= _CAPTURED_BANDS:
        raise PlayConsoleError("age bands under 13 need the Families-policy answers, which this "
                               "tool does not send; set 13_15 / 16_17 / 18_PLUS only, or do it "
                               "in the console")
    return sorted(set(codes))


def check_url(what: str, url: str) -> str:
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise PlayConsoleError(f"{what} must start with http:// or https://, got {url!r}")
    return url


def _app_ref(cfg: Config, app_id: str) -> dict:
    return {"1": {"1": cfg.developer_id}, "2": {"1": app_id}}


def _patch(cfg: Config, app_id: str, resource: str, body: dict, mask: list[str]) -> dict:
    return {"method": "POST",
            "url": f"{_BASE}{cfg.developer_id}/apps/{app_id}/{resource}",
            "body": body,
            "query": "&%24httpMethod=PATCH" + "".join(f"&updateMask.paths={p}" for p in mask)}


def _startup(cfg: Config, app_id: str, page: str, field: str = "2") -> dict:
    return {"method": "POST", "url": f"{_BASE}apps/appContent/{page}:startupData",
            "body": {field: _app_ref(cfg, app_id)}, "query": ""}


def _check(name: str, status: int, text: str) -> str:
    if status != 200:
        raise PlayConsoleError(f"{name} failed (HTTP {status}): {text[:400]}")
    return text

# ------------------------------------------------------------------ writes
# Each write_* validates its input and returns (name, request) WITHOUT sending, so
# a batch of them goes through one tab (push_all); the set_* coroutines send one.

def write_privacy_policy(cfg: Config, app_id: str, url: str) -> tuple[str, dict]:
    url = check_url("privacy policy URL", url)
    return "privacy policy", _patch(cfg, app_id, "privacyPolicy", {"1": url}, ["url"])


def write_ads_declaration(cfg: Config, app_id: str, contains_ads: bool) -> tuple[str, dict]:
    return "ads declaration", _patch(cfg, app_id, "adsDeclaration", {"1": 2 if contains_ads else 1},
                                     ["developer_declaration"])


def write_no_advertising_id(cfg: Config, app_id: str) -> tuple[str, dict]:
    """Advertising ID: 'No — the app (and its SDKs) do not use advertising ID'
    (question 66 = false), submitted. Captured from the console's Save on
    2026-09-23 and read back as submitted. 'Yes' adds per-purpose questions that
    were never captured, so it is not sent."""
    return "advertising ID (not used)", _declaration(
        cfg, app_id, "POLICY_DECLARATION_ID_ADVERTISING_ID", 6, [{"1": 66, "9": {"1": False}}])


def write_category(cfg: Config, app_id: str, category: str) -> tuple[str, dict]:
    body = {"1": _app_ref(cfg, app_id), "3": {"1": category_code(category)}}
    return "category", _patch(cfg, app_id, "storesettings", body, ["app_category"])


def write_contact(cfg: Config, app_id: str, *, email: str, phone: str = "",
                  website: str = "") -> tuple[str, dict]:
    if "@" not in (email or ""):
        raise PlayConsoleError(f"contact email is required, got {email!r}")
    info = {"1": email}
    if phone:
        info["2"] = phone
    if website:
        info["3"] = check_url("contact website", website)
    body = {"1": _app_ref(cfg, app_id), "4": info}
    return "contact details", _patch(cfg, app_id, "storesettings", body, ["app_contact_information"])


def write_target_audience(cfg: Config, app_id: str, age_bands: list[str]) -> tuple[str, dict]:
    body = {"1": age_band_codes(age_bands), "2": {}, "11": True, "12": 0}
    return "target audience", _patch(cfg, app_id, "targetAudienceContent", body, _TARGET_AUDIENCE_MASK)


def write_no_data_collection(cfg: Config, app_id: str) -> tuple[str, dict]:
    """Data safety: 'my app does not collect or share any of the required user data
    types' (question 5 = false), submitted (not draft)."""
    return "data safety declaration", _declaration(
        cfg, app_id, "POLICY_DECLARATION_ID_PSL", 3, [{"1": 5, "9": {"1": False}}])


def _declaration(cfg: Config, app_id: str, decl_key: str, decl_id: int, responses: list[dict]) -> dict:
    return {"method": "POST",
            "url": f"{_BASE}{cfg.developer_id}/apps/{app_id}/declarations/{decl_key}",
            "body": {"1": {"1": _app_ref(cfg, app_id), "2": decl_id}, "2": responses, "5": False},
            "query": "&%24httpMethod=PATCH"}


def write_app_access_unrestricted(cfg: Config, app_id: str) -> tuple[str, dict]:
    """Sign-in details: 'No — no part of my app is restricted'."""
    return "sign-in details (no restricted access)", _patch(
        cfg, app_id, "testingCredentials", {"1": False, "3": True},
        ["android_testing_consent", "credentials", "login_required"])


def write_no_financial_features(cfg: Config, app_id: str) -> tuple[str, dict]:
    return "financial features (none)", _declaration(
        cfg, app_id, "POLICY_DECLARATION_ID_FINANCE", 20, [{"1": 87, "6": {"1": [130]}}])


def write_no_health_features(cfg: Config, app_id: str) -> tuple[str, dict]:
    return "health features (none)", _declaration(
        cfg, app_id, "POLICY_DECLARATION_ID_HEALTH", 26, [{"1": 185, "6": {"1": [330]}}])


def write_not_government(cfg: Config, app_id: str) -> tuple[str, dict]:
    return "government apps (no)", _declaration(
        cfg, app_id, "POLICY_DECLARATION_ID_GOVERNMENT_APPS", 10, [{"1": 78, "9": {"1": False}}])


async def set_content_rating_no_content(cfg: Config, app_id: str, email: str,
                                        progress=None) -> dict:
    """Complete the IARC content-rating questionnaire as 'All other app types' with
    every content question answered No, and apply the resulting rating. Returns
    the applied ratings [{"1": authority, "3": rating id, "4": label}, …]. Four
    round trips: the questionnaire id and the revision come from earlier answers."""
    import json
    if "@" not in (email or ""):
        raise PlayConsoleError(f"content rating needs a contact email, got {email!r}")
    base = f"{_BASE}{cfg.developer_id}/apps/{app_id}/contentRating"
    app_ref = _app_ref(cfg, app_id)

    (st, txt), (st2, txt2) = await console_rpc(cfg, [
        {"method": "POST", "url": base + ":startFilledQuestionnaire", "body": {"1": app_ref}, "query": ""},
        {"method": "GET", "url": base + "/lastFilledIarcQuestionnaire", "body": None, "query": ""}])
    _check("content rating: start questionnaire", st, txt)
    _check("content rating: read questionnaire", st2, txt2)
    q = json.loads(txt2)
    q_id = q["1"]["3"]["1"]
    version = q.get("2")
    if version != IARC_VERSION:
        raise PlayConsoleError(
            f"IARC questionnaire version is {version!r}; the answer set carried here is for "
            f"{IARC_VERSION}, so nothing was submitted. Capture the new version's question ids "
            f"from the console first.")
    q_ref = {**app_ref, "3": {"1": q_id}}
    if progress:
        progress(f"content rating: questionnaire {q_id} started (version {version})")

    answers = {"1": [{"1": qid, "2": [aid]} for qid, aid in IARC_NO_CONTENT_ANSWERS]}
    body = {"1": q_ref, "2": IARC_VERSION, "3": email, "4": answers, "5": 1, "7": "en-GB"}
    (st, txt), (st2, txt2) = await console_rpc(cfg, [
        {"method": "POST", "url": f"{base}/{q_id}/filledIarcQuestionnaire", "body": body,
         "query": "&%24httpMethod=PATCH&updateMask.paths=answers&updateMask.paths=email_address"
                  "&updateMask.paths=language_code"},
        {"method": "POST", "url": f"{base}/{q_id}:calculate", "body": {"1": q_ref}, "query": ""}])
    _check("content rating: save answers", st, txt)
    _check("content rating: calculate", st2, txt2)
    calc = json.loads(txt2)
    revision = calc.get("3")
    ratings = calc.get("1", {}).get("2", {}).get("1", [])
    if revision is None:
        raise PlayConsoleError(f"content rating: calculate returned no revision: {txt2[:300]}")
    if progress:
        progress("content rating: answers saved, rating calculated: "
                 + ", ".join(r.get("4", "?") for r in ratings))

    (st, txt), (st2, txt2) = await console_rpc(cfg, [
        {"method": "POST", "url": f"{base}/{q_id}:applyRating", "body": {"1": q_ref, "2": revision}, "query": ""},
        {"method": "GET", "url": base + "/lastFilledIarcQuestionnaire", "body": None, "query": ""}])
    _check("content rating: apply", st, txt)
    _check("content rating: read back", st2, txt2)
    state = json.loads(txt2).get("5")
    if state != 4:
        raise PlayConsoleError(f"content rating: applied, but the questionnaire reads back as "
                               f"state {state} ({IARC_STATES.get(state, '?')}), not 4 APPLIED")
    if progress:
        progress("content rating: applied")
    return ratings


async def delete_draft_app(cfg: Config, app_id: str, confirm_package: str) -> str:
    """Delete a never-published app. Refuses unless `confirm_package` equals the
    package the console reports for that app id, so a wrong id cannot delete
    another app. Returns the deleted app's name."""
    import json
    (st, txt), = await console_rpc(cfg, [{"method": "GET", "url": f"{_BASE}{cfg.developer_id}/appSummaries/{app_id}",
                                          "body": None, "query": ""}])
    _check("read app", st, txt)
    summary = json.loads(txt)
    name, package = summary.get("2", "?"), summary.get("5")
    if not package or package != (confirm_package or "").strip():
        raise PlayConsoleError(
            f"app {app_id} is {name!r} with package {package!r}; --confirm-package must be exactly "
            f"that package. Nothing was deleted.")
    (st, txt), = await console_rpc(cfg, [{"method": "POST", "url": f"{_BASE}{cfg.developer_id}/apps/{app_id}/deleteV2",
                                          "body": {"1": _app_ref(cfg, app_id)}, "query": "&%24httpMethod=DELETE"}])
    _check(f"delete app {app_id} ({name})", st, txt)
    return name


async def push_all(cfg: Config, writes: list[tuple[str, dict]], progress=None) -> None:
    """Send the writes in order through ONE console tab; stop at the first non-200
    and name it. `progress(name)` is called after each successful write."""
    if not writes:
        return
    results = await console_rpc(cfg, [req for _, req in writes])
    for (name, _), (st, txt) in zip(writes, results):
        _check(name, st, txt)
        if progress:
            progress(name)


# ------------------------------------------------------------------ reads

def decode_proto(b: bytes) -> list[tuple[int, object]]:
    """Protobuf wire format -> [(field, value)]; a length-delimited value becomes a
    str when it is printable UTF-8 text, else a nested list, else bytes. Enough to
    read the startupData payloads; not a general decoder."""
    i, out = 0, []

    def varint() -> int:
        nonlocal i
        r = sh = 0
        while True:
            c = b[i]; i += 1
            r |= (c & 0x7F) << sh; sh += 7
            if not c & 0x80:
                return r

    def as_text(chunk: bytes):
        try:
            t = chunk.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return t if t.isprintable() else None

    while i < len(b):
        tag = varint(); fn, wt = tag >> 3, tag & 7
        if wt == 0:
            out.append((fn, varint()))
        elif wt == 2:
            n = varint(); chunk = b[i:i + n]; i += n
            text = as_text(chunk)
            if text is not None and (not chunk or chunk[0] >= 0x20):
                out.append((fn, text))
                continue
            try:
                out.append((fn, decode_proto(chunk)))
            except (IndexError, ValueError):
                out.append((fn, chunk))
        elif wt == 1:
            i += 8; out.append((fn, "<fixed64>"))
        elif wt == 5:
            i += 4; out.append((fn, "<fixed32>"))
        else:
            raise ValueError(f"bad wire type {wt}")
    return out


def _payload(text: str) -> list[tuple[int, object]]:
    import json
    d = json.loads(text)
    raw = d.get("1", {}).get("2")
    return decode_proto(base64.b64decode(raw)) if raw else []


def _field(msg, n: int):
    for k, v in msg:
        if k == n:
            return v
    return None


@dataclass
class AppContent:
    privacy_policy_url: str | None
    ads: str | None                    # "NO_ADS" | "HAS_ADS" | None (not declared)
    category: str | None
    contact_email: str | None
    contact_phone: str | None
    contact_website: str | None
    target_age_bands: list[str]
    data_safety_declared: bool         # the PSL declaration has a submission time
    content_rating: str | None         # e.g. "Everyone / PEGI 3 / USK: All ages / Rated for 3+"
    advertising_id_declared: bool = False   # the ADVERTISING_ID declaration has a submission time

    def needs_attention(self) -> list[str]:
        """App-content items Google requires of every app that are still unset."""
        return [name for name, done in (("privacy policy", self.privacy_policy_url),
                                        ("advertising ID declaration", self.advertising_id_declared))
                if not done]


def _declared(text: str) -> bool:
    """policyDeclarations:startupData -> {1: {1: question, 2: {submit time}}, …}:
    a declaration is submitted when its head carries a submission time."""
    head = _field(_payload(text), 1)
    return isinstance(head, list) and isinstance(_field(head, 2), list)


def _declaration_read(cfg: Config, app_id: str, decl_id: int) -> dict:
    return {"method": "POST", "url": f"{_BASE}apps/appContent/policyDeclarations:startupData",
            "body": {"13": {"1": _app_ref(cfg, app_id), "2": decl_id}}, "query": ""}


async def read_app_content(cfg: Config, app_id: str) -> AppContent:
    import json
    calls = [_startup(cfg, app_id, "privacyPolicy"),
             _startup(cfg, app_id, "adsDeclaration"),
             _startup(cfg, app_id, "targetAudienceContent"),
             _declaration_read(cfg, app_id, 3),               # Data safety (PSL)
             {"method": "GET", "url": f"{_BASE}{cfg.developer_id}/apps/{app_id}/storesettings",
              "body": None, "query": ""},
             {"method": "GET",
              "url": f"{_BASE}{cfg.developer_id}/apps/{app_id}/contentRating/filledQuestionnaireOverviews",
              "body": None, "query": "&filter=submitted"},
             _declaration_read(cfg, app_id, 6)]               # Advertising ID
    res = await console_rpc(cfg, calls)
    for name, (st, txt) in zip(["privacyPolicy", "adsDeclaration", "targetAudienceContent",
                                "policyDeclarations", "storesettings", "contentRating",
                                "advertisingIdDeclaration"], res):
        _check(f"read {name}", st, txt)

    pp = _payload(res[0][1])                       # {1: {1: url}}
    inner = _field(pp, 1)
    privacy = _field(inner, 1) if isinstance(inner, list) else None

    ads_code = _field(_payload(res[1][1]), 1)      # {1: enum}
    ads = {1: "NO_ADS", 2: "HAS_ADS"}.get(ads_code) if isinstance(ads_code, int) else None

    ta = _payload(res[2][1])                       # {1: {1: [bands]}}: packed repeated enum
    bands_msg = _field(ta, 1)
    bands: list[str] = []
    if isinstance(bands_msg, list):
        raw = _field(bands_msg, 1)
        if isinstance(raw, list):
            bands = [_AGE_NAMES.get(v, str(v)) for _, v in raw]
        elif isinstance(raw, (bytes, str)):
            bands = [_AGE_NAMES.get(v, str(v)) for v in (raw.encode() if isinstance(raw, str) else raw)]
        elif isinstance(raw, int):
            bands = [_AGE_NAMES.get(raw, str(raw))]

    ss = json.loads(res[4][1])
    cat_code = ss.get("3", {}).get("1")
    contact = ss.get("4", {})

    submitted = json.loads(res[5][1]).get("1", [])      # newest submitted questionnaire first
    rating = None
    if submitted:
        labels = []
        for r in submitted[0].get("10", []):
            if r.get("4") and r["4"] not in labels:
                labels.append(r["4"])
        rating = " / ".join(labels) or None
    return AppContent(
        privacy_policy_url=privacy if isinstance(privacy, str) and privacy else None,
        ads=ads,
        category=_CATEGORY_NAMES.get(cat_code, str(cat_code)) if cat_code is not None else None,
        contact_email=contact.get("1"), contact_phone=contact.get("2"),
        contact_website=contact.get("3"),
        target_age_bands=bands, data_safety_declared=_declared(res[3][1]), content_rating=rating,
        advertising_id_declared=_declared(res[6][1]))
