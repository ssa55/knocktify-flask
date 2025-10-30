# createschema.py
import os
import psycopg2

DB_URL = os.getenv("DATABASE_URL", "postgresql://saadat:12345@localhost/knoqtify")

def get_db():
    return psycopg2.connect(DB_URL)

def main():
    conn = get_db()
    cur = conn.cursor()
    try:
        # users
        cur.execute("""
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
            last_updated TIMESTAMP DEFAULT NOW()
        );
        """)

        # circles
        cur.execute("""
        CREATE TABLE IF NOT EXISTS circles (
            name TEXT PRIMARY KEY,
            owner_phone TEXT REFERENCES users(phone) ON DELETE SET NULL,
            surah INT DEFAULT 1,
            max_members INT DEFAULT 9,
            current_ayah INT DEFAULT 1,
            created_at TIMESTAMP DEFAULT NOW()
        );
        """)

        # circle_members
        cur.execute("""
        CREATE TABLE IF NOT EXISTS circle_members (
            circle_name TEXT REFERENCES circles(name) ON DELETE CASCADE,
            phone TEXT REFERENCES users(phone) ON DELETE CASCADE,
            joined_at TIMESTAMP DEFAULT NOW(),
            points INT DEFAULT 0,
            submitted BOOLEAN DEFAULT FALSE,
            PRIMARY KEY (circle_name, phone)
        );
        """)

        # circle_attempts
        cur.execute("""
        CREATE TABLE IF NOT EXISTS circle_attempts (
            id SERIAL PRIMARY KEY,
            circle_name TEXT REFERENCES circles(name) ON DELETE CASCADE,
            phone TEXT REFERENCES users(phone) ON DELETE CASCADE,
            surah INT,
            ayah INT,
            attempt_number INT,
            score FLOAT,
            points INT,
            created_at TIMESTAMP DEFAULT NOW()
        );
        """)

        # processed_messages
        cur.execute("""
        CREATE TABLE IF NOT EXISTS processed_messages (
            msg_id TEXT PRIMARY KEY,
            received_at TIMESTAMP DEFAULT NOW()
        );
        """)

        # surah_meta
        cur.execute("""
        CREATE TABLE IF NOT EXISTS surah_meta (
            surah INT PRIMARY KEY,
            name TEXT,
            ayat_count INT
        );
        """)

        # ayats
        cur.execute("""
        CREATE TABLE IF NOT EXISTS ayats (
            surah INT,
            ayat INT,
            arabic TEXT,
            english TEXT,
            urdu TEXT,
            PRIMARY KEY (surah, ayat)
        );
        """)

        conn.commit()
        print("✅ Database schema created successfully!")
    finally:
        cur.close()
        conn.close()

if __name__ == "__main__":
    main()
