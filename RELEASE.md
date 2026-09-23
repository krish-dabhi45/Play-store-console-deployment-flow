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
| Install URL used by `update` | `_REPO`, owner `krish-dabhi45` | `play_pipeline/__main__.py:28` |
| Default branch on GitHub | `main` | `git ls-remote --symref origin HEAD` |
| Work branch | `dev` | `git branch` |
| Repo visibility | private | anonymous `curl` of the repo page returns 404 |
| Dashboard default port | `8770` | `--port` default, `play_pipeline/__main__.py:86` |

Every command below runs from the repo root.

---

## The release procedure

Set the new version once and reuse it. Every command below uses `$V`.

```bash
V=0.1.1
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
| bug fix only | patch | `0.1.0` -> `0.1.1` |
| new feature, nothing broken | minor | `0.1.1` -> `0.2.0` |
| breaking: renamed a command or flag, renamed/removed an `.env` key in `play_pipeline/env.example`, changed the `play_input.json` shape | major | `0.2.0` -> `1.0.0` |

Never reuse a number. If `0.1.1` ships broken, the fix is `0.1.2`.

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
0.1.1: <one concrete sentence>
```

Not "fixes", not "improvements", not "various changes".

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

It must print nothing. Output means `origin/main` has commits `dev` does not.
Merge them in first:

```bash
git merge origin/main
```

State on 2026-09-23: this prints `e47fd7a Merge pull request #9 from
krish-dabhi45/dev` — the merge commit of the last PR. `git diff dev...origin/main`
is empty, so that merge brings no file changes and applies cleanly. Every release
that goes through a PR leaves such a merge commit on `main`; merge `origin/main`
into `dev` after each one and this step stays empty.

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

Through a pull request (how PR #9 went out): `git push origin dev`, open a PR
`dev` -> `main` on GitHub and merge it. The release happens at the merge.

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

Read the remote ref, not the local one — a stale local branch will happily show a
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

`update` prints the old and new version. If it reports the same version, pip
reused a cached build:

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
V=0.1.1
PYTHONPATH=. python3 -m pytest tests/ -q
sed -i '' "s/^__version__ = .*/__version__ = \"$V\"/" play_pipeline/__init__.py
rm -rf /tmp/pp-check && python3 -m venv /tmp/pp-check && /tmp/pp-check/bin/pip install -q . && /tmp/pp-check/bin/play-pipeline --version
git add -A && git commit -m "$V: <one concrete sentence>"
git fetch origin && git log --oneline HEAD..origin/main
git push origin dev && git push origin dev:main
git fetch origin && git tag -a "v$V" -m "$V" origin/main && git push origin "v$V"
git show origin/main:play_pipeline/__init__.py | grep __version__
```

Add the release-log row before the commit. The fast-forward check must print
nothing. Then `play-pipeline update` on each machine.

---

## Rollback

Shipped something broken and need a working version on a machine now:

```bash
python3 -m pip install --force-reinstall "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@v0.1.0"
```

That is what the tag in step 7 buys you. Then fix forward with a new version
number.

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
pass `--force`. If you forced it by mistake, re-run `pip install -e .`.

**Uncommitted files do not ship.** A fix sitting unstaged is not in the release no
matter how well it works locally. `git status` before every release.

**Do not paste `#` comments into zsh.** `interactive_comments` is off on this
machine, so `grep x file # note` passes `#` and `note` to grep as filenames. That
is why no command block in this file has one. Fix it permanently:

```bash
echo 'setopt interactive_comments' >> ~/.zshrc
```

**Secrets never ship.** `.env`, `secrets/`, `output/` and the run database are
gitignored and are not in the package — the installed file list holds only the
modules, `play_pipeline/env.example`, the dashboard's `static/` and `templates/`,
`deploy/resources/`, and one example input. A new machine needs its own
`play-pipeline setup` and its own keys.

**The workspace is the folder you run it from.** `.env`, `secrets/`, `output/` and
`deploy_runs.db` are read and written there. Starting `play-pipeline` in another
folder starts a separate, empty setup.

---

## Release log

Newest first. One row per release, added in step 4, in the same commit as the
version bump. The Ref column is the tag, because that is what you install to roll
back.

| Version | Date | Ref | Change |
|---|---|---|---|
| 0.1.0 | 2026-09-23 | `v0.1.0` | First packaged release: `pip install git+…` provides the `play-pipeline` command, which runs `setup` (writes `.env` from `play_pipeline/env.example`) when the folder has none and opens the dashboard; the dashboard's Settings card edits `.env`; `play-pipeline update` installs GitHub `main`. The local 5-creates-a-day cap is removed; the 7-day lockout after a `createAppV2` 429 stays. |
