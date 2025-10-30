# app.py
import os
import uuid
import random
import logging
import datetime
import requests
from flask import Flask, request, jsonify
import psycopg2
from psycopg2.extras import RealDictCursor

# ---------------- basic config ----------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__) 
DB_URL = os.getenv("DATABASE_URL", "postgresql://saadat:12345@localhost/knoqtify")
APP_DIR = os.path.join(BASE_DIR)
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "YOUR_ACCESS_TOKEN")
PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_ID", "YOUR_PHONE_NUMBER_ID")
WHATSAPP_VERIFY_TOKEN = "pickuptime"
ADMIN_TOKEN = os.environ.get("POPULATE_QURAN_TOKEN", "please-change-me")

# ---------------- db utils --------------------
def get_db():
    conn = psycopg2.connect(DB_URL)
    return conn

# ---------------- helpers ---------------------
def normalize_phone(phone: str) -> str:
    if not phone:
        return phone
    p = phone.strip().replace(" ", "").replace("-", "")
    if p.startswith("+"):
        return p
    if p.startswith("0"):
        return "+92" + p[1:]
    return p

def send_whatsapp_message(to_number: str, text: str):
    url = f"https://graph.facebook.com/v20.0/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    payload = {
        "messaging_product": "whatsapp",
        "to": to_number,
        "type": "text",
        "text": {"body": text}
    }
    try:
        resp = requests.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        return {"error": str(e), "response": getattr(resp, "text", "")}

def mock_audio_score(audio_bytes: bytes) -> float:
    """Mock audio scoring. Replace with real STT + similarity check."""
    return float(random.randint(45, 98))

# ---------------- DB convenience schema (run once) ----------------
# Use the /schema_create endpoint below to create minimal tables if helpful.

# ---------------- small DB helpers ----------------
def get_user(conn, phone):
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT * FROM users WHERE phone=%s", (phone,))
        return cur.fetchone()
    finally:
        cur.close()

def create_user_if_missing(conn, phone, is_paid=False):
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO users (phone, is_paid, state, circle_state, circle_last_surah, circle_last_ayah, created_at) 
            VALUES (%s,%s,%s,%s,%s,%s,NOW()) 
            ON CONFLICT (phone) DO NOTHING
        """, (phone, is_paid, None, None, None, None))
        conn.commit()
    finally:
        cur.close()


def update_user_state(conn, phone, state=None, last_surah=None, last_ayah=None,
                      circle_state=None, circle_last_surah=None, circle_last_ayah=None):
    cur = conn.cursor()
    try:
        updates = []
        params = []
        if state is not None:
            updates.append("state=%s")
            params.append(state)
        if last_surah is not None:
            updates.append("last_surah=%s")
            params.append(last_surah)
        if last_ayah is not None:
            updates.append("last_ayah=%s")
            params.append(last_ayah)
        if circle_state is not None:
            updates.append("circle_state=%s")
            params.append(circle_state)
        if circle_last_surah is not None:
            updates.append("circle_last_surah=%s")
            params.append(circle_last_surah)
        if circle_last_ayah is not None:
            updates.append("circle_last_ayah=%s")
            params.append(circle_last_ayah)

        if updates:
            q = "UPDATE users SET " + ", ".join(updates) + ", last_updated=NOW() WHERE phone=%s"
            params.append(phone)
            cur.execute(q, tuple(params))
            conn.commit()
    finally:
        cur.close()


# ---------------- Circle helpers ----------------
def create_circle(conn, owner_phone, surah, max_members):
    code = str(uuid.uuid4())[:8]
    cur = conn.cursor()
    try:
        cur.execute("INSERT INTO circles (code, owner_phone, surah, max_members, created_at) VALUES (%s,%s,%s,%s,NOW())",
                    (code, owner_phone, surah, max_members))
        cur.execute("INSERT INTO circle_members (circle_code, phone, joined_at, points, submitted) VALUES (%s,%s,NOW(),0,FALSE)",
                    (code, owner_phone))
        conn.commit()
        return code
    finally:
        cur.close()

def join_circle(conn, code, phone):
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        # check if circle exists
        cur.execute("SELECT * FROM circles WHERE code=%s", (code,))
        circle = cur.fetchone()
        if not circle:
            return {"error": "circle_not_found"}

        # check if user already joined
        cur.execute("SELECT 1 FROM circle_members WHERE circle_code=%s AND phone=%s", (code, phone))
        if cur.fetchone():
            return {"ok": True, "message": "already_joined"}

        # check max members
        cur.execute("SELECT count(*) as c FROM circle_members WHERE circle_code=%s", (code,))
        c = cur.fetchone()["c"]
        if c >= circle["max_members"]:
            return {"error": "circle_full"}

        # insert membership
        cur.execute(
            "INSERT INTO circle_members (circle_code, phone, joined_at, points, submitted) "
            "VALUES (%s,%s,NOW(),0,FALSE)",
            (code, phone)
        )
        conn.commit()
        return {"ok": True}
    finally:
        cur.close()


def record_circle_submission(conn, code, phone, score):
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT * FROM circle_members WHERE circle_code=%s AND phone=%s", (code, phone))
        m = cur.fetchone()
        if not m:
            return {"error": "not_member"}
        already = m["submitted"]
        awarded = 0

        if score >= 70 and not already:
            cur.execute("""
                UPDATE circle_members 
                SET points = points + 5, submitted=TRUE, last_submission_at=NOW()
                WHERE circle_code=%s AND phone=%s
            """, (code, phone))
            awarded = 5
        elif not already:
            cur.execute("""
                UPDATE circle_members 
                SET last_submission_at=NOW() 
                WHERE circle_code=%s AND phone=%s
            """, (code, phone))

        # check if all members submitted
        cur.execute("SELECT COUNT(*) as pending FROM circle_members WHERE circle_code=%s AND submitted=FALSE", (code,))
        pending = cur.fetchone()["pending"]
        if pending == 0:
            # all members submitted -> advance ayah
            cur.execute("UPDATE circles SET current_ayah = current_ayah + 1 WHERE code=%s", (code,))

            # reset submitted flags
            cur.execute("UPDATE circle_members SET submitted=FALSE WHERE circle_code=%s", (code,))
        conn.commit()
        return {"ok": True, "points_awarded": awarded, "score": score}
    finally:
        cur.close()


def get_circle_leaderboard(conn, code):
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT phone, points FROM circle_members WHERE circle_code=%s ORDER BY points DESC, joined_at ASC", (code,))
        return cur.fetchall()
    finally:
        cur.close()

# ---------------- WhatsApp webhook (main bot logic) ----------------
@app.route("/whatsapp_webhook", methods=["GET", "POST"])
def whatsapp_webhook():
    # --- Verification handshake ---
    if request.method == "GET":
        mode = request.args.get("hub.mode")
        token = request.args.get("hub.verify_token")
        challenge = request.args.get("hub.challenge")
        if mode == "subscribe" and token == WHATSAPP_VERIFY_TOKEN:
            return challenge, 200
        return "Forbidden", 403

    try:
        payload = request.get_json(force=True)
    except Exception:
        return "Bad Request", 400

    # --- Parse incoming message ---
    try:
        messages = payload["entry"][0]["changes"][0]["value"].get("messages", [])
        if not messages:
            return jsonify({"status": "ignored"}), 200
        msg = messages[0]
        msg_id = msg.get("id", "")
        raw_text = ""
        is_audio = False
        audio_id = None
        mtype = msg.get("type")
        if mtype == "text" or "text" in msg:
            raw_text = msg.get("text", {}).get("body", "").strip()
        elif mtype == "audio":
            is_audio = True
            audio_id = msg.get("audio", {}).get("id")
            raw_text = f"<AUDIO:{audio_id}>"
        phone = normalize_phone(msg.get("from", "").strip())
        lower = (raw_text or "").lower().strip()
    except Exception:
        return jsonify({"status": "ignored"}), 200

    if not phone:
        return jsonify({"status": "ignored"}), 200

    conn = get_db()
    try:
        # --- Deduplicate messages ---
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT 1 FROM processed_messages WHERE msg_id=%s", (msg_id,))
        if cur.fetchone():
            return jsonify({"status": "duplicate"}), 200
        cur.execute("INSERT INTO processed_messages (msg_id, received_at) VALUES (%s,NOW())", (msg_id,))
        conn.commit()

        # --- Ensure user exists ---
        create_user_if_missing(conn, phone, is_paid=False)
        user = get_user(conn, phone)
        state = user.get("state")
        circle_state = user.get("circle_state")
        is_paid = bool(user.get("is_paid"))

        # --- AUDIO SUBMISSION (circle only) ---
        if is_audio:
            if not user.get("circle_last_surah") or not user.get("circle_last_ayah"):
                send_whatsapp_message(phone, "❌ You need to get the current circle ayah first. Send 'circle'.")
                return jsonify({"status": "ok"}), 200

            # find circle code
            cur.execute("""
                SELECT cm.circle_code
                FROM circle_members cm
                WHERE cm.phone=%s
            """, (phone,))
            row = cur.fetchone()
            if not row:
                send_whatsapp_message(phone, "❌ You are not in any circle.")
                return jsonify({"status": "ok"}), 200

            code = row["circle_code"]
            audio_bytes = b"FAKE"
            score = mock_audio_score(audio_bytes)
            res = record_circle_submission(conn, code, phone, score)
            if res.get("error"):
                send_whatsapp_message(phone, "Submission error: " + res["error"])
            else:
                if res["points_awarded"] > 0:
                    send_whatsapp_message(phone, f"✅ Audio scored {int(score)}%, +{res['points_awarded']} points awarded!")
                else:
                    send_whatsapp_message(phone, f"Audio scored {int(score)}%. Points threshold is 70%.")
            return jsonify({"status": "ok"}), 200

        # --- CIRCLE KEYWORD ---
        if lower == "circle":
            # fetch circle info
            cur.execute("""
                SELECT c.surah, c.current_ayah
                FROM circle_members cm
                JOIN circles c ON c.code=cm.circle_code
                WHERE cm.phone=%s
            """, (phone,))
            row = cur.fetchone()
            if not row:
                send_whatsapp_message(phone, "You are not part of any circle. Send 'create' to start one!")
            else:
                circle_surah = row["surah"]
                circle_ayah = row["current_ayah"]
                send_whatsapp_message(phone,
                    f"📖 Circle Surah {circle_surah}, Ayah {circle_ayah}\nSend audio to submit for points!")
                update_user_state(conn, phone,
                                  circle_last_surah=circle_surah,
                                  circle_last_ayah=circle_ayah)
            return jsonify({"status": "ok"}), 200



# --- GREETINGS (ALWAYS RESET EVERYTHING) ---
        greetings = {"hi", "hello", "salam", "assalamu alaikum"}
        if lower in greetings:
            # Reset *all* pending states — circle, number game, etc.
            update_user_state(conn, phone, state=None, circle_state=None)

            send_whatsapp_message(
                phone,
                "🌙 Assalamu Alaikum!\nLet's start the number game.\nPick a number between 1 and 114 (Surah)."
            )
            return jsonify({"status": "ok"}), 200

        # --- CIRCLE CREATION ---
        if lower == "create":
            if not is_paid:
                send_whatsapp_message(phone, "Circle creation is a paid feature. Upgrade to create one.")
                return jsonify({"status": "ok"}), 200
            send_whatsapp_message(phone, "Which Surah should your circle focus on? (1–114)")
            update_user_state(conn, phone, circle_state="awaiting_circle_surah")
            return jsonify({"status": "ok"}), 200

        # --- HANDLE CIRCLE SURAH INPUT ---
        if circle_state == "awaiting_circle_surah":
            if not raw_text.isdigit():
                send_whatsapp_message(phone, "❌ Please enter a valid Surah number (1–114).")
                return jsonify({"status": "ok"}), 200
            surah_num = int(raw_text)
            if not (1 <= surah_num <= 114):
                send_whatsapp_message(phone, "❌ Surah number must be between 1 and 114.")
                return jsonify({"status": "ok"}), 200

            # create circle
            code = create_circle(conn, phone, surah_num, 9)
            send_whatsapp_message(phone, f"✅ Circle created for Surah {surah_num}! Share this code: {code} (max 9 members).")
            update_user_state(conn, phone, circle_state=None,
                              circle_last_surah=surah_num, circle_last_ayah=1)
            return jsonify({"status": "ok"}), 200

        # --- FREE-TIER NUMBER GAME ---
        greetings = {"hi", "hello", "salam", "assalamu alaikum"}
        if lower in greetings:
            send_whatsapp_message(phone, "🌙 Assalamu Alaikum! Pick a number between 1 and 114 (Surah).")
            update_user_state(conn, phone, state="awaiting_surah")
            return jsonify({"status": "ok"}), 200

        # --- HANDLE SURAH & AYAH FOR FREE-TIER ---
        if state == "awaiting_surah":
            if not raw_text.isdigit():
                send_whatsapp_message(phone, "❌ Enter a valid Surah number.")
                return jsonify({"status": "ok"}), 200
            surah_num = int(raw_text)
            cur.execute("SELECT name, ayat_count FROM surah_meta WHERE surah=%s", (surah_num,))
            surah = cur.fetchone()
            if not surah:
                send_whatsapp_message(phone, "❌ Surah not found.")
                return jsonify({"status": "ok"}), 200
            send_whatsapp_message(phone,
                f"📖 Surah {surah_num}: {surah['name']} has {surah['ayat_count']} ayahs. Pick an ayah number.")
            update_user_state(conn, phone, state="awaiting_ayah", last_surah=surah_num, last_ayah=None)
            return jsonify({"status": "ok"}), 200

        if state == "awaiting_ayah":
            if not raw_text.isdigit():
                send_whatsapp_message(phone, "❌ Enter a valid Ayah number.")
                return jsonify({"status": "ok"}), 200

            ayah_num = int(raw_text)
            last_surah = user.get("last_surah")

            cur.execute("SELECT arabic, english, urdu FROM ayats WHERE surah=%s AND ayat=%s", (last_surah, ayah_num))
            ay = cur.fetchone()

            if not ay:
                send_whatsapp_message(phone, "❌ Ayah not found.")
                return jsonify({"status": "ok"}), 200

            # Include Urdu in reply
            arabic = ay["arabic"]
            english = ay.get("english", "")
            urdu = ay.get("urdu", "")

            msg = (
                f"📖 *Surah {last_surah}, Ayah {ayah_num}*\n\n"
                f"🕋 *Arabic:*\n{arabic}\n\n"
                f"🇬🇧 *English:*\n{english}\n\n"
                f"🇵🇰 *Urdu:*\n{urdu}\n\n"
                f"✨ Type 'N' for next ayah."
            )

            send_whatsapp_message(phone, msg)
            update_user_state(conn, phone, state="in_surah", last_ayah=ayah_num)
            return jsonify({"status": "ok"}), 200


        if state == "in_surah" and lower in ("n", "next"):
            last_surah = user.get("last_surah")
            last_ayah = user.get("last_ayah") or 0
            next_ayah = last_ayah + 1

            cur.execute("SELECT arabic, english, urdu FROM ayats WHERE surah=%s AND ayat=%s", (last_surah, next_ayah))
            ay = cur.fetchone()

            if not ay:
                send_whatsapp_message(phone, "✅ You've reached the end of this Surah.")
                return jsonify({"status": "ok"}), 200

            arabic = ay["arabic"]
            english = ay.get("english", "")
            urdu = ay.get("urdu", "")

            msg = (
                f"📖 *Surah {last_surah}, Ayah {next_ayah}*\n\n"
                f"🕋 *Arabic:*\n{arabic}\n\n"
                f"🇬🇧 *English:*\n{english}\n\n"
                f"🇵🇰 *Urdu:*\n{urdu}\n\n"
                f"✨ Type 'N' for next ayah."
            )

            send_whatsapp_message(phone, msg)
            update_user_state(conn, phone, last_ayah=next_ayah)
            return jsonify({"status": "ok"}), 200


        # --- FALLBACK ---
        send_whatsapp_message(phone, "🤔 I didn’t understand. Type 'hi' for number game, 'create' to create a circle, or 'circle' for your current circle ayah.")
        return jsonify({"status": "ok"}), 200

    except Exception as e:
        logging.exception("Error processing webhook")
        return "Server Error", 500
    finally:
        cur.close()
        conn.close()

# ---------------- Remove member in circle ----------------

@app.route("/circle_remove_member", methods=["POST"])
def circle_remove_member():
    data = request.json or {}
    phone = normalize_phone(data.get("phone"))
    code = data.get("circle_code")
    remove_phone = normalize_phone(data.get("remove_phone"))

    if not phone or not code or not remove_phone:
        return jsonify({"error": "missing parameters"}), 400

    conn = get_db()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        # check if requester is owner
        cur.execute("SELECT owner_phone FROM circles WHERE code=%s", (code,))
        c = cur.fetchone()
        if not c:
            return jsonify({"error": "circle_not_found"}), 404
        if c["owner_phone"] != phone:
            return jsonify({"error": "not_owner"}), 403

        # remove member
        cur.execute("DELETE FROM circle_members WHERE circle_code=%s AND phone=%s", (code, remove_phone))
        conn.commit()
        return jsonify({"ok": True, "removed": remove_phone}), 200
    finally:
        conn.close()


@app.route("/create_user", methods=["POST"])
def create_user():
    data = request.json or {}
    phone = normalize_phone(data.get("phone", ""))
    is_paid = bool(int(data.get("is_paid", 0)))
    if not phone:
        return jsonify({"error": "phone required"}), 400
    conn = get_db()
    try:
        create_user_if_missing(conn, phone, is_paid=is_paid)
        return jsonify({"ok": True}), 200
    except Exception:
        logging.exception("create_user failed")
        return jsonify({"error": "create_user_failed"}), 500
    finally:
        conn.close()


        # ------------------ Paddle Webhook ------------------
@app.route("/paddle-webhook", methods=["POST"])
def paddle_webhook():
    import json

    data = request.get_json(force=True)
    print("🔍 Paddle Billing Payload:", json.dumps(data, indent=2))

    event = data.get("event_type", "").lower()
    payload = data.get("data", {})
    custom_data = payload.get("custom_data", {})
    phone = custom_data.get("phone")

    if not phone:
        print("⚠️ No phone found in custom_data:", custom_data)
        return jsonify({"status": "ignored"}), 200

    print(f"📩 Paddle Billing event: {event} for {phone}")

    conn = get_db()
    cur = conn.cursor()
    try:
        if event in ("transaction.completed", "subscription.created", "subscription.updated"):
            cur.execute("UPDATE users SET is_paid = TRUE WHERE phone = %s", (phone,))
            print(f"✅ {phone} marked as paid.")
        elif event in ("subscription.canceled", "subscription.paused"):
            cur.execute("UPDATE users SET is_paid = FALSE WHERE phone = %s", (phone,))
            print(f"⚠️ {phone} marked as unpaid.")
        else:
            print(f"ℹ️ Ignored event: {event}")

        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"❌ DB update failed: {e}")
    finally:
        cur.close()
        conn.close()

    return jsonify({"status": "ok"}), 200




# ---------------- run app ---------------------
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
