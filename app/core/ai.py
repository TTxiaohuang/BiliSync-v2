"""AI metadata rewriting and Bilibili TID recommendation (OpenAI-compatible)."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from openai import OpenAI

from app.config import BILIBILI_TID_TABLE, DEFAULT_REWRITE_PROMPT, PROVIDER_PRESETS

logger = logging.getLogger(__name__)

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def filter_valid_tags(tags: list[str] | None) -> list[str]:
    """Keep 6-10 clean Bilibili tags (Chinese/English/digits, <=20 chars each)."""
    filtered: list[str] = []
    seen: set[str] = set()
    for raw in tags or []:
        if not isinstance(raw, str):
            continue
        t = raw.strip()
        if not t or len(t) > 20 or t.lower() in seen:
            continue
        if all(("\u4e00" <= c <= "\u9fff") or ("a" <= c.lower() <= "z") or ("0" <= c <= "9") for c in t):
            filtered.append(t)
            seen.add(t.lower())
    filtered = filtered[:10]
    while len(filtered) < 6:
        filtered.append(f"内容{len(filtered) + 1}")
    return filtered


def _strip_json(text: str) -> str:
    cleaned = _JSON_FENCE_RE.sub("", (text or "").strip()).strip()
    if cleaned.startswith("{"):
        return cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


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


def _call_json_llm(
    client: OpenAI,
    *,
    provider: str,
    model_name: str,
    prompt: str,
    temperature: float = 0.5,
    max_tokens: int = 1536,
) -> tuple[dict[str, Any] | None, str]:
    extra: dict[str, Any] = {}
    if provider in ("deepseek", "mimo"):
        extra["response_format"] = {"type": "json_object"}
        extra["max_tokens"] = max_tokens

    last_err = ""
    for attempt in range(3):
        try:
            resp = client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": prompt}],
                temperature=temperature,
                timeout=60,
                **extra,
            )
            content = (resp.choices[0].message.content or "").strip()
            if not content:
                last_err = "模型返回空内容"
                continue
            parsed = json.loads(_strip_json(content))
            if isinstance(parsed, dict):
                return parsed, ""
            last_err = "模型输出不是 JSON 对象"
        except json.JSONDecodeError as exc:
            last_err = f"JSON 解析失败: {exc.msg}"
            logger.warning("AI JSON 解析失败 (第 %d 次): %s", attempt + 1, last_err)
        except Exception as exc:
            return None, str(exc)
    return None, last_err or "重试 3 次后仍未能产出合法 JSON"


def rewrite_and_recommend(
    *,
    title: str,
    description: str,
    tags: list[str],
    provider: str,
    model_name: str,
    api_key: str,
    api_base_url: str,
    fallback_tid: int = 171,
    rewrite_prompt: str = "",
    tid_prompt: str = "",
) -> dict[str, Any]:
    """Rewrite metadata & pick Bilibili TID. Uses 1 call by default; 2 calls if custom prompt set."""
    resolved_key, base_url, resolved_model = resolve_provider(provider, api_key, model_name, api_base_url)
    if not resolved_key and provider.lower() != "ollama":
        return {"ok": False, "error": f"缺少 {provider} 的 API Key，请先在「设置」中填写"}
    if not base_url or not resolved_model:
        return {"ok": False, "error": "请填写完整的 API Base URL 和模型名称"}

    client = OpenAI(api_key=resolved_key or "ollama", base_url=base_url)
    tags_text = "、".join(tags or [])

    if not rewrite_prompt.strip() and not tid_prompt.strip():
        merged_prompt = f"""【重要】你必须且只能输出一个严格 JSON 对象，禁止输出任何解释文字。
输出格式：
{{
  "title": "...",
  "description": "...",
  "tags": ["...", "..."],
  "tid": 分区ID数字,
  "name": "分区名称",
  "reason": "简短推荐理由"
}}

你是 B 站运营编辑兼分区专家。请先按【改写规则】改写 YouTube 元数据，再按【分区规则】推荐最合适的 B 站分区。

【改写规则】
- 标题：保留原始标题中的日期格式（如 240707、20240707）；使用中文互联网通用称号；不要浮夸营销，最多 1-2 个 emoji；不超过 80 字
- 简介：去除广告、版权声明与第三方平台引流；核心信息译为中文；英文专有名词可保留原文
- 标签：6-10 个，每个不超过 20 字，只能包含中文、英文和数字

【分区规则】
- 只从下方【B站分区表】中选择一个最匹配的二级分区 tid，禁止编造

【B站分区表】
{BILIBILI_TID_TABLE}

原始标题:
{title}

原始简介:
{(description or "")[:800]}

原始标签:
{tags_text}
"""
        parsed, err = _call_json_llm(
            client, provider=provider.lower(), model_name=resolved_model, prompt=merged_prompt
        )
        if not parsed or not parsed.get("title"):
            return {"ok": False, "error": err or "AI 改写未返回有效标题"}
        try:
            tid = int(parsed.get("tid")) if parsed.get("tid") is not None else fallback_tid
        except (TypeError, ValueError):
            tid = fallback_tid
        return {
            "ok": True,
            "title": str(parsed.get("title") or title)[:80],
            "description": str(parsed.get("description") or "")[:2000],
            "tags": filter_valid_tags(parsed.get("tags")),
            "tid": tid,
            "tid_name": str(parsed.get("name") or ""),
            "tid_reason": str(parsed.get("reason") or ""),
        }

    # Custom prompt path: 2-step rewrite + tid
    tpl = rewrite_prompt.strip() or DEFAULT_REWRITE_PROMPT
    try:
        step1_prompt = tpl.format(title=title, description=description, tags="\n".join(tags or []))
    except Exception as exc:
        return {"ok": False, "error": f"自定义改写 Prompt 格式化失败: {exc}"}

    parsed1, err1 = _call_json_llm(
        client, provider=provider.lower(), model_name=resolved_model, prompt=step1_prompt, temperature=0.7
    )
    if not parsed1 or not parsed1.get("title"):
        return {"ok": False, "error": err1 or "AI 改写未返回有效标题"}

    new_title = str(parsed1.get("title") or title)[:80]
    new_desc = str(parsed1.get("description") or "")[:2000]
    new_tags = filter_valid_tags(parsed1.get("tags"))

    default_tid_tpl = (
        "你必须只输出严格 JSON：{{\"tid\": 数字, \"name\": \"分区名\", \"reason\": \"理由\"}}。\n"
        "从下方分区表选择最适合该视频的二级分区：\n{BILIBILI_TID_TABLE}\n\n"
        "标题：{title}\n简介：{description}\n标签：{tags}"
    )
    tid_tpl = tid_prompt.strip() or default_tid_tpl
    try:
        step2_prompt = tid_tpl.format(
            title=new_title,
            description=new_desc[:500],
            tags="、".join(new_tags),
            BILIBILI_TID_TABLE=BILIBILI_TID_TABLE,
        )
    except Exception:
        step2_prompt = default_tid_tpl.format(
            title=new_title, description=new_desc[:500], tags="、".join(new_tags), BILIBILI_TID_TABLE=BILIBILI_TID_TABLE
        )

    parsed2, _ = _call_json_llm(
        client, provider=provider.lower(), model_name=resolved_model, prompt=step2_prompt, temperature=0.3
    )
    tid = fallback_tid
    tid_name = ""
    tid_reason = ""
    if parsed2:
        try:
            if parsed2.get("tid") is not None:
                tid = int(parsed2["tid"])
        except (TypeError, ValueError):
            tid = fallback_tid
        tid_name = str(parsed2.get("name") or "")
        tid_reason = str(parsed2.get("reason") or "")

    return {
        "ok": True,
        "title": new_title,
        "description": new_desc,
        "tags": new_tags,
        "tid": tid,
        "tid_name": tid_name,
        "tid_reason": tid_reason,
    }
