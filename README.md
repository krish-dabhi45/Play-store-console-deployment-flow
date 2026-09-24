# Play Store Console deployment flow

Two parts:

1. **`playconsole/`** — creates a **new app** in the Google Play Console. The public
   `androidpublisher` API cannot create apps, so this calls the console's own
   first-party endpoints from inside your signed-in Chrome.
2. **`deploy/`** — everything after the app exists (listing, release, rollout) via
   the service-account `androidpublisher` API.

## Setup

Do these once per machine, in order. After that, the whole flow is one command
([Run](#run--one-command)).

Commands are given for **macOS (Terminal)** and **Windows (PowerShell)**. On
Windows, `py` is the Python launcher that the python.org installer adds.

### 1. Install

Needs Python 3.10+, Google Chrome, and GitHub access to this private repo.

macOS:

```bash
python3 --version
git ls-remote https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git HEAD
python3 -m pip install "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git"
play-pipeline --version
```

Windows:

```powershell
py --version
git ls-remote https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git HEAD
py -m pip install "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git"
play-pipeline --version
```

- `--version` must show 3.10 or higher.
- `git ls-remote` must print a commit hash. If it does not, this machine has no
  access to the repo, and the install fails.
- `play-pipeline --version` prints `play-pipeline 0.0.1`.
- If `play-pipeline` is not found (PowerShell: `The term 'play-pipeline' is not
  recognized`), check which of two causes it is:

  | `py -m pip show play-pipeline` (macOS: `python3 -m pip show play-pipeline`) prints | Cause | Fix |
  |---|---|---|
  | `WARNING: Package(s) not found: play-pipeline` | not installed. The install step failed, usually because this machine has no access to the private repo | fix the `git ls-remote` check, then run the install line again |
  | `Name: play-pipeline` | installed, but pip put the command in a folder that is not on `PATH`. This is the usual case on Windows: python.org's installer leaves Python off `PATH` by default, which is why this README uses `py` | run `py -m play_pipeline --version` (macOS: `python3 -m play_pipeline --version`). It prints the exact folder and the one command that adds it to `PATH`. Run that command, then open a new terminal |

  `py -m play_pipeline` (macOS: `python3 -m play_pipeline`) runs the same command
  and always works, with or without the `PATH` fix.

**Workspace:** `.env`, `secrets/`, `output/` and `deploy_runs.db` are read from and
written to the folder the command runs in. Run every command in this README from
the same folder.

### 2. Start the dashboard

```bash
play-pipeline
```

It serves `http://127.0.0.1:8770` and opens it in the browser. Until the four
credentials in step 3 are saved, the terminal prints
`Setup needed in <folder>/.env: PLAY_DEVELOPER_ID, PLAY_SERVICE_ACCOUNT_JSON, NVIDIA_API_KEY, NVIDIA_MODEL`,
and the dashboard opens on **Set up Play Pipeline**.

| To | macOS | Windows |
|---|---|---|
| use another port | `play-pipeline --port 9000` | `play-pipeline --port 9000` |
| not open a browser | `play-pipeline --no-browser` | `play-pipeline --no-browser` |
| stop it (in its terminal) | `Ctrl+C` | `Ctrl+C` |
| stop it from another terminal | `kill $(lsof -ti tcp:8770)` | `Stop-Process -Id (Get-NetTCPConnection -LocalPort 8770 -State Listen).OwningProcess` |

### 3. Set up the credentials

Enter these on the dashboard's setup screen:

| Setting | Value |
|---|---|
| `PLAY_DEVELOPER_ID` | the number in your Play Console URL: `play.google.com/console/u/0/developers/<THIS NUMBER>/app-list` |
| `PLAY_SERVICE_ACCOUNT_JSON` | **Upload key file**: the JSON key of a Google Cloud service account (Google Cloud Console → IAM → Service Accounts → Keys) |
| `NVIDIA_API_KEY` | your NVIDIA API key (`nvapi-…`) |
| `NVIDIA_MODEL` | a current model id. A retired one returns `410 Gone`. List the live ones: `curl -s https://integrate.api.nvidia.com/v1/models` (macOS and Windows) |

The service account also needs access in Play:

- In its Google Cloud project, the **Google Play Android Developer API** must be enabled.
- In **Play Console → Users and permissions**, invite the key's `client_email`
  (`…@<project>.iam.gserviceaccount.com`). Give it permission to edit the store
  listing and to release to the track your input uses (`release.track`).
- Grant the permissions at **account** level, not per app. The flow creates new
  apps, and per-app permissions would not cover them. If the service account
  cannot see an app, Google answers 404, the run takes that as "app missing", and
  it tries to create the app again. The package-availability check then stops the
  run, and nothing is created.
- A missing permission stops a run with `error: AUTH: … 403` (exit 3).

Each value is checked before it is saved. An invalid one is refused with the
reason, and nothing is written. An uploaded key is kept only if the pipeline's own
loader can build Google credentials from it. The values are written to `.env` and
the key to `secrets/play-service-account.json`, both in the workspace. On macOS
both files are made owner-only (`chmod 600`). On Windows their permissions are not
changed.

**Setup is done** when starting `play-pipeline` no longer prints `Setup needed in …`.
To change a value later, use the dashboard's sidebar → **Settings**. The next
Validate or Deploy reads it, with no restart.

**Or in the terminal (macOS and Windows):**

```bash
play-pipeline setup
```

It asks, in this order:

1. `PLAY_DEVELOPER_ID`
2. `PLAY_SERVICE_ACCOUNT_JSON`: the full path of the downloaded key file. It is
   used where it is and not copied.
3. `NVIDIA_API_KEY` (typing is hidden)
4. `NVIDIA_MODEL`

It then offers the remaining settings (`[y/N]`). At any prompt, Enter keeps the
value in `[brackets]`, `-` clears it, and `Ctrl+C` quits without writing anything.

### 4. Connect a signed-in Chrome

Every run that creates an app or sets App content sends those requests from
inside your signed-in Chrome. Use one of these:

- **Your everyday Chrome (Chrome 144+):** open `chrome://inspect/#remote-debugging`
  and turn remote debugging on.
- **A separate Chrome profile:**

  | macOS | Windows |
  |---|---|
  | `python3 -m playconsole.launch_chrome` | `py -m playconsole.launch_chrome` |

  This opens Chrome on debug port 9222 with the profile `secrets/chrome_profile` in
  the workspace, and the tool finds it on its own. The login is saved in that
  profile. After Chrome quits, run the same command again.

In that Chrome, sign in at `https://play.google.com/console`. The Play account must
be Chrome's **first** signed-in Google account, because the tool always uses
`/u/0/`. On the first connection Chrome asks **"Allow remote debugging?"**. Click
**Allow** within 60 s (`PLAY_APPROVE_TIMEOUT`). It then does not ask again until
Chrome restarts, or until you run `python3 -m playconsole.cdp_relay --stop`
(Windows: `py -m playconsole.cdp_relay --stop`). Every Chrome error and its fix:
[GUIDE.md §3](GUIDE.md) and its Troubleshooting table.

### 5. Update the package

```bash
play-pipeline --version
play-pipeline update
```

`update` runs `pip install --upgrade` from GitHub `main` with the Python that
`play-pipeline` runs on. It replaces only the package: `.env`, `secrets/`,
`output/` and `deploy_runs.db` are not touched. A dashboard that is already running
keeps the old code. Stop it (step 2) and start `play-pipeline` again.

On Windows, close every dashboard window before updating. There `update` hands pip
to `python.exe` and returns at once, because Windows cannot replace the running
`play-pipeline.exe`. The update is done when `was play-pipeline …, now …` appears
below the prompt. The command's exit code there is 0 even if that update fails, so
read the output (a script uses `py -m play_pipeline update`, which returns pip's
result). A Windows machine still on 0.0.3 or older updates once with
`py -m play_pipeline update` instead ([GUIDE.md §7](GUIDE.md)). A `--user` install
is updated with `--user` and stays where it is.

| `update` prints | Do |
|---|---|
| `was play-pipeline A, now play-pipeline B` | restart the dashboard |
| `Same version as before: …` | nothing new on `main`, or pip reused a cached build. Force a fresh build with the command below |
| `update failed (pip exit N); pip's ERROR line above says why.` | read pip's `ERROR:` line. If it is about cloning, the `git ls-remote` command in step 1 must print a hash |
| `The failed pip run removed the installed package. Reinstall it:` | run the command it prints |
| `Nothing was changed. …play-pipeline.exe is still in use …` (Windows) | Ctrl+C in the dashboard window, then `play-pipeline update` again |
| `This is an editable install of the checkout at …` | a dev checkout (`pip install -e .`). Run `git pull` in it |

| To | macOS | Windows |
|---|---|---|
| force a fresh build of `main` | `python3 -m pip install --force-reinstall --no-cache-dir "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@main"` | `py -m pip install --force-reinstall --no-cache-dir "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@main"` |
| install one commit | `python3 -m pip install --force-reinstall "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@<commit>"` | `py -m pip install --force-reinstall "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@<commit>"` |
| uninstall | `python3 -m pip uninstall play-pipeline` | `py -m pip uninstall play-pipeline` |

Uninstalling leaves the workspace in place, including `.env` (NVIDIA key) and
`secrets/` (service-account key). More detail: [GUIDE.md §7](GUIDE.md).

## Run — one command

In the dashboard (`play-pipeline`): fill in the form. Alternatively, use **Import**
to load a `play_input.json`, or **Load example** to load a sample. Then press
**Validate**, then **Validate & Deploy**. The dashboard runs the same command as
the terminal:

macOS:

```bash
python3 -m deploy run --input play_input.json --plan-only   # manufacture + app + plan: shows the diff, publishes nothing
python3 -m deploy run --input play_input.json               # all 4 stages; asks "Publish now? [y/N]" before committing
```

Windows:

```powershell
py -m deploy run --input play_input.json --plan-only
py -m deploy run --input play_input.json
```

| Stage | Does | Uses |
|---|---|---|
| 1. manufacture | the LLM writes title, short and full description, and release notes per locale. Output goes to `output/<package>-<version code>.json` | NVIDIA |
| 2. app | if the package does not exist yet, **creates the app** and fills App content. If it exists, updates App content to match the input | service account + Chrome |
| 3. plan | prints the edits it would make, compared with what is live | service account |
| 4. deploy | Google's dry-run validation, then the review gate, then commit | service account |

`--plan-only` still runs stage 2. On a package that does not exist yet, that stage
**creates the app**. Creating an app cannot be undone and counts against Google's
per-account create limit ([Rate limit](#rate-limit)).

To start an input file, copy the example that comes with the package. Then edit
`app.package_name`, `app.name`, `concept.pitch`, `contact.email` and
`urls.privacy_policy_url`.

macOS:

```bash
cp "$(python3 -c 'import play_pipeline, pathlib; print(pathlib.Path(play_pipeline.__file__).parent / "examples" / "focus-timer.no-aab.play.json")')" play_input.json
```

Windows:

```powershell
Copy-Item (py -c "import play_pipeline, pathlib; print(pathlib.Path(play_pipeline.__file__).parent / 'examples' / 'focus-timer.no-aab.play.json')") play_input.json
```

Every field of the input is described in [GUIDE.md §5.3](GUIDE.md). The other
`examples/*.play.json` files, and the `examples/…` paths in the commands further
down, exist only in a clone of this repo.

### Command reference

| Does | macOS | Windows |
|---|---|---|
| dashboard at `http://127.0.0.1:8770` | `play-pipeline` | `play-pipeline` |
| the four credentials, asked in the terminal | `play-pipeline setup` | `play-pipeline setup` |
| install the newest `main` ([step 5](#5-update-the-package)) | `play-pipeline update` | `play-pipeline update` |
| installed version | `play-pipeline --version` | `play-pipeline --version` |
| the whole flow | `python3 -m deploy run --input FILE` | `py -m deploy run --input FILE` |
| single stages: `manufacture`, `content`, `plan`, `preflight`, `deploy`, `status`, `harden` | `python3 -m deploy --help` | `py -m deploy --help` |
| create the app only ([below](#create-only-the-app)) | `python3 -m playconsole "My App" --package com.x.y` | `py -m playconsole "My App" --package com.x.y` |

The commands after this point are written for macOS. On Windows, type `py` where
they say `python3`.

Shipping a new version of this tool: [RELEASE.md](RELEASE.md).

## Create only the app

Needs setup steps 1, 3 (only `PLAY_DEVELOPER_ID`) and 4. It does not need the
service account or NVIDIA.

```bash
python3 -m playconsole "My App" --package com.mycompany.myapp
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
  Game or Paid create with `python3 -m playconsole.capture` to add it.
- Declarations other than "none / no", content-rating answers other than "all No",
  target age bands under 13, the full Data-safety questionnaire (GUIDE.md §5.1).
- Starting Chrome during a run. The tool attaches to a Chrome you started
  ([Setup step 4](#4-connect-a-signed-in-chrome)).
  `python3 -m playconsole.launch_chrome` only opens one for you to sign in to.
- A Play account that is not Chrome's first signed-in Google account
  (`/u/0/` and `X-Goog-AuthUser: 0` are fixed).

## Maintenance

If Google changes the create flow, the request code is `_CREATE_JS` and
`build_body()` in [`playconsole/create_app.py`](playconsole/create_app.py).
To see what the current form sends:

- `python3 -m playconsole.capture` records the traffic while **you** click "Create
  app" (this creates a real app); output goes to `secrets/captures/` with cookies
  and `Authorization` redacted.
- To capture without creating an app, intercept `*clients6.google.com*` with
  Chrome's `Fetch` domain and answer the write calls with `Fetch.fulfillRequest`
  (method described in GUIDE.md, "Testing").

## Tests

The tests are not part of the installed package. Run them from a clone of the
repo, with pytest installed alongside it:

```bash
git clone https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git
cd Play-store-console-deployment-flow
python3 -m pip install -e . pytest
python3 -m pytest tests/                       # unit tests (create, app content, deploy, LLM), no network
python3 tests/verify_llm_smoke.py              # real `deploy manufacture` against a local NIM server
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

Auth: the service account from [Setup step 3](#3-set-up-the-credentials).
The `examples/` paths below exist only in a clone of this repo.

```bash
python3 -m deploy run --input examples/relay-habit-tracker.play.json [--plan-only] [--yes]  # all stages below, in order
python3 -m deploy manufacture --input examples/relay-habit-tracker.play.json   # -> output/bz.relay.app-1.json
python3 -m deploy content --input examples/relay-habit-tracker.play.json       # content agent alone, one locale
python3 -m deploy plan   --spec output/bz.relay.app-1.json          # read-only diff, no store call
python3 -m deploy preflight --spec output/bz.relay.app-1.json       # REAL edit + Google's dry run, then deleted
python3 -m deploy deploy --spec output/bz.relay.app-1.json [--yes]  # validate (dry run) -> commit
python3 -m deploy status --run-id <id>
python3 -m deploy harden --run-id <id>             # root-fix proposal + regression test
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

**One deploy at a time.** A run is held under a lock on the app
(`<db>.<package>.lock`: `flock` on macOS/Linux, `msvcrt.locking` on Windows; before
0.0.4 Windows had no lock); a second concurrent `deploy` or `preflight` of the same
package exits 3 rather than opening a competing edit.

**Image identity.** Google documents `Image.sha256` only as "a sha256 hash of the
image" and Play re-encodes some uploads, so the stored hash need not equal the
file's. The mapping is learned from each upload response and kept per package, so
an app whose images Play rewrites uploads once rather than on every deploy.

Input file ([`examples/relay-habit-tracker.play.json`](examples/relay-habit-tracker.play.json))
— the single source of what to deploy: `app` (package_name, name — the name the
shell was created with, default_locale, locales, category), `concept` (pitch, features, audience, changelog), `contact` (email,
website, phone), `urls` (privacy_policy_url), `release` (track, aab_path,
version_codes, status, user_fraction), `data_safety` (`csv_path` — your Play
Console export, sent verbatim; `collected[]` — the same facts in plain terms, kept
for whoever fills the questionnaire, never pushed; any entry collected or shared
blocks a full run unless `app_content.collects_user_data` is `true`), `media` (screenshots, icon,
feature graphic).

**Console-only — the API has no field for these** (checked against the discovery doc):
app category, privacy policy URL, content rating (IARC), target audience, ads
declaration, advertising ID declaration. The `app` stage of `run` pushes them through the
console's own endpoints (GUIDE §5.2a); production publishing is blocked without them.

Exit codes: 0 ok/noop · 2 validation/data halt · 3 auth/not-found · 4 declined · 1 unexpected.
Tests: `python3 -m pytest tests/deploy` (offline). Live dry run (never commits):
`PLAY_LIVE_DRYRUN=1 PLAY_LIVE_SPEC=spec.json python3 -m pytest tests/deploy/test_apply_dryrun.py`.

## Dashboard (web UI)

The deploy pipeline driven from a browser form instead of a JSON file — same
`validate_input` and same `python3 -m deploy run`, no pipeline logic duplicated.

```bash
play-pipeline                       # http://127.0.0.1:8770, opened in the browser (stdlib http.server)
kill $(lsof -ti tcp:${PLAY_DASHBOARD_PORT:-8770})   # stop it / free the port (Ctrl+C if in the foreground)
# Windows (PowerShell): Stop-Process -Id (Get-NetTCPConnection -LocalPort 8770 -State Listen).OwningProcess
```

Fill the form or Import a `play_input.json`; **Validate** calls `/api/validate`
(the CLI's front gate) and reports pass or every issue; **Validate & Deploy**
writes `output/<package>-input.json` and spawns
`python3 -m deploy run --input … [--plan-only] [--yes]`, streaming the stage view
and log. Each section card is white until the validator proves it, green once it
passes, red where a Validate flagged it. **Settings** edits the workspace's `.env`
with the same checks every command runs at startup (the API key is never sent to
the browser). Host/port: `--host`/`--port` or `PLAY_DASHBOARD_HOST`,
`PLAY_DASHBOARD_PORT`.
