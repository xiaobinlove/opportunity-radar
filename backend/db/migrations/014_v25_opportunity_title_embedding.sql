-- Opportunity Radar v2.5 增量迁移：机会标题+痛点向量（title_embedding），统一主题归集向量载体
-- 支持幂等重复执行

alter table if exists public.opportunities
  add column if not exists title_embedding vector(1536);

create index if not exists idx_opportunities_title_embedding_hnsw
  on public.opportunities using hnsw (title_embedding vector_cosine_ops);
