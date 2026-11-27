#!/usr/bin/env python3
"""Helper CLI for the lark-thread skill (Feishu P2P topic-thread bridge).

Subcommands:
  whoami  Resolve current authorized user's open_id and check bot/user readiness.
  open    Send a P2P root message and immediately start its thread drawer.
  reply   Reply inside an existing P2P thread (--reply-in-thread).
  ack     Add an emoji reaction (default: OnIt) to acknowledge a received message.
  listen  Run `lark-cli event consume` bound strictly to one P2P thread (auto-acks by default).
  history Fetch recent messages in a thread (recovery/gap check).
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from typing import Any


def clean_env() -> dict[str, str]:
    env = os.environ.copy()
    env["LARK_CLI_NO_PROXY"] = "1"
    env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
    env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
    return env


def run_lark(args: list[str]) -> dict[str, Any]:
    proc = subprocess.run(
        ["lark-cli", *args],
        env=clean_env(),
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


def read_body(body: str | None, body_file: str | None) -> str:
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
        raise RuntimeError("One of --body or --body-file is required.")
    content = content.strip("\n")
    if not content.strip():
        raise RuntimeError("Message body must not be empty.")
    return content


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


def cmd_whoami(_args: argparse.Namespace) -> int:
    info = resolve_user_info()
    print(json.dumps({"ok": True, **info}, ensure_ascii=False, indent=2))
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    info = resolve_user_info() if (not args.user_id or not args.no_mention) else {}
    user_id = args.user_id or info["user_id"]
    user_name = args.user_name or info.get("user_name")
    body = read_body(args.body, args.body_file)
    if not args.no_mention:
        body = prepend_mention(body, user_id, user_name)
    root_md = f"**【{args.title}】**\n{args.summary}" if args.summary else (
        f"**【{args.title}】**\n请点开下方话题抽屉查看详情并直接回复（CLI 或此处任选其一回复即可）。"
    )

    root_res = run_lark([
        "im", "+messages-send",
        "--as", "bot",
        "--user-id", user_id,
        "--markdown", root_md,
    ])
    root_data = root_res.get("data", {})
    root_id = root_data["message_id"]
    chat_id = root_data.get("chat_id")

    content_flag = "--text" if args.plain else "--markdown"
    reply_res = run_lark([
        "im", "+messages-reply",
        "--as", "bot",
        "--message-id", root_id,
        "--reply-in-thread",
        content_flag, body,
    ])
    starter_reply_id = reply_res.get("data", {}).get("message_id")

    print(json.dumps({
        "ok": True,
        "user_id": user_id,
        "chat_id": chat_id,
        "root_id": root_id,
        "starter_reply_id": starter_reply_id,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_reply(args: argparse.Namespace) -> int:
    body = read_body(args.body, args.body_file)
    if not args.no_mention:
        info = resolve_user_info() if not args.user_id else {"user_id": args.user_id, "user_name": args.user_name}
        body = prepend_mention(body, info["user_id"], args.user_name or info.get("user_name"))
    content_flag = "--text" if args.plain else "--markdown"
    cmd = [
        "im", "+messages-reply",
        "--as", "bot",
        "--message-id", args.root_id,
        "--reply-in-thread",
        content_flag, body,
    ]
    if args.dry_run:
        cmd.append("--dry-run")
        res = run_lark(cmd)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    res = run_lark(cmd)
    data = res.get("data", {})
    print(json.dumps({
        "ok": True,
        "root_id": args.root_id,
        "chat_id": data.get("chat_id"),
        "message_id": data.get("message_id"),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_ack(args: argparse.Namespace) -> int:
    res = add_reaction(args.message_id, emoji=args.emoji, dry_run=args.dry_run)
    if args.dry_run:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    data = res.get("data", {})
    print(json.dumps({
        "ok": True,
        "message_id": args.message_id,
        "emoji": args.emoji,
        "reaction_id": data.get("reaction_id"),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_listen(args: argparse.Namespace) -> int:
    user_id = args.user_id or resolve_user_info()["user_id"]

    match_clauses = [
        f".root_id=={json.dumps(args.root_id)}",
        f".reply_to=={json.dumps(args.root_id)}",
    ]
    for extra in args.extra_reply_id or []:
        match_clauses.append(f".reply_to=={json.dumps(extra)}")
    if args.thread_id:
        match_clauses.append(f".thread_id=={json.dumps(args.thread_id)}")

    jq_expr = (
        f'select(.chat_type=="p2p" and .sender_id=={json.dumps(user_id)} '
        f'and ({" or ".join(match_clauses)}))'
    )

    cmd = [
        "lark-cli", "event", "consume", "im.message.receive_v1",
        "--as", "bot",
        "--jq", jq_expr,
        "--max-events", str(args.max_events),
    ]
    if args.timeout:
        cmd.extend(["--timeout", args.timeout])

    if args.dry_run:
        print(json.dumps({
            "ok": True,
            "dry_run": True,
            "ack_emoji": None if args.no_ack else args.ack_emoji,
            "cmd": cmd,
        }, ensure_ascii=False, indent=2))
        return 0

    if args.no_ack:
        os.execvpe("lark-cli", cmd, clean_env())
        return 0

    proc = subprocess.Popen(
        cmd,
        env=clean_env(),
        stdout=subprocess.PIPE,
        stderr=None,
        text=True,
        bufsize=1,
    )

    def _forward_signal(signum: int, _frame: Any) -> None:
        if proc.poll() is None:
            proc.send_signal(signum)

    signal.signal(signal.SIGTERM, _forward_signal)
    signal.signal(signal.SIGINT, _forward_signal)

    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            raw = line.rstrip("\n")
            if raw:
                try:
                    ev = json.loads(raw)
                    msg_id = ev.get("message_id") or ev.get("id")
                    if msg_id:
                        try:
                            add_reaction(msg_id, emoji=args.ack_emoji)
                            print(
                                f"[lark-thread] acked {msg_id} with {args.ack_emoji}",
                                file=sys.stderr,
                                flush=True,
                            )
                        except Exception as exc:
                            print(
                                f"[lark-thread] warn: failed to add {args.ack_emoji} reaction to {msg_id}: {exc}",
                                file=sys.stderr,
                                flush=True,
                            )
                except json.JSONDecodeError:
                    pass
            print(raw, flush=True)
    finally:
        proc.stdout.close()
    return proc.wait()


def cmd_history(args: argparse.Namespace) -> int:
    target = args.thread_id or args.root_id
    if not target:
        raise RuntimeError("Provide --thread-id or --root-id.")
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Feishu P2P thread bridge helper for lark-thread skill.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_who = sub.add_parser("whoami", help="Check auth status and resolve user open_id.")
    p_who.set_defaults(func=cmd_whoami)

    p_open = sub.add_parser("open", help="Open a new P2P thread (root message + starter thread reply).")
    p_open.add_argument("--title", required=True, help="Short task/conversation title.")
    p_open.add_argument("--summary", help="Optional short line under title in root message.")
    p_open.add_argument("--body", help="Initial message posted inside the thread.")
    p_open.add_argument("--body-file", help="Path to body file, or '-' for stdin.")
    p_open.add_argument("--plain", action="store_true", help="Send thread body as plain text instead of markdown.")
    p_open.add_argument("--user-id", help="Target user open_id (defaults to current authorized user).")
    p_open.add_argument("--user-name", help="Optional display name for @mention.")
    p_open.add_argument("--no-mention", action="store_true", help="Do not prepend @user mention in the starter thread reply.")
    p_open.set_defaults(func=cmd_open)

    p_rep = sub.add_parser("reply", help="Reply inside an existing P2P thread.")
    p_rep.add_argument("--root-id", required=True, help="Root message_id (om_xxx) of the thread.")
    p_rep.add_argument("--body", help="Reply body.")
    p_rep.add_argument("--body-file", help="Path to body file, or '-' for stdin.")
    p_rep.add_argument("--plain", action="store_true", help="Send reply as plain text instead of markdown.")
    p_rep.add_argument("--user-id", help="Target user open_id for @mention (defaults to current authorized user).")
    p_rep.add_argument("--user-name", help="Optional display name for @mention.")
    p_rep.add_argument("--no-mention", action="store_true", help="Do not prepend @user mention.")
    p_rep.add_argument("--dry-run", action="store_true", help="Preview request without sending.")
    p_rep.set_defaults(func=cmd_reply)

    p_ack = sub.add_parser("ack", help="Add an emoji reaction to a received message (default: OnIt).")
    p_ack.add_argument("--message-id", required=True, help="Target message ID (om_xxx).")
    p_ack.add_argument("--emoji", default="OnIt", help="Feishu emoji_type (default: OnIt; e.g. OK, Typing, DONE).")
    p_ack.add_argument("--dry-run", action="store_true", help="Preview command without executing.")
    p_ack.set_defaults(func=cmd_ack)

    p_lis = sub.add_parser("listen", help="Listen for the next user reply in this P2P thread.")
    p_lis.add_argument("--root-id", required=True, help="Root message_id (om_xxx) of the thread.")
    p_lis.add_argument("--thread-id", help="Optional thread_id (omt_xxx) once known.")
    p_lis.add_argument("--extra-reply-id", action="append", help="Extra message_id(s) allowed in reply_to.")
    p_lis.add_argument("--user-id", help="Allowed sender open_id (defaults to current authorized user).")
    p_lis.add_argument("--max-events", type=int, default=1, help="Exit after N matching events (default: 1).")
    p_lis.add_argument("--timeout", help="Optional duration timeout, e.g. 30m, 2h (default: none).")
    p_lis.add_argument("--ack-emoji", default="OnIt", help="Emoji reaction added immediately on receipt (default: OnIt).")
    p_lis.add_argument("--no-ack", action="store_true", help="Disable automatic emoji reaction on receipt.")
    p_lis.add_argument("--dry-run", action="store_true", help="Print resolved lark-cli command without running.")
    p_lis.set_defaults(func=cmd_listen)

    p_hist = sub.add_parser("history", help="List recent messages in a thread.")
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
