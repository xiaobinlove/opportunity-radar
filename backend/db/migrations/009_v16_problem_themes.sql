-- Opportunity Radar v1.6 增量迁移：需求主题聚类（problem_themes）与 Watchlist 订阅
-- 支持幂等重复执行

create table if not exists public.problem_themes (
  id uuid primary key default gen_random_uuid(),
  title text not null,
  summary text not null default '',
  category text not null default '微工具/垂直SaaS',
  status text not null default 'emerging'
    check (status in ('emerging', 'accelerating', 'validated', 'archived')),
  is_watched boolean not null default false,
  watch_notes text,
  evidence_count integer not null default 1,
  opportunity_count integer not null default 1,
  source_platforms text[] not null default '{}',
  paid_evidence_count integer not null default 0,
  recent_7d_count integer not null default 1,
  evidence_score integer not null default 0
    check (evidence_score >= 0 and evidence_score <= 100),
  avg_opportunity_score integer not null default 0,
  max_personal_fit_score integer,
  theme_score integer not null default 0
    check (theme_score >= 0 and theme_score <= 100),
  centroid_embedding vector(1536),
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  last_alerted_at timestamptz,
  last_alert_type text
);

create index if not exists idx_problem_themes_score
  on public.problem_themes (theme_score desc);

create index if not exists idx_problem_themes_watched
  on public.problem_themes (is_watched, last_seen_at desc);

create index if not exists idx_problem_themes_last_seen
  on public.problem_themes (last_seen_at desc);

create index if not exists idx_problem_themes_embedding_hnsw
  on public.problem_themes using hnsw (centroid_embedding vector_cosine_ops);

alter table if exists public.opportunities
  add column if not exists theme_id uuid references public.problem_themes(id) on delete set null;

create index if not exists idx_opportunities_theme_id
  on public.opportunities (theme_id);
