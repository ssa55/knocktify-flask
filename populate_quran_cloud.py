import requests
import psycopg2
import logging
from time import sleep

logging.basicConfig(level=logging.INFO, format="%(message)s")

DATABASE_URL = "postgresql://postgres:12345@localhost:5432/knoqtify"

QURAN_API = {
    "arabic": "https://api.alquran.cloud/v1/quran/quran-uthmani",
    "english": "https://api.alquran.cloud/v1/quran/en.asad",
    "urdu": "https://api.alquran.cloud/v1/quran/ur.jalandhry"
}

def get_db():
    return psycopg2.connect(DATABASE_URL)

def fetch_json(url):
    logging.info(f"📥 Fetching {url} ...")
    resp = requests.get(url)
    resp.raise_for_status()
    return resp.json()

def populate_quran():
    conn = get_db()
    cur = conn.cursor()

    logging.info("🔗 Downloading from AlQuran Cloud...")
    arabic_data = fetch_json(QURAN_API["arabic"])["data"]["surahs"]
    english_data = fetch_json(QURAN_API["english"])["data"]["surahs"]
    urdu_data = fetch_json(QURAN_API["urdu"])["data"]["surahs"]

    logging.info("✅ All languages fetched successfully.")

    for s_idx, surah in enumerate(arabic_data, start=1):
        surah_number = surah["number"]
        name = surah["englishName"]
        name_arabic = surah["name"]
        revelation_type = surah["revelationType"]
        ayat_count = len(surah["ayahs"])

        # Insert surah metadata
        cur.execute("""
            INSERT INTO surah_meta (surah, name, name_arabic, revelation_type, ayat_count)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (surah) DO NOTHING;
        """, (surah_number, name, name_arabic, revelation_type, ayat_count))

        logging.info(f"🌙 Surah {surah_number}: {name} ({ayat_count} ayahs)")

        # Combine translations
        for idx, ayah_ar in enumerate(surah["ayahs"]):
            ayah_num = ayah_ar["numberInSurah"]
            arabic = ayah_ar["text"]
            english = english_data[s_idx - 1]["ayahs"][idx]["text"]
            urdu = urdu_data[s_idx - 1]["ayahs"][idx]["text"]

            cur.execute("""
                INSERT INTO ayats (surah, ayat, arabic, english, urdu)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (surah, ayat) DO NOTHING;
            """, (surah_number, ayah_num, arabic, english, urdu))

        conn.commit()
        sleep(0.5)  # polite delay

    cur.close()
    conn.close()
    logging.info("✅ Quran downloaded and stored successfully in DB!")

if __name__ == "__main__":
    populate_quran()
