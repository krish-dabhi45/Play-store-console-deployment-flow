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

"No visible window" (**headless**) is achievable and is the default. "No browser
engine at all" is not — the engine is what mints the token.

We use **nodriver** (real Chrome over CDP, no `navigator.webdriver` fingerprint)
attached to an already-signed-in Chrome — your own live browser, or a dedicated
profile — and drive the create with **trusted** input events (`Input.dispatch*`,
not synthetic `el.click()`). Stealthier against BotGuard than a vanilla automated
browser, and the same "trusted profile" pattern the ASC pipeline uses for Apple.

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

### Recommended: attach to a debug-port Chrome (CDP)

Set `PLAY_CDP_PORT=9222`. On each run the script attaches to whatever Chrome is
on that port and drives the create in it. Two ways to have a Chrome there:

**A. Your own live Chrome** — if you enabled remote debugging on it
(`chrome://inspect/#remote-debugging`, Chrome 144+, or you launched it on a
non-default profile with `--remote-debugging-port=9222`), the script uses your
real, already-signed-in session. No extra login, real fingerprint. The toggle
serves only a browser WebSocket (no `/json/*` endpoints), so the script reads
that WebSocket address from Chrome's `DevToolsActivePort` file and attaches to
it directly.

**B. A dedicated Chrome** — if nothing is on the port, the script
**auto-launches one** (cross-platform; finds Chrome on Win/Mac, or set
`CHROME_BINARY`) on `PLAY_CHROME_PROFILE_DIR`. You sign in to it once by hand;
the session persists for months.

```bash
python -m playconsole "My New App"     # attaches to :9222, or auto-launches then attaches
```

If the attached Chrome isn't signed in, the run stops with `session login
required` — sign in once in that window and re-run. (No login automation.)

### Or: headless launch mode (for a pipeline)

Leave `PLAY_CDP_PORT` unset — nodriver then launches its own Chrome on
`PLAY_CHROME_PROFILE_DIR`. That profile must be signed in first, which you do
with the **same** launcher pointed at that dir, then close it (one Chrome per
profile dir at a time):

```bash
python -m playconsole.launch_chrome --profile secrets/chrome_profile  # sign in, then close it
python -m playconsole "My New App"        # PLAY_CDP_PORT unset → headless, reuses the profile
```

If the profile isn't signed in, the run stops with `session login required`.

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

- **Unit** — app-id parsing, config precedence/validation, `_port_open`, the
  auto-launch guard. No browser, no network.
- **E2E smoke** — spins up its own throwaway headless Chrome and a local mock
  form the same shape as the create page, then runs the **real** helpers
  (find-field, trusted clicks, checkbox toggling, app-id parse, screenshot). No
  Google, no login, no real app. Prints `VERIFIED …` or fails with the reason.

**Tested:** unit + E2E executed on macOS; the Windows code paths (Chrome
discovery, detached launch) are audited but not executed here — run
`python tests\verify_smoke.py` on Windows for execution proof there. The live
Google-form selectors are confirmed by your first real run (fails loud if one
differs).

## Security

The dedicated Chrome profile holds a live Google login — treat `secrets/` as
credentials (git-ignored here). This automates **your own** developer account
through the real console UI; it does not forge or bypass attestation.
