"""Durable, owner-curated knowledge in the dedicated Jarvis database."""
from pathlib import Path
import json
import re
from recall import terms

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


PROJECTS = {"agents", "sandbox"}
_CORRECTION_SECRET = re.compile(
    r"BEGIN [A-Z ]*PRIVATE KEY|sk-(?:proj-)?[a-z0-9_-]{12,}|"
    r"(?:api[ _-]?key|password|credential|access[ _-]?token|refresh[ _-]?token|"
    r"totp|otp|pin)\s*[:=]|bearer\s+[a-z0-9._~+/=-]{12,}|"
    r"(?:gh[pousr]_[a-z0-9]{12,}|AKIA[A-Z0-9]{16})", re.I)


def correction_input(project, topic, correction, allow_context=False):
    if not isinstance(project, str) or project not in PROJECTS:
        raise ValueError("Choose the Jarvis or Sandbox workspace.")
    if not isinstance(topic, str) or not isinstance(correction, str) or type(allow_context) is not bool:
        raise ValueError("Provide a correction topic, text, and boolean context consent.")
    topic, correction = " ".join(topic.split()).casefold(), correction.strip()
    if not 3 <= len(topic) <= 80 or not terms(topic) or not 1 <= len(correction) <= 600:
        raise ValueError("Use a 3–80 character topic and a 1–600 character correction.")
    if _CORRECTION_SECRET.search(topic + " " + correction) or any(
            ord(c) < 32 and c not in "\n\t" for c in correction):
        raise ValueError("Do not save credentials or control characters as corrections.")
    return project, topic, correction, allow_context


def matching_corrections(rows, project, query, *, for_context=False, limit=3):
    """Match complete topic terms, using only the latest revision in the workspace."""
    words, latest = terms(query[:2500]), {}
    for row in rows:
        if row["project"] == project and row["revision"] > latest.get(row["topic"], {}).get("revision", 0):
            latest[row["topic"]] = row
    matches = [row for row in latest.values()
               if (topic := terms(row["topic"])) and topic <= words
               and (not for_context or row["allow_context"])
               and not _CORRECTION_SECRET.search(row["topic"] + " " + row["correction"])]
    return sorted(matches, key=lambda row: (-len(terms(row["topic"])), -row["revision"]))[:limit]


def _correction_public(row, include_text=False):
    keys = ("revision", "project", "topic", "allow_context", "source")
    result = {key: row[key] for key in keys}
    result["recorded_at"] = row["recorded_at"].isoformat()
    if include_text:
        result["correction"] = row["correction"]
    return result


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

    def remember_correction(self, project, topic, correction, allow_context=False):
        fields = correction_input(project, topic, correction, allow_context)
        with self.connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS jarvis_owner_corrections (
                    revision bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    project text NOT NULL CHECK (project IN ('agents','sandbox')),
                    topic text NOT NULL,
                    correction text NOT NULL,
                    allow_context boolean NOT NULL DEFAULT false,
                    source text NOT NULL DEFAULT 'owner-explicit',
                    recorded_at timestamptz NOT NULL DEFAULT now()
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS jarvis_owner_corrections_topic_idx
                ON jarvis_owner_corrections (project, topic, revision DESC)
            """)
            row = conn.execute("""
                INSERT INTO jarvis_owner_corrections (project, topic, correction, allow_context)
                VALUES (%s, %s, %s, %s)
                RETURNING revision, project, topic, allow_context, source, recorded_at
            """, fields).fetchone()
        return _correction_public(row)

    def corrections_for(self, project, query, *, for_context=False, limit=3):
        if not isinstance(project, str) or project not in PROJECTS:
            raise ValueError("Unknown correction workspace.")
        if not isinstance(query, str) or not query.strip():
            return []
        with self.connect() as conn:
            if not conn.execute(
                "SELECT to_regclass('jarvis_owner_corrections') AS present"
            ).fetchone()["present"]:
                return []
            rows = conn.execute("""
                SELECT * FROM (
                    SELECT DISTINCT ON (topic) revision, project, topic, correction,
                        allow_context, source, recorded_at
                    FROM jarvis_owner_corrections WHERE project = %s
                    ORDER BY topic, revision DESC
                ) AS latest ORDER BY revision DESC LIMIT 200
            """, (project,)).fetchall()
        return [_correction_public(row, True) for row in matching_corrections(
            rows, project, query, for_context=for_context, limit=max(1, min(5, int(limit))))]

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
