# Changelog

All notable user-visible changes to OllaBridge. Versions follow [Semantic Versioning](https://semver.org/); before 1.0 a minor version may change behaviour.

## [Unreleased]

### Added
- Optional bound chat execution and `route explain --binding` for explicitly approved local or hosted targets. Attempt receipts exclude message content.
- **"Also connect on Cloud" on the Hugging Face source card.** When this gateway is paired with an OllaBridge Cloud that offers a personal Hugging Face connection, the card shows whether Hugging Face is connected there and opens the Cloud's page to connect, reconnect or manage it. The Cloud asks you to sign in to Hugging Face separately; the key saved on this PC is never sent. Nothing shows when the gateway is not paired or the Cloud does not have the feature. New admin route: `GET /admin/cloud/huggingface`. See [docs/CLOUD.md](docs/CLOUD.md#hugging-face-also-connect-on-cloud).
- **README refreshed.** The dashboard screenshots are retaken from the current UI, the Usage page has its own section, and a table pointed at an image that was never added is fixed. `scripts/capture_screenshots.py` follows the current sidebar.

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
