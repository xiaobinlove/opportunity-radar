from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from config.settings import Settings

logger = logging.getLogger(__name__)


def is_cross_platform_resonance(opp: dict[str, Any]) -> bool:
    mention_count = int(opp.get("mention_count") or 1)
    platforms = set(opp.get("source_platforms") or [])
    return mention_count >= 3 and len(platforms) >= 2


def _format_score_breakdown(scores: dict[str, Any]) -> str:
    if "mvp_feasibility" in scores or "retention_compounding" in scores:
        return (
            f"付费 {scores.get('willingness_to_pay', 0)}/30 · "
            f"MVP可行性 {scores.get('mvp_feasibility', 0)}/25 · "
            f"竞品缝隙 {scores.get('competition_gap', 0)}/20 · "
            f"分发获客 {scores.get('acquisition_clarity', 0)}/15 · "
            f"留存复利 {scores.get('retention_compounding', 0)}/10"
        )
    return (
        f"付费 {scores.get('willingness_to_pay', 0)}/30 · "
        f"AI杠杆 {scores.get('ai_leverage', 0)}/25 · "
        f"验证速度 {scores.get('validation_speed', 0)}/20 · "
        f"竞争差 {scores.get('competition_gap', 0)}/15 · "
        f"获客 {scores.get('acquisition_clarity', 0)}/10"
    )


def _format_stats_summary(run_stats: dict[str, Any]) -> str:
    batch_merged = int(run_stats.get("batch_merged") or 0)
    batch_part = f" · 同批合并 {batch_merged} 条" if batch_merged > 0 else ""
    return (
        f"采集 {run_stats.get('collected', 0)} 条 · 新增 {run_stats.get('inserted', 0)} 条 · "
        f"初筛通过 {run_stats.get('triage_passed', 0)} 条 · 归并 {run_stats.get('merged', 0)} 条"
        f"{batch_part} · 新入库机会 {run_stats.get('scored', 0)} 条"
    )


def render_markdown_digest(opportunities: list[dict[str, Any]], run_stats: dict[str, Any] | None = None) -> str:
    """渲染终端/日志可读的 Markdown 日报。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [f"# 📡 Opportunity Radar 每日高分机会 ({today})", ""]

    if run_stats:
        lines.append(f"> {_format_stats_summary(run_stats)}")
        lines.append("")

    if not opportunities:
        lines.append("今日暂无达到推送阈值的新增或共振升级机会。")
        return "\n".join(lines)

    for idx, opp in enumerate(opportunities, start=1):
        resonance_tag = " 🔥 跨平台共振" if is_cross_platform_resonance(opp) else ""
        platforms = ", ".join(opp.get("source_platforms") or [])
        scores = opp.get("scores") or {}
        tags = " ".join(f"`#{t}`" for t in (opp.get("tags") or []))
        evidence_urls = opp.get("evidence_urls") or []
        first_url = evidence_urls[0].get("url", "") if evidence_urls else ""

        lines.extend(
            [
                f"## {idx}. [{opp.get('total_score', 0)}分] {opp.get('title', '')}{resonance_tag}",
                f"- **类型**：{opp.get('category', '')} | **来源**：{platforms}（提及 {opp.get('mention_count', 1)} 次）",
                f"- **评分拆解**：{_format_score_breakdown(scores)}",
                f"- **目标人群**：{opp.get('target_audience', '')}",
                f"- **核心痛点**：{opp.get('pain_point_summary', '')}",
                f"- **变现模式**：{opp.get('monetization_model', '')}",
                f"- **7 天 MVP 验证**：{opp.get('mvp_action', '')}",
                f"- **冷启动渠道**：{opp.get('acquisition_channel', '')}",
                f"- **主要风险**：{opp.get('risks_and_traps', '')}",
                f"- **标签**：{tags}" if tags else "",
                f"- **溯源链接**：{first_url}" if first_url else "",
                "",
            ]
        )
    return "\n".join(line for line in lines if line is not None)


def build_feishu_card(opportunities: list[dict[str, Any]], run_stats: dict[str, Any] | None = None) -> dict[str, Any]:
    """构建飞书群机器人 Interactive Card 负载。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    elements: list[dict[str, Any]] = []

    if run_stats:
        elements.append(
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": f"漏斗统计：{_format_stats_summary(run_stats)}",
                    }
                ],
            }
        )

    for idx, opp in enumerate(opportunities, start=1):
        resonance_badge = " 🔥 跨平台共振" if is_cross_platform_resonance(opp) else ""
        platforms = ", ".join(opp.get("source_platforms") or [])
        scores = opp.get("scores") or {}
        evidence_urls = opp.get("evidence_urls") or []
        links_md = " | ".join(
            f"[{e.get('platform', 'link')}]({e.get('url')})"
            for e in evidence_urls[:3]
            if e.get("url")
        )

        md = (
            f"**{idx}. [{opp.get('total_score', 0)}分] {opp.get('title', '')}{resonance_badge}**\n"
            f"类别：`{opp.get('category', '')}` · 来源：{platforms}（提及 {opp.get('mention_count', 1)} 次）\n"
            f"评分：{_format_score_breakdown(scores)}\n"
            f"**人群**：{opp.get('target_audience', '')}\n"
            f"**痛点**：{opp.get('pain_point_summary', '')}\n"
            f"**变现**：{opp.get('monetization_model', '')}\n"
            f"**7天验证**：{opp.get('mvp_action', '')}\n"
            f"**获客**：{opp.get('acquisition_channel', '')}\n"
            f"**风险**：{opp.get('risks_and_traps', '')}"
        )
        if links_md:
            md += f"\n**溯源**：{links_md}"

        elements.append({"tag": "markdown", "content": md})
        if idx < len(opportunities):
            elements.append({"tag": "hr"})

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": f"📡 Opportunity Radar 每日高分机会 ({today}) · Top {len(opportunities)}",
                },
                "template": "blue",
            },
            "elements": elements,
        },
    }


def build_telegram_message(
    opportunities: list[dict[str, Any]], run_stats: dict[str, Any] | None = None
) -> str:
    """构建 Telegram HTML 格式日报（自动转义特殊字符）。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    e = html.escape
    parts = [f"<b>📡 Opportunity Radar 每日高分机会 ({e(today)})</b>"]

    if run_stats:
        parts.append(f"<i>{_format_stats_summary(run_stats)}</i>")

    for idx, opp in enumerate(opportunities, start=1):
        resonance = " 🔥 <b>跨平台共振</b>" if is_cross_platform_resonance(opp) else ""
        platforms = e(", ".join(opp.get("source_platforms") or []))
        scores = opp.get("scores") or {}
        evidence_urls = opp.get("evidence_urls") or []
        links = " ".join(
            f'<a href="{e(item.get("url", ""), quote=True)}">[{e(item.get("platform", "src"))}]</a>'
            for item in evidence_urls[:3]
            if item.get("url")
        )

        block = (
            f"\n<b>{idx}. [{opp.get('total_score', 0)}分] {e(opp.get('title', ''))}</b>{resonance}\n"
            f"• 分类：{e(opp.get('category', ''))} | 来源：{platforms} (×{opp.get('mention_count', 1)})\n"
            f"• 拆解：{e(_format_score_breakdown(scores))}\n"
            f"• 人群：{e(opp.get('target_audience', ''))}\n"
            f"• 痛点：{e(opp.get('pain_point_summary', ''))}\n"
            f"• 变现：{e(opp.get('monetization_model', ''))}\n"
            f"• 7天验证：{e(opp.get('mvp_action', ''))}\n"
            f"• 获客：{e(opp.get('acquisition_channel', ''))}\n"
            f"• 风险：{e(opp.get('risks_and_traps', ''))}"
        )
        if links:
            block += f"\n• 溯源：{links}"
        parts.append(block)

    message = "\n".join(parts)
    if len(message) > 4000:
        message = message[:3980] + "\n\n<i>...(内容过长已截断)</i>"
    return message


class Notifier:
    """飞书 / Telegram 推送器。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _post_json(self, url: str, payload: dict[str, Any]) -> None:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()

    async def send_daily_digest(
        self,
        opportunities: list[dict[str, Any]],
        run_stats: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> list[str]:
        """推送每日 Top N 机会卡片，返回成功推送的渠道列表。"""
        if not opportunities:
            logger.info("今日无满足推送条件的高分机会，跳过推送。")
            return []

        if dry_run:
            logger.info("Dry-run 模式：跳过外部渠道推送，直接输出 Markdown 日报。")
            print("\n" + render_markdown_digest(opportunities, run_stats))
            return ["console"]

        sent_channels: list[str] = []

        if self.settings.has_feishu:
            card = build_feishu_card(opportunities, run_stats)
            await self._post_json(self.settings.feishu_webhook_url, card)
            sent_channels.append("feishu")
            logger.info("已推送 %d 条机会至飞书群机器人。", len(opportunities))

        if self.settings.has_telegram:
            tg_url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
            payload = {
                "chat_id": self.settings.telegram_chat_id,
                "text": build_telegram_message(opportunities, run_stats),
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            await self._post_json(tg_url, payload)
            sent_channels.append("telegram")
            logger.info("已推送 %d 条机会至 Telegram。", len(opportunities))

        if not sent_channels:
            logger.warning("未配置飞书或 Telegram 推送参数，改为输出到控制台。")
            print("\n" + render_markdown_digest(opportunities, run_stats))
            sent_channels.append("console")

        return sent_channels

    async def send_alert(self, title: str, detail: str) -> None:
        """运行失败时发送简短告警到已配置的通知渠道。"""
        text = f"⚠️ Opportunity Radar 告警\n标题：{title}\n详情：{detail[:800]}"
        try:
            if self.settings.has_feishu:
                await self._post_json(
                    self.settings.feishu_webhook_url,
                    {"msg_type": "text", "content": {"text": text}},
                )
            if self.settings.has_telegram:
                tg_url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
                await self._post_json(
                    tg_url,
                    {"chat_id": self.settings.telegram_chat_id, "text": text},
                )
        except Exception as exc:
            logger.error("发送告警通知失败: %s", exc)
