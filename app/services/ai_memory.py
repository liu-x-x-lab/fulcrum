"""AI 长期记忆:对接 Hindsight 记忆服务(召回 recall / 写入 retain)。

设计要点:
- 记忆库按"会话"划分:每个群一个库,每个渠道的私聊共用一个库;库内用标签 user:<发言人> 区分是谁说的,
  召回时带上发言人标签,既能拿到这个人的记忆,也能拿到没有标签的群共同背景。库名带租户前缀,租户之间互不可见。
- 记忆服务地址来自平台配置 HINDSIGHT_URL(环境变量,不是租户可填项,所以不存在被租户指向内部服务的风险)。
  没配置时整个模块不工作,AI 对话照常聊天,只是没有长期记忆。
- 记忆服务出任何问题都不能影响聊天:召回失败返回空、写入失败只记日志;连续失败后短时间内直接跳过(断路),
  避免每条消息都白等一次超时。
- 写入使用异步模式(记忆服务在后台用 LLM 抽取事实,可能要几秒到几十秒),不会阻塞聊天回复。
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import datetime
from typing import Any
from urllib.parse import quote

from app.core.logging import get_logger
from app.core.settings import settings
from app.core.time import now_shanghai
from app.services.platform_components import is_component_enabled

logger = get_logger(__name__)

API_PREFIX = "/v1/default/banks"
# 召回要尽快返回,聊天在等它;写入是异步入队,也不用等太久。
RECALL_TIMEOUT_SECONDS = 4
RETAIN_TIMEOUT_SECONDS = 6
ADMIN_TIMEOUT_SECONDS = 15
# 注入提示词的记忆条数与长度上限。
RECALL_MAX_ITEMS = 8
RECALL_MAX_TOKENS = 800
MEMORY_ITEM_CHARS = 200
# 过短或无信息量的闲聊（如"哈哈""下周一再看"）不值得写入长期记忆。
MIN_REMEMBER_CHARS = 10
MIN_UNIQUE_CHARS = 4
# 记忆服务连续不可用时,这么多秒内不再尝试。
CIRCUIT_OPEN_SECONDS = 60
# 列出记忆库时每页条数。
PAGE_SIZE = 100

_URL_PATTERN = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_EMOJI_BRACKET_PATTERN = re.compile(r"\[[^\]]{1,12}\]")
_PUNCT_SPACE_PATTERN = re.compile(r"[\s\W_]+", re.UNICODE)
_NOISE_PHRASE_PATTERN = re.compile(
    r"^(?:"
    r"(?:哈哈|呵呵|嘿嘿|嘻嘻|呜呜|草|牛逼|牛批|厉害|可以|好的|收到|明白|知道了|嗯嗯|哦哦|好吧|行吧|谢谢|感谢|辛苦了|加油|晚安|早安|午安|确实|同意|附议|\+1|666|233)+"
    r"|(?:下周[一二三四五六日天]?|明天|改天|回头|等会儿?|过几天|有空|有时间)(?:再看|再说|再聊|再弄|再议|再定|再试试?)吧?"
    r"|(?:看看|发一下|发我|拉一下|通过一下|在吗|有人吗|出来聊天|打卡|签到|冒泡)"
    r")[!！。.?？~～,，\s]*$",
    re.IGNORECASE,
)
_SPAM_TOKEN_PATTERN = re.compile(r"(?:￥[0-9A-Za-z]{6,}￥|复制.*打开(?:淘宝|京东|拼多多|抖音)|砍一刀|助力领红包)")

_down_until = 0.0
_lock = threading.Lock()


def is_configured() -> bool:
    return bool(str(settings.hindsight_url or "").strip()) and is_component_enabled("hindsight")


def _base_url() -> str:
    return str(settings.hindsight_url or "").strip().rstrip("/")


def bank_prefix(tenant_id: int) -> str:
    """租户的记忆库名前缀,清空记忆时按它筛选,不会碰到其他租户。"""

    return f"t{int(tenant_id)}-"


def bank_id(*, tenant_id: int, channel_id: int, chat_type: str, group_external_id: str = "") -> str:
    """记忆库名,尽量可读:群聊用"租户前缀 + 群 ID"(如 t1-10000000001@chatroom);
    私聊同一个渠道共用一个库(库内按发言人标签区分)。群 ID 里不适合做库名的字符换成下划线。"""

    if chat_type == "group" and group_external_id:
        return f"{bank_prefix(tenant_id)}{re.sub(r'[^A-Za-z0-9@._-]', '_', str(group_external_id).strip())[:80]}"
    return f"{bank_prefix(tenant_id)}ch{int(channel_id)}-direct"


_ID_PATTERN = re.compile(r"wxid_[0-9A-Za-z]+")


def speaker_label(sender_id: str) -> str:
    """发言人在记忆里的标识:就是我们系统里这位用户的 ID(成员表的 member_external_id / 消息的 sender_id)。

    不假设 ID 的形式:wxid_xxx、自定义微信号、企业微信的 R:xxx 都原样保留(它是平台分配的,不是用户随便填的文字),
    所以事后可以拿它到成员表里对账。只去掉空白、控制字符和书名号/方括号(它们会破坏"ID: 内容"这种行格式)。
    记忆里不出现昵称——昵称可能是玩笑、外号或带误导性的词,换昵称也会让记忆对不上人;
    聊天时再把 ID 换成对方当前的昵称(见 render_labels)。
    """

    return re.sub(r"[\s\x00-\x1f\x7f「」\[\]]", "", str(sender_id or ""))[:64]


def safe_name(value: object) -> str:
    """把昵称整理成可以安全放进提示词的短文本:去掉控制字符、冒号和书名号,防止伪造"某某: "这样的发言行。"""

    text = re.sub(r"[\x00-\x1f\x7f:：「」\[\]]", " ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()[:20]


def render_labels(text: str, own_id: str, names: dict[str, str]) -> str:
    """把召回记忆里的用户 ID 换成聊天里能用的称呼:对方自己 -> "对方";已知成员 -> 「当前昵称」;
    其他 wxid_ 开头的未知 ID -> "另一位群友"(非 wxid_ 形式的未知 ID 没法凭形状识别,所以已知成员要尽量全,见 collect_speaker_names)。"""

    def form_of_address(member_id: str) -> str:
        if member_id == own_id:
            return "对方"
        name = names.get(member_id)
        return f"「{name}」" if name else "另一位群友"

    # 先换已知的 ID(自定义微信号不一定以 wxid_ 开头),长的优先,避免一个 ID 是另一个的前缀。
    known = sorted({own_id, *names} - {""}, key=len, reverse=True)
    for member_id in known:
        text = re.sub(rf"(?<![0-9A-Za-z_]){re.escape(member_id)}(?![0-9A-Za-z_])", form_of_address(member_id), text)
    return _ID_PATTERN.sub(lambda match: form_of_address(match.group(0)), text)


# 记忆库级抽取规则:库创建/更新时写入,对该库之后的每次写入都生效。
BANK_MISSION = (
    "这是微信群聊的高价值长期记忆。成员用平台里的用户 ID 表示(如 wxid_xxxx、自定义微信号或企业微信 ID),它只是稳定标识,"
    "没有任何含义,不要解释、拆分或推断它;记录事实时直接用这个 ID 原样指代那位成员。"
    "严格只记录具有长期价值的稳定信息：成员明确表达的长期偏好、职业/技能/常驻地、重要计划与承诺、已达成的业务/群务决定、以及群里反复讨论的核心话题与结论。"
    "严禁记录：一次性随口应付（如“下周一再看”“改天再弄”“等有空再说”）、日常琐碎闲聊、情绪感叹、玩笑调侃、重复复读、转发广告或链接摘要，也不要把同一件事拆成多条重复表达。"
    "昵称、外号、网名、群名、被 @ 的名字都只是称呼,可能是玩笑或带误导性,不是事实:"
    "不要因为这些名字里出现的词(地名、职业、品牌、性别、年龄等)就推断任何人的信息,也不要把它们当作人物或实体。"
    "严禁记录密码、证件号、手机号、银行卡等隐私敏感信息。"
)
BATCH_CONTEXT = (
    "微信群聊天记录,多人对话,每行是“成员ID: 内容”。只提炼真正有长期价值的稳定信息、长期偏好、重要计划与结论;"
    "过滤掉寒暄、随口应付、琐碎玩笑和重复内容;不要把某人说的话记到别人身上;文中出现的昵称、@ 的名字只是称呼,不是事实。"
)


def _item_context(chat_type: str, label: str) -> str:
    scene = "微信群聊天" if chat_type == "group" else "微信私聊"
    return f"{scene}。说话人是{label}(用户),对方是群里的 AI 助手。只记关于{label}本人的稳定信息和计划;文中出现的昵称只是称呼,不是事实。"


_ensured: set[str] = set()


def ensure_bank(bank: str, name: str) -> None:
    """创建/更新记忆库的可读显示名和抽取规则(接口是幂等的"更新",不会丢事实);每个进程每个库只做一次。

    规则文本改动后,重启应用即可对已有的库生效。失败不影响写入(库会在首次写入时自动创建)。
    """

    key = f"{bank}\0{name}"
    if key in _ensured or not is_configured():
        return
    try:
        _request("PUT", f"{API_PREFIX}/{quote(bank, safe='')}", {"name": _clean(name, 100) or bank, "retain_mission": BANK_MISSION}, timeout=RETAIN_TIMEOUT_SECONDS)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.warning("memory bank setup failed", extra={"bank": bank, "error": str(exc)[:120]})
        return
    _ensured.add(key)


def user_tag(sender_id: str) -> str:
    return "user:" + re.sub(r"\s+", "", str(sender_id or ""))[:100]


def _clean(value: object, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _circuit_open() -> bool:
    return time.monotonic() < _down_until


def _trip() -> None:
    global _down_until
    with _lock:
        _down_until = time.monotonic() + CIRCUIT_OPEN_SECONDS


def _request(method: str, path: str, body: dict[str, Any] | None, *, timeout: int) -> Any:
    """向记忆服务发一个 JSON 请求;失败抛 OSError/ValueError,由调用方决定怎么降级。"""

    url = _base_url() + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise ValueError(f"记忆服务返回 {exc.code}") from exc
    return json.loads(raw) if raw else None


def recall(bank: str, query: str, sender_id: str) -> tuple[str, ...]:
    """按当前话题召回相关记忆(该发言人的 + 群共同背景),失败或没配置返回空。"""

    if not is_configured() or _circuit_open() or not _clean(query, 10):
        return ()
    body = {
        # 查询超过 500 token 会被拒绝,截短即可,话题已经足够。
        "query": _clean(query, 300),
        "budget": "low",
        "max_tokens": RECALL_MAX_TOKENS,
        "tags": [user_tag(sender_id)],
        # any:带这个人标签的,加上没有标签的(群共同背景)。
        "tags_match": "any",
    }
    try:
        result = _request("POST", f"{API_PREFIX}/{quote(bank, safe='')}/memories/recall", body, timeout=RECALL_TIMEOUT_SECONDS)
    except ValueError as exc:
        # 库还不存在(第一次聊天前)是正常情况,不算故障。
        if "404" not in str(exc):
            logger.warning("memory recall failed", extra={"bank": bank, "error": str(exc)})
        return ()
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("memory service unavailable on recall", extra={"bank": bank, "error": str(exc)[:120]})
        _trip()
        return ()
    items: list[str] = []
    for entry in (result or {}).get("results") or []:
        text = _clean(entry.get("text") if isinstance(entry, dict) else "", MEMORY_ITEM_CHARS)
        if text and text not in items:
            items.append(text)
        if len(items) >= RECALL_MAX_ITEMS:
            break
    return tuple(items)


def is_noise_text(text: str) -> bool:
    """识别无长期价值的噪声发言：过短、纯链接、口令广告、重复灌水或一次性寒暄。"""

    cleaned = _clean(text, 10_000)
    if not cleaned:
        return True
    if _SPAM_TOKEN_PATTERN.search(cleaned):
        return True
    stripped = _EMOJI_BRACKET_PATTERN.sub("", _URL_PATTERN.sub("", cleaned)).strip()
    if len(stripped) < MIN_REMEMBER_CHARS:
        return True
    if _NOISE_PHRASE_PATTERN.match(stripped):
        return True
    core = _PUNCT_SPACE_PATTERN.sub("", stripped)
    if len(core) < MIN_REMEMBER_CHARS - 2 or len(set(core)) < MIN_UNIQUE_CHARS:
        return True
    return False


def should_remember(text: str) -> bool:
    return not is_noise_text(text)


def retain(bank: str, *, label: str, sender_id: str, text: str, chat_type: str, bank_name: str = "", when: datetime | None = None) -> bool:
    """把一条用户发言异步写入记忆;返回是否已成功提交(失败只记日志,不影响聊天)。

    内容里用发言人的用户 ID(不用昵称),并在 context 里说明场景,这样记忆服务会把"我在北京"记成关于这个人的事实,
    而不是机器人自己的经历。时间戳让"下个月""昨天"这类说法能换算成具体日期。
    """

    if not is_configured() or _circuit_open() or not should_remember(text):
        return False
    ensure_bank(bank, bank_name)
    body = {
        "items": [
            {
                "content": f"{label}: {_clean(text, 1500)}",
                "context": _item_context(chat_type, label),
                "timestamp": (when or now_shanghai()).isoformat(),
                "tags": [user_tag(sender_id)],
            }
        ],
        "async": True,
    }
    try:
        _request("POST", f"{API_PREFIX}/{quote(bank, safe='')}/memories", body, timeout=RETAIN_TIMEOUT_SECONDS)
    except ValueError as exc:
        logger.warning("memory retain rejected", extra={"bank": bank, "error": str(exc)})
        return False
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("memory service unavailable on retain", extra={"bank": bank, "error": str(exc)[:120]})
        _trip()
        return False
    return True


def retain_batch(bank: str, *, content: str, when: datetime | None = None, bank_name: str = "") -> bool:
    """把一段多人群聊记录异步写入记忆(不打个人标签:这是群里的共同背景,召回时任何人提问都能用到)。

    每行是"成员ID: 内容",由记忆服务分别抽取各人的信息;失败只返回 False,由调用方决定是否重试。
    """

    if not is_configured() or _circuit_open() or not _clean(content, 10):
        return False
    ensure_bank(bank, bank_name)
    body = {
        "items": [{"content": content, "context": BATCH_CONTEXT, "timestamp": (when or now_shanghai()).isoformat()}],
        "async": True,
    }
    try:
        _request("POST", f"{API_PREFIX}/{quote(bank, safe='')}/memories", body, timeout=RETAIN_TIMEOUT_SECONDS)
    except ValueError as exc:
        logger.warning("memory batch retain rejected", extra={"bank": bank, "error": str(exc)})
        return False
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("memory service unavailable on batch retain", extra={"bank": bank, "error": str(exc)[:120]})
        _trip()
        return False
    return True


def list_banks(tenant_id: int) -> list[str] | None:
    """本租户的记忆库名;没配置或服务不可用返回 None。记忆服务的列表是分页的,这里翻完所有页。"""

    if not is_configured():
        return None
    prefix = bank_prefix(tenant_id)
    names: list[str] = []
    offset = 0
    while True:
        try:
            result = _request("GET", f"{API_PREFIX}?limit={PAGE_SIZE}&offset={offset}", None, timeout=ADMIN_TIMEOUT_SECONDS)
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        banks = (result or {}).get("banks") or []
        for entry in banks:
            name = entry.get("bank_id") if isinstance(entry, dict) else None
            if isinstance(name, str) and name.startswith(prefix):
                names.append(name)
        if len(banks) < PAGE_SIZE:
            return names
        offset += PAGE_SIZE


def list_bank_summaries(tenant_id: int) -> list[dict[str, Any]] | None:
    """列出本租户的全部记忆库摘要（含名称与事实数），供记忆管理与每日去噪使用。"""

    if not is_configured():
        return None
    prefix = bank_prefix(tenant_id)
    items: list[dict[str, Any]] = []
    offset = 0
    while True:
        try:
            result = _request("GET", f"{API_PREFIX}?limit={PAGE_SIZE}&offset={offset}", None, timeout=ADMIN_TIMEOUT_SECONDS)
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        banks = (result or {}).get("banks") or []
        for entry in banks:
            if not isinstance(entry, dict):
                continue
            bid = entry.get("bank_id")
            if isinstance(bid, str) and bid.startswith(prefix):
                items.append(
                    {
                        "bank_id": bid,
                        "name": str(entry.get("name") or bid).strip(),
                        "fact_count": int(entry.get("fact_count") or 0),
                        "updated_at": str(entry.get("updated_at") or ""),
                        "last_write_at": str(entry.get("last_write_at") or ""),
                    }
                )
        if len(banks) < PAGE_SIZE:
            return items
        offset += PAGE_SIZE


def list_bank_memories(bank: str, *, limit: int = 200, offset: int = 0) -> dict[str, Any] | None:
    """分页读取指定记忆库的记忆条目列表。"""

    if not is_configured() or not bank:
        return None
    try:
        result = _request(
            "GET",
            f"{API_PREFIX}/{quote(bank, safe='')}/memories/list?limit={max(1, min(int(limit), 500))}&offset={max(0, int(offset))}",
            None,
            timeout=ADMIN_TIMEOUT_SECONDS,
        )
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return result if isinstance(result, dict) else None


def get_bank_stats(bank: str) -> dict[str, Any] | None:
    """读取记忆库统计（各类型节点数、边数、最近巩固时间）。"""

    if not is_configured() or not bank:
        return None
    try:
        result = _request("GET", f"{API_PREFIX}/{quote(bank, safe='')}/stats", None, timeout=ADMIN_TIMEOUT_SECONDS)
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return result if isinstance(result, dict) else None


def delete_memory_unit_status(bank: str, unit_id: str) -> str:
    """删除单条记忆节点并区分结果：deleted / not_found / error。"""

    if not is_configured() or not bank or not unit_id:
        return "error"
    try:
        _request("DELETE", f"{API_PREFIX}/{quote(bank, safe='')}/memories/{quote(unit_id, safe='')}", None, timeout=ADMIN_TIMEOUT_SECONDS)
        return "deleted"
    except ValueError as exc:
        if "404" in str(exc):
            return "not_found"
        logger.warning("memory unit delete failed", extra={"bank": bank, "unit_id": unit_id, "error": str(exc)[:120]})
        return "error"
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("memory unit delete failed", extra={"bank": bank, "unit_id": unit_id, "error": str(exc)[:120]})
        return "error"


def delete_memory_unit(bank: str, unit_id: str) -> bool:
    """删除单条低价值或错误记忆节点。"""

    return delete_memory_unit_status(bank, unit_id) == "deleted"


def retain_curated(bank: str, *, items: list[dict[str, Any]], bank_name: str = "") -> bool:
    """将每日萃取晋升的高价值精华记忆写入记忆库，带 dream:curated 标签。"""

    if not is_configured() or _circuit_open() or not items:
        return False
    ensure_bank(bank, bank_name)
    body = {"items": items, "async": True}
    try:
        _request("POST", f"{API_PREFIX}/{quote(bank, safe='')}/memories", body, timeout=ADMIN_TIMEOUT_SECONDS)
        return True
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.warning("curated memory retain failed", extra={"bank": bank, "error": str(exc)[:120]})
        return False


def clear_tenant_memories(tenant_id: int) -> int | None:
    """删除本租户的全部记忆库,返回删除个数;没配置或服务不可用返回 None。"""

    names = list_banks(tenant_id)
    if names is None:
        return None
    removed = 0
    for name in names:
        try:
            _request("DELETE", f"{API_PREFIX}/{quote(name, safe='')}", None, timeout=ADMIN_TIMEOUT_SECONDS)
            removed += 1
        except (OSError, ValueError, json.JSONDecodeError):
            logger.warning("memory bank delete failed", extra={"bank": name})
    return removed


def with_recalled_memories(chat):
    """给聊天上下文补上召回的记忆(会访问网络,必须在不持有数据库会话时调用)。

    记忆里是发言人的用户 ID,这里换成聊天能用的称呼:对方自己 -> "对方",已知成员 -> 「当前昵称」(仅用于称呼)。
    """

    if not getattr(chat, "memory_enabled", False) or not chat.bank_id:
        return chat
    names = dict(chat.speaker_names)
    memories = tuple(render_labels(item, chat.own_label, names) for item in recall(chat.bank_id, chat.text, chat.sender_id))
    return replace(chat, memories=memories)
