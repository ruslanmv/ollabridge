#!/usr/bin/env bash
# Clean-install check for OllaBridge (ECO-022).
#
# Installs OllaBridge into a brand-new virtualenv and proves the documented
# quickstart works without Ollama, cloud accounts or secrets:
#   - the package installs with no dependency conflicts (pip check)
#   - every console script starts (ollabridge, ollabridge-node, ollabridge-mcp)
#   - `ollabridge start --no-setup` serves /health, and /v1/models refuses an
#     unauthenticated caller
#
# Usage:
#   scripts/clean_install_check.sh pypi              # pip install ollabridge
#   scripts/clean_install_check.sh source            # pip install . (this checkout)
#   scripts/clean_install_check.sh dist/*.whl        # a built wheel
# Optional: CONSTRAINTS=constraints/ci-constraints.txt to pin dependencies.
set -euo pipefail

TARGET="${1:-source}"
PORT="${PORT:-11435}"
WORK="$(mktemp -d)"
trap 'kill "${SERVER_PID:-0}" 2>/dev/null || true; rm -rf "$WORK"' EXIT
export HOME="$WORK/home"; mkdir -p "$HOME"   # no user config leaks in

python3 -m venv "$WORK/venv"
# shellcheck disable=SC1091
. "$WORK/venv/bin/activate"
python -m pip install -q --upgrade pip
PIN=(); [ -n "${CONSTRAINTS:-}" ] && PIN=(-c "$CONSTRAINTS")
case "$TARGET" in
  pypi)   python -m pip install -q --no-cache-dir "${PIN[@]}" ollabridge ;;
  source) python -m pip install -q --no-cache-dir "${PIN[@]}" . ;;
  *)      python -m pip install -q --no-cache-dir "${PIN[@]}" "$TARGET" ;;
esac
echo "installed: $(python -m pip show ollabridge | grep ^Version) on $(python -V)"

python -m pip check
ollabridge --help >/dev/null
ollabridge-node --help >/dev/null
python -c "import ollabridge.mcp.server as m; assert callable(m.main)"
echo "console scripts: OK"

cd "$WORK"
ollabridge start --no-setup --no-open --port "$PORT" >"$WORK/server.log" 2>&1 &
SERVER_PID=$!
for _ in $(seq 1 60); do
  if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT/health', timeout=2)" 2>/dev/null; then
    break
  fi
  sleep 0.5
done
python - "$PORT" <<'PY'
import sys, urllib.error, urllib.request
port = sys.argv[1]
assert urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5).status == 200
try:
    urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=5)
    raise SystemExit("/v1/models answered without an API key")
except urllib.error.HTTPError as exc:
    assert exc.code == 401, exc.code
print("server: /health 200, unauthenticated /v1/models 401")
PY
echo "clean install check: PASS"
