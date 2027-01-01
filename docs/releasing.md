# Releasing flowy

flowy uses SemVer tags (`vX.Y.Z`) backed by `VERSION`, `CHANGELOG.md`, and `bin/flowy-release` (see [ADR 0012](adr/0012-semver-releases-with-upgrade-steps.md)).

## 1. Choose the version

- **Patch (`0.X.Y+1`)**: bug fixes only; must require no manual upgrade steps (`### Upgrade` is `- none`).
- **Minor (`0.X+1.0`)**: new features, config changes, or pre-1.0 breaking changes; document every required user action under `### Upgrade`.
- **Major (`1.0.0+`)**: breaking changes after 1.0.0.

## 2. Review what changed

From an up-to-date `main` branch, inspect commits since the last tag:

```sh
git checkout main
git pull --ff-only origin main
git log --oneline $(git describe --tags --abbrev=0)..HEAD
```

## 3. Update `VERSION` and `CHANGELOG.md`

1. Set `VERSION` to `X.Y.Z` (no `v` prefix).
2. Add a new section at the top of `CHANGELOG.md`:

```markdown
## X.Y.Z - YYYY-MM-DD

- Summary of user-visible changes (what was added, changed, or fixed).

### Upgrade
- Exact commands users should run after `git pull` (e.g. `flowy init`, `flowy workspace update <name>`, `flowy doctor`), or `- none` if no action is required.
```

`flowy upgrade-notes` and `flowy doctor` display the `### Upgrade` list automatically after a user runs `git pull`, so keep those items concrete and actionable.

## 4. Verify before tagging

Run the complete inventory (including `tests/test_docs.py`, which checks that `VERSION` matches the newest `CHANGELOG.md` entry and that `### Upgrade` is present) through the venv interpreter:

```sh
/Users/avlasov/.local/share/flowy/flowy-ws/venv/bin/python tests/run-parallel --all
```

`--all` needs `textual` and `playwright` plus the browser; see the setup below. A skip fails the suite, so release verification uses `tests/run-parallel` (skip-free) rather than plain `unittest discover`.

### Running tests locally

One-time setup of the shared virtualenv, used by every checkout and worktree through its absolute interpreter (Python 3.11+):

```sh
python3 -m venv /Users/avlasov/.local/share/flowy/flowy-ws/venv
/Users/avlasov/.local/share/flowy/flowy-ws/venv/bin/python -m pip install textual playwright
/Users/avlasov/.local/share/flowy/flowy-ws/venv/bin/python -m playwright install chromium
```

Install Textual and Playwright (and any other package the tests import): without it the board tests skip, and a skip fails the suite.

These mirror `commands.unit` and `commands.integration` (full), their `pkgs` entries (focused) and `commands.test_one` (single) in the separately tracked workspace `flowy.yaml`:

```sh
# Full unit suite
/Users/avlasov/.local/share/flowy/flowy-ws/venv/bin/python tests/run-parallel --suite unit

# Integration suite (without the ALL_ONLY board files; on a PR the browser file runs in its own CI job)
/Users/avlasov/.local/share/flowy/flowy-ws/venv/bin/python tests/run-parallel --suite integration

# Complete inventory, including the ALL_ONLY board files: run it before a release and after board changes
/Users/avlasov/.local/share/flowy/flowy-ws/venv/bin/python tests/run-parallel --all

# Focused: a package or module
/Users/avlasov/.local/share/flowy/flowy-ws/venv/bin/python tests/run-parallel --suite integration tests.test_run_parallel

# Single test
/Users/avlasov/.local/share/flowy/flowy-ws/venv/bin/python -m unittest tests.test_run_parallel.RunParallelTest.test_all_ok
```

## 5. Commit, push, and tag

1. Commit the release files on `main` and push:

```sh
git add VERSION CHANGELOG.md
git commit -m "chore(release): prepare vX.Y.Z"
git push origin main
```

2. Wait until the `ci` check of the pushed commit is `success`:

```sh
gh run watch
```

3. Run `bin/flowy-release --dry-run` to verify the tree, branch, `VERSION`, `CHANGELOG.md`, that HEAD is the tip of `origin/main` and that its CI is green, then create and push the annotated tag:

```sh
bin/flowy-release --dry-run
bin/flowy-release --push
```

`bin/flowy-release` creates an annotated tag `vX.Y.Z` whose message is the `CHANGELOG.md` section body. A red or pending check run on the commit (also a nightly `all-tests`) blocks every mode; rerun it until it is green.

## 6. GitHub Release

`--push` creates the GitHub Release `vX.Y.Z` (title `flowy X.Y.Z`, the `CHANGELOG.md` section as notes) after the tag is on `origin`, through the shared `gh` runner: the workspace `github.token_cmd` where set, otherwise the maintainer's authenticated `gh`; see [GitHub credentials](config.md#github-credentials). An existing Release is left as it is.

If creating the Release fails, the tag stays on `origin`: rerun `bin/flowy-release --push` while HEAD is still the tag commit. After `main` has moved, the maintainer creates the Release by hand with their authenticated `gh`:

```sh
gh release create vX.Y.Z --verify-tag --title "flowy X.Y.Z" --notes-from-tag
```
