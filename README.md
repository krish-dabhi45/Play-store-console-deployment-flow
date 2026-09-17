# Play Store Console deployment flow

Creates a **new app shell** in the Google Play Console from a script — the one
step the public `androidpublisher` REST API cannot do. Everything after the shell
exists (bundle upload, listing, data safety, rollout) stays on your existing
service-account REST automation. This repo owns only the create step.

## Why a browser (the non-vague version)

Creating an app is gated by **`leafblower`**, Google's browser attestation
(BotGuard family): the "Create app" submit only succeeds when it carries a token
that is the *output* of running Google's obfuscated JS in a real browser engine
against a single-use, seconds-lived nonce. It is not a hash and cannot be minted
by an HTTP client, no matter how correct your cookies are. So the create must
happen **inside a real Chrome** — the tool drives the actual create form and lets
the browser mint the token by submitting it, exactly as a human does.

There is exactly **one** create path, by design: drive the real form. Google's
own backend then provisions the whole app (record + Play App Signing + Play
Integrity) as part of that single submit — so an app is either **fully created**
or **not created at all**. There is no half-created state to clean up.

**No login automation.** The Chrome you point at must already be signed in to the
Play Console. If it isn't, the tool stops with `session login required` — it never
types your password or drives 2FA. You sign in once, by hand; the tool only drives
the create.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env          # set PLAY_DEVELOPER_ID (the number in your console URL)
```

Requires Python 3.10+ and Google Chrome.

### Getting a Chrome the tool can attach to

Enable remote debugging on your everyday Chrome
(`chrome://inspect/#remote-debugging`, Chrome 144+), **or** run the dedicated
launcher and sign in once:

```bash
python -m playconsole.launch_chrome        # opens Chrome on :9222, a dedicated profile
```

Chrome asks **"Allow remote debugging?"** the first time — click **Allow**. A
small local relay (`playconsole.cdp_relay`, started automatically) then holds that
one approved connection, so later runs reuse it and Chrome does **not** prompt
again until it restarts. Stop the relay with `python -m playconsole.cdp_relay --stop`.

## Use

With `.env` filled (`PLAY_DEVELOPER_ID`, optionally `PLAY_APP_NAME`), the whole
command is:

```bash
python -m playconsole "sample test app"
```

It attaches to your signed-in Chrome, opens the Create-app form, and drives the
real UI steps: types the name, picks **App** (or `--game`), picks **Free** (or
`--paid`), ticks **both** declaration checkboxes, clicks **Create app**, and prints
the new **numeric app id** on success (exit 0).

```bash
python -m playconsole "sample game" --game          # a game instead of an app
python -m playconsole "sample paid app" --paid      # a paid app instead of free
```

Exit codes: **0** success (+ app id on stdout) · **2** missing session / bad config
(e.g. `PLAY_DEVELOPER_ID` unset) · **1** any other failure (the reason is printed,
plus a screenshot in `screenshots/` if a form step failed).

There is no package-name flag: **Play binds the package name at first bundle
upload, not at create** (see Handoff). The create form has no package field.

From Python:

```python
import nodriver as uc
from playconsole import load_config, create_app

cfg = load_config()
app_id = uc.loop().run_until_complete(create_app(cfg, app_name="sample test app"))
```

## Handoff — where your REST automation takes over

`create_app` returns the console **numeric app id**. Creating the shell does
**not** set the package name; on Play the `packageName` binds when the **first
bundle is uploaded**. So the sequence is:

1. `create_app(...)` → app record exists (this repo).
2. Your androidpublisher automation uploads the first AAB → the `packageName`
   binds, and every `edits.*` call works from then on.

`PLAY_SERVICE_ACCOUNT_JSON` is here for that side to read; the create step never
touches it.

## Maintenance

The create form is an Angular/Material app with no stable element ids, so the flow
is driven by visible **label/button text** wherever possible; the app-name field
uses an ordered `_APP_NAME_SELECTORS` list, polled until it renders. Both are at the
top of [`create_app.py`](playconsole/create_app.py). If Google changes the form, a
step fails **loudly** with a screenshot in `screenshots/` — attach to a **visible**
Chrome, inspect the element, and update that one place.

## Tests

```bash
python -m pytest tests/test_create_app.py     # pure logic, no browser
python tests/verify_smoke.py                  # E2E: real Chrome vs a mock form
```

- **Unit** — app-id parsing, config precedence/validation (incl. the clean
  `ConfigError` for a missing `PLAY_DEVELOPER_ID`), CDP `/json/version` probing and
  `DevToolsActivePort` discovery. No browser, no network.
- **E2E smoke** — spins up a throwaway Chrome and a local mock form the same shape
  as the create page, then runs the **real** form helpers (find-field, trusted
  clicks, checkbox toggling, app-id parse, screenshot). No Google, no login, no real
  app. Prints `VERIFIED …` or fails with the reason.

The live Google-form selectors are confirmed by your first real run (it fails loud
with a screenshot if one differs).

## Security

The dedicated Chrome profile holds a live Google login — treat `secrets/` as
credentials (git-ignored here). This automates **your own** developer account
through the real console UI; it does not forge or bypass attestation.
