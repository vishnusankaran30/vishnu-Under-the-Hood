-- Run once against your Neon database (psql "$DATABASE_URL" -f schema.sql).
-- Safe to re-run: every statement uses IF NOT EXISTS.

-- Contact form messages (was SQLite table `messages`, same columns).
CREATE TABLE IF NOT EXISTS messages (
    id         SERIAL PRIMARY KEY,
    name       TEXT,
    email      TEXT,
    message    TEXT,
    ip         TEXT,
    created_at TEXT,
    is_read    INTEGER DEFAULT 0,
    email_sent INTEGER DEFAULT 0
);

-- Editable site content (was data/content.json). Single row, id = 1.
-- JSON (not JSONB) on purpose: it keeps the key order the page relies on.
CREATE TABLE IF NOT EXISTS site_content (
    id         INTEGER PRIMARY KEY,
    data       JSON NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Rolling history of previous content versions (was data/backups/*.json).
CREATE TABLE IF NOT EXISTS content_backups (
    id         SERIAL PRIMARY KEY,
    data       JSON NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Admin login (was data/admin.json). Single row, id = 1.
CREATE TABLE IF NOT EXISTS admin_user (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL,
    password_hash TEXT NOT NULL
);

-- Files uploaded from the admin panel (was static/uploads/*: photos + resume.pdf).
CREATE TABLE IF NOT EXISTS uploads (
    name       TEXT PRIMARY KEY,
    mime       TEXT NOT NULL,
    data       BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Failed/attempted admin logins, so "5 attempts per 5 minutes" works across serverless instances.
CREATE TABLE IF NOT EXISTS login_attempts (
    id SERIAL PRIMARY KEY,
    ip TEXT NOT NULL,
    at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS login_attempts_ip_at ON login_attempts (ip, at);
