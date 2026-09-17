# Play Store Console deployment flow

Creates a **new app shell** in the Google Play Console from a script — the one
step the public `androidpublisher` REST API cannot do. Everything after the shell
exists (bundle upload, listing, data safety, rollout) stays on your existing
service-account REST automation. This repo owns only the create step.

## Why this needs a browser (the non-vague version)

Play Console gates app creation behind **`leafblower`** — Google's browser
attestation (BotGuard family). Confirmed from a live create-app network capture:
the flow does `GET /leafblower?action=INITIAL_ACTION` → runs a ~98 KB obfuscated
JS program → `POST /leafblower` with a ~2 KB opaque token
(`{"1":1,"2":">EJchl_NJAAb…",…}`). Only then does the create succeed.

That token is **the output of running Google's obfuscated JS in a real browser
engine** against a single-use, seconds-lived server nonce. It is **not a hash**
and cannot be produced by an HTTP client — your cookies + `SAPISIDHASH`
authenticate *who you are*; the token attests *that a real browser made the
request*. Two different gates. So:

| Approach | Works? | Why |
|---|---|---|
| `requests`/`httpx` + cookies + SAPISIDHASH | ❌ | no attestation token; `leafblower` rejects it |
| compute the token with `hashlib`/crypto | ❌ | it is program output over a re-obfuscated VM, not a hash |
| replay a token captured from a browser | ❌ | single-use, seconds-lived, nonce-bound |
| **run a real Chrome engine and let the page mint it** | ✅ | this repo |

"No browser engine at all" is not possible — the engine is what mints the token.
So this tool is **attach-only**: it never opens a browser. It attaches over CDP to
a Chrome **you** already started with a debug port and drives the create there.

We use **nodriver** (real Chrome over CDP, no `navigator.webdriver` fingerprint)
against your already-signed-in Chrome and drive the create with **trusted** input
events (`Input.dispatch*`, not synthetic `el.click()`). Stealthier against
BotGuard than a vanilla automated browser.

## "Can't I just log in to Chrome and get everything via CDP?"

Two different things hide in that question:

- **Attach to your logged-in Chrome via CDP and let *that browser* create the
  app** → **yes.** This is the recommended mode below. nodriver attaches to a
  running Chrome (`host`+`port`) instead of spawning, and the real browser mints
  the `leafblower` token because it *is* the real browser.
- **Pull cookies/session out via CDP, then hit the server from Python** →
  **no.** CDP dumps every cookie, but the wall is *attestation, not
  credentials*. A perfect session still has no leafblower token; only a browser
  *executing the create* produces one.

So CDP helps only when the browser performs the create. It does not unlock a
headless-HTTP path.

**No login automation.** The browser you point at must already be signed in to
the Play Console. If it is not, the script stops with `session login required` —
it never types your password or drives a 2FA flow. You sign in once, by hand, in
a real browser; the script only drives the create.

## Setup (Windows + macOS)

```bash
pip install -r requirements.txt
cp .env.example .env          # set PLAY_DEVELOPER_ID (the number in your console URL)
```

### The flow (attach-only — the tool never opens a window)

1. **You start Chrome once with a debug port**, sign in to the Play Console, and
   leave it open. `--user-data-dir` must be a **non-default** dir (Chrome 136+
   ignores the debug flag on the default profile):

   ```bash
   # macOS
   "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
     --remote-debugging-port=9222 --user-data-dir="$HOME/pc-chrome"
   # Windows
   "C:\Program Files\Google\Chrome\Application\chrome.exe" \
     --remote-debugging-port=9222 --user-data-dir="%USERPROFILE%\pc-chrome"
   ```

   **The `chrome://inspect/#remote-debugging` toggle does NOT work** — Chrome
   gates that endpoint behind a manual "Allow debugging" approval automation
   can't click. Use the flag.

2. **Run the script.** It looks for a CDP debug port — `PLAY_CDP_PORT` first,
   then auto-discovered from Chrome's `DevToolsActivePort` file — and validates
   it (`/json/version`) so a stale port or the toggle endpoint is skipped.
   - **Port found** → attaches, opens a new tab, drives the create, prints the
     app id, closes only its tab. Your browser is otherwise never touched.
   - **No port found** → stops with `No Chrome debugging port found` plus the
     exact start command above. **It does not open a window.**
   - **Port found but Chrome not signed in** → stops with `session login
     required`. Sign in once in that window and re-run.

```bash
python -m playconsole
```

## Use

With `.env` filled (`PLAY_DEVELOPER_ID`, `PLAY_CDP_PORT`, `PLAY_APP_NAME`), the
whole command is just:

```bash
python -m playconsole
```

Any value can still be overridden on the command line:

```bash
python -m playconsole "My Game" --game --paid --language en-GB
```

Prints the **numeric app id** to stdout on success (exit 0). On a missing session
it exits **2** with `session login required`; on any other failure it exits **1**,
prints the reason, and writes a screenshot to `screenshots/`.

From Python:

```python
import nodriver as uc
from playconsole import load_config, create_app

cfg = load_config()
app_id = uc.loop().run_until_complete(create_app(cfg, app_name="My New App"))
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

The create form is an Angular/Material app with no stable element ids. The flow
is driven by visible **label/button text** wherever possible; the app-name field
uses an ordered `_APP_NAME_SELECTORS` list (specific `aria-label`/`formcontrolname`
before the bare `input[type=text]`, which also matches the console's top-bar
search box), **polled** until it renders. Both are at the top of
[`create_app.py`](playconsole/create_app.py). If Google changes the form, a step
fails **loudly** with a screenshot in `screenshots/` — attach to a **visible**
Chrome (so you can watch), inspect the element, and update that one place.

## Tests

```bash
python -m pytest tests/test_create_app.py     # unit: pure logic, no browser
python tests/verify_smoke.py                  # E2E: real Chrome vs a mock form
```

- **Unit** — app-id parsing, config precedence/validation, `_port_open`,
  `DevToolsActivePort` discovery. No browser, no network.
- **E2E smoke** — spins up its own throwaway headless Chrome and a local mock
  form the same shape as the create page, then runs the **real** helpers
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
