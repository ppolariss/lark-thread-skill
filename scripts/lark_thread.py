#!/usr/bin/env python3
"""Helper CLI for the lark-thread skill (Feishu P2P topic-thread bridge).

Zero third-party dependencies (Python 3.10+ stdlib + official `lark-cli`).

Subcommands:
  whoami   Resolve current authorized user's open_id and check bot/user readiness.
  status   Show persisted thread state for the current conversation/session.
  open     Send a P2P root message and immediately start its thread drawer.
  reply    Reply inside an existing P2P thread (supports media, auto .md attachment, OnIt->DONE).
  ack      Add an emoji reaction (default: OnIt) to a message.
  done     Transition pending acked message(s) from OnIt -> DONE.
  listen   Catch up missed thread messages + listen with burst debounce, auto-ack & media download.
  history  Fetch recent messages in a thread.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_PROCESSED_IDS = 200
DEFAULT_MAX_CHARS = 3500
SUMMARY_PREFIX_CHARS = 1500
DEFAULT_DEBOUNCE_SEC = 2.0
DEFAULT_MAX_DEBOUNCE_WAIT_SEC = 8.0

FILE_TYPE_MAP = {
    ".opus": "opus",
    ".ogg": "opus",
    ".mp4": "mp4",
    ".pdf": "pdf",
    ".doc": "doc",
    ".docx": "doc",
    ".xls": "xls",
    ".xlsx": "xls",
    ".ppt": "ppt",
    ".pptx": "ppt",
}


def clean_env() -> dict[str, str]:
    env = os.environ.copy()
    env["LARK_CLI_NO_PROXY"] = "1"
    env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
    env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
    return env


def run_lark(args: list[str], cwd: str | Path | None = None) -> dict[str, Any]:
    proc = subprocess.run(
        ["lark-cli", *args],
        env=clean_env(),
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
    )
    out = proc.stdout.strip()
    err = proc.stderr.strip()
    if proc.returncode != 0:
        msg = err or out or f"lark-cli exited with code {proc.returncode}"
        raise RuntimeError(msg)
    try:
        data = json.loads(out)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON from lark-cli: {out}\nstderr: {err}") from exc
    if isinstance(data, dict) and data.get("ok") is False:
        raise RuntimeError(json.dumps(data, ensure_ascii=False))
    return data


# ---------------------------------------------------------------------------
# Per-conversation state persistence
# ---------------------------------------------------------------------------

def sanitize_key(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw.strip())
    return cleaned[:128] or "default"


def resolve_session_key(explicit: str | None = None) -> str:
    if explicit:
        return sanitize_key(explicit)
    for env_name in ("ANTIGRAVITY_CONVERSATION_ID", "LARK_THREAD_SESSION_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return sanitize_key(val)
    return "default"


def state_file_path(session_key: str, explicit_file: str | None = None) -> Path:
    if explicit_file:
        return Path(explicit_file).expanduser()
    base = os.environ.get("LARK_THREAD_STATE_DIR")
    root = Path(base).expanduser() if base else (Path.home() / ".cache" / "lark-thread" / "sessions")
    return root / f"{session_key}.json"


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids = state.get("processed_message_ids")
    if isinstance(ids, list) and len(ids) > MAX_PROCESSED_IDS:
        state["processed_message_ids"] = ids[-MAX_PROCESSED_IDS:]
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def record_processed_id(state: dict[str, Any], message_id: str) -> None:
    ids: list[str] = state.setdefault("processed_message_ids", [])
    if message_id not in ids:
        ids.append(message_id)
    state["last_seen_message_id"] = message_id


def media_root_dir(session_key: str) -> Path:
    # /tmp is one of lark-cli's built-in allowed output roots for resource downloads.
    return Path("/tmp") / "lark-thread-media" / session_key


# ---------------------------------------------------------------------------
# Identity, text & reactions helpers
# ---------------------------------------------------------------------------

def resolve_user_info() -> dict[str, Any]:
    status = run_lark(["auth", "status", "--json"])
    identities = status.get("identities", {})
    bot = identities.get("bot", {})
    user = identities.get("user", {})
    open_id = user.get("openId")
    if not bot.get("available"):
        raise RuntimeError("Bot identity is not ready in lark-cli auth status.")
    if not open_id:
        raise RuntimeError(
            "Cannot auto-resolve user open_id from `lark-cli auth status`. "
            "Pass --user-id ou_xxx explicitly."
        )
    return {
        "app_id": status.get("appId"),
        "bot_status": bot.get("status"),
        "user_status": user.get("status"),
        "user_id": open_id,
        "user_name": user.get("userName"),
    }


def read_body(body: str | None, body_file: str | None, required: bool = True) -> str | None:
    if body is not None and body_file is not None:
        raise RuntimeError("Specify at most one of --body or --body-file.")
    if body_file is not None:
        if body_file == "-":
            content = sys.stdin.read()
        else:
            with open(body_file, "r", encoding="utf-8") as fh:
                content = fh.read()
    elif body is not None:
        content = body
    else:
        if required:
            raise RuntimeError("One of --body or --body-file is required.")
        return None
    content = content.strip("\n")
    if required and not content.strip():
        raise RuntimeError("Message body must not be empty.")
    return content if content.strip() else None


def prepend_mention(body: str, user_id: str, user_name: str | None = None) -> str:
    if "<at user_id=" in body:
        return body
    label = user_name or ""
    return f'<at user_id="{user_id}">{label}</at>\n\n{body}'


def add_reaction(message_id: str, emoji: str = "OnIt", dry_run: bool = False) -> dict[str, Any]:
    cmd = [
        "im", "reactions", "create",
        "--as", "bot",
        "--params", json.dumps({"message_id": message_id}),
        "--data", json.dumps({"reaction_type": {"emoji_type": emoji}}),
    ]
    if dry_run:
        return {"ok": True, "dry_run": True, "cmd": ["lark-cli", *cmd]}
    return run_lark(cmd)


def delete_reaction(message_id: str, reaction_id: str) -> dict[str, Any]:
    cmd = [
        "im", "reactions", "delete",
        "--as", "bot",
        "--params", json.dumps({"message_id": message_id, "reaction_id": reaction_id}),
    ]
    return run_lark(cmd)


def ack_message_best_effort(
    message_id: str,
    emoji: str,
    state: dict[str, Any],
) -> None:
    try:
        res = add_reaction(message_id, emoji=emoji)
        reaction_id = res.get("data", {}).get("reaction_id")
        pending: list[dict[str, Any]] = state.setdefault("pending_acks", [])
        if not any(p.get("message_id") == message_id for p in pending):
            pending.append({
                "message_id": message_id,
                "reaction_id": reaction_id,
                "emoji": emoji,
            })
        print(f"[lark-thread] acked {message_id} with {emoji}", file=sys.stderr, flush=True)
    except Exception as exc:
        print(
            f"[lark-thread] warn: failed to add {emoji} reaction to {message_id}: {exc}",
            file=sys.stderr,
            flush=True,
        )


def transition_pending_acks(
    state: dict[str, Any],
    done_emoji: str = "DONE",
    explicit_message_id: str | None = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []
    if explicit_message_id:
        matched = [p for p in state.get("pending_acks", []) if p.get("message_id") == explicit_message_id]
        targets = matched if matched else [{"message_id": explicit_message_id, "reaction_id": None}]
    else:
        targets = list(state.get("pending_acks", []))

    results: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []
    target_ids = {t["message_id"] for t in targets}

    for entry in targets:
        mid = entry["message_id"]
        old_rid = entry.get("reaction_id")
        if dry_run:
            results.append({
                "message_id": mid,
                "would_delete_reaction_id": old_rid,
                "would_add_emoji": done_emoji,
            })
            continue

        deleted_old = False
        if old_rid:
            try:
                delete_reaction(mid, old_rid)
                deleted_old = True
            except Exception as exc:
                print(
                    f"[lark-thread] warn: failed to delete old reaction {old_rid} on {mid}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        added_rid = None
        err_msg = None
        try:
            res = add_reaction(mid, emoji=done_emoji)
            added_rid = res.get("data", {}).get("reaction_id")
        except Exception as exc:
            err_msg = str(exc)
            print(
                f"[lark-thread] warn: failed to add {done_emoji} reaction to {mid}: {exc}",
                file=sys.stderr,
                flush=True,
            )
        results.append({
            "message_id": mid,
            "deleted_old": deleted_old,
            "done_emoji": done_emoji,
            "done_reaction_id": added_rid,
            "error": err_msg,
        })

    if not dry_run:
        if explicit_message_id:
            remaining = [p for p in state.get("pending_acks", []) if p.get("message_id") not in target_ids]
        state["pending_acks"] = remaining

    return results


# ---------------------------------------------------------------------------
# Multimodal media helpers (inbound download + outbound upload/send)
# ---------------------------------------------------------------------------

def extract_resource_refs(content: str, message_type: str) -> list[tuple[str, str]]:
    """Extract (file_key, resource_type) pairs from convertlib-rendered content."""
    if not content or message_type == "sticker":
        return []
    refs: list[tuple[str, str]] = []
    seen: set[str] = set()

    for img_key in re.findall(r"\b(img_[A-Za-z0-9_-]+)\b", content):
        if img_key not in seen:
            seen.add(img_key)
            refs.append((img_key, "image"))

    # Files, audio voice notes, and videos inside tags (<file key="..."/>, <audio key="..."/>, <video key="..."/>)
    for file_key in re.findall(r"<(?:file|audio|video)\b[^>]*\bkey=\"(file_[A-Za-z0-9_-]+)\"", content):
        if file_key not in seen:
            seen.add(file_key)
            refs.append((file_key, "file"))

    if message_type in ("file", "audio", "media", "video") and not any(t == "file" for _, t in refs):
        for file_key in re.findall(r"\b(file_[A-Za-z0-9_-]+)\b", content):
            if file_key not in seen:
                seen.add(file_key)
                refs.append((file_key, "file"))

    return refs


def download_event_resources(
    event: dict[str, Any],
    session_key: str,
) -> list[dict[str, Any]]:
    msg_id = event.get("message_id") or event.get("id")
    msg_type = event.get("message_type") or event.get("msg_type") or ""
    content = event.get("content") or ""
    if not msg_id or not isinstance(content, str):
        return []

    refs = extract_resource_refs(content, msg_type)
    if not refs:
        return []

    dest_dir = media_root_dir(session_key) / msg_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    downloaded: list[dict[str, Any]] = []

    for file_key, res_type in refs:
        try:
            res = run_lark(
                [
                    "im", "+messages-resources-download",
                    "--as", "bot",
                    "--message-id", msg_id,
                    "--file-key", file_key,
                    "--type", res_type,
                ],
                cwd=dest_dir,
            )
            data = res.get("data", {})
            saved_raw = data.get("saved_path") or ""
            saved_path = str((dest_dir / saved_raw).resolve()) if saved_raw and not os.path.isabs(saved_raw) else saved_raw
            downloaded.append({
                "message_id": msg_id,
                "file_key": file_key,
                "type": res_type,
                "local_path": saved_path,
                "size_bytes": data.get("size_bytes"),
            })
        except Exception as exc:
            print(
                f"[lark-thread] warn: failed to download {res_type} {file_key} for {msg_id}: {exc}",
                file=sys.stderr,
                flush=True,
            )
            downloaded.append({
                "message_id": msg_id,
                "file_key": file_key,
                "type": res_type,
                "error": str(exc),
            })
    return downloaded


def upload_file_as_bot(local_path: Path, dry_run: bool = False) -> str:
    resolved = local_path.expanduser().resolve()
    if not resolved.is_file():
        raise RuntimeError(f"Attachment file does not exist: {resolved}")
    file_type = FILE_TYPE_MAP.get(resolved.suffix.lower(), "stream")
    data_payload = json.dumps({"file_type": file_type, "file_name": resolved.name}, ensure_ascii=False)
    cmd = [
        "im", "files", "create",
        "--as", "bot",
        "--data", data_payload,
        "--file", f"./{resolved.name}",
    ]
    if dry_run:
        return f"file_dryrun_{resolved.name}"
    res = run_lark(cmd, cwd=resolved.parent)
    file_key = res.get("data", {}).get("file_key")
    if not file_key:
        raise RuntimeError(f"Upload succeeded but returned no file_key: {res}")
    return file_key


def send_media_reply_in_thread(
    root_id: str,
    media_flag: str,
    media_value: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Send --image / --file / --audio in-thread, supporting absolute local paths cleanly."""
    cwd: Path | None = None
    arg_val = media_value
    if not media_value.startswith(("http://", "https://", "img_", "file_")):
        resolved = Path(media_value).expanduser().resolve()
        if not resolved.is_file():
            raise RuntimeError(f"Media file does not exist: {resolved}")
        cwd = resolved.parent
        arg_val = f"./{resolved.name}"

    cmd = [
        "im", "+messages-reply",
        "--as", "bot",
        "--message-id", root_id,
        "--reply-in-thread",
        media_flag, arg_val,
    ]
    if dry_run:
        cmd.append("--dry-run")
    return run_lark(cmd, cwd=cwd)


def prepare_body_and_attachments(
    body: str,
    max_chars: int,
    attach_paths: list[str],
    session_key: str,
    dry_run: bool = False,
) -> tuple[str, list[str], bool, Path | None]:
    """Upload explicit --attach files and auto-convert overly long body into a .md attachment."""
    attachment_keys: list[str] = []
    for p in attach_paths:
        if p.startswith("file_"):
            attachment_keys.append(p)
        else:
            attachment_keys.append(upload_file_as_bot(Path(p), dry_run=dry_run))

    auto_attached = False
    temp_md: Path | None = None
    final_body = body

    if max_chars > 0 and len(body) > max_chars:
        out_dir = media_root_dir(session_key) / "outbound"
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        temp_md = out_dir / f"full_reply_{stamp}.md"
        temp_md.write_text(body, encoding="utf-8")
        try:
            file_key = upload_file_as_bot(temp_md, dry_run=dry_run)
            attachment_keys.append(file_key)
            auto_attached = True
            snippet = body[:SUMMARY_PREFIX_CHARS]
            last_nl = snippet.rfind("\n")
            if last_nl > SUMMARY_PREFIX_CHARS // 2:
                snippet = snippet[:last_nl]
            final_body = (
                f"{snippet.rstrip()}\n\n---\n"
                f"📄 **完整内容共 {len(body)} 字符，已自动打包为下方 `.md` 附件（`{temp_md.name}`），点开即可查看全文。**"
            )
        except Exception as exc:
            print(
                f"[lark-thread] warn: auto .md upload failed ({exc}); sending truncated fallback.",
                file=sys.stderr,
                flush=True,
            )
            final_body = (
                f"{body[:max_chars - 120].rstrip()}\n\n---\n"
                f"⚠️ 原文共 {len(body)} 字符，附件上传失败已截断，完整内容见本地：`{temp_md}`"
            )
            temp_md = None  # keep file on disk so user/agent can inspect it

    return final_body, attachment_keys, auto_attached, temp_md


# ---------------------------------------------------------------------------
# Gap catch-up & burst-merge formatting
# ---------------------------------------------------------------------------

def normalize_history_msg(msg: dict[str, Any], root_id: str, thread_id: str | None) -> dict[str, Any]:
    sender = msg.get("sender") or {}
    return {
        "chat_id": msg.get("chat_id"),
        "chat_type": "p2p",
        "content": msg.get("content", ""),
        "create_time": msg.get("create_time", ""),
        "message_id": msg.get("message_id"),
        "id": msg.get("message_id"),
        "message_type": msg.get("msg_type", "text"),
        "root_id": root_id,
        "thread_id": msg.get("thread_id") or thread_id,
        "sender_id": sender.get("id"),
        "sender_type": sender.get("sender_type", "user"),
        "source": "history_catchup",
        "type": "im.message.receive_v1",
    }


def catchup_missed_messages(
    root_id: str,
    thread_id: str | None,
    user_id: str,
    state: dict[str, Any],
) -> list[dict[str, Any]]:
    target = thread_id or root_id
    try:
        res = run_lark([
            "im", "+threads-messages-list",
            "--as", "bot",
            "--thread", target,
            "--order", "desc",
            "--page-size", "50",
            "--no-reactions",
            "--format", "json",
        ])
    except Exception as exc:
        print(f"[lark-thread] warn: catch-up history check skipped ({exc})", file=sys.stderr, flush=True)
        return []

    data = res.get("data") or {}
    resolved_tid = data.get("thread_id")
    if resolved_tid:
        state["thread_id"] = resolved_tid

    messages = data.get("messages") or []
    # Reverse from desc to chronological asc
    messages = list(reversed(messages))
    processed_set = set(state.get("processed_message_ids") or [])

    unseen: list[dict[str, Any]] = []
    for msg in messages:
        mid = msg.get("message_id")
        if not mid or mid == root_id or mid in processed_set:
            continue
        if msg.get("deleted"):
            continue
        sender = msg.get("sender") or {}
        if sender.get("sender_type") != "user" or sender.get("id") != user_id:
            continue
        unseen.append(normalize_history_msg(msg, root_id, resolved_tid or thread_id))
    return unseen


def build_batch_output(events: list[dict[str, Any]]) -> dict[str, Any]:
    if len(events) == 1:
        ev = dict(events[0])
        ev["merged_count"] = 1
        ev["message_ids"] = [ev.get("message_id") or ev.get("id")]
        ev.setdefault("resources", [])
        return ev

    last = events[-1]
    all_resources: list[dict[str, Any]] = []
    for ev in events:
        all_resources.extend(ev.get("resources") or [])

    combined_text = "\n".join(str(ev.get("content", "")) for ev in events if ev.get("content") is not None)
    return {
        "type": "im.message.receive_v1",
        "chat_id": last.get("chat_id"),
        "chat_type": last.get("chat_type", "p2p"),
        "root_id": last.get("root_id"),
        "thread_id": last.get("thread_id"),
        "sender_id": last.get("sender_id"),
        "sender_type": last.get("sender_type", "user"),
        "message_id": last.get("message_id") or last.get("id"),
        "message_ids": [ev.get("message_id") or ev.get("id") for ev in events],
        "merged_count": len(events),
        "message_type": "merged" if len({ev.get("message_type") for ev in events}) > 1 else last.get("message_type"),
        "content": combined_text,
        "resources": all_resources,
        "messages": events,
    }


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------

def cmd_whoami(_args: argparse.Namespace) -> int:
    info = resolve_user_info()
    print(json.dumps({"ok": True, **info}, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    session_key = resolve_session_key(args.session_key)
    sfile = state_file_path(session_key, args.state_file)
    state = load_state(sfile)
    print(json.dumps({
        "ok": True,
        "session_key": session_key,
        "state_file": str(sfile),
        "bound": bool(state.get("root_id")),
        "root_id": state.get("root_id"),
        "starter_reply_id": state.get("starter_reply_id"),
        "thread_id": state.get("thread_id"),
        "chat_id": state.get("chat_id"),
        "user_id": state.get("user_id"),
        "pending_acks": state.get("pending_acks", []),
        "processed_count": len(state.get("processed_message_ids", [])),
        "last_seen_message_id": state.get("last_seen_message_id"),
        "updated_at": state.get("updated_at"),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    session_key = resolve_session_key(args.session_key)
    sfile = state_file_path(session_key, args.state_file)
    info = resolve_user_info() if (not args.user_id or not args.no_mention) else {}
    user_id = args.user_id or info["user_id"]
    user_name = args.user_name or info.get("user_name")
    body = read_body(args.body, args.body_file, required=True)
    assert body is not None

    final_body, attachment_keys, auto_attached, temp_md = prepare_body_and_attachments(
        body=body,
        max_chars=0 if args.plain else args.max_chars,
        attach_paths=args.attach or [],
        session_key=session_key,
        dry_run=args.dry_run,
    )
    if not args.no_mention:
        final_body = prepend_mention(final_body, user_id, user_name)

    root_md = f"**【{args.title}】**\n{args.summary}" if args.summary else (
        f"**【{args.title}】**\n请点开下方话题抽屉查看详情并直接回复（CLI 或此处任选其一回复即可）。"
    )

    if args.dry_run:
        if temp_md and temp_md.exists():
            temp_md.unlink(missing_ok=True)
        print(json.dumps({
            "ok": True,
            "dry_run": True,
            "session_key": session_key,
            "state_file": str(sfile),
            "root_md": root_md,
            "body_preview": final_body[:300],
            "attachments": attachment_keys,
            "auto_attached_md": auto_attached,
        }, ensure_ascii=False, indent=2))
        return 0

    try:
        root_res = run_lark([
            "im", "+messages-send",
            "--as", "bot",
            "--user-id", user_id,
            "--markdown", root_md,
        ])
        root_data = root_res.get("data", {})
        root_id = root_data["message_id"]
        chat_id = root_data.get("chat_id")

        content_flag = "--text" if (args.plain and not attachment_keys) else "--markdown"
        reply_cmd = [
            "im", "+messages-reply",
            "--as", "bot",
            "--message-id", root_id,
            "--reply-in-thread",
            content_flag, final_body,
        ]
        for fk in attachment_keys:
            reply_cmd.extend(["--attachment", fk])
        reply_res = run_lark(reply_cmd)
        starter_reply_id = reply_res.get("data", {}).get("message_id")

        media_results: list[dict[str, Any]] = []
        for flag, items in (("--image", args.image or []), ("--file", args.file or []), ("--audio", args.audio or [])):
            for item in items:
                mres = send_media_reply_in_thread(root_id, flag, item)
                media_results.append({"flag": flag, "item": item, "message_id": mres.get("data", {}).get("message_id")})
    finally:
        if temp_md and temp_md.exists():
            temp_md.unlink(missing_ok=True)

    state = {
        "session_key": session_key,
        "title": args.title,
        "user_id": user_id,
        "user_name": user_name,
        "chat_id": chat_id,
        "root_id": root_id,
        "starter_reply_id": starter_reply_id,
        "thread_id": None,
        "processed_message_ids": [],
        "pending_acks": [],
    }
    save_state(sfile, state)

    print(json.dumps({
        "ok": True,
        "session_key": session_key,
        "state_file": str(sfile),
        "user_id": user_id,
        "chat_id": chat_id,
        "root_id": root_id,
        "starter_reply_id": starter_reply_id,
        "auto_attached_md": auto_attached,
        "attachments": attachment_keys,
        "media_replies": media_results,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_reply(args: argparse.Namespace) -> int:
    session_key = resolve_session_key(args.session_key)
    sfile = state_file_path(session_key, args.state_file)
    state = load_state(sfile)

    root_id = args.root_id or state.get("root_id")
    if not root_id:
        raise RuntimeError(
            f"No --root-id provided and no bound thread found in {sfile}. Run `open` first or pass --root-id."
        )

    has_media = bool((args.image or []) or (args.file or []) or (args.audio or []))
    body = read_body(args.body, args.body_file, required=not has_media)

    user_id = args.user_id or state.get("user_id")
    user_name = args.user_name or state.get("user_name")
    if body is not None and not args.no_mention and not user_id:
        info = resolve_user_info()
        user_id = info["user_id"]
        user_name = user_name or info.get("user_name")

    attachment_keys: list[str] = []
    auto_attached = False
    temp_md: Path | None = None
    reply_res: dict[str, Any] | None = None
    media_results: list[dict[str, Any]] = []

    try:
        if body is not None:
            final_body, attachment_keys, auto_attached, temp_md = prepare_body_and_attachments(
                body=body,
                max_chars=0 if args.plain else args.max_chars,
                attach_paths=args.attach or [],
                session_key=session_key,
                dry_run=args.dry_run,
            )
            if not args.no_mention and user_id:
                final_body = prepend_mention(final_body, user_id, user_name)

            content_flag = "--text" if (args.plain and not attachment_keys) else "--markdown"
            cmd = [
                "im", "+messages-reply",
                "--as", "bot",
                "--message-id", root_id,
                "--reply-in-thread",
                content_flag, final_body,
            ]
            for fk in attachment_keys:
                cmd.extend(["--attachment", fk])
            if args.dry_run:
                cmd.append("--dry-run")
            reply_res = run_lark(cmd)

        for flag, items in (("--image", args.image or []), ("--file", args.file or []), ("--audio", args.audio or [])):
            for item in items:
                mres = send_media_reply_in_thread(root_id, flag, item, dry_run=args.dry_run)
                media_results.append({
                    "flag": flag,
                    "item": item,
                    "message_id": mres.get("data", {}).get("message_id"),
                    "dry_run": args.dry_run,
                })
    finally:
        if temp_md and temp_md.exists():
            temp_md.unlink(missing_ok=True)

    # Decide OnIt -> DONE transition:
    # Default: transition when normal reply (not --no-mention progress sync), unless --no-done.
    # Explicit --done always transitions even with --no-mention.
    should_done = (args.done or (not args.no_mention)) and (not args.no_done)
    done_results: list[dict[str, Any]] = []
    if should_done and state.get("pending_acks"):
        done_results = transition_pending_acks(
            state=state,
            done_emoji=args.done_emoji,
            dry_run=args.dry_run,
        )
        if not args.dry_run and state:
            save_state(sfile, state)

    if args.dry_run:
        print(json.dumps({
            "ok": True,
            "dry_run": True,
            "root_id": root_id,
            "auto_attached_md": auto_attached,
            "attachments": attachment_keys,
            "reply_preview": reply_res,
            "media_replies": media_results,
            "would_transition_done": done_results,
        }, ensure_ascii=False, indent=2))
        return 0

    data = (reply_res or {}).get("data", {})
    print(json.dumps({
        "ok": True,
        "root_id": root_id,
        "chat_id": data.get("chat_id") or state.get("chat_id"),
        "message_id": data.get("message_id"),
        "auto_attached_md": auto_attached,
        "attachments": attachment_keys,
        "media_replies": media_results,
        "done_transitions": done_results,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_ack(args: argparse.Namespace) -> int:
    session_key = resolve_session_key(args.session_key)
    sfile = state_file_path(session_key, args.state_file)
    res = add_reaction(args.message_id, emoji=args.emoji, dry_run=args.dry_run)
    if args.dry_run:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    rid = res.get("data", {}).get("reaction_id")
    state = load_state(sfile)
    if state:
        pending: list[dict[str, Any]] = state.setdefault("pending_acks", [])
        if not any(p.get("message_id") == args.message_id for p in pending):
            pending.append({"message_id": args.message_id, "reaction_id": rid, "emoji": args.emoji})
        save_state(sfile, state)
    print(json.dumps({
        "ok": True,
        "message_id": args.message_id,
        "emoji": args.emoji,
        "reaction_id": rid,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_done(args: argparse.Namespace) -> int:
    session_key = resolve_session_key(args.session_key)
    sfile = state_file_path(session_key, args.state_file)
    state = load_state(sfile)
    results = transition_pending_acks(
        state=state,
        done_emoji=args.emoji,
        explicit_message_id=args.message_id,
        dry_run=args.dry_run,
    )
    if not args.dry_run and state:
        save_state(sfile, state)
    print(json.dumps({
        "ok": True,
        "dry_run": args.dry_run,
        "transitions": results,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_listen(args: argparse.Namespace) -> int:
    session_key = resolve_session_key(args.session_key)
    sfile = state_file_path(session_key, args.state_file)
    state = load_state(sfile)

    root_id = args.root_id or state.get("root_id")
    if not root_id:
        raise RuntimeError(
            f"No --root-id provided and no bound thread found in {sfile}. Run `open` first or pass --root-id."
        )
    thread_id = args.thread_id or state.get("thread_id")
    user_id = args.user_id or state.get("user_id") or resolve_user_info()["user_id"]

    # Ensure state tracks this root_id
    state_is_same_root = (state.get("root_id") == root_id)
    if not state_is_same_root:
        state["session_key"] = session_key
        state["root_id"] = root_id
        state["user_id"] = user_id
        if thread_id:
            state["thread_id"] = thread_id

    extra_ids: list[str] = list(args.extra_reply_id or [])
    starter_id = state.get("starter_reply_id")
    if starter_id and starter_id not in extra_ids:
        extra_ids.append(starter_id)

    match_clauses = [
        f".root_id=={json.dumps(root_id)}",
        f".reply_to=={json.dumps(root_id)}",
    ]
    for extra in extra_ids:
        match_clauses.append(f".reply_to=={json.dumps(extra)}")
    if thread_id:
        match_clauses.append(f".thread_id=={json.dumps(thread_id)}")

    jq_expr = (
        f'select(.chat_type=="p2p" and .sender_id=={json.dumps(user_id)} '
        f'and ({" or ".join(match_clauses)}))'
    )

    use_debounce = (args.debounce > 0)
    cmd = [
        "lark-cli", "event", "consume", "im.message.receive_v1",
        "--as", "bot",
        "--jq", jq_expr,
        "--max-events", "0" if use_debounce else str(args.max_events),
    ]
    if args.timeout:
        cmd.extend(["--timeout", args.timeout])

    if args.dry_run:
        print(json.dumps({
            "ok": True,
            "dry_run": True,
            "session_key": session_key,
            "state_file": str(sfile),
            "root_id": root_id,
            "thread_id": thread_id,
            "catchup_enabled": not args.no_catchup,
            "debounce_sec": args.debounce,
            "max_debounce_wait_sec": args.max_debounce_wait,
            "ack_emoji": None if args.no_ack else args.ack_emoji,
            "download_media": not args.no_download_media,
            "cmd": cmd,
        }, ensure_ascii=False, indent=2))
        return 0

    # 1) Gap catch-up before opening real-time stream (only when state was already bound to this root_id)
    if not args.no_catchup and state_is_same_root:
        missed = catchup_missed_messages(root_id, thread_id, user_id, state)
        if missed:
            for ev in missed:
                mid = ev.get("message_id")
                if mid:
                    record_processed_id(state, mid)
                    if not args.no_ack:
                        ack_message_best_effort(mid, args.ack_emoji, state)
                if ev.get("thread_id"):
                    state["thread_id"] = ev["thread_id"]
                if not args.no_download_media:
                    ev["resources"] = download_event_resources(ev, session_key)
                else:
                    ev["resources"] = []
            save_state(sfile, state)
            print(
                f"[lark-thread] caught up {len(missed)} missed message(s) from thread history",
                file=sys.stderr,
                flush=True,
            )
            print(json.dumps(build_batch_output(missed), ensure_ascii=False), flush=True)
            return 0

    # 2) Real-time event consumption with raw-fd select for accurate debounce window
    proc = subprocess.Popen(
        cmd,
        env=clean_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=None,
        bufsize=0,
    )

    terminated = False

    def _shutdown_child(signum: int = signal.SIGTERM) -> None:
        nonlocal terminated
        if terminated:
            return
        terminated = True
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.send_signal(signum)
            except Exception:
                pass

    def _on_signal(signum: int, _frame: Any) -> None:
        _shutdown_child(signum)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    buf = bytearray()
    batch: list[dict[str, Any]] = []
    batch_seen: set[str] = set()
    processed_set = set(state.get("processed_message_ids") or [])
    first_event_ts: float | None = None
    last_event_ts: float | None = None
    eof = False

    def _handle_line(raw_line: str) -> None:
        nonlocal first_event_ts, last_event_ts
        if not raw_line:
            return
        try:
            ev = json.loads(raw_line)
        except json.JSONDecodeError:
            return
        mid = ev.get("message_id") or ev.get("id")
        if mid and (mid in batch_seen or mid in processed_set):
            return
        if mid:
            batch_seen.add(mid)
            record_processed_id(state, mid)
            if not args.no_ack:
                ack_message_best_effort(mid, args.ack_emoji, state)
        if ev.get("thread_id"):
            state["thread_id"] = ev["thread_id"]
        if ev.get("chat_id"):
            state["chat_id"] = ev["chat_id"]
        batch.append(ev)
        now = time.monotonic()
        if first_event_ts is None:
            first_event_ts = now
        last_event_ts = now

    try:
        while not eof:
            wait_sec: float | None = None
            if batch:
                if not use_debounce:
                    if len(batch) >= args.max_events:
                        break
                else:
                    assert first_event_ts is not None and last_event_ts is not None
                    now = time.monotonic()
                    rem_slide = (last_event_ts + args.debounce) - now
                    rem_cap = (first_event_ts + args.max_debounce_wait) - now
                    wait_sec = min(rem_slide, rem_cap)
                    if wait_sec <= 0:
                        break

            try:
                ready, _, _ = select.select([fd], [], [], wait_sec)
            except InterruptedError:
                if terminated:
                    break
                continue

            if not ready:
                # Debounce timer elapsed cleanly
                break

            chunk = os.read(fd, 65536)
            if not chunk:
                eof = True
                break
            buf.extend(chunk)
            while b"\n" in buf:
                idx = buf.index(b"\n")
                raw = bytes(buf[:idx]).decode("utf-8", errors="replace").strip()
                del buf[: idx + 1]
                _handle_line(raw)
    finally:
        _shutdown_child(signal.SIGTERM)
        try:
            proc.stdout.close()
        except Exception:
            pass
        try:
            rc = proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            rc = proc.wait()

    if batch:
        for ev in batch:
            if not args.no_download_media:
                ev["resources"] = download_event_resources(ev, session_key)
            else:
                ev["resources"] = []
        save_state(sfile, state)
        if len(batch) > 1:
            print(
                f"[lark-thread] merged {len(batch)} burst messages within debounce window",
                file=sys.stderr,
                flush=True,
            )
        print(json.dumps(build_batch_output(batch), ensure_ascii=False), flush=True)
        return 0

    return rc


def cmd_history(args: argparse.Namespace) -> int:
    session_key = resolve_session_key(args.session_key)
    sfile = state_file_path(session_key, args.state_file)
    state = load_state(sfile)
    target = args.thread_id or args.root_id or state.get("thread_id") or state.get("root_id")
    if not target:
        raise RuntimeError(f"Provide --thread-id or --root-id (no bound thread in {sfile}).")
    res = run_lark([
        "im", "+threads-messages-list",
        "--as", "bot",
        "--thread", target,
        "--order", args.order,
        "--page-size", str(args.limit),
        "--no-reactions",
        "--format", "json",
    ])
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


# ---------------------------------------------------------------------------
# CLI Argument Parser
# ---------------------------------------------------------------------------

def add_session_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--session-key", help="Conversation/session key (defaults to $ANTIGRAVITY_CONVERSATION_ID or 'default').")
    p.add_argument("--state-file", help="Override state JSON path.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Feishu P2P thread bridge helper for lark-thread skill.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_who = sub.add_parser("whoami", help="Check auth status and resolve user open_id.")
    p_who.set_defaults(func=cmd_whoami)

    p_st = sub.add_parser("status", help="Show persisted thread state for current session.")
    add_session_args(p_st)
    p_st.set_defaults(func=cmd_status)

    p_open = sub.add_parser("open", help="Open a new P2P thread (root message + starter thread reply).")
    add_session_args(p_open)
    p_open.add_argument("--title", required=True, help="Short task/conversation title.")
    p_open.add_argument("--summary", help="Optional short line under title in root message.")
    p_open.add_argument("--body", help="Initial message posted inside the thread.")
    p_open.add_argument("--body-file", help="Path to body file, or '-' for stdin.")
    p_open.add_argument("--plain", action="store_true", help="Send thread body as plain text instead of markdown.")
    p_open.add_argument("--user-id", help="Target user open_id (defaults to current authorized user).")
    p_open.add_argument("--user-name", help="Optional display name for @mention.")
    p_open.add_argument("--no-mention", action="store_true", help="Do not prepend @user mention in the starter thread reply.")
    p_open.add_argument("--attach", action="append", help="Local file path or file_key to attach to the post message (repeatable).")
    p_open.add_argument("--image", action="append", help="Local image path / URL / img_key to send as in-thread image reply.")
    p_open.add_argument("--file", action="append", help="Local file path / URL / file_key to send as in-thread file reply.")
    p_open.add_argument("--audio", action="append", help="Local .opus/.ogg path / URL / file_key to send as in-thread voice reply.")
    p_open.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help=f"Auto-attach full .md when body exceeds N chars (default: {DEFAULT_MAX_CHARS}, 0=off).")
    p_open.add_argument("--dry-run", action="store_true", help="Preview request without sending.")
    p_open.set_defaults(func=cmd_open)

    p_rep = sub.add_parser("reply", help="Reply inside an existing P2P thread.")
    add_session_args(p_rep)
    p_rep.add_argument("--root-id", help="Root message_id (om_xxx); auto-loaded from session state if omitted.")
    p_rep.add_argument("--body", help="Reply body.")
    p_rep.add_argument("--body-file", help="Path to body file, or '-' for stdin.")
    p_rep.add_argument("--plain", action="store_true", help="Send reply as plain text instead of markdown.")
    p_rep.add_argument("--user-id", help="Target user open_id for @mention (defaults to state / current user).")
    p_rep.add_argument("--user-name", help="Optional display name for @mention.")
    p_rep.add_argument("--no-mention", action="store_true", help="Do not prepend @user mention (progress sync; also keeps OnIt unless --done).")
    p_rep.add_argument("--attach", action="append", help="Local file path or file_key to attach inside the post message (repeatable).")
    p_rep.add_argument("--image", action="append", help="Local image path / URL / img_key to send as in-thread image reply.")
    p_rep.add_argument("--file", action="append", help="Local file path / URL / file_key to send as in-thread file reply.")
    p_rep.add_argument("--audio", action="append", help="Local .opus/.ogg path / URL / file_key to send as in-thread voice reply.")
    p_rep.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help=f"Auto-attach full .md when body exceeds N chars (default: {DEFAULT_MAX_CHARS}, 0=off).")
    p_rep.add_argument("--done", action="store_true", help="Force transitioning pending OnIt ack(s) to DONE even with --no-mention.")
    p_rep.add_argument("--no-done", action="store_true", help="Skip transitioning pending OnIt ack(s) to DONE.")
    p_rep.add_argument("--done-emoji", default="DONE", help="Emoji type for completion transition (default: DONE).")
    p_rep.add_argument("--dry-run", action="store_true", help="Preview request without sending.")
    p_rep.set_defaults(func=cmd_reply)

    p_ack = sub.add_parser("ack", help="Add an emoji reaction to a received message (default: OnIt).")
    add_session_args(p_ack)
    p_ack.add_argument("--message-id", required=True, help="Target message ID (om_xxx).")
    p_ack.add_argument("--emoji", default="OnIt", help="Feishu emoji_type (default: OnIt; e.g. OK, Typing, DONE).")
    p_ack.add_argument("--dry-run", action="store_true", help="Preview command without executing.")
    p_ack.set_defaults(func=cmd_ack)

    p_done = sub.add_parser("done", help="Transition pending acked message(s) from OnIt -> DONE.")
    add_session_args(p_done)
    p_done.add_argument("--message-id", help="Optional specific message ID (defaults to all pending_acks in state).")
    p_done.add_argument("--emoji", default="DONE", help="Completion emoji_type (default: DONE).")
    p_done.add_argument("--dry-run", action="store_true", help="Preview transitions without executing.")
    p_done.set_defaults(func=cmd_done)

    p_lis = sub.add_parser("listen", help="Catch up missed messages and listen for the next user reply in this P2P thread.")
    add_session_args(p_lis)
    p_lis.add_argument("--root-id", help="Root message_id (om_xxx); auto-loaded from session state if omitted.")
    p_lis.add_argument("--thread-id", help="Optional thread_id (omt_xxx); auto-loaded from state if omitted.")
    p_lis.add_argument("--extra-reply-id", action="append", help="Extra message_id(s) allowed in reply_to.")
    p_lis.add_argument("--user-id", help="Allowed sender open_id (defaults to state / current user).")
    p_lis.add_argument("--max-events", type=int, default=1, help="Exit after N events when --debounce 0 (default: 1).")
    p_lis.add_argument("--debounce", type=float, default=DEFAULT_DEBOUNCE_SEC, help=f"Seconds to merge rapid consecutive messages (default: {DEFAULT_DEBOUNCE_SEC}, 0=off).")
    p_lis.add_argument("--max-debounce-wait", type=float, default=DEFAULT_MAX_DEBOUNCE_WAIT_SEC, help=f"Max total seconds for burst merging (default: {DEFAULT_MAX_DEBOUNCE_WAIT_SEC}).")
    p_lis.add_argument("--timeout", help="Optional duration timeout before first message arrives, e.g. 30m, 2h (default: none).")
    p_lis.add_argument("--ack-emoji", default="OnIt", help="Emoji reaction added immediately on receipt (default: OnIt).")
    p_lis.add_argument("--no-ack", action="store_true", help="Disable automatic emoji reaction on receipt.")
    p_lis.add_argument("--no-catchup", action="store_true", help="Skip history catch-up check before real-time listening.")
    p_lis.add_argument("--no-download-media", action="store_true", help="Do not auto-download image/file/audio/video resources.")
    p_lis.add_argument("--dry-run", action="store_true", help="Print resolved config and lark-cli command without running.")
    p_lis.set_defaults(func=cmd_listen)

    p_hist = sub.add_parser("history", help="List recent messages in a thread.")
    add_session_args(p_hist)
    p_hist.add_argument("--thread-id", help="Thread ID (omt_xxx).")
    p_hist.add_argument("--root-id", help="Root message ID (om_xxx).")
    p_hist.add_argument("--order", choices=["asc", "desc"], default="desc")
    p_hist.add_argument("--limit", type=int, default=10)
    p_hist.set_defaults(func=cmd_history)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
