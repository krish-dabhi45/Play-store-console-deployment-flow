"""Two contracts:

  PlayInput       — the input FILE (play_input.json). Everything a deploy needs
                    comes from here; the LLM only writes listing prose from it.
  DeploymentSpec  — the manufactured desired store state (spec.json). Single
                    source of truth for the executor (PRD §8).

API field names are verified against the androidpublisher v3 discovery doc.
Length limits are Play Console Help policy — the API does not publish them.
Every store constraint learned via hardening (PRD §14) is added here or in
validate.py, with a test.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Play Console Help (store listing + release notes). Not in the API schema.
TITLE_MAX = 30
SHORT_DESCRIPTION_MAX = 80
FULL_DESCRIPTION_MAX = 4000
RELEASE_NOTES_MAX = 500

Track = Literal["internal", "alpha", "beta", "production"]
ReleaseStatus = Literal["draft", "inProgress", "halted", "completed"]  # discovery enum, minus statusUnspecified
# edits.images.upload imageType enum (discovery), minus appImageTypeUnspecified.
# Only the types InputMedia.by_type can actually produce. The discovery enum also
# has tvScreenshots/wearScreenshots/tvBanner; there is no input field for them, so
# listing them here would promise support that does not exist.
ImageType = Literal["phoneScreenshots", "sevenInchScreenshots", "tenInchScreenshots",
                    "icon", "featureGraphic"]
# Max images per type (Play Console Help). icon/featureGraphic are singletons.
IMAGE_MAX = {"phoneScreenshots": 8, "sevenInchScreenshots": 8, "tenInchScreenshots": 8,
             "icon": 1, "featureGraphic": 1}


# ---------------------------------------------------------------- DeploymentSpec

class Listing(BaseModel):
    model_config = ConfigDict(frozen=True)

    locale: str = Field(min_length=1)  # BCP-47, e.g. "en-US"
    title: str = Field(min_length=1, max_length=TITLE_MAX)
    short_description: str = Field(min_length=1, max_length=SHORT_DESCRIPTION_MAX)
    full_description: str = Field(min_length=1, max_length=FULL_DESCRIPTION_MAX)


class Release(BaseModel):
    model_config = ConfigDict(frozen=True)

    version_codes: list[int] = Field(min_length=1)
    status: ReleaseStatus
    name: str = ""                # the release name shown on the track; "" -> Google auto-names it
    user_fraction: float | None = None
    release_notes: dict[str, str] = Field(default_factory=dict)  # locale -> text
    all_countries: bool = False   # True -> countryTargeting.includeRestOfWorld (every country)

    @field_validator("release_notes")
    @classmethod
    def _notes_limit(cls, v: dict[str, str]) -> dict[str, str]:
        for locale, text in v.items():
            if len(text) > RELEASE_NOTES_MAX:
                raise ValueError(f"release_notes[{locale}] is {len(text)} chars > {RELEASE_NOTES_MAX}")
        return v

    @model_validator(mode="after")
    def _rollout_rule(self) -> "Release":
        # Discovery: userFraction "0 < fraction < 1", only with inProgress/halted.
        # Full rollout = "completed" with NO userFraction; never send 1.0.
        if self.status == "inProgress":
            if self.user_fraction is None or not (0 < self.user_fraction < 1):
                raise ValueError("user_fraction must be set and in (0, 1) exclusive "
                                 "when status='inProgress'")
        elif self.status != "halted" and self.user_fraction is not None:
            raise ValueError(f"user_fraction must be unset when status={self.status!r}")
        return self


class TrackSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    track: Track
    release: Release


def canonical_phone(v: str) -> str:
    """The form Google stores a contact phone in: whitespace removed. Observed live —
    "+91 9825058754" is read back as "+919825058754" by both edits.details and the
    console. Applied at the input and spec boundaries, so what is sent equals what is
    stored and a re-run diffs clean instead of re-patching details every time. Only
    whitespace is touched: no other normalization has been observed, so none is guessed."""
    return "".join((v or "").split())


class AppDetails(BaseModel):
    """edits.details (AppDetails in discovery): contactEmail, contactWebsite,
    contactPhone, defaultLanguage."""
    model_config = ConfigDict(frozen=True)

    contact_email: str = Field(min_length=3, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    contact_website: str = ""
    contact_phone: str = ""
    default_language: str = Field(min_length=2)

    @field_validator("contact_phone")
    @classmethod
    def _canonical_phone(cls, v: str) -> str:
        return canonical_phone(v)


class DataCollectionFact(BaseModel):
    """Ground truth about what the app does with data — human-owned, never LLM-invented."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    data_type: str = Field(min_length=1)
    collected: bool
    shared: bool
    purpose: list[str] = Field(min_length=1)
    optional: bool


class DataSafety(BaseModel):
    """API body is {"safetyLabels": "<CSV text>"} (discovery:
    SafetyLabelsUpdateRequest). Rendered deterministically from facts, never by the LLM."""
    model_config = ConfigDict(frozen=True)

    safety_labels_csv: str

    @field_validator("safety_labels_csv")
    @classmethod
    def _has_header(cls, v: str) -> str:
        if not v or "\n" not in v:
            raise ValueError("data safety CSV must at least carry its header line")
        return v


class DeploymentSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    package_name: str = Field(min_length=1)
    app_name: str = ""   # passthrough from PlayInput.app.name; never pushed, used by title_rules
    aab_path: str | None = None
    details: AppDetails
    listings: dict[str, Listing] = Field(min_length=1)       # locale -> Listing
    images: dict[str, dict[ImageType, list[str]]] = Field(default_factory=dict)  # locale -> type -> paths
    track: TrackSpec
    data_safety: DataSafety | None = None   # None until the Console CSV template is mapped

    @field_validator("listings")
    @classmethod
    def _locale_keys_match(cls, v: dict[str, Listing]) -> dict[str, Listing]:
        for locale, listing in v.items():
            if listing.locale != locale:
                raise ValueError(f"listings key {locale!r} != Listing.locale {listing.locale!r}")
        return v

    @field_validator("images")
    @classmethod
    def _image_counts(cls, v: dict[str, dict[str, list[str]]]) -> dict:
        for locale, by_type in v.items():
            for image_type, paths in by_type.items():
                if len(paths) > IMAGE_MAX[image_type]:
                    raise ValueError(f"images[{locale}][{image_type}]: {len(paths)} files > "
                                     f"max {IMAGE_MAX[image_type]}")
        return v


# ---------------------------------------------------------------- PlayInput (the input file)

class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class InputApp(_In):
    package_name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$")
    name: str = Field(default="", max_length=30)   # the name the app shell was created with
    default_locale: str = "en-US"
    locales: list[str] = Field(default_factory=list)  # extra listing languages; default locale always included
    # The numeric Play Console app id (from the console URL: .../app/<THIS>/…). Needed
    # only to push App content to an app that ALREADY exists; on a create the flow
    # captures it. The androidpublisher API is keyed by package and never exposes it.
    app_id: str = Field(default="", pattern=r"^\d*$")
    # Console App content -> App category (--category). The androidpublisher API has no
    # category field (verified against discovery); pushed via the console endpoints.
    category: str = ""


class InputAppContent(_In):
    """Answers to Play Console's App content declarations — human ground truth, never
    LLM-written. They drive the console-side push (`python -m playconsole` flags,
    guide §5). The tool only carries the "no / none" side of the four declarations
    below (only that was captured), so setting one True means "the app HAS this" and
    the flow leaves it for you to fill in the console rather than sending a guess."""
    # --ads yes | no. No default: it is a declaration to Google, so a full run refuses
    # an input that does not answer it (input_validator, ads.missing).
    contains_ads: bool | None = None
    # Advertising ID declaration. None (default) = read it from release.aab_path: "No"
    # (--no-advertising-id) is sent when no manifest in the bundle declares
    # com.google.android.gms.permission.AD_ID. True = the app uses it; only the "No"
    # answer was captured, so the declaration is then left for you in the console.
    uses_advertising_id: bool | None = None
    # Target audience: every band from 13 up by default (under-13 is not supported —
    # it adds the Families-policy steps, which were never captured).
    target_age_bands: list[str] = Field(default_factory=lambda: ["13_15", "16_17", "18_PLUS"])
    sign_in_required: bool = False           # False -> --no-sign-in-required (app access)
    has_financial_features: bool = False     # False -> --no-financial-features
    has_health_features: bool = False        # False -> --no-health-features
    is_government_app: bool = False          # False -> --not-government
    # Data safety: False -> the form is answered "No" (collects/shares no required user
    # data) and saved (--no-data-collection). True switches that off; the real answers
    # then come from the console export in data_safety.csv_path.
    collects_user_data: bool = False
    # Content rating: only the all-"No" IARC questionnaire is captured, so this holds
    # the rating contact email; leave "" to use contact.email. Any app with games,
    # UGC, purchases, etc. must be rated in the console instead.
    rate_content_all_no: bool = True


class InputConcept(_In):
    pitch: str = Field(min_length=1)
    features: list[str] = Field(default_factory=list)
    audience: str = ""
    tone: str = "clear, friendly"
    changelog: list[str] = Field(default_factory=list)   # empty = first release, no notes


class InputContact(_In):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    website: str = ""
    phone: str = ""

    @field_validator("phone")
    @classmethod
    def _canonical_phone(cls, v: str) -> str:
        return canonical_phone(v)     # the input may be written for humans; Google stores it stripped


class InputUrls(_In):
    # Console-only (App content -> Privacy policy); no androidpublisher field. Google
    # requires one for every app: `run` refuses to start without it.
    privacy_policy_url: str = ""


class InputRelease(_In):
    track: Track = "internal"
    aab_path: str | None = None
    version_codes: list[int] = Field(min_length=1)
    name: str = ""                # release name on the track; "" -> Google auto-names it "<versionName> (<code>)"
    # A never-published ("draft") app accepts only status "draft" releases until its
    # first publish from the Console. [VERIFY on the first real run.]
    status: ReleaseStatus = "completed"
    user_fraction: float | None = None
    all_countries: bool = False   # target the release at every country (includeRestOfWorld)


class InputDataSafety(_In):
    # Google's Data Safety form is a fixed questionnaire keyed by question ids that
    # exist only in the CSV exported from Play Console (App content -> Data safety
    # -> Export to CSV). Nothing in this repo or the API defines those ids, so the
    # CSV is never generated here: the operator exports it, fills it in, and points
    # at it. It is validated for shape and then sent byte for byte.
    csv_path: str | None = None
    # Answers to write into the exported template's "Response value" column, keyed
    # by that template's own machine-readable ids (question id, or
    # "question_id::response_id" for a per-choice row) -> the value the export uses.
    # The ids come from the operator's own export; nothing here invents them. When
    # set, the CSV at csv_path is treated as the TEMPLATE and filled deterministically
    # (deploy/data_safety.render); when unset, csv_path is sent as-is. Human-owned
    # ground truth, never LLM-written.
    answers: dict[str, str] | None = None
    # The app's data facts in plain terms. Human-owned ground truth, kept so the
    # person filling Google's questionnaire has the answers in one place. Never
    # pushed and never LLM-written.
    collected: list[DataCollectionFact] = Field(default_factory=list)


class InputMedia(_In):
    """Image files for the DEFAULT locale's listing (other locales inherit it in Play)."""
    phoneScreenshots: list[str] = Field(default_factory=list)
    sevenInchScreenshots: list[str] = Field(default_factory=list)
    tenInchScreenshots: list[str] = Field(default_factory=list)
    icon: str | None = None
    featureGraphic: str | None = None

    def by_type(self) -> dict[str, list[str]]:
        """Present as the Play Console's Store listing lays the sections out, in order:
        Common visual assets (app icon, feature graphic), then Phone screenshots, then
        Tablet screenshots (7-inch, 10-inch). Empty slots are omitted, so the plan and
        the READY-TO-PUBLISH summary read top-to-bottom the way the console does."""
        out: dict[str, list[str]] = {}
        for k in ("icon", "featureGraphic"):          # Common visual assets
            if getattr(self, k):
                out[k] = [getattr(self, k)]
        for k, v in (("phoneScreenshots", self.phoneScreenshots),          # Phone
                     ("sevenInchScreenshots", self.sevenInchScreenshots),  # Tablet 7"
                     ("tenInchScreenshots", self.tenInchScreenshots)):     # Tablet 10"
            if v:
                out[k] = v
        return out


class PlayInput(_In):
    app: InputApp
    concept: InputConcept
    contact: InputContact
    urls: InputUrls = Field(default_factory=InputUrls)
    release: InputRelease
    data_safety: InputDataSafety = Field(default_factory=InputDataSafety)
    app_content: InputAppContent = Field(default_factory=InputAppContent)
    media: InputMedia = Field(default_factory=InputMedia)

    @property
    def all_locales(self) -> list[str]:
        return [self.app.default_locale] + [l for l in self.app.locales if l != self.app.default_locale]
