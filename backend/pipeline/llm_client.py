from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
from typing import Any

from tenacity import retry, retry_if_exception, retry_if_exception_type, stop_after_attempt, wait_exponential

from config.settings import Settings

logger = logging.getLogger(__name__)

JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]", re.IGNORECASE)
_LATIN_RE = re.compile(r"[A-Za-z]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_BILINGUAL_QUERY_CACHE: dict[str, dict[str, Any]] = {}
_BILINGUAL_QUERY_CACHE_MAX = 128


def is_primarily_non_chinese(query: str) -> bool:
    """判断检索词是否主要为英文/非中文，用于触发中英双语查询扩展。"""
    text = (query or "").strip()
    if not text:
        return False
    latin_count = len(_LATIN_RE.findall(text))
    cjk_count = len(_CJK_RE.findall(text))
    return latin_count >= 3 and (cjk_count == 0 or cjk_count < latin_count * 0.15)

# 每 1M tokens 的近似估算单价（USD: input, output；Gemini 3.8/4 输出含思考 token）
_MODEL_PRICING_PER_M: tuple[tuple[str, tuple[float, float]], ...] = (
    ("reasoner", (0.55, 2.19)),
    ("r1", (0.55, 2.19)),
    ("v4-pro", (0.55, 2.19)),
    ("deepseek", (0.27, 1.10)),
    ("gemini-4-carbon", (4.00, 20.00)),
    ("gemini-4-neon", (3.00, 15.00)),
    ("gemini-4-hydrogen", (1.50, 7.50)),
    ("gemini-3.8-flash", (0.75, 3.75)),  # 2026-12-31 前优惠价；2027-01-01 起标准价 1.50 / 7.50
    ("gemini-3.5-flash-lite", (0.30, 2.50)),
    ("gemini-2.5-pro", (1.25, 5.00)),
    ("gemini-1.5-pro", (1.25, 5.00)),
    ("gemini", (1.50, 7.50)),
    ("gpt-6.1-terra", (2.50, 12.50)),
    ("gpt-6.2-sol", (2.00, 10.00)),
    ("gpt-6.2-astra", (1.20, 6.00)),
    ("gpt-6", (2.00, 10.00)),
    ("gpt-4o-mini", (0.15, 0.60)),
    ("gpt-5-mini", (0.15, 0.60)),
)


def _resolve_gemini_thinking_level(model: str, reasoning_effort: str | None) -> str | None:
    """将统一 reasoning_effort 映射为 Gemini 4 的 thinking_level（LOW/MEDIUM/HIGH/XHIGH）。"""
    if "gemini-4" not in (model or "").lower():
        return None
    effort = (reasoning_effort or "").strip().lower()
    mapping = {
        "none": "LOW",
        "minimal": "LOW",
        "low": "LOW",
        "medium": "MEDIUM",
        "high": "HIGH",
        "max": "XHIGH",
        "xhigh": "XHIGH",
    }
    return mapping.get(effort)


def _estimate_model_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    lower = (model or "").lower()
    in_price, out_price = (0.50, 1.50)
    for keyword, prices in _MODEL_PRICING_PER_M:
        if keyword in lower:
            in_price, out_price = prices
            break
    cost = (max(0, prompt_tokens) * in_price + max(0, completion_tokens) * out_price) / 1_000_000
    return cost


def normalize_openai_base_url(base_url: str) -> str:
    """兼容仅填域名（如 https://cpa.883168.xyz）或已带 /v1 的代理地址。"""
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        return ""
    if cleaned.endswith("/v1"):
        return cleaned
    return f"{cleaned}/v1"


def local_hash_embedding(text: str, dimensions: int = 1536) -> list[float]:
    """确定性本地轻量文本向量（用于 DeepSeek / CLI Proxy 等无 /embeddings 端点时的无缝兜底）。"""
    vec = [0.0] * dimensions
    normalized = (text or "").strip().lower()
    if not normalized:
        return vec

    tokens = TOKEN_RE.findall(normalized)
    features: list[str] = list(tokens)
    for i in range(len(tokens) - 1):
        features.append(f"{tokens[i]}_{tokens[i + 1]}")
    compact = re.sub(r"\s+", " ", normalized)
    for i in range(max(0, len(compact) - 2)):
        features.append(f"g3:{compact[i : i + 3]}")

    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest[:4], "little")
        idx = val % dimensions
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        vec = [v / norm for v in vec]
    return vec


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """容错解析模型返回的 JSON 文本（支持剥离意外的 Markdown 代码块）。"""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("模型返回空内容，无法解析 JSON")

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    fence_match = JSON_FENCE_RE.search(text)
    if fence_match:
        return json.loads(fence_match.group(1))

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(text[start : end + 1])

    raise ValueError(f"无法从模型输出中提取合法 JSON: {text[:200]}")


def _is_retryable_llm_error(exc: BaseException) -> bool:
    """日配额耗尽、鉴权失败或模型不存在直接快速失败，仅对瞬时网络/503/分钟级限流重试。"""
    msg = str(exc)
    non_retryable_markers = (
        "GenerateRequestsPerDay",
        "requests per day limit exceeded",
        "NOT_FOUND",
        "PERMISSION_DENIED",
        "INVALID_ARGUMENT",
        "Authentication Fails",
        "Insufficient Balance",
        "model_not_found",
        "is not supported",
        "invalid_api_key",
    )
    return not any(marker in msg for marker in non_retryable_markers)


class LLMClient:
    """统一的异步 LLM 与 Embedding 客户端。

    Chat 路由规则：
    - `deepseek`：当 `LLM_PROVIDER=deepseek`，或 `auto` 模式下模型名以 `deepseek` 开头（如 `deepseek-chat` / `deepseek-reasoner`）。
    - `openai_compatible`：当 `LLM_PROVIDER=openai_compatible`，或 `auto` 模式下配了自定义 `OPENAI_BASE_URL`（如 CLI Proxy）。
    - `gemini`：当 `LLM_PROVIDER=gemini`，或 `auto` 模式下模型名以 `gemini` 开头且配了 `GEMINI_API_KEY`。

    Embedding 独立路由（支持「DeepSeek 负责聊天 + Gemini 负责向量」的黄金混搭）：
    - `local` / `hash` / `none`：直接使用本地确定性轻量向量。
    - `gemini-*` / `text-embedding-004` 且配了 `GEMINI_API_KEY`：走 Google GenAI SDK。
    - 其他模型名且配了 `OPENAI_API_KEY`：走 OpenAI Embeddings 接口；若上游不支持（404/400/501）则自动降级本地向量。
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._openai_client: Any = None
        self._deepseek_client: Any = None
        self._genai_client: Any = None
        self._remote_embedding_unsupported: bool = False
        self._usage: dict[str, Any] = {
            "calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "estimated_cost_usd": 0.0,
        }

    def reset_usage(self) -> None:
        self._usage = {
            "calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "estimated_cost_usd": 0.0,
        }

    @property
    def usage_stats(self) -> dict[str, Any]:
        return {
            "calls": int(self._usage["calls"]),
            "prompt_tokens": int(self._usage["prompt_tokens"]),
            "completion_tokens": int(self._usage["completion_tokens"]),
            "estimated_cost_usd": round(float(self._usage["estimated_cost_usd"]), 6),
        }

    def _record_usage(self, model: str, prompt_tokens: int, completion_tokens: int) -> None:
        self._usage["calls"] += 1
        self._usage["prompt_tokens"] += max(0, int(prompt_tokens))
        self._usage["completion_tokens"] += max(0, int(completion_tokens))
        self._usage["estimated_cost_usd"] += _estimate_model_cost(
            model, prompt_tokens, completion_tokens
        )

    def _get_openai_client(self) -> Any:
        if self._openai_client is None:
            if not self.settings.openai_api_key:
                raise RuntimeError("缺少 OPENAI_API_KEY，无法调用 OpenAI / CLI Proxy 兼容模型")
            from openai import AsyncOpenAI

            kwargs: dict[str, Any] = {
                "api_key": self.settings.openai_api_key,
                "timeout": 120.0,
            }
            base_url = normalize_openai_base_url(self.settings.openai_base_url)
            if base_url:
                kwargs["base_url"] = base_url
            extra_headers = self.settings.openai_extra_headers_dict
            if extra_headers:
                kwargs["default_headers"] = extra_headers
            self._openai_client = AsyncOpenAI(**kwargs)
        return self._openai_client

    def _get_deepseek_client(self) -> Any:
        if self._deepseek_client is None:
            api_key = self.settings.deepseek_api_key or self.settings.openai_api_key
            if not api_key:
                raise RuntimeError("缺少 DEEPSEEK_API_KEY，无法调用 DeepSeek API")
            from openai import AsyncOpenAI

            base_url = (self.settings.deepseek_base_url or "https://api.deepseek.com").strip().rstrip("/")
            self._deepseek_client = AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=120.0,
            )
        return self._deepseek_client

    def _get_genai_client(self) -> Any:
        if self._genai_client is None:
            if not self.settings.gemini_api_key:
                raise RuntimeError("缺少 GEMINI_API_KEY，无法直连 Gemini 官方 SDK")
            from google import genai
            from google.genai import types

            self._genai_client = genai.Client(
                api_key=self.settings.gemini_api_key,
                http_options=types.HttpOptions(timeout=60_000),
            )
        return self._genai_client

    @staticmethod
    def _is_gemini_model(model_name: str) -> bool:
        lower = model_name.lower()
        return lower.startswith("gemini") or lower.startswith("models/gemini") or "embedding-004" in lower

    @staticmethod
    def _is_deepseek_model(model_name: str) -> bool:
        return model_name.lower().startswith("deepseek")

    def _resolve_chat_backend(self, model_name: str) -> str:
        """返回聊天调用后端：'deepseek' | 'openai_compatible' | 'gemini'。"""
        provider = (self.settings.llm_provider or "auto").strip().lower()
        if provider == "deepseek":
            return "deepseek"
        if provider in ("openai", "openai_compatible", "proxy", "cli_proxy"):
            return "openai_compatible"
        if provider == "gemini":
            return "gemini"

        # auto 模式
        if self._is_deepseek_model(model_name):
            if self.settings.deepseek_api_key or not self.settings.openai_base_url:
                return "deepseek"
            return "openai_compatible"
        if self.settings.openai_base_url and self.settings.openai_api_key:
            return "openai_compatible"
        if self._is_gemini_model(model_name) and self.settings.gemini_api_key:
            return "gemini"
        if self.settings.deepseek_api_key and not self.settings.openai_api_key:
            return "deepseek"
        return "openai_compatible"

    def _resolve_embedding_backend(self, model_name: str) -> str:
        """返回向量调用后端：'local' | 'gemini' | 'openai_compatible'。"""
        lower = (model_name or "").strip().lower()
        if lower in ("local", "hash", "none", "") or self._remote_embedding_unsupported:
            return "local"
        if self._is_gemini_model(model_name) and self.settings.gemini_api_key:
            return "gemini"
        if self.settings.openai_api_key:
            return "openai_compatible"
        # DeepSeek 官方不提供 embedding 端点：若未配置 Gemini/OpenAI Key，无缝降级本地向量
        return "local"

    @retry(
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=2, min=3, max=20),
        retry=retry_if_exception(_is_retryable_llm_error),
        reraise=True,
    )
    async def chat_json(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        backend = self._resolve_chat_backend(model)
        if backend == "gemini":
            return await self._chat_json_gemini(
                model,
                system_prompt,
                user_prompt,
                temperature,
                reasoning_effort=reasoning_effort,
            )
        if backend == "deepseek":
            return await self._chat_json_openai_client(
                self._get_deepseek_client(),
                model,
                system_prompt,
                user_prompt,
                temperature,
                reasoning_effort=reasoning_effort,
                is_deepseek=True,
            )
        wire_api = (self.settings.openai_wire_api or "chat_completions").strip().lower()
        if wire_api == "responses":
            return await self._chat_json_openai_responses(
                self._get_openai_client(),
                model,
                system_prompt,
                user_prompt,
                temperature,
                reasoning_effort=reasoning_effort,
            )
        return await self._chat_json_openai_client(
            self._get_openai_client(),
            model,
            system_prompt,
            user_prompt,
            temperature,
            reasoning_effort=reasoning_effort,
            is_deepseek=False,
        )

    @staticmethod
    def _extract_responses_text(resp: Any) -> str:
        output_text = getattr(resp, "output_text", None)
        if isinstance(output_text, str) and output_text.strip():
            return output_text
        parts: list[str] = []
        for item in getattr(resp, "output", None) or []:
            for block in getattr(item, "content", None) or []:
                text_val = getattr(block, "text", None)
                if isinstance(text_val, str) and text_val:
                    parts.append(text_val)
        return "\n".join(parts)

    async def _chat_json_openai_responses(
        self,
        client: Any,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        effort = (reasoning_effort or "").strip().lower()
        req_kwargs: dict[str, Any] = {
            "model": model,
            "instructions": system_prompt,
            "input": user_prompt,
            "store": False,
        }
        if effort in ("low", "medium", "high"):
            req_kwargs["reasoning"] = {"effort": effort}
        elif effort in ("max", "xhigh"):
            req_kwargs["reasoning"] = {"effort": "high"}

        try:
            resp = await client.responses.create(**req_kwargs)
        except Exception as exc:
            err_lower = str(exc).lower()
            status_code = getattr(exc, "status_code", None)
            if (
                status_code in (404, 405, 501)
                and "model_not_found" not in err_lower
                and "is not supported" not in err_lower
            ):
                logger.warning(
                    "上游 OpenAI 接口暂不支持 /responses (%s)，自动降级为 /chat/completions。",
                    exc,
                )
                return await self._chat_json_openai_client(
                    client,
                    model,
                    system_prompt,
                    user_prompt,
                    temperature,
                    reasoning_effort=reasoning_effort,
                    is_deepseek=False,
                )
            if (
                ("reasoning" in err_lower or "unsupported" in err_lower)
                and "model_not_found" not in err_lower
                and "reasoning" in req_kwargs
            ):
                logger.warning("模型 %s 不兼容 responses reasoning 参数，移除后重试。", model)
                req_kwargs.pop("reasoning", None)
                resp = await client.responses.create(**req_kwargs)
            else:
                raise

        raw = self._extract_responses_text(resp)
        usage = getattr(resp, "usage", None)
        p_tok = int(getattr(usage, "input_tokens", 0) or 0) if usage else 0
        c_tok = int(getattr(usage, "output_tokens", 0) or 0) if usage else 0
        if p_tok == 0:
            p_tok = max(1, (len(system_prompt) + len(user_prompt)) // 4)
        if c_tok == 0:
            c_tok = max(1, len(raw) // 4)
        self._record_usage(model, p_tok, c_tok)
        return extract_json_object(raw)

    async def _chat_json_gemini(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        from google.genai import types

        client = self._get_genai_client()
        thinking_level = _resolve_gemini_thinking_level(model, reasoning_effort)

        def _invoke() -> tuple[str, int, int]:
            config_kwargs: dict[str, Any] = {
                "system_instruction": system_prompt,
                "temperature": temperature,
                "response_mime_type": "application/json",
            }
            if thinking_level and hasattr(types, "ThinkingConfig"):
                config_kwargs["thinking_config"] = types.ThinkingConfig(
                    thinking_level=thinking_level
                )
            resp = client.models.generate_content(
                model=model,
                contents=user_prompt,
                config=types.GenerateContentConfig(**config_kwargs),
            )
            text_out = resp.text or ""
            usage = getattr(resp, "usage_metadata", None)
            p_tok = int(getattr(usage, "prompt_token_count", 0) or 0) if usage else 0
            cand_tok = int(getattr(usage, "candidates_token_count", 0) or 0) if usage else 0
            thought_tok = int(getattr(usage, "thoughts_token_count", 0) or 0) if usage else 0
            c_tok = cand_tok + thought_tok
            if p_tok == 0:
                p_tok = max(1, (len(system_prompt) + len(user_prompt)) // 4)
            if c_tok == 0:
                c_tok = max(1, len(text_out) // 4)
            return text_out, p_tok, c_tok

        raw, p_tok, c_tok = await asyncio.to_thread(_invoke)
        self._record_usage(model, p_tok, c_tok)
        return extract_json_object(raw)

    async def _chat_json_openai_client(
        self,
        client: Any,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        reasoning_effort: str | None = None,
        is_deepseek: bool = False,
    ) -> dict[str, Any]:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        effort = (reasoning_effort or "").strip().lower()
        is_reasoner = "reasoner" in model.lower() or "v4-pro" in model.lower()

        req_kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "response_format": {"type": "json_object"},
        }

        if is_deepseek:
            # 按 DeepSeek 官方 Thinking Mode 文档精确控制思考开关与推理力度
            if effort == "none":
                req_kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
                req_kwargs["temperature"] = temperature
            elif effort in ("low", "high", "max"):
                req_kwargs["reasoning_effort"] = effort
            elif not is_reasoner:
                req_kwargs["temperature"] = temperature
        else:
            if not is_reasoner:
                req_kwargs["temperature"] = temperature

        try:
            resp = await client.chat.completions.create(**req_kwargs)
        except Exception as exc:
            err_lower = str(exc).lower()
            if "response_format" in err_lower or "json_object" in err_lower:
                logger.warning("模型 %s 不兼容 response_format 参数，降级为纯 Prompt JSON 提取。", model)
                req_kwargs.pop("response_format", None)
                resp = await client.chat.completions.create(**req_kwargs)
            elif "reasoning_effort" in err_lower or "thinking" in err_lower:
                logger.warning("模型 %s 不兼容 reasoning_effort/thinking 参数，移除后重试。", model)
                req_kwargs.pop("reasoning_effort", None)
                req_kwargs.pop("extra_body", None)
                resp = await client.chat.completions.create(**req_kwargs)
            else:
                raise
        raw = resp.choices[0].message.content or ""
        usage = getattr(resp, "usage", None)
        p_tok = int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
        c_tok = int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0
        if p_tok == 0:
            p_tok = max(1, (len(system_prompt) + len(user_prompt)) // 4)
        if c_tok == 0:
            c_tok = max(1, len(raw) // 4)
        self._record_usage(model, p_tok, c_tok)
        return extract_json_object(raw)

    async def expand_bilingual_query(self, query: str) -> dict[str, Any] | None:
        """将英文/非中文语义搜索词轻量扩展为中文表述与领域关键词，带内存缓存与异常降级。"""
        text = (query or "").strip()
        if not text:
            return None
        if not (
            (self.settings.gemini_api_key or "").strip()
            or (self.settings.openai_api_key or "").strip()
            or (self.settings.deepseek_api_key or "").strip()
        ):
            return None

        cache_key = text.lower()
        cached = _BILINGUAL_QUERY_CACHE.get(cache_key)
        if cached is not None:
            return dict(cached)

        system_prompt = (
            "You are a search query translator for a Chinese-language commercial opportunity database. "
            "Translate and expand the user's English/non-Chinese query into natural Chinese search phrasing "
            "and 4 to 8 concise Chinese domain keywords, while keeping critical acronyms/brands "
            "(such as GSC, PDF, SEO, SaaS, Shopify, Anki, CSV, OCR) intact. "
            'Return strict JSON only: {"zh_query": "...", "zh_keywords": ["...", "..."]}.'
        )
        user_prompt = f"Query: {text}"
        try:
            data = await self.chat_json(
                model=self.settings.llm_triage_model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=0.1,
                reasoning_effort="none",
            )
            zh_query = str(data.get("zh_query") or "").strip()
            raw_kw = data.get("zh_keywords") or []
            zh_keywords: list[str] = []
            if isinstance(raw_kw, list):
                for item in raw_kw:
                    kw = str(item or "").strip()
                    if kw and kw not in zh_keywords:
                        zh_keywords.append(kw)
            zh_keywords = zh_keywords[:8]
            expanded_text = " ".join([part for part in [zh_query, *zh_keywords] if part]).strip()
            if not expanded_text:
                return None
            result = {
                "zh_query": zh_query,
                "zh_keywords": zh_keywords,
                "expanded_text": expanded_text,
            }
            if len(_BILINGUAL_QUERY_CACHE) >= _BILINGUAL_QUERY_CACHE_MAX:
                oldest_key = next(iter(_BILINGUAL_QUERY_CACHE))
                _BILINGUAL_QUERY_CACHE.pop(oldest_key, None)
            _BILINGUAL_QUERY_CACHE[cache_key] = dict(result)
            return result
        except Exception as exc:
            logger.warning("英文查询双语扩展失败（降级为原词检索）: %s", exc)
            return None

    async def embed(self, text: str) -> list[float]:
        model = (self.settings.embedding_model or "local").strip()
        backend = self._resolve_embedding_backend(model)
        if backend == "local":
            return local_hash_embedding(text, self.settings.embedding_dimensions)

        try:
            if backend == "gemini":
                return await self._embed_gemini(model, text)
            return await self._embed_openai(model, text)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if status in (400, 404, 405, 501) or "404" in str(exc) or "not found" in str(exc).lower():
                logger.warning(
                    "远端 Embedding 接口不可用 (%s)，自动降级为本地轻量向量以保证语义去重正常运行。",
                    exc,
                )
                self._remote_embedding_unsupported = True
                return local_hash_embedding(text, self.settings.embedding_dimensions)
            raise

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    async def _embed_gemini(self, model: str, text: str) -> list[float]:
        from google.genai import types

        client = self._get_genai_client()

        def _invoke() -> list[float]:
            resp = client.models.embed_content(
                model=model,
                contents=text,
                config=types.EmbedContentConfig(
                    output_dimensionality=self.settings.embedding_dimensions
                ),
            )
            return list(resp.embeddings[0].values)

        return await asyncio.to_thread(_invoke)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    async def _embed_openai(self, model: str, text: str) -> list[float]:
        client = self._get_openai_client()
        resp = await client.embeddings.create(
            model=model,
            input=text,
            dimensions=self.settings.embedding_dimensions,
        )
        return list(resp.data[0].embedding)
