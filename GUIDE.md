# Guide — create a Play Console app shell from the script

The command, once set up, is just:

```bash
python -m playconsole
```

Below is the full path to that, on **Windows and macOS**.

---

## 1. Install (once)

```bash
pip install -r requirements.txt
```

Requires Python 3.10+ and Google Chrome installed.

## 2. Configure (once) — copy `.env.example` to `.env` and fill three things

```ini
PLAY_DEVELOPER_ID=8647477073925347484     # the number in your console URL:
                                          # play.google.com/console/u/0/developers/<THIS>/app-list
PLAY_CDP_PORT=9222                        # the CDP port to attach to
PLAY_APP_NAME=My New App                  # the app to create
# PLAY_APP_GAME=0   (1 = game)   PLAY_APP_FREE=1   (0 = paid)
```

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

## 4. Run it — every time

```bash
python -m playconsole
```

- It attaches to the Chrome on port 9222 and creates `PLAY_APP_NAME`.
- If nothing is on the port, it **auto-launches** a dedicated Chrome first.
- On success it prints the new **numeric app id** and exits `0`.
- If that Chrome isn't signed in, it stops with `session login required` (exit
  `2`) — sign in once (step 3) and re-run.
- On any other failure it exits `1`, prints the reason, and saves a screenshot in
  `screenshots/`.

### Overrides (optional, without editing `.env`)

```bash
python -m playconsole "My Game" --game --paid --language en-GB
```

### From Python

```python
import nodriver as uc
from playconsole import load_config, create_app

cfg = load_config()
app_id = uc.loop().run_until_complete(create_app(cfg, app_name="My New App"))
print(app_id)
```

---

## After it returns — the handoff

`create_app` returns the console **numeric app id**. Creating the shell does
**not** set the package name; on Play the `packageName` binds when the **first
bundle is uploaded**. The `deploy/` pipeline in this repo takes over from here
(service-account `androidpublisher` REST): it uploads the first AAB — which binds
the package — then writes the listing, images, release track and Data Safety.
See the **Deploy pipeline** section of [README.md](README.md).

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `session login required` (exit 2) | that Chrome isn't signed in | do step 3, re-run |
| `nothing is listening on 127.0.0.1:9222` | autolaunch off + no Chrome on port | run `python -m playconsole.launch_chrome`, or set `PLAY_CDP_AUTOLAUNCH=1` |
| `Chrome not found` | non-standard install | set `CHROME_BINARY` to the full chrome path |
| `app-name input not found` / a step times out | the live form's selector changed | attach a **visible** Chrome, read the screenshot in `screenshots/`, update `_APP_NAME_SELECTORS` / the label text in `playconsole/create_app.py` |
| `no app name` (exit 2) | `PLAY_APP_NAME` unset and no CLI arg | set it in `.env` or pass it as an argument |

## Verify the machinery (no Google, no login, no real app)

```bash
python -m pytest tests/test_create_app.py     # unit
python tests/verify_smoke.py                  # real Chrome vs a mock form → prints VERIFIED
```
