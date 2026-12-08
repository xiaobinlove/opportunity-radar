-- Opportunity Radar v1.5 增量迁移：创始人画像双轴评分（个人适配度 + 四象限）与数据源角色分层
-- 支持幂等重复执行

alter table if exists public.opportunities
  add column if not exists personal_fit_score integer
    check (personal_fit_score is null or (personal_fit_score >= 0 and personal_fit_score <= 100));

alter table if exists public.opportunities
  add column if not exists personal_fit_breakdown jsonb;

alter table if exists public.opportunities
  add column if not exists personal_fit_reason text;

alter table if exists public.opportunities
  add column if not exists quadrant text
    check (quadrant is null or quadrant in ('priority', 'market_only', 'niche_fit', 'skip'));

create index if not exists idx_opportunities_personal_fit
  on public.opportunities (personal_fit_score desc);

create index if not exists idx_opportunities_quadrant
  on public.opportunities (quadrant);

alter table if exists public.sources_config
  add column if not exists source_role text not null default 'demand'
    check (source_role in ('demand', 'supply', 'validation'));

alter table if exists public.raw_signals
  add column if not exists source_role text not null default 'demand'
    check (source_role in ('demand', 'supply', 'validation'));

create index if not exists idx_raw_signals_source_role_status
  on public.raw_signals (source_role, status, fetched_at desc);
