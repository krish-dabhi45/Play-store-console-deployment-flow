# Guide — create a Play Console app shell from the script

The command, once set up, is just:

```bash
python -m playconsole "sample test app"
```

There is **one** way it creates an app: it drives the real "Create app" form in
your signed-in Chrome — types the name, picks App/Game and Free/Paid, ticks both
declaration checkboxes, and clicks **Create app**. Google provisions the whole app
server-side as part of that one submit, so the app is either **fully created** or
**not created** — never half-made. See [README.md](README.md) for why a real
browser is required (attestation).

Below is the full path to that, on **Windows and macOS**.

---

## 1. Install (once)

```bash
pip install -r requirements.txt
```

Requires Python 3.10+ and Google Chrome installed.

## 2. Configure (once) — copy `.env.example` to `.env`

```ini
PLAY_DEVELOPER_ID=8647477073925347484     # the number in your console URL:
                                          # play.google.com/console/u/0/developers/<THIS>/app-list
PLAY_APP_NAME=sample test app             # optional; a CLI argument overrides it
```

`PLAY_DEVELOPER_ID` is the only required setting. If it's missing the tool stops
with a clear message (exit 2), not a stack trace.

## 3. Sign in to Chrome (once, by hand)

The script never types your password — you log in yourself, once.

**Simplest (Win + Mac):**

```bash
python -m playconsole.launch_chrome        # opens Chrome on port 9222, a dedicated profile
```
Sign in to `play.google.com/console` in that window and leave it open (the login
persists in the profile for months).

**Or your own everyday Chrome:** enable `chrome://inspect/#remote-debugging`
(Chrome 144+).

**The first run against that Chrome shows "Allow remote debugging?"** — click
**Allow**. A small background relay (`playconsole.cdp_relay`, started
automatically) then holds that one approved connection, so later runs reuse it and
Chrome does **not** ask again until the relay stops (Chrome restart, reboot, or
`python -m playconsole.cdp_relay --stop`).

## 4. Run it — every time

```bash
python -m playconsole "sample test app"
```

What happens: it attaches to Chrome via the relay, opens the Create-app form, fills
it in (name → App/Game → Free/Paid → both declaration checkboxes), clicks **Create
app**, waits until the console lands on the new app's dashboard, and prints the new
**numeric app id**.

| Exit | Meaning | stdout | What to do |
|---|---|---|---|
| `0` | app created and fully set up | the app id | nothing |
| `2` | that Chrome isn't signed in (`session login required`), or a bad/missing setting | — | sign in (step 3) or fix the setting, re-run |
| `1` | create failed — no app was created | — | read the reason (and the screenshot in `screenshots/` if a form step failed), fix, re-run |

Because Google provisions the app in one submit, there is no "created but broken"
outcome to recover from: a failure means no app exists.

### App or game, free or paid

```bash
python -m playconsole "sample game" --game       # a game (default: app)
python -m playconsole "sample paid app" --paid    # paid (default: free)
```

### Package name

There is no package flag. The Create-app form has no package field: Play binds the
`packageName` when you upload the **first bundle**, not at create. See the handoff
below.

### From Python

```python
import nodriver as uc
from playconsole import load_config, create_app

cfg = load_config()
app_id = uc.loop().run_until_complete(create_app(cfg, app_name="sample test app"))
print(app_id)
```

---

## After it returns — the handoff

`create_app` returns the console **numeric app id**. Creating the shell does
**not** set the package name; on Play the `packageName` binds when the **first
bundle is uploaded**. So your existing `androidpublisher` (service-account)
automation takes over: upload the first AAB — which binds the package — then every
`edits.*` call works.

`PLAY_SERVICE_ACCOUNT_JSON` is here for that side to read; the create step never
touches it.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `session login required` (exit 2) | that Chrome isn't signed in | do step 3, re-run |
| `PLAY_DEVELOPER_ID must be the numeric id …` (exit 2) | it's unset or not numeric | set it in `.env` |
| a form step times out / element not found | the live create-form DOM changed | attach a **visible** Chrome, read the screenshot in `screenshots/`, update `_APP_NAME_SELECTORS` / the label text in `playconsole/create_app.py` |

## Verify the machinery (no Google, no login, no real app)

```bash
python -m pytest tests/test_create_app.py     # pure logic
python tests/verify_smoke.py                  # real Chrome vs a mock form → prints VERIFIED
```
