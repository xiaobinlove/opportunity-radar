-- Opportunity Radar v0.4 增量迁移：Deep Dive 深度研报与 7 天落地执行包
-- 支持幂等重复执行

create table if not exists public.opportunity_reports (
  id uuid primary key default gen_random_uuid(),
  opportunity_id uuid not null references public.opportunities(id) on delete cascade,
  version integer not null default 1,
  verdict text not null default '谨慎试水',
  executive_summary text not null,
  competitors_json jsonb not null default '[]'::jsonb,
  positioning_md text not null,
  mvp_blueprint_md text not null,
  gtm_assets_json jsonb not null default '{}'::jsonb,
  citations_json jsonb not null default '[]'::jsonb,
  estimated_cost_usd numeric(10, 4) not null default 0,
  created_at timestamptz not null default now()
);

create index if not exists idx_opportunity_reports_opp_ver
  on public.opportunity_reports (opportunity_id, version desc);
