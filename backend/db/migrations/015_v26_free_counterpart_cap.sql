-- Opportunity Radar v2.6 增量迁移：免费对面封顶审计字段（raw_total_score / score_cap_reason / free_counterpart_checked_at）
-- 支持幂等重复执行

alter table if exists public.opportunities
  add column if not exists raw_total_score integer
    check (raw_total_score is null or (raw_total_score >= 0 and raw_total_score <= 100));

alter table if exists public.opportunities
  add column if not exists score_cap_reason text;

alter table if exists public.opportunities
  add column if not exists free_counterpart_checked_at timestamptz;

-- 存量基线回填：未设置 raw_total_score 的记录先用当前 total_score 兜底
update public.opportunities
  set raw_total_score = total_score
  where raw_total_score is null;

create index if not exists idx_opportunities_score_cap_reason
  on public.opportunities (score_cap_reason)
  where score_cap_reason is not null;

create index if not exists idx_opportunities_free_checked_at
  on public.opportunities (free_counterpart_checked_at);
