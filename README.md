# Play Store Console deployment flow

Two parts:

1. **`playconsole/`** — creates a **new app** in the Google Play Console. The public
   `androidpublisher` API cannot create apps, so this calls the console's own
   first-party endpoints from inside your signed-in Chrome.
2. **`deploy/`** — everything after the app exists (listing, release, rollout) via
   the service-account `androidpublisher` API.

## Install and run — one command

Run it in the folder that should hold `.env`, `secrets/` and `output/` (the
workspace). It installs the package and opens the dashboard, which asks for the four
required settings on its setup screen (developer id, NVIDIA key and model, and the
service-account key file, uploaded):

```bash
python3 -m pip install "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git" && python3 -m play_pipeline
```

Python 3.10+; the repo is private, so the machine must be able to `git clone` it.
Afterwards: `play-pipeline` (dashboard), `play-pipeline update` (newest release),
`play-pipeline --version`. Every setting is changed in the dashboard (sidebar →
Settings); `play-pipeline setup` asks the same four in the terminal if you prefer. Details: [GUIDE.md §1–2](GUIDE.md);
shipping a new version: [RELEASE.md](RELEASE.md).

## Create a new app — quick start

```bash
play-pipeline              # first run: the setup screen asks for PLAY_DEVELOPER_ID and the rest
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
- **App + Free only.** Field 4 (appType) is always `1` and field 5 (paid) always
  `false` — the only shape captured from the real console. There is no Game/Paid
  option, because sending an uncaptured enum on an irreversible create is a guess.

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
| `1` | not created (invalid name/package, package not available, Google rejected it), **or** the message says "MAY have been created" — check the console app list before re-running |
| `2` | `.env` / Chrome / sign-in problem, nothing sent |
| `4` | local quota guard refused, nothing sent (`--force` skips it) |

## Rate limit

Google limits `createAppV2` per account (`HTTP 429 RESOURCE_EXHAUSTED`); the console's
web form hits the same limit, and each attempt made while limited extends it.

The tool logs its own creates in `secrets/create_history.json` and refuses locally
(exit `4`, nothing sent to Chrome or Google) on one fixed rule:

| Rule | Refuses when | Until |
|---|---|---|
| **7-day lockout** | `createAppV2` answered `429` in the last 7 days | 7 days after that 429 |

There is no local daily cap — creates run until Google itself answers `429`. The
error names the rule and the exact clock time it clears. The lockout is a constant
in [`playconsole/quota_guard.py`](playconsole/quota_guard.py) — deliberately
**not** a setting, since no `.env` can shorten a limit Google enforces
server-side. `--force` skips it. Apps created by people in the console are not in
that log.

## Handoff to `deploy/`

After exit `0` the app is listed in the console **with its package name**, Play App
Signing is enrolled and license checking is on. Build your AAB with
`applicationId` equal to that package and upload it with the service-account
automation (`PLAY_SERVICE_ACCOUNT_JSON`); the create step never reads that key.

## Not supported

- Game / Paid — the Game value of field 4 was never captured. Record a real
  Game or Paid create with `python -m playconsole.capture` to add it.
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

## Tests

```bash
python -m pytest tests/                       # unit tests (create, app content, deploy, LLM), no network
python tests/verify_llm_smoke.py              # real `deploy manufacture` against a local NIM server
```

All pass. No test sends a request to Google (tests that reach the Chrome connection
stub it out). The only full test of the create path is creating a throwaway app —
see GUIDE.md, "Testing".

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
python -m deploy manufacture --input examples/relay-habit-tracker.play.json   # -> output/bz.relay.app-1.json
python -m deploy content --input examples/relay-habit-tracker.play.json       # content agent alone, one locale
python -m deploy plan   --spec output/bz.relay.app-1.json          # read-only diff, no store call
python -m deploy preflight --spec output/bz.relay.app-1.json       # REAL edit + Google's dry run, then deleted
python -m deploy deploy --spec output/bz.relay.app-1.json [--yes]  # validate (dry run) -> commit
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

The input file is checked before any LLM call ([`deploy/input_validator.py`](deploy/input_validator.py)):
a schema error, a missing `aab_path`, an invalid rollout, or an image of the wrong
size or colour format prints one `INPUT BLOCKED <field>: <message>` line each and
exits 2, having spent nothing. Any NVIDIA failure (bad key, retired model, rate
limit outlasting the retries, truncated answer) or an exhausted repair loop prints
`MANUFACTURE HALT: <reason>` lines and exits 2; nothing is written.

The manufactured spec is stored at `output/<package>-<first version code>.json`
(repo-anchored, not the working directory) unless `--out` names a path.

Every command reports bad operator input the same way — one line per problem,
exit 2, never a traceback:

| Prefix | Means | Raised by |
|---|---|---|
| `CONFIG BLOCKED <VAR>` | a bad value in `.env`, named by the variable you edit | every command |
| `INPUT BLOCKED <field>` | the input file: schema, bundle, rollout, image | `manufacture`, `content` |
| `SPEC BLOCKED <field>` | `--spec` is missing, not JSON, or off-schema | `plan`, `preflight`, `deploy` |
| `MANUFACTURE HALT: …` | the LLM failed or the repair loop ran out | `manufacture`, `content` |

Self-contained: installing this repo (its `pyproject.toml`) is all it needs; no
other repo is imported. The NVIDIA NIM client lives in [`deploy/llm.py`](deploy/llm.py) and the
generate→validate→repair loop plus the listing checks in
[`deploy/listing_text.py`](deploy/listing_text.py). Manufacture calls the LLM only
for per-locale prose — title, short description, full description, release notes —
held to Play's length limits and title policy and re-prompted on any violation;
package, contact details, track, version codes, rollout and images are copied
verbatim from the input file.

**Data Safety.** Google's form is a fixed questionnaire keyed by question ids that
exist only in the CSV you export from Play Console (App content → Data safety →
Export to CSV). Nothing in this repo or the API defines those ids, so the CSV is
never generated here and never written by the LLM. Export it, fill it in, and
point `data_safety.csv_path` at it: the front gate checks it parses and carries
Google's machine-readable columns, and it is then sent byte for byte. Leave
`csv_path` unset and `data_safety` is `null` — the op is simply not emitted, and
you complete the form in the Console instead.

**Verifying Google accepts a spec.** Everything in the test suite runs against the
pinned discovery document and a fake service: that proves the calls exist with
valid field names, not that Google accepts them for your app. `preflight` is the
command that proves it — it opens a real edit, applies every op, runs
`edits.validate` (Google's own dry run) and deletes the edit in a `finally`. It
never commits and never posts Data Safety. It needs a service-account key.

**One deploy at a time.** A run is held under an advisory lock on the app
(`<db>.<package>.lock`); a second concurrent `deploy` or `preflight` of the same
package exits 3 rather than opening a competing edit.

**Image identity.** Google documents `Image.sha256` only as "a sha256 hash of the
image" and Play re-encodes some uploads, so the stored hash need not equal the
file's. The mapping is learned from each upload response and kept per package, so
an app whose images Play rewrites uploads once rather than on every deploy. Set `NVIDIA_API_KEY` and `NVIDIA_MODEL`
in `.env` for the LLM calls.

Input file ([`examples/relay-habit-tracker.play.json`](examples/relay-habit-tracker.play.json))
— the single source of what to deploy: `app` (package_name, name — the name the
shell was created with, default_locale, locales, category), `concept` (pitch, features, audience, changelog), `contact` (email,
website, phone), `urls` (privacy_policy_url), `release` (track, aab_path,
version_codes, status, user_fraction), `data_safety` (`csv_path` — your Play
Console export, sent verbatim; `collected[]` — the same facts in plain terms, kept
for whoever fills the questionnaire, never pushed), `media` (screenshots, icon,
feature graphic).

**Console-only — the API has no field for these** (checked against the discovery doc):
app category, privacy policy URL, content rating (IARC), target audience, ads
declaration, advertising ID declaration. The `app` stage of `run` pushes them through the
console's own endpoints (GUIDE §5.2a); production publishing is blocked without them.

Exit codes: 0 ok/noop · 2 validation/data halt · 3 auth/not-found · 4 declined · 1 unexpected.
Tests: `python -m pytest tests/deploy` (offline). Live dry run (never commits):
`PLAY_LIVE_DRYRUN=1 PLAY_LIVE_SPEC=spec.json python -m pytest tests/deploy/test_apply_dryrun.py`.

## Dashboard (web UI)

The deploy pipeline driven from a browser form instead of a JSON file — same
`validate_input` and same `python -m deploy run`, no pipeline logic duplicated.

```bash
play-pipeline                       # http://127.0.0.1:8770, opened in the browser (stdlib http.server)
kill $(lsof -ti tcp:${PLAY_DASHBOARD_PORT:-8770})   # stop it / free the port (Ctrl+C if in the foreground)
```

Fill the form or Import a `play_input.json`; **Validate** calls `/api/validate`
(the CLI's front gate) and reports pass or every issue; **Validate & Deploy**
writes `output/<package>-input.json` and spawns
`python -m deploy run --input … [--plan-only] [--yes]`, streaming the stage view
and log. Each section card is white until the validator proves it, green once it
passes, red where a Validate flagged it. **Settings** edits the workspace's `.env`
with the same checks every command runs at startup (the API key is never sent to
the browser). Host/port: `--host`/`--port` or `PLAY_DASHBOARD_HOST`,
`PLAY_DASHBOARD_PORT`.
