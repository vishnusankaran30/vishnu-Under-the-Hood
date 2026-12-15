"""One-time: copy the old local data (data/content.json, data/admin.json, data/messages.db) into Neon.

    python migrate_to_neon.py

Needs DATABASE_URL in .env. Safe to run twice: content is overwritten (a backup row is kept),
messages that already exist (same name, email, text and time) are skipped.
"""
import json
import os
import sqlite3
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.types.json import Json

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")
url = os.getenv("DATABASE_URL")
if not url:
    sys.exit("DATABASE_URL is not set (put it in .env).")

with psycopg.connect(url) as conn:
    conn.execute((BASE / "schema.sql").read_text(encoding="utf-8"))

    f = BASE / "data" / "content.json"
    if f.exists():
        data = json.loads(f.read_text(encoding="utf-8"))
        conn.execute("INSERT INTO content_backups(data) SELECT data FROM site_content WHERE id = 1")
        conn.execute("INSERT INTO site_content(id, data, updated_at) VALUES (1, %s, now()) "
                     "ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data, updated_at = now()", (Json(data),))
        print("content.json -> site_content: done")
    else:
        print("data/content.json not found: skipped")

    f = BASE / "data" / "admin.json"
    if f.exists():
        a = json.loads(f.read_text(encoding="utf-8"))
        if a.get("username") and a.get("password_hash"):
            conn.execute("INSERT INTO admin_user(id, username, password_hash) VALUES (1, %s, %s) "
                         "ON CONFLICT (id) DO UPDATE SET username = EXCLUDED.username, password_hash = EXCLUDED.password_hash",
                         (a["username"], a["password_hash"]))
            print("admin.json -> admin_user: done (same login as before)")

    f = BASE / "data" / "messages.db"
    if f.exists():
        lite = sqlite3.connect(f)
        rows = lite.execute("SELECT name, email, message, ip, created_at, is_read, email_sent FROM messages ORDER BY id").fetchall()
        n = 0
        for r in rows:
            if conn.execute("SELECT 1 FROM messages WHERE name IS NOT DISTINCT FROM %s AND email IS NOT DISTINCT FROM %s "
                            "AND message IS NOT DISTINCT FROM %s AND created_at IS NOT DISTINCT FROM %s",
                            (r[0], r[1], r[2], r[4])).fetchone():
                continue
            conn.execute("INSERT INTO messages(name, email, message, ip, created_at, is_read, email_sent) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s)", r)
            n += 1
        print(f"messages.db -> messages: {n} new of {len(rows)}")
    else:
        print("data/messages.db not found: skipped")
print("Finished. Uploaded photos/resume are not copied: upload them again in /admin/media.")
