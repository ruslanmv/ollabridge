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
WORK="$(mktemp -d)"
SERVER_PID=""
cleanup() {
  # Only ever signal the server this script started (`kill 0` would hit the
  # whole process group).
  if [ -n "$SERVER_PID" ]; then kill "$SERVER_PID" 2>/dev/null || true; fi
  rm -rf "$WORK"
}
trap cleanup EXIT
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
# A free port of our own, so an OllaBridge already running on 11435 cannot
# answer the checks in place of the freshly installed one.
PORT="${PORT:-$(python -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')}"
ollabridge start --no-setup --no-open --port "$PORT" >"$WORK/server.log" 2>&1 &
SERVER_PID=$!
for _ in $(seq 1 60); do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "the installed server exited during startup:" >&2; tail -20 "$WORK/server.log" >&2; exit 1
  fi
  if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT/health', timeout=2)" 2>/dev/null; then
    break
  fi
  sleep 0.5
done
kill -0 "$SERVER_PID" 2>/dev/null || { echo "the installed server is not running" >&2; tail -20 "$WORK/server.log" >&2; exit 1; }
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
