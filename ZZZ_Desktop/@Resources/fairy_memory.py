"""Lightweight local persistent memory for ZZZ Desktop's Fairy AI assistant."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any

MEMORY_VERSION = 1
MAX_PROFILE_ENTRIES = 20
MAX_FACTS = 30
MAX_HISTORY_ENTRIES = 12
MAX_KEY_LEN = 32
MAX_VALUE_LEN = 120
MAX_HISTORY_TEXT_LEN = 240

_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_CMD_WITH_ARG_RE = re.compile(r"^([^:：]+?)\s*[:：]\s*(.+)$")

_MEMORY_SET_ALIASES = frozenset({"mem", "remember", "memory", "记住", "记忆"})
_MEMORY_FORGET_ALIASES = frozenset({"forget", "忘记", "遗忘", "删除记忆"})
_MEMORY_CLEAR_ALIASES = frozenset({"clear_mem", "clear_memory", "clearmem", "清空记忆", "重置记忆"})

_KEY_ALIASES: dict[str, str] = {
    "location": "location",
    "city": "location",
    "loc": "location",
    "城市": "location",
    "位置": "location",
    "地址": "location",
    "所在地": "location",
    "居住地": "location",
    "nickname": "nickname",
    "name": "nickname",
    "昵称": "nickname",
    "名字": "nickname",
    "称呼": "nickname",
    "timezone": "timezone",
    "tz": "timezone",
    "时区": "timezone",
    "language": "language",
    "lang": "language",
    "语言": "language",
}

_FACT_KEYS = frozenset({"fact", "note", "memo", "偏好", "事实", "备注"})
_BLOCKED_SECRET_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "gemini_api_key",
        "token",
        "github_token",
        "password",
        "passwd",
        "secret",
        "密码",
        "密钥",
        "令牌",
    }
)


def is_memory_enabled(explicit: bool | None = None) -> bool:
    """Return whether persistent local memory is enabled."""
    if explicit is not None:
        return bool(explicit)
    mode = os.environ.get("FAIRY_MEMORY", "on").strip().lower()
    return mode not in {"0", "false", "off", "no", "none", "disabled"}


def resolve_memory_path(explicit: Path | None = None) -> Path:
    """Resolve persistent memory JSON path outside the Git repository."""
    if explicit is not None:
        return Path(explicit)
    override = os.environ.get("FAIRY_MEMORY_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return base / "ZZZ_Desktop" / "fairy_memory.json"
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
    return base / "zzz_desktop" / "fairy_memory.json"


def _empty_memory() -> dict[str, Any]:
    return {"version": MEMORY_VERSION, "profile": {}, "facts": [], "history": []}


def _clean_text(text: str, max_len: int) -> str:
    cleaned = _CTRL_CHARS_RE.sub(" ", str(text or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip()
    return cleaned


def normalize_profile_key(raw_key: str) -> str:
    cleaned = _clean_text(raw_key, MAX_KEY_LEN).lower().strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return _KEY_ALIASES.get(cleaned, cleaned)


def load_memory(path: Path | None = None) -> dict[str, Any]:
    """Load and normalize Fairy's local memory JSON, returning empty structure on failure."""
    target = resolve_memory_path(path)
    if not target.is_file():
        return _empty_memory()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return _empty_memory()
    if not isinstance(raw, dict):
        return _empty_memory()

    profile: dict[str, str] = {}
    raw_profile = raw.get("profile")
    if isinstance(raw_profile, dict):
        for k, v in raw_profile.items():
            key = normalize_profile_key(str(k))
            val = _clean_text(str(v), MAX_VALUE_LEN)
            if key and val and key not in _BLOCKED_SECRET_KEYS:
                profile[key] = val

    facts: list[str] = []
    raw_facts = raw.get("facts")
    if isinstance(raw_facts, list):
        for item in raw_facts:
            text = _clean_text(str(item), MAX_VALUE_LEN)
            if text and text not in facts:
                facts.append(text)
    facts = facts[-MAX_FACTS:]

    history: list[dict[str, Any]] = []
    raw_history = raw.get("history")
    if isinstance(raw_history, list):
        for entry in raw_history:
            if not isinstance(entry, dict):
                continue
            role = str(entry.get("role") or "").strip().lower()
            if role not in ("user", "fairy"):
                continue
            text = _clean_text(str(entry.get("text") or ""), MAX_HISTORY_TEXT_LEN)
            if not text:
                continue
            ts = entry.get("ts")
            ts_val = int(ts) if isinstance(ts, (int, float)) else 0
            history.append({"role": role, "text": text, "ts": ts_val})
    history = history[-MAX_HISTORY_ENTRIES:]

    return {
        "version": MEMORY_VERSION,
        "profile": dict(list(profile.items())[-MAX_PROFILE_ENTRIES:]),
        "facts": facts,
        "history": history,
    }


def save_memory(data: dict[str, Any], path: Path | None = None) -> bool:
    """Atomically write Fairy's memory JSON to disk."""
    target = resolve_memory_path(path)
    tmp_path: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
            tmp_path = Path(fh.name)
        os.replace(tmp_path, target)
        tmp_path = None
        return True
    except OSError:
        return False
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def parse_memory_command(raw_cmd: str) -> tuple[str, str] | None:
    """Parse MEM / FORGET / CLEAR_MEM [CMD:...] payload, or return None if unrelated."""
    cleaned = raw_cmd.strip()
    if not cleaned:
        return None
    normalized_full = re.sub(r"\s+", " ", cleaned.lower())
    if normalized_full in _MEMORY_CLEAR_ALIASES:
        return ("CLEAR_MEM", "")
    match = _CMD_WITH_ARG_RE.match(cleaned)
    if not match:
        return None
    head = re.sub(r"\s+", " ", match.group(1).strip().lower())
    arg = match.group(2).strip()
    if not arg:
        return None
    if head in _MEMORY_SET_ALIASES:
        return ("MEM", arg)
    if head in _MEMORY_FORGET_ALIASES:
        return ("FORGET", arg)
    return None


def remember_entry(
    key: str | None,
    value: str,
    path: Path | None = None,
) -> tuple[bool, str]:
    """Store or update a structured profile entry or freeform fact."""
    cleaned_val = _clean_text(value, MAX_VALUE_LEN)
    if not cleaned_val:
        return False, "[WARN] 记忆内容为空，已忽略。"

    data = load_memory(path)
    if key is not None:
        norm_key = normalize_profile_key(key)
        if not norm_key:
            return False, "[WARN] 记忆键名无效，已忽略。"
        if norm_key in _BLOCKED_SECRET_KEYS or any(tok in norm_key for tok in ("api_key", "password", "secret")):
            return False, "[DENIED] 出于安全考虑，Fairy 不保存密钥或密码。"
        if norm_key not in _FACT_KEYS:
            profile = data["profile"]
            profile.pop(norm_key, None)
            profile[norm_key] = cleaned_val
            if len(profile) > MAX_PROFILE_ENTRIES:
                data["profile"] = dict(list(profile.items())[-MAX_PROFILE_ENTRIES:])
            if not save_memory(data, path):
                return False, "[WARN] 记忆保存失败。"
            return True, f"[MEM] 已记住 {norm_key}={cleaned_val}"

    facts: list[str] = data["facts"]
    if cleaned_val in facts:
        facts.remove(cleaned_val)
    facts.append(cleaned_val)
    data["facts"] = facts[-MAX_FACTS:]
    if not save_memory(data, path):
        return False, "[WARN] 记忆保存失败。"
    return True, f"[MEM] 已记住: {cleaned_val}"


def handle_memory_payload(payload: str, path: Path | None = None) -> tuple[bool, str]:
    """Parse 'key=value' (or freeform fact) from [CMD:MEM:...] and persist it."""
    if "=" in payload:
        raw_key, raw_val = payload.split("=", 1)
        return remember_entry(raw_key, raw_val, path=path)
    if "＝" in payload:
        raw_key, raw_val = payload.split("＝", 1)
        return remember_entry(raw_key, raw_val, path=path)
    return remember_entry(None, payload, path=path)


def forget_entry(target: str, path: Path | None = None) -> tuple[bool, str]:
    """Remove matching profile key and/or facts containing target."""
    needle = _clean_text(target, MAX_VALUE_LEN)
    if not needle:
        return False, "[WARN] 未指定要忘记的内容。"

    data = load_memory(path)
    norm_key = normalize_profile_key(needle)
    removed: list[str] = []

    profile: dict[str, str] = data["profile"]
    if norm_key in profile:
        removed.append(f"{norm_key}={profile.pop(norm_key)}")
    elif needle.lower() in profile:
        removed.append(f"{needle.lower()}={profile.pop(needle.lower())}")

    lower_needle = needle.lower()
    kept_facts: list[str] = []
    for fact in data["facts"]:
        if lower_needle in fact.lower():
            removed.append(fact)
        else:
            kept_facts.append(fact)
    data["facts"] = kept_facts

    if not removed:
        return False, f"[MEM] 未找到与「{needle}」相关的记忆。"
    if not save_memory(data, path):
        return False, "[WARN] 记忆更新失败。"
    return True, f"[MEM] 已忘记: {', '.join(removed[:3])}"


def clear_memory(path: Path | None = None) -> tuple[bool, str]:
    """Clear all stored profile entries, facts, and conversation history."""
    target = resolve_memory_path(path)
    if target.exists():
        try:
            target.unlink()
        except OSError:
            if not save_memory(_empty_memory(), target):
                return False, "[WARN] 清空记忆失败。"
    return True, "[MEM] 已清空全部记忆。"


def get_remembered_location(path: Path | None = None) -> str | None:
    """Return the user's remembered city/location if stored."""
    loc = load_memory(path)["profile"].get("location", "").strip()
    return loc or None


def record_turn(
    user_text: str,
    fairy_reply: str,
    path: Path | None = None,
) -> bool:
    """Append a completed user/Fairy exchange to rolling history."""
    clean_user = _clean_text(user_text, MAX_HISTORY_TEXT_LEN)
    # Strip trailing status tag lines like [MEM]/[EXEC]/[SYS] so history stays concise.
    reply_lines = [
        line.strip()
        for line in str(fairy_reply or "").splitlines()
        if line.strip() and not line.strip().startswith(("[MEM]", "[EXEC]", "[SYS]", "[DENIED]", "[UPDATE]"))
    ]
    clean_reply = _clean_text(" ".join(reply_lines), MAX_HISTORY_TEXT_LEN)
    if not clean_reply or clean_reply.startswith(("[警告]", "[WARN]")):
        return False

    data = load_memory(path)
    now_ts = int(time.time())
    history: list[dict[str, Any]] = data["history"]
    if clean_user:
        history.append({"role": "user", "text": clean_user, "ts": now_ts})
    history.append({"role": "fairy", "text": clean_reply, "ts": now_ts})
    data["history"] = history[-MAX_HISTORY_ENTRIES:]
    return save_memory(data, path)


def format_memory_prompt(path: Path | None = None) -> str:
    """Render stored profile, facts, and recent turns as a compact prompt block."""
    data = load_memory(path)
    profile: dict[str, str] = data["profile"]
    facts: list[str] = data["facts"]
    history: list[dict[str, Any]] = data["history"]

    sections: list[str] = []
    if profile:
        lines = [f"- {k}: {v}" for k, v in profile.items()]
        sections.append("用户档案：\n" + "\n".join(lines))
    if facts:
        lines = [f"- {fact}" for fact in facts]
        sections.append("其他已记住的事实：\n" + "\n".join(lines))
    if history:
        lines = [
            f"{'主人' if entry['role'] == 'user' else 'Fairy'}: {entry['text']}"
            for entry in history[-8:]
        ]
        sections.append("近期对话：\n" + "\n".join(lines))

    if not sections:
        return ""
    return "【本地记忆（跨对话持续保留）】\n" + "\n\n".join(sections)


def format_memory_summary(path: Path | None = None) -> str:
    """Return a human-readable summary of stored memory for CLI inspection."""
    target = resolve_memory_path(path)
    data = load_memory(target)
    lines = [f"Memory file: {target}"]
    if data["profile"]:
        lines.append("Profile:")
        for k, v in data["profile"].items():
            lines.append(f"  - {k}: {v}")
    else:
        lines.append("Profile: (empty)")
    if data["facts"]:
        lines.append("Facts:")
        for fact in data["facts"]:
            lines.append(f"  - {fact}")
    if data["history"]:
        lines.append(f"Recent history ({len(data['history'])} entries):")
        for entry in data["history"]:
            role = "User" if entry["role"] == "user" else "Fairy"
            lines.append(f"  - {role}: {entry['text']}")
    return "\n".join(lines)
