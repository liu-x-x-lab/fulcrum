"""AI 记忆每日去噪萃取（三阶段架构）与记忆管理页本地化展示辅助。

三阶段每日整理：
1. 浅睡扫描（Light Sleep）：拉取记忆库节点，识别噪声与 Jaccard 高度重复碎片，归组候选。
2. REM 反射（REM Sleep）：统计跨日实体共现与主题分布。
3. 深睡晋升（Deep Sleep）：按六维加权模型评分，将高分聚类精炼写入 `dream:curated` 精华记忆，
   并清理低分噪声/重复碎片；生成可读中文整理日志（沿用 data/memory_dreams/tenant_*.json）。

注意：网络请求与数据库会话严格分离；先用 collect_tenant_memory_labels 在短会话内取完映射并关闭会话，
再在会话外调用 Hindsight 接口并使用 build_bank_cards / localize_memory_items 组装中文展示数据。
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.application import APP_ROOT
from app.core.logging import get_logger
from app.core.time import ensure_shanghai_datetime, now_shanghai
from app.models.entities import Channel, Chatroom, ChatroomMember, IpadFriend, WorkWechatContact
from app.services import ai_memory

logger = get_logger(__name__)

# 每日自动萃取触发时间（上海时间凌晨 3 点后，每个租户每天自动执行一次）
DREAM_RUN_HOUR = 3
# 相似度 >= 0.68 视为重复碎片
JACCARD_DUPLICATE_THRESHOLD = 0.68
# 六维得分 >= 62 晋升为每日萃取精华；< 28 且无多条佐证视为噪声碎片
PROMOTION_SCORE_THRESHOLD = 62.0
NOISE_SCORE_THRESHOLD = 28.0
MAX_PRUNE_PER_BANK = 30
MAX_PROMOTE_PER_BANK = 6
MAX_DIARY_ENTRIES = 14

# 全站中文化映射：杜绝前端残留英文类型名
FACT_TYPE_LABELS: dict[str, str] = {
    "curated": "每日萃取精华",
    "world": "事实记忆",
    "observation": "观察推论",
    "experience": "互动经历",
    "opinion": "观点偏好",
}

_DURABLE_SIGNAL_RE = re.compile(
    r"(?:喜欢|偏好|讨厌|习惯|住在|常驻|来自|职业|工作|负责|擅长|打算|计划|决定|约定|目标|规则|长期|每天|每周|经常|一直|使用|买了|部署|项目|团队|公司|老婆|老公|孩子|宠物|过敏|忌口)"
)
_EPHEMERAL_SIGNAL_RE = re.compile(
    r"(?:下周[一二三四五六日天]?再看|改天再说|等有时间|等有空|回头再|明天再看|刚看到|刚才|哈哈|呵呵|有点不想|随便|无所谓)"
)
_WXID_RE = re.compile(r"wxid_[0-9A-Za-z_]+")
_DIRECT_SUFFIX_RE = re.compile(r"^ch(\d+)-direct$")

_running_tenants: set[int] = set()
_run_lock = threading.Lock()


def _diary_path(tenant_id: int) -> Path:
    root = APP_ROOT / "data" / "memory_dreams"
    root.mkdir(parents=True, exist_ok=True)
    return root / f"tenant_{int(tenant_id)}.json"


def load_dream_diary(tenant_id: int) -> list[dict[str, Any]]:
    path = _diary_path(tenant_id)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def save_dream_diary_entry(tenant_id: int, entry: dict[str, Any]) -> list[dict[str, Any]]:
    entries = load_dream_diary(tenant_id)
    entries.insert(0, entry)
    entries = entries[:MAX_DIARY_ENTRIES]
    path = _diary_path(tenant_id)
    fd, tmp_name = tempfile.mkstemp(prefix=f".tenant_{int(tenant_id)}_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(entries, ensure_ascii=False, indent=2))
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return entries


def _bigrams(text: str) -> set[str]:
    compact = re.sub(r"[\s\W_]+", "", str(text or "").lower(), flags=re.UNICODE)
    if len(compact) <= 2:
        return {compact} if compact else set()
    return {compact[i : i + 2] for i in range(len(compact) - 1)}


def jaccard_similarity(a: str, b: str) -> float:
    sa, sb = _bigrams(a), _bigrams(b)
    if not sa or not sb:
        return 0.0
    union = len(sa | sb)
    return len(sa & sb) / union if union else 0.0


def _parse_entities(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        return [part.strip() for part in raw.split(",") if part.strip()]
    return []


def _parse_iso_dt(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return ensure_shanghai_datetime(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return None


def _strip_involving_suffix(text: str) -> str:
    """去掉 Hindsight 自动拼接的英文 `| Involving: ...` / `| When: ...` 尾巴，提升中文可读性。"""

    return re.sub(r"\s*\|\s*(?:Involving|When|Where|Context)\s*:.*$", "", str(text or ""), flags=re.IGNORECASE).strip()


def _normalize_group_key(external_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9@._-]", "_", str(external_id or "").strip())[:80]


def score_memory_candidate(
    item: dict[str, Any],
    *,
    entity_freq: Counter[str],
    cluster_size: int = 1,
    cluster_days: int = 1,
    edge_degree: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """六维加权评分模型（满分 100）。"""

    now_dt = ensure_shanghai_datetime(now or now_shanghai())
    raw_text = _strip_involving_suffix(str(item.get("text") or ""))
    entities = _parse_entities(item.get("entities"))
    proof_count = max(1, int(item.get("proof_count") or 1))
    tags = item.get("tags") if isinstance(item.get("tags"), list) else []
    is_curated = any(str(t).startswith("dream:curated") for t in tags)

    # 1. 相关性 / 信息密度（30%）
    if ai_memory.is_noise_text(raw_text):
        rel = 0.1
    else:
        rel = 0.45
        if len(raw_text) >= 18:
            rel += 0.15
        if _DURABLE_SIGNAL_RE.search(raw_text):
            rel += 0.35
        if _EPHEMERAL_SIGNAL_RE.search(raw_text):
            rel -= 0.35
        if is_curated:
            rel = max(rel, 0.92)
    rel = max(0.0, min(1.0, rel))

    # 2. 频次信号（24%）
    max_ent_freq = max((entity_freq.get(e, 1) for e in entities), default=1)
    freq = min(1.0, math.log1p(proof_count + cluster_size - 1 + min(max_ent_freq, 12) * 0.25) / math.log1p(8))

    # 3. 上下文多样性（15%）
    source_ids = item.get("source_memory_ids") if isinstance(item.get("source_memory_ids"), list) else []
    diversity = min(1.0, (len(set(entities)) * 0.3 + len(source_ids) * 0.25 + min(edge_degree, 6) * 0.12))

    # 4. 时效新鲜度（15%，14 天半衰期）
    dt = _parse_iso_dt(item.get("date") or item.get("mentioned_at") or item.get("updated_at"))
    age_days = max(0.0, (now_dt - dt).total_seconds() / 86400.0) if dt else 7.0
    recency = 0.5 ** (age_days / 14.0)

    # 5. 跨日巩固度（10%）
    consolidation = min(1.0, (cluster_days - 1) * 0.4 + (0.35 if item.get("consolidated_at") else 0.0) + (0.5 if is_curated else 0.0))

    # 6. 实体丰富度（6%）
    richness = min(1.0, len(entities) / 3.0)

    total = round((rel * 30.0 + freq * 24.0 + diversity * 15.0 + recency * 15.0 + consolidation * 10.0 + richness * 6.0), 1)
    return {
        "score": total,
        "signals": {
            "relevance": round(rel * 100),
            "frequency": round(freq * 100),
            "diversity": round(diversity * 100),
            "recency": round(recency * 100),
            "consolidation": round(consolidation * 100),
            "richness": round(richness * 100),
        },
        "is_curated": is_curated,
    }


def collect_tenant_memory_labels(db: Session, tenant_id: int) -> dict[str, dict[str, str]]:
    """短会话内一次性读取当前租户的发言人昵称、群名与账号名映射，供关闭会话后本地化翻译。"""

    speaker_names: dict[str, str] = {}
    group_names: dict[str, str] = {}
    channel_names: dict[str, str] = {}

    channels = db.execute(
        select(Channel.id, Channel.name).where(Channel.tenant_id == tenant_id, Channel.deleted_at.is_(None))
    ).all()
    channel_ids: list[int] = []
    for cid, cname in channels:
        channel_ids.append(int(cid))
        label = str(cname or "").strip()
        if label:
            channel_names[str(int(cid))] = label

    if not channel_ids:
        return {"speaker_names": speaker_names, "group_names": group_names, "channel_names": channel_names}

    for ext, remark, name in db.execute(
        select(Chatroom.external_id, Chatroom.remark, Chatroom.name).where(
            Chatroom.tenant_id == tenant_id,
            Chatroom.channel_id.in_(channel_ids),
        )
    ).all():
        label = str(remark or name or "").strip()
        if ext and label and label != ext and not _WXID_RE.search(label):
            raw_ext = str(ext).strip()
            group_names[raw_ext] = label
            group_names[_normalize_group_key(raw_ext)] = label

    for ext, disp, nick in db.execute(
        select(WorkWechatContact.contact_external_id, WorkWechatContact.display_name, WorkWechatContact.name).where(
            WorkWechatContact.channel_id.in_(channel_ids),
            WorkWechatContact.deleted_at.is_(None),
        )
    ).all():
        label = str(disp or nick or "").strip()
        if ext and label and label != ext:
            speaker_names[str(ext)] = label

    for ext, remark, disp, nick in db.execute(
        select(IpadFriend.contact_external_id, IpadFriend.remark, IpadFriend.display_name, IpadFriend.name).where(
            IpadFriend.channel_id.in_(channel_ids)
        )
    ).all():
        label = str(remark or disp or nick or "").strip()
        if ext and label and label != ext:
            speaker_names.setdefault(str(ext), label)

    for ext, disp, nick in db.execute(
        select(ChatroomMember.member_external_id, ChatroomMember.display_name, ChatroomMember.nickname).where(
            ChatroomMember.channel_id.in_(channel_ids),
            ChatroomMember.status != "left",
        )
    ).all():
        label = str(disp or nick or "").strip()
        if ext and label and label != ext:
            speaker_names.setdefault(str(ext), label)

    return {"speaker_names": speaker_names, "group_names": group_names, "channel_names": channel_names}


def _scrub_wxids(text: str, speaker_names: dict[str, str], *, fallback: str = "另一位群友", bracket: bool = True) -> str:
    cleaned = str(text or "")
    if not cleaned:
        return ""
    if speaker_names:
        for member_id in sorted(speaker_names, key=len, reverse=True):
            if member_id and member_id in cleaned:
                replacement = f"「{speaker_names[member_id]}」" if bracket else speaker_names[member_id]
                cleaned = re.sub(
                    rf"(?<![0-9A-Za-z_]){re.escape(member_id)}(?![0-9A-Za-z_])",
                    replacement,
                    cleaned,
                )
    return _WXID_RE.sub(fallback, cleaned)


def build_bank_cards(
    banks: list[dict[str, Any]],
    *,
    tenant_id: int,
    labels: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """把 Hindsight 记忆库摘要翻译为面向运营人员的中文库卡片列表，按最近更新/条目数排序。"""

    prefix = ai_memory.bank_prefix(tenant_id)
    label_map = labels or {}
    group_names = label_map.get("group_names") or {}
    channel_names = label_map.get("channel_names") or {}
    speaker_names = label_map.get("speaker_names") or {}

    cards: list[tuple[float, int, dict[str, Any]]] = []
    for entry in banks or []:
        bid = str(entry.get("bank_id") or "").strip()
        if not bid or not bid.startswith(prefix):
            continue
        suffix = bid[len(prefix) :]
        raw_name = str(entry.get("name") or "").strip()
        direct_match = _DIRECT_SUFFIX_RE.match(suffix)
        if direct_match:
            kind = "dm"
            kind_label = "私聊"
            ch_id = direct_match.group(1)
            ch_name = str(channel_names.get(ch_id) or "").strip()
            if ch_name:
                display_name = f"{ch_name} · 私聊"
            elif raw_name and raw_name != bid and not _WXID_RE.search(raw_name):
                display_name = raw_name
            else:
                display_name = "私聊记忆"
        else:
            kind = "group"
            kind_label = "群聊"
            mapped = str(group_names.get(suffix) or "").strip()
            if mapped:
                display_name = mapped
            elif raw_name and raw_name != bid and "@chatroom" not in raw_name:
                display_name = _scrub_wxids(raw_name, speaker_names, fallback="群聊", bracket=False).strip() or "未命名群聊"
            else:
                display_name = "未命名群聊"

        updated_raw = str(entry.get("last_write_at") or entry.get("updated_at") or "").strip()
        dt = _parse_iso_dt(updated_raw)
        updated_label = dt.strftime("%Y-%m-%d %H:%M") if dt else "暂无记录"
        updated_ts = dt.timestamp() if dt else 0.0
        fact_count = max(0, int(entry.get("fact_count") or 0))
        cards.append(
            (
                updated_ts,
                fact_count,
                {
                    "bank_id": bid,
                    "kind": kind,
                    "kind_label": kind_label,
                    "display_name": display_name,
                    "fact_count": fact_count,
                    "updated_at": updated_raw,
                    "updated_label": updated_label,
                },
            )
        )

    cards.sort(key=lambda item: (item[0], item[1], item[2]["display_name"]), reverse=True)
    return [card for _ts, _cnt, card in cards]


def localize_memory_items(
    raw_items: list[dict[str, Any]],
    *,
    speaker_names: dict[str, str],
    query: str = "",
) -> list[dict[str, Any]]:
    """本地化记忆条目：剥离英文后缀、翻译 ID 杜绝 wxid_ 泄露、映射中文类型与上海时间并支持关键词过滤。"""

    needle = str(query or "").strip().lower()
    items: list[dict[str, Any]] = []
    for raw in raw_items or []:
        if not isinstance(raw, dict):
            continue
        uid = str(raw.get("id") or "").strip()
        raw_text = str(raw.get("text") or raw.get("content") or "").strip()
        cleaned = _strip_involving_suffix(raw_text)
        localized_text = _scrub_wxids(cleaned, speaker_names, fallback="另一位群友", bracket=True).strip()
        if not localized_text:
            continue

        tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
        is_curated = any(str(t).startswith("dream:curated") for t in tags) or "【每日萃取精华】" in raw_text
        fact_type = "curated" if is_curated else str(raw.get("fact_type") or "world").lower()
        if fact_type not in FACT_TYPE_LABELS:
            fact_type = "world"
        fact_type_label = FACT_TYPE_LABELS[fact_type]

        localized_entities: list[str] = []
        for ent in _parse_entities(raw.get("entities")):
            if ent in speaker_names:
                name = speaker_names[ent]
            elif _WXID_RE.search(ent):
                continue
            else:
                name = ent
            if name and name not in localized_entities:
                localized_entities.append(name)

        dt = _parse_iso_dt(raw.get("date") or raw.get("mentioned_at") or raw.get("updated_at"))
        time_label = dt.strftime("%Y-%m-%d %H:%M") if dt else ""
        date_label = time_label or "-"

        if needle:
            haystack = " ".join([localized_text, fact_type_label, *localized_entities]).lower()
            if needle not in haystack:
                continue

        items.append(
            {
                "id": uid,
                "text": localized_text,
                "fact_type": fact_type,
                "fact_type_label": fact_type_label,
                "is_curated": is_curated,
                "date_label": date_label,
                "time_label": time_label,
                "entities": localized_entities[:6],
            }
        )
    return items


def latest_dream_summary(tenant_id: int, bank_id: str = "") -> dict[str, Any] | None:
    """读取最近一次自动/手动记忆整理摘要；指定 bank_id 时仅返回实际命中该库的记录。"""

    diary = load_dream_diary(tenant_id)
    if not diary:
        return None

    matched_entry: dict[str, Any] | None = None
    matched_bank: dict[str, Any] | None = None
    for candidate in diary:
        if not isinstance(candidate, dict):
            continue
        if not bank_id:
            matched_entry = candidate
            break
        banks = candidate.get("banks")
        if not isinstance(banks, list):
            continue
        for bank_entry in banks:
            if isinstance(bank_entry, dict) and bank_entry.get("bank_id") == bank_id:
                matched_entry = candidate
                matched_bank = bank_entry
                break
        if matched_entry is not None:
            break

    if matched_entry is None:
        return None

    if matched_bank is not None:
        scanned = int(matched_bank.get("scanned") or 0)
        pruned = int(matched_bank.get("pruned") or 0)
        promoted = int(matched_bank.get("promoted") or 0)
    else:
        scanned = int(matched_entry.get("total_scanned") or 0)
        pruned = int(matched_entry.get("total_pruned") or 0)
        promoted = int(matched_entry.get("total_promoted") or 0)

    raw_trigger = str(matched_entry.get("trigger") or "")
    trigger_label = "自动" if ("定时" in raw_trigger or raw_trigger == "scheduled") else "手动"
    executed_at = str(matched_entry.get("executed_at") or matched_entry.get("date") or "").strip()
    display_time = executed_at[:16] if len(executed_at) >= 16 else executed_at
    prefix = f"{display_time}（{trigger_label}整理）· " if display_time else f"{trigger_label}整理 · "
    summary_text = f"{prefix}扫描 {scanned} 条 / 清理 {pruned} 条 / 提炼 {promoted} 条"
    return {
        "executed_at": executed_at,
        "trigger_label": trigger_label,
        "pruned": pruned,
        "promoted": promoted,
        "scanned": scanned,
        "summary_text": summary_text,
    }


def distill_bank(
    bank_id: str,
    bank_name: str,
    *,
    prune_noise: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """对单个记忆库执行三阶段每日萃取（浅睡去重 -> REM 聚类 -> 深睡打分晋升与清理）。"""

    now_dt = ensure_shanghai_datetime(now or now_shanghai())
    today = now_dt.date().isoformat()
    listing = ai_memory.list_bank_memories(bank_id, limit=250, offset=0)
    items = (listing or {}).get("items") or []
    if not items:
        return {
            "bank_id": bank_id,
            "bank_name": bank_name,
            "scanned": 0,
            "duplicates": 0,
            "noise": 0,
            "promoted": 0,
            "pruned": 0,
            "top_themes": [],
            "curated_samples": [],
        }

    # Phase 1: Light Sleep — 规范化、实体统计、Jaccard 重复聚类
    entity_freq: Counter[str] = Counter()
    for item in items:
        for ent in _parse_entities(item.get("entities")):
            entity_freq[ent] += 1

    clusters: list[list[dict[str, Any]]] = []
    for item in items:
        text = _strip_involving_suffix(str(item.get("text") or ""))
        placed = False
        for group in clusters:
            rep_text = _strip_involving_suffix(str(group[0].get("text") or ""))
            if jaccard_similarity(text, rep_text) >= JACCARD_DUPLICATE_THRESHOLD:
                group.append(item)
                placed = True
                break
        if not placed:
            clusters.append([item])

    # Phase 2 & 3: REM 反射 + Deep Sleep 六维评分
    duplicate_ids: list[str] = []
    noise_ids: list[str] = []
    promoted_candidates: list[tuple[float, dict[str, Any], list[str]]] = []
    theme_counter: Counter[str] = Counter()

    for group in clusters:
        days = {
            dt.date().isoformat()
            for member in group
            if (dt := _parse_iso_dt(member.get("date") or member.get("mentioned_at"))) is not None
        }
        scored_group = []
        for member in group:
            s = score_memory_candidate(
                member,
                entity_freq=entity_freq,
                cluster_size=len(group),
                cluster_days=max(1, len(days)),
                now=now_dt,
            )
            scored_group.append((s["score"], s["is_curated"], member))
        scored_group.sort(key=lambda pair: (pair[1], pair[0]), reverse=True)
        best_score, best_curated, best_item = scored_group[0]

        for _sc, is_cur, dup in scored_group[1:]:
            uid = str(dup.get("id") or "")
            if uid and not is_cur:
                duplicate_ids.append(uid)

        best_ents = _parse_entities(best_item.get("entities"))
        for ent in best_ents:
            if not _WXID_RE.match(ent):
                theme_counter[ent] += 1

        if best_score < NOISE_SCORE_THRESHOLD and not best_curated:
            uid = str(best_item.get("id") or "")
            if uid:
                noise_ids.append(uid)
        elif best_score >= PROMOTION_SCORE_THRESHOLD and not best_curated:
            promoted_candidates.append((best_score, best_item, best_ents))

    promoted_candidates.sort(key=lambda x: x[0], reverse=True)
    to_promote = promoted_candidates[:MAX_PROMOTE_PER_BANK]
    curated_items: list[dict[str, Any]] = []
    curated_samples: list[str] = []
    for score_val, item, ents in to_promote:
        clean_fact = _strip_involving_suffix(str(item.get("text") or ""))
        if not clean_fact:
            continue
        curated_samples.append(f"[{score_val:.0f}分] {clean_fact[:90]}")
        curated_items.append(
            {
                "content": f"【每日萃取精华】{clean_fact}",
                "context": f"由每日记忆整理在 {today} 综合评分 {score_val:.0f} 分晋升的长期高价值记忆，核心实体：{', '.join(ents[:5]) or '群共同背景'}。",
                "timestamp": now_dt.isoformat(),
                "tags": ["dream:curated", f"dream:{today}"],
            }
        )

    promoted_count = 0
    if curated_items and ai_memory.retain_curated(bank_id, items=curated_items, bank_name=bank_name):
        promoted_count = len(curated_items)

    pruned_count = 0
    if prune_noise:
        prune_targets = list(dict.fromkeys(duplicate_ids + noise_ids))[:MAX_PRUNE_PER_BANK]
        for uid in prune_targets:
            if ai_memory.delete_memory_unit(bank_id, uid):
                pruned_count += 1

    return {
        "bank_id": bank_id,
        "bank_name": bank_name,
        "scanned": len(items),
        "duplicates": len(duplicate_ids),
        "noise": len(noise_ids),
        "promoted": promoted_count,
        "pruned": pruned_count,
        "top_themes": [theme for theme, _ in theme_counter.most_common(6)],
        "curated_samples": curated_samples,
    }


def run_dream_for_tenant(
    tenant_id: int,
    *,
    bank_id: str = "",
    prune_noise: bool = True,
    trigger: str = "manual",
    now: datetime | None = None,
) -> dict[str, Any]:
    """为租户执行一次记忆去噪萃取并记录整理日志；同一租户并发触发直接返回 busy。"""

    tid = int(tenant_id)
    if bank_id and not str(bank_id).startswith(ai_memory.bank_prefix(tid)):
        return {"ok": False, "error": "无权访问该记忆库"}

    with _run_lock:
        if tid in _running_tenants:
            return {"ok": False, "busy": True, "error": "记忆整理正在进行中，请稍候片刻"}
        _running_tenants.add(tid)

    try:
        now_dt = ensure_shanghai_datetime(now or now_shanghai())
        today = now_dt.date().isoformat()
        banks = ai_memory.list_bank_summaries(tid)
        if banks is None:
            return {"ok": False, "error": "记忆服务未配置或暂时无法连接"}
        if bank_id:
            banks = [b for b in banks if b["bank_id"] == bank_id]
        results = []
        for bank in banks:
            if bank["fact_count"] <= 0 and not bank_id:
                continue
            results.append(distill_bank(bank["bank_id"], bank["name"], prune_noise=prune_noise, now=now_dt))

        entry = {
            "date": today,
            "executed_at": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "trigger": "定时梦境萃取" if trigger == "scheduled" else "手动立即萃取",
            "banks_processed": len(results),
            "total_scanned": sum(r["scanned"] for r in results),
            "total_duplicates": sum(r["duplicates"] for r in results),
            "total_noise": sum(r["noise"] for r in results),
            "total_promoted": sum(r["promoted"] for r in results),
            "total_pruned": sum(r["pruned"] for r in results),
            "banks": results,
        }
        save_dream_diary_entry(tid, entry)
        logger.info(
            "memory daily dream consolidation finished",
            extra={
                "tenant_id": tid,
                "trigger": trigger,
                "scanned": entry["total_scanned"],
                "promoted": entry["total_promoted"],
                "pruned": entry["total_pruned"],
            },
        )
        return {"ok": True, "entry": entry}
    finally:
        with _run_lock:
            _running_tenants.discard(tid)


def run_if_due_for_tenant(tenant_id: int, *, now: datetime | None = None) -> bool:
    """后台调度器调用：每天凌晨 3 点后自动为当前租户执行一次去噪萃取。"""

    if not ai_memory.is_configured():
        return False
    now_dt = ensure_shanghai_datetime(now or now_shanghai())
    if now_dt.hour < DREAM_RUN_HOUR:
        return False
    today = now_dt.date().isoformat()
    diary = load_dream_diary(tenant_id)
    if diary and diary[0].get("date") == today:
        return False
    result = run_dream_for_tenant(tenant_id, prune_noise=True, trigger="scheduled", now=now_dt)
    return bool(result.get("ok"))
