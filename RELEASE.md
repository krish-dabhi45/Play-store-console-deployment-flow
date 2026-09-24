# Releasing

How to ship a new version of `play-pipeline` to the machines that run it.

There is no package registry. **`main` on GitHub is the release channel.**
`play-pipeline update` runs `pip install --upgrade` against the repo URL with no
`@ref`, so pip takes GitHub's default branch, which is `main`. Moving `main` is
publishing. There is no separate publish step and no undo.

Facts this document depends on, verified 2026-09-23:

| Thing | Value | Where |
|---|---|---|
| Version source of truth | `__version__` | `play_pipeline/__init__.py:4` |
| Version read by build | `dynamic = ["version"]` -> `play_pipeline.__version__` | `pyproject.toml` |
| Install URL used by `update` | `_REPO`, owner `krish-dabhi45` | `play_pipeline/__main__.py:27` |
| Default branch on GitHub | `main` | `git ls-remote --symref origin HEAD` |
| Work branch | `dev` | `git branch` |
| Repo visibility | private | anonymous `curl -sI` of the repo page returns 404 |
| Dashboard default port | `8770` (or `PLAY_DASHBOARD_PORT`) | `--port` default, `play_pipeline/__main__.py:91` |
| Version live on `main` | `0.1.1` | `git show origin/main:play_pipeline/__init__.py` |

Every command below runs from the repo root.

---

## The release procedure

Check what is live first. The new version must be higher than this:

```bash
git fetch origin
git show origin/main:play_pipeline/__init__.py | grep __version__
```

Set the new version once and reuse it. Every command below uses `$V`.

```bash
V=0.1.2
```

### 1. Test the code you are about to ship

The dev machine needs an editable install, so edits are live. One time only:

```bash
pip install -e .
```

The whole offline suite must pass (no browser, no network):

```bash
PYTHONPATH=. python3 -m pytest tests/ -q
```

Then run it and use the change you made:

```bash
play-pipeline --port 8770
```

Releasing without running the code is how a broken version reaches every machine.

### 2. Bump the version

macOS `sed` (on Linux drop the `''`):

```bash
sed -i '' "s/^__version__ = .*/__version__ = \"$V\"/" play_pipeline/__init__.py
grep __version__ play_pipeline/__init__.py
```

Which number moves:

| Change | Bump | Example |
|---|---|---|
| bug fix only | patch | `0.1.1` -> `0.1.2` |
| new feature, nothing broken | minor | `0.1.2` -> `0.2.0` |
| breaking: renamed a command or flag, renamed/removed an `.env` key in `play_pipeline/env.example`, changed the `play_input.json` shape | major | `0.2.0` -> `1.0.0` |

Never reuse a number and never go down. If `0.1.2` ships broken, the fix is
`0.1.3`. A version lower than the one on `main` (for example `0.0.1` after
`0.1.1`) makes `update` look like a downgrade and hides which build a machine runs.

Skipping the bump is the worst failure mode: pip reports "already satisfied",
does nothing, and the machine keeps running old code while reporting success.

### 3. Check the package itself

This installs exactly what a user machine gets — built from `pyproject.toml`, not
from your editable checkout — into a throwaway environment, and runs it from an
empty folder. It catches a module or data file missing from the package, which
the test suite cannot see because it runs from the checkout.

```bash
rm -rf /tmp/pp-check && python3 -m venv /tmp/pp-check
/tmp/pp-check/bin/pip install -q .
cd "$(mktemp -d)" && /tmp/pp-check/bin/play-pipeline --version; cd -
rm -rf /tmp/pp-check
```

It must print `play-pipeline $V`. A new subpackage belongs in `packages` and a new
file read at runtime in `[tool.setuptools.package-data]` of `pyproject.toml`;
`tests/test_play_pipeline.py` fails when either is missing.

### 4. Add the release-log row and commit

Add a row to the table at the bottom of this file in the same commit as the
bump, so the log can never drift from the code. The commit subject is the version
and one concrete sentence — name the command, flag, setting or file that changed:

```
0.1.2: <one concrete sentence>
```

Not "fixes", not "improvements", not "various changes", not "your message here".

```bash
git add -A
git status
git commit -m "$V: <one concrete sentence>"
```

`git status` before committing: anything unstaged does not ship.

### 5. Confirm `main` will fast-forward

```bash
git fetch origin
git log --oneline HEAD..origin/main
```

It must print nothing. Output means `origin/main` has commits `dev` does not —
every release merged through a PR leaves a merge commit there. Merge them in,
then re-run the check:

```bash
git merge origin/main
git log --oneline HEAD..origin/main
```

Never force-push `main`: machines that already installed a release would never see
the correction.

### 6. Move `main` — this is the moment it goes live

Either route publishes; pick one.

Direct push:

```bash
git push origin dev
git push origin dev:main
```

The first backs up the branch, the second is the release. Replace `dev` with
whatever branch you are on.

Through a pull request (how PR #9 and PR #10 went out): `git push origin dev`,
open a PR `dev` -> `main` on GitHub and merge it. The release happens at the merge.

### 7. Tag it

Tag the commit that is now on `main` — that is the release, whichever route moved it:

```bash
git fetch origin
git tag -a "v$V" -m "$V" origin/main
git push origin "v$V"
```

Use `-a`. A lightweight tag is skipped by `git push --follow-tags`, which pushes
annotated tags only — that is how a release ends up untagged while the push looks
successful.

The tag is not what `update` installs. It is the rollback point.

### 8. Verify what actually reached GitHub

Read the remote ref, not the local one — a stale local `main` will happily show a
version that was never pushed:

```bash
git fetch origin
git show origin/main:play_pipeline/__init__.py | grep __version__
```

It must print `$V`.

### 9. Update each machine

```bash
play-pipeline update
play-pipeline --version
```

On Windows, close every dashboard window first. There `update` hands pip to
`python.exe` and returns at once. The update is done when `was play-pipeline …, now …`
appears below the prompt (GUIDE.md §7). A Windows machine still on 0.0.2 or older
updates once with `py -m play_pipeline update` instead: its installed `update`
predates the handoff.

`update` prints `was play-pipeline <old>, now play-pipeline <new>`. If both are the
same, either `main` has no newer release or pip reused a cached build:

```bash
python3 -m pip install --force-reinstall --no-cache-dir "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@main"
```

A dashboard that was running during the update still runs the old code. Stop it
and start it again:

```bash
kill $(lsof -ti tcp:8770)
play-pipeline
```

---

## Whole thing, once you know it

```bash
git fetch origin && git show origin/main:play_pipeline/__init__.py | grep __version__
V=0.1.2
PYTHONPATH=. python3 -m pytest tests/ -q
sed -i '' "s/^__version__ = .*/__version__ = \"$V\"/" play_pipeline/__init__.py
rm -rf /tmp/pp-check && python3 -m venv /tmp/pp-check && /tmp/pp-check/bin/pip install -q . && /tmp/pp-check/bin/play-pipeline --version
git add -A && git commit -m "$V: <one concrete sentence>"
git fetch origin && git log --oneline HEAD..origin/main
git push origin dev && git push origin dev:main
git fetch origin && git tag -a "v$V" -m "$V" origin/main && git push origin "v$V"
git show origin/main:play_pipeline/__init__.py | grep __version__
```

`V` must be higher than the first line prints. Add the release-log row before the
commit. The fast-forward check must print nothing. Then `play-pipeline update` on
each machine.

---

## Rollback

Shipped something broken and need a working version on a machine now — install
the last good tag:

```bash
python3 -m pip install --force-reinstall "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@v0.1.1"
```

That is what the tag in step 7 buys you. Then fix forward with a new version
number.

No tag exists yet (`git ls-remote --tags origin` prints nothing), so the command
above fails until `0.1.1` is tagged once:

```bash
git tag -a v0.1.1 -m 0.1.1 b91e769
git push origin v0.1.1
```

---

## Branch discipline

`play-pipeline update` installs GitHub's default branch. Work on `dev` or any
other branch is invisible to every machine until `main` moves.

The local `main` branch is not `origin/main`. It only moves when you move it, so
it goes stale after every PR merged on GitHub (on 2026-09-23 local `main` was at
`e47fd7a`, `origin/main` at `b91e769`). That is why steps 5 and 8 read
`origin/main`. To bring a stale local `main` up to date without switching to it:

```bash
git fetch origin
git branch -f main origin/main
```

---

## Gotchas

**The repo is private.** `pip install git+https://…` (install and `update`) only
works on a machine that can clone it. Check a machine before relying on it — this
must print a commit hash:

```bash
git ls-remote https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git HEAD
```

**`update` on the dev machine is refused.** It would replace your `pip install -e .`
with a fixed snapshot of `main`, and your local edits would silently stop taking
effect. `play-pipeline update` detects the editable install and exits 2 unless you
pass `--force`. If you forced it by mistake, re-run `pip install -e .`. From a
plain checkout that was never pip-installed, `update` also exits 2 and tells you to
use `git pull`.

**Uncommitted files do not ship.** A fix sitting unstaged is not in the release no
matter how well it works locally. `git status` before every release.

**Do not paste `#` comments into zsh.** `interactive_comments` is off on this
machine, so `grep x file # note` passes `#` and `note` to grep as filenames. That
is why no command block in this file has one. Fix it permanently:

```bash
echo 'setopt interactive_comments' >> ~/.zshrc
```

**Secrets never ship.** `.env`, `secrets/`, `output/` and the run database
(`*.db`) are gitignored and are not in the package — the installed file list holds
only the modules, `play_pipeline/env.example`, the dashboard's `static/` and
`templates/`, `deploy/resources/`, and one example input. A new machine needs its
own `play-pipeline setup` and its own keys.

**The workspace is the folder you run it from.** `.env`, `secrets/`, `output/` and
`deploy_runs.db` are read and written there. Starting `play-pipeline` in another
folder starts a separate, empty setup.

---

## Release log

Newest first. One row per release, added in step 4, in the same commit as the
version bump. The Ref column is the tag, because that is what you install to roll
back; an untagged release shows its commit on `main` instead.

| Version | Date | Ref | Change |
|---|---|---|---|
| 0.1.1 | 2026-09-23 | `b91e769` (PR #10, untagged) | First packaged release on `main`: `pip install git+…` provides the `play-pipeline` command, which opens the dashboard (setup screen until `.env` is complete), plus `play-pipeline setup` and `play-pipeline update`. Also ships the listing-text and input-validator changes from `fe5770a`. `0.1.0` was bumped on `dev` but never reached `main`. |
