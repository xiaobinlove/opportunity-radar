-- Opportunity Radar v2.3 增量迁移：
-- 1. 新增 opportunity_kind 字段（支持工具产品与内容站/AI产品化服务/数字资产/收购改造等赚钱思路双轨并存）
-- 2. 更新存量部署数据源角色与限流配置（CrUX 降级为 validation 验证源、App Store 降量、Uneed/Microlaunch 强制下钻、TrustMRR 深翻）
-- 支持幂等重复执行

alter table if exists public.opportunities
  add column if not exists opportunity_kind text not null default 'tool_product'
    check (
      opportunity_kind in (
        'tool_product',
        'content_site',
        'productized_service',
        'digital_asset',
        'acquire_or_arbitrage'
      )
    );

create index if not exists idx_opportunities_kind
  on public.opportunities (opportunity_kind, total_score desc);

-- 将 CrUX 降级为验证源（不再进入需求初筛漏斗，仅在 Enricher 阶段核验流量）
update public.sources_config
  set source_role = 'validation', updated_at = now()
  where source_name = 'crux_monthly_breakouts';

-- 更新既有部署的关键防倾斜参数（合并 JSONB，不丢弃 _adaptive 游标）
update public.sources_config
  set config_json = coalesce(config_json, '{}'::jsonb) || '{"max_items": 4, "limit_per_genre": 25, "min_rating_count": 150}'::jsonb,
      updated_at = now()
  where source_name = 'appstore_grossing_tools';

update public.sources_config
  set config_json = coalesce(config_json, '{}'::jsonb) || '{"max_page_depth": 5, "pages_per_category": 1, "sort_modes": ["growth-desc", "revenue-desc", "newest"]}'::jsonb,
      updated_at = now()
  where source_name = 'trustmrr_verified_tools';

update public.sources_config
  set config_json = coalesce(config_json, '{}'::jsonb) || '{"allow_money_plays": true, "max_listings": 14}'::jsonb,
      updated_at = now()
  where source_name = 'microns_profitable_microsaas';

update public.sources_config
  set config_json = coalesce(config_json, '{}'::jsonb) || '{"require_detail_success": true, "skip_blocked_pages": true, "min_detail_chars": 140, "max_detail_pages": 12}'::jsonb,
      updated_at = now()
  where source_name = 'uneed_daily_tools';

update public.sources_config
  set config_json = coalesce(config_json, '{}'::jsonb) || '{"require_detail_success": true, "skip_blocked_pages": true, "min_detail_chars": 140, "max_detail_pages": 10}'::jsonb,
      updated_at = now()
  where source_name = 'microlaunch_indie_tools';
