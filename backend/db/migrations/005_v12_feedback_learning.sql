-- Opportunity Radar v1.2 增量迁移：带理由反馈标签与 AI 选品偏好画像
-- 支持幂等重复执行

alter table public.opportunities
  add column if not exists feedback_tags text[] not null default '{}';

create index if not exists idx_opportunities_feedback_tags
  on public.opportunities using gin (feedback_tags);

create table if not exists public.preference_profiles (
  id uuid primary key default gen_random_uuid(),
  profile_key text not null unique default 'default',
  summary_md text not null default '',
  preferred_patterns jsonb not null default '[]'::jsonb,
  rejected_patterns jsonb not null default '[]'::jsonb,
  suggested_blacklist jsonb not null default '[]'::jsonb,
  sample_counts jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);
