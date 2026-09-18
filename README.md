# Play Store Console deployment flow

Two parts:

1. **`playconsole/`** — creates a **new app** in the Google Play Console. The public
   `androidpublisher` API cannot create apps, so this calls the console's own
   first-party endpoints from inside your signed-in Chrome.
2. **`deploy/`** — everything after the app exists (listing, release, rollout) via
   the service-account `androidpublisher` API.

## Create a new app — quick start

```bash
pip install -r requirements.txt
cp .env.example .env       # set PLAY_DEVELOPER_ID (and optionally PLAY_APP_PACKAGE)
# Chrome: turn on chrome://inspect/#remote-debugging and sign in to play.google.com/console
python -m playconsole "My App" --package com.mycompany.myapp
```

On success it prints the dashboard link on stderr and the numeric **app id** on
stdout, exit `0`. Step-by-step setup, every error message and the test procedure
are in **[GUIDE.md](GUIDE.md)**.

Requirements checked before anything is sent:

- **app name** ≤ 30 characters.
- **package name is required** (`--package` or `PLAY_APP_PACKAGE`), e.g.
  `com.mycompany.myapp` — 2+ dot-separated parts, each starting with a letter,
  only letters/digits/`_`, ≤ 150 characters. The console's availability check
  (call 0 below) must then accept it.
- **App + Free only** in the default path — `--game` / `--paid` need `--form`.

## What the create does on the wire

All calls run inside a Play Console tab the tool opens for itself (and closes), so
Chrome sends your own cookies; the `SAPISIDHASH` auth header
(`sha1("<ms> <SAPISID cookie> https://play.google.com")`) is computed in the page and
passed in the `$httpHeaders` query parameter together with `X-Goog-Api-Key`,
`X-Goog-AuthUser: 0`, `Content-Type: application/json+protobuf` and a random
8-hex `X-Play-Console-Session-Id`. No cookie leaves the browser. No `leafblower`
attestation token is part of these calls (it runs on page load only).

Base: `https://playconsoleapps-pa.clients6.google.com/v1/developers/<devId>`

| # | Request | Body | Notes |
|---|---|---|---|
| 0 | `GET :checkPackageNameAvailability?packageName=<package>` | — | `{"1":n}`: 1 available, 2 available (package of a deleted app on this account), 3 available on Play but not Android, 4 in use. Create only on 1 or 2, like the form; otherwise stop with nothing created |
| 1 | `POST :createAppV2` | `{"1":{"1":"<devId>"},"2":"<name>","3":"<lang>","4":1,"5":false,"6":true,"7":true,"9":{"1":true},"11":"<package>"}` | response `{"1":{"1":{"1":"<devId>"},"2":{"1":"<appId>"}}}`; never retried (not idempotent) |
| 2 | `POST /apps/<appId>/appSigning:autoEnrollNewApp` | `{"1":{"1":{"1":"<devId>"},"2":{"1":"<appId>"}}}` | Play App Signing; retried on 429/5xx. Calling it again on an enrolled app returns `400` with `AppSigningEnrollmentErrors` |
| 3 | `POST /apps/<appId>/appIntegrityProtectionConfig?$httpMethod=PATCH&updateMask.paths=license_check` | `{"3":{"1":true}}` | license check on; without the two query params the server returns `400 media_request_info.request_id` |
| 4 | `GET /apps/<appId>/setup` | — | polled every 2 s until `200` (up to `PLAY_READY_TIMEOUT`) — the dashboard's first app request |

`createAppV2` fields (from the console's `CreateAppRequest` definition): `1`
developerId · `2` title · `3` defaultLanguageCode · `4` appType · `5` paid · `6`
appMeetsGuidelines · `7` usLawCompliant · `8` appClass (the form never sends it) ·
`9` platformDistributionSettings `{1: distributesOnAndroid, 2: distributesOnWindows}`
· `11` packageName.

Calls 0–3 match, field for field, what the console's create form sent on
2026-09-17 (build `play_console_ui_20260916_2240`; call 0 captured from its
"Check availability" button, calls 1–3 by submitting the real form with all writes
intercepted in Chrome so no app was created). Call 4 exists
because an app created **without field 11** makes call 4 fail with
`400 INVALID_ARGUMENT`, which the console shows as *"An unexpected error has
occurred. Please try again. (XXXXXXXX)"*; brand-new apps can also return `403` for
a few seconds.

The tab is the tool's own (opened and always closed by it) — never a tab you are
using, because another user of that tab can navigate it mid-request. It is used
only once it is a fully loaded `play.google.com/console` page; a login page or a
missing `SAPISID` cookie stops the run as "not signed in". The whole run is capped
at `PLAY_CREATE_TIMEOUT + PLAY_READY_TIMEOUT` seconds; requests still open at the
deadline are aborted, and if an app id was already returned it is still reported
(exit `3`).

## App content (the 10 checklist tasks the API cannot set)

```bash
python -m playconsole "My App" --package com.mycompany.myapp \
  --privacy-policy https://mycompany.com/privacy --ads no --category LIFESTYLE \
  --contact-email me@mycompany.com --website https://mycompany.com/support \
  --age-bands 18_PLUS --no-data-collection --no-sign-in-required \
  --no-financial-features --no-health-features --not-government \
  --content-rating me@mycompany.com --show
python -m playconsole --app-id <id> --ads yes            # later, to an existing app
python -m playconsole --delete-app <id> --confirm-package <its package>
```

Privacy policy, ads, category + contact, target audience, data safety, sign-in
details, financial features, health, government apps and the IARC content rating
are written through the console's own endpoints (`playconsole/app_content.py`,
every request captured from the console's Save buttons and verified live on
2026-09-17: a fresh app ended with 10 of the 11 setup tasks ticked; only the store
listing, which needs a bundle, stayed open). The declaration flags carry only the
"none / no" answers and the content rating only the "all other app types, all No"
questionnaire — see GUIDE.md §5.1 before using them.

## Exit codes

| Exit | Meaning |
|---|---|
| `0` | created and ready — app id on stdout |
| `3` | created, but signing / integrity / dashboard check did not succeed in time — app id on stdout; **do not re-run** (it would create a second app) |
| `1` | not created (invalid name/package, package not available, Game/Paid without `--form`, Google rejected it, `--form` pre-submit check failed), **or** the message says "MAY have been created" — check the console app list before re-running |
| `2` | `.env` / Chrome / sign-in problem, nothing sent |
| `4` | local cooldown guard refused, nothing sent (`--force` skips it) |

## Rate limit

Google limits `createAppV2` per account (`HTTP 429 RESOURCE_EXHAUSTED`); the console's
web form hits the same limit and each attempt while limited extends it. The tool
logs its creates in `secrets/create_history.json` and refuses (exit `4`) within
`PLAY_CREATE_MIN_INTERVAL` (60 s) of a success, or within `PLAY_QUOTA_COOLDOWN`
(900 s, doubling per consecutive 429, max `PLAY_QUOTA_COOLDOWN_MAX` 3600 s) of a 429.
Apps created by people in the console are not in that log.

## Handoff to `deploy/`

After exit `0` the app is listed in the console **with its package name**, Play App
Signing is enrolled and license checking is on. Build your AAB with
`applicationId` equal to that package and upload it with the service-account
automation (`PLAY_SERVICE_ACCOUNT_JSON`); the create step never reads that key.

## `--form`

`python -m playconsole "My App" --package com.me.app --form [--game] [--paid]`
fills in the live create form in a new tab instead (fields located by
`aria-label` and exact radio labels), reads the whole form back and refuses to
submit on any mismatch, clicks the real `<button>` "Create app", and returns the id
from the `/app/<id>/` URL. The console then runs calls 0–3 itself. It ignores
`--language` (the form keeps its default) and does not run call 4. Verified
2026-09-17 on the live form with App + Free and all writes intercepted; Game/Paid
not run live.

## Not supported

- Game / Paid in the default path (the Game value of field 4 is not captured) — use `--form`.
- Declarations other than "none / no", content-rating answers other than "all No",
  target age bands under 13, the full Data-safety questionnaire (GUIDE.md §5.1).
- Starting Chrome (you start it; see GUIDE.md §3).
- A Play account that is not Chrome's first signed-in Google account
  (`/u/0/` and `X-Goog-AuthUser: 0` are fixed).

## Maintenance

If Google changes the create flow, the request code is `_CREATE_JS` and
`build_body()` in [`playconsole/create_app.py`](playconsole/create_app.py).
To see what the current form sends:

- `python -m playconsole.capture` records the traffic while **you** click "Create
  app" (this creates a real app); output goes to `secrets/captures/` with cookies
  and `Authorization` redacted.
- To capture without creating an app, intercept `*clients6.google.com*` with
  Chrome's `Fetch` domain and answer the write calls with `Fetch.fulfillRequest`
  (method described in GUIDE.md, "Testing").
- The `--form` field map is above `create_app_form()` in the same file.

## Tests

```bash
python -m pytest tests/                       # unit tests (create, app content, deploy, LLM), no network
python tests/verify_smoke.py                  # --form helpers in a throwaway headless Chrome
python tests/verify_llm_smoke.py              # real `deploy manufacture` against a local NIM server
```

All pass (2026-09-17). No test sends a request to Google (tests that reach the
Chrome connection stub it out). The only full test of the default path is creating
a throwaway app — see GUIDE.md, "Testing".

## Security

`secrets/` holds the relay token, the create log and any captures — git-ignored,
treat it as credentials. The tool only acts on your own developer account through
your own signed-in browser; it does not bypass Google's checks.

## Deploy pipeline (`deploy/`)

Runs **after** the shell exists and its first bundle has bound the package.

One-time auth setup: Google Cloud Console → create a service account → download
its JSON key to `secrets/` (`chmod 600`). Play Console → Users and permissions →
invite the SA email with the app permissions your target track needs.

```bash
python -m deploy manufacture --input examples/relay-habit-tracker.play.json   # -> spec.json
python -m deploy plan   --spec spec.json          # read-only diff
python -m deploy deploy --spec spec.json [--yes]  # validate (dry run) -> commit
python -m deploy status --run-id <id>
python -m deploy harden --run-id <id>             # root-fix proposal + regression test
```

### LLM setup (manufacture only)

```ini
NVIDIA_API_KEY=nvapi-…
NVIDIA_MODEL=nvidia/nemotron-3-super-120b-a12b   # must be a CURRENT model id
NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1
LLM_MAX_TOKENS=4096          # unset uses the model's default, which can truncate a
                             # 4000-character description mid-JSON
LLM_REQUEST_TIMEOUT=180      # 0 = no read timeout; use 0 for reasoning models
```

The model id is checked by NVIDIA **before** the key: a retired one returns
`410 Gone … has reached its end of life`, so pick from the live list —
`curl -s https://integrate.api.nvidia.com/v1/models | python3 -c "import json,sys;
[print(m['id']) for m in json.load(sys.stdin)['data']]"` (public, no key). Verified
on 2026-09-18: `nvidia/nemotron-3-super-120b-a12b`,
`nvidia/llama-3.1-nemotron-70b-instruct`, `z-ai/glm-5.3`, `moonshotai/kimi-k3`,
`mistralai/mistral-large-2-instruct`, `openai/gpt-oss-20b` and
`deepseek-ai/deepseek-v4-flash-0731` all answer (401 with an invalid key), while
`meta/llama-3.3-70b-instruct` is retired.

Any NVIDIA failure (bad key, retired model, rate limit outlasting the retries,
truncated answer) stops `manufacture` with `error: LLM: …` and exit 2; nothing is
written.

Self-contained: `pip install -r requirements.txt` is all it needs; no other repo is
imported. The NVIDIA NIM client lives in [`deploy/llm.py`](deploy/llm.py) and the
generate→validate→repair loop plus the listing checks in
[`deploy/listing_text.py`](deploy/listing_text.py). Manufacture calls the LLM only
for per-locale prose — title, short description, full description, release notes —
held to Play's length limits and title policy and re-prompted on any violation;
package, contact details, track, version codes, rollout, images and the Data Safety
CSV are copied verbatim from the input file. Set `NVIDIA_API_KEY` and `NVIDIA_MODEL`
in `.env` for the LLM calls.

Input file ([`examples/relay-habit-tracker.play.json`](examples/relay-habit-tracker.play.json))
— the single source of what to deploy: `app` (package_name, default_locale, locales,
category), `concept` (pitch, features, audience, changelog), `contact` (email,
website, phone), `urls` (privacy_policy_url), `release` (track, aab_path,
version_codes, status, user_fraction), `data_safety.collected[]` (the ground-truth
data facts), `media` (screenshots, icon, feature graphic).

**Console-only — the API has no field for these** (checked against the discovery doc):
app category, privacy policy URL, content rating (IARC), target audience, ads
declaration. Set them once in Play Console; production publishing is blocked without them.

Exit codes: 0 ok/noop · 2 validation/data halt · 3 auth/not-found · 4 declined · 1 unexpected.
Tests: `python -m pytest tests/deploy` (offline). Live dry run (never commits):
`PLAY_LIVE_DRYRUN=1 PLAY_LIVE_SPEC=spec.json python -m pytest tests/deploy/test_apply_dryrun.py`.
