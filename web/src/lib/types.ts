export type UserFeedback = "unreviewed" | "starred" | "archived" | "dismissed";
export type WorkflowStage =
  | "inbox"
  | "researching"
  | "validating"
  | "launched"
  | "archived";
export type OpportunityQuadrant = "priority" | "market_only" | "niche_fit" | "skip";
export type OpportunityTrack = "early_bird" | "rising_wave" | "oss_workflow";
export type OpportunityKind =
  | "tool_product"
  | "content_site"
  | "productized_service"
  | "digital_asset"
  | "acquire_or_arbitrage";
export type EvidenceTier =
  | "verified_web_revenue"
  | "self_reported_revenue"
  | "app_store_revenue"
  | "verified_revenue"
  | "traffic_or_traction"
  | "inferred_hypothesis";
export type FreeCeilingVerdict =
  | "no_good_free"
  | "free_has_clear_gap"
  | "free_core_paid_layer"
  | "free_good_enough_kill";
export type AiZeroClickRisk =
  | "low"
  | "chatgpt_replaceable"
  | "zero_click_or_adsense_only";
export type SearchVolumeVerdict =
  | "verified_high"
  | "verified_mid"
  | "verified_low"
  | "unverified_null"
  | "unverified_degraded"
  | "disabled";
export type EnrichmentStatus = "ok" | "degraded" | "failed";
export type CostBillingTier = "zero_low_cost" | "medium_high_ai_credits";
export type SourceRole = "demand" | "supply" | "validation";
export type ValidationOutcome =
  | "none"
  | "landing_page"
  | "interview_positive"
  | "paid_intent"
  | "first_revenue";

export interface SearchVolumeItem {
  keyword: string;
  search_volume?: number | null;
  competition?: string | null;
  competition_index?: number | null;
  cpc?: number | null;
}

export interface SearchVolumeSummary {
  provider: "dataforseo" | "dataforseo_error" | "disabled" | string;
  queried_keywords?: string[];
  items?: SearchVolumeItem[];
  max_monthly_volume?: number | null;
  total_monthly_volume?: number;
  any_volume_found?: boolean;
  verdict?: SearchVolumeVerdict;
  error_reason?: string | null;
  error_detail?: string | null;
}

export interface OpportunityEnrichment {
  enrichment_status?: EnrichmentStatus;
  enrichment_error?: string | null;
  query?: string;
  candidate_keywords?: string[];
  search_volume?: SearchVolumeSummary | null;
  autocomplete_suggestions?: string[];
  github_repos?: Array<{
    name: string;
    stars: number;
    url: string;
    description?: string;
  }>;
  market_competitors?: Array<{
    title: string;
    url: string;
    snippet?: string;
  }>;
  free_alternatives?: Array<{
    title: string;
    url: string;
    snippet?: string;
  }>;
  free_alternatives_probed?: Array<{
    domain: string;
    url: string;
    title?: string;
    fetched?: boolean;
    free_signals?: string[];
    limit_signals?: string[];
    is_strong_free?: boolean;
  }>;
  competitor_pricing?: Array<{
    name: string;
    domain: string;
    pricing_url?: string;
    prices?: string[];
    has_paid_tier?: boolean;
    has_free_tier?: boolean;
    crux_rank?: number | null;
    crux_bucket?: string;
  }>;
  revenue_proof?: {
    level: "verified_direct" | "pricing_plus_traffic" | "pricing_only" | "unverified_or_free" | string;
    has_direct_revenue?: boolean;
    direct_mrr_usd?: number | null;
    direct_arr_usd?: number | null;
    direct_revenue_30d_usd?: number | null;
    grossing_rank?: number | null;
    paid_competitor_count?: number;
    sample_prices?: string[];
    summary: string;
  } | null;
  crux_traffic?: {
    domain: string;
    in_crux: boolean;
    rank?: number | null;
    bucket_label: string;
    evidence_level?: string;
  } | null;
  search_provider?: string;
  verified?: boolean;
}

export interface MoneyPlayV2 {
  how_money_flows: string;
  who_is_earning: string;
  first_week_action: string;
  revenue_ceiling: string;
  biggest_risk: string;
}

export interface FounderGateCheck {
  mvp_within_1_week: boolean;
  zero_cash_acquisition: boolean;
  lightweight_ops: boolean;
  creem_friendly: boolean;
  violated_rules?: string[];
}

export interface PracticeReadinessV2 {
  one_week_mvp: string;
  paywall_design: string;
  zero_cash_channel: string;
}

export interface OpportunityCardV2 {
  positioning_contrast: string;
  workflow_steps: {
    input: string;
    free_hook: string;
    paid_trigger: string;
  };
  money_play?: MoneyPlayV2 | null;
  cost_billing_tier: CostBillingTier;
  unit_cost_estimate: string;
  evidence_tier: EvidenceTier;
  evidence_tier_note: string;
  cheapest_free_alternative: string;
  free_ceiling_verdict: FreeCeilingVerdict;
  ai_zero_click_risk?: AiZeroClickRisk;
  search_volume_verdict?: SearchVolumeVerdict;
  enrichment_status?: EnrichmentStatus;
  founder_gate?: FounderGateCheck | null;
  practice_readiness?: PracticeReadinessV2 | null;
  benchmarks: Array<{
    name: string;
    url: string;
    pricing_or_traction: string;
  }>;
  entry_angle:
    | "new_keyword"
    | "unbundle_bloated"
    | "oss_to_web"
    | "vertical_niche"
    | "multilingual_arb"
    | "content_affiliate"
    | "ai_service_first"
    | "acquire_optimize";
  entry_angle_detail: string;
  cold_start_pack: {
    search_keywords: string[];
    chrome_hook: string;
    launch_play: string;
  };
  second_stage_multilingual_note?: string;
  honest_red_flag: string;
}

export interface PersonalFitBreakdown {
  skill_fit: number;
  channel_fit: number;
  time_feasibility: number;
  interest_fit: number;
}

export interface OpportunityScores {
  // v2.3 赚钱思路 5 维评分
  revenue_proof?: number;
  launch_speed_cost?: number;
  replicability?: number;
  ceiling_sustainability?: number;
  founder_alignment?: number;
  // v2.0 4 维评分
  cold_start_clarity?: number;
  monetization_margin?: number;
  entry_window?: number;
  lightweight_verifiability?: number;
  // v0.2 5 维评分兼容
  willingness_to_pay?: number;
  mvp_feasibility?: number;
  competition_gap?: number;
  acquisition_clarity?: number;
  retention_compounding?: number;
  // Backward compatibility with v0.1 scores
  ai_leverage?: number;
  validation_speed?: number;
}

export interface EvidenceUrlItem {
  platform?: string;
  url: string;
  title?: string;
  seen_at?: string;
}

export interface Opportunity {
  id: string;
  title: string;
  opportunity_kind?: OpportunityKind | null;
  category: string;
  opportunity_track?: OpportunityTrack | null;
  card_v2_json?: OpportunityCardV2 | null;
  total_score: number;
  scores: OpportunityScores;
  personal_fit_score?: number | null;
  personal_fit_breakdown?: PersonalFitBreakdown | null;
  personal_fit_reason?: string | null;
  quadrant?: OpportunityQuadrant | null;
  theme_id?: string | null;
  enrichment_json?: OpportunityEnrichment | null;
  validation_outcome?: ValidationOutcome;
  rerank_reason?: string | null;
  is_exploration?: boolean;
  target_audience: string;
  pain_point_summary: string;
  monetization_model: string;
  mvp_action: string;
  acquisition_channel: string;
  risks_and_traps: string;
  tags: string[];
  core_evidence: string;
  evidence_urls: EvidenceUrlItem[];
  source_platforms: string[];
  mention_count: number;
  pushed_at: string | null;
  user_feedback: UserFeedback;
  user_notes: string | null;
  feedback_tags?: string[];
  first_seen_at: string;
  last_seen_at: string;
  workflow_stage: WorkflowStage;
  deep_dive_status: string;
  is_public: boolean;
  telegram_message_id?: number | null;
  similarity?: number;
}

export interface LinkedSignal {
  id: string;
  source_platform: string;
  source_name: string;
  url: string;
  title: string;
  triage_signal_type: string | null;
  triage_core_evidence: string | null;
  fetched_at: string;
  published_at: string | null;
}

export interface CompetitorItem {
  name: string;
  url: string;
  pricing: string;
  core_features: string;
  key_weaknesses: string;
  differentiation_angle: string;
}

export interface LandingPageCopy {
  headline: string;
  subheadline: string;
  bullet_points: string[];
  cta: string;
}

export interface CommunityPostDraft {
  channel: string;
  title: string;
  body: string;
}

export interface GtmAssets {
  landing_page_zh?: LandingPageCopy;
  landing_page_en?: LandingPageCopy;
  community_posts?: CommunityPostDraft[];
  seo_keywords?: string[];
}

export interface ReportCitation {
  title: string;
  url: string;
  query: string;
  provider?: string;
}

export interface OpportunityReport {
  id: string;
  opportunity_id: string;
  version: number;
  verdict: string;
  executive_summary: string;
  competitors_json: CompetitorItem[];
  positioning_md: string;
  mvp_blueprint_md: string;
  gtm_assets_json: GtmAssets;
  citations_json: ReportCitation[];
  estimated_cost_usd: number;
  created_at: string;
}

export interface OpportunityDetail extends Opportunity {
  linked_signals: LinkedSignal[];
  latest_report?: OpportunityReport | null;
  theme?: ProblemTheme | null;
}

export type ThemeStatus = "emerging" | "accelerating" | "validated" | "archived";

export interface ThemeEvidenceBreakdown {
  volume_score: number;
  diversity_score: number;
  velocity_score: number;
  paid_density_score: number;
}

export interface ThemeEvidenceTimelineItem {
  platform: string;
  url: string;
  title: string;
  seen_at?: string | null;
  opportunity_id: string;
  opportunity_title: string;
}

export interface ProblemTheme {
  id: string;
  title: string;
  summary: string;
  category: string;
  status: ThemeStatus;
  is_watched: boolean;
  watch_notes?: string | null;
  evidence_count: number;
  opportunity_count: number;
  source_platforms: string[];
  paid_evidence_count: number;
  recent_7d_count: number;
  evidence_score: number;
  avg_opportunity_score: number;
  max_personal_fit_score?: number | null;
  theme_score: number;
  first_seen_at: string;
  last_seen_at: string;
  last_alerted_at?: string | null;
  last_alert_type?: string | null;
}

export interface ProblemThemeDetail extends ProblemTheme {
  evidence_breakdown: ThemeEvidenceBreakdown;
  opportunities: Opportunity[];
  evidence_timeline: ThemeEvidenceTimelineItem[];
}

export interface ThemesListResponse {
  items: ProblemTheme[];
  total: number;
  limit: number;
  offset: number;
  summary: {
    total_themes: number;
    accelerating_count: number;
    watched_count: number;
    validated_count: number;
  };
}

export interface RunProgress {
  stage: "starting" | "collecting" | "triage" | "dedup" | "scoring" | "notifying" | string;
  stage_label: string;
  current_source?: string;
  source_index?: number;
  source_total?: number;
  source_state?: "running" | "cooldown" | "done" | "error" | string;
  collected?: number;
  inserted?: number;
  pending_total?: number;
  triage_done?: number;
  triage_passed?: number;
  scored?: number;
  started_at?: string;
  updated_at?: string;
}

export interface RunRejectReason {
  reason: string;
  count: number;
}

export interface FunnelStats {
  collected?: number;
  inserted?: number;
  pending_processed?: number;
  triage_passed?: number;
  triage_rejected?: number;
  merged?: number;
  batch_merged?: number;
  scored?: number;
  pushed?: number;
  estimated_cost_usd?: number;
  budget_guard_triggered?: boolean;
  duration_seconds?: number;
  outcome?:
    | "new_opportunities"
    | "merged_only"
    | "all_rejected"
    | "no_new_signals"
    | "budget_guard"
    | "collected_only"
    | "failed"
    | string;
  outcome_label?: string;
  outcome_detail?: string;
  top_reject_reasons?: RunRejectReason[];
  error_sources?: Array<{ source: string; error: string }>;
  run_id?: string;
}

export interface RunOutcomeSummary {
  run_id: string | null;
  status: "completed" | "failed" | string;
  outcome?: string | null;
  outcome_label?: string | null;
  outcome_detail?: string | null;
  top_reject_reasons?: RunRejectReason[];
  error_sources?: Array<{ source: string; error: string }>;
  duration_seconds?: number | null;
  funnel_stats?: FunnelStats | null;
  finished_at?: string | null;
}

export interface SchedulerStatus {
  enabled: boolean;
  started: boolean;
  cron: string;
  timezone: string;
  is_running: boolean;
  next_run_time: string | null;
  last_trigger_at: string | null;
  last_finished_at: string | null;
  last_error: string | null;
  progress?: RunProgress | null;
  last_run_id?: string | null;
  last_run_summary?: RunOutcomeSummary | null;
  weekly_digest_enabled?: boolean;
  weekly_digest_cron?: string;
  next_weekly_digest_time?: string | null;
}

export interface EnrichmentConfigStatus {
  enable_dataforseo: boolean;
  dataforseo_configured: boolean;
  dataforseo_login_masked: string;
  dataforseo_location_code: number;
  dataforseo_language_code: string;
  dataforseo_balance_usd?: number | null;
  dataforseo_estimated_runs_left?: number | null;
  dataforseo_balance_status?: "ok" | "low" | "exhausted" | "unconfigured" | "unknown" | string;
  dataforseo_balance_error?: string | null;
  enable_pre_score_enrichment: boolean;
  enrichment_max_candidates: number;
  serper_configured: boolean;
  crux_enabled: boolean;
}

export interface HealthResponse {
  status: string;
  version?: string;
  repository_type: string;
  scheduler: SchedulerStatus;
  llm?: {
    provider: string;
    triage_model: string;
    scorer_model: string;
  };
}

export interface SourceRunMetric {
  platform?: string;
  collected?: number;
  inserted?: number;
  triage_total?: number;
  triage_passed?: number;
  triage_rejected?: number;
  pass_rate?: number;
  skipped_reason?: string;
  cooldown_remaining_hours?: number;
  error?: string | null;
}

export interface PipelineRun {
  id: string;
  started_at: string;
  finished_at: string | null;
  status: "running" | "completed" | "failed";
  source_stats_json: Record<string, SourceRunMetric>;
  funnel_stats_json: FunnelStats;
  estimated_cost_usd: number;
  error_summary: string | null;
}

export interface RunSignalItem {
  id: string;
  source_platform: string;
  source_name: string;
  url: string;
  title: string;
  author: string | null;
  status: "pending" | "rejected" | "merged" | "scored" | "error" | string;
  triage_signal_type: string | null;
  triage_reject_reason: string | null;
  triage_core_evidence: string | null;
  linked_opportunity_id: string | null;
  fetched_at: string;
  published_at: string | null;
  run_id: string | null;
  rescued_at: string | null;
  rescue_note: string | null;
  content_preview: string;
}

export interface RunSignalsResponse {
  run: PipelineRun;
  items: RunSignalItem[];
  counts: {
    total: number;
    pending: number;
    rejected: number;
    merged: number;
    scored: number;
    error: number;
  };
  fallback_by_time: boolean;
}

export interface DashboardSummary {
  total_opportunities: number;
  high_score_count: number;
  today_new_count: number;
  starred_count: number;
  dismissed_count: number;
  researching_count: number;
  resonance_count: number;
  star_rate: number;
  category_distribution: Record<string, number>;
  recent_runs: PipelineRun[];
  estimated_cost_7d_usd: number;
  scheduler: SchedulerStatus;
}

export interface SourceHealth {
  id?: string;
  source_name: string;
  source_platform: string;
  collector_type: string;
  source_role?: SourceRole;
  enabled: boolean;
  config_json?: Record<string, unknown>;
  last_run_at: string | null;
  last_error: string | null;
  metrics: {
    runs_count: number;
    collected_7d: number;
    inserted_7d: number;
    triage_total_7d: number;
    triage_passed_7d: number;
    avg_pass_rate: number;
  };
  quality?: {
    total_opps: number;
    starred_count: number;
    dismissed_count: number;
    reviewed_count: number;
    star_rate: number;
    false_positive_rate: number;
  };
  health?: {
    health_status: "healthy" | "warning" | "broken";
    health_note: string;
    consecutive_zero_runs: number;
    error_rate: number;
    observed_runs: number;
  } | null;
  roi?: {
    is_free_tier: boolean;
    cost_30d_usd: number;
    starred_count: number;
    dismissed_count: number;
    stars_per_dollar: number;
    bandit_alpha: number;
    bandit_beta: number;
    bandit_mean: number;
    bandit_sample: number;
    budget_recommendation: "boost" | "keep" | "trim";
  } | null;
}

export interface NorthStarMetrics {
  precision_at_5: number;
  precision_sample_size: number;
  weekly_actionable_themes: number;
  validated_action_count: number;
  false_negative_rate: number;
  audited_total: number;
  false_negative_count: number;
  true_negative_count: number;
  broken_sources_count: number;
  source_roi_top: Array<{
    source_name: string;
    stars_per_dollar: number;
    bandit_mean: number;
    budget_recommendation: "boost" | "keep" | "trim";
    health_status: string;
    is_free_tier: boolean;
  }>;
}

export interface RejectedAuditItem {
  id: string;
  source_platform: string;
  source_name: string;
  url: string;
  title: string;
  triage_signal_type: string | null;
  triage_reject_reason: string | null;
  content_preview: string;
  fetched_at: string;
  audit_verdict?: "true_negative" | "false_negative" | null;
}

export interface AuditStats {
  audited_total: number;
  false_negative_count: number;
  true_negative_count: number;
  false_negative_rate: number;
}

export interface SourceProposal {
  id: string;
  target_source_name: string;
  proposal_type: string;
  proposed_value: string;
  rationale: string;
  status: "pending" | "approved" | "rejected";
  created_at: string;
  resolved_at?: string | null;
}

export interface BlacklistRule {
  id?: string;
  keyword: string;
  reason: string | null;
  active: boolean;
  created_at?: string;
}

export interface NegativeSample {
  id: string;
  title: string;
  category: string;
  total_score: number;
  pain_point_summary: string;
  user_notes: string | null;
  feedback_tags?: string[];
  user_feedback?: UserFeedback;
  source_platforms?: string[];
}

export interface FounderProfile {
  skills: string[];
  channels_assets: string[];
  weekly_hours: number;
  target_mrr_usd: number;
  preferred_models: string[];
  hard_exclusions: string[];
  bio_notes: string;
}

export interface FounderProfileResponse {
  profile: FounderProfile;
  configured: boolean;
  updated_at?: string | null;
  presets: {
    skills: string[];
    channels_assets: string[];
    preferred_models: string[];
    hard_exclusions: string[];
  };
}

export interface SupplySignalItem {
  id: string;
  source_platform: string;
  source_name: string;
  url: string;
  title: string;
  raw_content: string;
  author: string | null;
  published_at: string | null;
  fetched_at: string;
  engagement_meta?: Record<string, unknown>;
}

export interface PreferenceProfile {
  id?: string;
  profile_key: string;
  summary_md: string;
  preferred_patterns: string[];
  rejected_patterns: string[];
  suggested_blacklist: string[];
  sample_counts: Record<string, number>;
  updated_at?: string;
}

export interface PreferencesResponse {
  profile: PreferenceProfile | null;
  starred_samples: NegativeSample[];
  dismissed_samples: NegativeSample[];
  reason_presets: {
    starred: string[];
    dismissed: string[];
  };
}

export interface DigestCluster {
  cluster_index: number;
  theme: string;
  category: string;
  avg_score: number;
  opportunity_ids: string[];
  opportunity_titles: string[];
  summary: string;
}

export interface DigestDrafts {
  telegram_html: string;
  xiaohongshu_md: string;
  wechat_md: string;
  newsletter_md: string;
}

export interface DigestEdition {
  id: string;
  edition_key: string;
  title: string;
  subtitle: string;
  period_days: number;
  opportunity_ids: string[];
  clusters_json: DigestCluster[];
  drafts_json: DigestDrafts;
  is_public: boolean;
  published_telegram_at: string | null;
  telegram_message_id: string | null;
  estimated_cost_usd: number;
  created_at: string;
  updated_at: string;
}

export interface PublicOpportunity {
  id: string;
  title: string;
  opportunity_kind?: OpportunityKind | null;
  category: string;
  opportunity_track?: OpportunityTrack | null;
  card_v2_json?: OpportunityCardV2 | null;
  total_score: number;
  scores?: Record<string, number>;
  target_audience: string;
  pain_point_summary: string;
  monetization_model: string;
  mvp_action: string;
  acquisition_channel?: string;
  risks_and_traps?: string;
  tags: string[];
  source_platforms: string[];
  mention_count: number;
  first_seen_at: string;
  last_seen_at: string;
  workflow_stage: string;
  is_public: boolean;
}

export interface PublicDigestEdition {
  id: string;
  edition_key: string;
  title: string;
  subtitle: string;
  period_days: number;
  clusters_json: DigestCluster[];
  drafts_json: {
    newsletter_md: string;
  };
  is_public: boolean;
  created_at: string;
  updated_at: string;
}

export interface PublicDigestResponse {
  active_edition: PublicDigestEdition | null;
  editions: PublicDigestEdition[];
  opportunities: PublicOpportunity[];
  total_opportunities: number;
}

export type LlmProviderType = "gemini" | "openai_compatible" | "deepseek" | "auto";
export type ReasoningEffortType = "none" | "low" | "medium" | "high" | "max";
export type OpenAiWireApiType = "responses" | "chat_completions";

export interface LlmPreset {
  id: string;
  name: string;
  description: string;
  llm_provider: LlmProviderType;
  llm_triage_model: string;
  llm_scorer_model: string;
  llm_triage_reasoning_effort: ReasoningEffortType;
  llm_scorer_reasoning_effort: ReasoningEffortType;
  openai_wire_api: OpenAiWireApiType;
}

export interface LlmConfigStatus {
  llm_provider: LlmProviderType;
  llm_triage_model: string;
  llm_scorer_model: string;
  llm_triage_reasoning_effort: ReasoningEffortType;
  llm_scorer_reasoning_effort: ReasoningEffortType;
  embedding_model: string;
  openai_wire_api: OpenAiWireApiType;
  openai_base_url: string;
  providers: {
    gemini: { configured: boolean; label: string };
    openai_compatible: {
      configured: boolean;
      base_url: string;
      wire_api: string;
      label: string;
    };
    deepseek: { configured: boolean; base_url: string; label: string };
  };
  presets: LlmPreset[];
}

export interface LlmTestResult {
  ok: boolean;
  latency_ms: number;
  provider: string;
  model: string;
  wire_api: string;
  usage: {
    calls: number;
    prompt_tokens: number;
    completion_tokens: number;
    estimated_cost_usd: number;
  };
  note: string | null;
  error: string | null;
}
