"""Configuration, constants, Bilibili categories, and tool discovery."""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("BILISYNC_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = DATA_DIR / "bilisync.db"
COOKIES_DIR = DATA_DIR / "cookies"
DOWNLOADS_DIR = DATA_DIR / "downloads"
WEB_DIR = BASE_DIR / "web"

HOST = "127.0.0.1"
PORT = int(os.getenv("BILISYNC_PORT", "8010"))

ACTIVE_STATUSES = (
    "pending",
    "extracting",
    "rewriting",
    "awaiting_review",
    "ready_to_download",
    "downloading",
    "ready_to_upload",
    "uploading",
)
RUNNING_STATUSES = ("extracting", "rewriting", "downloading", "uploading")
HISTORY_STATUSES = ("done", "failed", "skipped")

# Bounded pipeline buffer limits
PREPROCESS_REVIEW_BUFFER = 5   # Max awaiting_review tasks prepared ahead when require_review=True
PREPROCESS_AUTO_BUFFER = 2     # Max downstream tasks prepared ahead when require_review=False
PREDOWNLOAD_BUFFER = 1         # Strict cap: at most 1 pre-downloaded video waiting in ready_to_upload
DEFAULT_FALLBACK_TID = 171     # Default Bilibili leaf category (电子竞技)
UPLOAD_LINE_OPTIONS: tuple[str, ...] = ("auto", "bldsa", "akbd", "estx", "tx", "bda2")
YOUTUBE_QUALITY_OPTIONS: tuple[str, ...] = ("best", "1080p", "mp4_best", "mp4_1080p")


def ensure_dirs(data_dir: Path | None = None) -> None:
    root = data_dir or DATA_DIR
    root.mkdir(parents=True, exist_ok=True)
    (root / "cookies").mkdir(parents=True, exist_ok=True)
    (root / "downloads").mkdir(parents=True, exist_ok=True)


_TOOL_PATH_CACHE: dict[str, str] = {}


def find_tool(name: str) -> str:
    """Locate external binary (ffmpeg / ffprobe / deno / bgutil-pot) on PATH or local tools/ (cached)."""
    cached = _TOOL_PATH_CACHE.get(name)
    if cached and Path(cached).is_file():
        return cached
    found = shutil.which(name)
    if found:
        _TOOL_PATH_CACHE[name] = found
        return found
    suffix = ".exe" if os.name == "nt" else ""
    for candidate in (
        DATA_DIR / "tools" / f"{name}{suffix}",
        BASE_DIR / "tools" / f"{name}{suffix}",
        Path(r"D:\BiliSync\tools") / f"{name}{suffix}",
    ):
        if candidate.is_file():
            resolved = str(candidate)
            _TOOL_PATH_CACHE[name] = resolved
            return resolved
    return name


PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "deepseek": {
        "label": "DeepSeek",
        "default_model": "deepseek-chat",
        "default_base_url": "https://api.deepseek.com/v1",
    },
    "openai": {
        "label": "OpenAI",
        "default_model": "gpt-4o",
        "default_base_url": "https://api.openai.com/v1",
    },
    "claude": {
        "label": "Claude (兼容接口)",
        "default_model": "claude-sonnet-4-5",
        "default_base_url": "https://api.anthropic.com/v1",
    },
    "moonshot": {
        "label": "Moonshot (Kimi)",
        "default_model": "moonshot-v1-8k",
        "default_base_url": "https://api.moonshot.cn/v1",
    },
    "zhipu": {
        "label": "智谱 AI",
        "default_model": "glm-4-flash",
        "default_base_url": "https://open.bigmodel.cn/api/paas/v4/",
    },
    "tongyi": {
        "label": "通义千问",
        "default_model": "qwen-plus",
        "default_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    },
    "doubao": {
        "label": "豆包",
        "default_model": "doubao-pro-256k",
        "default_base_url": "https://ark.cn-beijing.volces.com/api/v3",
    },
    "mimo": {
        "label": "Mimo",
        "default_model": "mimo-v2.5-pro",
        "default_base_url": "https://api.xiaomimimo.com/v1",
    },
    "ollama": {
        "label": "Ollama (本地)",
        "default_model": "qwen2.5",
        "default_base_url": "http://localhost:11434/v1",
    },
    "custom": {
        "label": "自定义 OpenAI 兼容",
        "default_model": "",
        "default_base_url": "",
    },
}

DEFAULT_SETTINGS: dict = {
    "provider": "deepseek",
    "model_name": "deepseek-chat",
    "api_key": "",
    "api_base_url": "https://api.deepseek.com/v1",
    "proxy": "",
    "bilibili_proxy": "",
    "bilibili_upload_line": "auto",
    "ai_proxy": "",
    "youtube_cookie_mode": "auto",
    "youtube_quality": "best",
    "pot_enabled": True,
    "pot_base_url": "http://127.0.0.1:4416",
    "fallback_tid": DEFAULT_FALLBACK_TID,
    "require_review": True,
    "review_timeout_seconds": 60,
    "upload_interval_minutes": 10,
    "jitter_ratio": 0.3,
    "max_retries": 3,
    "base_retry_delay": 10,
    "download_timeout_seconds": 2700,
    "auto_predownload": True,
    "auto_cleanup_files": True,
    "ramdisk_enabled": False,
    "ramdisk_path": "",
    "ramdisk_max_video_mb": 2048,
    "default_batch_limit": 0,
    "rewrite_prompt": "",
    "tid_prompt": "",
}

BILIBILI_CATEGORIES: list[dict] = [
    {"label": "生活", "children": [
        {"tid": 138, "name": "搞笑"}, {"tid": 21, "name": "日常"}, {"tid": 250, "name": "出行"},
        {"tid": 254, "name": "亲子"}, {"tid": 251, "name": "三农"}, {"tid": 239, "name": "家居房产"},
        {"tid": 161, "name": "手工"}, {"tid": 162, "name": "绘画"},
    ]},
    {"label": "游戏", "children": [
        {"tid": 17, "name": "单机游戏"}, {"tid": 65, "name": "网络游戏"}, {"tid": 172, "name": "手机游戏"},
        {"tid": 171, "name": "电子竞技"}, {"tid": 173, "name": "桌游棋牌"}, {"tid": 136, "name": "音游"},
        {"tid": 121, "name": "GMV"}, {"tid": 19, "name": "Mugen"},
    ]},
    {"label": "娱乐", "children": [
        {"tid": 71, "name": "综艺"}, {"tid": 241, "name": "娱乐杂谈"}, {"tid": 242, "name": "娱乐粉丝创作"},
        {"tid": 137, "name": "明星综合"}, {"tid": 262, "name": "CP安利"}, {"tid": 263, "name": "颜值安利"},
        {"tid": 264, "name": "娱乐资讯"},
    ]},
    {"label": "知识", "children": [
        {"tid": 201, "name": "科学科普"}, {"tid": 124, "name": "社科·法律·心理"}, {"tid": 228, "name": "人文历史"},
        {"tid": 207, "name": "财经商业"}, {"tid": 208, "name": "校园学习"}, {"tid": 209, "name": "职业职场"},
        {"tid": 229, "name": "设计·创意"}, {"tid": 122, "name": "野生技能协会"},
    ]},
    {"label": "科技", "children": [
        {"tid": 95, "name": "数码"}, {"tid": 230, "name": "软件应用"}, {"tid": 231, "name": "计算机技术"},
        {"tid": 232, "name": "科工机械"}, {"tid": 233, "name": "极客DIY"},
    ]},
    {"label": "影视", "children": [
        {"tid": 182, "name": "影视杂谈"}, {"tid": 183, "name": "影视剪辑"}, {"tid": 85, "name": "小剧场"},
        {"tid": 256, "name": "短片"}, {"tid": 184, "name": "预告·资讯"}, {"tid": 259, "name": "AI影像"},
        {"tid": 260, "name": "影视整活"}, {"tid": 261, "name": "影视综合"},
    ]},
    {"label": "音乐", "children": [
        {"tid": 28, "name": "原创音乐"}, {"tid": 31, "name": "翻唱"}, {"tid": 59, "name": "演奏"},
        {"tid": 29, "name": "音乐现场"}, {"tid": 193, "name": "MV"}, {"tid": 30, "name": "VOCALOID·UTAU"},
        {"tid": 243, "name": "乐评盘点"}, {"tid": 244, "name": "音乐教学"}, {"tid": 265, "name": "AI音乐"},
        {"tid": 266, "name": "音乐粉丝饭拍"}, {"tid": 267, "name": "电台"}, {"tid": 130, "name": "音乐综合"},
    ]},
    {"label": "动画", "children": [
        {"tid": 24, "name": "MAD·AMV"}, {"tid": 25, "name": "MMD·3D"}, {"tid": 47, "name": "同人·手书"},
        {"tid": 257, "name": "配音"}, {"tid": 210, "name": "模玩·周边"}, {"tid": 86, "name": "特摄"},
        {"tid": 253, "name": "动漫杂谈"}, {"tid": 27, "name": "综合"},
    ]},
    {"label": "时尚", "children": [
        {"tid": 157, "name": "美妆护肤"}, {"tid": 252, "name": "仿妆cos"}, {"tid": 158, "name": "穿搭"},
        {"tid": 159, "name": "时尚潮流"},
    ]},
    {"label": "美食", "children": [
        {"tid": 76, "name": "美食制作"}, {"tid": 212, "name": "美食侦探"}, {"tid": 213, "name": "美食测评"},
        {"tid": 214, "name": "田园美食"}, {"tid": 215, "name": "美食记录"},
    ]},
    {"label": "汽车", "children": [
        {"tid": 176, "name": "汽车生活"}, {"tid": 227, "name": "购车攻略"}, {"tid": 258, "name": "汽车知识科普"},
        {"tid": 247, "name": "新能源车"}, {"tid": 245, "name": "赛车"}, {"tid": 246, "name": "改装玩车"},
        {"tid": 240, "name": "摩托车"}, {"tid": 248, "name": "房车"},
    ]},
    {"label": "运动", "children": [
        {"tid": 235, "name": "篮球"}, {"tid": 249, "name": "足球"}, {"tid": 164, "name": "健身"},
        {"tid": 236, "name": "竞技体育"}, {"tid": 237, "name": "运动文化"}, {"tid": 238, "name": "运动综合"},
    ]},
    {"label": "动物圈", "children": [
        {"tid": 218, "name": "喵星人"}, {"tid": 219, "name": "汪星人"}, {"tid": 222, "name": "小宠异宠"},
        {"tid": 221, "name": "野生动物"}, {"tid": 220, "name": "动物二创"}, {"tid": 75, "name": "动物综合"},
    ]},
    {"label": "舞蹈", "children": [
        {"tid": 20, "name": "宅舞"}, {"tid": 198, "name": "街舞"}, {"tid": 199, "name": "明星舞蹈"},
        {"tid": 200, "name": "国风舞蹈"}, {"tid": 255, "name": "颜值·网红舞"}, {"tid": 156, "name": "舞蹈教程"},
        {"tid": 154, "name": "舞蹈综合"},
    ]},
    {"label": "鬼畜", "children": [
        {"tid": 22, "name": "鬼畜调教"}, {"tid": 26, "name": "音MAD"}, {"tid": 126, "name": "人力VOCALOID"},
        {"tid": 216, "name": "鬼畜剧场"}, {"tid": 127, "name": "教程演示"},
    ]},
    {"label": "国创", "children": [
        {"tid": 168, "name": "国产原创相关"}, {"tid": 169, "name": "布袋戏"},
        {"tid": 195, "name": "动态漫·广播剧"}, {"tid": 170, "name": "资讯"},
    ]},
]

BILIBILI_TID_TABLE = "\n".join(
    f"{cat['label']}区：" + " | ".join(f"{c['name']}({c['tid']})" for c in cat["children"])
    for cat in BILIBILI_CATEGORIES
)

VALID_BILIBILI_TIDS: frozenset[int] = frozenset(
    int(c["tid"]) for cat in BILIBILI_CATEGORIES for c in cat["children"]
)

BILIBILI_TID_TO_NAME: dict[int, str] = {
    int(c["tid"]): str(c["name"])
    for cat in BILIBILI_CATEGORIES
    for c in cat["children"]
}

BILIBILI_NAME_TO_TID: dict[str, int] = {
    str(c["name"]).lower(): int(c["tid"])
    for cat in BILIBILI_CATEGORIES
    for c in cat["children"]
}

_TID_NAME_QUOTES = " \t\r\n\"'「」『』【】[]《》()（）"
_TID_NAME_TRAILING_ID_RE = re.compile(r"\s*[（(]\s*\d+\s*[)）]\s*$")
_TID_NAME_SEP_RE = re.compile(r"[/／>＞\-—:：]+")


def lookup_tid_by_name(name: object) -> int | None:
    """Resolve an official Bilibili leaf category name (with light normalization) to its TID."""
    if not isinstance(name, str):
        return None
    raw = name.strip()
    if not raw:
        return None

    def _match_candidate(text: str) -> int | None:
        cleaned = _TID_NAME_TRAILING_ID_RE.sub("", text.strip()).strip(_TID_NAME_QUOTES)
        if not cleaned:
            return None
        hit = BILIBILI_NAME_TO_TID.get(cleaned.lower())
        if hit is not None:
            return hit
        for suffix in ("子分区", "分区", "区"):
            if cleaned.endswith(suffix) and len(cleaned) > len(suffix):
                trimmed = cleaned[: -len(suffix)].strip(_TID_NAME_QUOTES)
                hit = BILIBILI_NAME_TO_TID.get(trimmed.lower())
                if hit is not None:
                    return hit
        return None

    direct = _match_candidate(raw)
    if direct is not None:
        return direct

    parts = [p for p in _TID_NAME_SEP_RE.split(raw) if p.strip()]
    if len(parts) > 1:
        return _match_candidate(parts[-1])
    return None


def validate_tid(tid: object, fallback_tid: int = DEFAULT_FALLBACK_TID) -> int:
    """Ensure tid is a valid Bilibili leaf category ID; fallback safely otherwise."""
    safe_fallback = int(fallback_tid) if int(fallback_tid or 0) in VALID_BILIBILI_TIDS else DEFAULT_FALLBACK_TID
    try:
        cand = int(tid)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return safe_fallback
    return cand if cand in VALID_BILIBILI_TIDS else safe_fallback


def resolve_ai_tid(
    raw_tid: object,
    raw_name: object = "",
    fallback_tid: int = DEFAULT_FALLBACK_TID,
) -> tuple[int, str, str]:
    """Reconcile AI-returned (tid, name) against the canonical category table.

    Returns ``(tid, canonical_name, resolution)`` where ``resolution`` is:
    - ``""``: exact match or valid TID without conflicting name
    - ``"name_override"``: valid TID disagreed with canonical ``raw_name``; trusted ``raw_name``
    - ``"name_recovered"``: invalid/missing TID recovered from canonical ``raw_name``
    - ``"fallback"``: neither TID nor name matched; fell back to ``fallback_tid``
    """
    valid_tid: int | None = None
    try:
        cand = int(raw_tid)  # type: ignore[arg-type]
        if cand in VALID_BILIBILI_TIDS:
            valid_tid = cand
    except (TypeError, ValueError):
        valid_tid = None

    name_tid = lookup_tid_by_name(raw_name)

    if name_tid is not None:
        if valid_tid is None:
            return name_tid, BILIBILI_TID_TO_NAME[name_tid], "name_recovered"
        if valid_tid != name_tid:
            return name_tid, BILIBILI_TID_TO_NAME[name_tid], "name_override"
        return valid_tid, BILIBILI_TID_TO_NAME[valid_tid], ""

    if valid_tid is not None:
        return valid_tid, BILIBILI_TID_TO_NAME[valid_tid], ""

    safe_fallback = validate_tid(fallback_tid, DEFAULT_FALLBACK_TID)
    return safe_fallback, BILIBILI_TID_TO_NAME[safe_fallback], "fallback"

DEFAULT_REWRITE_PROMPT = """【重要】你必须且只能输出严格 JSON 对象，禁止输出任何 JSON 以外的文字。
输出格式：
{{
  "title": "...",
  "description": "...",
  "tags": ["...", "...", "..."]
}}

你是 B 站视频运营编辑，正在整理一条 YouTube 转载视频的元数据。请将其改写成自然、吸引人且符合 B 站规范的中文内容：
- 标题：简洁抓人，建议 15-45 字（严禁超过 80 字）；如原标题含日期（如 240707、20240707）请保留；专有名词（人名、游戏名、产品型号、品牌等）使用中文圈通用称呼或保留英文原名；不过度标题党，最多 1-2 个 emoji。
- 简介：用客观第三人称精炼概括视频核心看点（建议 60-300 字）；去除广告赞助、版权声明、外链、抽奖以及「订阅/关注频道」等原平台引流话术；如原始简介含有效章节时间轴（如 00:00）可保留并翻译；原始简介为空时仅基于标题简述，严禁编造视频中未提及的内容。
- 标签：6-10 个高相关性标签（含核心主题、领域词及专有名词），每个不超过 20 字，仅允许中文、英文和数字（禁止空格、标点和 emoji）。

原始标题:
{title}

原始简介:
{description}

原始标签:
{tags}
"""

DEFAULT_TID_PROMPT = """【重要】你必须且只能输出严格 JSON 对象，禁止输出任何 JSON 以外的文字。
输出格式：
{{
  "reason": "简短推荐理由",
  "name": "分区名称",
  "tid": 分区ID数字
}}

你是 B 站投稿分区专家。请根据视频内容，仅从下方【B站分区表】中选择一个最匹配的二级分区：
- 先确定最匹配的二级分区名称（name 必须与表内括号前的分区名称完全一致），再精确填写该名称右侧括号内的数字作为 tid，严禁串行错位、编造分区或返回大区名称。
- 按视频核心内容形态优先匹配：
  - 硬件/手机/电脑/外设评测选「数码(95)」；软件教程选「软件应用(230)」；编程/AI开发选「计算机技术(231)」；纯原理/自然科普选「科学科普(201)」；
  - 电竞赛事/职业对局选「电子竞技(171)」，否则按平台选单机(17)/网游(65)/手游(172)；
  - 影视解说/影评选「影视杂谈(182)」，混剪/片段选「影视剪辑(183)」，官方预告选「预告·资讯(184)」，AI生成短片选「AI影像(259)」；
  - 演出/演唱会选「音乐现场(29)」，粉丝直拍选「音乐粉丝饭拍(266)」，AI翻唱/生成音乐选「AI音乐(265)」；
  - 旅行/户外 Vlog 选「出行(250)」，泛生活随拍选「日常(21)」。

【B站分区表】
{BILIBILI_TID_TABLE}

标题:
{title}

简介:
{description}

标签:
{tags}
"""
