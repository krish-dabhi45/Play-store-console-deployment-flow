# Guide — create a Play Console app shell from the script

The command, once set up, is just:

```bash
python -m playconsole
```

By **default** this calls Google's `createAppV2` (+ two follow-up setup calls)
directly from inside your signed-in Chrome — **no form is filled in**. See
[README.md](README.md) for why that's safe (cookies never leave the browser) and
exactly which network calls it makes.

Below is the full path to that, on **Windows and macOS**, plus how to test it
before you trust it with a real app.

---

## 1. Install (once)

```bash
pip install -r requirements.txt
```

Requires Python 3.10+ and Google Chrome installed.

## 2. Configure (once) — copy `.env.example` to `.env` and fill it in

```ini
PLAY_DEVELOPER_ID=8647477073925347484     # the number in your console URL:
                                          # play.google.com/console/u/0/developers/<THIS>/app-list
PLAY_APP_NAME=My New App                  # the app to create
```

`PLAY_CDP_PORT` defaults to `9222` and does not need to be set unless you use a
different port. `PLAY_APP_GAME` / `PLAY_APP_FREE` only matter for `--form` (see
step 4) — the default direct path supports **App + Free only** (explained below).

With those set, no arguments and no env-var prefixes are ever needed on the
command line.

## 3. Sign in to Chrome (once, by hand)

The script never types your password — you log in yourself, once. Pick ONE:

**Option A — a dedicated Chrome the script manages (simplest, Win + Mac):**

```bash
python -m playconsole.launch_chrome        # opens Chrome on port 9222, a dedicated profile
```
Sign in to `play.google.com/console` in that window. Leave it open (or close it —
the login persists in the profile for months). Done.

**Option B — your own everyday Chrome:** enable
`chrome://inspect/#remote-debugging` (Chrome 144+), OR start Chrome yourself with
a **non-default** profile:

- **macOS:**
  ```bash
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
    --remote-debugging-port=9222 --user-data-dir="$HOME/ChromeDebug"
  ```
- **Windows:**
  ```bat
  "C:\Program Files\Google\Chrome\Application\chrome.exe" ^
    --remote-debugging-port=9222 --user-data-dir="C:\ChromeDebug"
  ```
Sign in to the Play Console in it.

> Chrome 136+ ignores `--remote-debugging-port` on your **default** profile, so a
> non-default `--user-data-dir` (Option A does this for you) is required.

**The first time you run the tool against that Chrome, it will show "Allow remote
debugging?"** — click **Allow**. A small background relay
(`playconsole.cdp_relay`, started automatically) then holds that one approved
connection, so every run after that reuses it — Chrome does **not** ask again
until the relay stops (Chrome restart, machine reboot, or you running
`python -m playconsole.cdp_relay --stop`).

## 4. Run it — every time

```bash
python -m playconsole
```

What actually happens: it attaches to Chrome (via the relay), opens/reuses a
`play.google.com/console` tab, and from inside that tab runs three calls —
`createAppV2` → `appSigning:autoEnrollNewApp` → `appIntegrityProtectionConfig`
(PATCH). All three must succeed for the app to be fully set up; see
[README.md](README.md#maintenance) for exactly what each does.

Exit codes are precise, so the terminal never disagrees with the console:

| Exit | Meaning | stdout | What to do |
|---|---|---|---|
| `0` | app created **and** fully set up | the app id | nothing |
| `2` | that Chrome isn't signed in (`session login required`) | — | sign in (step 3), re-run |
| `3` | app **was created**, but Play App Signing or Play Integrity didn't finish (e.g. a rate limit that outlasted retries) | the app id | the app exists — finish that one step in the console (Release → Setup), or delete it and re-run. **Do NOT plain re-run** — that makes a second app |
| `1` | create failed, **no app** was created (bad package, server-side quota, etc.) | — | fix the reason printed and re-run |
| `4` | **refused locally** by the cooldown guard — a recent 429 or a just-made create means the per-account quota is likely still throttled; **no attempt was made, no app created** | — | wait the printed time (it names the clear-at clock), then re-run; or `--force` to skip the guard if you know the quota reset |

Two things this fixes about the confusing "app is in the console but the terminal
errored" case:

- The two follow-up calls (signing, integrity) are **idempotent**, so they are now
  **retried** on transient `429`/`5xx` before giving up — most rate-limit blips no
  longer surface as errors at all.
- If a follow-up still fails, that's **exit 3, not exit 1**, and the app id is still
  printed to stdout — because the app genuinely exists. `createAppV2` itself is
  never retried (it isn't idempotent), so it can't silently make duplicates.

- If the create call times out (default 60s, `PLAY_CREATE_TIMEOUT`), it does
  **not** retry automatically and tells you the app may already exist — check the
  console before re-running.

### Current limits — read before you rely on this

- **App + Free only.** The direct path's request body was reverse-engineered from
  one real capture (App + Free + all declarations ticked); Game/Paid field values
  were never captured, so `--game` / `--paid` are **refused** outright rather than
  guessed at. Use `--form` (below) for those today.
- **Package name is optional** and, like the real form, does **not** bind the
  final package — Play binds it on the first bundle upload.

### Overrides (optional, without editing `.env`)

```bash
python -m playconsole "My App" --package com.me.app --language en-GB
```

### Fallback: the old form-filling flow

```bash
python -m playconsole "My Game" --game --paid --language en-GB --form
```

`--form` drives the actual Play Console web form with nodriver (clicks, typing,
trusted input events) instead of calling the API directly. Slower, and brittle to
Play Console DOM changes, but it supports Game/Paid since it just clicks whatever
the form offers.

### From Python

```python
import asyncio
from playconsole import load_config
from playconsole.create_direct import create_app_direct

cfg = load_config()
app_id = asyncio.run(create_app_direct(cfg, app_name="My New App",
                                       package="com.me.app"))
print(app_id)
```

---

## After it returns — the handoff

`create_app_direct` returns the console **numeric app id**. Creating the shell
does **not** set the final package name; on Play the `packageName` binds when the
**first bundle is uploaded**. So your existing `androidpublisher`
(service-account) automation takes over from here: upload the first AAB, which
binds the package, then every `edits.*` call works.

---

## Testing it

There are three levels. Do them **in this order** — each is cheaper than the
next, and the first two catch most problems without touching your real account.

### Level 1 — unit tests (no browser, no network, seconds)

```bash
python tests/test_create_app.py
```

(or `python -m pytest tests/test_create_app.py` if you have pytest installed).
Checks config parsing/validation, the exact `createAppV2` request body shape
against the real capture, that Game/Paid are refused, CDP discovery logic, and
that a failure at any of the three create steps (create / signing / integrity)
raises the right error with the right app id in the message. Expect:
```
ok  test_app_id_from_url
...
all checks passed
```
If this doesn't pass cleanly, nothing below will work either — fix this first.

### Level 2 — form-flow smoke test (throwaway headless Chrome, no Google, no login)

```bash
python tests/verify_smoke.py
```

Spins up its own headless Chrome against a local mock page shaped like the real
create form, and exercises the actual find-field / trusted-click / checkbox
helpers used by `--form`. Prints `VERIFIED …` on success. This does **not**
exercise the default direct-create path (there's no way to mock Google's real
API safely) — that's what level 3 is for.

### Level 3 — a real, disposable app (the only real test of the direct path)

There is no way to fully verify `createAppV2` + Play App Signing + Play Integrity
without actually calling Google, because the endpoints, auth, and response shapes
are Google's, not something you can mock meaningfully. So the real test is:

```bash
python -m playconsole "zz-test-delete-me $(date +%s)" --package com.zztest.deleteme
```

Naming it `zz-test-*` makes it easy to find and clean up later. What to check:

1. **Command output** — it should print one numeric id and exit 0. If it prints
   an `error:` line instead, read it — errors from this path name the exact
   failing step (`createAppV2`, Play App Signing enrolment, or Play Integrity
   config) and the created app id if one exists.
2. **In the Play Console UI** (`play.google.com/console`), open the new app by
   that id and confirm:
   - the app name matches what you passed;
   - **Release → Setup → App signing** shows a key (proves the signing step ran);
   - **Release → Setup → App integrity** shows Play Integrity enabled (proves the
     integrity step ran).
3. **Delete it afterwards.** A never-published app can be deleted from the
   console: open it → **Test and release → App content**... actually simplest is
   the app's **⋮ menu on the app list → Delete app** (Google may ask you to
   confirm the app has never had a release, which a fresh test app hasn't). There
   is currently no `--delete` flag in this tool — deletion is a manual console
   step.

Run level 3 **once** per change you make to `create_direct.py`'s request bodies —
not routinely, since it creates a real (if disposable) record in your developer
account every time.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `session login required` (exit 2) | that Chrome isn't signed in | do step 3, re-run |
| Chrome shows "Allow remote debugging?" every run | the relay isn't staying up between runs | check `secrets/cdp_relay.log`; a Chrome restart or reboot always forces one fresh Allow |
| the create call times out | slow network, or Google is slow | do **not** blindly re-run — check the console for a partial app first; raise `PLAY_CREATE_TIMEOUT` if this happens often |
| `warning: app <id> was created, but ... did not complete` (exit 3) | createAppV2 succeeded but signing/integrity failed even after retries (usually a sustained rate limit) | the app exists (id is on stdout) — finish that step in the console (Release → Setup), or delete the app and re-run. Never plain re-run, that duplicates |
| `HTTP 429 Resource has been exhausted` (code 8, RESOURCE_EXHAUSTED) | Google is rate-limiting app creation **per account, server-side** — the same limit the console web UI hits, so the console being blocked too is expected and does **not** mean anything broke. It restores on its own (minutes to a few hours; up to ~24h if hit hard) | wait; **don't** keep re-running (each attempt refreshes the window). The tool now records this and self-blocks with exit 4 until the cooldown passes — check the console's app list to confirm your existing apps are all still there and there's no policy banner |
| `skipping create — … cooldown` (exit 4) | the **local guard** stopped a run because a recent 429 / recent create means the account is probably still throttled — nothing was attempted | wait the printed time, then re-run; tune with `PLAY_QUOTA_COOLDOWN` / `PLAY_CREATE_MIN_INTERVAL`, or `--force` to skip once |
| `only App + Free is supported` | you passed `--game` or `--paid` on the default (direct) path | use `--form` instead, or re-capture a Game/Paid create (see README "Maintenance") to extend the direct path |
| `no Chrome with remote debugging found` | nothing is exposing CDP | enable `chrome://inspect/#remote-debugging`, or run `python -m playconsole.launch_chrome` |
| `Chrome not found` | non-standard install | set `CHROME_BINARY` to the full chrome path |
| (only with `--form`) a step times out / element not found | the live form's DOM changed | attach a **visible** Chrome (`PLAY_HEADLESS=0`), read the screenshot in `screenshots/`, update `_APP_NAME_SELECTORS` / label text in `playconsole/create_app.py` |
| `no app name` (exit 2) | `PLAY_APP_NAME` unset and no CLI arg | set it in `.env` or pass it as an argument |
