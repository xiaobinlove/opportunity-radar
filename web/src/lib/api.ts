import type {
  AuditStats,
  BlacklistRule,
  DashboardSummary,
  DigestDrafts,
  DigestEdition,
  EnrichmentConfigStatus,
  FounderProfile,
  FounderProfileResponse,
  HealthResponse,
  LlmConfigStatus,
  LlmProviderType,
  LlmTestResult,
  NegativeSample,
  NorthStarMetrics,
  OpenAiWireApiType,
  Opportunity,
  OpportunityDetail,
  OpportunityReport,
  PipelineRun,
  PreferenceProfile,
  PreferencesResponse,
  ProblemTheme,
  ProblemThemeDetail,
  PublicDigestResponse,
  ReasoningEffortType,
  RejectedAuditItem,
  RunSignalItem,
  RunSignalsResponse,
  SchedulerStatus,
  SourceHealth,
  SourceProposal,
  SupplySignalItem,
  ThemesListResponse,
  UserFeedback,
  ValidationOutcome,
  WorkflowStage,
} from "./types";

const PROXY_BASE = "/api/backend";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${PROXY_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
    cache: "no-store",
  });

  const text = await res.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = { detail: text };
    }
  }

  if (!res.ok) {
    if (
      res.status === 401 &&
      typeof window !== "undefined" &&
      !window.location.pathname.startsWith("/digest") &&
      !window.location.pathname.startsWith("/login")
    ) {
      const next = encodeURIComponent(
        window.location.pathname + window.location.search
      );
      window.location.href = `/login?next=${next}`;
    }
    const detail =
      parsed && typeof parsed === "object" && "detail" in parsed
        ? String((parsed as { detail: unknown }).detail)
        : `请求失败 (${res.status})`;
    throw new ApiError(res.status, detail);
  }

  return parsed as T;
}

export function fetchHealth() {
  return requestJson<HealthResponse>("/health");
}

export function fetchDashboard(days = 7) {
  return requestJson<DashboardSummary>(`/api/dashboard?days=${days}`);
}

export interface ListOpportunitiesParams {
  min_score?: number;
  max_score?: number;
  min_fit_score?: number;
  quadrant?: string;
  track?: string;
  kind?: string;
  evidence_tier?: string;
  category?: string;
  platform?: string;
  feedback?: string;
  workflow_stage?: string;
  resonance_only?: boolean;
  q?: string;
  sort_by?: string;
  limit?: number;
  offset?: number;
}

export function fetchOpportunities(params: ListOpportunitiesParams = {}) {
  const qs = new URLSearchParams();
  if (params.min_score !== undefined) qs.set("min_score", String(params.min_score));
  if (params.max_score !== undefined) qs.set("max_score", String(params.max_score));
  if (params.min_fit_score !== undefined)
    qs.set("min_fit_score", String(params.min_fit_score));
  if (params.quadrant) qs.set("quadrant", params.quadrant);
  if (params.track) qs.set("track", params.track);
  if (params.kind) qs.set("kind", params.kind);
  if (params.evidence_tier) qs.set("evidence_tier", params.evidence_tier);
  if (params.category) qs.set("category", params.category);
  if (params.platform) qs.set("platform", params.platform);
  if (params.feedback) qs.set("feedback", params.feedback);
  if (params.workflow_stage) qs.set("workflow_stage", params.workflow_stage);
  if (params.resonance_only) qs.set("resonance_only", "true");
  if (params.q) qs.set("q", params.q);
  if (params.sort_by) qs.set("sort_by", params.sort_by);
  if (params.limit !== undefined) qs.set("limit", String(params.limit));
  if (params.offset !== undefined) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return requestJson<{
    items: Opportunity[];
    total: number;
    limit: number;
    offset: number;
  }>(`/api/opportunities${query ? `?${query}` : ""}`);
}

export function semanticSearchOpportunities(q: string, threshold = 0.65) {
  const qs = new URLSearchParams({
    q,
    threshold: String(threshold),
    lookback_days: "30",
    limit: "15",
  });
  return requestJson<{ query: string; items: Opportunity[]; total: number }>(
    `/api/opportunities/semantic-search?${qs.toString()}`
  );
}

export function fetchOpportunityDetail(id: string) {
  return requestJson<OpportunityDetail>(`/api/opportunities/${encodeURIComponent(id)}`);
}

export function fetchOpportunityReports(id: string) {
  return requestJson<{
    opportunity_id: string;
    deep_dive_status: string;
    items: OpportunityReport[];
  }>(`/api/opportunities/${encodeURIComponent(id)}/reports`);
}

export function triggerDeepDive(id: string) {
  return requestJson<{
    accepted: boolean;
    opportunity_id: string;
    deep_dive_status: string;
  }>(`/api/opportunities/${encodeURIComponent(id)}/deep-dive`, {
    method: "POST",
  });
}

export function patchOpportunity(
  id: string,
  payload: {
    user_feedback?: UserFeedback;
    workflow_stage?: WorkflowStage;
    user_notes?: string;
    is_public?: boolean;
    feedback_tags?: string[];
    validation_outcome?: ValidationOutcome;
  }
) {
  return requestJson<Opportunity>(`/api/opportunities/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function fetchSources() {
  return requestJson<{ items: SourceHealth[] }>("/api/sources");
}

export function fetchSupplySignals(limit = 24, sourceName?: string) {
  const qs = new URLSearchParams({ limit: String(limit) });
  if (sourceName) qs.set("source_name", sourceName);
  return requestJson<{ items: SupplySignalItem[]; total: number }>(
    `/api/supply-signals?${qs.toString()}`
  );
}

export function fetchFounderProfile() {
  return requestJson<FounderProfileResponse>("/api/founder-profile");
}

export function saveFounderProfile(payload: FounderProfile) {
  return requestJson<FounderProfileResponse>("/api/founder-profile", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export interface ListThemesParams {
  status?: string;
  watched_only?: boolean;
  category?: string;
  q?: string;
  sort_by?: string;
  limit?: number;
  offset?: number;
}

export function fetchThemes(params: ListThemesParams = {}) {
  const qs = new URLSearchParams();
  if (params.status) qs.set("status", params.status);
  if (params.watched_only) qs.set("watched_only", "true");
  if (params.category) qs.set("category", params.category);
  if (params.q) qs.set("q", params.q);
  if (params.sort_by) qs.set("sort_by", params.sort_by);
  if (params.limit !== undefined) qs.set("limit", String(params.limit));
  if (params.offset !== undefined) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return requestJson<ThemesListResponse>(`/api/themes${query ? `?${query}` : ""}`);
}

export function fetchThemeDetail(themeId: string) {
  return requestJson<ProblemThemeDetail>(`/api/themes/${encodeURIComponent(themeId)}`);
}

export function patchTheme(
  themeId: string,
  payload: {
    title?: string;
    summary?: string;
    status?: string;
    is_watched?: boolean;
    watch_notes?: string;
  }
) {
  return requestJson<ProblemTheme>(`/api/themes/${encodeURIComponent(themeId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function rebuildThemes(days = 90) {
  return requestJson<{
    processed: number;
    themes_created: number;
    themes_updated: number;
  }>("/api/themes/rebuild", {
    method: "POST",
    body: JSON.stringify({ days }),
  });
}

export function fetchNorthStarMetrics() {
  return requestJson<NorthStarMetrics>("/api/metrics/north-star");
}

export function fetchRejectedAuditSample(limit = 8) {
  return requestJson<{ items: RejectedAuditItem[]; stats: AuditStats }>(
    `/api/audit/rejected-sample?limit=${limit}`
  );
}

export function submitSignalAudit(
  signalId: string,
  verdict: "true_negative" | "false_negative",
  note?: string
) {
  return requestJson<{ signal: RejectedAuditItem; stats: AuditStats }>(
    `/api/audit/signals/${encodeURIComponent(signalId)}`,
    {
      method: "POST",
      body: JSON.stringify({ verdict, note: note || null }),
    }
  );
}

export function fetchSourceProposals(status?: string) {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  return requestJson<{ items: SourceProposal[]; total: number }>(
    `/api/source-proposals${qs}`
  );
}

export function generateSourceProposals(includeDynamicDiscovery = true) {
  return requestJson<{ items: SourceProposal[]; created_count: number }>(
    "/api/source-proposals/generate",
    {
      method: "POST",
      body: JSON.stringify({
        include_dynamic_discovery: includeDynamicDiscovery,
      }),
    }
  );
}

export function resolveSourceProposal(
  proposalId: string,
  action: "approve" | "reject"
) {
  return requestJson<{ proposal: SourceProposal; updated_source: SourceHealth | null }>(
    `/api/source-proposals/${encodeURIComponent(proposalId)}/resolve`,
    {
      method: "POST",
      body: JSON.stringify({ action }),
    }
  );
}

export function toggleSource(sourceName: string, enabled: boolean) {
  return updateSourceConfig(sourceName, { enabled });
}

export function updateSourceConfig(
  sourceName: string,
  payload: { enabled?: boolean; config_json?: Record<string, unknown> }
) {
  return requestJson<SourceHealth>(
    `/api/sources/${encodeURIComponent(sourceName)}`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    }
  );
}

export function fetchRuns(limit = 20) {
  return requestJson<{ items: PipelineRun[]; scheduler: SchedulerStatus }>(
    `/api/runs?limit=${limit}`
  );
}

export function fetchRunSignals(runId: string, statusFilter?: string) {
  const qs = statusFilter ? `?status=${encodeURIComponent(statusFilter)}` : "";
  return requestJson<RunSignalsResponse>(
    `/api/runs/${encodeURIComponent(runId)}/signals${qs}`
  );
}

export function rescueSignal(signalId: string, note?: string) {
  return requestJson<{ signal: RunSignalItem; message: string }>(
    `/api/signals/${encodeURIComponent(signalId)}/rescue`,
    {
      method: "POST",
      body: JSON.stringify({ note: note || null }),
    }
  );
}

export function fetchScheduler() {
  return requestJson<SchedulerStatus>("/api/scheduler");
}

export function updateSchedulerConfig(payload: {
  enabled?: boolean;
  cron?: string;
  timezone?: string;
  weekly_digest_enabled?: boolean;
  weekly_digest_cron?: string;
}) {
  return requestJson<SchedulerStatus>("/api/scheduler", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function fetchEnrichmentConfig() {
  return requestJson<EnrichmentConfigStatus>("/api/enrichment");
}

export function updateEnrichmentConfig(payload: {
  enable_dataforseo?: boolean;
  dataforseo_location_code?: number;
  dataforseo_language_code?: string;
}) {
  return requestJson<EnrichmentConfigStatus>("/api/enrichment", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function fetchLlmConfig() {
  return requestJson<LlmConfigStatus>("/api/llm");
}

export function updateLlmConfig(payload: {
  llm_provider?: LlmProviderType;
  llm_triage_model?: string;
  llm_scorer_model?: string;
  llm_triage_reasoning_effort?: ReasoningEffortType;
  llm_scorer_reasoning_effort?: ReasoningEffortType;
  openai_wire_api?: OpenAiWireApiType;
}) {
  return requestJson<LlmConfigStatus>("/api/llm", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function testLlmConnection(payload: {
  llm_provider?: LlmProviderType;
  model?: string;
  reasoning_effort?: ReasoningEffortType;
  openai_wire_api?: OpenAiWireApiType;
}) {
  return requestJson<LlmTestResult>("/api/llm/test", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchOpenAiProxyModels() {
  return requestJson<{ base_url: string; models: string[]; total: number }>(
    "/api/llm/openai-models"
  );
}

export function triggerManualRun(payload: {
  sources?: string[];
  skip_collect?: boolean;
  no_push?: boolean;
  dry_run?: boolean;
} = {}) {
  return requestJson<{
    accepted: boolean;
    message: string;
    scheduler: SchedulerStatus;
  }>("/api/runs/trigger", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchBlacklist(includeInactive = false) {
  return requestJson<{ items: BlacklistRule[]; total: number }>(
    `/api/blacklist?include_inactive=${includeInactive}`
  );
}

export function addBlacklistRule(keyword: string, reason?: string) {
  return requestJson<BlacklistRule>("/api/blacklist", {
    method: "POST",
    body: JSON.stringify({ keyword, reason: reason || null }),
  });
}

export function deleteBlacklistRule(keyword: string) {
  const encoded = keyword
    .split("/")
    .map((seg) => encodeURIComponent(seg))
    .join("/");
  return requestJson<{ deleted: boolean; keyword: string }>(
    `/api/blacklist/${encoded}`,
    {
      method: "DELETE",
    }
  );
}

export function fetchNegativeSamples() {
  return requestJson<{ items: NegativeSample[]; total: number }>(
    "/api/negative-samples"
  );
}

export function fetchPreferences() {
  return requestJson<PreferencesResponse>("/api/preferences");
}

export function savePreferenceProfile(payload: {
  summary_md: string;
  preferred_patterns: string[];
  rejected_patterns: string[];
  suggested_blacklist: string[];
}) {
  return requestJson<PreferenceProfile>("/api/preferences", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function distillPreferenceProfile() {
  return requestJson<PreferenceProfile>("/api/preferences/distill", {
    method: "POST",
  });
}

export function fetchDigests(limit = 20) {
  return requestJson<{
    items: DigestEdition[];
    total: number;
    has_telegram_channel: boolean;
  }>(`/api/digests?limit=${limit}`);
}

export function generateDigest(payload: {
  days?: number;
  opportunity_ids?: string[];
  edition_key?: string;
  topic?: string;
  max_opportunities?: number;
}) {
  return requestJson<DigestEdition>("/api/digests/generate", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function patchDigest(
  editionId: string,
  payload: {
    title?: string;
    subtitle?: string;
    drafts_json?: Partial<DigestDrafts>;
    is_public?: boolean;
  }
) {
  return requestJson<DigestEdition>(
    `/api/digests/${encodeURIComponent(editionId)}`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    }
  );
}

export function publishDigestTelegram(
  editionId: string,
  customHtml?: string
) {
  return requestJson<{
    edition: DigestEdition;
    delivery: { ok: boolean; message_id: string | null; channel_id: string };
  }>(`/api/digests/${encodeURIComponent(editionId)}/publish/telegram`, {
    method: "POST",
    body: JSON.stringify(
      customHtml !== undefined ? { custom_html: customHtml } : {}
    ),
  });
}

export function fetchPublicDigest(editionId?: string) {
  const qs = editionId ? `?edition_id=${encodeURIComponent(editionId)}` : "";
  return requestJson<PublicDigestResponse>(`/api/public/digest${qs}`);
}

export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const diffSec = Math.floor((Date.now() - d.getTime()) / 1000);
  if (diffSec < 0) {
    const ahead = Math.abs(diffSec);
    if (ahead < 60) return "1 分钟内";
    if (ahead < 3600) return `${Math.floor(ahead / 60)} 分钟后`;
    if (ahead < 86400) return `${Math.floor(ahead / 3600)} 小时后`;
  }
  if (diffSec < 60 && diffSec >= 0) return "刚刚";
  if (diffSec < 3600 && diffSec > 0) return `${Math.floor(diffSec / 60)} 分钟前`;
  if (diffSec < 86400 && diffSec > 0) return `${Math.floor(diffSec / 3600)} 小时前`;
  return d.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}
