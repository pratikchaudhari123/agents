"""Durable, owner-curated knowledge in the dedicated Jarvis database."""
from pathlib import Path
import json

import psycopg
from dotenv import dotenv_values
from psycopg.rows import dict_row

CATEGORIES = ("owner_preferences", "project_knowledge", "technical_infrastructure", "previous_decisions")

INITIAL_KNOWLEDGE = (
    ("owner_preferences", "working-style", "Communicate in plain language. Execute authorized work, verify results, and reuse existing resources."),
    ("project_knowledge", "krishna-jarvis", "Personal AI operating system. Workspace: /Users/apple/agents. Repository: https://github.com/pratikchaudhari123/agents."),
    ("technical_infrastructure", "local-stack", "Flask dashboard at http://127.0.0.1:8765, OpenAI Responses API, SQLite application state, and dedicated PostgreSQL memory container krishna-jarvis-memory on port 55439."),
    ("previous_decisions", "preserve-services", "Preserve existing Docker services, trading systems, and local development projects. Require owner approvals for sensitive actions."),
)


class Brain:
    def __init__(self, credentials: Path):
        self.credentials = credentials

    def connect(self):
        config = dotenv_values(self.credentials, interpolate=False)
        return psycopg.connect(
            host="127.0.0.1", port=55439, connect_timeout=3,
            dbname=config["POSTGRES_DB"], user=config["POSTGRES_USER"],
            password=config["POSTGRES_PASSWORD"], row_factory=dict_row,
        )

    def initialize(self):
        with self.connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS jarvis_knowledge (
                    category text NOT NULL CHECK (category IN (
                        'owner_preferences', 'project_knowledge',
                        'technical_infrastructure', 'previous_decisions'
                    )),
                    key text NOT NULL,
                    content text NOT NULL,
                    updated_at timestamptz NOT NULL DEFAULT now(),
                    PRIMARY KEY (category, key)
                )
            """)
            with conn.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO jarvis_knowledge (category, key, content)
                    VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
                """, INITIAL_KNOWLEDGE)

    def read(self, category):
        with self.connect() as conn:
            return conn.execute("""
                SELECT key, content FROM jarvis_knowledge
                WHERE category = %s ORDER BY updated_at DESC, key LIMIT 20
            """, (category,)).fetchall()

    def recent(self):
        with self.connect() as conn:
            return conn.execute("""
                SELECT category, key, content FROM jarvis_knowledge
                ORDER BY updated_at DESC, category, key LIMIT 500
            """).fetchall()

    def remember(self, category, key, content):
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO jarvis_knowledge (category, key, content) VALUES (%s, %s, %s)
                ON CONFLICT (category, key) DO UPDATE
                SET content = EXCLUDED.content, updated_at = now()
            """, (category, key, content))

    def import_archive(self, rows):
        """Upsert a reviewed batch in one transaction, independently of curated facts."""
        with self.connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS jarvis_chatgpt_archive (
                    id text PRIMARY KEY,
                    title text NOT NULL,
                    updated double precision,
                    messages jsonb NOT NULL,
                    search_text text NOT NULL,
                    search_vector tsvector GENERATED ALWAYS AS
                        (to_tsvector('simple', search_text)) STORED
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS jarvis_chatgpt_archive_search
                ON jarvis_chatgpt_archive USING gin (search_vector)
            """)
            with conn.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO jarvis_chatgpt_archive (id, title, updated, messages, search_text)
                    VALUES (%s, %s, %s, %s::jsonb, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        title=excluded.title, updated=excluded.updated,
                        messages=excluded.messages, search_text=excluded.search_text
                    WHERE coalesce(excluded.updated, 0) >
                          coalesce(jarvis_chatgpt_archive.updated, 0)
                """, (
                    (ident, title, updated, messages,
                     (title + "\n" + "\n".join(item["text"] for item in json.loads(messages)))[:100_000])
                    for ident, title, updated, messages in rows
                ))
                return cursor.rowcount

    def search_archive(self, query):
        with self.connect() as conn:
            if not conn.execute(
                "SELECT to_regclass('jarvis_chatgpt_archive') AS archive"
            ).fetchone()["archive"]:
                return []
            return conn.execute("""
                WITH search AS (SELECT websearch_to_tsquery('simple', %s) AS words)
                SELECT 'chatgpt_archive' AS category, id AS key, left(title, 200) AS title,
                       updated AS historical_updated_epoch,
                       left(replace(replace(ts_headline('simple', search_text, words,
                           'MaxFragments=2, MaxWords=24, MinWords=8'), '<b>', ''), '</b>', ''), 1200) AS content
                FROM jarvis_chatgpt_archive CROSS JOIN search
                WHERE search_vector @@ words
                ORDER BY (to_tsvector('simple', title) @@ words) DESC,
                         ts_rank(search_vector, words) DESC, updated DESC NULLS LAST, id
                LIMIT 5
            """, (query[:1200],)).fetchall()
