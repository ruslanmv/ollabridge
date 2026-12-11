# Release checklist

A release goes from `ultimate` (development) to `master` (production) and then
to PyPI. Only the maintainer merges into `master` and publishes. Every item
below is checked on the exact commit being released, and the evidence (CI run
links or command output) goes in the release PR.

## Gate 1: the code
- [ ] CI is green on the release commit: unit tests on Python 3.10, 3.11 and
      3.12 with pinned dependencies, unit tests with the latest dependencies,
      and the clean-install job on all three versions.
- [ ] `pip check` reports no broken requirements in the pinned install.
- [ ] Integration tests against a real Ollama pass (CI `integration-test` job,
      or `pytest tests/integration/` locally with Ollama running).
- [ ] Lint is clean or the remaining findings are known and unchanged
      (`ruff check src/ollabridge/`, `black --check src/ollabridge/`).

## Gate 2: the package
- [ ] `version` in `pyproject.toml` is bumped. PyPI refuses to reuse a
      version, and a source tree that differs from a published release under
      the same number cannot be reproduced.
- [ ] `python -m build` produces a wheel and sdist without warnings.
- [ ] `scripts/clean_install_check.sh dist/*.whl` passes on Python 3.10 and
      3.12 in a fresh environment.
- [ ] `CHANGELOG.md` describes the user-visible changes.

## Gate 3: after publishing
- [ ] `scripts/clean_install_check.sh pypi` passes against the new release
      (installs from PyPI into a fresh venv, starts the gateway, checks
      `/health` and that `/v1/models` refuses an unauthenticated call).
- [ ] The README quickstart (`pip install ollabridge`, `ollabridge start`)
      works as written on a clean machine.

## Never
- Publish from a branch other than `master`, or with failing gates.
- Ship credentials, `.env` files or local databases in the sdist (check the
  sdist file list).
