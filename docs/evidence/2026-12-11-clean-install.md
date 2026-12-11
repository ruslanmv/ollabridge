# Clean-install evidence, 2026-12-11 (ECO-022)

What was checked, how, and what happened. Each check ran in a fresh
`python:<version>-slim` Docker container with no prior OllaBridge state,
no Ollama and no accounts.

## Inputs
- Source: `master` at `6a49b4f` (the base of the `ultimate` branch).
- PyPI: `ollabridge 0.1.9`, the latest release on that date.
- Python: 3.10, 3.11, 3.12 (the versions `pyproject.toml` declares).

## 1. Install and quickstart, as a user would

`scripts/clean_install_check.sh pypi` and `scripts/clean_install_check.sh source`:
- install;
- `pip check`;
- `ollabridge --help` and `ollabridge-node --help`;
- import of the `ollabridge-mcp` entry point;
- `ollabridge start --no-setup --no-open`, then `GET /health` and `GET /v1/models`.

| Python | PyPI 0.1.9 | Source (`master`) |
|---|---|---|
| 3.10 | PASS: `/health` 200, `/v1/models` 401 without a key | PASS (same) |
| 3.11 | PASS | PASS |
| 3.12 | PASS | PASS |

`pip check` found no broken requirements in any of the six installs.

## 2. Unit tests in a clean environment

Command: `pip install -e ".[dev]"`, then `pytest tests/ --ignore=tests/integration/`, run twice per version.

Before the fixes, results were identical on both runs:

| Python | Result |
|---|---|
| 3.10 | 1088 passed, 2 failed |
| 3.11 | 1087 passed, 3 failed |
| 3.12 | 1087 passed, 3 failed |

Causes:
- **`tests/test_ollama_setup_routes.py`, 2 tests on every version:** the
  fixture did not control whether `curl` was installed, so the result depended
  on the test machine. Clean images have no curl. Fixed in the fixture.
- **`tests/test_usage.py::test_noted_usage_does_not_leak_into_the_next_request`,
  on 3.11 and 3.12:** a real ordering bug. `UsageStore.events()` sorted
  "newest first" by `occurred_at` alone, so two events recorded in the same
  instant came back in no defined order. Fixed with a `rowid` tie-break (also
  in `pending()`).

After the fixes, with `constraints/ci-constraints.txt`:

| Python | Result |
|---|---|
| 3.10 | 1090 passed |
| 3.11 | 1090 passed |
| 3.12 | 1090 passed |
| 3.12, latest dependencies (no pins) | 1090 passed |

## 3. Built wheel

`python -m build`, then `CONSTRAINTS=constraints/ci-constraints.txt scripts/clean_install_check.sh dist/*.whl`:
PASS on 3.10, 3.11 and 3.12.

The sdist holds 207 files, almost all under `src/`. It contains no `.env`,
database or key files.

## Findings that changed the repository
1. **CI never ran on the real branches.** `ci.yml` triggered on `main`/`develop`,
   but the repository uses `master` (and now `ultimate`). Fixed.
2. **CI only tested editable installs on 3.10 and 3.11.** It now also covers
   3.12, pinned and latest dependencies, and a clean wheel install on every
   supported version.
3. **Dependency ranges are open,** so 3.10 and 3.12 resolve different versions
   (for example SQLAlchemy 2.0.59 vs 2.1.10, FastAPI 0.162.5 vs 0.167.0).
   `constraints/ci-constraints.txt` pins a set verified on all three.
4. **The code-quality step would fail every run:** ruff reports about 900
   findings in `src/ollabridge`, and black wants to reformat files. It is now
   an advisory job until that backlog is cleared.
5. **The source tree on `master` differs from the published 0.1.9 under the
   same version number.** The release checklist (`docs/RELEASE_CHECKLIST.md`)
   requires a version bump before every release.

## Not checked
- Integration tests against a real Ollama, and `ollabridge start` with
  automatic Ollama installation (both need network downloads and a model).
- macOS and Windows installs.
- GitHub Actions itself: no workflow runs could start on the account during
  this check, so the new jobs are verified by running their steps locally,
  not on GitHub.
