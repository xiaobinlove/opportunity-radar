-- Opportunity Radar v2.5 增量迁移：主题标题锚定向量（title_embedding），根治质心漂移黑洞
-- 支持幂等重复执行

alter table if exists public.problem_themes
  add column if not exists title_embedding vector(1536);

create index if not exists idx_problem_themes_title_embedding_hnsw
  on public.problem_themes using hnsw (title_embedding vector_cosine_ops);
