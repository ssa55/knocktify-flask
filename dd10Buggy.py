# app.py
import os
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
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "YOUR_ACCESS_TOKEN")
PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_ID", "YOUR_PHONE_NUMBER_ID")
WHATSAPP_VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN", "pickuptime")
ADMIN_TOKEN = os.environ.get("POPULATE_QURAN_TOKEN", "please-change-me")

# configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ---------------- db utils --------------------
def get_db():
    return psycopg2.connect(DB_URL)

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
    """Send a simple text message via the configured WhatsApp Cloud API."""
    url = f"https://graph.facebook.com/v20.0/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    payload = {
        "messaging_product": "whatsapp",
        "to": to_number,
        "type": "text",
        "text": {"body": text}
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=10)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        logging.exception("WhatsApp send failed")
        return {"error": str(e), "response": getattr(e, "response", None)}

def mock_audio_score(audio_bytes: bytes) -> float:
    """Mock audio scoring. Replace with real STT + similarity check in production."""
    return float(random.randint(45, 98))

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
            updates.append("state=%s"); params.append(state)
        if last_surah is not None:
            updates.append("last_surah=%s"); params.append(last_surah)
        if last_ayah is not None:
            updates.append("last_ajah=%s"); params.append(last_ayah) if False else None  # no-op, keep structure
        # Note: keep using last_surah/last_ayah naming consistent with DB: use last_surah/last_ayah keys below
        if circle_state is not None:
            updates.append("circle_state=%s"); params.append(circle_state)
        if circle_last_surah is not None:
            updates.append("circle_last_surah=%s"); params.append(circle_last_surah)
        if circle_last_ayah is not None:
            updates.append("circle_last_ayah=%s"); params.append(circle_last_ayah)

        if updates:
            q = "UPDATE users SET " + ", ".join(updates) + ", last_updated=NOW() WHERE phone=%s"
            params.append(phone)
            cur.execute(q, tuple(params))
            conn.commit()
    finally:
        cur.close()

# ---------------- Circle helpers ----------------

def create_circle(conn, owner_phone, surah, max_members, name):
    """Create a new circle identified by its name. Raises ValueError on conflicts."""
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        # owner may not already own a circle
        cur.execute("SELECT 1 FROM circles WHERE owner_phone = %s", (owner_phone,))
        if cur.fetchone():
            raise ValueError("User already owns a circle.")

        # name must be unique
        cur.execute("SELECT 1 FROM circles WHERE name = %s", (name,))
        if cur.fetchone():
            raise ValueError("Circle name already exists.")

        cur.execute("""
            INSERT INTO circles (name, owner_phone, surah, max_members, current_ayah, created_at)
            VALUES (%s, %s, %s, %s, %s, NOW())
        """, (name, owner_phone, surah, max_members, 1))

        cur.execute("""
            INSERT INTO circle_members (circle_name, phone, joined_at, points, submitted)
            VALUES (%s, %s, NOW(), 0, FALSE)
        """, (name, owner_phone))

        conn.commit()
        logging.info("Circle '%s' created by %s", name, owner_phone)
        return name
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()

def find_user_circle(conn, phone):
    """Return the circle the user currently belongs to (owner or member)."""
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("""
            SELECT c.*
            FROM circles c
            JOIN circle_members m ON c.name = m.circle_name
            WHERE m.phone = %s
            LIMIT 1
        """, (phone,))
        return cur.fetchone()
    finally:
        cur.close()

def find_circle_by_name(conn, name):
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT * FROM circles WHERE name = %s", (name,))
        return cur.fetchone()
    finally:
        cur.close()

def join_circle(conn, circle_name, phone):
    """Join a circle by name. Returns dict with ok/error/message."""
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        circle_name = circle_name.strip().lower()
        cur.execute("SELECT * FROM circles WHERE name = %s", (circle_name,))
        circle = cur.fetchone()
        if not circle:
            return {"error": "circle_not_found"}

        # check if user already belongs to a circle
        cur.execute("""
            SELECT c.name
            FROM circles c
            JOIN circle_members m ON c.name = m.circle_name
            WHERE m.phone = %s
        """, (phone,))
        if cur.fetchone():
            return {"error": "already_in_circle"}

        # check capacity
        cur.execute("SELECT COUNT(*) as c FROM circle_members WHERE circle_name = %s", (circle_name,))
        count = cur.fetchone()["c"]
        if count >= circle["max_members"]:
            return {"error": "circle_full"}

        cur.execute("""
            INSERT INTO circle_members (circle_name, phone, joined_at, points, submitted)
            VALUES (%s, %s, NOW(), 0, FALSE)
        """, (circle_name, phone))
        conn.commit()
        return {"ok": True}
    except Exception as e:
        conn.rollback()
        logging.exception("join_circle failed")
        return {"error": str(e)}
    finally:
        cur.close()

def record_circle_submission(conn, circle_name, phone, score):
    """
    Marks user submission by circle_name. Returns dict with ok / error, points_awarded and updated counts.
    """
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        # check membership
        cur.execute("SELECT * FROM circle_members WHERE circle_name=%s AND phone=%s", (circle_name, phone))
        m = cur.fetchone()
        if not m:
            return {"error": "not_member"}
        already = bool(m.get("submitted"))
        awarded = 0

        if score >= 70 and not already:
            cur.execute("""
                UPDATE circle_members
                SET points = points + 5, submitted = TRUE, last_submission_at = NOW()
                WHERE circle_name=%s AND phone=%s
            """, (circle_name, phone))
            awarded = 5
        elif not already:
            cur.execute("""
                UPDATE circle_members
                SET submitted = TRUE, last_submission_at = NOW()
                WHERE circle_name=%s AND phone=%s
            """, (circle_name, phone))

        # compute counts
        cur.execute("SELECT COUNT(*) as total FROM circle_members WHERE circle_name=%s", (circle_name,))
        total = cur.fetchone()["total"]
        cur.execute("SELECT COUNT(*) as submitted_count FROM circle_members WHERE circle_name=%s AND submitted=TRUE", (circle_name,))
        submitted_count = cur.fetchone()["submitted_count"]

        # If everyone submitted -> advance ayah and reset submitted flags
        if submitted_count >= total and total > 0:
            cur.execute("UPDATE circles SET current_ayah = current_ayah + 1 WHERE name=%s", (circle_name,))
            cur.execute("UPDATE circle_members SET submitted = FALSE WHERE circle_name=%s", (circle_name,))
            submitted_count = 0

        conn.commit()
        return {"ok": True, "points_awarded": awarded, "score": score, "submitted_count": submitted_count, "total": total}
    except Exception:
        conn.rollback()
        logging.exception("record_circle_submission failed")
        return {"error": "db_error"}
    finally:
        cur.close()

def get_circle_for_user(conn, phone):
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("""
            SELECT c.*
            FROM circle_members cm
            JOIN circles c ON c.name = cm.circle_name
            WHERE cm.phone = %s
            LIMIT 1
        """, (phone,))
        return cur.fetchone()
    finally:
        cur.close()

# ---------------- WhatsApp webhook (main bot logic) ----------------
@app.route("/whatsapp_webhook", methods=["GET", "POST"])
def whatsapp_webhook():
    # verification handshake for GET
    if request.method == "GET":
        mode = request.args.get("hub.mode")
        token = request.args.get("hub.verify_token")
        challenge = request.args.get("hub.challenge")
        if mode == "subscribe" and token == WHATSAPP_VERIFY_TOKEN:
            return challenge, 200
        return "Forbidden", 403

    # parse incoming JSON
    try:
        payload = request.get_json(force=True)
    except Exception:
        return "Bad Request", 400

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
    cur = None
    try:
        # dedupe
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT 1 FROM processed_messages WHERE msg_id=%s", (msg_id,))
        if cur.fetchone():
            return jsonify({"status": "duplicate"}), 200
        cur.execute("INSERT INTO processed_messages (msg_id, received_at) VALUES (%s,NOW())", (msg_id,))
        conn.commit()

        # ensure user exists
        create_user_if_missing(conn, phone, is_paid=False)
        user = get_user(conn, phone)
        state = user.get("state")
        circle_state = user.get("circle_state")
        is_paid = bool(user.get("is_paid"))

        # audio handling
        if is_audio:
            circle = get_circle_for_user(conn, phone)
            if not circle:
                send_whatsapp_message(phone, "❌ You are not in any circle. Join one with: join <circle_name>")
                return jsonify({"status": "ok"}), 200

            # NOTE: in production fetch actual media bytes from WhatsApp and score them
            audio_bytes = b"FAKE"
            score = mock_audio_score(audio_bytes)

            res = record_circle_submission(conn, circle["name"], phone, score)
            if res.get("error"):
                send_whatsapp_message(phone, "Submission error: " + res["error"])
                return jsonify({"status": "ok"}), 200

            submitted_count = res.get("submitted_count", 0)
            total = res.get("total", 1)
            points_awarded = res.get("points_awarded", 0)
            if points_awarded > 0:
                send_whatsapp_message(phone, f"✅ Audio scored {int(score)}%. +{points_awarded} points awarded! ({submitted_count}/{total} completed)")
            else:
                send_whatsapp_message(phone, f"🔊 Audio scored {int(score)}%. ({submitted_count}/{total} completed) — threshold for points is 70%.")
            return jsonify({"status": "ok"}), 200

        # command parsing
        tokens = (raw_text or "").strip().split()
        cmd = tokens[0].lower() if tokens else ""

        # ---------- CREATE ----------
        if cmd == "create":
            if not is_paid:
                send_whatsapp_message(phone, "⚠️ Circle creation is a paid feature. Upgrade to create one.")
                return jsonify({"status": "ok"}), 200

            if len(tokens) < 2:
                send_whatsapp_message(phone, "❌ Usage: create <circle_name> [surah_number]. Example: create mycircle 2")
                return jsonify({"status": "ok"}), 200

            circle_name = tokens[1].strip().lower()
            surah_num = 1
            if len(tokens) >= 3 and tokens[2].isdigit():
                surah_num = int(tokens[2])
                if not (1 <= surah_num <= 114):
                    send_whatsapp_message(phone, "❌ Surah number must be 1–114.")
                    return jsonify({"status": "ok"}), 200

            # ensure user not already in a circle
            existing_circle = find_user_circle(conn, phone)
            if existing_circle:
                send_whatsapp_message(phone, f"⚠️ You are already part of the circle '{existing_circle['name']}'. Please quit it first.")
                return jsonify({"status": "ok"}), 200

            # attempt create
            try:
                create_circle(conn, phone, surah_num, 9, name=circle_name)
            except ValueError as e:
                send_whatsapp_message(phone, "❌ " + str(e))
                return jsonify({"status": "ok"}), 200
            except Exception:
                logging.exception("create circle failed")
                send_whatsapp_message(phone, "❌ Failed to create circle. Contact admin.")
                return jsonify({"status": "ok"}), 200

            update_user_state(conn, phone, circle_state=None, circle_last_surah=surah_num, circle_last_ayah=1)
            send_whatsapp_message(phone, f"🌸 Circle created!\nName: {circle_name}\nFocus Surah: {surah_num}\nShare this name so others can join: join {circle_name}")
            return jsonify({"status": "ok"}), 200

        # ---------- JOIN ----------
        if cmd == "join":
            if len(tokens) < 2:
                send_whatsapp_message(phone, "❌ Usage: join <circle_name>")
                return jsonify({"status": "ok"}), 200

            circle_name = tokens[1].strip().lower()
            circle = find_circle_by_name(conn, circle_name)
            if not circle:
                send_whatsapp_message(phone, f"❌ No circle found with the name '{circle_name}'.")
                return jsonify({"status": "ok"}), 200

            existing_circle = find_user_circle(conn, phone)
            if existing_circle:
                send_whatsapp_message(phone, f"⚠️ You are already part of the circle '{existing_circle['name']}'. Please quit it first.")
                return jsonify({"status": "ok"}), 200

            # capacity check & add
            res = join_circle(conn, circle_name, phone)
            if res.get("error"):
                if res["error"] == "circle_full":
                    send_whatsapp_message(phone, f"🚫 The circle '{circle_name}' is full.")
                elif res["error"] == "already_in_circle":
                    send_whatsapp_message(phone, "⚠️ You are already in a circle.")
                else:
                    send_whatsapp_message(phone, "❌ " + res["error"])
                return jsonify({"status": "ok"}), 200

            update_user_state(conn, phone, circle_state="in_circle", circle_last_surah=circle["surah"], circle_last_ayah=circle["current_ayah"])
            send_whatsapp_message(phone, f"🌙 You’ve joined '{circle_name}'! Current Surah: {circle['surah']} — Ayah {circle['current_ayah']}")
            return jsonify({"status": "ok"}), 200

        # ---------- GET CURRENT CIRCLE AYAH ----------
        if cmd == "circle":
            circle = get_circle_for_user(conn, phone)
            if not circle:
                send_whatsapp_message(phone, "📿 You are not part of any circle.\nCreate one with: create <name> [surah] (paid) or join <name>.")
                return jsonify({"status": "ok"}), 200

            cur = conn.cursor(cursor_factory=RealDictCursor)
            surah_num = circle.get("surah") or 1
            current_ayah = circle.get("current_ayah") or 1

            cur.execute("SELECT name, ayat_count FROM surah_meta WHERE surah=%s", (surah_num,))
            sm = cur.fetchone()
            surah_name = sm["name"] if sm else f"Surah {surah_num}"
            ayat_count = sm["ayat_count"] if sm and sm.get("ayat_count") else None

            cur.execute("SELECT arabic, english, urdu FROM ayats WHERE surah=%s AND ayat=%s", (surah_num, current_ayah))
            ay = cur.fetchone()
            cur.close()

            if ay:
                arabic = ay.get("arabic", "")
                english = ay.get("english", "")
                urdu = ay.get("urdu", "")
                msg = (
                    f"📖 Circle: {circle['name']}\n"
                    f"Surah {surah_num}: {surah_name} — Ayah {current_ayah}/{ayat_count or '?'}\n\n"
                    f"{arabic}\n\n"
                    f"🇬🇧 {english}\n\n"
                    f"🇵🇰 {urdu}\n\n"
                    f"🎙️ Send your audio to submit your recitation and earn points."
                )
                send_whatsapp_message(phone, msg)
            else:
                send_whatsapp_message(phone, f"⚠️ Ayah {current_ayah} from Surah {surah_num} not found in database. Please contact admin.")

            update_user_state(conn, phone, circle_last_surah=surah_num, circle_last_ayah=current_ayah)
            return jsonify({"status": "ok"}), 200

        # ---------- QUIT (leave) ----------
        if cmd == "quit":
            circle = find_user_circle(conn, phone)
            if not circle:
                send_whatsapp_message(phone, "❌ You are not in any circle.")
                return jsonify({"status": "ok"}), 200

            circle_name = circle["name"]
            owner_phone = circle["owner_phone"]

            cur = conn.cursor()
            try:
                # delete membership row
                cur.execute("DELETE FROM circle_members WHERE circle_name=%s AND phone=%s", (circle_name, phone))
                # if owner quits we delete the whole circle (and cascade will remove members)
                if owner_phone == phone:
                    cur.execute("DELETE FROM circles WHERE name=%s", (circle_name,))
                    send_whatsapp_message(phone, f"👋 You left and deleted your circle '{circle_name}'.")
                else:
                    send_whatsapp_message(phone, f"👋 You left the circle '{circle_name}'.")
                conn.commit()
            except Exception:
                conn.rollback()
                logging.exception("quit failed")
                send_whatsapp_message(phone, "❌ Failed to leave circle. Contact admin.")
            finally:
                cur.close()

            # clear user's circle-related state
            update_user_state(conn, phone, circle_state=None, circle_last_surah=None, circle_last_ayah=None)
            return jsonify({"status": "ok"}), 200

        # ---------- REMOVE user (owner-only) ----------
        # Usage: remove <phone_number>
        if cmd == "remove":
            if len(tokens) < 2:
                send_whatsapp_message(phone, "❌ Usage: remove <phone>")
                return jsonify({"status": "ok"}), 200

            target_raw = tokens[1].strip()
            remove_phone = normalize_phone(target_raw)
            # check requester owns a circle
            cur = conn.cursor(cursor_factory=RealDictCursor)
            cur.execute("SELECT name, owner_phone FROM circles WHERE owner_phone=%s LIMIT 1", (phone,))
            c = cur.fetchone()
            if not c:
                send_whatsapp_message(phone, "❌ You don't own any circle.")
                cur.close()
                return jsonify({"status": "ok"}), 200

            circle_name = c["name"]
            # cannot remove owner via this command
            if remove_phone == phone:
                send_whatsapp_message(phone, "❌ You cannot remove yourself with 'remove'. Use 'quit' to leave (and delete) instead.")
                cur.close()
                return jsonify({"status": "ok"}), 200

            # delete member
            try:
                cur.execute("DELETE FROM circle_members WHERE circle_name=%s AND phone=%s", (circle_name, remove_phone))
                conn.commit()
                send_whatsapp_message(phone, f"✅ Removed {remove_phone} from '{circle_name}'.")
            except Exception:
                conn.rollback()
                logging.exception("remove member failed")
                send_whatsapp_message(phone, "❌ Failed to remove member. Contact admin.")
            finally:
                cur.close()
            return jsonify({"status": "ok"}), 200

        # ---------- GREETINGS / number game ----------
        greetings = {"hi", "hello", "salam", "assalamu alaikum"}
        if lower in greetings:
            # reset only number-game states (keep circle_*)
            update_user_state(conn, phone, state=None, last_surah=None, last_ayah=None)
            send_whatsapp_message(phone, "🌙 Assalamu Alaikum! Pick a number between 1 and 114 (Surah).")
            update_user_state(conn, phone, state="awaiting_surah")
            return jsonify({"status": "ok"}), 200

        # ---------- OWNER restart flow (owner can restart surah after a circle completes) ----------
        if circle_state == "awaiting_owner_new_surah" and raw_text.isdigit():
            new_surah = int(raw_text)
            if not (1 <= new_surah <= 114):
                send_whatsapp_message(phone, "❌ Surah number must be 1–114.")
                update_user_state(conn, phone, circle_state=None)
                return jsonify({"status": "ok"}), 200

            # find owner's circle
            cur = conn.cursor()
            cur.execute("SELECT name FROM circles WHERE owner_phone=%s LIMIT 1", (phone,))
            c = cur.fetchone()
            if not c:
                send_whatsapp_message(phone, "⚠️ You don't own any circle.")
                update_user_state(conn, phone, circle_state=None)
                cur.close()
                return jsonify({"status": "ok"}), 200
            circle_name = c["name"]
            # set new surah and reset current_ayah to 1
            cur.execute("UPDATE circles SET surah=%s, current_ayah=1 WHERE name=%s", (new_surah, circle_name))
            cur.execute("UPDATE circle_members SET submitted=FALSE WHERE circle_name=%s", (circle_name,))
            conn.commit()
            cur.close()
            update_user_state(conn, phone, circle_state=None)
            send_whatsapp_message(phone, f"✅ Circle restarted with Surah {new_surah}. Members can now submit again by sending 'circle' then audio.")
            return jsonify({"status": "ok"}), 200

        # ---------- NUMBER GAME: awaiting_surah ----------
        if state == "awaiting_surah":
            if not raw_text.isdigit():
                send_whatsapp_message(phone, "❌ Enter a valid Surah number (1–114).")
                return jsonify({"status": "ok"}), 200
            surah_num = int(raw_text)
            cur = conn.cursor()
            cur.execute("SELECT name, ayat_count FROM surah_meta WHERE surah=%s", (surah_num,))
            surah = cur.fetchone()
            cur.close()
            if not surah:
                send_whatsapp_message(phone, "❌ Surah not found.")
                return jsonify({"status": "ok"}), 200
            send_whatsapp_message(phone, f"📖 Surah {surah_num}: {surah['name']} has {surah['ayat_count']} ayahs. Pick an ayah number.")
            update_user_state(conn, phone, state="awaiting_ayah", last_surah=surah_num, last_ayah=None)
            return jsonify({"status": "ok"}), 200

        # ---------- NUMBER GAME: awaiting_ayah ----------
        if state == "awaiting_ayah":
            if not raw_text.isdigit():
                send_whatsapp_message(phone, "❌ Enter a valid Ayah number.")
                return jsonify({"status": "ok"}), 200
            ayah_num = int(raw_text)
            last_surah = user.get("last_surah")
            cur = conn.cursor()
            cur.execute("SELECT arabic, english, urdu FROM ayats WHERE surah=%s AND ayat=%s", (last_surah, ayah_num))
            ay = cur.fetchone()
            cur.close()
            if not ay:
                send_whatsapp_message(phone, "❌ Ayah not found.")
                return jsonify({"status": "ok"}), 200
            msg = (f"📖 Surah {last_surah}, Ayah {ayah_num}\n\n{ay['arabic']}\n\n{ay.get('english','')}\n\n{ay.get('urdu','')}\n\n✨ Type 'N' for next ayah.")
            send_whatsapp_message(phone, msg)
            update_user_state(conn, phone, state="in_surah", last_ayah=ayah_num)
            return jsonify({"status": "ok"}), 200

        # ---------- NUMBER GAME: in_surah next ----------
        if state == "in_surah" and lower in ("n", "next"):
            last_surah = user.get("last_surah")
            last_ayah = user.get("last_ayah") or 0
            next_ayah = last_ayah + 1
            cur = conn.cursor()
            cur.execute("SELECT arabic, english, urdu FROM ayats WHERE surah=%s AND ayat=%s", (last_surah, next_ayah))
            ay = cur.fetchone()
            cur.close()
            if not ay:
                send_whatsapp_message(phone, "✅ Surah finished! Type 'hi' to start a new number game.")
                update_user_state(conn, phone, state=None, last_surah=None, last_ayah=None)
                return jsonify({"status": "ok"}), 200
            msg = (f"📖 Surah {last_surah}, Ayah {next_ayah}\n\n{ay['arabic']}\n\n{ay.get('english','')}\n\n{ay.get('urdu','')}\n\n✨ Type 'N' for next ayah.")
            send_whatsapp_message(phone, msg)
            update_user_state(conn, phone, last_ayah=next_ayah)
            return jsonify({"status": "ok"}), 200

        # fallback
        send_whatsapp_message(phone, "🤔 I didn’t understand. Type 'hi' for number game, 'create <name>' to create a circle (paid), 'join <name>' to join or 'circle' to see current circle ayah.")
        return jsonify({"status": "ok"}), 200

    except Exception:
        logging.exception("Error processing webhook")
        return "Server Error", 500
    finally:
        if cur:
            cur.close()
        conn.close()

# ---------------- Remove member in circle (API) ----------------
@app.route("/circle_remove_member", methods=["POST"])
def circle_remove_member():
    """
    Expects JSON:
      { "phone": "<requester_phone>", "circle_name": "<circle_name>", "remove_phone": "<phone-to-remove>" }
    Requester must be the owner of the circle.
    """
    data = request.json or {}
    phone = normalize_phone(data.get("phone"))
    circle_name = data.get("circle_name")
    remove_phone = normalize_phone(data.get("remove_phone"))

    if not phone or not circle_name or not remove_phone:
        return jsonify({"error": "missing parameters"}), 400

    conn = get_db()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT owner_phone FROM circles WHERE name=%s", (circle_name,))
        c = cur.fetchone()
        if not c:
            return jsonify({"error": "circle_not_found"}), 404
        if c["owner_phone"] != phone:
            return jsonify({"error": "not_owner"}), 403

        cur.execute("DELETE FROM circle_members WHERE circle_name=%s AND phone=%s", (circle_name, remove_phone))
        conn.commit()
        return jsonify({"ok": True, "removed": remove_phone}), 200
    finally:
        cur.close()
        conn.close()

# ---------------- Paddle Webhook ----------------
@app.route("/paddle_webhook", methods=["POST"])
def paddle_webhook():
    """
    Expects Paddle payload where payload['data']['custom_data']['phone'] contains the user's phone.
    Marks user as paid (users.is_paid = TRUE) and notifies them via WhatsApp.
    """
    import json
    data = request.get_json(force=True)
    logging.info("Paddle payload: %s", data)
    event = data.get("event_type", "").lower()
    payload = data.get("data", {})
    custom_data = payload.get("custom_data", {}) or {}
    phone = custom_data.get("phone")
    if not phone:
        logging.warning("Paddle payload missing phone in custom_data")
        return jsonify({"status": "ignored"}), 200

    phone = normalize_phone(phone)
    conn = get_db()
    try:
        cur = conn.cursor()
        if event in ("transaction.completed", "subscription.created", "subscription.updated"):
            cur.execute("UPDATE users SET is_paid = TRUE WHERE phone = %s", (phone,))
            conn.commit()
            send_whatsapp_message(phone, "✅ Payment received — your account is now upgraded for paid features.")
            logging.info("Marked %s as paid", phone)
        elif event in ("subscription.canceled", "subscription.paused"):
            cur.execute("UPDATE users SET is_paid = FALSE WHERE phone = %s", (phone,))
            conn.commit()
            send_whatsapp_message(phone, "⚠️ Your subscription has been cancelled/paused.")
            logging.info("Marked %s as unpaid", phone)
        else:
            logging.info("Paddle event ignored: %s", event)
    except Exception:
        conn.rollback()
        logging.exception("Paddle webhook processing failed")
    finally:
        cur.close()
        conn.close()

    return jsonify({"status": "ok"}), 200

# ---------------- run app ---------------------
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
