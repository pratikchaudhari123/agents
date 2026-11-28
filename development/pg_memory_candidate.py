import os
import json
import psycopg2
from psycopg2.extras import RealDictCursor
import datetime

# Configure PostgreSQL connection using environment variables or defaults
DB_HOST = os.getenv('PG_HOST', 'localhost')
DB_PORT = os.getenv('PG_PORT', '5432')
DB_NAME = os.getenv('PG_DB', 'jarvis')
DB_USER = os.getenv('PG_USER', 'jarvis_user')
DB_PASS = os.getenv('PG_PASS', 'securepassword')


class PGMemory:
    def __init__(self):
        self.conn = psycopg2.connect(
            host=DB_HOST,
            port=DB_PORT,
            dbname=DB_NAME,
            user=DB_USER,
            password=DB_PASS
        )
        self._init_schema()

    def _init_schema(self):
        with self.conn.cursor() as cur:
            # Messages table with id serial primary key and payload jsonb column
            cur.execute('''
                CREATE TABLE IF NOT EXISTS messages (
                    id SERIAL PRIMARY KEY,
                    payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            ''')
            self.conn.commit()

    def save_message(self, item):
        # item is a Python dict that we convert to json
        payload_json = json.dumps(item)
        with self.conn.cursor() as cur:
            cur.execute('INSERT INTO messages (payload) VALUES (%s)', (payload_json,))
            self.conn.commit()

    def get_history(self):
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT payload FROM messages ORDER BY id')
            rows = cur.fetchall()
            return [json.loads(row['payload']) for row in rows]


# Simple test and demonstration of the PGMemory class
if __name__ == '__main__':
    mem = PGMemory()
    print('Saving test message...')
    mem.save_message({'role': 'user', 'content': 'Hello from PostgreSQL memory!'})
    print('Retrieving history...')
    history = mem.get_history()
    for msg in history:
        print(msg)
