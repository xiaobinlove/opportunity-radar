-- Opportunity Radar v1.3 增量迁移：系统运行配置表（支持前端动态调整自动触发开关与周期）
-- 支持幂等重复执行

create table if not exists public.app_settings (
  setting_key text primary key,
  value_json jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);
