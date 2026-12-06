-- Opportunity Radar v1.0 增量迁移：Weekly Digest 情报周报出版物与多渠道草稿
-- 支持幂等重复执行

create table if not exists public.digest_editions (
  id uuid primary key default gen_random_uuid(),
  edition_key text not null,
  title text not null,
  subtitle text not null default '',
  period_days integer not null default 7,
  opportunity_ids jsonb not null default '[]'::jsonb,
  clusters_json jsonb not null default '[]'::jsonb,
  drafts_json jsonb not null default '{}'::jsonb,
  is_public boolean not null default false,
  published_telegram_at timestamptz,
  telegram_message_id text,
  estimated_cost_usd numeric(10, 4) not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_digest_editions_created_at
  on public.digest_editions (created_at desc);

create index if not exists idx_digest_editions_public_created
  on public.digest_editions (is_public, created_at desc);

alter table public.opportunities
  add column if not exists is_public boolean not null default false;
