# Play Store Console deployment flow

Creates a **new app shell** in the Google Play Console from a script the one
step the public `androidpublisher` REST API cannot do. Everything after the shell
exists (bundle upload, listing, data safety, rollout) stays on your existing
service-account REST automation. This repo owns only the create step.

## Why this needs a browser (the non-vague version)

Creating an app is a first-party Play Console call, not a public REST endpoint:

```
POST playconsoleapps-pa.clients6.google.com/v1/developers/<devId>:createAppV2
```

authenticated by your Google login **cookies** plus a `SAPISIDHASH` header —
`sha1("<ms timestamp> <SAPISID cookie> https://play.google.com")`, confirmed
against a real capture. The auth headers ride inside the URL's `$httpHeaders`
parameter; the cookies ride as normal request cookies.

A real create-app capture (`secrets/captures/`) also shows two `leafblower` calls
(`GET …?action=INITIAL_ACTION` → a ~98 KB obfuscated JS program → `POST` with a
~2 KB token) — **but those run on page load, and `createAppV2` carries no such
token.** So the create call is gated by *credentials*, not by browser attestation.

We still run the create **inside your Chrome** rather than from Python the tool
attaches over CDP and issues the `fetch()` from an open `play.google.com/console`
tab. That way:

- your session **never leaves the browser** no cookie is copied into Python;
- Chrome attaches the exact first-party cookies, `Origin` and browser headers the
  real UI sends, so nothing is subtly wrong;
- the `SAPISIDHASH` is computed in-page from the live cookie.

**No login automation.** The browser you point at must already be signed in to
the Play Console. If it is not, the script stops with `session login required` —
it never types your password or drives a 2FA flow. You sign in once, by hand, in
a real browser; the script only drives the create.

## Setup (Windows + macOS)

```bash
pip install -r requirements.txt
cp .env.example .env          # set PLAY_DEVELOPER_ID (the number in your console URL)
```

### How it creates the app (default: direct API call)

By default `playconsole` does **not** fill in the create form. It attaches to
your signed-in Chrome and, from an open `play.google.com/console` tab, issues the
same request the form would:

```
POST playconsoleapps-pa.clients6.google.com/v1/developers/<devId>:createAppV2
```

authenticated by the browser's own cookies + `SAPISIDHASH`
(`sha1("<ms> <SAPISID cookie> https://play.google.com")`, verified against a real
capture). The fetch runs *inside* the tab, so Chrome attaches the exact cookies
and headers — **nothing is copied out of the browser**, and no attestation token
is involved (leafblower runs on page load, not on the create call).

Supported today: **App + Free** with all declarations ticked — the exact field
set captured from a real create. `--game` / `--paid` are **refused**, not guessed,
because those field values were not captured. Re-capture one
(`python -m playconsole.capture`) to add them.

### Getting a Chrome the tool can attach to

Enable remote debugging on your everyday Chrome
(`chrome://inspect/#remote-debugging`, Chrome 144+), **or** run the dedicated
launcher and sign in once:

```bash
python -m playconsole.launch_chrome        # opens Chrome on :9222, dedicated profile
```

Chrome asks **"Allow remote debugging?"** the first time click **Allow**. A
small local relay (`playconsole.cdp_relay`, started automatically) then holds that
one approved connection, so later runs reuse it and Chrome does **not** prompt
again until it restarts. Stop the relay with
`python -m playconsole.cdp_relay --stop`.

## Use

With `.env` filled (`PLAY_DEVELOPER_ID`, `PLAY_APP_NAME`), the whole command is:

```bash
python -m playconsole
```

Overrides on the command line:

```bash
python -m playconsole "My App" --package com.me.app --language en-GB
python -m playconsole "My App" --form          # use the old nodriver form flow instead
```

Prints the **numeric app id** to stdout on success (exit 0). On a missing session
it exits **2** with `session login required`; on any other failure it exits **1**
and prints the reason. If a recent `429`/create means the per-account quota is
likely still throttled, it refuses **before** touching Chrome and exits **4** with
the time to wait — nothing is attempted and no app is created. Skip that guard for
one run with `--force`:

```bash
python -m playconsole "My App" --force     # only if you know the quota has reset
```

**About that quota:** `createAppV2` is rate-limited **per Google account on
Google's servers** (`HTTP 429`, `RESOURCE_EXHAUSTED`) the identical limit the
Play Console *web UI* enforces, so if the console also refuses to create an app,
that is the same account-level throttle, not a broken tool or account. It restores
on its own (minutes to a few hours). No client can raise it; the guard only keeps
you from wasting attempts, since each attempt refreshes Google's window. Tune it
with `PLAY_QUOTA_COOLDOWN`, `PLAY_QUOTA_COOLDOWN_MAX`, `PLAY_CREATE_MIN_INTERVAL`.

From Python:

```python
import asyncio
from playconsole import load_config
from playconsole.create_direct import create_app_direct

cfg = load_config()
app_id = asyncio.run(create_app_direct(cfg, app_name="My New App",
                                       package="com.me.app"))
```

## Handoff — where your REST automation takes over

`create_app` returns the console **numeric app id**. Note one Play-specific fact,
stated plainly: **creating the shell does NOT set the package name.** On Play the
`packageName` binds to the app when the **first bundle is uploaded**. So the
sequence is:

1. `create_app(...)` → app record exists (this repo).
2. Your androidpublisher automation uploads the first AAB → the `packageName`
   binds, and every `edits.*` call works from then on.

`PLAY_SERVICE_ACCOUNT_JSON` is here for that side to read; the create step never
touches it.

## Maintenance

Creating an app is **three** first-party calls (all captured from a real create),
in order, on `playconsoleapps-pa.clients6.google.com/v1/developers/<devId>`:

1. `:createAppV2` (POST) the app record. Body, for App + Free + all declarations:
   ```json
   {"1":{"1":"<devId>"},"2":"<name>","3":"<lang>",
    "4":1,"5":false,"6":true,"7":true,"9":{"1":true},"11":"<package>"}
   ```
   Response: `{"1":{"1":{"1":"<devId>"},"2":{"1":"<newAppId>"}}}`.
2. `/apps/<id>/appSigning:autoEnrollNewApp` (POST) — enrols **Play App Signing**.
   Body echoes the create response: `{"1":{"1":{"1":"<devId>"},"2":{"1":"<id>"}}}`.
3. `/apps/<id>/appIntegrityProtectionConfig` (POST, body `{"3":{"1":true}}`) —
   enables **Play Integrity**. This one is a PATCH tunnelled over POST: it needs the
   query params `&$httpMethod=PATCH&updateMask.paths=license_check`, without which the
   server misroutes the body (`400 media_request_info.request_id`).

Skipping 2 or 3 leaves the app created but with those sections unconfigured, so the
tool runs all three and fails loudly (naming the created id) if any step errors.

If Google changes any of this, re-capture with `python -m playconsole.capture`: it
records the real create traffic from your own Chrome (cookies/auth redacted) to
`secrets/captures/`, and you update the JS in
[`create_direct.py`](playconsole/create_direct.py). That capture is also how you'd
add Game/Paid or new declaration fields.

The old form flow (`--form`) still lives in
[`create_app.py`](playconsole/create_app.py) with its label/selector map, as a
fallback if the direct call ever stops working.

## Tests

```bash
python -m pytest tests/test_create_app.py     # unit: pure logic, no browser
python tests/verify_smoke.py                  # E2E: real Chrome vs a mock form
```

- **Unit** — app-id parsing, config precedence/validation, `createAppV2` body
  shape, the Game/Paid refusal, CDP `/json/version` probing and
  `DevToolsActivePort` discovery. No browser, no network.
- **E2E smoke** — spins up its own throwaway headless Chrome and a local mock
  form the same shape as the create page, then runs the **real** form helpers
  (find-field, trusted clicks, checkbox toggling, app-id parse, screenshot). No
  Google, no login, no real app. Prints `VERIFIED …` or fails with the reason.

**Tested:** unit + E2E executed on macOS; the Windows code path (the default
Chrome `DevToolsActivePort` location) is audited but not executed here — run
`python tests\verify_smoke.py` on Windows for execution proof there. The live
Google-form selectors are confirmed by your first real run (fails loud if one
differs).

## Security

The dedicated Chrome profile holds a live Google login — treat `secrets/` as
credentials (git-ignored here). This automates **your own** developer account
through the real console UI; it does not forge or bypass attestation.

## Deploy pipeline (`deploy/`) — see PRD.md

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

Self-contained: `pip install -r requirements.txt` is all it needs — no other repo
on the path. The NVIDIA NIM client lives in [`deploy/llm.py`](deploy/llm.py) and the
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
