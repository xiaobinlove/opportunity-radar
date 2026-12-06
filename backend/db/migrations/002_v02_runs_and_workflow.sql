-- Opportunity Radar v0.2 增量迁移：运行台账与工作流状态
-- 支持幂等重复执行

-- 1. 运行台账表：记录每次管道执行的分源指标、漏斗统计与估算成本
create table if not exists public.pipeline_runs (
  id uuid primary key default gen_random_uuid(),
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  status text not null default 'running' check (status in ('running', 'completed', 'failed')),
  source_stats_json jsonb not null default '{}'::jsonb,
  funnel_stats_json jsonb not null default '{}'::jsonb,
  estimated_cost_usd numeric(10, 4) not null default 0,
  error_summary text
);

create index if not exists idx_pipeline_runs_started_at
  on public.pipeline_runs (started_at desc);

-- 2. opportunities 表增量字段：工作流状态、深挖状态、公开标识与 TG 消息 ID
alter table public.opportunities
  add column if not exists workflow_stage text not null default 'inbox';

alter table public.opportunities
  drop constraint if exists chk_opportunities_workflow_stage;
alter table public.opportunities
  add constraint chk_opportunities_workflow_stage
  check (workflow_stage in ('inbox', 'researching', 'validating', 'launched', 'archived'));

alter table public.opportunities
  add column if not exists deep_dive_status text not null default 'none';

alter table public.opportunities
  drop constraint if exists chk_opportunities_deep_dive_status;
alter table public.opportunities
  add constraint chk_opportunities_deep_dive_status
  check (deep_dive_status in ('none', 'queued', 'running', 'done', 'failed'));

alter table public.opportunities
  add column if not exists is_public boolean not null default false;

alter table public.opportunities
  add column if not exists telegram_message_id bigint;

create index if not exists idx_opportunities_workflow_stage
  on public.opportunities (workflow_stage);

create index if not exists idx_opportunities_dismissed_recent
  on public.opportunities (last_seen_at desc)
  where user_feedback = 'dismissed';
