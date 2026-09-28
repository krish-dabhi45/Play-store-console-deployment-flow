# Claude project memory — Play Console deployment agent

Snapshot written 2026-09-24 from all 24 Claude Code sessions in
`~/.claude/projects/-Users-ilabengolakiya-deployment-agent/` (2026-09-10 → 2026-09-24)
plus the repo's state on disk. The Claude auto-memory folder was empty, so this file
is the only memory.

**Use on a new machine:** clone the repo, put this file next to it (or copy it into
the repo root as `CLAUDE.md` so Claude Code loads it automatically), and tell Claude
"read CLAUDE_MEMORY.md first". Re-check anything marked *check* against `git log`
before relying on it. Another Claude session was committing to `dev` while this was
written.

No secrets are in this file: no cookies, tokens, API keys or key-file contents.

---

## 1. How the user wants Claude to work (most important)

These come from repeated, explicit corrections:

- **"No vague shit / no hallucinated shit."** State only what was checked. For each
  claim, say whether it was verified live, verified offline, or not verified.
  - The user was angry each time Claude said "tested" when only offline tests had run,
    or when it tested through a scratchpad script instead of the product's own command.
- **Test through the real product commands** (`python3 -m deploy …`,
  `python3 -m playconsole …`, `play-pipeline …`), not ad-hoc scripts.
- **Root fixes, not patches.** Each fix should remove the cause so the error can't
  happen again, and usually comes with a regression test. The user often asks
  afterwards: "is this a patch or a root fix?"
- **Don't over-scope.** Build nothing that wasn't asked for:
  - no extra README/docs files
  - no extra test files
  - no schema fields for "notes"
  - no restyling or retheming of the dashboard
  - no throwaway probe files in the repo (use the scratchpad)
  - The user made Claude delete redundant tests and files it had added on its own.
- **Verify claims from pasted reviews and audits before acting.** Several pasted
  "findings" were themselves wrong (e.g. "asyncio not imported", "Config lacks
  default_language"). Grep first, then report which parts were false.
- **Don't commit or push unless asked.** Confirm before any live Play Console write
  or app creation: creates are irreversible and quota-limited.
- **Everything must work on macOS and Windows.** Docs give both command sets:
  `python3` on macOS, `py` on Windows.
- **Deterministic pipeline.** The LLM only writes listing prose. It never touches
  the commit path, Data safety answers or declarations. The user decided this after
  an `/llm-council` run (5–0).
- **Never invent data:**
  - no guessed enum values, endpoints or ids
  - no fake URLs on real domains (use `example.com` for examples)
  - no invented app features, prices or contact details
  - Read facts from the `.aab` manifest, screenshots or the user.
- **Don't read the service-account key file's contents.**
- The user often writes tersely ("yep", "continue", "1") and pastes terminal output
  with "why this error, audit in depth". Answer with the exact cause, file:line and
  the fix.

## 2. People, accounts, machines

| Thing | Value |
|---|---|
| Git identity (global, Mac) | `prit-golakiya` / `pritgolakiya22@gmail.com` |
| GitHub repo (private) | `https://github.com/krish-dabhi45/Play-store-console-deployment-flow` (originally cloned from `krish-dabhi-beetonz/...`; `origin` is now `krish-dabhi45`) |
| Mac workspace | `/Users/ilabengolakiya/deployment-agent/` (not a git repo); the repo is `Play-store-console-deployment-flow/` inside it |
| Mac Python | python.org 3.12.10 at `/Library/Frameworks/Python.framework/Versions/3.12/bin/python3`. There is no `python` command, only `python3`. Deps are installed globally; the user does not want a venv |
| Mac Node | user-local at `~/.local/node/bin` (for Playwright MCP) |
| Windows machine | workspace `C:\console-deployment-agent`, uses `py`, runs the installed `play-pipeline` package |
| Play developer account on the Mac | `8068751055397324661`; service account `prit-golakiya@deployment-agent-509107.iam.gserviceaccount.com` |
| Play developer account on Windows | `7866173837406397018`; its `.env` uses SA `revenuecat@revenuecat-496305.iam.gserviceaccount.com`, which lacks release permissions (see §10) |
| Older account seen in early HAR captures | `8647477073925347484` (another Mac, `/Users/mach/...`) |
| NVIDIA LLM | `integrate.api.nvidia.com/v1`. The account only had the `z-ai/glm-5.3` family working when checked on 2026-09-18 (`z-ai/glm-5.3` and `z-ai/glm-5.3-flash`); other models returned 404 "not found for account". Watch for a typo'd id: `glm-5-3` with dashes gives a plaintext gateway 404 |

Security note from past sessions: the user pasted live full-Google-account cookies
into chat on 2026-09-11. The standing advice was to sign out of all sessions and
rotate them.

## 3. Repo state (verified 2026-09-24)

- Branches: `dev` is the work branch and `main` is the **release channel**:
  `play-pipeline update` installs GitHub `main`. Also `ci-diag-rename` (throwaway
  diag branch) and `session/restore-self-contained` (old restore branch).
- `main` = `b98058d` = **0.0.5**, tagged `v0.0.5` (`v0.0.4` = `ea7b4e3`).
- `dev` is 6 commits ahead of `main`: Windows update fixes and CI, the newest being
  `cbeea08` "docs: Windows update waits for the update and returns pip's exit code
  from 0.0.6". A 0.0.6 release was in progress (*check*).
- Version source: `play_pipeline/__init__.py` `__version__`. Release procedure:
  `RELEASE.md` (bump → both CI workflows green on dev → `git push origin dev:main`
  → annotated tag `vX.Y.Z`).
- CI:
  - `.github/workflows/tests.yml`: pytest on windows-latest and macos-latest, Python
    3.10 and 3.14.
  - `.github/workflows/update.yml`: runs `.github/scripts/update_scenarios.py`, 11
    `play-pipeline update` scenarios.
- Last known suite size: about 467 tests passing plus 1 live-gated skip (0.0.4
  release). Not re-run for this snapshot.
- Gitignored, never shipped: `.env`, `secrets/`, `output/`, `*.db`, `*.lock`,
  `spec.json`, `build/`, `*.egg-info`.
- Git lessons from this repo:
  - Use `git commit -m "…"`. Without `-m`, the message is read as a pathspec.
  - Use `git merge origin/main --no-edit`. Ctrl+Z in the merge editor suspends git
    and leaves MERGE_HEAD behind.
  - GitHub HTTPS needs a PAT (password auth is rejected); `gh` is not installed.
  - VS Code opens the parent folder, so `.vscode/settings.json` has
    `git.scanRepositories: ["Play-store-console-deployment-flow"]`.
  - zsh has `interactive_comments` off, so don't paste `# comments` in commands.
  - Twice (2026-09-21), an outside process or merge reset the repo and wiped
    uncommitted work. Commit meaningful work to `dev` promptly when the user agrees.

## 4. Architecture

```
Play-store-console-deployment-flow/
  play_pipeline/    installable wrapper: `play-pipeline` console script
                    (__main__.py: dashboard launcher, setup, update, --version; settings.py; setup_wizard.py; env.example)
  playconsole/      creates the app + App content via Play Console's OWN first-party endpoints,
                    fetch()-ed from inside the user's signed-in Chrome over CDP
    create_app.py   createAppV2 flow (_CREATE_JS, build_body); hidden CDP target
    app_content.py  App content writers (privacy, ads, advertising ID, category, contact, target audience,
                    data safety "No", sign-in, financial, health, government, content rating) + read-back
    cdp.py          CDP client; cdp_relay.py  background relay holding ONE approved Chrome connection (port 9223)
    capture.py      records console traffic while a human clicks (secrets/captures/, cookies redacted)
    quota_guard.py  7-day lockout after a createAppV2 429 (no daily cap)
    launch_chrome.py  opens a separate Chrome profile on 9222 for sign-in
  deploy/           everything after the app exists, via androidpublisher v3 + service account
    cli.py          subcommands: run, manufacture, content, plan, preflight, deploy, status, harden
    manufacture.py / listing_text.py / llm.py   NVIDIA prose generation + validate→repair loop
    aggregator.py   input + prose -> DeploymentSpec;  spec.py  pydantic models (extra="forbid")
    input_validator.py  front gate before any LLM spend;  validate.py  spec gate;  artifacts.py  AAB/PNG checks
    data_safety.py  fills the console-exported Data safety CSV from answers
    executor/{plan,apply,state,client,auth}.py   edit plan/apply, 409 reconcile, image-sha learning
    gate.py (review gate) runstate.py (SQLite runs/ledger/image_shas/app ids) lock.py (per-package lock)
    errors.py (classify -> AUTH/NOT_FOUND/TRANSIENT/DATA_REJECTED/NOVEL + VALIDATION/DECLINED)
    dashboard/      stdlib http.server UI (server.py, templates/index.html, static/app.js, app.css)
  envfile.py        shared .env loader (empty value = unset)
  examples/*.play.json   input examples (focus-timer.no-aab ships in the package)
  tests/            pytest; tests/verify_llm_smoke.py is a standalone script (real socket, fake NIM)
  run_all.py        runs pytest + LLM smoke (+ --live Google dry run)
apps/ (outside repo, in workspace)  fontelo/ glasswalls/ quillnotes/ : release.aab, input.json, icon, media/
```

Why this split exists (settled; don't re-litigate):
- The **public androidpublisher API cannot create an app**. The `edits` API needs an
  existing package. `playcustomapp` creates private apps with a server-assigned
  package, so it's the wrong tool.
- App creation therefore uses the console's first-party `createAppV2` endpoint.
- Console-only settings also have no API field: category, privacy policy, content
  rating, target audience, ads, advertising ID, and other declarations.
- These calls are sent with `fetch()` **inside a real signed-in Chrome tab**, so
  cookies never leave the browser.
- The leafblower/BotGuard attestation runs on page load only. It is **not** part of
  `createAppV2`, which is why an in-page fetch works.
- Sending the same requests from Python with extracted cookies was never pursued
  (the safety classifier blocked it, and it risks the account).

## 5. Setup and run (the real commands)

Install (macOS / Windows):
```
python3 -m pip install "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git"   # Windows: py -m pip ...
play-pipeline --version        # if "not recognized" on Windows: py -m play_pipeline --version prints the PATH fix
play-pipeline                  # dashboard http://127.0.0.1:8770 (PLAY_DASHBOARD_PORT), setup screen on first run
play-pipeline setup            # terminal alternative: PLAY_DEVELOPER_ID, PLAY_SERVICE_ACCOUNT_JSON, NVIDIA_API_KEY, NVIDIA_MODEL
play-pipeline update           # pip upgrade from GitHub main; restart the dashboard afterwards
```
Dev machine: `pip install -e .`. `update` refuses an editable install unless you pass
`--force`.

Chrome:
- Either turn on remote debugging in your everyday Chrome
  (`chrome://inspect/#remote-debugging`, Chrome 144+), or run
  `python3 -m playconsole.launch_chrome`.
- Sign in to Play Console as Chrome's **first** Google account (`/u/0/`).
- Click "Allow remote debugging?" once. The relay on 9223 keeps that approval.
- Stop the relay with `python3 -m playconsole.cdp_relay --stop`.

The one command:
```
python3 -m deploy run --input play_input.json --plan-only   # manufacture + app + plan (app stage CAN create the app!)
python3 -m deploy run --input play_input.json [--yes]       # 4 stages: manufacture -> app -> plan -> deploy
python3 -m playconsole "My App" --package com.x.y           # create only the app shell
PYTHONPATH=. python3 -m pytest tests/ -q ; python3 tests/verify_llm_smoke.py ; ./run_all.py [--live]
```
Service account:
- The Google Play Android Developer API must be enabled in its Cloud project.
- Invite it in Play Console → Users and permissions **at account level**, so it also
  covers apps the flow creates later. Needed: Release apps to testing tracks, Manage
  store presence, Manage policy declarations.
- androidpublisher returns 404 both for "no app" and for "SA not granted".

## 6. Play Console create: wire facts (verified live)

Base: `https://playconsoleapps-pa.clients6.google.com/v1/developers/<devId>`.

Auth travels in the `$httpHeaders` query parameter:
- `Authorization: SAPISIDHASH <ms>_<sha1("<ms> <SAPISID> https://play.google.com")>`
- `X-Goog-Api-Key: <public web key>`
- `X-Goog-AuthUser: 0`
- `Content-Type: application/json+protobuf`
- `X-Play-Console-Session-Id: <random 8 hex>`

| # | Call | Notes |
|---|---|---|
| 0 | `GET :checkPackageNameAvailability?packageName=` | `{"1":n}`: 1/2 = available, 3 = Play-not-Android, 4 = in use. Create only on 1 or 2 |
| 1 | `POST :createAppV2` body `{"1":{"1":devId},"2":name,"3":lang,"4":1,"5":false,"6":true,"7":true,"9":{"1":true},"11":package}` | Never retried (not idempotent). A timeout can still create the app |
| 2 | `POST /apps/<id>/appSigning:autoEnrollNewApp` | Retried on 429/5xx |
| 3 | `POST /apps/<id>/appIntegrityProtectionConfig?$httpMethod=PATCH&updateMask.paths=license_check` body `{"3":{"1":true}}` | Without the two query params: `400 media_request_info.request_id` |
| 4 | poll `GET /apps/<id>/setup` until 200 | Without field 11 (package) → 400, which the console shows as "An unexpected error… (XXXXXXXX)" |

Other facts:
- The create is **App + Free only**. Game and Paid enums were never captured, so
  there are no `--game`/`--paid` flags.
- Placeholder packages are rejected with a 400 invalid argument: `com.example.*`,
  `com.company.*`, `com.mycompany.*`, `com.myco.*`, `com.yourcompany.*`.
- The `(6A296181)`-style hex in the console's error toast is the client session id,
  not an error code. The toast is generic; read the Network tab for the real status.
- `429 {"1":8,"2":"Resource has been exhausted"}` means RESOURCE_EXHAUSTED: a
  per-account create quota on Google's side. The console UI hits the same limit, and
  every attempt during the lockout extends it.
  - The local guard (`secrets/create_history.json`) refuses creates for 7 days after
    a 429 (exit 4; `--force` bypasses it).
  - The 5-per-day local cap was removed on 2026-09-23.
- The console tab is created with CDP `Target.createTarget {hidden:true,
  background:true}`, so no tab appears or steals focus. It's always the tool's own
  tab and is always closed afterwards.
- `playconsole` exit codes:
  - 0 = created and ready (app id on stdout)
  - 3 = created but setup incomplete — **don't re-run**
  - 1 = not created, or "MAY have been created" (check the console first)
  - 2 = `.env`, Chrome or sign-in problem
  - 4 = quota guard refused
- Advertising ID "No" was recorded from a real console save and is wired. The
  pipeline answers "No" only when no manifest in the `.aab` declares
  `com.google.android.gms.permission.AD_ID`. Otherwise it leaves the declaration for
  the console.

## 7. Deploy pipeline facts

- **Stages of `run`:**
  1. manufacture: NVIDIA writes title, short/full description and release notes per
     locale into `output/<pkg>-<versionCode>.json`.
  2. app: if `edits.insert` returns 404, run `python -m playconsole` as a subprocess
     to create the app, then push App content. For an existing app, push App content
     via `--app-id`. The app id is remembered in `deploy_runs.db`.
  3. plan: diff against live.
  4. deploy: `edits.validate` dry run → review gate → commit.
- **Exit codes:** 0 ok/noop · 2 validation or data halt · 3 auth/not-found or lock
  held · 4 declined · 1 unexpected.
- **Operator error prefixes:** each prints one line per problem and exits 2, with no
  traceback: `CONFIG BLOCKED <VAR>`, `INPUT BLOCKED <field>`, `SPEC BLOCKED <field>`,
  `MANUFACTURE HALT:`.
- **Every halt writes a ledger row.** Read it with
  `python3 -m deploy status --run-id <id>`.
- **Review gate:**
  - `PLAY_REQUIRE_APPROVAL=1` is the default.
  - `--yes` skips the gate except on production, which always prompts.
  - Only a `set_track` makes a commit IRREVERSIBLE.
- **Version codes:** a release is planned only if its codes will exist at commit
  (uploaded this run, or already on the store). Otherwise the pipeline does listing
  and details only.
- **`countryTargeting`:** sent only for staged releases (`inProgress`/`halted`).
  Google rejects it otherwise.
- **409 reconcile:** abandoning an edit clears the phase markers of edit-scoped ops,
  so they are re-applied. This fixed a real data-loss bug.
- **Images:** Play re-encodes uploads, so the local-sha → Google-sha mapping is
  learned per package. A second deploy is a no-op.
- **Data safety:**
  - Google's form uses question ids that exist only in the CSV exported from the
    console.
  - `data_safety.csv_path` + `answers` → filled by `data_safety.py` and sent byte for
    byte.
  - `app_content.collects_user_data: false` sends the "No data collected"
    declaration. The validator blocks that when `data_safety.collected` lists
    anything as collected or shared.
  - With `true` and no CSV, Data safety is left for the console, and Google holds
    review until it's filled.
- **Listing validator:**
  - Rejects AI residue: em dashes, stock phrases ("delve", "unlocks", …), emoji,
    rank claims, "easy to use", "No Ads"/"Free" in the title, repeated words, and a
    description that repeats the short description.
  - The prompt follows Play's metadata policy as numbered rules.
  - Each violation goes back to the LLM for a rewrite, up to `LLM_MAX_ATTEMPTS`.
- **LLM client:**
  - Streaming. Reasoning models can burn the whole token budget, so `max_tokens` is
    doubled on `finish_reason=length`, up to 131072.
  - `LLM_REQUEST_TIMEOUT=0` means no read timeout.
  - NVIDIA 504s are common; built-in retries handle them.
- **Store graphic specs:**
  - icon: exactly 512×512, 32-bit PNG with alpha, ≤1 MB
  - feature graphic: 1024×500
  - screenshots: 24-bit (no alpha), ≤8 per slot
  - phone: 320–3840 px per side
  - tablets: 1080–7680 px per side
- **Console-only fields** (the API has none): category, privacy policy URL, content
  rating (IARC), target audience, ads, advertising ID. The app stage pushes them.
  `run` requires `privacy_policy_url`.

## 8. Dashboard

- `play-pipeline` serves 127.0.0.1:8770. It is stdlib `http.server`, localhost-only,
  and binds the port exclusively.
- API: `/api/defaults`, `/api/validate`, `/api/deploy`, `/api/runs`.
- Settings/Credentials screen: the NVIDIA key is masked to its last 4 characters and
  never sent to the browser. The service-account key is uploaded and validated.
- **Validate** reports all issues. **Validate & Deploy** writes
  `output/<pkg>-input.json` and runs `deploy run`, streaming stages and the log.
- Current look: dark-only, based on the "PicGen" Dribbble shot, Outfit font.
  - Card headings are white when empty, green when validated, red when flagged.
  - The glow shows only on hover.
- The user dislikes unrequested visual changes. Earlier the dashboard was restyled
  without being asked, and the user had it reverted to the stock "Synthex" styling.
- The Playwright MCP is configured in `~/.claude/mcp.json` and project `.mcp.json`
  with absolute node/npx paths. `.claude/settings.json` enables it.
- New MCP servers only load in a **new conversation tab** in the VS Code extension.

## 9. Config keys (`.env` in the workspace; template `play_pipeline/env.example`)

- **Required:** `PLAY_DEVELOPER_ID`, `PLAY_SERVICE_ACCOUNT_JSON`
  (`secrets/play-service-account.json`), `NVIDIA_API_KEY`, `NVIDIA_MODEL`.
- **Others:**
  - app: `PLAY_APP_NAME`, `PLAY_APP_PACKAGE`, `PLAY_LANGUAGE` (en-US)
  - Chrome/CDP: `PLAY_CDP_PORT`, `PLAY_CDP_HOST`, `PLAY_RELAY_PORT` (9223),
    `PLAY_APPROVE_TIMEOUT` (60), `PLAY_CHROME_PROFILE_DIR`
  - create: `PLAY_CREATE_TIMEOUT` (60), `PLAY_READY_TIMEOUT` (30),
    `PLAY_CREATE_HISTORY`
  - deploy: `PLAY_TARGET_TRACK` (safety pin), `PLAY_DB_PATH`, `PLAY_MAX_RETRIES`,
    `PLAY_BACKOFF_CAP`, `PLAY_REQUIRE_APPROVAL`
  - LLM: `NVIDIA_BASE_URL`, `NVIDIA_RPM` (40), `LLM_TEMPERATURE_CONTENT`,
    `LLM_MAX_ATTEMPTS` (3), `LLM_REQUEST_TIMEOUT` (0), `LLM_MAX_TOKENS`,
    `LLM_RETRY_BACKOFF_SECONDS`, `LLM_RETRY_BACKOFF_CAP_SECONDS`
  - dashboard: `PLAY_DASHBOARD_HOST`, `PLAY_DASHBOARD_PORT`
- **Deliberately removed; don't re-add:**
  - `PLAY_PACKAGE_NAME`: the input file is the single source of the package.
  - The cooldown tunables (`quota_cooldown*`, `create_min_interval`).
  - `PLAY_CDP_AUTOLAUNCH`, `headless`, `--form`, `nodriver`, `tenacity`.
- A blank `KEY=` counts as unset. Put comments on whole lines only: python-dotenv
  mis-parses inline comments.

## 10. Live apps and inputs

On developer `8068751055397324661` (Mac):
- `bz.relay.app`: 4974934655398323969. Full App content pushed and the listing
  committed.
  - A test leak on 2026-09-23 pushed Advertising ID "No" and category LIFESTYLE.
  - *Check* the Advertising ID answer, since the user says all their apps contain ads.
- `com.beetonz.fontelo`: 4972912966500032554. Bundle uploaded; internal release
  "Internal 1 - first build" is a **draft**, not distributed to testers.
- `bz.glasswalls.app`: 4975343029362984392. Needs a privacy policy URL.
- `com.focustimer.prep.app`: 4976214203258972759.
- `com.keyring.authenticator`: 4973879475665903950. **Junk app** from a mistaken run.
  Delete it with
  `python3 -m playconsole --delete-app 4973879475665903950 --confirm-package com.keyring.authenticator`.
- Early "delete-me …"/"zz-test"/"diag …" throwaway apps from 2026-09-10/11. Some were
  deleted; *check* the console app list.

On developer `7866173837406397018` (Windows):
- `com.kerf.cutlist`: 4974413776805438651.
- `bz.quill.quillnotes`: 4972915460266291015. The app stage worked. Deploy stopped
  with **403 PERMISSION_DENIED** because the Windows `.env` uses the RevenueCat
  service account.
  - Fix: grant account-level release permissions (§5), or better, create a dedicated
    pipeline service account.

App inputs (`apps/<name>/input.json`):
- Packages and version codes come from the AABs (versionCode 1).
- `contains_ads: true` for all three (the user: "every app listing contains ads").
  The bundles contain no ad SDK and no AD_ID permission, so Advertising ID is
  answered "No".
- Still open in the on-disk fontelo, glasswalls and quillnotes inputs:
  - `collects_user_data` should be `true`, because Purchase history is collected.
  - `rate_content_all_no` should be `false`, because the apps sell Pro.
  - Glasswalls needs `privacy_policy_url`.
- The pasted Quill Notes input for the Windows machine keeps its zip-relative paths
  `quillnotes/quillnotes/…` exactly as the user gave them. Don't rewrite those paths.

## 11. Gotchas learned the hard way

- `DevToolsActivePort` in the everyday Chrome profile comes from the
  `chrome://inspect` toggle. It serves only a WebSocket (`/json/version` returns 404)
  and asks for approval on every connection. That's why the relay exists and why
  reachability is checked via `/json/version`.
- Chrome 136+ ignores `--remote-debugging-port` on the default profile.
- On Windows, `play-pipeline update` can't replace the running `play-pipeline.exe`:
  - From 0.0.6 the update runs pip in the foreground and ends with it (0.0.4/0.0.5 handed it off).
  - It moves the running `.exe` aside first, and old `.exe.<pid>.old` files are
    cleaned on the next start.
  - Machines on 0.0.5 or older must update once with `py -m play_pipeline update`
    (typed, 0.0.4/0.0.5 hand pip to a background process and the window looks stuck).
- On Windows, python.org's installer leaves `Scripts\` off PATH, which is why
  `play-pipeline` shows as "not recognized". `py -m play_pipeline` always works.
- On Windows the relay must be started detached (a new process group). Signal
  handlers are registered only where the OS supports them.
- A duplicate key in a JSON input silently keeps only the last value (this happened
  with a duplicated `app_content` block).
- Relative input paths resolve against the folder the command runs from.
- Tests must never start the real `playconsole`. A guard fails any test that tries,
  because a leak on 2026-09-23 pushed to a live app.
- Don't run `manufacture` or `run` against the real `.env` casually: it spends
  NVIDIA calls and may create apps.

## 12. Timeline (short)

- **09-10**
  - Fixed git on the Mac: installed the Command Line Tools after the macOS 26.6.2
    update.
  - Found `.env`/config errors.
  - Built the capture tool, the CDP relay and the direct `createAppV2` create.
  - Added signing/integrity follow-up calls and exit code 3 for created-but-incomplete.
  - Pushed branch `dev(prit)`.
- **09-11**
  - 429 quota investigation (the console itself was also blocked, which proved the
    limit is per-account).
  - Added the quota guard.
  - Research session: ASC Iris vs Play, BotGuard/leafblower, the nodriver form-fill
    approach (later removed), and PRD.md for the deploy pipeline.
- **09-17/18**
  - Removed `--form` and nodriver; direct create is the only path.
  - YAGNI cleanup of about 850 lines.
  - Ported the NVIDIA manufacture agent (manufacture.md).
  - Audit found and fixed the 409 data-loss bug, the lock, image-sha learning and the
    Data safety CSV.
  - Credential and ledger gaps fixed; added the `run` orchestrator; `run_all.py`.
- **09-19**
  - Hidden CDP tab.
  - Aggregator; `PLAY_PACKAGE_NAME` removed.
- **09-21**
  - Repo resets; work restored from commit `673930a`.
  - Service-account key added.
  - App stage wired into `run`.
  - Version-code precondition, review gate.
  - App content pushed from the input; app id stored in the DB; 11 utility and
    productivity example inputs added.
- **09-22**
  - First live image, bundle and release deploys (fontelo).
  - `apps/` organised with real AABs, screenshots and icons (alpha flattened, icons
    downscaled to 512).
  - New dashboard built.
- **09-23**
  - Dashboard polish and PicGen redesign.
  - `play-pipeline` package, setup screen, AI-residue validator, 5/day cap removed.
  - Privacy policy made required; Advertising ID "No" recorded and wired.
  - RELEASE.md written; merge fixed and pushed to `main` (PR #10).
- **09-24**
  - README setup rewritten for macOS and Windows (no venv, no mkdir).
  - Windows PATH, relay and update bugs fixed.
  - Released 0.0.4 and 0.0.5 with CI.
  - Quill Notes input audit; `contains_ads` set to true in all inputs; Quill Notes
    403 diagnosed.

## 13. Open work (as of 2026-09-24 evening)

1. **In progress (*check* `git log dev`):**
   - The dashboard should show the console's real Advertising ID form: Yes/No plus
     the 7 purpose tick boxes. The flow must actually send those answers; the old
     "Used" option was a patch, because the flow could only send "No".
   - On Windows, the process must exit once `update` has finished.
   - Both are heading toward release 0.0.6.
2. Apply the `collects_user_data` / `rate_content_all_no` fixes to
   `apps/{fontelo,glasswalls,quillnotes}/input.json`, and get glasswalls' privacy URL
   from the user.
3. Grant the service-account permissions on developer `7866173837406397018` (or
   create a new SA), then re-run Quill Notes and kerf.
   - kerf also still needs its content rating and Advertising ID pushed.
4. Delete the junk `com.keyring.authenticator` app. Fontelo's release is a draft; set
   `status: completed` to distribute to internal testers.
5. `bz.relay.app`: the input needs `app.name` before a full deploy, and the full
   deploy is waiting for the user's go-ahead. Also check its Advertising ID answer.
6. Not built: Game/Paid create (no capture); testers (`edits.testers`, Google Groups
   only); declaration answers other than "No/none"; content rating answers other than
   "all No"; target age bands under 13.
7. Known deploy-pipeline defects from a 2026-09-19 audit, re-verified against the
   current code on 2026-09-24 (one of the four is now fixed):
   - **`cmd_plan` returns exit 1 for a `DATA_REJECTED`**, but `cli.py`'s own contract
     and `preflight`/`deploy` use exit 2. `cmd_plan` (deploy/cli.py) has no
     DATA_REJECTED branch, so it falls through to `return 1`. Real, still open.
   - **No shared classify→exit-code table.** Each of `plan`/`preflight`/`deploy`
     hand-rolls the mapping, which is how the drift above exists. Still open.
   - **`record_halt` and `mark_status("halted")` are two separate transactions**
     (no atomic `store.halt()`), so a crash between them leaves a run `running` with
     a reason recorded. Still open.
   - **`_print_ledger` shows every ledger row for the run_id**, not just the current
     attempt (run_id is deterministic from spec content, so repeated attempts pile
     up rows). No timestamp shown. Still open.
   - Fixed: the run_id recipe is no longer duplicated — both `cli.py` and
     `executor/apply.py` use the shared `make_run_id`/`spec_hash` in `runstate.py`.
