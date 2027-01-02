"""Pydantic models for the routing policy engine (``~/.ollabridge/policies.yaml``)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

TargetType = Literal["local_device", "external_provider", "cloud_relay"]


class PolicyMatch(BaseModel):
    """What a policy applies to. At least one selector must be set."""

    alias: str | None = None
    model: str | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> PolicyMatch:
        if not (self.alias or self.model):
            raise ValueError("policy match requires 'alias' or 'model'")
        return self


class TargetFilter(BaseModel):
    """Allow/deny entry: by target type and/or provider name."""

    type: TargetType | None = None
    provider: str | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> TargetFilter:
        if not (self.type or self.provider):
            raise ValueError("allow/deny entry requires 'type' or 'provider'")
        return self

    def matches(self, *, target_type: TargetType, provider: str | None) -> bool:
        if self.type and self.type != target_type:
            return False
        return not (self.provider and (provider or "").lower() != self.provider.lower())


class PreferenceTarget(BaseModel):
    """One entry in a policy's ordered preference list."""

    provider: str  # "local" or a provider name (anthropic, groq, openrouter, …)
    model: str | None = None
    device_tag: str | None = None

    @property
    def is_local(self) -> bool:
        return self.provider.lower() in ("local", "local_device", "ollama")


class CapabilitySpec(BaseModel):
    """Capabilities the selected backend must support."""

    streaming: bool | None = None
    tools: bool | None = None
    vision: bool | None = None
    embeddings: bool | None = None


class RouteSpec(BaseModel):
    allow: list[TargetFilter] = Field(default_factory=list)
    deny: list[TargetFilter] = Field(default_factory=list)
    prefer: list[PreferenceTarget] = Field(default_factory=list)
    fallback: bool = True
    max_cost_usd_per_1k_tokens: float | None = None
    max_latency_ms: int | None = None
    require: CapabilitySpec = Field(default_factory=CapabilitySpec)


class LoggingSpec(BaseModel):
    prompt_logging: bool = False


class ScopeSpec(BaseModel):
    """Workspace/project/user/team scoping (enterprise; advisory locally)."""

    workspace: str | None = None
    project: str | None = None
    users: list[str] = Field(default_factory=list)
    teams: list[str] = Field(default_factory=list)


class Policy(BaseModel):
    name: str
    match: PolicyMatch
    route: RouteSpec = Field(default_factory=RouteSpec)
    logging: LoggingSpec = Field(default_factory=LoggingSpec)
    scope: ScopeSpec = Field(default_factory=ScopeSpec)
    data_classification: str | None = None  # e.g. public|internal|confidential


class PoliciesFile(BaseModel):
    policies: list[Policy] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_names(self) -> PoliciesFile:
        seen: set[str] = set()
        for p in self.policies:
            if p.name in seen:
                raise ValueError(f"duplicate policy name: {p.name!r}")
            seen.add(p.name)
        return self


class RouteExplanation(BaseModel):
    """The answer to ``ollabridge route explain <alias>``."""

    requested: str
    policy_name: str | None = None
    selected_backend: str | None = None  # "local_device" | "provider:<name>" | None
    selected_provider: str | None = None
    selected_device: str | None = None
    selected_model: str | None = None
    cloud_relay: bool = False
    fallbacks: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    prompt_logging: bool = False
    estimated_cost_usd_per_1k_tokens: float | None = None
    error: str | None = None
