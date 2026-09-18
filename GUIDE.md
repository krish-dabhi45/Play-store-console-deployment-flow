# Guide — create a new Play Console app from the script

Once set up, one command creates a new app:

```bash
python -m playconsole "My App" --package com.mycompany.myapp
```

It prints the new app's numeric id and exits `0` only after the app exists, is set
up, **and its console dashboard loads**. Everything below is how to get there on
macOS and Windows, what the command does on the wire, and what every error means.

Last verified live: **2026-09-17**, Play Console build `play_console_ui_20260916_2240`.

---

## 1. Install (once)

```bash
pip install -r requirements.txt
```

Needs Python 3.10+ and Google Chrome.

## 2. Configure (once)

```bash
cp .env.example .env
```

Set these in `.env`:

| Variable | Required | Example | What it is |
|---|---|---|---|
| `PLAY_DEVELOPER_ID` | **yes** | `7882276190389985202` | the number in your console URL: `play.google.com/console/u/0/developers/<THIS>/app-list` |
| `PLAY_APP_PACKAGE` | **yes** (or pass `--package`) | `com.mycompany.myapp` | the app's package name — see rules below |
| `PLAY_APP_NAME` | yes (or pass it as the argument) | `My App` | display name, max 30 characters (the console form's limit) |
| `PLAY_LANGUAGE` | no, default `en-US` | `en-GB` | default store language, sent as-is to Google |
| `PLAY_CDP_PORT` | no, default `9222` | `9222` | Chrome's remote-debugging port |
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
python -m playconsole "My App" --package com.mycompany.myapp
# or, with PLAY_APP_NAME and PLAY_APP_PACKAGE in .env:
python -m playconsole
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
| `1` | no app was created: bad/missing/too-long package or name, package not available (`package name is already in use …`), `--game`/`--paid` without `--form`, or `createAppV2` rejected (message shows the HTTP status and Google's error body) | — | fix the reason and re-run |
| `1` | the message says **"The app MAY have been created"** (interrupted or timed out before an id came back) | — | check the console app list for the name **before** re-running |
| `2` | setup problem: bad `.env` value, no app name, Chrome not signed in (`session login required`), or no reachable Chrome | — | fix what the message names (§2, §3) |
| `4` | refused by the local cooldown guard — **nothing was sent** | — | wait until the printed clock time, or add `--force` |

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

### 5.2 What still needs a build: store listing, bundle, release

Those go through the service-account `androidpublisher` API (`deploy/`). That
part could **not** be run on 2026-09-17: `secrets/play-service-account.json` does
not exist and no `.aab` is on this machine. Also, `deploy/`'s Data-safety CSV is a
placeholder that Google rejects (see `deploy/manufacture.py`), so keep using
`--no-data-collection` (or the console) for data safety.

Once `secrets/play-service-account.json` and an `.aab` exist: `python -m deploy
manufacture --input <play.json>` → `plan` → `deploy` (README, "Deploy pipeline").

### 5.3 Delete a never-published app

```bash
python -m playconsole --delete-app 4973645392773652346 --confirm-package com.zze2e.t1789650662
```

Reads the app first and refuses unless `--confirm-package` equals its package
(`POST /apps/<id>/deleteV2?$httpMethod=DELETE {"1": appRef}`). Verified live: the
wrong package is refused with the app's real name and package printed; the right
one deletes.

## 6. Rate limit and the cooldown guard

Google limits `createAppV2` **per account** (`HTTP 429`, `RESOURCE_EXHAUSTED`) — the
same limit the console's web form hits. Nothing client-side can raise it, and each
attempt while limited restarts Google's window. The tool therefore refuses locally
(exit `4`, nothing sent) when:

- the last successful create was less than `PLAY_CREATE_MIN_INTERVAL` (60 s) ago, or
- the last create got a 429: wait `PLAY_QUOTA_COOLDOWN` (900 s), doubling for each
  429 in a row, capped at `PLAY_QUOTA_COOLDOWN_MAX` (3600 s).

`--force` skips the guard for one run. Other people creating apps on the same
account in the console use the same Google limit but are **not** in this tool's
local log.

---

## `--form` — fill in the real form instead

```bash
python -m playconsole "My App" --package com.mycompany.myapp --form
python -m playconsole "My Game" --package com.mycompany.mygame --form --game --paid
```

Opens `…/create-new-app` in a new tab of your Chrome (through the same relay),
types the name and package into `input[aria-label="App name"]` /
`input[aria-label="App package name"]`, selects the radios labelled exactly
`App`/`Game` and `Free`/`Paid`, ticks both declarations (each click is repeated
until the control reports checked), then **reads the whole form back and refuses
to submit if anything differs** from what was requested, clicks the `<button>`
"Create app", and returns the id from the `/app/<id>/` URL the console opens. The
console itself then runs calls 0–3.

Same local checks and cooldown guard as the default path. Differences:
- `--language` is ignored — the form keeps its preselected default language
  (it was `en-GB` on this account).
- no dashboard readiness poll (call 4).
- Game / Paid work here because the form sends whatever is selected.

Verified 2026-09-17 against the live form with App + Free (all writes intercepted,
so no app was created): it sent calls 0–3 exactly as in the table above and
returned in 8 s. Game / Paid were not run live.

## Not supported

- **Game or Paid in the default path** (exit 1) — the Game value of `createAppV2`
  field 4 has not been captured. Use `--form`.
- **Declarations other than "none / no"**, IARC answers other than "all No", age
  bands under 13, the full Data-safety questionnaire (§5.1).
- **Starting Chrome** — see §3.
- **A Play account that is not Chrome's first signed-in Google account** — the
  tool always uses `/u/0/` and `X-Goog-AuthUser: 0`.

---

## From Python

```python
import asyncio
from playconsole import load_config
from playconsole.create_app import (
    create_app_direct, dashboard_url, PackageUnavailable, PlayConsoleError,
    SetupIncomplete)

cfg = load_config(".env")
try:
    app_id = asyncio.run(create_app_direct(
        cfg, app_name="My App", package="com.mycompany.myapp", language="en-US"))
    print("ready:", dashboard_url(cfg, app_id))
except SetupIncomplete as e:      # the app exists — never retry the create
    print("created but not ready:", e.app_id, e)
except PackageUnavailable as e:   # the console refused the package; nothing created
    print(e)
except PlayConsoleError as e:     # includes QuotaCooldown and SessionExpired
    print("not created (or unknown — read the message):", e)
```

`package` falls back to `cfg.package_name` (`PLAY_APP_PACKAGE`) when omitted.

---

## Testing

### Level 1 — unit tests (no browser, no network)

```bash
python -m pytest tests/test_create_app.py      # or: python tests/test_create_app.py
```

`tests/test_create_app.py` (29) + `tests/test_app_content.py` (14), all passing on
2026-09-17. test_app_content pins every content request body against the captured
ones, the enums, the validation, the IARC chain and the read-back decoder.
test_create_app covers: config parsing; the
`createAppV2` body; name/package validation and length limits (and that they run
before the cooldown guard or any Chrome connection, in both paths); Game/Paid
refusal; cooldown maths; every result case (not signed in → exit 2, package
availability 3/4/failed → nothing created, 1/2 → create; signing, integrity or
dashboard failure → exit 3 with the id); the in-page call order 0→1→2→3→4; the tab
wait surviving "Cannot find default execution context" and `about:blank`; the tab
being closed when opening fails. Tests that reach the Chrome connection replace it
with a stub, so no test sends anything to Google.

### Level 2 — `--form` smoke test (own headless Chrome, local page, no Google)

```bash
python tests/verify_smoke.py
```

Starts a throwaway headless Chrome with its own profile and a local page with the
live form's field map (plus a search box and a "Create app" heading as decoys).
Checks: name and package land in the right inputs, App/Free get selected, both
boxes get ticked, the pre-submit check refuses a form with "Game" selected, the
real button (not the heading) is clicked, and the app id is read from the URL.
Prints `VERIFIED: …`.

### Level 3 — real test app (the only full test of the default path)

This creates a real app, so run it only after changing `playconsole/create_app.py`
or `playconsole/app_content.py`, and delete the app afterwards (§5.3):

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
calls 0–3, `--form`, and the package refusal were verified on 2026-09-17. With a
fake id, call 4 answers `403`, so the default path ends with exit 3 — expected.

---

## Troubleshooting

| Message / symptom | Cause | Fix |
|---|---|---|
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
| `createAppV2 failed (HTTP 429 …)` (exit 1) | Google's per-account create limit | wait — see §6; the guard now blocks early runs with exit 4 |
| `skipping create — … cooldown` (exit 4) | local guard, nothing was sent | wait until the printed time, or `--force` |
| `session login required` (exit 2) | the attached Chrome is not signed in (login page, or no `SAPISID` cookie) | sign in at `play.google.com/console` in that Chrome (§3) |
| `the Play Console tab did not finish loading` (exit 1) | the console page did not load within 30 s | check the network / that `play.google.com` opens in that Chrome, then re-run — nothing was sent |
| `no Chrome with remote debugging found` (exit 2) | nothing is listening on `PLAY_CDP_PORT` and no `DevToolsActivePort` file was found | do §3 |
| Chrome asks "Allow remote debugging?" on every run | the relay is not staying up | read `secrets/cdp_relay.log`; after a Chrome restart one new Allow is normal |
| `only App + Free is supported` (exit 1) | `--game` / `--paid` or `PLAY_APP_GAME=1` / `PLAY_APP_FREE=0` without `--form` | add `--form` |
| `the form does not hold the requested values, so it was NOT submitted` (`--form`, exit 1) | a click did not register or hit another control | re-run; nothing was sent. If it repeats, the form changed — update the field map above `create_app_form()` in `playconsole/create_app.py` |
| `no enabled 'Create app' button on the form` / `form field not found: …` (`--form`, exit 1) | the form changed, or a field is still invalid | read the screenshot path in the message |
| `no app name` (exit 2) | no argument and `PLAY_APP_NAME` empty | pass the name or set it |
