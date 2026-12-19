"""AI metadata rewriting and Bilibili TID recommendation (OpenAI-compatible, reusable AsyncOpenAI)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import weakref
from dataclasses import dataclass
from typing import Any

import httpx
from openai import AsyncOpenAI

from app.config import (
    BILIBILI_TID_TABLE,
    DEFAULT_FALLBACK_TID,
    DEFAULT_REWRITE_PROMPT,
    DEFAULT_TID_PROMPT,
    PROVIDER_PRESETS,
    resolve_ai_tid,
)


@dataclass(frozen=True)
class AiOptions:
    """Bundled provider, prompt, and proxy options for AI rewriting."""

    provider: str = "deepseek"
    model_name: str = ""
    api_key: str = ""
    api_base_url: str = ""
    fallback_tid: int = DEFAULT_FALLBACK_TID
    rewrite_prompt: str = ""
    tid_prompt: str = ""
    proxy: str = ""

    @classmethod
    def from_settings(cls, settings: dict[str, Any]) -> AiOptions:
        return cls(
            provider=str(settings.get("provider") or "deepseek"),
            model_name=str(settings.get("model_name") or ""),
            api_key=str(settings.get("api_key") or ""),
            api_base_url=str(settings.get("api_base_url") or ""),
            fallback_tid=int(settings.get("fallback_tid") or DEFAULT_FALLBACK_TID),
            rewrite_prompt=str(settings.get("rewrite_prompt") or ""),
            tid_prompt=str(settings.get("tid_prompt") or ""),
            proxy=str(settings.get("ai_proxy") or ""),
        )

logger = logging.getLogger(__name__)

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_TAG_CLEAN_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")
_TAG_SPLIT_RE = re.compile(r"[\s,，、#|/]+")
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")
_JSON_MODE_PROVIDERS = frozenset({
    "deepseek", "mimo", "openai", "moonshot", "zhipu", "tongyi", "doubao",
})

_MAX_CACHED_CLIENTS = 8
# Keyed by (loop_id, api_key, base_url, proxy) -> (weakref(loop), AsyncOpenAI, httpx.AsyncClient)
_CLIENT_CACHE: dict[
    tuple[int, str, str, str],
    tuple[weakref.ReferenceType[asyncio.AbstractEventLoop], AsyncOpenAI, httpx.AsyncClient],
] = {}


def _prune_stale_clients() -> None:
    stale_keys = []
    for k, (loop_ref, _client, _http) in list(_CLIENT_CACHE.items()):
        loop = loop_ref()
        if loop is None or loop.is_closed():
            stale_keys.append(k)
    for k in stale_keys:
        _CLIENT_CACHE.pop(k, None)


def _get_async_client(api_key: str, base_url: str, proxy: str = "") -> AsyncOpenAI:
    """Return a loop-scoped reusable AsyncOpenAI client with HTTP keep-alive connection pooling."""
    _prune_stale_clients()
    loop = asyncio.get_running_loop()
    clean_proxy = (proxy or "").strip()
    cache_key = (id(loop), api_key, base_url, clean_proxy)
    cached = _CLIENT_CACHE.get(cache_key)
    if cached is not None:
        return cached[1]

    if len(_CLIENT_CACHE) >= _MAX_CACHED_CLIENTS:
        oldest_key = next(iter(_CLIENT_CACHE))
        old_loop_ref, _old_client, old_http = _CLIENT_CACHE.pop(oldest_key)
        old_loop = old_loop_ref()
        if old_loop is not None and not old_loop.is_closed():
            try:
                old_loop.create_task(old_http.aclose())
            except Exception:
                pass

    http_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(60.0, connect=15.0),
        "limits": httpx.Limits(max_connections=16, max_keepalive_connections=8),
        "trust_env": False,
    }
    if clean_proxy:
        http_kwargs["proxy"] = clean_proxy
    http_client = httpx.AsyncClient(**http_kwargs)
    client = AsyncOpenAI(
        api_key=api_key,
        base_url=base_url,
        http_client=http_client,
    )
    _CLIENT_CACHE[cache_key] = (weakref.ref(loop), client, http_client)
    return client


async def close_ai_clients() -> None:
    """Close all cached AsyncOpenAI HTTP clients cleanly on shutdown."""
    items = list(_CLIENT_CACHE.values())
    _CLIENT_CACHE.clear()
    for loop_ref, _client, http_client in items:
        loop = loop_ref()
        if loop is None or loop.is_closed():
            continue
        try:
            await http_client.aclose()
        except Exception as exc:
            logger.debug("关闭 AI HTTP 客户端时忽略异常: %s", exc)


def filter_valid_tags(tags: list[str] | str | None) -> list[str]:
    """Sanitize and keep 1-10 clean Bilibili tags (Chinese/English/digits, <=20 chars each)."""
    raw_items: list[Any]
    if isinstance(tags, str):
        raw_items = [s for s in _TAG_SPLIT_RE.split(tags.strip()) if s]
    elif isinstance(tags, (list, tuple, set)):
        raw_items = list(tags)
    else:
        raw_items = []

    filtered: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, str):
            continue
        cleaned = _TAG_CLEAN_RE.sub("", raw.strip())[:20]
        if not cleaned or cleaned.lower() in seen:
            continue
        filtered.append(cleaned)
        seen.add(cleaned.lower())
        if len(filtered) >= 10:
            break
    if not filtered:
        return ["视频"]
    return filtered


def _render_prompt_template(template: str, values: dict[str, str]) -> str:
    """Safely substitute known {placeholders} without crashing on raw JSON braces."""
    escaped = template.replace("{{", "\x00LBRACE\x00").replace("}}", "\x00RBRACE\x00")
    rendered = _PLACEHOLDER_RE.sub(
        lambda m: values[m.group(1)] if m.group(1) in values else m.group(0),
        escaped,
    )
    return rendered.replace("\x00LBRACE\x00", "{").replace("\x00RBRACE\x00", "}")


def _strip_json(text: str) -> str:
    cleaned = _JSON_FENCE_RE.sub("", (text or "").strip()).strip()
    if cleaned.startswith("{"):
        return cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _finalize_ai_tid(
    raw_tid: object,
    raw_name: object,
    raw_reason: object,
    fallback_tid: int,
) -> tuple[int, str, str]:
    """Reconcile AI tid/name, log mismatches, and annotate reason on fallback."""
    tid, canonical_name, resolution = resolve_ai_tid(raw_tid, raw_name, fallback_tid)
    reason = str(raw_reason or "").strip()

    if resolution == "name_override":
        logger.warning(
            "AI 返回分区 tid=%r 与分区名 %r 不一致，已按分区名纠偏为 %d（%s）",
            raw_tid,
            raw_name,
            tid,
            canonical_name,
        )
    elif resolution == "name_recovered":
        logger.warning(
            "AI 返回非法分区 tid=%r，已按分区名 %r 恢复为 %d（%s）",
            raw_tid,
            raw_name,
            tid,
            canonical_name,
        )
    elif resolution == "fallback":
        logger.warning(
            "AI 返回非法分区 tid=%r（name=%r），已回退到默认分区 %d（%s）",
            raw_tid,
            raw_name,
            tid,
            canonical_name,
        )
        note = f"AI 返回分区无效，已自动回退到默认分区「{canonical_name}」"
        reason = f"{reason}（{note}）" if reason else note

    return tid, canonical_name, reason


def resolve_provider(provider: str, api_key: str, model_name: str, api_base_url: str) -> tuple[str, str, str]:
    key = (provider or "deepseek").strip().lower()
    if key == "custom":
        return api_key.strip(), api_base_url.strip(), model_name.strip()
    preset = PROVIDER_PRESETS.get(key) or PROVIDER_PRESETS["deepseek"]
    return (
        api_key.strip(),
        (api_base_url or preset["default_base_url"]).strip(),
        (model_name or preset["default_model"]).strip(),
    )


async def _call_json_llm_async(
    client: AsyncOpenAI,
    *,
    provider: str,
    model_name: str,
    prompt: str,
    temperature: float = 0.5,
    max_tokens: int = 1536,
) -> tuple[dict[str, Any] | None, str]:
    extra: dict[str, Any] = {"max_tokens": max_tokens}
    if provider in _JSON_MODE_PROVIDERS:
        extra["response_format"] = {"type": "json_object"}

    last_err = ""
    for attempt in range(3):
        try:
            resp = await client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": prompt}],
                temperature=temperature,
                timeout=60,
                **extra,
            )
            if not resp.choices or not resp.choices[0].message:
                last_err = "模型返回空 choices"
                continue
            content = (resp.choices[0].message.content or "").strip()
            if not content:
                last_err = "模型返回空内容"
                continue
            parsed = json.loads(_strip_json(content))
            if isinstance(parsed, dict):
                return parsed, ""
            last_err = "模型输出不是 JSON 对象"
        except asyncio.CancelledError:
            raise
        except json.JSONDecodeError as exc:
            last_err = f"JSON 解析失败: {exc.msg}"
            logger.warning("AI JSON 解析失败 (第 %d 次): %s", attempt + 1, last_err)
        except Exception as exc:
            err_str = str(exc)
            low_err = err_str.lower()
            if "response_format" in extra and ("response_format" in low_err or "json_object" in low_err):
                logger.info("当前模型不支持 response_format=json_object，降级纯文本 JSON 解析")
                extra.pop("response_format", None)
                continue
            return None, err_str
    return None, last_err or "重试 3 次后仍未能产出合法 JSON"


async def async_rewrite_and_recommend(
    *,
    title: str,
    description: str,
    tags: list[str],
    options: AiOptions | None = None,
    provider: str = "deepseek",
    model_name: str = "",
    api_key: str = "",
    api_base_url: str = "",
    fallback_tid: int = DEFAULT_FALLBACK_TID,
    rewrite_prompt: str = "",
    tid_prompt: str = "",
    proxy: str = "",
) -> dict[str, Any]:
    """Rewrite metadata & pick Bilibili TID asynchronously using a pooled AsyncOpenAI client."""
    opts = options or AiOptions(
        provider=provider,
        model_name=model_name,
        api_key=api_key,
        api_base_url=api_base_url,
        fallback_tid=fallback_tid,
        rewrite_prompt=rewrite_prompt,
        tid_prompt=tid_prompt,
        proxy=proxy,
    )
    resolved_key, base_url, resolved_model = resolve_provider(
        opts.provider, opts.api_key, opts.model_name, opts.api_base_url
    )
    if not resolved_key and opts.provider.lower() != "ollama":
        return {"ok": False, "error": f"缺少 {opts.provider} 的 API Key，请先在「设置」中填写"}
    if not base_url or not resolved_model:
        return {"ok": False, "error": "请填写完整的 API Base URL 和模型名称"}

    client = _get_async_client(resolved_key or "ollama", base_url, opts.proxy)
    tags_text = "、".join(tags or [])
    provider_key = opts.provider.lower()

    if not opts.rewrite_prompt.strip() and not opts.tid_prompt.strip():
        merged_prompt = f"""【重要】你必须且只能输出一个严格 JSON 对象，禁止输出任何解释文字。
输出格式：
{{
  "title": "...",
  "description": "...",
  "tags": ["...", "..."],
  "reason": "简短推荐理由",
  "name": "分区名称",
  "tid": 分区ID数字
}}

你是 B 站视频运营编辑兼投稿分区专家，正在整理一条 YouTube 转载视频的元数据。请先按【改写规则】改写成自然且符合 B 站规范的中文内容，再按【分区规则】从下方分区表推荐最匹配的二级分区。

【改写规则】
- 标题：简洁抓人，建议 15-45 字（严禁超过 80 字）；如原标题含日期（如 240707、20240707）请保留；专有名词使用中文圈通用称呼或保留英文原名；不过度标题党，最多 1-2 个 emoji
- 简介：用客观第三人称精炼概括核心看点（建议 60-300 字）；去除广告赞助、版权声明、外链、抽奖及「订阅/关注频道」等原平台引流话术；如含有效章节时间轴（如 00:00）可保留并翻译；原始简介为空时仅基于标题简述，严禁编造
- 标签：6-10 个高相关性标签，每个不超过 20 字，仅允许中文、英文和数字（禁止空格、标点和 emoji）

【分区规则】
- 先确定最匹配的二级分区名称（name 必须与下方【B站分区表】中括号前的名称完全一致），再精确填写该名称右侧括号内的数字作为 tid，严禁串行错位、编造或返回大区名称
- 优先按核心内容形态匹配：硬件/手机/外设评测→数码(95)、软件教程→软件应用(230)、编程/AI开发→计算机技术(231)、原理/自然科普→科学科普(201)；电竞赛事→电子竞技(171)，否则按平台选单机(17)/网游(65)/手游(172)；影视解说→影视杂谈(182)、混剪→影视剪辑(183)、预告→预告·资讯(184)、AI短片→AI影像(259)；演出→音乐现场(29)、直拍→音乐粉丝饭拍(266)、AI音乐→AI音乐(265)；旅行Vlog→出行(250)、泛生活→日常(21)

【B站分区表】
{BILIBILI_TID_TABLE}

原始标题:
{title}

原始简介:
{(description or "")[:1200]}

原始标签:
{tags_text}
"""
        parsed, err = await _call_json_llm_async(
            client, provider=provider_key, model_name=resolved_model, prompt=merged_prompt
        )
        if not parsed or not parsed.get("title"):
            return {"ok": False, "error": err or "AI 改写未返回有效标题"}
        tid, tid_name, tid_reason = _finalize_ai_tid(
            parsed.get("tid"),
            parsed.get("name"),
            parsed.get("reason"),
            opts.fallback_tid,
        )
        return {
            "ok": True,
            "title": str(parsed.get("title") or title)[:80],
            "description": str(parsed.get("description") or "")[:2000],
            "tags": filter_valid_tags(parsed.get("tags")),
            "tid": tid,
            "tid_name": tid_name,
            "tid_reason": tid_reason,
        }

    # Custom prompt path: 2-step rewrite + tid
    tpl = opts.rewrite_prompt.strip() or DEFAULT_REWRITE_PROMPT
    step1_prompt = _render_prompt_template(
        tpl,
        {
            "title": title,
            "description": (description or "")[:2000],
            "tags": "\n".join(tags or []),
        },
    )

    parsed1, err1 = await _call_json_llm_async(
        client, provider=provider_key, model_name=resolved_model, prompt=step1_prompt, temperature=0.7
    )
    if not parsed1 or not parsed1.get("title"):
        return {"ok": False, "error": err1 or "AI 改写未返回有效标题"}

    new_title = str(parsed1.get("title") or title)[:80]
    new_desc = str(parsed1.get("description") or "")[:2000]
    new_tags = filter_valid_tags(parsed1.get("tags"))

    tid_tpl = opts.tid_prompt.strip() or DEFAULT_TID_PROMPT
    step2_prompt = _render_prompt_template(
        tid_tpl,
        {
            "title": new_title,
            "description": new_desc[:500],
            "tags": "、".join(new_tags),
            "BILIBILI_TID_TABLE": BILIBILI_TID_TABLE,
        },
    )

    parsed2, _ = await _call_json_llm_async(
        client, provider=provider_key, model_name=resolved_model, prompt=step2_prompt, temperature=0.3
    )
    if parsed2:
        tid, tid_name, tid_reason = _finalize_ai_tid(
            parsed2.get("tid"),
            parsed2.get("name"),
            parsed2.get("reason"),
            opts.fallback_tid,
        )
    else:
        tid, tid_name, _ = resolve_ai_tid(None, "", opts.fallback_tid)
        tid_reason = f"AI 未返回有效分区，已使用默认分区「{tid_name}」"

    return {
        "ok": True,
        "title": new_title,
        "description": new_desc,
        "tags": new_tags,
        "tid": tid,
        "tid_name": tid_name,
        "tid_reason": tid_reason,
    }


def rewrite_and_recommend(**kwargs: Any) -> dict[str, Any]:
    """Synchronous compatibility wrapper around async_rewrite_and_recommend."""
    return asyncio.run(async_rewrite_and_recommend(**kwargs))


async def async_test_ai_connection(options: AiOptions) -> dict[str, Any]:
    """Run a lightweight connectivity and auth probe against the configured LLM endpoint."""
    resolved_key, base_url, resolved_model = resolve_provider(
        options.provider, options.api_key, options.model_name, options.api_base_url
    )
    if not resolved_key and options.provider.lower() != "ollama":
        return {"ok": False, "error": f"缺少 {options.provider} 的 API Key，请先填写后再测试"}
    if not base_url or not resolved_model:
        return {"ok": False, "error": "请填写完整的 API Base URL 和模型名称"}

    client = _get_async_client(resolved_key or "ollama", base_url, options.proxy)
    started = time.perf_counter()
    try:
        resp = await client.chat.completions.create(
            model=resolved_model,
            messages=[{"role": "user", "content": "Reply with OK."}],
            max_tokens=8,
            temperature=0,
            timeout=20,
        )
        latency_ms = max(1, int((time.perf_counter() - started) * 1000))
        reply = ""
        if resp.choices and resp.choices[0].message:
            reply = (resp.choices[0].message.content or "").strip()
        return {
            "ok": True,
            "provider": options.provider,
            "model": resolved_model,
            "latency_ms": latency_ms,
            "reply": reply[:40],
            "message": f"连接成功（{resolved_model} · {latency_ms}ms）",
        }
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return {"ok": False, "error": str(exc) or type(exc).__name__}
