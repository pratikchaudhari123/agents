"""Import owner-supplied ChatGPT JSON exports into a local, separate archive."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

MAX_BYTES = 128 * 1024 * 1024


def active_messages(conversation):
    mapping = conversation.get("mapping") or {}
    node_id = conversation.get("current_node")
    messages = []
    visited = set()
    while node_id and node_id not in visited:
        visited.add(node_id)
        node = mapping.get(node_id) or {}
        message = node.get("message") or {}
        role = (message.get("author") or {}).get("role")
        parts = (message.get("content") or {}).get("parts") or []
        text = "\n".join(part for part in parts if isinstance(part, str)).strip()
        if role in {"user", "assistant"} and text:
            messages.append({"role": role, "text": text, "created": message.get("create_time")})
        node_id = node.get("parent")
    return list(reversed(messages))


def export_rows(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Export JSON exceeds the 128 MiB import limit")
    conversations = json.loads(raw)
    if not isinstance(conversations, list):
        raise ValueError("Expected a ChatGPT conversations JSON array")
    rows = []
    for conversation in conversations:
        if not isinstance(conversation, dict):
            raise ValueError("Expected a conversation object")
        ident = conversation.get("id") or conversation.get("conversation_id")
        messages = active_messages(conversation)
        if isinstance(ident, str) and messages:
            updated = conversation.get("update_time")
            if type(updated) not in (int, float) or not -62135596800 <= updated < 253402300800:
                updated = None
            rows.append((ident, conversation.get("title") or "", updated,
                         json.dumps(messages, ensure_ascii=False)))
    if not rows:
        raise ValueError("No text conversations found in the active branches")
    return rows


def import_export(source, database):
    with source.open("rb") as stream:
        rows = export_rows(stream.read(MAX_BYTES + 1))
    database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(database, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS chatgpt_conversations (
            id text PRIMARY KEY, title text NOT NULL, updated real, messages text NOT NULL
        )""")
        before = conn.total_changes
        conn.executemany("""INSERT INTO chatgpt_conversations VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title, updated=excluded.updated,
            messages=excluded.messages
            WHERE coalesce(excluded.updated,0) > coalesce(chatgpt_conversations.updated,0)
        """, rows)
        return conn.total_changes - before


def search_export(database, query):
    if not database.is_file():
        return []
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        rows = conn.execute("""SELECT title, messages FROM chatgpt_conversations
            ORDER BY updated DESC LIMIT 500""").fetchall()
    candidates = []
    for title, messages in rows:
        for message in reversed(json.loads(messages)):
            match = {"title": title, **message, "text": message["text"][:1200]}
            candidates.append((title + " " + match["text"], match))
    return relevant(query, candidates, 5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("conversations_json", type=Path)
    args = parser.parse_args()
    db = Path(__file__).resolve().parent / ".jarvis" / "chatgpt-archive.db"
    print(f"Imported or updated {import_export(args.conversations_json, db)} local conversations.")
