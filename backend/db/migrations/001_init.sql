-- Opportunity Radar (Deep Scraping Edition)
-- 适用环境：Supabase (PostgreSQL 15+ with pgvector)
-- 使用方式：直接粘贴到 Supabase Dashboard -> SQL Editor 中执行

-- 1. 启用所需扩展
create extension if not exists "pgcrypto";
create extension if not exists "vector";

-- 2. 数据源配置表（可选：与 config/sources.yaml 同步，用于记录运行状态与通过率）
create table if not exists public.sources_config (
  id uuid primary key default gen_random_uuid(),
  source_name text not null unique,
  source_platform text not null,
  collector_type text not null check (collector_type in ('api_rss', 'firecrawl', 'apify')),
  config_json jsonb not null default '{}'::jsonb,
  enabled boolean not null default true,
  last_run_at timestamptz,
  last_error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- 3. 原始信号池（URL 硬去重 + 初筛状态追踪）
create table if not exists public.raw_signals (
  id uuid primary key default gen_random_uuid(),
  url_hash text not null unique,
  source_platform text not null,
  source_name text not null,
  url text not null,
  title text not null,
  raw_content text not null,
  author text,
  engagement_meta jsonb not null default '{}'::jsonb,
  published_at timestamptz,
  -- 处理状态：pending(待初筛) / rejected(初筛淘汰) / merged(语义去重合入旧机会) / scored(已生成新机会) / error(处理异常)
  status text not null default 'pending' check (status in ('pending', 'rejected', 'merged', 'scored', 'error')),
  triage_signal_type text,
  triage_reject_reason text,
  triage_core_evidence text,
  linked_opportunity_id uuid,
  fetched_at timestamptz not null default now()
);

create index if not exists idx_raw_signals_status on public.raw_signals (status);
create index if not exists idx_raw_signals_fetched_at on public.raw_signals (fetched_at desc);
create index if not exists idx_raw_signals_platform on public.raw_signals (source_platform);

-- 4. 机会卡片库（阶段 2 深评结果 + 向量检索 + 多源共振计数 + 人工反馈）
create table if not exists public.opportunities (
  id uuid primary key default gen_random_uuid(),
  title text not null,
  category text not null,
  total_score integer not null check (total_score >= 0 and total_score <= 100),
  scores jsonb not null,
  target_audience text not null,
  pain_point_summary text not null,
  monetization_model text not null,
  mvp_action text not null,
  acquisition_channel text not null,
  risks_and_traps text not null,
  tags text[] not null default '{}',
  -- 溯源与多源共振
  core_evidence text not null,
  evidence_urls jsonb not null default '[]'::jsonb, -- [{platform, url, title, seen_at}]
  source_platforms text[] not null default '{}',
  mention_count integer not null default 1,
  -- 向量去重（默认 1536 维，如改用 768 维 Embedding 模型请同步调整此处）
  embedding vector(1536),
  -- 推送与人工反馈闭环
  pushed_at timestamptz,
  user_feedback text not null default 'unreviewed' check (user_feedback in ('unreviewed', 'starred', 'archived', 'dismissed')),
  user_notes text,
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now()
);

create index if not exists idx_opportunities_score on public.opportunities (total_score desc);
create index if not exists idx_opportunities_last_seen on public.opportunities (last_seen_at desc);
create index if not exists idx_opportunities_feedback on public.opportunities (user_feedback);
create index if not exists idx_opportunities_embedding_hnsw
  on public.opportunities using hnsw (embedding vector_cosine_ops);

-- 补齐 raw_signals 到 opportunities 的外键约束
alter table public.raw_signals
  drop constraint if exists fk_raw_signals_opportunity;
alter table public.raw_signals
  add constraint fk_raw_signals_opportunity
  foreign key (linked_opportunity_id) references public.opportunities(id) on delete set null;

-- 5. 动态屏蔽词表（注入阶段 1 Prompt 的 {{user_blacklist}}）
create table if not exists public.blacklist_rules (
  id uuid primary key default gen_random_uuid(),
  keyword text not null unique,
  reason text,
  active boolean not null default true,
  created_at timestamptz not null default now()
);

-- 预置几条常见噪音屏蔽词（可按个人偏好增删）
insert into public.blacklist_rules (keyword, reason) values
  ('加密货币炒币/合约带单', '高风险且非本项目关注方向'),
  ('纯大厂融资与股价新闻', '无个人落地变现空间'),
  ('灰产/违规爬虫与黑帽SEO', '合规风险过高')
on conflict (keyword) do nothing;

-- 6. 语义去重 RPC 函数：检索近 N 天内最相似的已入库机会
create or replace function public.match_similar_opportunities(
  query_embedding vector(1536),
  match_threshold float default 0.88,
  lookback_days int default 14,
  match_count int default 3
)
returns table (
  id uuid,
  title text,
  total_score int,
  mention_count int,
  source_platforms text[],
  similarity float
)
language sql
stable
as $$
  select
    o.id,
    o.title,
    o.total_score,
    o.mention_count,
    o.source_platforms,
    1 - (o.embedding <=> query_embedding) as similarity
  from public.opportunities o
  where
    o.embedding is not null
    and o.last_seen_at >= now() - make_interval(days => lookback_days)
    and 1 - (o.embedding <=> query_embedding) >= match_threshold
  order by o.embedding <=> query_embedding
  limit match_count;
$$;
