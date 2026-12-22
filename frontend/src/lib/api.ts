/** OllaBridge API client — frontend-safe wrappers around backend endpoints. */

const BASE = ''

/** A non-2xx answer from the gateway. `message` keeps the full
 * "METHOD path: status — detail" form for logs and toasts; `status` and
 * `detail` let a UI show a short summary and keep the rest one click away. */
export class ApiError extends Error {
  readonly status: number
  readonly detail: string

  constructor(method: string, path: string, status: number, detail: string) {
    super(`${method} ${path}: ${status}${detail ? ` — ${detail}` : ''}`)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

const API_KEY_STORAGE = 'ollabridge.apiKey'

/** The gateway key this browser stored (same entry localApi.ts reads). */
function storedApiKey(): string {
  try {
    return localStorage.getItem(API_KEY_STORAGE) || ''
  } catch {
    return ''
  }
}

function withApiKey(init: RequestInit | undefined, key: string): RequestInit {
  if (!key) return init || {}
  const headers = new Headers(init?.headers)
  headers.set('X-API-Key', key)
  return { ...init, headers }
}

/** Ask once for the gateway key after a 401 and remember it in this browser. */
function promptForApiKey(): string {
  if (typeof window === 'undefined' || typeof window.prompt !== 'function') return ''
  const key = (window.prompt('This gateway needs its API key (API_KEYS in .env):') || '').trim()
  if (key) {
    try {
      localStorage.setItem(API_KEY_STORAGE, key)
    } catch {
      // storage unavailable: use the key for this request only
    }
  }
  return key
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res = await fetch(`${BASE}${path}`, withApiKey(init, storedApiKey()))
  if (res.status === 401) {
    const key = promptForApiKey()
    if (key) res = await fetch(`${BASE}${path}`, withApiKey(init, key))
  }
  if (!res.ok) {
    let detail = ''
    try {
      const data = await res.json()
      detail = data?.detail ? (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)) : ''
    } catch {
      // ignore
    }
    throw new ApiError(init?.method || 'GET', path, res.status, detail)
  }
  return res.json()
}

function sanitizeSettingsPatch(patch: Partial<GatewaySettings>): Record<string, unknown> {
  const allowed: (keyof GatewaySettings)[] = [
    'default_model',
    'default_embed_model',
    'ollama_base_url',
    'local_runtime_enabled',
    'homepilot_enabled',
    'homepilot_base_url',
    'homepilot_api_key',
    'homepilot_node_id',
    'homepilot_node_tags',
  ]
  const payload: Record<string, unknown> = {}
  for (const key of allowed) {
    const value = patch[key]
    if (value !== undefined) payload[key] = value
  }
  return payload
}

export type HealthResponse = {
  status: string
  app?: string
  mode: string
  default_model: string
  auth_mode?: string
  relay_enabled?: boolean
  detail?: string
  homepilot_enabled?: boolean
  local_runtime_enabled?: boolean
  network?: NetworkStatus
}

/** This machine's connection as remote providers see it (core/connectivity.py).
 * `offline` means no configured remote provider answers a probe: requests for
 * remote models fail fast with HTTP 503 `network_offline` until it is back. */
export type NetworkStatus = {
  enabled: boolean
  state: 'online' | 'offline' | 'unknown'
  /** ISO time of the last change of state. */
  since: string | null
  /** Why it is offline, e.g. "DNS lookup for host failed". */
  reason: string | null
  last_check: string | null
  /** Requests refused without waiting during the current outage. */
  failed_fast: number
  outages: number
  /** Seconds until the next background probe, while offline. */
  retry_after_s?: number
}

/** Where this gateway serves a listed model from (OllaBridge extension to
 * the OpenAI model object). `byok:<name>` names the Sources record, e.g.
 * `byok:watsonx`. */
export type ModelSource =
  | 'ollama'
  | 'homepilot'
  | 'relay'
  | 'direct_endpoint'
  | 'open_webui'
  | `byok:${string}`

export type Model = {
  id: string
  object: string
  created?: number
  owned_by?: string
  /** Machine-readable provenance; absent only on a gateway build that predates it. */
  source?: ModelSource | (string & {})
  /** Human label for `source` when the gateway knows one, e.g. "IBM watsonx". */
  source_display_name?: string
  /** Open WebUI sources: `chat` for base models, `preset_or_workflow` for personas. */
  category?: string
}

export type ModelsResponse = {
  object: string
  data: Model[]
}

export type Runtime = {
  node_id: string
  tags: string[]
  capacity: number
  healthy: boolean
  pending?: number
  endpoint?: string
  runtime_base_url?: string
  registered_at?: string
  connector?: string
  meta?: Record<string, unknown>
}

export type RuntimesResponse = {
  runtimes: Runtime[]
  count: number
}

export type RequestLog = {
  id: number
  ts?: string
  timestamp?: number
  model: string
  status?: number
  latency_ms: number
  node_id?: string
  tokens_prompt?: number
  tokens_completion?: number
}

export type RecentResponse = {
  recent?: RequestLog[]
  requests?: RequestLog[]
  total?: number
}

export type PairedDevice = {
  device_id: string
  label: string
  paired_at: string
  last_seen?: string
}

export type PairInfoResponse = {
  pairing_available: boolean
  message?: string
  code_length?: number
  code_ttl?: number
  ttl_remaining?: number
  code_display?: string
  auth_mode?: string
  pairing_enabled?: boolean
  // Composable flags layered on the always-on API-key baseline. Reflect the
  // live (runtime-overridable) mode so the UI toggles show real state.
  local_trust?: boolean
  pairing?: boolean
  device_count?: number
}

export type AuthModeUpdate = {
  /** Explicit mode, or omit and pass the composable toggles below. */
  mode?: 'required' | 'local-trust' | 'pairing'
  local_trust?: boolean
  pairing?: boolean
}

export type AuthModeResponse = {
  ok: boolean
  auth_mode: string
  local_trust: boolean
  pairing: boolean
}

export type PairGenerateResponse = {
  ok: boolean
  code: string
  code_display: string
  ttl: number
  expires_in: number
}

export type PairExchangeResponse = {
  ok: boolean
  device_id: string
  token: string
}

export type DevicesResponse = { devices: PairedDevice[] }
export type RevokeResponse = { ok: boolean; revoked: string }

export type ConnectionInfo = {
  base_url: string
  api_key: string
  api_key_masked: string
  default_model: string
  auth_mode: string
  models: string[]
}

export type GatewaySettings = {
  default_model: string
  default_embed_model: string
  ollama_base_url: string
  local_runtime_enabled: boolean
  homepilot_enabled: boolean
  homepilot_base_url: string
  homepilot_api_key: string
  homepilot_api_key_set?: boolean
  homepilot_node_id: string
  homepilot_node_tags: string
}

export type SettingsUpdateResponse = { ok: boolean; settings: GatewaySettings }

export type SourceKind = 'ollama' | 'homepilot'

export type SourceHealthRequest = {
  source: SourceKind
  base_url: string
  api_key?: string
}

export type SourceHealthResponse = {
  ok: boolean
  source: SourceKind
  reachable: boolean
  status_code?: number
  message: string
  models: string[]
}

export type ConsumerNodeStatus = 'online' | 'waiting' | 'offline'

export type ConsumerNode = {
  id: string
  name: string
  kind: string
  protocol: string
  description: string
  enabled: boolean
  paired_device_id?: string | null
  created_at?: number
  last_seen?: number | null
}

export type ConsumerNodesResponse = {
  nodes: ConsumerNode[]
  count: number
}

export type CreateConsumerNodeBody = {
  name: string
  kind?: string
  protocol?: string
  description?: string
  enabled?: boolean
}

export type SourceMode = 'ollama' | 'homepilot' | 'hybrid' | 'none'

export function deriveSourceMode(settings?: Partial<GatewaySettings> | null): SourceMode {
  const ollama = !!settings?.local_runtime_enabled
  const homepilot = !!settings?.homepilot_enabled
  if (ollama && homepilot) return 'hybrid'
  if (ollama) return 'ollama'
  if (homepilot) return 'homepilot'
  return 'none'
}

export type CloudStatus = {
  state: 'disconnected' | 'pairing' | 'connecting' | 'connected' | 'reconnecting' | 'error'
  cloud_url: string
  device_id: string
  models_shared: string[]
  models_count: number
  connected_since: number | null
  uptime_seconds: number | null
  last_error: string
  pairing_code: string
  pairing_expires_at: number
  reconnect_attempt: number
}

export type CloudPairStartResponse = {
  ok: boolean
  user_code: string
  verification_url: string
  expires_in: number
}

export type CloudPairPollResponse = {
  status: 'pending' | 'approved' | 'expired'
  device_id?: string
}

export type FlowMetricsResponse = {
  active: boolean
  requests_8s: number
  requests_1m: number
  avg_latency_ms_1m: number
  est_prompt_tokens_1m: number
  est_completion_tokens_1m: number
  est_total_tokens_1m: number
  est_tokens_per_sec: number
}

// ── Rate limits (Settings → Rate limits, /admin/rate-limits) ────────────

export type OnRateLimit = 'fail_fast' | 'wait_retry'

/** Outbound limits toward one provider. 0 means "no limit" for the two caps. */
export type ProviderLimit = {
  requests_per_minute: number
  max_concurrent: number
  on_rate_limit: OnRateLimit
  max_wait_seconds: number
  cooldown_seconds: number
}

/** OllaBridge's own limit on model calls, per client address and API key. */
export type InboundLimit = { enabled: boolean; requests_per_minute: number }

export type RateLimitSettings = {
  inbound: InboundLimit
  providers: Record<string, ProviderLimit>
}

export type RateLimitEvent = {
  at: string
  status: number | null
  retry_after: number | null
  message: string
  outcome: string
  cooldown_until: string | null
}

export type ProviderRateState = {
  in_flight: number
  waiting: number
  cooling_down_until: string | null
  cooldown_remaining_s: number
  rate_limited_last_hour: number
  retries: number
  recovered: number
  refused_in_cooldown: number
  refused_queue_full: number
  recent: RateLimitEvent[]
}

export type ProviderRateRow = {
  id: string
  name: string
  kind: string
  enabled: boolean
  registered: boolean
  /** Calls routed to this provider since the gateway started. */
  requests: number
  configured: boolean
  limits: ProviderLimit
  state: ProviderRateState
}

export type InboundRateState = {
  enabled: boolean
  requests_per_minute: number
  active_clients: number
  refused_last_hour: number
  recent: { at: string; client: string; retry_after: number }[]
}

export type RateLimitsResponse = {
  settings: RateLimitSettings
  /** `suggested`: a cautious starting point for any provider whose limit is unknown. */
  defaults: { inbound: InboundLimit; provider: ProviderLimit; suggested: ProviderLimit }
  providers: ProviderRateRow[]
  inbound: InboundRateState
}

export const api = {
  health: () => request<HealthResponse>('/health'),
  models: () => request<ModelsResponse>('/v1/models'),
  runtimes: () => request<RuntimesResponse>('/admin/runtimes'),
  recent: (limit = 20) => request<RecentResponse>(`/admin/recent?limit=${limit}`),
  flowMetrics: () => request<FlowMetricsResponse>('/admin/flow-metrics'),
  pairInfo: () => request<PairInfoResponse>('/pair/info'),
  setAuthMode: (body: AuthModeUpdate) =>
    request<AuthModeResponse>('/admin/auth-mode', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  pairGenerate: () => request<PairGenerateResponse>('/pair/generate', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }),
  pairExchange: (code: string, label: string) =>
    request<PairExchangeResponse>('/pair', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code, label }) }),
  pairDevices: () => request<DevicesResponse>('/pair/devices'),
  pairRevoke: (device_id: string) =>
    request<RevokeResponse>('/pair/revoke', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ device_id }) }),
  connectionInfo: () => request<ConnectionInfo>('/admin/connection-info'),
  getSettings: () => request<GatewaySettings>('/admin/settings'),
  updateSettings: (patch: Partial<GatewaySettings> | Record<string, unknown>) =>
    request<SettingsUpdateResponse>('/admin/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(sanitizeSettingsPatch(patch as Partial<GatewaySettings>)),
    }),
  rateLimits: () => request<RateLimitsResponse>('/admin/rate-limits'),
  updateRateLimits: (body: RateLimitSettings) =>
    request<RateLimitsResponse & { ok: boolean }>('/admin/rate-limits', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  sourceHealth: (body: SourceHealthRequest) =>
    request<SourceHealthResponse>('/admin/source-health', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  // "Set up Ollama" wizard (admin/ollama-setup). All read-only except
  // install/start/pull, each of which the wizard runs only on a click.
  ollamaSetupStatus: () => request<OllamaSetupStatus>('/admin/ollama-setup/status'),
  ollamaSetupInstall: () =>
    request<OllamaSetupJob>('/admin/ollama-setup/install', { method: 'POST' }),
  ollamaSetupJob: (jobId: string) =>
    request<OllamaSetupJob>(`/admin/ollama-setup/jobs/${encodeURIComponent(jobId)}`),
  ollamaSetupStart: () =>
    request<OllamaSetupStartResult>('/admin/ollama-setup/start', { method: 'POST' }),
  ollamaSetupPull: (model: string) =>
    request<OllamaPullProgress>('/admin/ollama-setup/pull', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model }),
    }),
  ollamaSetupPullStatus: (model: string) =>
    request<OllamaPullProgress>(`/admin/ollama-setup/pull/${encodeURIComponent(model)}`),
  consumerNodes: () => request<ConsumerNodesResponse>('/consumer-nodes'),
  createConsumerNode: (body: CreateConsumerNodeBody) =>
    request<{ ok: boolean; node: ConsumerNode }>('/consumer-nodes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  patchConsumerNode: (id: string, patch: Partial<ConsumerNode>) =>
    request<{ ok: boolean; node: ConsumerNode }>(`/consumer-nodes/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }),
  deleteConsumerNode: (id: string) =>
    request<{ ok: boolean; deleted: string }>(`/consumer-nodes/${id}`, { method: 'DELETE' }),

  // Cloud relay bridge
  cloudStatus: () => request<CloudStatus>('/admin/cloud/status'),
  cloudPairStart: (cloud_url: string) =>
    request<CloudPairStartResponse>('/admin/cloud/pair/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cloud_url }),
    }),
  cloudPairPoll: () =>
    request<CloudPairPollResponse>('/admin/cloud/pair/poll', { method: 'POST' }),
  cloudConnect: (cloud_url: string, device_token: string, device_id: string = '') =>
    request<{ ok: boolean; state: string }>('/admin/cloud/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cloud_url, device_token, device_id }),
    }),
  cloudDisconnect: () =>
    request<{ ok: boolean; state: string }>('/admin/cloud/disconnect', { method: 'POST' }),
  cloudUnlink: () =>
    request<{ ok: boolean; state: string; credentials_deleted: boolean }>('/admin/cloud/unlink', { method: 'POST' }),
  // Is Hugging Face also connected on the paired Cloud? Read-only: the
  // gateway asks the Cloud with its device token and sends no key.
  hfCloudLink: () => request<HFCloudLinkStatus>('/admin/cloud/huggingface'),

  // ── Providers Hub (admin) ──────────────────────────────────────
  providersList: () => request<ProvidersListResponse>('/admin/providers'),
  providersAliases: () => request<ProvidersAliasesResponse>('/admin/providers/aliases'),
  providersEnable: (id: string) =>
    request<{ ok: boolean; provider: string; enabled: boolean }>(
      `/admin/providers/${id}/enable`,
      { method: 'POST' },
    ),
  providersDisable: (id: string) =>
    request<{ ok: boolean; provider: string; enabled: boolean }>(
      `/admin/providers/${id}/disable`,
      { method: 'POST' },
    ),
  providersTest: (body: { model: string; prompt?: string; max_tokens?: number }) =>
    request<ProviderTestResponse>('/admin/providers/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  hfStatus: () => request<HFStatusResponse>('/admin/providers/huggingface/status'),
  hfConnect: (body: { token: string; bill_to?: string; mode?: string }) =>
    request<HFConnectResponse>('/admin/providers/huggingface/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  hfDisconnect: () =>
    request<{ ok: boolean; connected: boolean }>(
      '/admin/providers/huggingface/disconnect',
      { method: 'POST' },
    ),
  hfRefresh: (body?: { limit?: number; profile?: string }) =>
    request<HFRefreshResponse>('/admin/providers/huggingface/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body ?? {}),
    }),
  hfModels: (params: HFModelsQuery = {}) => {
    const qs = new URLSearchParams()
    if (params.task) qs.set('task', params.task)
    if (params.supports_tools !== undefined) qs.set('supports_tools', String(params.supports_tools))
    if (params.supports_structured_output !== undefined)
      qs.set('supports_structured_output', String(params.supports_structured_output))
    if (params.free_credit_only) qs.set('free_credit_only', 'true')
    if (params.max_price_per_1m !== undefined)
      qs.set('max_price_per_1m', String(params.max_price_per_1m))
    if (params.limit !== undefined) qs.set('limit', String(params.limit))
    if (params.offset !== undefined) qs.set('offset', String(params.offset))
    const query = qs.toString()
    return request<HFModelsResponse>(
      `/admin/providers/huggingface/models${query ? `?${query}` : ''}`,
    )
  },
  hfRecommendations: (n = 3) =>
    request<HFRecommendationsResponse>(
      `/admin/providers/huggingface/recommendations?n=${n}`,
    ),

  // ── External Sources Hub (/admin/sources/*) ────────────────────
  listSources: () => request<SourcesListResponse>('/admin/sources'),
  getSource: (name: string) => request<SourceObject>(`/admin/sources/${encodeURIComponent(name)}`),
  upsertSource: (name: string, body: SourceUpsertBody) =>
    request<SourceUpsertResponse>(`/admin/sources/${encodeURIComponent(name)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  testSource: (name: string) =>
    request<SourceTestResponse>(`/admin/sources/${encodeURIComponent(name)}/test`, {
      method: 'POST',
    }),
  // Live model discovery + filtering for a dynamic source (Open WebUI-compatible).
  getSourceModels: (name: string, filters?: Record<string, string>) => {
    const qs = new URLSearchParams(filters ?? {}).toString()
    return request<SourceModelsResponse>(
      `/admin/sources/${encodeURIComponent(name)}/models${qs ? `?${qs}` : ''}`,
    )
  },
  rotateSource: (name: string, api_key: string) =>
    request<SourceUpsertResponse>(`/admin/sources/${encodeURIComponent(name)}/rotate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ api_key }),
    }),
  deleteSource: (name: string) =>
    request<SourceDeleteResponse>(`/admin/sources/${encodeURIComponent(name)}`, {
      method: 'DELETE',
    }),

  // ── Models & Access (/admin/model-access/*) ─────────────────────
  listModelAccess: () => request<ModelAccessListResponse>('/admin/model-access'),
  setModelAccess: (sourceId: string, modelId: string, body: ModelAccessPatch) =>
    request<ModelAccessRecord>(
      // model ids may contain "/" (hf namespaces) — encode per segment so the
      // backend's {model_id:path} converter reassembles them.
      `/admin/model-access/${encodeURIComponent(sourceId)}/${modelId
        .split('/')
        .map(encodeURIComponent)
        .join('/')}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      },
    ),
  cloudModelManifest: () =>
    request<CloudManifestResponse>('/admin/model-access/manifest/cloud'),
}

// ── External Sources Hub types ───────────────────────────────────

export type SourceSharing = 'private' | 'account' | 'workspace' | 'organization'
export type SourceStorageMode = 'local_only' | 'cloud_encrypted_vault' | 'organization_vault'
export type SourceStatus =
  | 'connected'
  | 'missing_key'
  /** Key is set, but a required extra field (e.g. watsonx project_id) is not. */
  | 'missing_config'
  | 'error'
  | 'disabled'
  | 'not_configured'

/**
 * One provider-specific config field beyond api_key / base_url, declared by
 * the backend catalog. watsonx, for example, needs a project_id in every chat
 * payload. These are identifiers, not secrets — they are stored as metadata
 * and echoed back in full, unlike the API key.
 */
export type SourceExtraField = {
  name: string
  label: string
  required: boolean
  env_var: string
  placeholder: string
  help: string
  /** How the form edits it: a plain input, or the name/value header editor
   * (stored as one `Name: value` per line). */
  widget?: 'text' | 'headers'
  /** Optional and rarely needed: kept behind a collapsed disclosure. */
  advanced?: boolean
  /** Resolved current value (own value, else the env_var fallback). */
  value: string
}

/** A configured external source (metadata + redacted key hint, never the key). */
/**
 * Whether this account's Hugging Face is also connected on the paired
 * OllaBridge Cloud (GET /admin/cloud/huggingface). The Cloud connection is
 * separate from the key saved on this PC: it is made by signing in to
 * Hugging Face on the Cloud's own page, and no key is copied either way.
 */
export type HFCloudLinkStatus = {
  /** This gateway holds Cloud pairing credentials. */
  paired: boolean
  /** The paired Cloud has the feature and answered. */
  offered: boolean
  reason: 'ok' | 'not_paired' | 'not_offered' | 'token_rejected' | 'unreachable' | 'unexpected'
  /** The account may connect Hugging Face on the Cloud. */
  can_link: boolean
  connected: boolean
  state: 'active' | 'expired' | 'reconnect_required' | null
  personal_chat_enabled: boolean
  /** The Cloud page to open in the browser. */
  manage_url: string | null
  cloud_host: string | null
}

export type SourceObject = {
  name: string
  kind: string
  label: string
  display_name: string
  base_url: string
  default_model: string
  enabled: boolean
  allow_routing: boolean
  sharing: SourceSharing
  storage_mode: SourceStorageMode
  status: SourceStatus
  key: string | null
  key_configured: boolean
  last_test_ok: boolean | null
  last_test_at: string | null
  rotated_at: string | null
  created_at?: string | null
  /** Saved provider-specific config (non-secret), e.g. { project_id: '…' }. */
  extra: Record<string, string>
  /** Declared config fields with their resolved values, for the form. */
  extra_fields: SourceExtraField[]
  /** Labels of required fields still unset — empty when fully configured. */
  missing_config: string[]
  /** The settings UI can fetch this source's model list from the upstream. */
  supports_discovery?: boolean
  /** Models worth suggesting before discovery has run. Empty for a provider
   * whose catalog is per-account (watsonx) — ask it rather than guess. */
  suggested_models?: string[]
}

/** A catalog provider that has not been configured yet. */
export type AvailableSource = {
  name: string
  label: string
  base_url: string
  env_var: string
  notes: string
  /** What this provider needs beyond an API key (no values — nothing saved yet). */
  extra_fields: Omit<SourceExtraField, 'value'>[]
  /** The settings UI can fetch this source's model list once a key is saved. */
  supports_discovery?: boolean
  /** Models worth suggesting before discovery has run. Empty for a provider
   * whose catalog is per-account (watsonx) — ask it rather than guess. */
  suggested_models?: string[]
  status: 'not_configured'
}

export type SourcesListResponse = {
  configured: SourceObject[]
  available: AvailableSource[]
}

export type SourceUpsertBody = {
  api_key?: string
  display_name?: string
  base_url?: string
  default_model?: string
  enabled?: boolean
  allow_routing?: boolean
  sharing?: SourceSharing
  storage_mode?: SourceStorageMode
  /** Provider-specific config; an empty value clears a field. */
  extra?: Record<string, string>
}

export type SourceTestResult = { ok: boolean; detail: string }

export type DiscoverySummary = {
  count: number
  connection_types: Record<string, number>
  persona_compatible: number
  /** How many of the discovered models are on the provider's free tier. */
  free?: number
  categories?: Record<string, number>
  tags: Record<string, number>
}

export type SourceUpsertResponse = {
  source: SourceObject
  test: SourceTestResult | null
  discovery?: DiscoverySummary | null
}

export type SourceModel = {
  id: string
  object: string
  name?: string
  owned_by?: string
  upstream_model_id?: string
  connection_type?: 'local' | 'external' | null
  tags?: Array<{ name: string }>
  category?: string
  persona_compatible?: boolean | null
  capabilities?: Record<string, boolean | null>
  /** On the provider's free tier — no paid usage to run it. */
  free?: boolean
  /** The provider has scheduled this model for retirement. */
  deprecated?: boolean
  /** Lifecycle states the provider reports, e.g. ["available"]. */
  lifecycle?: string[]
  description?: string | null
  context_window?: number | null
}

export type SourceModelsResponse = {
  models: SourceModel[]
  summary: DiscoverySummary
  /** The model the UI should preselect when the source has no default yet. */
  recommended_default?: string
}

export type SourceTestResponse = {
  ok: boolean
  detail: string
  tested_at: string
}

export type SourceDeleteResponse = {
  ok: boolean
  removed_metadata: boolean
  removed_key: boolean
}

// ── Models & Access types ────────────────────────────────────────

/** Per-model access flags (metadata only — never secrets). */
export type ModelAccessRecord = {
  source_id: string
  model_id: string
  enabled: boolean
  visible_local: boolean
  visible_lan: boolean
  visible_cloud: boolean
  allowed_apps: string[]
  allowed_workspace: boolean
  allow_routing: boolean
}

export type ModelAccessSourceGroup = {
  source_id: string
  source_label: string
  models: ModelAccessRecord[]
}

export type ModelAccessListResponse = { sources: ModelAccessSourceGroup[] }

/** Patch for one model's access; omitted flags are unchanged. */
export type ModelAccessPatch = Partial<
  Omit<ModelAccessRecord, 'source_id' | 'model_id'>
>

export type CloudManifestEntry = {
  model_id: string
  source_id: string
  source_label: string
  allowed_apps: string[]
  allow_routing: boolean
  requires_device_online: boolean
}

export type CloudManifestResponse = {
  models: CloudManifestEntry[]
  count: number
}

// ── Providers Hub types ──────────────────────────────────────────

export type ProviderState = {
  health: string
  avg_latency_ms: number
  request_count: number
  token_count: number
  consecutive_failures: number
  monthly_tokens_used: number
  monthly_requests_used: number
  is_quota_exhausted: boolean
  last_error: string | null
}

export type ProviderSummary = {
  id: string
  name: string
  kind: string
  enabled: boolean
  tier: string
  category: string
  priority: number
  weight: number
  base_url: string
  credential_env: string | null
  tags: string[]
  notes: string
  state: ProviderState | null
}

export type ProvidersListResponse = {
  providers: ProviderSummary[]
  total: number
  enabled: number
}

export type AliasCandidate = { provider: string; model: string }
export type ProvidersAliasesResponse = {
  aliases: Record<string, AliasCandidate[]>
  total: number
}

export type HFLastSync = {
  started_at: string
  finished_at: string
  duration_s: number
  ok: boolean
  fetched: number
  upserted: number
  marked_stale: number
  aliases_written: number
  error: string | null
}

export type HFStatusResponse = {
  connected: boolean
  bill_to: string | null
  mode: string
  encrypted_at_rest: boolean
  catalog: {
    entries: number
    last_sync: HFLastSync | null
  }
}

export type HFConnectResponse = {
  ok: boolean
  connected: boolean
  bill_to: string | null
  mode: string
  encrypted: boolean
}

export type HFRefreshResponse = {
  ok: boolean
  duration_s: number
  fetched: number
  upserted: number
  marked_stale: number
  aliases_written: number
  error: string | null
}

export type HFCatalogEntry = {
  router_model_id: string
  model_id: string
  hf_provider: string
  task: string
  rank: number
  score: number
  input_price_per_1m: number | null
  output_price_per_1m: number | null
  context_window: number | null
  latency_s: number | null
  throughput_tps: number | null
  supports_tools: boolean
  supports_structured_output: boolean
  trending_score: number | null
  labels: string[]
  manually_added: boolean
  last_seen_at: string | null
}

export type HFModelsQuery = {
  task?: string
  supports_tools?: boolean
  supports_structured_output?: boolean
  free_credit_only?: boolean
  max_price_per_1m?: number
  limit?: number
  offset?: number
}

export type HFModelsResponse = {
  total: number
  offset: number
  limit: number
  models: HFCatalogEntry[]
}

export type HFRecommendationsResponse = {
  total_buckets: number
  buckets: Record<string, AliasCandidate[]>
}

export type ProviderTestResponse = {
  ok: boolean
  chose: { provider_id: string; model: string; score: number; reason: string }
  response: {
    id: string
    object: string
    choices: Array<{ message: { role: string; content: string } }>
    usage?: { prompt_tokens: number; completion_tokens: number; total_tokens: number }
    model?: string
  }
}

// ── "Set up Ollama" wizard ─────────────────────────────────────────────────

export type OllamaSetupRecommendation =
  | 'ready'
  | 'pull'
  | 'connect'
  | 'start'
  | 'install'
  | 'manual'

export type OllamaSetupCandidate = {
  url: string
  label: string
  reachable: boolean
  models: number
  message: string
}

export type OllamaSetupStatus = {
  platform: 'windows' | 'darwin' | 'linux' | string
  platform_label: string
  in_wsl: boolean
  in_docker: boolean
  binary: { found: boolean; path: string | null; version: string | null }
  service: { url: string; reachable: boolean; models: number; model_names: string[]; message: string }
  candidates: OllamaSetupCandidate[]
  install: {
    method: 'winget' | 'brew' | 'script' | 'download' | string
    display_command: string
    download_url: string
    can_run_here: boolean
    reason: string
  }
  recommended: OllamaSetupRecommendation
  settings: { ollama_base_url: string; local_runtime_enabled: boolean; default_model: string }
  suggested_models: Array<{ id: string; label: string; size: string; note: string }>
}

export type OllamaSetupJob = {
  job_id: string
  kind: string
  command: string
  status: 'running' | 'succeeded' | 'failed'
  exit_code: number | null
  error: string | null
  started_at: string
  finished_at: string | null
  lines: string[]
}

export type OllamaSetupStartResult = {
  ok: boolean
  reachable: boolean
  url: string
  already_running: boolean
  models: number
  waited_ms: number
  message?: string
}

export type OllamaPullProgress = {
  model: string
  status: string
  progress_pct: number
  total_bytes: number | null
  completed_bytes: number | null
  error: string | null
}
