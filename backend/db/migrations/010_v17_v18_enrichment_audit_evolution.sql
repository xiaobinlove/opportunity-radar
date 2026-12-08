-- Opportunity Radar v1.7 + v1.8 增量迁移：
-- 打分前外部验证快照、探索位/排序理由、行动漏斗真标签、盲审漏报率与扩源提案箱
-- 支持幂等重复执行

alter table if exists public.opportunities
  add column if not exists enrichment_json jsonb;

alter table if exists public.opportunities
  add column if not exists validation_outcome text not null default 'none'
    check (validation_outcome in ('none', 'landing_page', 'interview_positive', 'paid_intent', 'first_revenue'));

alter table if exists public.opportunities
  add column if not exists rerank_reason text;

alter table if exists public.opportunities
  add column if not exists is_exploration boolean not null default false;

alter table if exists public.raw_signals
  add column if not exists audit_verdict text
    check (audit_verdict is null or audit_verdict in ('true_negative', 'false_negative'));

alter table if exists public.raw_signals
  add column if not exists audited_at timestamptz;

create index if not exists idx_raw_signals_audit
  on public.raw_signals (status, audit_verdict, fetched_at desc);

create table if not exists public.source_proposals (
  id uuid primary key default gen_random_uuid(),
  target_source_name text not null,
  proposal_type text not null,
  proposed_value text not null,
  rationale text not null default '',
  status text not null default 'pending'
    check (status in ('pending', 'approved', 'rejected')),
  created_at timestamptz not null default now(),
  resolved_at timestamptz
);

create index if not exists idx_source_proposals_status
  on public.source_proposals (status, created_at desc);
