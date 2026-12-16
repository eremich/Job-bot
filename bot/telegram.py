"""Minimal Telegram Bot API client (no extra dependencies)."""
from __future__ import annotations

import html
import json
from pathlib import Path

import requests

from .common import DATA, Job, env

API = "https://api.telegram.org/bot{token}/{method}"


def _call(method: str, files=None, **data):
    url = API.format(token=env("TELEGRAM_BOT_TOKEN"), method=method)
    if files:
        r = requests.post(url, data=data, files=files, timeout=60)
    else:
        r = requests.post(url, json=data, timeout=30)
    body = r.json()
    if not body.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {body}")
    return body["result"]


_CHAT = None


def chat_id() -> str:
    """TELEGRAM_CHAT_ID if set, otherwise the chat of whoever last wrote to the bot."""
    global _CHAT
    if _CHAT:
        return _CHAT
    saved = DATA / "chat_id.txt"
    _CHAT = env("TELEGRAM_CHAT_ID", required=False) or (saved.read_text().strip() if saved.exists() else "")
    if not _CHAT:
        updates = _call("getUpdates", allowed_updates=[])
        for upd in reversed(updates):
            src = (
                upd.get("message")
                or upd.get("edited_message")
                or upd.get("my_chat_member")
                or (upd.get("callback_query") or {}).get("message")
            )
            if src and src.get("chat", {}).get("type") == "private":
                _CHAT = str(src["chat"]["id"])
                break
        if _CHAT:
            saved.parent.mkdir(exist_ok=True)
            saved.write_text(_CHAT)  # committed by the workflow, so it survives Telegram's 24h update window
            print(f"[telegram] chat id detected and saved: {_CHAT}")
    if not _CHAT:
        me = _call("getMe")
        hook = _call("getWebhookInfo")
        kinds = [k for u in updates for k in u if k != "update_id"]
        raise SystemExit(
            f"Bot @{me.get('username')} (id {me.get('id')}) sees no private chat. "
            f"updates={len(updates)} kinds={kinds[:10]} webhook='{hook.get('url', '')}' "
            f"pending={hook.get('pending_update_count')}"
        )
    return _CHAT


# ── Optional split: a Telegram group with Topics ─────────────────────────────
# If the bot is an admin in a group with Topics turned on, it creates two topics
# ("🎨 Дизайн", "🟧 План Б") and posts each track into its own topic.
# Otherwise everything keeps going to the private chat, as before.
TOPIC_NAMES = {"design": "🎨 Дизайн", "planb": "🟧 План Б"}
_ROUTES: dict | None = None


def _routes() -> dict:
    global _ROUTES
    if _ROUTES is not None:
        return _ROUTES
    saved = DATA / "topics.json"
    if saved.exists():
        _ROUTES = json.loads(saved.read_text())
        return _ROUTES
    _ROUTES = {}
    # 1) Best: topics right in the private chat with the bot (Bot API 9.4+, needs
    #    "Threaded mode" switched on once in @BotFather → Bot Settings). No group, no extra steps.
    try:
        me = _call("getMe")
        if me.get("has_topics_enabled"):
            pc = chat_id()
            routes = {"chat": pc}
            for track, name in TOPIC_NAMES.items():
                routes[track] = _call("createForumTopic", chat_id=pc, name=name)["message_thread_id"]
            saved.parent.mkdir(exist_ok=True)
            saved.write_text(json.dumps(routes))
            _ROUTES = routes
            print(f"::notice title=telegram-topics::created private-chat topics {routes}")
            _call("sendMessage", chat_id=pc, message_thread_id=routes["design"],
                  text="🎨 Сюда будут приходить дизайн-вакансии.")
            _call("sendMessage", chat_id=pc, message_thread_id=routes["planb"],
                  text="🟧 Сюда — «План Б»: Jobcenter, офис/право, склад, водитель.")
            return _ROUTES
    except Exception as exc:  # noqa: BLE001 — feature off or Telegram-side bug → try a group, then plain chat
        print(f"::warning title=telegram-topics::private topics failed: {exc}")
    # 2) A group with Topics where the bot is admin (found from the "bot was added" event — no message needed)
    try:
        updates = _call("getUpdates", allowed_updates=["message", "my_chat_member", "callback_query"])
    except Exception as exc:  # noqa: BLE001
        print(f"[telegram] getUpdates failed: {exc}")
        return _ROUTES
    group = None
    for upd in reversed(updates):
        src = upd.get("message") or upd.get("my_chat_member") or {}
        chat = src.get("chat") or {}
        if chat.get("type") == "supergroup" and chat.get("is_forum"):
            group = chat
            break
    if not group:
        return _ROUTES
    try:
        routes = {"chat": str(group["id"])}
        for track, name in TOPIC_NAMES.items():
            topic = _call("createForumTopic", chat_id=group["id"], name=name)
            routes[track] = topic["message_thread_id"]
        saved.parent.mkdir(exist_ok=True)
        saved.write_text(json.dumps(routes))
        _ROUTES = routes
        print(f"[telegram] split into topics in group {group.get('title')}: {routes}")
        _call("sendMessage", chat_id=group["id"], message_thread_id=routes["design"],
              text="🎨 Сюда будут приходить дизайн-вакансии.")
        _call("sendMessage", chat_id=group["id"], message_thread_id=routes["planb"],
              text="🟧 Сюда — «План Б»: Jobcenter, офис/право, склад, водитель.")
    except Exception as exc:  # noqa: BLE001 — not admin / no topic rights → keep private chat
        print(f"::warning title=telegram-topics::cannot create topics: {exc}")
        _ROUTES = {}
    return _ROUTES


def setup_topics() -> None:
    try:
        _routes()
    except Exception as exc:  # noqa: BLE001
        print(f"::warning title=telegram-topics::{exc}")


def _target(track: str) -> dict:
    r = _routes()
    if r.get("chat") and r.get(track):
        return {"chat_id": r["chat"], "message_thread_id": r[track]}
    return {"chat_id": chat_id()}


def send_text(text: str, chat: str | None = None, track: str | None = None, **extra):
    if track and not chat:
        return _call("sendMessage", text=text, parse_mode="HTML", disable_web_page_preview=True,
                     **_target(track), **extra)
    return _call(
        "sendMessage",
        chat_id=chat or chat_id(),
        text=text,
        parse_mode="HTML",
        disable_web_page_preview=True,
        **extra,
    )


def send_document(path: Path, caption: str = "", chat: str | None = None):
    with open(path, "rb") as fh:
        return _call(
            "sendDocument",
            files={"document": (path.name, fh, "application/pdf")},
            chat_id=chat or chat_id(),
            caption=caption,
            parse_mode="HTML",
        )


def esc(s: str) -> str:
    return html.escape(s or "", quote=False)


def score_badge(score: int | None) -> str:
    if score is None:
        return "⚪"
    return "🟢" if score >= 85 else "🟡" if score >= 70 else "🟠"


def _age(posted: str) -> str:
    """'🔥 сегодня' / 'вчера' / '3 дн. назад' from the many date formats boards use; '' if unknown."""
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime

    if not posted:
        return ""
    dt = None
    p = str(posted).strip()
    try:
        if p.isdigit():
            n = int(p)
            dt = datetime.fromtimestamp(n / 1000 if n > 10**11 else n, timezone.utc)
        else:
            try:
                dt = datetime.fromisoformat(p.replace("Z", "+00:00"))
            except ValueError:
                dt = parsedate_to_datetime(p)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001
        return ""
    days = (datetime.now(timezone.utc) - dt).total_seconds() / 86400
    if days < 0 or days > 120:
        return ""
    if days < 1:
        return "🔥 сегодня"
    if days < 2:
        return "вчера"
    return f"{int(days)} дн. назад"


def job_card(job: Job) -> str:
    lines = [
        ("🟧 <b>План Б</b>\n" if job.track == "planb" else "")
        + f"{score_badge(job.score)} <b>{esc(job.title)}</b>",
        f"🏢 {esc(job.company) or '—'}",
        f"📍 {esc(job.location) or '—'} · <i>{esc(job.source)}</i>"
        + (f" · {_age(job.posted)}" if _age(job.posted) else ""),
    ]
    if job.score is not None:
        lines.append(f"⭐ <b>{job.score}/100</b> — {esc(job.why)}")
    return "\n".join(lines)


def send_job(job: Job, chat: str | None = None):
    keyboard = {
        "inline_keyboard": [
            [
                {"text": "📄 CV + письмо", "callback_data": f"cv:{job.id}"},
                {"text": "🔗 Открыть", "url": job.url},
            ]
        ]
    }
    return send_text(job_card(job), chat=chat, track=None if chat else job.track, reply_markup=keyboard)
