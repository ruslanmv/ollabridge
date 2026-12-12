# Changelog

All notable user-visible changes to OllaBridge. Versions follow [Semantic Versioning](https://semver.org/); before 1.0 a minor version may change behaviour.

## [0.2.0]

### Security (behaviour changes; please read before upgrading)
- **Admin, pairing and cloud-link routes now require credentials.** `/admin/cloud/*`, pairing management (`/pair/generate`, `/pair/devices`, `/pair/revoke`) and `/admin/connection-info` need the gateway's admin credentials; a paired app gets 403. Before, they answered without a key on the default `0.0.0.0` bind. The dashboard sends the stored key and asks for it once if refused.
- **World-state and motion routes require an API key.** Apps that call them must now send the key.
- **The published default key (`dev-key-change-me`) only works from the same machine.** Set your own `API_KEYS` to call the gateway from another machine.
- `/admin/connection-info` no longer returns the full API key.

### Added
- **Streaming through the cloud relay.** Devices that advertise streaming send answers token by token (`delta`/`done` frames, standard SSE to the app); `x_*` extensions travel with the final frame. Gateways and nodes without streaming still answer, as one chunk.
- **Benchmarks and privacy check** (`benchmarks/`): gateway overhead against a fake or real Ollama, and a canary check that no prompt reaches a log, database or outbound connection in local mode (runs in CI). Results: [docs/BENCHMARKS.md](docs/BENCHMARKS.md).
- **Clean-install evidence and CI:** fresh installs on Python 3.10–3.12 from PyPI and source, pinned dependencies (`constraints/ci-constraints.txt`), a wheel install check, and [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md).
- **Try-it guide and install-report form** for independent testers: [docs/TRY_IT.md](docs/TRY_IT.md).
- A fake Ollama for end-to-end tests.

### Changed
- **About 3× faster request path:** a pooled Ollama HTTP client, cheaper SQLite writes (WAL, off the event loop) and pure ASGI middleware. Median time through the gateway 16.0 → 6.1 ms with an instant fake model; 8 concurrent requests 123 → 41 ms.

### Fixed
- `ollabridge start --port N` now sets the gateway's own port, so the cloud link shares models on any port.
- Usage history returned events recorded in the same instant in random order.
- Two tests depended on `curl` being installed.

## [0.1.9] and earlier
See the [GitHub releases](https://github.com/ruslanmv/ollabridge/releases).
