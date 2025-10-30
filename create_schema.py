# create_schema_prod.py
import os
import logging
import psycopg2

logging.basicConfig(level=logging.INFO)

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:12345@localhost:5432/knoqtify"
)

def get_db():
    return psycopg2.connect(DATABASE_URL)

def create_schema():
    conn = get_db()
    cur = conn.cursor()
    try:
        logging.info("Creating tables with constraints and indexes...")

        cur.execute("CREATE SCHEMA IF NOT EXISTS public;")
        cur.execute("SET search_path TO public;")


        cur.execute("""
        -- Users table
        CREATE TABLE IF NOT EXISTS users (
            phone TEXT PRIMARY KEY,
            is_paid BOOLEAN DEFAULT FALSE,
            state TEXT,
            last_surah INT,
            last_ayah INT,
            circle_state TEXT,
            circle_last_surah INT,
            circle_last_ayah INT,
            created_at TIMESTAMP DEFAULT NOW(),
            last_updated TIMESTAMP
        );

        -- Processed messages to avoid duplicates
        CREATE TABLE IF NOT EXISTS processed_messages (
            msg_id TEXT PRIMARY KEY,
            received_at TIMESTAMP DEFAULT NOW()
        );

        -- Surah metadata
        CREATE TABLE IF NOT EXISTS surah_meta (
            surah INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            name_arabic TEXT,
            revelation_type TEXT,
            ayat_count INTEGER NOT NULL
        );

        -- Ayat content
        CREATE TABLE IF NOT EXISTS ayats (
            surah INTEGER NOT NULL,
            ayat INTEGER NOT NULL,
            arabic TEXT,
            english TEXT,
            urdu TEXT,
            PRIMARY KEY (surah, ayat),
            FOREIGN KEY (surah) REFERENCES surah_meta(surah) ON DELETE CASCADE
        );

        -- Circle table
        CREATE TABLE IF NOT EXISTS circles (
            code TEXT PRIMARY KEY,
            owner_phone TEXT NOT NULL REFERENCES users(phone) ON DELETE CASCADE,
            surah INT NOT NULL,
            max_members INT DEFAULT 9,
            current_ayah INT DEFAULT 1,
            created_at TIMESTAMP DEFAULT NOW()
        );

        -- Circle members
        CREATE TABLE IF NOT EXISTS circle_members (
            circle_code TEXT NOT NULL REFERENCES circles(code) ON DELETE CASCADE,
            phone TEXT NOT NULL REFERENCES users(phone) ON DELETE CASCADE,
            joined_at TIMESTAMP DEFAULT NOW(),
            points INT DEFAULT 0,
            submitted BOOLEAN DEFAULT FALSE,
            last_submission_at TIMESTAMP,
            PRIMARY KEY (circle_code, phone)
        );

        -- Indexes for faster lookups
        CREATE INDEX IF NOT EXISTS idx_circle_members_circle ON circle_members(circle_code);
        CREATE INDEX IF NOT EXISTS idx_circle_members_phone ON circle_members(phone);
        CREATE INDEX IF NOT EXISTS idx_ayats_surah ON ayats(surah);
        """)

        conn.commit()
        logging.info("All tables and indexes created successfully.")
    except Exception:
        logging.exception("Schema creation failed")
    finally:
        cur.close()
        conn.close()

if __name__ == "__main__":
    create_schema()
