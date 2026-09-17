# PRD — Google Play Deployment Pipeline (manufacture → validate → deploy → harden)

**Status:** Implementation-ready specification.
**Audience:** any engineer or AI agent implementing this from scratch.
**Rule for the implementer:** every concrete value here is either (a) **VERIFIED**
against the live Google Play Developer API v3 reference, or (b) marked **[VERIFY
VS DISCOVERY]**, meaning you MUST read the exact field names/enums from the
androidpublisher v3 discovery document before coding that body — do not invent
them. Nothing in this document is optional unless it says "OPTIONAL".

---

## 1. Purpose & scope

### 1.1 Problem
Deploying an app to Google Play repeatedly broke on the same classes of error
(field-length, wrong enum, missing locale, transient 5xx). Each break required a
manual fix, and the same break recurred on the next app. We want a pipeline where
(1) the deploy steps are **fixed and deterministic**, (2) errors are surfaced
**safely** (nothing half-published), and (3) every data error is fixed **at the
root in versioned code + a regression test** so that error class becomes
structurally impossible and never recurs.

### 1.2 The system in one sentence
An LLM manufactures store metadata into a **typed contract**; a deterministic
executor **dry-runs then commits** that contract to Google Play; any data error
**halts safely** and is turned into a **permanent code fix + test** offline.

### 1.3 In scope
- Manufacturing store listing prose via LLM, plus a Data Safety CSV rendered
  deterministically from the input's data facts (no LLM in that path).
- A typed `DeploymentSpec` contract with full validation.
- A deterministic Play executor: read remote state → plan → **validate (dry run)** →
  commit → Data Safety POST, with idempotent re-entry.
- Error classification, deterministic retry, safe halt, an error ledger.
- An offline "hardening" step: ledger → proposed code fix + regression test.
- Integration with the existing browser-based **app-shell create** tool (`playconsole`).

### 1.4 Out of scope (non-goals)
- Creating the app shell itself — already implemented in `playconsole/` (browser/CDP).
  This pipeline runs AFTER the shell exists and a `packageName` is bound.
- Building/compiling the Android app (the `.aab` is an input).
- Any LLM authority over the commit sequence or irreversible actions.
- Fully autonomous code changes (the hardening step PROPOSES; a human approves).

### 1.5 Success criteria (measurable)
1. A deploy that would violate a known store rule is rejected **before** any store
   call (at manufacture/validate time), with a named error.
2. No partial publish is ever possible: either the atomic edit commits fully or the
   live app is unchanged.
3. Re-running a completed deploy is a no-op (idempotent).
4. Every data error that reaches the store exactly once produces (a) a safe halt,
   (b) a ledger entry, and (c) after hardening, a schema/validator change + a test
   that fails if the error recurs.
5. The pipeline is resumable: a crash mid-run re-enters and skips finished phases.

---

## 2. Glossary
- **DeploymentSpec** — the typed (Pydantic) contract describing the desired store
  state for one app version. Single source of truth for a deploy.
- **Manufacturing** — LLM filling the content fields of a DeploymentSpec.
- **Executor** — deterministic code that reads/plans/validates/commits to Play.
- **Edit** — Google's atomic transaction object (`edits.insert` … `edits.commit`).
- **Dry run** — `edits.validate`: checks an edit can commit WITHOUT applying it.
- **Error ledger** — machine-readable record of every error a run hit + its cause.
- **Hardening** — offline step turning a ledger entry into a permanent code fix + test.
- **Root fix** — a versioned code change (schema/validator/prompt) + a regression
  test, as opposed to a runtime workaround ("patch").

---

## 2A. Pipeline phases (end-to-end) — what each phase does

A run moves through fixed phases. Each row states what goes in, what happens, what
comes out, who owns it (LLM / deterministic code / human), and the failure behavior.

| # | Phase | Input | Process | Output | Owner | On failure |
|---|---|---|---|---|---|---|
| **P0** | Precondition | `package_name` | probe that the app shell exists (`get_state` / `edits.insert`) | confirmed package | deterministic | `NOT_FOUND` → instruct user to run `playconsole` create first |
| **P1** | Intake | brief + details (see §9.1) | normalize + validate human input into a typed `Intake` | `Intake` object | deterministic | halt: missing/invalid required input |
| **P2** | Manufacture | `Intake` | LLM writes listing prose; data-safety CSV rendered deterministically from facts | draft `DeploymentSpec` | **LLM** | the repair loop re-prompts on a validation error; else `ManufactureError` |
| **P3** | Validate | draft `DeploymentSpec` | schema + structural + policy checks, all local | validated `DeploymentSpec` | deterministic | `ValidationHalt` (named codes) — **no store call** |
| **P4** | Aggregate | validated spec | persist as single source of truth (`spec.json`, `spec_hash` → `run_id`) | run record | deterministic | — |
| **P5** | Plan | spec + remote state | read remote (`get_state`), diff → ordered `Ops` | `Plan` | deterministic | — |
| **P6** | Gate | `Plan` | approve irreversible ops (prod / rollout) | approved `Plan` | **human** | `Halt("declined")` |
| **P7** | Deploy | approved `Plan` | Data-Safety POST → open edit → apply ops → **validate (dry run)** → commit | committed edit | deterministic | classify → retry / halt+ledger; edit deleted on failure |
| **P8** | Harden | ledger (after a halt) | propose root fix = code change + regression test | `RootFixProposal` | LLM draft + **human approve** | — |

P0–P7 are the deploy path (every run). **P8 is offline, only after a halt.** The
only phases with non-deterministic behavior are P2 (manufacture) and P8 (harden
draft); neither touches the live store.

### 2A.1 Console-only preconditions (NOT covered by the API — required for PRODUCTION)
These are **one-time per app**, set in the Play Console UI (no androidpublisher
endpoint exists for them — VERIFIED), and a **production publish is blocked without
them**:
- **Content rating (IARC questionnaire)** — required before an app/update publishes.
- **Target audience & content**, and the **ads declaration** — required, and gate the
  content-rating step.

Treatment (same pattern as the browser `create` step): P0 must **detect** whether
these are complete (read app state / attempt a production `edits.validate` and catch
the specific error) and, if not, **HALT** with a message telling the operator to
complete them once in the console. This tool does **not** automate them. For
**internal / closed-testing** tracks these are typically not blocking, so the fully
automated path is testing-track deploys; production requires this one-time console
bootstrap first.

---

## 3. Verified external API facts (Google Play Developer API v3)

Base URL: `https://androidpublisher.googleapis.com/androidpublisher/v3`
OAuth scope (REQUIRED): `https://www.googleapis.com/auth/androidpublisher`

| Operation | Method + path | Notes | Status |
|---|---|---|---|
| Open edit | `POST /applications/{pkg}/edits` (body `{}`) → `{id, expiryTimeSeconds}` | starts a transaction | VERIFIED |
| Upload AAB | `POST /upload/androidpublisher/v3/applications/{pkg}/edits/{editId}/bundles` (media upload) → `{versionCode, sha256}` | 2-min timeout recommended | VERIFIED |
| Set listing | `PATCH/PUT /applications/{pkg}/edits/{editId}/listings/{language}` | body = Listing resource | VERIFIED (method) / body **[VERIFY VS DISCOVERY]** |
| Upload image | `POST …/edits/{editId}/listings/{language}/{imageType}` (media) | screenshots/icons | VERIFIED (method) |
| Set track | `PUT /applications/{pkg}/edits/{editId}/tracks/{track}` | body = Track resource (releases[]) | VERIFIED (method) / body **[VERIFY VS DISCOVERY]** |
| **Dry run** | `POST /applications/{pkg}/edits/{editId}:validate` (body empty) → AppEdit | **changes NOT applied to live app** | VERIFIED |
| Commit | `POST /applications/{pkg}/edits/{editId}:commit` (body empty) → AppEdit | **atomic, all-or-nothing** | VERIFIED |
| Abandon edit | `DELETE /applications/{pkg}/edits/{editId}` | call on failure to release the edit | VERIFIED |
| **Data Safety** | `POST /applications/{pkg}/dataSafety` | **SEPARATE from the edit chain**; body = safety-labels declaration | VERIFIED (endpoint) / body **[VERIFY VS DISCOVERY]** |

**Enum values to confirm against discovery before coding** (do NOT hardcode from
memory): Track release `status` (draft / inProgress / halted / completed / …),
staged rollout `userFraction` semantics (0.0–1.0, used with inProgress), image
types, listing field names. Fetch the discovery doc:
`GET https://androidpublisher.googleapis.com/$discovery/rest?version=v3`.

**Hard rule:** Data Safety is NOT part of the edit. It is committed by its own POST
and is not covered by the edit's atomicity. Sequence it explicitly (see §11).

### 3.1 Resolved resource schemas (fetched from the live API reference — use these EXACT names)

**Listing** — `PUT .../edits/{editId}/listings/{language}` (`language` is the path param):
```json
{ "language": "en-US", "title": "…", "shortDescription": "…",
  "fullDescription": "…", "video": "https://youtu.be/… (optional)" }
```
Field names are VERIFIED. Max lengths are **policy, not returned by the API** — seed
constraints from Play policy (commonly title 30, shortDescription 80,
fullDescription 4000) and **[VERIFY current policy]** at build time.

**Track** — `PUT .../edits/{editId}/tracks/{track}` (`track` is the path param):
```json
{ "track": "internal|alpha|beta|production",
  "releases": [ {
      "name": "optional; auto-generated if unset",
      "versionCodes": ["123"],                         // STRINGS (int64), NOT ints
      "status": "draft|inProgress|halted|completed",   // EXACT enum (also statusUnspecified)
      "userFraction": 0.2,                             // ONLY with status=inProgress; 0<f<1 EXCLUSIVE
      "releaseNotes": [ {"language": "en-US", "text": "…"} ],
      "countryTargeting": { }                          // optional
  } ] }
```
**Rollout rule (critical, VERIFIED):** full rollout = `status:"completed"` with **no**
`userFraction`. Staged rollout = `status:"inProgress"` + `userFraction` in (0,1),
**exclusive** — never send `userFraction: 1.0`.

**Data Safety** — `POST .../applications/{packageName}/dataSafety` — **NOT a JSON object:**
```json
{ "safetyLabels": "<the TEXT of Google's Data Safety CSV>" }
```
`safetyLabels` is the **contents of a CSV** in Google's Data Safety format — a flat
string, no nested objects. Template + column spec: Play Console Help Center answer
`10787469`. The manufacturing step GENERATES this CSV from `data_collection_facts`.
**[VERIFY]** the current CSV columns from that Help Center article before coding.

---

## 4. Tech stack & dependencies (pin these)

- **Language:** Python ≥ 3.12 (matches existing `playconsole`/ASC pipeline).
- `google-api-python-client` — the androidpublisher client (edits + applications).
- `google-auth` — service-account OAuth2 credentials.
- `pydantic` ≥ 2 — the `DeploymentSpec` typed contract + validation.
- `httpx` — the transport for the vendored NVIDIA NIM client (`deploy/llm.py`).
  The generate→validate→repair loop that keeps LLM output schema-valid is vendored
  in `deploy/listing_text.py`; no external LLM-framework dependency.
- `tenacity` — deterministic retry/backoff for transient store errors.
- **LLM provider:** NVIDIA NIM (`NVIDIA_*` config). The client is vendored in
  `deploy/llm.py` so this flow is self-contained — it imports no other repo. Do NOT
  introduce a new provider.
- `nodriver` — used only by the existing `playconsole` create step (already present).
- **Store:** SQLite, for run state + ledger.

No other runtime dependencies. `pytest` for tests only.

---

## 5. Repository layout (create exactly this)

```
Play-store-console-deployment-flow/
  playconsole/                 # EXISTING — browser create step (do not modify here)
  deploy/                      # NEW — this PRD
    __init__.py
    config.py                  # env-driven config (mirror playconsole/config.py style)
    spec.py                    # DeploymentSpec + all Pydantic models + constraints
    manufacture.py             # LLM repair loop fills a DeploymentSpec from input
    llm.py                     # NEW — vendored NVIDIA NIM client (no external LLM framework)
    listing_text.py            # NEW — parse/scrub, field checks, run_agent repair loop
    validate.py                # local validation layer (schema + rule functions)
    executor/
      __init__.py
      auth.py                  # service-account credentials → androidpublisher client
      client.py                # thin typed wrappers over edits.* and applications.dataSafety
      state.py                 # remote-state read (get_state)
      plan.py                  # diff DeploymentSpec vs remote → Plan (ordered Ops)
      apply.py                 # execute Plan: edit → validate → commit + dataSafety
    errors.py                  # error taxonomy + classify() + Ledger + LedgerEntry
    retry.py                   # tenacity policies
    runstate.py                # SQLite run-state store (idempotent re-entry)
    harden.py                  # offline: ledger entry → proposed root fix + test stub
    gate.py                    # human approval on irreversible ops
    cli.py                     # entry points: manufacture / plan / deploy / harden / status
  tests/
    deploy/
      test_spec.py             # schema/constraint tests (+ regression tests land here)
      test_plan.py
      test_classify.py
      test_apply_dryrun.py     # integration dry-run test (edits.validate, no commit)
  PRD.md                       # this file
```

---

## 6. Configuration — `deploy/config.py`

Env-driven, `.env` read into a local mapping (never mutate `os.environ`); real env
overrides file — mirror `playconsole/config.py`. Pydantic model `DeployConfig`:

| Field | Env var | Type / default | Meaning |
|---|---|---|---|
| `package_name` | `PLAY_PACKAGE_NAME` | str (required) | reverse-DNS id, e.g. `com.acme.app` |
| `service_account_json` | `PLAY_SERVICE_ACCOUNT_JSON` | str (required) | path to SA key JSON |
| `default_locale` | `PLAY_DEFAULT_LOCALE` | str = `en-US` | required listing locale |
| `target_track` | `PLAY_TARGET_TRACK` | str = `internal` | internal/alpha/beta/production |
| `rollout_fraction` | `PLAY_ROLLOUT` | float = 1.0 | 0.0–1.0 (prod staged rollout) |
| `aab_path` | `PLAY_AAB_PATH` | str \| None | build to upload; None = listing-only |
| `db_path` | `PLAY_DB_PATH` | str = `deploy_runs.db` | SQLite run-state store |
| `max_retries` | `PLAY_MAX_RETRIES` | int = 5 | transient retry cap |
| `backoff_cap_s` | `PLAY_BACKOFF_CAP` | float = 60.0 | retry backoff ceiling |
| `repair_attempts` | `PLAY_REPAIR_ATTEMPTS` | int = 0 | runtime content-repair attempts; **0 = halt-and-harden (default, recommended)** |
| `require_approval` | `PLAY_REQUIRE_APPROVAL` | bool = true | human gate on irreversible ops |
| NVIDIA/LLM fields | `NVIDIA_*`, `LLM_*` | (see `deploy/config.py`) | manufacturing model + key |

Validation: `package_name` matches `^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$`;
`rollout_fraction` in [0,1]; `target_track` in the allowed set.

---

## 7. Auth setup — `deploy/executor/auth.py`

One-time human setup (document in README, not code):
1. Google Cloud Console → create a **service account** → create + download a **JSON key**.
2. Google Play Console → **Users and permissions** → invite the SA email → grant app
   permissions (at minimum: edit store listing, manage production releases as needed).

Code:
```python
from google.oauth2 import service_account
from googleapiclient.discovery import build

SCOPE = "https://www.googleapis.com/auth/androidpublisher"

def make_client(service_account_json: str):
    creds = service_account.Credentials.from_service_account_file(
        service_account_json, scopes=[SCOPE])
    return build("androidpublisher", "v3", credentials=creds, cache_discovery=False)
```
`make_client` returns the discovery-built service; all executor calls go through it.

---

## 8. Data model — `deploy/spec.py` (the contract; this is the anti-misplacement guarantee)

All models are Pydantic v2, `frozen=True` where possible. Constraints ARE the
validation layer — every store rule you know goes here as a field constraint.

```python
from pydantic import BaseModel, Field, field_validator

class Listing(BaseModel):
    locale: str                                   # BCP-47, e.g. "en-US"
    title: str = Field(min_length=1, max_length=30)          # [VERIFY limit vs current policy]
    short_description: str = Field(min_length=1, max_length=80)   # [VERIFY]
    full_description: str = Field(min_length=1, max_length=4000)  # [VERIFY]
    # screenshots/images referenced by path; dimensions validated in validate.py
    phone_screenshots: list[str] = Field(default_factory=list)

class Release(BaseModel):
    version_codes: list[int]                      # serialize to STRINGS for the API: [str(v)]
    status: Literal["draft","inProgress","halted","completed"]   # VERIFIED enum
    user_fraction: float | None = None            # ONLY when status=inProgress; 0<f<1 exclusive
    release_notes: dict[str, str] = Field(default_factory=dict)   # locale -> text; serialize to
                                                  # [{"language":k,"text":v}]
    @model_validator(mode="after")
    def _rollout_rule(self):
        # full rollout = completed + no userFraction; staged = inProgress + (0,1)
        if self.status == "inProgress":
            assert self.user_fraction is not None and 0 < self.user_fraction < 1
        else:
            assert self.user_fraction is None
        return self

class TrackSpec(BaseModel):
    track: str                                    # internal/alpha/beta/production
    release: Release

class DataSafety(BaseModel):
    # The API body is {"safetyLabels": "<CSV text>"} — a flat CSV string, NOT nested
    # JSON (VERIFIED). We keep the typed facts (see Intake.data_collection_facts,
    # §9.1) as the source of truth and RENDER them to Google's Data Safety CSV.
    safety_labels_csv: str                        # generated CSV; POSTed as "safetyLabels"
    @field_validator("safety_labels_csv")
    @classmethod
    def _nonempty_csv(cls, v):
        assert v and v.count("\n") >= 1, "data safety CSV must have a header + rows"
        return v
    # CSV columns come from Google's template (Help Center 10787469) — [VERIFY] and
    # encode the exact column set in the renderer in manufacture.py (§9.5).

class DeploymentSpec(BaseModel):
    package_name: str
    aab_path: str | None = None
    listings: dict[str, Listing]                  # locale -> Listing; MUST include default_locale
    track: TrackSpec
    data_safety: DataSafety

    @field_validator("listings")
    @classmethod
    def _default_locale_present(cls, v):
        # enforced against config.default_locale in validate.py (needs config)
        return v
```

**Rule:** every store constraint you learn (see §14) is added HERE as a field
constraint or in `validate.py`. This file is the one that grows.

---

## 9. Manufacturing — `deploy/manufacture.py` (exactly what the LLM generates)

Output: a fully-populated, schema-valid `DeploymentSpec`. Fields are of three kinds
— **provided** (human), **manufactured** (LLM prose), **derived** (copied
deterministically). The LLM only ever touches "manufactured".

### 9.1 The input contract `Intake` — what the HUMAN provides (never invented)
```python
class DataCollectionFact(BaseModel):        # GROUND TRUTH about the app's behavior
    data_type: str                          # e.g. "email address", "location" [VERIFY vs Data-Safety taxonomy]
    collected: bool
    shared: bool
    purpose: list[str]                      # e.g. ["app_functionality","analytics"] [VERIFY enum]
    optional: bool

class Intake(BaseModel):
    brief: str                              # 1-3 sentence app description
    package_name: str
    category: str                           # Play category enum [VERIFY list]
    locales: list[str]                      # BCP-47; MUST include default_locale
    contact_email: str
    privacy_policy_url: str
    website: str | None = None
    phone: str | None = None
    target_track: str                       # internal/alpha/beta/production
    aab_path: str | None = None
    version_codes: list[int] = []           # the release's build code(s)
    changelog: str | None = None            # raw notes -> release_notes prose
    data_collection_facts: list[DataCollectionFact]   # FACTUAL / LEGAL — human-owned
```

### 9.2 What the LLM MANUFACTURES — prose only, per locale
| Generated field | Generated from | Constraint | Rule |
|---|---|---|---|
| `title` | brief + category | ≤ 30 chars **[VERIFY]** | one per locale |
| `short_description` | brief | ≤ 80 chars **[VERIFY]** | one per locale |
| `full_description` | brief + category | ≤ 4000 chars **[VERIFY]** | plain text unless HTML allowed **[VERIFY]** |
| `release_notes` | `changelog` | per-locale string | only if a release is included |

**Data Safety is NOT in this table** — it is never an LLM output. The CSV is
rendered deterministically from `data_collection_facts` by `render_data_safety_csv`
(§9.5b), one row per fact, verbatim, so the declaration can never invent, add, or
omit what data is collected/shared.

### 9.3 What is DERIVED — deterministic copy, no LLM
`package_name`, `category`, `contact_email`, `privacy_policy_url`, `website`,
`phone`, `version_codes`, `track`, `rollout` → copied verbatim from `Intake`/config
into the `DeploymentSpec`. No generation, no paraphrase.

### 9.4 The call
```python
def manufacture(cfg, inp: PlayInput, client=None) -> DeploymentSpec:
    """The vendored repair loop (listing_text.run_agent) + the NVIDIA NIM client
    (llm.py) force the LLM output to satisfy the per-locale listing checks. The
    prompt carries: (a) pitch + category for prose, (b) the exact per-field length
    limits so the model self-limits. The data-safety CSV is rendered deterministically
    from data_collection_facts, never written by the LLM. On any validation Finding
    the loop re-prompts with the exact error until valid or cfg.llm_max_attempts is
    hit (then ManufactureError). The assembled spec then passes validate_spec() as a
    second gate."""
```
(`PlayInput` is the implemented name of the §9.1 input contract; `client` is
injectable so tests drive the loop with a scripted LLM.)

**Hard rule (legal / safety):** the LLM's authority is limited to writing store
PROSE. It never touches the Data Safety declaration — that CSV is rendered
deterministically from `data_collection_facts` (§9.5b) — and it never invents or
alters package identity, categorization, contact/URL fields, or version codes. The
Data-Safety declaration reflects `data_collection_facts` verbatim by construction,
because no model is in that path.

### 9.5 The manufacturing prompt + the Data-Safety CSV renderer
Two distinct jobs:

**(a) Prose (LLM, via the vendored repair loop)** — one call per locale, each
answer validated against the per-field listing checks before it is accepted:
```
SYSTEM: You write Google Play store listings. Output MUST satisfy the schema.
  Hard limits: title ≤ 30 chars, shortDescription ≤ 80, fullDescription ≤ 4000.
  Plain text. No emojis in title. No claims not supported by the brief.
USER: brief="{intake.brief}" category="{intake.category}" locale="{locale}"
  changelog="{intake.changelog or 'n/a'}"
  Produce: title, short_description, full_description, release_notes (if changelog).
```
`run_agent` validates each answer against the listing checks; on any Finding it
re-prompts with the exact violation (e.g. "title: 34 chars > 30 char limit") and
the model self-corrects.

**(b) Data-Safety CSV (deterministic renderer, NOT the LLM)** — because it's a legal
declaration, do NOT let the model free-write it. A pure function maps facts → CSV:
```python
def render_data_safety_csv(facts: list[DataCollectionFact]) -> str:
    # Emit Google's Data Safety CSV: header row from the current template
    # (Help Center 10787469 — [VERIFY columns]), then one row per fact with
    # data_type, collected, shared, purpose(s), optional — copied verbatim from
    # the human-provided facts. No inference, no added rows.
```
This guarantees the declaration equals the ground truth. The LLM may only help
*normalize* a fact's free-text `data_type`/`purpose` to Google's controlled
vocabulary — and even that output is validated against the allowed enum before use.

---

## 10. Validation layer — `deploy/validate.py`

Three layers, all local, all before any store call:
1. **Schema** — Pydantic (§8). Types, lengths, enums, required fields.
2. **Structural** — cross-field rules (e.g. `default_locale` present in `listings`;
   `user_fraction` set iff `status == inProgress`; `version_codes` non-empty when
   `aab_path` is set).
3. **Content/policy** — the vendored precheck in `deploy/listing_text.py` (banned
   filler, curse words, LLM-artifact scrub) applied during manufacture, plus
   `validate.py`'s title policy and PNG/JPEG file checks before any store call.

```python
def validate_spec(cfg, spec: DeploymentSpec) -> None:
    """Raise ValidationHalt(list_of_named_errors) if any rule fails. Each error has
    a stable code (e.g. 'listing.title.too_long') so the ledger + tests can key on it."""
```
Every new rule discovered via hardening (§14) is added here or in §8, WITH a test.

---

## 10A. Reading remote state & planning — `get_state` / `make_plan`

**`get_state(svc, pkg) -> ObservedState`** — read current remote state. Listings,
tracks and bundles are read INSIDE an edit, so:
1. `edits.insert` → get `editId` (this same edit is reused by apply, so you don't
   open two).
2. `edits.details.get` → contact email, default language, website.
3. `edits.listings.list` (editId) → current listings per locale.
4. `edits.tracks.get` (editId, track) → current releases/version codes/rollout.
5. `edits.bundles.list` (editId) → uploaded bundle version codes.
Return an `ObservedState` dataclass with those. Keep the `editId`.

**Data Safety has no read/GET endpoint** (VERIFIED — the table has only a POST).
Therefore it **cannot be diffed**. Treat it as *write-if-provided*: the POST is
idempotent, so `make_plan` always emits `set_data_safety` when the spec includes it,
and run-state (§13) prevents re-POST within a run.

**`make_plan(cfg, spec, observed) -> Plan`** — deterministic diff, fixed op order:
```
ops = []
if spec.aab_path and str(spec.version_code) not in observed.bundle_version_codes:
    ops += Op("upload_bundle", …, irreversible=False)
for locale, listing in spec.listings.items():
    if observed.listings.get(locale) != listing:      # field-by-field compare
        ops += Op("set_listing", {locale, listing}, irreversible=False)
# images: compare by count/filename hash if you track them; else always set
if release_differs(observed.track(spec.track.track), spec.track.release):
    ops += Op("set_track", …, irreversible=(spec.track.track == "production"
                                            or (spec.track.release.user_fraction or 1) < 1))
# data safety: no read → always include if present
if spec.data_safety:
    ops += Op("set_data_safety", …, irreversible=False)
ops += Op("commit", …, irreversible=(spec.track.track == "production"))
return Plan(ops)   # empty edit_ops => noop (abandon the read edit)
```
`release_differs` compares versionCodes (as strings), status, userFraction, and
releaseNotes. An empty plan means the app already matches desired state → abandon
the read edit (`edits.delete`) and return `noop`.

## 11. Deploy algorithm — `deploy/executor/apply.py` (the fixed steps)

The step SEQUENCE never changes. Only which ops are emitted varies (via the plan diff).

```
FUNCTION deploy(cfg, spec, run_id):
  # 0. idempotent guard
  if runstate.completed(run_id): return runstate.result(run_id)

  # 1. local validation (no store call) — fail fast, cheap
  validate_spec(cfg, spec)                       # ValidationHalt -> stop, ledger, no store call

  # 2. read remote state + compute plan (deterministic diff)
  svc = make_client(cfg.service_account_json)
  observed = get_state(svc, cfg.package_name)
  plan = make_plan(cfg, spec, observed)          # ordered Ops; empty => nothing to do
  if plan.is_empty(): return mark_done(run_id, "noop")

  # 3. gate irreversible ops (prod/rollout) BEFORE opening an edit
  gate(plan, require_approval=cfg.require_approval)   # Halt("declined") if not approved

  # 4. Data Safety FIRST (separate POST, not in the edit)
  if plan.has("set_data_safety") and not runstate.done(run_id, "data_safety"):
    with_retry(lambda: client.set_data_safety(svc, cfg.package_name, spec.data_safety))
    runstate.mark(run_id, "data_safety")

  # 5. open ONE edit, apply all edit-scoped ops
  edit_id = with_retry(lambda: client.insert_edit(svc, cfg.package_name))["id"]
  try:
    for op in plan.edit_ops():                    # upload_bundle, set_listing, set_track
      execute_op(svc, cfg.package_name, edit_id, op)
      runstate.mark(run_id, op.key)

    # 6. DRY RUN — validate the edit against Google WITHOUT publishing
    client.validate_edit(svc, cfg.package_name, edit_id)   # raises on data error

    # 7. commit atomically
    client.commit_edit(svc, cfg.package_name, edit_id)
    runstate.mark(run_id, "committed")
  except Exception as e:
    client.delete_edit(svc, cfg.package_name, edit_id)     # abandon => no partial state
    handle_error(cfg, run_id, e)                           # classify -> retry / halt+ledger
    raise
  return mark_done(run_id, "committed")
```

Notes:
- `edits.validate` (step 6) is the safety gate: data errors surface here with
  nothing published. On any error, the edit is `delete`d → the live app is untouched.
- Transient errors inside `with_retry`/`execute_op` are retried (see §12); a data
  error from `validate` is NOT retried — it halts and is ledgered (§13, §14).

---

## 11A. Deployment detail — exactly what each step pushes

Given a `Plan`, phase P7 performs these ops **in this order**. Each is idempotent —
skipped if its phase is already `done` for the `run_id` (§13). Which of steps 3–6
actually run is decided by the P5 diff: unchanged items emit **no Op**.

| # | Op | API call | Data pushed | Accomplishes | Reversible? |
|---|---|---|---|---|---|
| 1 | `set_data_safety` | `POST /applications/{pkg}/dataSafety` | the mapped `DataSafety` declaration | writes the store's Data-Safety section | yes (re-POST); **outside the edit** |
| 2 | `insert_edit` | `POST …/edits` (body `{}`) | — | opens the atomic transaction | delete to abandon |
| 3 | `upload_bundle` | `POST …/edits/{id}/bundles` (media) | the `.aab` file | registers the build → `versionCode` | staged in edit |
| 4 | `set_listing` (per locale) | `PUT …/edits/{id}/listings/{locale}` | `title`, `short_description`, `full_description` | writes the listing text | staged in edit |
| 5 | `set_images` (per locale, OPTIONAL) | `POST …/edits/{id}/listings/{locale}/{imageType}` (media) | screenshots / feature graphic / icon | writes listing images | staged in edit |
| 6 | `set_track` | `PUT …/edits/{id}/tracks/{track}` | release: `version_codes`, `status`, `user_fraction`, `release_notes` | assigns the build to a track + rollout | staged in edit |
| 7 | `validate_edit` | `POST …/edits/{id}:validate` (body `{}`) | — | **DRY RUN: confirms 3–6 will commit; publishes nothing** | n/a |
| 8 | `commit_edit` | `POST …/edits/{id}:commit` (body `{}`) | — | **atomically applies 3–6 to the live app** | **NO — irreversible** |

Rules:
- Steps **3–6 stage** changes inside ONE edit; **nothing is live until step 8**.
- Step **1 (Data Safety) is outside the edit**, committed first, independently idempotent.
- Only step 6 with `production`/`user_fraction < 1.0`, and step 8, are irreversible →
  they are the ops flagged `irreversible=True` and gated in P6 (§ gate).
- On **any** failure in 2–7 the edit is `DELETE`d (abandoned) → the live app is
  untouched; a data error at step 7 is ledgered (never retried).
- Request bodies for steps 4 and 6 (Listing / Track resources) and step 1
  (Data-Safety) are **[VERIFY VS DISCOVERY]** — model exact fields from the discovery
  doc; do not invent them.

---

## 12. Error taxonomy & handling — `deploy/errors.py`, `deploy/retry.py`

`classify(exc) -> ErrorClass` maps a `googleapiclient.errors.HttpError` (and network
exceptions) to exactly one class:

| Class | Trigger (from HttpError.status_code / reason) | Handling | Root-fixable? |
|---|---|---|---|
| `TRANSIENT` | 408, 429, 500, 502, 503, 504, socket/timeout | retry w/ exp backoff (tenacity, cap = `backoff_cap_s`, max = `max_retries`) | No (platform) |
| `DATA_REJECTED` | 400 with a field/constraint error (edits.validate or a step) | if `repair_attempts>0`: repair loop (§16); else **HALT + ledger** | **Yes** |
| `AUTH` | 401/403 | HALT, message: check SA permissions/scope | No |
| `NOT_FOUND` | 404 (package/edit) | HALT, message: app shell missing → run `playconsole` create first | No |
| `CONFLICT` | 409 (edit expired / concurrent) | reconcile: abandon edit, re-read state, re-plan, retry once | Partly |
| `NOVEL` | anything unmatched | HALT + ledger + full diagnosis for a human | Becomes Yes after understood |

`classify` MUST extract Google's structured error detail (`HttpError.error_details`
/ the JSON `error.details[]`) into the ledger entry (§13) — that detail is what the
hardening step turns into a rule.

Tenacity policy (`retry.py`): `wait_exponential(multiplier=1, max=backoff_cap_s)`,
`stop_after_attempt(max_retries)`, `retry_if_exception(is_transient)`.

---

## 13. Run state + error ledger — `deploy/runstate.py`

SQLite (`deploy/runstate.py`). DDL:

```sql
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  package TEXT NOT NULL,
  spec_hash TEXT NOT NULL,          -- sha256 of the serialized DeploymentSpec
  status TEXT NOT NULL,             -- running | committed | halted | noop
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS phases (  -- idempotent re-entry
  run_id TEXT NOT NULL,
  phase TEXT NOT NULL,              -- data_safety | upload_bundle | set_listing:en-US | committed | ...
  done_at TEXT NOT NULL,
  PRIMARY KEY (run_id, phase)
);
CREATE TABLE IF NOT EXISTS ledger (  -- the learning record
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  error_class TEXT NOT NULL,        -- from §12
  http_status INTEGER,
  field TEXT,                       -- e.g. "listing.title" (from Google detail)
  google_reason TEXT,               -- structured reason string
  raw_detail TEXT,                  -- full JSON error.details[]
  op_key TEXT,                      -- which op failed
  proposed_fix TEXT                 -- filled by harden.py (nullable)
);
```

- `run_id` = deterministic `sha256(package + spec_hash + target_track)` so a re-run
  of the same intent resumes the same run (idempotency key).
- `mark(run_id, phase)` / `done(run_id, phase)` drive step-skipping in §11.
- Every `DATA_REJECTED`/`NOVEL` error writes a `ledger` row.

---

## 14. Hardening (root fix, never recurs) — `deploy/harden.py` (OFFLINE, after a run)

This is NOT on the live deploy path. It runs after a halted run.

```python
def propose_root_fix(entry: LedgerEntry) -> RootFixProposal:
    """Input: one ledger row (Google's structured error). Output: a concrete,
    reviewable proposal containing:
      - target: which file+symbol to change (spec.py field / validate.py rule)
      - change: the exact constraint to add (e.g. title max_length 30 -> 20)
      - test: a pytest regression test that FAILS if the bad input is accepted
      - rationale: quoting Google's reason string
    An LLM MAY draft this; a human MUST approve before merge. Never auto-commits."""
```
Rules for a valid root fix:
1. It changes CODE (a `spec.py` constraint or a `validate.py` rule), never a runtime
   table.
2. It ships with a **regression test** in `tests/deploy/test_spec.py` that feeds the
   exact failing input and asserts it is rejected locally (so CI fails if it regresses).
3. After merge, `entry.proposed_fix` is stamped and the entry marked resolved.

**Convention:** every ledger `error_class == DATA_REJECTED` MUST end in a merged code
change + test. That is the definition of "won't occur again."

---

## 15. CLI — `deploy/cli.py`

```
python -m deploy manufacture --brief "..." --details details.json   # -> writes spec.json (validated)
python -m deploy plan        --spec spec.json                        # prints the plan diff, no store call
python -m deploy deploy      --spec spec.json [--yes]                # dry-run+commit; --yes skips gate (non-prod only)
python -m deploy status      --run-id ...                            # run + phase + ledger state
python -m deploy harden      --run-id ...                            # prints RootFixProposal(s) for the run's ledger
```
Exit codes: 0 success/noop; 2 validation/data halt; 3 auth/not-found; 4 declined at gate; 1 unexpected.

---

## 16. OPTIONAL runtime repair loop (only if `repair_attempts > 0`)

Default is 0 (halt-and-harden — recommended, simplest, matches the agreed design).
If enabled: on `DATA_REJECTED`, feed Google's structured error to the LLM to
regenerate ONLY the offending field, re-run `validate_spec` locally, then retry the
edit — bounded by `repair_attempts`. Never repairs across an irreversible commit;
never repairs the API sequence. Even when used, the ledger entry is still written and
the offline root fix is still required (repair completes THIS run; hardening prevents
the next).

---

## 17. Logging & observability
- Structured logs (JSON) per phase: run_id, phase, op_key, duration, outcome.
- On halt: log the ledger entry id + Google's reason string verbatim.
- No secrets in logs (never log the SA key or full cookies).

## 18. Security requirements
- Service-account JSON path from config only; file perms 0600; never committed
  (`.gitignore` `secrets/`, `*.json` keys, `.env`, `deploy_runs.db`).
- Least-privilege SA (only the Play permissions needed for the target track).
- Human approval REQUIRED for `production` track and any `user_fraction < 1.0`
  change unless `require_approval=false` is explicitly set for non-prod.

## 19. Testing requirements
- **Unit:** `test_spec.py` (every constraint + all regression tests), `test_plan.py`
  (diff correctness incl. noop), `test_classify.py` (every row of §12 table).
- **Integration (dry-run only):** `test_apply_dryrun.py` opens an edit, applies ops,
  calls `edits.validate`, asserts success, then `edits.delete` — **never commits**.
  Gate this test behind an env flag with a real SA on a test package.
- CI must run unit tests on every commit; a merged root fix's regression test must
  be present and passing.

## 20. Acceptance criteria (Definition of Done)
1. `python -m deploy deploy --spec valid.json` on `internal` track: dry-run passes,
   commits, returns the committed edit; re-run is a `noop`.
2. A spec violating a coded constraint is rejected by `validate_spec` with a named
   code, no store call made.
3. A forced `DATA_REJECTED` (e.g. over-long title bypassing local validation) halts
   at `edits.validate`, the edit is deleted, a ledger row is written, and nothing is
   published.
4. `python -m deploy harden --run-id X` emits a `RootFixProposal` with a concrete
   spec/validate change + a runnable regression test.
5. A crash after `set_listing` but before `commit`, re-run, resumes and commits
   without re-doing `set_listing` (phase skipped).
6. Data Safety is committed via its own POST and is idempotent (skipped if `done`).

## 21. Build milestones (order — do not reorder)
1. `auth.py` + `client.py` READ-ONLY (`get_state`) — prove auth + read a real app.
2. `spec.py` + `validate.py` — the contract + local validation + unit tests.
3. `plan.py` — diff + `plan` CLI (no store writes).
4. `apply.py` on **internal** track: edit → validate → commit + Data Safety;
   `runstate.py` idempotency.
5. `errors.py` + `retry.py` — classification + transient retry + ledger writes.
6. `harden.py` + `cli harden` — proposals + regression-test convention.
7. `manufacture.py` + `llm.py` + `listing_text.py` — last; the executor must be solid first.
8. Wire the existing `playconsole` create step as a precondition check (§22).

## 22. Assumptions & open items (implementer must resolve, not guess)
- **App shell exists:** this pipeline requires the `packageName` to already exist and
  have had a first release (Play binds the package on first upload). The `playconsole`
  create tool handles shell creation; a `NOT_FOUND` on `edits.insert` MUST instruct
  the user to run it. **[VERIFY]** whether the first-ever bundle can be uploaded via
  `edits.bundles.upload` on a freshly-created shell, or must go through the console
  once — test on a real new app before relying on it.
- **Exact request bodies** for `listings`, `tracks`, and `dataSafety` — **[VERIFY VS
  DISCOVERY]**; model them from the live discovery doc, do not copy field names from
  memory.
- **Current policy limits** (title/description lengths, image sizes) — **[VERIFY]**
  against Play policy at implementation time; seed `spec.py` constraints from them.
- **LLM provider config** — set `NVIDIA_API_KEY` and `NVIDIA_MODEL` (and optional
  `NVIDIA_BASE_URL`, `LLM_*`) in this repo's `.env`; the client is `deploy/llm.py`.

---

## 23. Worked example (one concrete end-to-end instance, internal track)

**Intake (human-provided):**
```json
{ "brief": "A minimalist offline habit tracker with streaks and reminders.",
  "package_name": "com.acme.habits", "category": "PRODUCTIVITY",
  "locales": ["en-US"], "contact_email": "dev@acme.com",
  "privacy_policy_url": "https://acme.com/privacy",
  "target_track": "internal", "aab_path": "build/app-release.aab",
  "version_codes": [42], "changelog": "First internal build.",
  "data_collection_facts": [
    {"data_type":"App interactions","collected":true,"shared":false,
     "purpose":["Analytics"],"optional":false} ] }
```

**Manufactured DeploymentSpec (LLM prose + deterministic copy + rendered CSV):**
```json
{ "package_name": "com.acme.habits", "aab_path": "build/app-release.aab",
  "listings": { "en-US": {
      "locale":"en-US", "title":"Habits: Offline Streak Tracker",   // 30 chars, within the ≤30 cap
      "short_description":"Track habits offline. Build streaks. Get gentle reminders.",
      "full_description":"Habits is a fast, private, offline habit tracker… (≤4000)" } },
  "track": { "track":"internal",
      "release": { "version_codes":[42], "status":"completed",
                   "release_notes": {"en-US":"First internal build."} } },
  "data_safety": { "safety_labels_csv":"<header>\nApp interactions,collected,,Analytics,required\n" } }
```
Note: `status:"completed"` (full rollout on internal) → **no** `userFraction`.

**Plan (deterministic diff vs a fresh app — ordered Ops):**
```
1. set_data_safety   (irreversible=False)   # no read endpoint → always emitted
2. upload_bundle 42  (irreversible=False)
3. set_listing en-US (irreversible=False)
4. set_track internal (irreversible=False)   # internal, full → not gated
5. commit            (irreversible=False)     # internal track → no human gate (P6)
```
Because `target_track=internal`, no op is irreversible → **P6 gate auto-passes**. The
executor: POST dataSafety → insert edit → upload bundle → set listing → set track →
`edits.validate` (dry run) → `edits.commit`. Re-running with the same spec: `get_state`
shows everything matches → empty plan → `noop`.

---

*End of PRD. Every section above is required. Where a value is marked [VERIFY], the
implementer resolves it from the live API/discovery/policy before coding that piece —
that is a deliberate instruction, not an omission.*
