"""BYOK provider metadata: catalog, storage modes, and ``providers.yaml``.

Secure BYOK routing across your authorized devices and workspaces:

* ``providers.yaml`` stores **metadata only** — provider name, kind, storage
  mode, base URL, rotation timestamps. It never contains an API key.
* The key itself lives in the encrypted :class:`SecretStore`
  (``~/.ollabridge/secrets.enc``) or, when the user explicitly opts in and
  the paired cloud supports it, in the cloud encrypted vault.

Storage modes:

* ``local_only``               — safest; key never leaves this device.
* ``cloud_encrypted_vault``    — usable from the user's paired devices
  (requires cloud login + ``provider_secrets_cloud_vault: true`` in sync.yaml).
* ``organization_vault``       — usable by the team according to org policy
  (enterprise; requires an org-enabled cloud).

Until the paired cloud exposes a vault API, modes 2 and 3 keep the secret
local and record the *intent* — nothing is uploaded silently.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from ollabridge.addons.providers.adapters.watsonx import (
    WATSONX_API_VERSION as _WATSONX_API_VERSION,
)
from ollabridge.core import paths

StorageMode = Literal["local_only", "cloud_encrypted_vault", "organization_vault"]

#: Extra field holding a source's additional request headers, one per line.
HEADERS_FIELD = "headers"

#: Extra field holding where a source answers decision requests (a state and
#: typed questions): a path under its base URL, or a full URL. Empty for a
#: source that hosts no decision models.
DECISION_FIELD = "decision_path"

STORAGE_MODES: tuple[StorageMode, ...] = (
    "local_only",
    "cloud_encrypted_vault",
    "organization_vault",
)


class ExtraField(BaseModel):
    """One provider-specific config field beyond api_key / base_url.

    watsonx, for instance, cannot answer a chat request without a project
    id. These are *not* secrets — they are identifiers — so they live in
    ``providers.yaml`` next to the rest of a source's metadata, never in
    the SecretStore. ``env_var`` names the environment variable that acts
    as a fallback when nothing has been configured for the source.
    """

    name: str
    label: str
    required: bool = False
    env_var: str = ""
    placeholder: str = ""
    help: str = ""
    # How the form edits the value. "headers" is a name/value row editor
    # whose value is stored as one ``Name: value`` per line.
    widget: Literal["text", "headers"] = "text"
    # Optional settings most sources never need: the form keeps them behind
    # a disclosure, collapsed until the user opens it.
    advanced: bool = False


#: Where a source answers decision requests. Declared on the generic kind, and
#: offered on any OpenAI-compatible source that points at the user's own server
#: (see ``fields_for_record``).
_DECISION_EXTRA = ExtraField(
    name=DECISION_FIELD,
    label="Decision endpoint",
    advanced=True,
    placeholder="/classify",
    help="Only for a server that hosts decision models (classifiers that answer "
    "typed questions with probabilities). The path under the base URL, or a full "
    "URL, that takes a state and questions. Decision requests for this source's "
    "models are sent there.",
)


class ProviderSpec(BaseModel):
    """Static catalog entry for a supported provider."""

    name: str
    label: str
    env_var: str
    key_prefix: str = ""  # informational; used for sanity warnings only
    base_url: str = ""
    models_path: str = "/models"  # OpenAI-style listing for health checks
    openai_compatible: bool = True
    notes: str = ""
    # Extra provider-specific config fields the UI should prompt for, beyond
    # the generic api_key/base_url (e.g. watsonx needs a project_id).
    extra_fields: list[ExtraField] = Field(default_factory=list)


PROVIDER_CATALOG: dict[str, ProviderSpec] = {
    spec.name: spec
    for spec in [
        ProviderSpec(
            name="openai",
            label="OpenAI",
            env_var="OPENAI_API_KEY",
            key_prefix="sk-",
            base_url="https://api.openai.com/v1",
        ),
        ProviderSpec(
            name="anthropic",
            label="Anthropic",
            env_var="ANTHROPIC_API_KEY",
            key_prefix="sk-ant-",
            base_url="https://api.anthropic.com/v1",
            openai_compatible=False,
            models_path="/models",
        ),
        ProviderSpec(
            name="gemini",
            label="Google Gemini",
            env_var="GEMINI_API_KEY",
            key_prefix="AIza",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            notes="OpenAI-compatible endpoint",
        ),
        ProviderSpec(
            name="azure-openai",
            label="Azure OpenAI",
            env_var="AZURE_OPENAI_API_KEY",
            base_url="",
            notes="base_url required: https://<resource>.openai.azure.com",
        ),
        ProviderSpec(
            name="bedrock",
            label="AWS Bedrock",
            env_var="AWS_BEARER_TOKEN_BEDROCK",
            base_url="",
            openai_compatible=False,
            notes="region-specific endpoint; IAM credentials also supported via AWS env",
        ),
        ProviderSpec(
            name="watsonx",
            label="IBM watsonx.ai",
            env_var="WATSONX_API_KEY",
            base_url="https://us-south.ml.cloud.ibm.com",
            openai_compatible=False,
            # Credential probe only — the real catalog listing (paginated and
            # filtered to chat models) lives in the watsonx adapter, which
            # owns WATSONX_API_VERSION so the two cannot drift apart.
            models_path=f"/ml/v1/foundation_model_specs?version={_WATSONX_API_VERSION}",
            notes="IBM watsonx.ai foundation models. Requires a project_id (or "
            "space_id) and a region base URL.",
            extra_fields=[
                ExtraField(
                    name="project_id",
                    label="Project ID",
                    required=True,
                    env_var="WATSONX_PROJECT_ID",
                    placeholder="2762997c-30dd-4b93-ad9f-dc6bbb5a343c",
                    help="watsonx.ai project id — Manage → General → Project ID. "
                    "Every chat request is scoped to it.",
                ),
                ExtraField(
                    name="space_id",
                    label="Deployment Space ID",
                    env_var="WATSONX_SPACE_ID",
                    help="Use a deployment space instead of a project. "
                    "The project id wins when both are set.",
                ),
            ],
        ),
        ProviderSpec(
            name="groq",
            label="Groq",
            env_var="GROQ_API_KEY",
            key_prefix="gsk_",
            base_url="https://api.groq.com/openai/v1",
        ),
        ProviderSpec(
            name="openrouter",
            label="OpenRouter",
            env_var="OPENROUTER_API_KEY",
            key_prefix="sk-or-",
            base_url="https://openrouter.ai/api/v1",
        ),
        ProviderSpec(
            name="huggingface",
            label="Hugging Face",
            env_var="HUGGINGFACE_API_KEY",
            key_prefix="hf_",
            base_url="https://router.huggingface.co/v1",
        ),
        ProviderSpec(
            name="deepseek",
            label="DeepSeek",
            env_var="DEEPSEEK_API_KEY",
            key_prefix="sk-",
            base_url="https://api.deepseek.com/v1",
        ),
        ProviderSpec(
            name="mistral",
            label="Mistral",
            env_var="MISTRAL_API_KEY",
            base_url="https://api.mistral.ai/v1",
        ),
        ProviderSpec(
            name="together",
            label="Together AI",
            env_var="TOGETHER_API_KEY",
            base_url="https://api.together.xyz/v1",
        ),
        ProviderSpec(
            name="fireworks",
            label="Fireworks AI",
            env_var="FIREWORKS_API_KEY",
            base_url="https://api.fireworks.ai/inference/v1",
        ),
        ProviderSpec(
            name="custom",
            label="Generic OpenAI-compatible",
            env_var="CUSTOM_LLM_API_KEY",
            base_url="",
            notes="set base_url to any OpenAI-compatible endpoint",
            extra_fields=[
                ExtraField(
                    name=HEADERS_FIELD,
                    label="Custom headers",
                    widget="headers",
                    advanced=True,
                    placeholder="x-client-app-id: ollabridge\nx-user: you@example.com",
                    help="Sent with every request, for identity or attribution "
                    "headers the provider asks for. Stored in plain text — never "
                    "put a key or token here.",
                ),
                _DECISION_EXTRA,
            ],
        ),
        ProviderSpec(
            name="cpu-shard",
            label="CPU Shard LLM (your CPU cluster)",
            env_var="CPU_SHARD_API_KEY",
            base_url="",
            models_path="/v1/models",
            notes="One open model split across your own CPU hosts "
            "(https://github.com/ruslanmv/cpu-shard-llm). Set base_url to the "
            "cluster's API (e.g. https://<owner>-cpu-shard-pipe-0.hf.space) and the "
            "key to its CPU_MESH_API_KEY; restart, then use model cpu-shard.",
        ),
        ProviderSpec(
            name="open_webui",
            label="Open WebUI (compatible)",
            env_var="OPEN_WEBUI_API_KEY",
            key_prefix="sk-",
            base_url="",
            models_path="/v1/models",
            openai_compatible=True,
            notes="Any Open WebUI-compatible server. Set base_url to the server's "
            "/api root (e.g. https://<host>/api); models are discovered "
            "dynamically and namespaced <prefix>/<model-id>. No vendor lock-in.",
        ),
    ]
}


SharingMode = Literal["private", "account", "workspace", "organization"]


class ProviderRecord(BaseModel):
    """One configured source in ``providers.yaml`` (metadata, never secrets).

    Safe-by-default policy (see docs/UX_EXTERNAL_SOURCES.md): a new source is
    local-only, private to this computer, and excluded from automatic routing
    until the user explicitly opts in.
    """

    name: str
    kind: str = ""  # catalog name; equals `name` unless a custom instance
    display_name: str = ""  # user-facing label, e.g. "Personal OpenAI"
    storage_mode: StorageMode = "local_only"
    base_url: str = ""
    default_model: str = ""  # used when the request doesn't pin a model
    enabled: bool = True
    allow_routing: bool = False  # may the routing engine pick this source?
    sharing: SharingMode = "private"
    created_at: str | None = None
    rotated_at: str | None = None
    last_test_ok: bool | None = None
    last_test_at: str | None = None
    vault_synced: bool = False  # true only after an explicit, successful vault push
    # Provider-specific non-secret config declared by the catalog's
    # ``extra_fields`` — e.g. the watsonx project id. Metadata, so it
    # belongs here rather than in the SecretStore.
    extra: dict[str, str] = Field(default_factory=dict)


class ProvidersFile(BaseModel):
    providers: list[ProviderRecord] = Field(default_factory=list)


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load_providers(path: Path | None = None) -> list[ProviderRecord]:
    p = path or paths.providers_file()
    if not p.exists():
        return []
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    if not isinstance(raw, dict):
        return []
    return ProvidersFile.model_validate(raw).providers


def save_providers(records: list[ProviderRecord], path: Path | None = None) -> Path:
    p = path or paths.providers_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# OllaBridge provider metadata. SECRETS ARE NEVER STORED IN THIS FILE.\n"
        "# Keys live in ~/.ollabridge/secrets.enc (encrypted when OLLA_SECRET is set).\n"
    )
    payload = ProvidersFile(providers=records).model_dump()
    p.write_text(header + yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    paths.tighten_permissions(p)
    return p


def get_record(
    name: str, records: list[ProviderRecord] | None = None
) -> ProviderRecord | None:
    for r in records if records is not None else load_providers():
        if r.name == name:
            return r
    return None


def upsert_record(record: ProviderRecord, path: Path | None = None) -> None:
    records = load_providers(path)
    records = [r for r in records if r.name != record.name]
    if record.created_at is None:
        record.created_at = _now()
    records.append(record)
    records.sort(key=lambda r: r.name)
    save_providers(records, path)


def remove_record(name: str, path: Path | None = None) -> bool:
    records = load_providers(path)
    kept = [r for r in records if r.name != name]
    if len(kept) == len(records):
        return False
    save_providers(kept, path)
    return True


# ── Provider-specific extra config (non-secret) ──────────────────────


def extra_fields_for(kind: str) -> list[ExtraField]:
    """Extra config fields a provider kind needs beyond api_key / base_url."""
    spec = PROVIDER_CATALOG.get(kind)
    return list(spec.extra_fields) if spec else []


def fields_for_record(rec: ProviderRecord) -> list[ExtraField]:
    """The extra fields one configured source offers.

    The kind's own fields, plus the decision endpoint when the source is
    OpenAI-compatible and points at a server of the user's own choosing (its
    base URL is not the catalog's). A public provider at its usual address has
    no decision models to offer, so its form stays as short as it was; the same
    kind pointed at a self-hosted server gets the field.
    """
    kind = rec.kind or rec.name
    fields = extra_fields_for(kind)
    if any(f.name == DECISION_FIELD for f in fields):
        return fields
    spec = PROVIDER_CATALOG.get(kind)
    base = rec.base_url.strip().rstrip("/")
    if (
        spec
        and spec.openai_compatible
        and base
        and base != spec.base_url.strip().rstrip("/")
    ):
        fields.append(_DECISION_EXTRA)
    return fields


def get_extra(rec: ProviderRecord, field: str) -> str | None:
    """Resolve one extra field: the source's own value, then the env var.

    The env fallback keeps an exported ``WATSONX_PROJECT_ID`` working for
    a source that has never had one saved.
    """
    value = (rec.extra or {}).get(field, "").strip()
    if value:
        return value
    for spec in extra_fields_for(rec.kind or rec.name):
        if spec.name == field and spec.env_var:
            return os.environ.get(spec.env_var, "").strip() or None
    return None


def missing_extras(rec: ProviderRecord) -> list[str]:
    """Labels of required extra fields this source still has no value for."""
    return [
        spec.label
        for spec in extra_fields_for(rec.kind or rec.name)
        if spec.required and not get_extra(rec, spec.name)
    ]


# RFC 9110 field-name token characters.
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")

# Headers OllaBridge sets itself. A credential typed here would sit in
# providers.yaml in plain text, so the key field is the only way to send one.
_RESERVED_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "cookie",
        "content-type",
        "content-length",
        "host",
        "transfer-encoding",
        "connection",
    }
)


def parse_header_lines(text: str | None) -> dict[str, str]:
    """``Name: value`` lines → a header dict. Raises ValueError on a bad line.

    Provider docs often print the headers as JSON instead — ``"Name": "value",``
    lines, or a whole ``{...}`` object — and that is what gets pasted, so the
    quotes, trailing commas and braces are accepted too. Blank lines and ``#``
    comments are skipped. A later line for the same name (case-insensitively)
    replaces an earlier one, as in an HTTP client.
    """
    headers: dict[str, str] = {}
    for number, name, value in _header_entries(text):
        if not _HEADER_NAME.match(name):
            raise ValueError(
                f"header line {number} must look like 'Name: value'; "
                f"{name[:60]!r} is not a header name"
            )
        if name.lower() in _RESERVED_HEADERS:
            raise ValueError(
                f"header {name!r} cannot be set here; "
                "OllaBridge sets it (put an API key in the key field)"
            )
        if any(c in value for c in "\r\n\0"):
            raise ValueError(f"header {name!r} has a line break in its value")
        for existing in [k for k in headers if k.lower() == name.lower()]:
            headers.pop(existing)
        headers[name] = value
    return headers


def format_header_lines(headers: dict[str, str]) -> str:
    """The canonical ``Name: value`` text for *headers* — what gets stored."""
    return "\n".join(f"{name}: {value}" for name, value in headers.items())


def _header_entries(text: str | None) -> list[tuple[int, str, str]]:
    """``(line number, name, value)`` for each header in *text*."""
    body = (text or "").strip()
    if body.startswith("{") and body.endswith("}"):
        try:
            data = json.loads(body)
        except ValueError:
            data = None  # not one JSON object; read it line by line below
        if isinstance(data, dict):
            return [
                (number, str(k).strip(), "" if v is None else str(v).strip())
                for number, (k, v) in enumerate(data.items(), start=1)
            ]
    entries: list[tuple[int, str, str]] = []
    for number, raw in enumerate(body.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#") or line in ("{", "}", "},"):
            continue
        name, sep, value = line.partition(":")
        name, value = name.strip(), value.strip()
        if _is_quoted(name):  # JSON style: "Name": "value",
            name = name[1:-1].strip()
            value = value.removesuffix(",").strip()
            if _is_quoted(value):
                value = value[1:-1]
        if not sep or not name:
            raise ValueError(
                f"header line {number} must look like 'Name: value', got {line[:60]!r}"
            )
        entries.append((number, name, value))
    return entries


def _is_quoted(text: str) -> bool:
    return len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'"


def request_headers(rec: ProviderRecord) -> dict[str, str]:
    """The extra headers this source sends with every upstream request."""
    return parse_header_lines(get_extra(rec, HEADERS_FIELD))


def decision_url(rec: ProviderRecord) -> str | None:
    """Where this source answers decision requests, or None when it has no such endpoint.

    The saved value is a path under the source's base URL (``/classify``) or a
    full URL. Any source kind can carry one, so a hand-edited ``providers.yaml``
    works for kinds whose form does not offer the field.
    """
    value = (rec.extra or {}).get(DECISION_FIELD, "").strip()
    if not value:
        return None
    if value.lower().startswith(("http://", "https://")):
        return value
    base = rec.base_url.strip() or (
        PROVIDER_CATALOG[rec.kind or rec.name].base_url
        if (rec.kind or rec.name) in PROVIDER_CATALOG
        else ""
    )
    if not base:
        return None
    return f"{base.rstrip('/')}/{value.lstrip('/')}"


def apply_extras(rec: ProviderRecord, values: dict[str, str]) -> list[str]:
    """Set the declared extra fields on ``rec`` from ``values``, in place.

    Only fields the catalog declares for this kind are accepted, so an
    unexpected key can never be written into providers.yaml. An empty
    value clears the field. Returns the names actually changed.
    """
    declared = {spec.name for spec in fields_for_record(rec)}
    changed: list[str] = []
    extra = dict(rec.extra or {})
    for field, raw in values.items():
        if field not in declared:
            continue
        value = (raw or "").strip()
        if value:
            if extra.get(field) != value:
                changed.append(field)
            extra[field] = value
        elif field in extra:
            extra.pop(field)
            changed.append(field)
    rec.extra = extra
    return changed


def secret_key_for(name: str) -> str:
    """SecretStore key for a provider's API key."""
    return name


def env_key_for(name: str) -> str | None:
    spec = PROVIDER_CATALOG.get(name)
    if spec and os.environ.get(spec.env_var, "").strip():
        return os.environ[spec.env_var].strip()
    return None


def configured_provider_names(secret_store=None) -> set[str]:
    """Providers that have a usable credential (secret store or env var)."""
    configured: set[str] = set()
    store = secret_store
    if store is None:
        try:
            from ollabridge.addons.providers.secret_store import SecretStore

            store = SecretStore()
        except (ImportError, OSError, ValueError, TypeError, RuntimeError):
            store = None
    if store is not None:
        for rec in load_providers():
            if store.has(secret_key_for(rec.name)):
                configured.add(rec.name)
        # Legacy direct keys (e.g. "huggingface" stored by the HF connect flow)
        for key in getattr(store, "list_keys", list)():
            if key in PROVIDER_CATALOG:
                configured.add(key)
    for name, spec in PROVIDER_CATALOG.items():
        if os.environ.get(spec.env_var, "").strip():
            configured.add(name)
    return configured
