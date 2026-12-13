-- Opportunity Radar v2.0 增量迁移：
-- 海外免备案 Web / AI 工具站选品引擎：三栏抓手轨道 (opportunity_track)、5 模块结构化卡片 (card_v2_json) 与旧脏活源退役
-- 支持幂等重复执行

alter table if exists public.opportunities
  add column if not exists opportunity_track text
    check (opportunity_track is null or opportunity_track in ('early_bird', 'rising_wave', 'oss_workflow'));

alter table if exists public.opportunities
  add column if not exists card_v2_json jsonb;

create index if not exists idx_opportunities_track
  on public.opportunities (opportunity_track, total_score desc);

-- 升级既有部署的 sources_config：关闭 Shopify / 传统重 B2B 等退役旧源，并将 Product Hunt 升级为主漏斗需求源
update public.sources_config
  set enabled = false, updated_at = now()
  where source_name in (
    'shopify_app_low_ratings',
    'reddit_vertical_buyers',
    'wordpress_plugin_pain_points',
    'g2_b2b_dislikes',
    'upwork_productizable_jobs',
    'xiaohongshu_info_gap',
    'discourse_feature_requests',
    'indiehackers_revenue_cases'
  );

update public.sources_config
  set source_role = 'demand', enabled = true, updated_at = now()
  where source_name = 'producthunt_daily_launches';
