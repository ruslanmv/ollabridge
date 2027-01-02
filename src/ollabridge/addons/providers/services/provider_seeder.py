"""
Provider seeder — creates adapter instances and registers them into the registry.

This is the main initialization entry point called from app startup.
"""

from __future__ import annotations

import inspect
import logging
import os
from pathlib import Path

from ollabridge.addons.providers.adapters.deepseek import DeepSeekAdapter

# Adapter imports
from ollabridge.addons.providers.adapters.gemini import GeminiAdapter
from ollabridge.addons.providers.adapters.groq import GroqAdapter
from ollabridge.addons.providers.adapters.huggingface import HuggingFaceAdapter
from ollabridge.addons.providers.adapters.ollama_bridge import OllamaBridgeAdapter
from ollabridge.addons.providers.adapters.open_webui import OpenWebUIAdapter
from ollabridge.addons.providers.adapters.openai_compatible import (
    OpenAICompatibleAdapter,
)
from ollabridge.addons.providers.adapters.openrouter import OpenRouterAdapter
from ollabridge.addons.providers.base import BaseProviderAdapter
from ollabridge.addons.providers.models import ProviderConfig
from ollabridge.addons.providers.registry import ProviderRegistry
from ollabridge.addons.providers.router import ProviderRouter
from ollabridge.addons.providers.services.provider_loader import (
    load_aliases,
    load_provider_seed,
)

logger = logging.getLogger(__name__)

# Map provider kind → adapter class
_ADAPTER_MAP: dict[str, type[BaseProviderAdapter]] = {
    "gemini": GeminiAdapter,
    "groq": GroqAdapter,
    "deepseek": DeepSeekAdapter,
    "openrouter": OpenRouterAdapter,
    "huggingface": HuggingFaceAdapter,
    "ollama_bridge": OllamaBridgeAdapter,
    "openai_compatible": OpenAICompatibleAdapter,
    "open_webui": OpenWebUIAdapter,
}


def _byok_key(kind: str) -> str | None:
    """The key the user saved for this provider kind in the Sources UI, if any.

    Best-effort: the SecretStore is optional (a fresh install has none) and a
    failure to read it must never stop the provider system from booting.
    """
    try:
        from ollabridge.provider_ops import get_secret

        return get_secret(kind) or None
    except Exception as exc:  # noqa: BLE001
        logger.debug("BYOK key lookup for %s failed: %s", kind, exc)
        return None


def _create_adapter(config: ProviderConfig) -> BaseProviderAdapter | None:
    """Instantiate the right adapter for a provider config."""
    adapter_cls = _ADAPTER_MAP.get(config.kind)
    if not adapter_cls:
        logger.warning(
            "Unknown provider kind '%s' for %s — skipping", config.kind, config.id
        )
        return None

    # Resolve API key from environment variable, with provider-specific
    # fallbacks for canonical SDK env var names.
    api_key: str | None = None
    if config.credential_env:
        api_key = os.environ.get(config.credential_env, "")
    if not api_key and config.kind == "huggingface":
        # HF_TOKEN is the canonical name; HUGGINGFACE_API_KEY is the legacy
        # OllaBridge env var. Try both so existing deployments still work.
        api_key = os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_API_KEY")
    if not api_key:
        # A key saved through the Sources UI lives in the encrypted
        # SecretStore under the catalog kind, not in the environment. Without
        # this the UI can report a provider "connected" while every request
        # it routes goes out unauthenticated.
        api_key = _byok_key(config.kind)
    if not api_key and config.id != config.kind:
        # A seeded provider with its own Sources entry (e.g. ``cpu-shard``)
        # keeps its key under the provider id.
        api_key = _byok_key(config.id)
    if not api_key:
        logger.info(
            "No API key found for provider %s (env: %s) — "
            "provider will be registered but may fail requests",
            config.id,
            config.credential_env,
        )

    # The Open WebUI adapter takes extra, per-source endpoint/behavior options
    # from the provider record; every other adapter keeps its 2-arg construction.
    if config.kind == "open_webui":
        return OpenWebUIAdapter(
            base_url=config.base_url,
            api_key=api_key,
            models_path=config.models_path,
            chat_path=config.chat_path,
            fallback_models_path=config.fallback_models_path or "/models",
            fallback_chat_path=config.fallback_chat_path or "/chat/completions",
            model_prefix=config.model_prefix or "openwebui",
            auth_header=config.auth_header,
            fail_closed=config.fail_closed,
            auth_strategy=config.auth_strategy,
            token_url=config.token_url,
            client_id=config.client_id,
            oauth_scope=config.oauth_scope,
            oauth_audience=config.oauth_audience,
        )

    base_url = _base_url(config)
    if (
        config.timeout_s
        and "timeout" in inspect.signature(adapter_cls.__init__).parameters
    ):
        return adapter_cls(
            base_url=base_url, api_key=api_key, timeout=float(config.timeout_s)
        )
    return adapter_cls(base_url=base_url, api_key=api_key)


def _base_url(config: ProviderConfig) -> str:
    """The provider's address: ``base_url_env``, then a Sources entry named
    after the provider, then the seed value."""
    if config.base_url_env and os.environ.get(config.base_url_env, "").strip():
        return os.environ[config.base_url_env].strip().rstrip("/")
    if config.base_url_env:
        try:
            from ollabridge.providers_meta import get_record

            record = get_record(config.id)
            if record is not None and record.base_url:
                return record.base_url.rstrip("/")
        except Exception as exc:  # noqa: BLE001 - providers.yaml is optional
            logger.debug("Sources lookup for %s failed: %s", config.id, exc)
        if not config.base_url:
            logger.info(
                "Provider %s has no base URL — set %s or add it under Sources",
                config.id,
                config.base_url_env,
            )
    return config.base_url


async def seed_providers(
    seed_path: str | Path | None = None,
    aliases_path: str | Path | None = None,
) -> tuple[ProviderRegistry, ProviderRouter]:
    """
    Load provider catalog from YAML, create adapters, and build the registry + router.

    This is the main entry point called during app startup.

    Returns (registry, router) ready for use.
    """
    registry = ProviderRegistry()

    # Load provider configs
    configs = load_provider_seed(seed_path)
    enabled_count = 0
    for config in configs:
        if not config.enabled:
            logger.debug("Skipping disabled provider: %s", config.id)
            continue
        adapter = _create_adapter(config)
        if adapter:
            await registry.register(config, adapter)
            enabled_count += 1

    # Load aliases
    aliases = load_aliases(aliases_path)
    registry.set_aliases(aliases)

    # Create router
    router = ProviderRouter(registry)

    logger.info(
        "Provider system initialized: %d providers registered (%d enabled), %d aliases loaded",
        registry.provider_count,
        enabled_count,
        len(aliases),
    )
    return registry, router


def reload_aliases(
    registry: ProviderRegistry,
    aliases_path: str | Path | None = None,
) -> int:
    """Re-read the aliases YAML and apply it to the running registry.

    Returns the number of aliases now active. Safe to call from a sync hook
    so freshly-written ``hf:*`` / ``ollabridge:*`` routes become visible
    without restarting the gateway.
    """
    aliases = load_aliases(aliases_path)
    registry.set_aliases(aliases)
    logger.info("Reloaded %d aliases", len(aliases))
    return len(aliases)
