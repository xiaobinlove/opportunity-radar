from __future__ import annotations

import asyncio
import html
import logging
import re
import signal
import sys
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from agents.deep_dive import DeepDiveAgent
from config.settings import Settings, apply_runtime_llm_settings, get_settings
from db.repository import BaseRepository, create_repository
from pipeline.notifier import (
    TELEGRAM_QUICK_REASON_MAP,
    build_telegram_inline_keyboard,
    build_telegram_opportunity_card,
)

logger = logging.getLogger("opportunity_radar.bot")

ApiCaller = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
DeepDiveRunner = Callable[[str], Awaitable[dict[str, Any]]]
KEYWORD_SPLIT_RE = re.compile(r"[,，、;\n]+")


class TelegramFeedbackBot:
    """轻量级 Telegram Long-Polling 交互 Bot（处理卡片反馈、状态流转与动态黑名单）。"""

    def __init__(
        self,
        settings: Settings,
        repository: BaseRepository,
        api_caller: ApiCaller | None = None,
        deep_dive_runner: DeepDiveRunner | None = None,
        poll_timeout: int = 30,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.poll_timeout = poll_timeout
        self._api_caller = api_caller
        self._deep_dive_runner = deep_dive_runner
        self._offset: int | None = None
        self._stop_event = asyncio.Event()
        self._pending_blacklist: dict[str, dict[str, Any]] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _is_authorized_chat(self, chat_id: Any) -> bool:
        expected = str(self.settings.telegram_chat_id or "").strip()
        if not expected:
            return False
        return str(chat_id) == expected

    async def _call_telegram(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._api_caller is not None:
            return await self._api_caller(method, payload)

        url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/{method}"
        async with httpx.AsyncClient(timeout=float(self.poll_timeout) + 15.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, dict) else {}

    async def _answer_callback(
        self, callback_id: str | None, text: str, show_alert: bool = False
    ) -> None:
        if not callback_id:
            return
        try:
            await self._call_telegram(
                "answerCallbackQuery",
                {
                    "callback_query_id": callback_id,
                    "text": text[:180],
                    "show_alert": show_alert,
                },
            )
        except Exception as exc:
            logger.warning("调用 answerCallbackQuery 失败: %s", exc)

    async def _refresh_card_message(
        self,
        chat_id: Any,
        message_id: Any,
        updated_opp: dict[str, Any],
        *,
        show_reason_row: str | None = None,
    ) -> None:
        if chat_id is None or message_id is None:
            return
        try:
            await self._call_telegram(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": int(message_id),
                    "text": build_telegram_opportunity_card(updated_opp),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": build_telegram_inline_keyboard(
                        updated_opp, show_reason_row=show_reason_row
                    ),
                },
            )
        except Exception as exc:
            logger.warning("刷新 Telegram 卡片消息失败 (opp=%s): %s", updated_opp.get("id"), exc)

    async def _send_text(
        self,
        chat_id: Any,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        await self._call_telegram("sendMessage", payload)

    async def handle_callback_query(self, callback_query: dict[str, Any]) -> None:
        callback_id = callback_query.get("id")
        data = str(callback_query.get("data") or "")
        message = callback_query.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        message_id = message.get("message_id")

        if not self._is_authorized_chat(chat_id):
            logger.warning("拦截未授权聊天来源的按钮回调: chat_id=%s", chat_id)
            return

        parts = data.split(":", 2)
        if len(parts) != 3:
            await self._answer_callback(callback_id, "无效的按钮指令", show_alert=False)
            return

        action, sub_action, opp_id = parts
        if action == "fb" and sub_action in ("star", "drop"):
            feedback = "starred" if sub_action == "star" else "dismissed"
            updated = self.repository.update_opportunity_feedback(opp_id, feedback)
            if not updated:
                await self._answer_callback(callback_id, "未找到对应机会记录", show_alert=True)
                return
            await self._refresh_card_message(
                chat_id, message_id, updated, show_reason_row=sub_action
            )
            tip = (
                "⭐ 已收藏，可点下方快捷理由帮 AI 学习偏好"
                if feedback == "starred"
                else "👎 已毙掉，可点下方快捷理由帮 AI 避坑校准"
            )
            await self._answer_callback(callback_id, tip)
            return

        if action == "rs" and sub_action in TELEGRAM_QUICK_REASON_MAP:
            expected_fb, reason_tag = TELEGRAM_QUICK_REASON_MAP[sub_action]
            existing = self.repository.get_opportunity_by_id(opp_id)
            if not existing:
                await self._answer_callback(callback_id, "未找到对应机会记录", show_alert=True)
                return
            tags = [str(t) for t in (existing.get("feedback_tags") or []) if t]
            if reason_tag not in tags:
                tags.append(reason_tag)
            updated = self.repository.update_opportunity_details(
                opp_id,
                user_feedback=expected_fb,
                feedback_tags=tags,
            )
            if updated:
                await self._refresh_card_message(chat_id, message_id, updated)
            await self._answer_callback(callback_id, f"已记录理由「{reason_tag}」，AI 将据此校准")
            return

        if action == "wf" and sub_action == "dive":
            existing = self.repository.get_opportunity_by_id(opp_id)
            if not existing:
                await self._answer_callback(callback_id, "未找到对应机会记录", show_alert=True)
                return
            if existing.get("deep_dive_status") in ("queued", "running"):
                await self._answer_callback(callback_id, "⏳ 该机会正在深挖中，请稍候")
                return

            self.repository.update_opportunity_workflow_stage(opp_id, "researching")
            updated = self.repository.update_opportunity_deep_dive_status(opp_id, "running")
            if updated:
                await self._refresh_card_message(chat_id, message_id, updated)

            async def _execute_dive() -> None:
                try:
                    if self._deep_dive_runner is not None:
                        await self._deep_dive_runner(opp_id)
                    else:
                        runtime_settings = apply_runtime_llm_settings(
                            self.settings.model_copy(), self.repository
                        )
                        agent = DeepDiveAgent(runtime_settings, self.repository)
                        await agent.run(opp_id, notify_telegram=True)
                except Exception as exc:
                    logger.exception("Telegram 触发 Deep Dive 失败 (opp=%s): %s", opp_id, exc)
                finally:
                    latest_opp = self.repository.get_opportunity_by_id(opp_id)
                    if latest_opp:
                        await self._refresh_card_message(chat_id, message_id, latest_opp)

            task = asyncio.create_task(_execute_dive())
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
            await self._answer_callback(
                callback_id, "🔍 已启动 Deep Dive 联网深挖，约 1 分钟后推送研报"
            )
            return

        if action == "bl" and sub_action == "ask":
            opp = self.repository.get_opportunity_by_id(opp_id) or {
                "id": opp_id,
                "title": "该机会方向",
            }
            self._pending_blacklist[str(chat_id)] = opp
            title_escaped = html.escape(str(opp.get("title") or "该机会方向"))
            await self._send_text(
                chat_id,
                (
                    f"🚫 <b>添加屏蔽词</b>（关联机会：<i>{title_escaped}</i>）\n"
                    "请直接回复要屏蔽的主题或关键词（支持逗号/顿号分隔多个词），或发送 /cancel 取消。"
                ),
                reply_markup={"force_reply": True, "selective": True},
            )
            await self._answer_callback(callback_id, "请在对话框回复要屏蔽的关键词")
            return

        await self._answer_callback(callback_id, "暂不支持的操作")

    def _add_keywords(self, raw_text: str, reason: str) -> list[str]:
        keywords = [kw.strip() for kw in KEYWORD_SPLIT_RE.split(raw_text) if kw.strip()]
        added: list[str] = []
        for kw in keywords:
            self.repository.add_blacklist_rule(kw, reason=reason)
            added.append(kw)
        return added

    async def handle_message(self, message: dict[str, Any]) -> None:
        chat_id = (message.get("chat") or {}).get("id")
        if not self._is_authorized_chat(chat_id):
            logger.warning("拦截未授权聊天来源的消息: chat_id=%s", chat_id)
            return

        text = (message.get("text") or "").strip()
        if not text:
            return

        chat_key = str(chat_id)
        lower_text = text.lower()

        if lower_text in ("/help", "/start"):
            await self._send_text(
                chat_id,
                (
                    "<b>🤖 Opportunity Radar 交互指令</b>\n"
                    "• 点击推送卡片底部按钮：⭐收藏 / 👎毙掉 / 🔍标记深挖 / 🚫拉黑此类\n"
                    "• <code>/blacklist</code> — 查看当前生效的全部屏蔽词\n"
                    "• <code>/ban 关键词1,关键词2</code> — 立即新增黑名单规则\n"
                    "• <code>/cancel</code> — 取消当前等待输入状态"
                ),
            )
            return

        if lower_text == "/cancel":
            if chat_key in self._pending_blacklist:
                self._pending_blacklist.pop(chat_key, None)
                await self._send_text(chat_id, "已取消本次屏蔽词添加。")
            else:
                await self._send_text(chat_id, "当前没有待取消的操作。")
            return

        if lower_text == "/blacklist":
            rules = self.repository.get_active_blacklist()
            if not rules:
                await self._send_text(chat_id, "当前暂无生效中的屏蔽词。")
                return
            items = "\n".join(f"• {html.escape(r)}" for r in rules)
            await self._send_text(chat_id, f"<b>🚫 当前生效屏蔽词（{len(rules)} 条）</b>\n{items}")
            return

        if lower_text.startswith("/ban"):
            raw_arg = text[4:].strip()
            if not raw_arg:
                await self._send_text(chat_id, "用法示例：<code>/ban 虚拟资料包,纯人工接单</code>")
                return
            added = self._add_keywords(raw_arg, reason="Telegram /ban 指令添加")
            joined = "、".join(html.escape(k) for k in added)
            await self._send_text(chat_id, f"✅ 已新增屏蔽词：<b>{joined}</b>")
            return

        if not text.startswith("/") and chat_key in self._pending_blacklist:
            opp = self._pending_blacklist.pop(chat_key)
            reason = f"Telegram 卡片拉黑: {str(opp.get('title') or '')[:40]}"
            added = self._add_keywords(text, reason=reason)
            if not added:
                await self._send_text(chat_id, "未识别到有效关键词，已取消。")
                return
            joined = "、".join(html.escape(k) for k in added)
            await self._send_text(chat_id, f"✅ 已加入黑名单（下轮初筛自动生效）：<b>{joined}</b>")

    async def process_update(self, update: dict[str, Any]) -> None:
        if "callback_query" in update and isinstance(update["callback_query"], dict):
            await self.handle_callback_query(update["callback_query"])
        elif "message" in update and isinstance(update["message"], dict):
            await self.handle_message(update["message"])

    async def poll_once(self) -> int:
        payload: dict[str, Any] = {
            "timeout": self.poll_timeout,
            "allowed_updates": ["callback_query", "message"],
        }
        if self._offset is not None:
            payload["offset"] = self._offset

        resp = await self._call_telegram("getUpdates", payload)
        updates = resp.get("result") or []
        if not isinstance(updates, list):
            return 0

        processed = 0
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            upd_id = upd.get("update_id")
            if upd_id is not None:
                self._offset = int(upd_id) + 1
            try:
                await self.process_update(upd)
                processed += 1
            except Exception as exc:
                logger.exception("处理 Telegram Update 异常 (update_id=%s): %s", upd_id, exc)
        return processed

    async def run_forever(self) -> None:
        if not self.settings.has_telegram:
            raise RuntimeError("未配置 TELEGRAM_BOT_TOKEN 与 TELEGRAM_CHAT_ID，无法启动 Bot。")

        logger.info("Telegram 交互 Bot 启动成功，开始 Long-Polling 监听...")
        while not self._stop_event.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Telegram getUpdates 轮询异常，3 秒后重试: %s", exc)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    pass
        logger.info("Telegram 交互 Bot 已停止。")


async def _run_bot() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    repository = create_repository(settings, dry_run=False)
    bot = TelegramFeedbackBot(settings=settings, repository=repository)

    loop = asyncio.get_running_loop()
    for sig_name in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig_name, bot.request_stop)
        except NotImplementedError:
            pass

    try:
        await bot.run_forever()
    finally:
        close_fn = getattr(repository, "close", None)
        if callable(close_fn):
            close_fn()


def main() -> int:
    try:
        asyncio.run(_run_bot())
        return 0
    except Exception as exc:
        logger.exception("Telegram Bot 异常退出: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
