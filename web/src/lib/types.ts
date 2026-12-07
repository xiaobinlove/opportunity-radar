export type UserFeedback = "unreviewed" | "starred" | "archived" | "dismissed";
export type WorkflowStage =
  | "inbox"
  | "researching"
  | "validating"
  | "launched"
  | "archived";

export interface OpportunityScores {
  willingness_to_pay: number;
  mvp_feasibility?: number;
  competition_gap: number;
  acquisition_clarity: number;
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
  category: string;
  total_score: number;
  scores: OpportunityScores;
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
  weekly_digest_enabled?: boolean;
  weekly_digest_cron?: string;
  next_weekly_digest_time?: string | null;
}

export interface HealthResponse {
  status: string;
  repository_type: string;
  scheduler: SchedulerStatus;
}

export interface SourceRunMetric {
  platform?: string;
  collected?: number;
  inserted?: number;
  triage_total?: number;
  triage_passed?: number;
  triage_rejected?: number;
  pass_rate?: number;
  error?: string | null;
}

export interface PipelineRun {
  id: string;
  started_at: string;
  finished_at: string | null;
  status: "running" | "completed" | "failed";
  source_stats_json: Record<string, SourceRunMetric>;
  funnel_stats_json: Record<string, number>;
  estimated_cost_usd: number;
  error_summary: string | null;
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
  category: string;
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
