<div align="center">

<img src="assets/logo.svg" alt="OllaBridge Logo" width="500"/>

# OllaBridge ⚡️

**Bring your own LLMs, devices, GPUs, and provider accounts.
Use them securely from anywhere through one OpenAI-compatible API.**

[![PyPI version](https://badge.fury.io/py/ollabridge.svg)](https://badge.fury.io/py/ollabridge)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)

[Quick Start](#-60-second-start) • [The Dashboard](#%EF%B8%8F-the-dashboard) • [Why OllaBridge](#-why-teams-choose-ollabridge) • [Local vs Cloud vs Enterprise](#-local-vs-cloud-vs-enterprise) • [Docs](#-documentation)

<img src="docs/assets/screenshots/dashboard.png" alt="OllaBridge Dashboard — live routing control tower" width="100%"/>

*The OllaBridge control tower: your models, devices, providers, and cloud relay — live, in one place.*

</div>

---

## 🎯 What is OllaBridge?

> **One gateway. All your LLMs. Everywhere.**

OllaBridge turns your PC into a **private, OpenAI-compatible LLM provider in ~60 seconds** — and grows with you into a hybrid control plane for every model you can reach: local Ollama, remote GPUs, your team's workstations, and your own OpenAI/Anthropic/Gemini accounts.

**The problem:** your models live everywhere (laptop, cloud GPU, gaming PC, hosted APIs), and every app needs a different endpoint, key, and config.

**The OllaBridge answer:** apps connect to **one URL with one key**. OllaBridge routes each request to the right compute — and can always tell you exactly where it went.

```mermaid
graph TB
    A[Your Apps] -->|OpenAI SDK| B[OllaBridge<br/>Control Plane]

    B -->|Auto Routes| C[Local Laptop<br/>llama3.1]
    B -->|Auto Routes| D[Free GPU Cloud<br/>deepseek-r1]
    B -->|Auto Routes| E[Remote Workstation<br/>mixtral]

    C -.->|Dials Out| B
    D -.->|Dials Out| B
    E -.->|Dials Out| B

    style B fill:#6366f1,stroke:#4f46e5,stroke-width:3px,color:#fff
    style A fill:#10b981,stroke:#059669,stroke-width:2px,color:#fff
    style C fill:#8b5cf6,stroke:#7c3aed,stroke-width:2px,color:#fff
    style D fill:#ec4899,stroke:#db2777,stroke-width:2px,color:#fff
    style E fill:#f59e0b,stroke:#d97706,stroke-width:2px,color:#fff
```

**Key innovation:** compute nodes **dial out** to your gateway over outbound WebSockets. No port forwarding, no VPN, no config hell — your gaming PC at home can serve your laptop at a coffee shop.

---

## ⚡ 60-Second Start

```bash
pip install ollabridge
ollabridge start
```

That's it — Ollama is installed if needed, a model is pulled, an API key is generated, and your OpenAI-compatible endpoint is live at `http://localhost:11435/v1`.

Building from source? Two commands give you the full product, backend **and** dashboard:

```bash
make install      # backend + frontend into .venv (never touches system Python)
make run          # gateway + dashboard at http://localhost:11435/ui
```

Then point any OpenAI SDK at it:

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:11435/v1",
    api_key="sk-ollabridge-...",   # printed at startup
)

print(client.chat.completions.create(
    model="llama3.1",
    messages=[{"role": "user", "content": "Hello!"}],
).choices[0].message.content)
```

Works out of the box with the OpenAI SDK, LangChain, Node.js, cURL — anything that speaks the OpenAI API. More in **[docs/EXAMPLES.md](docs/EXAMPLES.md)**.

---

## 🖥️ The Dashboard

A real-time command center for your entire LLM infrastructure — models, sources, devices, and the cloud relay, all visualized live at **`http://localhost:11435/ui`**.

### 🎛️ Share exactly what you choose — per model

Every model gets its own independent switches: **This PC · Cloud · per-app allow-lists · Routing**. Nothing leaves your machine until you flip a switch, and the *Published to OllaBridge Cloud* panel always shows precisely what your paired apps can see — no surprises, no hidden catalog.

<img src="docs/assets/screenshots/models-access.png" alt="Models &amp; Access — per-model sharing controls: This PC, LAN, Cloud, allowed apps, routing" width="100%"/>

<div align="center">

*One model published to the cloud and scoped to a single app — the others stay private to this PC. Safe by default, opt-in by design.*

</div>

### 🔌 Every AI account in one hub

Connect **OpenAI, Anthropic, Google Gemini, IBM watsonx.ai, Azure OpenAI, AWS Bedrock, Groq, Mistral** and more — 13 providers plus any OpenAI-compatible endpoint, Open WebUI and your own CPU cluster — with one uniform **add → test → rotate → remove** flow. Keys are encrypted at rest, stored on *your* machine, and never echoed back. New sources start local-only, private, and routing-off.

<img src="docs/assets/screenshots/sources-hub.png" alt="External Sources hub: a connected Hugging Face source with its key hidden, and the sources still available to add, including OpenAI, Anthropic and Google Gemini" width="100%"/>

<div align="center">

*Sources are peers, not modes — local Ollama and enterprise APIs side by side, each with its own keys, models, and sharing scope.*

</div>

### 📥 Get models — search, download, use

Installing a model no longer needs a terminal. **Model Inventory → Get models** opens a drawer that searches the **Ollama library** and **Hugging Face** (GGUF builds that Ollama installs directly), shows the download size of every version, and downloads into your local Ollama with live progress, speed and time left.

<img src="docs/assets/screenshots/get-models-button.png" alt="Model Inventory header with the Get models button next to refresh and settings" width="100%"/>

<img src="docs/assets/screenshots/get-models.png" alt="Get models drawer — Ollama library search for qwen2.5 with every size, its download size and a Download button" width="100%"/>

<div align="center">

*Search, pick a size, download. What you already have is marked Installed.*

</div>

| Download with live progress | Hugging Face GGUF builds |
|---|---|
| <img src="docs/assets/screenshots/get-models-download.png" alt="A download in progress — progress ring, shimmering bar, speed and time left, with a Cancel button"/> | <img src="docs/assets/screenshots/get-models-huggingface.png" alt="Hugging Face tab — the quantizations of a GGUF repository with sizes, and a finished download marked Installed, ready to use"/> |

- **Downloads keep going when you close the drawer.** They run in the gateway; reopen the drawer to see progress, cancel, or resume. A finished model is listed in Model Inventory and routable through `/v1/chat/completions` right away.
- **For this PC is off until you turn it on.** Once on, it reads this machine's GPU and memory and lists the models that fit, most liked first, using [FitLab](https://github.com/ruslanmv/fitlab)'s public registry and fit estimate. Your hardware details never leave the machine.
- **Custom takes any reference Ollama can pull**, including a model on a private registry. It can also give an installed model a second name with a fixed context window (what a two-line Modelfile does), with no second download.

See [Get models: search and download](docs/LOCAL_CATALOG.md#get-models-search-and-download).

### 🧬 Build a model — a copy sized for your machine

A model that is too big for your memory with its default context window often loads fine with a smaller one. **Model Inventory → Build a model** makes a copy of a model you already have, with the context window you pick. A copy shares the original's files, so there is no download and no extra disk space.

<img src="docs/assets/screenshots/build-model-result.jpg" alt="Build a model wizard, last step: the copy loads on this machine, with its context window, memory use and load time" width="100%"/>

<div align="center">

*Pick a model, pick a context size, and see whether the copy loads here.*

</div>

- **Three steps.** Pick a model, pick a context size, press **Create and test**. The name is made for you (`my-model-8k`); you can change it.
- **"Loads here" is measured, not guessed.** OllaBridge loads the model once and records whether it fit, how much memory it used and how much of that was on the GPU. When it does not fit, the wizard offers the next smaller size.
- **Originals are safe.** Only a copy can be removed from this table; removing a copy never touches the original's files.

See [Build a model](docs/LOCAL_CATALOG.md#build-a-model-copies-with-their-own-context-window).

### 🤗 Hugging Face here, and on Cloud if you want it

Your Hugging Face key stays on this PC. If the gateway is paired with an OllaBridge Cloud that offers a personal Hugging Face connection, the Hugging Face source card shows where things stand there and gives you one button: **Also connect on Cloud**. It opens the Cloud's page in your browser, where you sign in to Hugging Face for the Cloud. Nothing is copied from this PC, and each connection can be removed without touching the other.

<img src="docs/assets/screenshots/sources-hf-cloud.png" alt="Sources page: the Hugging Face card with a row reading Not connected on Cloud and an Also connect on Cloud button" width="100%"/>

| Not connected on Cloud yet | Connected on Cloud too |
|---|---|
| <img src="docs/assets/screenshots/sources-hf-cloud-connect.png" alt="Hugging Face source card: Not connected on Cloud, with the Also connect on Cloud button and a note that the key saved here stays on this PC"/> | <img src="docs/assets/screenshots/sources-hf-cloud-connected.png" alt="Hugging Face source card: Also connected on Cloud, with a Manage on Cloud button"/> |

<div align="center">

*The card shows this row only when the gateway is paired and the Cloud offers the feature. Screenshots are from a local demo Cloud, so the address reads `localhost:8765`. Details: [docs/CLOUD.md](docs/CLOUD.md#hugging-face-also-connect-on-cloud).*

</div>

### 📊 Know what every model uses

**Usage** shows tokens, requests and estimated cost per model and per day, from the gateway's own records. Only numbers are stored, never your prompts or answers. Models that run on your PC are marked Local, with no per-token charge. See the [usage guide](docs/USAGE_GUIDE.md).

<img src="docs/assets/screenshots/usage.png" alt="Usage and Cost page: 480 total tokens, a tokens-per-day chart split by model, and a table of three models with input, output, requests and cost" width="100%"/>

### ⏱️ Rate limits that wait instead of fail

A provider that rate-limits you no longer breaks a long agent run. **Settings → Rate limits** paces calls per provider (requests per minute, calls at once), and on a rate-limit answer either fails fast or waits and retries with backoff, honouring `Retry-After`, with a cooldown so the provider is not hammered. An optional limit on OllaBridge's own clients sits beside it. Everything is off until you set it, and applies without a restart. See [Rate limits](docs/CONFIGURATION.md#rate-limits).

### ☁️ Pair once, reach your models anywhere

| Cloud Relay | Device Pairing |
|---|---|
| <img src="docs/assets/screenshots/cloud.png" alt="Cloud Relay page — live connection, shared models, device identity"/> | <img src="docs/assets/screenshots/pairing.png" alt="Pairing page — link devices with short codes"/> |

| Model Inventory | Local Runtimes |
|---|---|
| <img src="docs/assets/screenshots/models.png" alt="Model Inventory: the installed Ollama models, model copies with Test and Copy, and the Get models button"/> | <img src="docs/assets/screenshots/runtimes.png" alt="Local Runtimes — Ollama and HomePilot execution backends with per-runtime enable toggles"/> |

<details>
<summary>More screens: Settings</summary>

<img src="docs/assets/screenshots/settings.png" alt="Settings page: authentication mode, gateway and HomePilot configuration" width="100%"/>

</details>

<div align="center">

*Screenshots use a demo setup: sample models, a placeholder key and a local test Cloud.*

</div>

```bash
# Install frontend dependencies
make ui-install

# Development (hot-reload, proxied to OllaBridge API)
make ui-dev

# Production build (served at /ui when gateway is running)
make ui-build
```

Once built, the dashboard is served at **`http://localhost:11435/ui`** whenever the gateway runs. React 19 + TypeScript + Vite, TanStack Query live polling, Framer Motion animation.

<p align="center">
  <img src="assets/dashboard-tower.svg" alt="OllaBridge Dashboard – Broadcast Tower" width="720" />
</p>

---

## 🚀 Why Teams Choose OllaBridge

| | |
|---|---|
| 🔒 **Local-first by default** | No cloud login, no telemetry, no prompt logging. Prompts, responses, and keys stay on your machine unless *you* decide otherwise. |
| 🎛️ **Per-model sharing controls** | Decide model by model what's visible where — this PC, the cloud, a specific app. Publishing is explicit, scoped, and always inspectable. |
| 🎯 **One source of truth** | Every app, every device, one OpenAI-compatible URL. Models can move between machines — your code never changes. |
| 🌍 **Any GPU, anywhere** | Nodes dial out — add a gaming PC, a Colab notebook, or a fleet of cloud GPUs in one command each. See [docs/SCALING.md](docs/SCALING.md). |
| 🔑 **Secure BYOK provider hub** | Bring your own OpenAI, Anthropic, Gemini, Groq, Bedrock, Mistral keys and more — encrypted at rest, redacted everywhere, routed across your authorized devices and workspaces. See [docs/PROVIDER_KEYS.md](docs/PROVIDER_KEYS.md). |
| ☁️ **Optional cloud relay** | `ollabridge login` pairs your device with OllaBridge Cloud so your models are reachable from anywhere — metadata-only sync, verifiable end to end. |
| 🧭 **Enterprise-grade trust** | `ollabridge doctor` verifies every link in the chain. Request tracing, policy routing, RBAC interfaces, audit posture — built in, documented, tested. See [docs/ENTERPRISE.md](docs/ENTERPRISE.md). |

---

## 🧭 Local vs Cloud vs Enterprise

OllaBridge is **local-first**. Cloud is optional. Enterprise builds on both.

| Mode | What runs | What leaves your machine | How to enable |
|---|---|---|---|
| **Local** (default) | OpenAI-compatible gateway on `localhost:11435` | Nothing. No cloud login, no telemetry, no prompt logging. | `ollabridge start` |
| **Cloud** (optional) | Local gateway + outbound relay to OllaBridge Cloud | Metadata only by default: device status, model names, routing profiles, health metrics. Never prompts, responses, or provider keys. | `ollabridge login` |
| **Enterprise** | Cloud orgs, fleet enrollment, shared policies | Same metadata rules, org-scoped; bootstrap tokens for fleet provisioning | See [docs/ENTERPRISE.md](docs/ENTERPRISE.md) |

```bash
ollabridge start          # local only — no cloud required
ollabridge login          # optional: pair with OllaBridge Cloud
ollabridge sync status    # see exactly what syncs (and what never does)
ollabridge sync disable   # turn all cloud sync off
ollabridge logout         # unpair and delete credentials
```

**The privacy contract** ([docs/PRIVACY.md](docs/PRIVACY.md), [docs/CLOUD_SYNC.md](docs/CLOUD_SYNC.md)): prompt content, conversation history, provider API keys, RAG documents, and persona memory are **never** synced unless you explicitly enable each one — and they are all off by default.

---

## 🩺 Trust, Verified — `ollabridge doctor`

You should never have to *hope* your AI infrastructure works. Verify it:

```bash
ollabridge doctor             # all checks, human-readable or --json
ollabridge doctor relay       # WSS connect, register, ping/pong, reconnect
ollabridge doctor e2e         # full request path with latency breakdown
ollabridge doctor security    # secrets at rest, permissions, auth, CORS
```

```
Relay:
  ✅ WSS connection established — wss://app.ollabridge.com/relay/connect
  ✅ Device registered — hello accepted
  ✅ Model list sent — 1 models
  ✅ Ping/pong — app-level heartbeat OK
  ✅ Reconnect test — second connection accepted
```

Every request carries a `request_id` (`X-Request-ID`), and the trace store records **routing metadata only — never prompt content**:

```bash
ollabridge traces list        # which model answered, was cloud used, latency
ollabridge route explain coding   # which backend WOULD serve this alias, and why
```

Policy aliases (`local-private`, `fast`, `cheap`, `best`, `coding`, …) are explicit and explainable — `local-private` is fail-closed: local devices only, no external providers, no relay, no prompt logging. Details: [docs/RELAY_VERIFICATION.md](docs/RELAY_VERIFICATION.md).

---

## 🔑 BYOK Providers

Secure BYOK routing across your authorized devices and workspaces — keys encrypted at rest (`OLLA_SECRET`), never printed, never synced by default:

```bash
ollabridge providers add anthropic     # choose: local-only / cloud vault / org vault
ollabridge providers test anthropic    # validates the key — no tokens spent
ollabridge providers rotate anthropic  # replace key, stamp rotation time
ollabridge providers list              # keys always redacted
```

Supported: **OpenAI, Anthropic, Gemini, Azure OpenAI, AWS Bedrock, Groq, OpenRouter, Hugging Face, DeepSeek, Mistral, Together, Fireworks**, plus any generic OpenAI-compatible endpoint. Free-tier alias routing (`free-best`, `free-fast`) via the [Providers Hub](docs/PROVIDERS_HUB.md).

---

## 🏗️ Architecture

<p align="center">
  <img src="assets/diagrams/architecture.svg" alt="OllaBridge end-to-end architecture: local gateway, Providers Hub, Hugging Face Inference Providers, and OllaBridge Cloud" width="100%" />
</p>

- **Gateway (control plane)** — FastAPI server exposing `/v1/*`, the dashboard, and admin APIs
- **Nodes (compute plane)** — Ollama/HomePilot/provider adapters that dial out over WebSockets
- **Cloud relay (optional)** — outbound-only WSS bridge so your devices are reachable from anywhere, tenant-isolated per account

Deep dives: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) • [docs/SCALING.md](docs/SCALING.md) • [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md)

---

## 🤖 AI-Agent Native

OllaBridge ships an **MCP server** so AI agents can manage your infrastructure — create enrollment tokens, list runtimes, check health — through the Model Context Protocol:

```bash
ollabridge-mcp        # stdio MCP server for Claude Desktop, IDEs, agents
```

See [docs/MCP.md](docs/MCP.md).

---

## 📚 Documentation

| Getting started | Operations | Security & Enterprise |
|---|---|---|
| [Quickstart](docs/QUICKSTART.md) | [CLI Reference](docs/CLI.md) | [Security Policy](docs/SECURITY.md) |
| [Tutorial](docs/TUTORIAL.md) | [API Reference](docs/API.md) | [Privacy](docs/PRIVACY.md) |
| [Examples (SDKs, LangChain, cURL)](docs/EXAMPLES.md) | [Configuration & Auth](docs/CONFIGURATION.md) | [Threat Model](docs/THREAT_MODEL.md) |
| [Install Guide](INSTALL.md) | [Scaling & Public Access](docs/SCALING.md) | [Deployment Hardening](docs/DEPLOYMENT_HARDENING.md) |
| [Setting up AI sources (step by step)](docs/SOURCES_SETUP.md) | | |
| | [Relay Verification](docs/RELAY_VERIFICATION.md) | [Enterprise Architecture & RBAC](docs/ENTERPRISE.md) |
| | [Cloud Sync](docs/CLOUD_SYNC.md) | [Provider Keys (BYOK)](docs/PROVIDER_KEYS.md) |
| | [Providers Hub](docs/PROVIDERS_HUB.md) | [Enterprise Readiness Audit](docs/AUDIT_ENTERPRISE_READINESS.md) |
| | [HomePilot Integration](docs/HOMEPILOT.md) | [Enterprise Roadmap](docs/ROADMAP_ENTERPRISE.md) |
| | [MCP / AI Agents](docs/MCP.md) | [Avatar Bridge](docs/AVATAR_BRIDGE.md) |
| | [Local Model Catalog](docs/LOCAL_CATALOG.md) | |

---

## 🗺️ Roadmap

- [x] Control plane + dial-out node architecture (no port forwarding)
- [x] Web dashboard (Broadcast Tower visualization)
- [x] Optional cloud pairing + relay with end-to-end verification (`doctor relay`, `doctor e2e`)
- [x] Explicit, metadata-only cloud sync with privacy-first defaults
- [x] BYOK provider hub with encrypted key storage, rotation, and redaction
- [x] Policy routing with explainable aliases (`route explain`)
- [x] Request tracing without prompt content
- [x] Multi-provider free-tier routing (score-based selection)
- [x] HomePilot persona integration • MCP server for AI agents
- [ ] 🚧 Cloud encrypted vault & organization vault APIs
- [ ] 🚧 Relay streaming (`delta`/`done` frames end to end)
- [ ] 🚧 Prometheus metrics • more runtimes (vLLM, llama.cpp, LM Studio)

Full phased plan with shipped/planned status: [docs/ROADMAP_ENTERPRISE.md](docs/ROADMAP_ENTERPRISE.md)

---

## 🤝 Contributing

We welcome contributions! Areas we'd love help with: runtime adapters (vLLM, llama.cpp), monitoring/metrics, security reviews, docs.

1. Fork the repo
2. Create a branch (`git checkout -b feature/amazing`)
3. Make your changes and add tests (`make install-dev && make test`)
4. Submit a PR

---

## 📄 License

Apache License 2.0 — see [LICENSE](LICENSE)

## 🙏 Built With

[FastAPI](https://fastapi.tiangolo.com/) • [Ollama](https://ollama.ai/) • [WebSockets](https://websockets.readthedocs.io/) • [SQLModel](https://sqlmodel.tiangolo.com/) • [React](https://react.dev/) + [Vite](https://vitejs.dev/)

## 💬 Support

📖 [Documentation](docs/) • 🐛 [Report a Bug](https://github.com/ruslanmv/ollabridge/issues) • 💡 [Request a Feature](https://github.com/ruslanmv/ollabridge/issues) • 💬 [Discussions](https://github.com/ruslanmv/ollabridge/discussions)

## 🌟 Star History

If OllaBridge helped you, give it a star! ⭐

---

## Compatible with HomePilot

<p align="center">
  <a href="https://github.com/ruslanmv/HomePilot">
    <img src="assets/homepilot-logo.svg" alt="HomePilot" width="300" />
  </a>
</p>

OllaBridge is the recommended gateway for [HomePilot](https://github.com/ruslanmv/HomePilot) personas. Route `persona:*` and `personality:*` models to HomePilot while serving local LLMs via Ollama — all through a single OpenAI-compatible endpoint. Setup: [docs/HOMEPILOT.md](docs/HOMEPILOT.md).

It also relays the **avatar session**: [3D Avatar Chatbot](https://github.com/ruslanmv/3D-Avatar-Chatbot) opens one socket to OllaBridge and reaches HomePilot through it — locally as a straight proxy, and through Cloud over the relay link to your own machine. The browser presents OllaBridge's credential and never holds HomePilot's, and there is nothing to configure beyond enabling HomePilot. See [docs/AVATAR_BRIDGE.md](docs/AVATAR_BRIDGE.md) for the whole workflow.

<p align="center">
  <img src="assets/ollabridge-architecture.svg" alt="OllaBridge Architecture" width="800" />
</p>

Connect [3D Avatar Chatbot](https://github.com/ruslanmv/3D-Avatar-Chatbot) for an immersive VR persona experience with lip sync, gestures, and voice.

<p align="center">
  <img src="assets/3d-avatar-pipeline.svg" alt="3D Avatar + HomePilot Pipeline" width="800" />
</p>

---

<div align="center">

**Made with ❤️ for the local-first AI community**

**Stop paying cloud tokens. Use your own compute.**

</div>
