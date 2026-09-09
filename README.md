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
attached to a dedicated, already-signed-in profile — stealthier against BotGuard
than a vanilla automated browser, and the same "trusted profile" pattern the ASC
pipeline uses for Apple.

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

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env          # set PLAY_DEVELOPER_ID (the number in your console URL)
```

### Default (simplest): let the script own the browser

Leave `PLAY_CDP_PORT` unset. Just run it:

```bash
python3 -m playconsole "My New App"
```

- **First run / expired session:** a visible window opens, you sign in to
  play.google.com/console, and the script continues automatically and creates the
  app. This is the "recapture" path — first login and expiry recovery are the
  same code.
- **Every run after that:** the session is saved in the profile, so it runs
  **headless** (no window) and just prints the app id. Login persists for months.

You do **not** need `launch-chrome.sh` for this.

### Optional: attach to a warm Chrome you keep running (CDP)

Only if you want one always-on browser to attach to. Chrome 136+ refuses remote
debugging on the **default** profile, so the helper uses a dedicated one. It
**blocks the terminal** — run it in its own tab:

```bash
# terminal 1 (leave running):
./launch-chrome.sh                    # port 9222, dedicated profile; sign in once
# terminal 2:
PLAY_CDP_PORT=9222 python3 -m playconsole "My New App"
```

In attach mode a new tab opens in that Chrome, does the create, and closes —
the browser itself is never closed.

## Use

```bash
python3 -m playconsole "My New App"                    # free app, en-US
python3 -m playconsole "My Game" --game --paid --language en-GB
```

Prints the **numeric app id** to stdout on success (exit 0). On failure it exits
1, prints the reason, and writes a screenshot to `screenshots/`.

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
is driven by visible **label/button text** wherever possible; the one CSS
selector (`input[type=text]` for the app-name field) is isolated at the top of
[`create_app.py`](playconsole/create_app.py). If Google changes the form, a step
fails **loudly** with a screenshot — re-run with `PLAY_HEADLESS=0`, inspect, and
update that one place.

## Tests

```bash
python -m pytest            # or: python tests/test_create_app.py
```

Covers the pure logic (app-id parsing, config precedence, validation) with no
browser or network.

## Security

The dedicated Chrome profile holds a live Google login — treat `secrets/` as
credentials (git-ignored here). This automates **your own** developer account
through the real console UI; it does not forge or bypass attestation.
