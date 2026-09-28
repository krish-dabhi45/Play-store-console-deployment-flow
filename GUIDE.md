# Guide — create a new Play Console app from the script

Once set up, one command creates a new app:

```bash
python3 -m playconsole "My App" --package com.mycompany.myapp
```

It prints the new app's numeric id and exits `0` only after the app exists, is set
up, **and its console dashboard loads**. Everything below is how to get there on
macOS and Windows, what the command does on the wire, and what every error means.

Last verified live: **2026-09-17**, Play Console build `play_console_ui_20260916_2240`.

---

## 1. Install (once)

One command installs the tool, asks for the settings it needs, and opens the
dashboard. Run it in the folder that should hold `.env`, `secrets/` and `output/`
— that folder is the tool's workspace:

```bash
python3 -m pip install "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git" && python3 -m play_pipeline
```

Needs Python 3.10+, Google Chrome, and a machine that can `git clone` this repo (it
is private). It starts the dashboard and opens it in your browser; until the
required settings are saved, the dashboard opens on its setup screen (§2).

| Command | Does |
|---|---|
| `play-pipeline` | dashboard on `http://127.0.0.1:8770`; opens on its setup screen until the required settings are saved |
| `play-pipeline setup` | the same settings asked in the terminal instead (optional) |
| `play-pipeline update` | install the newest release (GitHub `main`) over this one — see §7 |
| `play-pipeline --version` | the installed version |
| `play-pipeline --port 9000 --no-browser` | another port (also `PLAY_DASHBOARD_PORT`); do not open a browser |

`play-pipeline: command not found` means pip put the script in a folder that is not
on `PATH`; `python3 -m play_pipeline …` runs the same command. The pipeline CLIs
used in the rest of this guide (`python3 -m playconsole …`, `python3 -m deploy …`)
come with the same install.

**Working on the code** (the dev machine): from the repo root, `pip install -e .`
(`pip install -r requirements.txt` does the same). Edits then take effect with no
reinstall. `play-pipeline update` refuses to run on such an install unless you
pass `--force`, because it would replace your checkout with a snapshot of `main`.
Shipping a new version: [RELEASE.md](RELEASE.md).

## 2. Configure (once)

The dashboard asks. Until four settings are saved it opens on **Set up Play
Pipeline**, and **Deploy** reopens that screen instead of starting a run:

| Setting | Needed for | Entered as |
|---|---|---|
| `PLAY_DEVELOPER_ID` | creating the app and pushing App content | the number in your console URL |
| `NVIDIA_API_KEY` | manufacture (the LLM that writes the listing) | pasted; never sent back to the browser |
| `NVIDIA_MODEL` | manufacture | a current model id |
| `PLAY_SERVICE_ACCOUNT_JSON` | plan and deploy | **Upload key file** — the JSON key from Google Cloud Console -> IAM -> Service Accounts -> Keys |

Every value is checked with the code the pipeline runs: an invalid one is refused
with the reason and nothing is written (what you typed stays in the form), and an
uploaded key is accepted only if the pipeline's own loader
(`deploy/executor/auth.py`) can build credentials from it. Saved values go to
`.env` in the folder `play-pipeline` runs from, created from the template
[`play_pipeline/env.example`](play_pipeline/env.example); the key file goes to
`secrets/play-service-account.json` there. Both are owner-only (`chmod 600`). A
value set in the shell's environment counts too, since the commands read it first.

Once saved, the dashboard stops asking.

### Change credentials later

A new NVIDIA key, another model, a rotated service-account key or another
developer id — in the dashboard, sidebar -> **Credentials**:

| Credential | Shown | To change it |
|---|---|---|
| `PLAY_DEVELOPER_ID` | the saved id | edit the field |
| `NVIDIA_API_KEY` | only its last 4 characters, as `••••••••1234` | type the new key; a blank field keeps the saved one |
| `NVIDIA_MODEL` | the saved model id | edit the field |
| `PLAY_SERVICE_ACCOUNT_JSON` | the saved key's path and its service account email | **Replace key file (.json)…** — the new key replaces the saved one only after the pipeline's loader accepts it |

**Save changes** checks the values with the code the commands run; an invalid one
is refused with its reason and nothing is written. On success it lists the keys
that changed ("Nothing changed" when none did). The next Validate or Deploy uses
the new values — no restart, no reinstall; updating the package (§7) never
touches them. They live in `.env` and `secrets/play-service-account.json` of the
folder `play-pipeline` runs from.

Every other setting is under **Settings** (§5.5), which also links to
Credentials. In a terminal, `play-pipeline setup` asks the same four again: Enter
keeps a value, `-` clears it, and the service-account key is given as a file path
there instead of an upload.

The settings this guide's app-creation steps use:

| Variable | Required | Example | What it is |
|---|---|---|---|
| `PLAY_DEVELOPER_ID` | **yes** | `7882276190389985202` | the number in your console URL: `play.google.com/console/u/0/developers/<THIS>/app-list` |
| `PLAY_APP_PACKAGE` | **yes** (or pass `--package`) | `com.mycompany.myapp` | the app's package name — see rules below |
| `PLAY_APP_NAME` | yes (or pass it as the argument) | `My App` | display name, max 30 characters (the console form's limit) |
| `PLAY_LANGUAGE` | no, default `en-US` | `en-GB` | default store language, sent as-is to Google |
| `PLAY_CDP_PORT` | no, unset = auto-discovered | `9222` | Chrome's remote-debugging port to attach to |
| `PLAY_CREATE_TIMEOUT` | no, default `60` | `60` | seconds for the create + setup calls |
| `PLAY_READY_TIMEOUT` | no, default `30` | `30` | seconds to wait for the new app's dashboard data after setup |

Command-line values override `.env`: `"My App"` overrides `PLAY_APP_NAME`,
`--package` overrides `PLAY_APP_PACKAGE`, `--language` overrides `PLAY_LANGUAGE`.

### Package name rules (checked before anything is sent)

- two or more parts separated by dots: `com.mycompany.myapp`
- every part starts with a letter and contains only letters, digits and `_`
- max 150 characters (the console form's limit)
- it must be free according to the console's own availability check (step 0
  below). Your AAB's `applicationId` must equal it.

Rejected locally: `myapp` (one part), `com.my-app` (hyphen), `1com.app` (starts
with a digit), `com..app` (empty part).

What the availability check returned on 2026-09-17:

| Package | Result | Tool |
|---|---|---|
| never used, e.g. `com.zzcapture.probe` | `1` available | creates |
| belonged to an app on this account that was **deleted** | `2` available on Play, owned on Android | creates (the console form does too) |
| belongs to an existing app (this or any account), e.g. `com.whatsapp` | `4` already in use | refuses, nothing created |
| `3` (available on Play, not on Android) | — | refuses, like the form |

**Why it is mandatory:** the console's own create form always sends the package.
An app created without one (possible only through the raw API) is broken — its
dashboard shows *"An unexpected error has occurred. Please try again. (XXXXXXXX)"*
because `GET …/apps/<id>/setup` returns `400 INVALID_ARGUMENT`. That happened to
"mirror testing app" (`4972052006335742824`) on 2026-09-17; the tool now refuses to
do it.

## 3. Get a signed-in Chrome the tool can attach to (once per Chrome session)

The tool never types a password and never launches Chrome for you. It attaches to
a Chrome that has remote debugging on and is signed in to the Play Console.

**Option A — your everyday Chrome (Chrome 144+):** open
`chrome://inspect/#remote-debugging` and turn remote debugging on. Sign in to
`https://play.google.com/console` in that Chrome.

**Option B — a separate Chrome profile started with a debug port.** Chrome 136+
ignores `--remote-debugging-port` on the default profile, so give it its own
`--user-data-dir`:

- macOS:
  ```bash
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
    --remote-debugging-port=9222 --user-data-dir="$HOME/ChromeDebug"
  ```
- Windows:
  ```bat
  "C:\Program Files\Google\Chrome\Application\chrome.exe" ^
    --remote-debugging-port=9222 --user-data-dir="C:\ChromeDebug"
  ```

Sign in to `https://play.google.com/console` in the window that opens. The login is
kept in that profile, so later you only need to start Chrome with the same command.

**First run only:** Chrome shows **"Allow remote debugging?"** — click **Allow**
within 60 s (`PLAY_APPROVE_TIMEOUT`). A background relay
(`python -m playconsole.cdp_relay`, started automatically, state in
`secrets/cdp_relay.json`, log in `secrets/cdp_relay.log`) keeps that one approved
connection, so later runs don't ask again until Chrome restarts or you run
`python -m playconsole.cdp_relay --stop`.

## 4. Create an app

```bash
python3 -m playconsole "My App" --package com.mycompany.myapp
# or, with PLAY_APP_NAME and PLAY_APP_PACKAGE in .env:
python3 -m playconsole
```

Successful output (took 15.8 s in the 2026-09-17 live run):

```
ready: https://play.google.com/console/u/0/developers/<devId>/app/<appId>/app-dashboard
<appId>
```

The app id is the only thing on **stdout** (safe to capture with
`APP_ID=$(python -m playconsole …)`); the `ready:` line goes to stderr.

### What the command does, in order

1. **Local checks — nothing is sent yet.** App name present and ≤ 30 characters;
   only App + Free requested; package name valid and ≤ 150 characters; cooldown
   guard (see §6) not active.
2. **Opens its own Play Console tab** (`…/developers/<devId>/app-list`) in your
   Chrome and waits until it is a fully loaded `play.google.com/console` page. It
   never uses a tab you have open, because another person or session using that
   tab can navigate it while the requests are in flight. The tab is closed at the
   end — also when anything fails. If the tab lands on the Google login page, or
   the page has no `SAPISID` cookie, the run stops with `session login required`.
3. **Runs these calls inside that tab**, with your browser's own cookies. The
   `Authorization: SAPISIDHASH …` header is computed in the page; nothing is copied
   out of the browser. All go to
   `https://playconsoleapps-pa.clients6.google.com/v1/developers/<devId>`:

   | # | Call | Body | Retries |
   |---|---|---|---|
   | 0 | `GET :checkPackageNameAvailability?packageName=<package>` | — | none; answer `{"1":n}`: continue only on `n` = 1 or 2 (see §2) |
   | 1 | `POST :createAppV2` | `{"1":{"1":"<devId>"},"2":"<name>","3":"<lang>","4":1,"5":false,"6":true,"7":true,"9":{"1":true},"11":"<package>"}` | **none** — a retry could create a duplicate app |
   | 2 | `POST /apps/<id>/appSigning:autoEnrollNewApp` | `{"1":{"1":{"1":"<devId>"},"2":{"1":"<id>"}}}` | up to 4 on 429/5xx |
   | 3 | `POST /apps/<id>/appIntegrityProtectionConfig?$httpMethod=PATCH&updateMask.paths=license_check` | `{"3":{"1":true}}` | up to 4 on 429/5xx |
   | 4 | `GET /apps/<id>/setup` | — | polled every 2 s until `200`, for up to `PLAY_READY_TIMEOUT` |

   Calls 0–3 are exactly what the console's create form sends (captured
   2026-09-17: call 0 from the form's "Check availability" button, calls 1–3 by
   submitting the real form with every write intercepted in Chrome). Call 4 is the first app-specific request the dashboard makes; the
   console shows the "unexpected error" banner when it fails. A brand-new app can
   answer it with `403` for a few seconds, which is why the tool waits.

   Field meanings in call 1: `1` developer id · `2` app name · `3` default
   language · `4` app type (`1` = App) · `5` paid (`false` = Free) · `6` meets
   Developer Programme Policies · `7` accepts US export laws · `9` `{"1":true}` =
   distributed on Android · `11` package name.

4. **Everything runs within `PLAY_CREATE_TIMEOUT + PLAY_READY_TIMEOUT` seconds**
   (90 by default). Any request still open at that deadline is aborted, so the
   command always ends.
5. **Logs the result** to `secrets/create_history.json` for the cooldown guard.

### Exit codes

| Exit | Meaning | stdout | What to do |
|---|---|---|---|
| `0` | app created, signing + integrity set, dashboard loads (and every requested content write returned 200) | app id | continue with §5 |
| `3` | app **was created**, but signing, integrity, or the dashboard check did not succeed in time — or a content write after the create failed (the message names it) | app id | open the `dashboard:` link printed on stderr and check the app. **Do not re-run the same command** — that creates a second app |
| `1` | no app was created: bad/missing/too-long package or name, package not available (`package name is already in use …`), or `createAppV2` rejected (message shows the HTTP status and Google's error body) | — | fix the reason and re-run |
| `1` | the message says **"The app MAY have been created"** (interrupted or timed out before an id came back) | — | check the console app list for the name **before** re-running |
| `2` | setup problem: bad `.env` value, no app name, Chrome not signed in (`session login required`), or no reachable Chrome | — | fix what the message names (§2, §3) |
| `4` | refused by the local quota guard (§6) — **nothing was sent** | — | wait until the printed clock time, or add `--force` |

## 5. App content — push it in the same run, or later

The console's "Set up your app" checklist has 11 tasks. The androidpublisher API
has no field for 10 of them; this tool writes them through the console's own
endpoints (same signed-in Chrome, same auth as the create). Verified live on
2026-09-17 on a fresh app: all ten came back ticked on the dashboard; only **Set
up your Store Listing** stayed open (it needs a bundle — see §5.2).

```bash
# create + everything in one command (46 s on 2026-09-17):
python -m playconsole "My App" --package com.mycompany.myapp \
  --privacy-policy https://mycompany.com/privacy \
  --ads no --category LIFESTYLE \
  --contact-email me@mycompany.com --website https://mycompany.com/support \
  --age-bands 18_PLUS --no-data-collection \
  --no-sign-in-required --no-financial-features --no-health-features --not-government \
  --content-rating me@mycompany.com --show

# or later, to an app that already exists:
python -m playconsole --app-id 4975173526097089771 --ads yes --category TOOLS --show
```

Every value is validated locally first (in the create run, before the create), so a
typo cannot leave a new app half-configured. The writes are sent in the order below
through one tab; the first non-200 stops the run and names the step. `--show` (or
any write) prints the app's current content afterwards, read back from the console.

| Checklist task | Option | Request (base `…/v1/developers/<devId>/apps/<appId>`) |
|---|---|---|
| Set privacy policy | `--privacy-policy URL` | `PATCH /privacyPolicy?updateMask.paths=url` `{"1": URL}` |
| Ads | `--ads yes\|no` | `PATCH /adsDeclaration?updateMask.paths=developer_declaration` `{"1": 2}` yes / `{"1": 1}` no |
| Advertising ID | `--no-advertising-id` | `PATCH /declarations/POLICY_DECLARATION_ID_ADVERTISING_ID` declaration 6, question 66 = false |
| Select an app category | `--category NAME` | `PATCH /storesettings?updateMask.paths=app_category` `{"1": appRef, "3": {"1": enum}}` — names in `app_content.APP_CATEGORIES` (32 app + 18 game) |
| …and provide contact details | `--contact-email`, `--contact-phone`, `--website` | `PATCH /storesettings?updateMask.paths=app_contact_information` `{"1": appRef, "4": {"1": email, "2": phone, "3": website}}` |
| Target audience | `--age-bands 13_15 16_17 18_PLUS` | `PATCH /targetAudienceContent?updateMask.paths=<7 paths>` `{"1": [bands], "2": {}, "11": true, "12": 0}` |
| Data safety | `--no-data-collection` | `PATCH /declarations/POLICY_DECLARATION_ID_PSL` question 5 = false |
| Sign-in details (app access) | `--no-sign-in-required` | `PATCH /testingCredentials?updateMask.paths=android_testing_consent,credentials,login_required` `{"1": false, "3": true}` |
| Financial features | `--no-financial-features` | `PATCH /declarations/POLICY_DECLARATION_ID_FINANCE` question 87 → [130] |
| Health | `--no-health-features` | `PATCH /declarations/POLICY_DECLARATION_ID_HEALTH` question 185 → [330] |
| Government apps | `--not-government` | `PATCH /declarations/POLICY_DECLARATION_ID_GOVERNMENT_APPS` question 78 = false |
| Content rating | `--content-rating EMAIL` | `POST /contentRating:startFilledQuestionnaire` → `PATCH /contentRating/<qId>/filledIarcQuestionnaire` (10 answers) → `POST …:calculate` → `POST …:applyRating` |

All PATCHes are `POST` with `?$httpMethod=PATCH`; `appRef` =
`{"1":{"1":"<devId>"},"2":{"1":"<appId>"}}`. Every body is the one the console's
own **Save** button sent (captured with the writes intercepted), then replayed
live and read back. Full detail and read-back calls: the docstring of
[`playconsole/app_content.py`](playconsole/app_content.py).

### 5.1 What each declaration means — read before using it

The tool only carries the **"none / no"** answer for the declaration pages,
because those are the only answers that were captured:

- `--no-data-collection` declares the app **collects and shares no** required user
  data type. If your app sends any user data off the device, do not use it — fill
  the Data safety form in the console.
- `--no-sign-in-required` declares **no part of the app is restricted** (no login,
  no paid content needed to review it). Otherwise, enter the test credentials in
  the console.
- `--no-financial-features`, `--no-health-features`, `--not-government` declare the
  app has none of those features / is not a government app.
- `--content-rating EMAIL` fills the IARC questionnaire as **"All other app
  types"** with every content question answered **No** (questionnaire version
  10.0; result: Everyone / PEGI 3 / USK All ages / Rated for 3+). Games, social/
  communication apps, or any app with user-generated content, purchases, location
  sharing, violence, etc. must answer differently — do that in the console. A
  different questionnaire version is refused, not guessed.
- `--age-bands`: only `13_15`, `16_17`, `18_PLUS`. Any band under 13 adds the
  Families-policy steps, whose requests were not captured, so they are refused.

The console then shows "Change saved. Send for review in Publishing overview" —
nothing is sent for review by this tool.

### 5.2 Store listing, bundle and release — the `deploy` pipeline

The store listing text, the app bundle, the track release and Data safety go
through the service-account `androidpublisher` API in `deploy/`. It reads two things
from `.env` (both already there): `PLAY_SERVICE_ACCOUNT_JSON`
(`secrets/play-service-account.json`, the JSON key from Google Cloud) and the
`NVIDIA_*` keys that write the listing prose.

**One command does all of it** — manufacture the listing, create the app shell if it
does not exist yet, plan the diff, and deploy:

```bash
python -m deploy run --input examples/focus-timer.no-aab.play.json --yes
```

`run` executes four stages in order and stops at the first failure:

1. **manufacture** — the LLM writes the per-locale listing prose (title, short and
   full description, release notes) from `concept.pitch`; every other field is copied
   from the input verbatim, never invented. Writes the spec to
   `output/<package>-<first version code>.json`.
2. **app** — probes the package with the service account. If Google 404s it, the app
   shell is created via `python -m playconsole` (§4) and, in the **same call**, its
   **App content** is filled from the input: privacy policy, ads, category, contact,
   target audience, data safety, sign-in, and the financial/health/government
   declarations plus content rating (see §5.2a). The flow **remembers the console id
   of every app it creates** (in the run-state DB, `PLAY_DB_PATH`), so on later runs
   an existing app is converged to the input automatically — every declaration is an
   idempotent write. `app.app_id` is needed only for an app created **outside** this
   flow (the androidpublisher API cannot resolve the id from the package); without it
   the stage says exactly what to add. So a first-ever deploy needs no separate step,
   and neither does a re-run.
3. **plan** — diffs the manufactured spec against what is already on the store and
   prints the exact edit operations.
4. **deploy** — stages the edits, runs Google's dry-run validation, waits at the
   review gate (below), then commits.

Flags: `--plan-only` stops after stage 3 (nothing is written to the store); `--yes`
skips the review gate on non-production tracks; `--out PATH` overrides where the spec
is written; `--input` is required. `run` returns the first stage's non-zero exit,
and the codes are by cause: `0` success/no-op · `2` validation or data rejected ·
`3` auth or app-not-found · `4` declined at the gate · `1` unexpected.

#### 5.2a App content (privacy policy, ads, ratings, declarations)

The androidpublisher API has **no field** for the App content declarations, so the
`app` stage pushes them through the Play Console's own endpoints (`python -m
playconsole`, §5), from your input's `app_content` block and `urls.privacy_policy_url`
/ `app.category` / `contact`. What it sends, and from which field:

| Console App-content task | Input field | Sent |
|---|---|---|
| Privacy policy | `urls.privacy_policy_url` | the URL — **required**: `run` and the dashboard's Deploy refuse to start without it (`privacy.missing`), before manufacture |
| Ads | `app_content.contains_ads` | yes / no — **required, no default**: `run` and the dashboard's Deploy refuse to start without it (`ads.missing`) |
| Advertising ID | `app_content.uses_advertising_id` (dashboard: App content -> Advertising ID) | **default: read from `release.aab_path`** — "No" when no module manifest declares `com.google.android.gms.permission.AD_ID`. `false` with a bundle that declares it is blocked (`ad_id.contradicts_bundle`). `true` (or no bundle and no answer) leaves it for the console, with a note |
| App category | `app.category` | the category, as given in the input |
| Contact details | `contact.email/website/phone` | as given |
| Target audience | `app_content.target_age_bands` | age bands — **default all of 13_15, 16_17, 18_PLUS** (everyone 13 and up) |
| Data safety | `app_content.collects_user_data` | **"No" — collects/shares no required user data — saved, by default.** A full run is blocked (`data_safety.contradicts_collected`) when `data_safety.collected` records any data as collected or shared and this is not `true`. Set it `true` and give `data_safety.csv_path` to send the real answers instead (deploy stage) |
| App access (sign-in) | `app_content.sign_in_required` | "not restricted" when `false` |
| Financial / Health / Government | `app_content.has_financial_features` / `has_health_features` / `is_government_app` | the "none / no" declaration when `false` |
| Content rating | `app_content.rate_content_all_no` | IARC 10.0 as **"All other app types"**, contact = `contact.email`, and **No** to every section — Downloaded app, User content sharing, Online content, Promotion or sale of age-restricted products or activities, Miscellaneous — then calculated and applied (rates Everyone / PEGI 3) |

Only the **"no / none"** side of sign-in, financial, health, government and
advertising ID is available (that is all that was captured), and content rating is only the all-"No"
questionnaire — so set any of those `true` **only** if it is true, and then finish
that one page in the console. Data safety is answered "No" unless
`app_content.collects_user_data` is `true`, and then the real answers need
`data_safety.csv_path` (without it the form is left unset and Google blocks review) —
see §5.2 Data safety. `data_safety.collected` is never sent, but it must agree with
that answer: data recorded there as collected or shared with `collects_user_data`
not `true` blocks a full run, because the "No" would be false.

#### 5.2b Store listing graphics

The Store listing's visual assets go through the **deploy** stage (androidpublisher
`edits.images`), from the `media` block — keyed by package, so no `app.app_id` is
needed. Each section is set as an exact, ordered list (delete-all then upload), and a
re-run that matches uploads nothing (the stored sha256 is remembered). They are
planned and shown in the console's own order:

| Console section | `media` field | Requirement | Count |
|---|---|---|---|
| Common visual assets — app icon | `icon` | **512×512**, 32-bit PNG with alpha, ≤ 1 MB | 1 |
| Common visual assets — feature graphic | `featureGraphic` | **1024×500**, PNG or JPEG | 1 |
| Phone screenshots | `phoneScreenshots` | 320–3840 px per side, PNG (24-bit, no alpha) or JPEG | up to 8 |
| Tablet — 7-inch | `sevenInchScreenshots` | 1080–7680 px per side | up to 8 |
| Tablet — 10-inch | `tenInchScreenshots` | 1080–7680 px per side | up to 8 |

Every file is checked locally (format, dimensions, colour, size, count) before the
run spends anything; a bad file is named at input validation. Google marks the Store
listing complete only once the icon, the feature graphic and **≥ 2 phone
screenshots** are set — supply at least those to finish the listing.

#### With or without an `.aab`

- **`aab_path: null`** (as in `examples/focus-timer.no-aab.play.json`) — deploys the
  app details and store listing and does **not** publish a release. The
  `version_codes` in the input are not sent, because no bundle carries them; the run
  prints `deploying details/listing only, not publishing a release on track '…'` and
  commits the listing. Use this to push listing text before you have a signed build.
- **`aab_path` set to a signed `.aab`** — uploads the bundle, then publishes a release
  on `release.track` (default `internal`) naming that bundle's version code.

#### The review gate

With `PLAY_REQUIRE_APPROVAL=1` (the default), after the dry run passes and before
anything is committed, `deploy` prints the listing it is about to publish and asks
`Publish now? [y/N]`. Answer `n` to abort with nothing written (exit 4). `--yes` skips
this on non-prod tracks; on `production` it is always asked, `--yes` or not.

#### Data safety

By default the `app` stage answers the form **"No"** (the app collects or shares no
required user data) and **saves** it — the same captured console write as the other
declarations. Two other states, both explicit:

- **`app_content.collects_user_data: true` + `data_safety.csv_path`** — the app does
  collect data. Google's form is a fixed questionnaire whose question ids exist only
  in the CSV you export from Play Console (App content -> Data safety -> Export to
  CSV); point `csv_path` at that export, put the answers in `data_safety.answers`,
  and the `deploy` stage fills the "Response value" column and sends it
  (`applications.dataSafety`). The "No" declaration is then not sent.
- **`collects_user_data: true` with no `csv_path`** — Data safety is **left unset**,
  and the run says so at input validation, before manufacture. Google blocks review
  until it is complete.

`data_safety.collected` is notes for whoever fills the export. It is never sent, but
a full run refuses to answer "No" against it (`data_safety.contradicts_collected`).

#### Run one stage at a time

All of these read the same files `run` does, so you can drive the flow by hand:

```bash
python -m deploy manufacture --input examples/focus-timer.no-aab.play.json
#   -> writes output/<package>-<first version code>.json
python -m deploy plan   --spec output/<package>-<first version code>.json   # diff only, no store call
python -m deploy deploy --spec output/<package>-<first version code>.json --yes
python -m deploy status --run-id <id>     # why a run halted, read back from the ledger
```

### 5.3 The input file

`--input` takes one JSON file with every fact about the app plus the short pitch the
LLM turns into the listing. Real, runnable examples ship in `examples/`
(`focus-timer.no-aab.play.json`, `relay-habit-tracker.play.json`). The shape:

```jsonc
{
  "app": {
    "package_name": "com.mycompany.myapp",  // required; the package you own (§2 rules)
    "name": "My App",                        // shell display name, <= 30 chars
    "app_id": "",                             // only for an app created OUTSIDE this flow; the flow remembers its own
    "default_locale": "en-US",
    "locales": [],                            // extra listing languages; default always included
    "category": "PRODUCTIVITY"                // App content -> category (pushed via the console, §5.2a)
  },
  "concept": {
    "pitch": "One paragraph describing what the app does — the ONLY thing the LLM writes from.",
    "features": [], "audience": "", "tone": "clear, friendly",
    "changelog": []                           // empty = first release, no release notes
  },
  "contact": { "email": "support@mycompany.com", "website": "", "phone": "" },
  "urls": { "privacy_policy_url": "https://mycompany.com/privacy" },
  "release": {
    "track": "internal",                      // internal | alpha | beta | production
    "aab_path": null,                         // null = listing/details only; a path = publish a release
    "version_codes": [1],
    "status": "draft",                        // draft | completed | inProgress | halted
    "all_countries": true                     // target the release at every country
  },
  "data_safety": { "collected": [] },         // or add csv_path + answers (§5.2)
  "app_content": {                            // App content declarations (§5.2a) — your ground truth
    "contains_ads": true,                     // required: true = shows ads, false = none
    "target_age_bands": ["13_15", "16_17", "18_PLUS"],   // default: everyone 13 and up
    "sign_in_required": false,
    "has_financial_features": false,
    "has_health_features": false,
    "is_government_app": false,
    "collects_user_data": false,              // default: Data safety answered "No" and saved
    "rate_content_all_no": true               // all-"No" IARC rating; false = rate it in the console
  },
  "media": {                                  // Store listing graphics (§5.2b), by console section
    "icon": null,                             // Common visual assets: 512x512 32-bit PNG (alpha)
    "featureGraphic": null,                   //   and 1024x500 PNG/JPEG
    "phoneScreenshots": [],                   // Phone: 320-3840 px per side, up to 8
    "sevenInchScreenshots": [],               // Tablet 7": 1080-7680 px per side, up to 8
    "tenInchScreenshots": []                  // Tablet 10": 1080-7680 px per side, up to 8
  }
}
```

Only `app.package_name`, `concept.pitch`, `contact.email` and `release.version_codes`
are required; the rest are optional — the values above are what a first internal
deploy typically uses (a brand-new, never-published app takes `status: "draft"` until
its first Console publish). Every value is validated locally before any store or LLM
call, so a typo stops the run before it spends anything.

### 5.4 Delete a never-published app

```bash
python -m playconsole --delete-app 4973645392773652346 --confirm-package com.zze2e.t1789650662
```

Reads the app first and refuses unless `--confirm-package` equals its package
(`POST /apps/<id>/deleteV2?$httpMethod=DELETE {"1": appRef}`). Verified live: the
wrong package is refused with the app's real name and package printed; the right
one deletes.

### 5.5 Dashboard — fill and deploy from a browser

The same pipeline, driven from a web form instead of an input file.

```bash
play-pipeline                       # serves http://127.0.0.1:8770 and opens it
python -m deploy.dashboard          # the same server from a checkout; opens no browser
```

Standard-library only (`http.server`, no web framework); it reimplements no
pipeline logic. Host and port override with `--host` / `--port` or
`PLAY_DASHBOARD_HOST` / `PLAY_DASHBOARD_PORT`. It answers only requests whose
`Host` names this machine, and only JSON POSTs from its own page — another
website open in the same browser cannot drive it.

**Stop it / free the port.** In the terminal that runs it, `Ctrl+C`. If it is in
the background, or the port is stuck, kill whatever holds it — starting on a busy
port prints this same command instead of a traceback. It reads the port, so it
still works after you override `PLAY_DASHBOARD_PORT`:

```bash
kill $(lsof -ti tcp:${PLAY_DASHBOARD_PORT:-8770})      # macOS / Linux; -ti prints just the PID
# force it if a run is mid-flight:  kill -9 $(lsof -ti tcp:${PLAY_DASHBOARD_PORT:-8770})
```

- **Fill or import.** Type every field in the form, or paste a `play_input.json` /
  choose a `.json` file in the Import card and press **Load into Form** (button
  turns green — "✓ Loaded"). **Load example** fills it from
  `examples/focus-timer.no-aab.play.json`. **Export as JSON** shows the form as the
  exact input the pipeline would receive.
- **Card colours** track each section against the real validator: **white** = empty
  or not yet proven, **green** = the validator passed it (or it has content and the
  latest background check found no problem), **red** = a Validate/Deploy flagged it.
  A card glows in its colour only while the pointer is over it.
- **First-run setup** (§2) opens on load while a required setting is missing,
  and Deploy is refused (`setup_required`) until it is complete. Afterwards the
  same four are changed under sidebar -> **Credentials** (§2, "Change credentials
  later").
- **Settings** (sidebar → Settings) shows every `.env` setting grouped as in the
  template, with its description, a **required** tag on the four a full run
  needs, and **environment overrides** on any key also set in the dashboard's own
  environment (the `.env` value is ignored while it is). **Save settings** (or
  Enter) checks the values with the same code every command runs at startup; one
  invalid value and nothing is written. The API key is never sent to the browser —
  only a mask — and a blank key field keeps the saved key. A missing required
  setting or a service-account path with no key file behind it is a warning, not
  a block, and also shows as a banner at the top of the page. The next Validate or
  Deploy reads the new values; no restart.
- **Validate** runs the CLI's `validate_input` (`POST /api/validate`) and pops the
  result — the passing summary, or every issue with its field. Nothing is sent to
  Google.
- **Validate & Deploy** validates first; a blocked input never starts a run.
  Otherwise it writes `output/<package>-input.json` and spawns
  `python -m deploy run --input … [--plan-only] [--yes]`, streaming the stage view
  (manufacture → app → plan → deploy) and log below. The **mode** dropdown picks
  *Full deploy* or *Plan only* (`--plan-only`, never commits); **Stop** ends a run.

## 6. Rate limit and the quota guard

Google limits `createAppV2` **per account** (`HTTP 429`, `RESOURCE_EXHAUSTED`) — the
same limit the console's web form hits. Nothing client-side can raise it, and each
attempt made while limited restarts Google's window.

The tool records every `createAppV2` outcome in `PLAY_CREATE_HISTORY`
(`secrets/create_history.json`) and refuses locally — exit `4`, before Chrome or
Google is touched — on one rule:

| Rule | Refuses when | Clears |
|---|---|---|
| **7-day lockout** | `createAppV2` answered `429` within the last 7 days | 7 days after that 429 |

There is **no local daily cap**: the tool creates as many apps a day as you ask
it to, until Google itself answers `429`. Successful creates are still written to
the log, but no rule reads them.

The message names the rule and the exact clock time it clears, e.g.:

```
error: skipping create — createAppV2 returned HTTP 429 on Fri 18 Sep 11:49; this
account is locked out for 7d 00h from then. Wait 7d 00h, until Fri 25 Sep 11:49. …
```

The 429 lockout is **flat, not escalating**, and a later successful create does not
lift it — a 429 means the account's window is spent, and re-probing it early is what
keeps it spent.

The lockout lives as `LOCKOUT_SECONDS` in `playconsole/quota_guard.py`. It is a
**constant, not a setting**: it models a limit Google enforces server-side, so
there is no `.env` var to shorten it — only `PLAY_CREATE_HISTORY`, which says
where the log goes. `--force` skips it for one run.

Only this tool's own creates are in that log; apps people create by hand in the
console spend the same Google quota but are invisible here.

---

## 7. Update, pin or remove the installed tool

The installed tool comes from GitHub `main` of this (private) repo. Updating
replaces only the package. The workspace — `.env`, `secrets/`, `output/` and
`deploy_runs.db` in the folder you run `play-pipeline` from — is never touched.

`python3` in the commands below must be the Python that runs `play-pipeline`.
This prints it:

```bash
head -1 "$(command -v play-pipeline)"
```

### Update to the newest release

```bash
play-pipeline --version
play-pipeline update
```

The same two commands on macOS, Linux and Windows. `update` runs pip itself and
ends when the update does; its exit code is pip's. A dashboard that is running
keeps working and keeps its old code until you restart it.

**Windows, what happens underneath:** `play-pipeline` there is `play-pipeline.exe`,
and pip has to move that file. Windows lets a running `.exe` be moved, but not while
a process holds it open, and up to 0.0.5 our own process did: Python's
`importlib.metadata` kept the `.exe` (also a zip, first on `sys.path`) open. From
0.0.6 the process takes it off `sys.path` first, so `update` renames its own `.exe`
to `play-pipeline.exe.<pid>.old` and pip writes a new one. The next `play-pipeline`
start deletes the `.old` file.

**Windows, installed version 0.0.5 or older:** use `py -m play_pipeline update`, with
every dashboard closed, for the update that brings you to 0.0.6. `update` runs the
code already installed, so this one update cannot use 0.0.6's fix:
- typed as `play-pipeline update`, 0.0.3 and older ran pip from inside the running
  `play-pipeline.exe`. That failed with `[WinError 32]` and left the package removed
  (next section but one).
- typed as `play-pipeline update`, 0.0.4 and 0.0.5 hand pip to a background
  `python.exe` and exit. The prompt comes back at once, pip's output prints under
  it, and when the update ends no new prompt is drawn, so the window looks stuck
  until you press Enter or Ctrl+C.

`py -m` starts `python.exe` rather than `play-pipeline.exe`, so none of these
versions hands off: pip runs in the foreground and the command ends with it.

**Windows, a dashboard started by 0.0.5 or older still running:** it holds the
`.exe` open, so `update` refuses with `Nothing was changed. … is held open by
another process` (exit 2). Stop that dashboard (Ctrl+C in its window) and run
`play-pipeline update` again.

A `--user` install is updated with `--user`, so it stays in your user site and the
command you type stays where it was.

Every way of running `update` (typed, `py -m`, from a folder holding a checkout,
with a dashboard running, without GitHub access, editable, source checkout, venv,
`--user`) runs on real Windows and macOS machines in `.github/workflows/update.yml`.

`update` runs `<that Python> -m pip install --upgrade
git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git` —
no `@ref`, so pip takes GitHub's default branch, `main` — then prints the old and
new version:

| `update` prints | Means | Do |
|---|---|---|
| `was play-pipeline A, now play-pipeline B` | installed B | restart the dashboard (below) |
| `… Same version as before: main has no newer release, or pip reused a cached build` | nothing new on `main`, or pip kept its build | force a fresh build: `python3 -m pip install --force-reinstall --no-cache-dir "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@main"` |
| `Nothing was changed. …play-pipeline.exe is held open by another process …` (exit 2) | Windows: a dashboard or run started by 0.0.5 or older still runs | Ctrl+C in that window, then `play-pipeline update` again |
| `update failed (pip exit N); pip's ERROR line above says why.` (exit N) | pip failed; its own `ERROR:` line names the cause | if the ERROR is about cloning: `git ls-remote https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git HEAD` must print a commit hash — else give the machine GitHub access |
| … `The failed pip run removed the installed package. Reinstall it:` | pip does not roll back a removal that fails part-way | run the reinstall command it prints (next section) |
| `This is an editable install of the checkout at …` (exit 2) | the dev machine (`pip install -e .`) | update that checkout with `git pull` (below) |
| `play-pipeline is not pip-installed in this Python — this is a source checkout` (exit 2) | running from a checkout without installing | `git pull` in the checkout |

A dashboard that was running keeps the old code until it is restarted:

```bash
kill $(lsof -ti tcp:${PLAY_DASHBOARD_PORT:-8770})
play-pipeline
```

Start it again from the workspace folder. If the new release needs a setting the
old one did not, the dashboard opens on its setup screen and asks for it.

### Repair an install an update left half-removed

Symptom: `play-pipeline` fails with `ModuleNotFoundError: No module named
'play_pipeline'` after an update failed with `[WinError 32] The process cannot
access the file because it is being used by another process: '…\Scripts\play-pipeline.exe'`.
That was `play-pipeline update` run on Windows with version 0.0.3 or older, which
ran pip from inside the running `.exe`. pip removes the old version in path order,
`Lib\site-packages` before `Scripts`. It had already removed the package when it
reached the locked `.exe`, and pip does not undo a removal that fails part-way.

Close every dashboard window, then reinstall only this package (its dependencies
are still installed), with the Python the failed run named on its `$` line:

```powershell
C:\Users\<you>\AppData\Local\Python\pythoncore-3.14-64\python.exe -m pip install --force-reinstall --no-deps "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git"
py -m play_pipeline --version
```

If pip then prints `WARNING: Ignoring invalid distribution ~…`, those are the
half-moved folders the failed run left in that Python's `Lib\site-packages`
(names starting with `~`); deleting them removes the warning.

### Install one particular version

A release tag or a full commit hash from `main`:

```bash
python3 -m pip install --force-reinstall "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@v0.1.1"
python3 -m pip install --force-reinstall "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@b91e76958ca53f2be4eb23daff051b7c80b9c7d0"
```

On 2026-09-23 no release tag exists on GitHub yet (`git ls-remote --tags origin`
prints nothing), so the `@v…` form fails until [RELEASE.md](RELEASE.md) step 7
tags a release; the commit form works now (that hash is `0.1.1`, PR #10). A
short hash also works; pip warns `Did not find branch or tag …, assuming revision`.
The next `play-pipeline update` moves the machine back to `main`.

### On the dev machine

An editable install (`pip install -e .`) runs the checkout's files directly:

```bash
git pull
kill $(lsof -ti tcp:${PLAY_DASHBOARD_PORT:-8770})
play-pipeline
```

No reinstall is needed, except after `pyproject.toml` changes its dependencies or
the `play-pipeline` command itself — then run `pip install -e .` again. `pip show
play-pipeline` reports the version of the last `pip install -e .`;
`play-pipeline --version` reads the code, so trust that one.

### Remove it

```bash
python3 -m pip uninstall play-pipeline
```

This removes the command and the package. Workspace folders stay as they are;
delete them yourself if you want them gone — `.env` holds the NVIDIA API key and
`secrets/` the service-account key.

All of §7 was run on 2026-09-23 in a throwaway environment against the real repo:
install from `main` (`0.0.1`), `update` (`was 0.0.1, now 0.0.1` plus the
same-version note, exit 0), install by full and short commit hash (`0.1.1`),
the forced fresh build of `main` (`0.0.1`), and uninstall.

## Not supported

- **Game or Paid** — the Game value of `createAppV2` field 4 has never been
  captured, so this tool has no option for it: field 4 is always `1` (App) and
  field 5 always `false` (Free). Sending a guessed enum on a create that cannot be
  undone is worse than not offering it. To add support, capture a real Game or
  Paid create (`python -m playconsole.capture`) and widen `build_body()`.
- **Declarations other than "none / no"**, IARC answers other than "all No", age
  bands under 13, the full Data-safety questionnaire (§5.1).
- **Starting Chrome** — see §3.
- **A Play account that is not Chrome's first signed-in Google account** — the
  tool always uses `/u/0/` and `X-Goog-AuthUser: 0`.

## Testing

Two kinds: tests that touch nothing outside the process (run any time), and tests
that hit real Chrome or real Google (run deliberately, on a throwaway app).

### Offline — no browser, no network

Chrome and the Google APIs are stubbed, so nothing is sent anywhere.

```bash
python -m pytest tests/                                  # whole suite: 369 pass, 1 skipped (the live dry-run below)
python -m pytest tests/deploy/                           # the deploy pipeline only (279)
python -m pytest tests/deploy/test_e2e_flow.py           # the e2e chain, input -> manufacture -> plan -> deploy -> commit (12)
python -m pytest tests/test_create_app.py tests/test_app_content.py   # the create path (26 + 16)
python -m pytest tests/test_settings.py tests/test_play_pipeline.py   # play-pipeline: .env settings, setup, update, package manifest, dashboard guard (33 + 16)
```

**`test_e2e_flow.py` is the automated end-to-end test.** It drives the real CLI
(`python -m deploy run` and each stage) against a fake Google (`FakeSvc`): it
manufactures a spec from an example input, creates the app shell when the fake 404s
the package, plans the diff, runs the dry run, and commits — asserting the exact
ops, their order, and the bytes sent at each step, including that an aab-less run
deploys the listing and details and skips the release. The other `tests/deploy/`
files pin the aggregator, the plan diff, the Data Safety renderer, error
classification and the input validator.

`test_app_content` (14) pins every content request body against the captured ones,
the enums, the validation, the IARC chain and the read-back decoder.
`test_create_app` (26) covers: config parsing; the `createAppV2` body; name/package
validation and length limits (and that they run before the quota guard or any Chrome
connection); that no Game/Paid knob exists and `build_body` always sends App + Free;
both quota rules and that neither is env-tunable; every result case (not signed in →
exit 2, package availability 3/4/failed → nothing created, 1/2 → create; signing,
integrity or dashboard failure → exit 3 with the id); the in-page call order
0→1→2→3→4; the tab wait surviving "Cannot find default execution context" and
`about:blank`; the tab being closed when opening fails. Tests that reach the Chrome
connection replace it with a stub, so no test sends anything to Google.

### LLM smoke over a real socket (no API key, no quota)

```bash
python tests/verify_llm_smoke.py                         # prints VERIFIED, or raises
```

Runs `python -m deploy manufacture` for real over TCP against a local server that
speaks the NVIDIA NIM wire format — real config, real `httpx`, the real streamed
parse/validate/repair loop and spec assembly; only NVIDIA itself is substituted. The
server answers the first request with rule-breaking copy and the second clean, so the
repair loop is exercised end to end.

### Live — real Chrome or real Google (run deliberately)

**A real deploy end-to-end** — manufacture, create-the-app-if-missing, plan and
deploy against your real Play Console. Use a TEST package **you own** on the
`internal` track. `--plan-only` runs manufacture + plan and stops before any store
write; drop it (add `--yes`) to actually deploy:

```bash
python -m deploy run --input examples/focus-timer.no-aab.play.json --plan-only   # manufacture + plan, no store write
python -m deploy run --input examples/focus-timer.no-aab.play.json --yes         # full deploy (listing/details; a release too if aab_path is set)
```

**A live dry-run against Google that never commits** — opens a real edit, applies the
ops, runs `edits.validate`, then `edits.delete`; it proves Google accepts the
requests without publishing anything or posting Data Safety. Needs a real SA key and
a manufactured spec on a TEST package (this is the one test skipped by `pytest tests/`
until you enable it):

```bash
PLAY_LIVE_DRYRUN=1 PLAY_LIVE_SPEC=output/<package>-<version>.json \
  python -m pytest tests/deploy/test_apply_dryrun.py -k live_dry_run
```

**Create a real app** (the only full test of the create path). Run only after
changing `playconsole/create_app.py` or `playconsole/app_content.py`, and delete the
app afterwards (§5.4):

```bash
TS=$(date +%s)
python -m playconsole "zz-test-delete-me $TS" --package "com.zztest.deleteme$TS"
```

Pass criteria:

1. exit `0`, a `ready:` line, and one numeric id on stdout;
2. open the `ready:` link: the dashboard loads **without** the "unexpected error"
   banner and the title is `Dashboard | zz-test-delete-me <TS>`;
3. delete it: `python -m playconsole --delete-app <id> --confirm-package com.zztest.deleteme$TS`.

### Checking a request change without creating an app

`python -m playconsole.capture` records the traffic when **you** click "Create
app" in the console — that creates a real app. To see what the form (or this tool)
sends *without* creating one, attach a second CDP client to the tab, enable
Chrome's `Fetch` domain on `*clients6.google.com*`, let `GET` requests continue
(`Fetch.continueRequest`) and answer every other request with
`Fetch.fulfillRequest` — for `createAppV2` return
`{"1":{"1":{"1":"<devId>"},"2":{"1":"<fake id>"}}}`, for the rest `{}`. That is how
calls 0–3 and the package refusal were verified on 2026-09-17. With a fake id,
call 4 answers `403`, so the run ends with exit 3 — expected.

---

## Troubleshooting

| Message / symptom | Cause | Fix |
|---|---|---|
| `update failed (pip exit N); pip's ERROR line above says why.` | pip failed; its `ERROR:` line names the cause | §7 |
| `ERROR: … [WinError 32] … play-pipeline.exe`, then `No module named 'play_pipeline'` | Windows: `play-pipeline update` from version 0.0.3 or older | §7 "Repair an install an update left half-removed" |
| `AUTH: Google refused <service account> on <package>` … `The caller does not have permission` (exit 3), often right after the app was created | The service account can open the app (account-level "View app information" covers new apps) but lacks the app permission a staged step needs. Permissions granted for chosen apps do not reach an app created later | Play Console of the account that owns the app -> Users and permissions -> the service account -> App permissions: add the app with the permissions the message lists (listing: "Manage store presence"; release: "Release apps to testing tracks" / "Release to production, exclude devices, and use Play App Signing"), or grant them for all apps. Then run again; nothing was committed |
| `This is an editable install of the checkout at …` (exit 2, from `update`) | the dev machine | `git pull` in the checkout (§7) |
| `Same version as before: …` (from `update`) | no newer release on `main`, or a cached pip build | §7: the `--force-reinstall --no-cache-dir` command |
| `port 8770 is already in use (another dashboard?)` | a dashboard is already running | stop it with the command the message prints — macOS: `kill $(lsof -ti tcp:8770)`; Windows (PowerShell): `Stop-Process -Id (Get-NetTCPConnection -LocalPort 8770 -State Listen).OwningProcess` — or `play-pipeline --port 8771` |
| `a package name is required` (exit 1) | no `--package` and `PLAY_APP_PACKAGE` empty | pass `--package` or set it in `.env` |
| `invalid package name '…'` / `package name is N characters` / `app name is N characters` (exit 1) | breaks the rules in §2 | fix the value |
| `package name is already in use (Play Console availability 4); nothing was created` (exit 1) | another app (any account) owns it | choose another package |
| `the console's package availability check failed (HTTP 400 …)` (exit 1) | Google rejected the package format | fix the package |
| Console dashboard shows *"An unexpected error has occurred. Please try again. (XXXXXXXX)"* | the dashboard's `GET …/apps/<id>/setup` failed. Seen on 2026-09-17 for an app created **without a package name** (`400 INVALID_ARGUMENT`), and briefly (`403`) for apps a few seconds old | an app with no package stays broken: delete it and create it again with a package. A new app that shows it for a few seconds is fine — the tool already waits for this |
| `… was created and set up, but its dashboard data (GET apps/<id>/setup) still returned HTTP 403` (exit 3) | the new app was still not ready after `PLAY_READY_TIMEOUT` | open the printed dashboard link after a minute; raise `PLAY_READY_TIMEOUT` if this happens often |
| `… returned HTTP 400: {"1":3,"2":"Request contains an invalid argument."}` on the dashboard check (exit 3) | the app record is invalid | delete the app and create it again with correct values |
| `app <id> was created, but Play App Signing enrolment did not complete` (exit 3) | signing call failed after retries | finish it on the app's App signing page in the console, or delete the app |
| `app <id> WAS created, but the follow-up steps did not finish within …` (exit 3) | the time budget ran out after the create succeeded | check the app via its dashboard; the message lists which steps finished |
| `the create call was interrupted (… Inspected target navigated or closed)` (exit 1) | the tool's tab was closed or navigated mid-request | check the console app list before re-running |
| `the create call did not return within …s` (exit 1) | no response and no app id recorded | check the console app list before re-running |
| `createAppV2 failed (HTTP 429 …)` (exit 1) | Google's per-account create limit | the guard now records this and blocks for 7 days (exit 4) — see §6 |
| `skipping create — createAppV2 returned HTTP 429 on …` (exit 4) | 7-day lockout rule, nothing was sent | wait until the printed time, or `--force` (§6) |
| `session login required` (exit 2) | the attached Chrome is not signed in (login page, or no `SAPISID` cookie) | sign in at `play.google.com/console` in that Chrome (§3) |
| `the Play Console tab did not finish loading` (exit 1) | the console page did not load within 30 s | check the network / that `play.google.com` opens in that Chrome, then re-run — nothing was sent |
| `no Chrome with remote debugging found` (exit 2) | nothing is listening on `PLAY_CDP_PORT` and no `DevToolsActivePort` file was found | do §3 |
| Chrome asks "Allow remote debugging?" on every run | the relay (the process that keeps the one approved connection) is not staying up | read `secrets/cdp_relay.log`. After a Chrome restart or `python -m playconsole.cdp_relay --stop`, one new Allow is normal. On Windows, versions before the fix below lost the relay on every run: update (§7) |
| `error: the Chrome relay could not connect: … add_signal_handler … NotImplementedError` (Windows, exit 2) | the relay registered POSIX signal handlers, which asyncio does not have on Windows, and died right after Allow; it was also started inside the run's console, so Ctrl+C or closing that terminal ended it | fixed in `playconsole/cdp_relay.py` / `cdp.py`: handlers only where asyncio has them, and on Windows the relay starts detached (own process group, no console). Update (§7), run again, click Allow once |
| `no app name` (exit 2) | no argument and `PLAY_APP_NAME` empty | pass the name or set it |
