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
        resp = requests.post(url, headers=headers, json=payload, timeout=10)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        return {"error": str(e), "response": getattr(e, "response", None)}

def mock_audio_score(audio_bytes: bytes) -> float:
    """Mock audio scoring. Replace with real STT + similarity check."""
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
            updates.append("last_ayah=%s"); params.append(last_ayah)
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
def create_circle(conn, owner_phone, surah, max_members, name=None):
    code = str(uuid.uuid4())[:8]
    cur = conn.cursor()
    try:
        # basic insert (schema expected to have code, owner_phone, surah, max_members)
        cur.execute("INSERT INTO circles (code, owner_phone, surah, max_members, created_at) VALUES (%s,%s,%s,%s,NOW())",
                    (code, owner_phone, surah, max_members))
        # try to set the name column if it exists
        if name:
            try:
                cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='circles' AND column_name='name'")
                if cur.fetchone():
                    cur.execute("UPDATE circles SET name=%s WHERE code=%s", (name, code))
            except Exception:
                # ignore if name column doesn't exist
                pass
        # insert owner into members
        cur.execute("INSERT INTO circle_members (circle_code, phone, joined_at, points, submitted) VALUES (%s,%s,NOW(),0,FALSE)",
                    (code, owner_phone))
        conn.commit()
        return code
    finally:
        cur.close()

def find_circle_by_name_or_code(conn, identifier):
    """Find circle row by exact code or by name (if available). Returns dict or None."""
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        # try code first
        cur.execute("SELECT * FROM circles WHERE code=%s", (identifier,))
        row = cur.fetchone()
        if row:
            return row
        # otherwise try name column (if exists)
        cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='circles' AND column_name='name'")
        if cur.fetchone():
            cur.execute("SELECT * FROM circles WHERE name=%s", (identifier,))
            return cur.fetchone()
        return None
    finally:
        cur.close()

def join_circle_by_identifier(conn, identifier, phone):
    circle = find_circle_by_name_or_code(conn, identifier)
    if not circle:
        return {"error": "circle_not_found"}
    code = circle["code"]
    return join_circle(conn, code, phone)

def join_circle(conn, code, phone):
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT * FROM circles WHERE code=%s", (code,))
        circle = cur.fetchone()
        if not circle:
            return {"error": "circle_not_found"}
        cur.execute("SELECT 1 FROM circle_members WHERE circle_code=%s AND phone=%s", (code, phone))
        if cur.fetchone():
            return {"ok": True, "message": "already_joined"}
        cur.execute("SELECT count(*) as c FROM circle_members WHERE circle_code=%s", (code,))
        c = cur.fetchone()["c"]
        if c >= circle["max_members"]:
            return {"error": "circle_full"}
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
    """
    Marks user submission. Returns dict with ok / error, points_awarded and updated counts.
    Also returns (submitted_count, total_count) so caller can report X/Y completed.
    """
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
                SET points = points + 5, submitted = TRUE, last_submission_at = NOW()
                WHERE circle_code=%s AND phone=%s
            """, (code, phone))
            awarded = 5
        elif not already:
            # mark submitted even if below threshold - we treat "submitted" as "completed attempt"
            cur.execute("""
                UPDATE circle_members
                SET submitted = TRUE, last_submission_at = NOW()
                WHERE circle_code=%s AND phone=%s
            """, (code, phone))

        # compute counts
        cur.execute("SELECT COUNT(*) as total FROM circle_members WHERE circle_code=%s", (code,))
        total = cur.fetchone()["total"]
        cur.execute("SELECT COUNT(*) as submitted_count FROM circle_members WHERE circle_code=%s AND submitted=TRUE", (code,))
        submitted_count = cur.fetchone()["submitted_count"]

        # If everyone submitted -> advance ayah and reset submitted flags
        if submitted_count >= total and total > 0:
            # increment current_ayah
            cur.execute("UPDATE circles SET current_ayah = current_ayah + 1 WHERE code=%s", (code,))
            # reset submitted flags
            cur.execute("UPDATE circle_members SET submitted = FALSE WHERE circle_code=%s", (code,))
            # recompute - now zero submitted
            submitted_count = 0

        conn.commit()
        return {"ok": True, "points_awarded": awarded, "score": score, "submitted_count": submitted_count, "total": total}
    finally:
        cur.close()

def get_circle_for_user(conn, phone):
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("""
            SELECT c.*
            FROM circle_members cm
            JOIN circles c ON c.code = cm.circle_code
            WHERE cm.phone = %s
            LIMIT 1
        """, (phone,))
        return cur.fetchone()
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
    cur = None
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

        # ---------------- Audio submission handling ----------------
        if is_audio:
            # audio only relevant if user is part of a circle
            circle = get_circle_for_user(conn, phone)
            if not circle:
                send_whatsapp_message(phone, "❌ You are not in any circle. Join one with: join <circle_name_or_code>")
                return jsonify({"status": "ok"}), 200

            # For demo we don't fetch actual audio bytes from WhatsApp — replace with real logic if needed
            audio_bytes = b"FAKE"
            score = mock_audio_score(audio_bytes)

            res = record_circle_submission(conn, circle["code"], phone, score)
            if res.get("error"):
                send_whatsapp_message(phone, "Submission error: " + res["error"])
                return jsonify({"status": "ok"}), 200

            # respond with score and progress count (no broadcast)
            submitted_count = res.get("submitted_count", 0)
            total = res.get("total", 1)
            points_awarded = res.get("points_awarded", 0)
            if points_awarded > 0:
                send_whatsapp_message(phone, f"✅ Audio scored {int(score)}%. +{points_awarded} points awarded! ({submitted_count}/{total} completed)")
            else:
                send_whatsapp_message(phone, f"🔊 Audio scored {int(score)}%. ({submitted_count}/{total} completed) — threshold for points is 70%.")

            return jsonify({"status": "ok"}), 200

        # ---------------- Commands parsing rules ----------------
        # Priority order:
        # 1) create <name> [surah]  --> create circle (paid only)
        # 2) join <name_or_code>    --> join circle
        # 3) circle                 --> show current circle ayah (for members)
        # 4) hi / hello / salam     --> NUMBER GAME (reset states)
        # 5) owner restarting surah after completion (if owner replying with a number when allowed)
        # 6) number game: awaiting_surah / awaiting_ayah / in_surah flows

        # normalize tokens
        tokens = (raw_text or "").strip().split()
        cmd = tokens[0].lower() if tokens else ""

        # ---------- CREATE circle ----------
        # command form: create <circle_name> [surah_number]
        if cmd == "create":
            # only for paid users
            if not is_paid:
                send_whatsapp_message(phone, "⚠️ Circle creation is a paid feature. Upgrade to create one.")
                return jsonify({"status": "ok"}), 200

            if len(tokens) < 2:
                send_whatsapp_message(phone, "❌ Usage: create <circle_name> [surah_number]. Example: create mycircle 2")
                return jsonify({"status": "ok"}), 200

            circle_name = tokens[1]
            # optional surah
            surah_num = 1
            if len(tokens) >= 3 and tokens[2].isdigit():
                surah_num = int(tokens[2])
                if not (1 <= surah_num <= 114):
                    send_whatsapp_message(phone, "❌ Surah number must be 1–114.")
                    return jsonify({"status": "ok"}), 200

            # check if owner already has a circle with same name or code
            existing = find_circle_by_name_or_code(conn, circle_name)
            if existing:
                send_whatsapp_message(phone, f"⚠️ A circle with that name/code already exists ({existing['code']}). Try a different name.")
                return jsonify({"status": "ok"}), 200

            code = create_circle(conn, phone, surah_num, 9, name=circle_name)
            send_whatsapp_message(phone,
                                  f"🌸 Circle created!\nName: {circle_name}\nCode: {code}\nFocus Surah: {surah_num}\nShare this name or code so others can join: join {circle_name}")
            # no state change other than storing circle last surah for owner
            update_user_state(conn, phone, circle_state=None, circle_last_surah=surah_num, circle_last_ayah=1)
            return jsonify({"status": "ok"}), 200

        # ---------- JOIN circle ----------
        # command: join <circle_name_or_code>
        if cmd == "join" and len(tokens) >= 2:
            identifier = tokens[1]
            res = join_circle_by_identifier(conn, identifier, phone)
            if res.get("error"):
                send_whatsapp_message(phone, "❌ " + res["error"])
            else:
                send_whatsapp_message(phone, f"✅ Joined circle {identifier}. Send 'circle' to see current Surah & Ayah.")
            return jsonify({"status": "ok"}), 200

        # ---------- GET CURRENT CIRCLE AYAH ----------
        if lower == "circle":
            circle = get_circle_for_user(conn, phone)
            if not circle:
                send_whatsapp_message(phone, "📿 You are not part of any circle. Create one with: create <name> [surah] (paid) or join <name>.")
                return jsonify({"status": "ok"}), 200

            # load surah meta and current ayah content
            surah_num = circle.get("surah") or 1
            current_ayah = circle.get("current_ayah") or 1

            # fetch surah name and ayat_count
            cur.execute("SELECT name, ayat_count FROM surah_meta WHERE surah=%s", (surah_num,))
            sm = cur.fetchone()
            surah_name = sm["name"] if sm else f"Surah {surah_num}"
            ayat_count = sm["ayat_count"] if sm and sm.get("ayat_count") else None

            # fetch ayah text if available
            cur.execute("SELECT arabic, english, urdu FROM ayats WHERE surah=%s AND ayat=%s", (surah_num, current_ayah))
            ay = cur.fetchone()

            if ay:
                arabic = ay.get("arabic", "")
                english = ay.get("english", "")
                urdu = ay.get("urdu", "")
                msg = (f"📖 Circle: {circle.get('name') or circle.get('code')}\n"
                       f"Surah {surah_num}: {surah_name} — Ayah {current_ayah}/{ayat_count or '?'}\n\n"
                       f"{arabic}\n\n"
                       f"🇬🇧 {english}\n\n"
                       f"🇵🇰 {urdu}\n\n"
                       f"🎙️ Send audio here to submit your recitation and earn points.")
                send_whatsapp_message(phone, msg)
            else:
                # missing ayah in DB
                send_whatsapp_message(phone, f"⚠️ Ayah {current_ayah} from Surah {surah_num} not found in DB. Contact admin.")
            # update user's circle_last_*
            update_user_state(conn, phone, circle_last_surah=surah_num, circle_last_ayah=current_ayah)
            return jsonify({"status": "ok"}), 200

        # ---------- GREETINGS (hi resets interactive state and starts number game) ----------
        greetings = {"hi", "hello", "salam", "assalamu alaikum"}
        if lower in greetings:
            # reset only the interactive states, not membership
            update_user_state(conn, phone, state=None, last_surah=None, last_ayah=None, circle_state=None)
            send_whatsapp_message(phone, "🌙 Assalamu Alaikum! Pick a number between 1 and 114 (Surah).")
            update_user_state(conn, phone, state="awaiting_surah")
            return jsonify({"status": "ok"}), 200

        # ---------- OWNER restart flow (owner can restart surah after a circle completes) ----------
        # Detect if user is owner of a circle and they were prompted earlier (we use circle_state to hold this)
        if circle_state == "awaiting_owner_new_surah" and raw_text.isdigit():
            new_surah = int(raw_text)
            if not (1 <= new_surah <= 114):
                send_whatsapp_message(phone, "❌ Surah number must be 1–114.")
                update_user_state(conn, phone, circle_state=None)
                return jsonify({"status": "ok"}), 200

            # find owner's circle
            cur.execute("SELECT code FROM circles WHERE owner_phone=%s LIMIT 1", (phone,))
            c = cur.fetchone()
            if not c:
                send_whatsapp_message(phone, "⚠️ You don't own any circle.")
                update_user_state(conn, phone, circle_state=None)
                return jsonify({"status": "ok"}), 200
            code = c["code"]
            # set new surah and reset current_ayah to 1
            cur.execute("UPDATE circles SET surah=%s, current_ayah=1 WHERE code=%s", (new_surah, code))
            # reset member submitted flags
            cur.execute("UPDATE circle_members SET submitted=FALSE WHERE circle_code=%s", (code,))
            conn.commit()
            update_user_state(conn, phone, circle_state=None)
            send_whatsapp_message(phone, f"✅ Circle restarted with Surah {new_surah}. Members can now submit again by sending 'circle' then audio.")
            return jsonify({"status": "ok"}), 200

        # ---------- NUMBER GAME: awaiting_surah ----------
        if state == "awaiting_surah":
            if not raw_text.isdigit():
                send_whatsapp_message(phone, "❌ Enter a valid Surah number (1–114).")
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

        # ---------- NUMBER GAME: awaiting_ayah ----------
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
            msg = (f"📖 Surah {last_surah}, Ayah {ayah_num}\n\n{ay['arabic']}\n\n{ay.get('english','')}\n\n{ay.get('urdu','')}\n\n✨ Type 'N' for next ayah.")
            send_whatsapp_message(phone, msg)
            update_user_state(conn, phone, state="in_surah", last_ayah=ayah_num)
            return jsonify({"status": "ok"}), 200

        # ---------- NUMBER GAME: in_surah next ----------
        if state == "in_surah" and lower in ("n", "next"):
            last_surah = user.get("last_surah")
            last_ayah = user.get("last_ayah") or 0
            next_ayah = last_ayah + 1
            cur.execute("SELECT arabic, english, urdu FROM ayats WHERE surah=%s AND ayat=%s", (last_surah, next_ayah))
            ay = cur.fetchone()
            if not ay:
                send_whatsapp_message(phone, "✅ Surah finished! Type 'hi' to start a new number game.")
                update_user_state(conn, phone, state=None, last_surah=None, last_ayah=None)
                return jsonify({"status": "ok"}), 200
            msg = (f"📖 Surah {last_surah}, Ayah {next_ayah}\n\n{ay['arabic']}\n\n{ay.get('english','')}\n\n{ay.get('urdu','')}\n\n✨ Type 'N' for next ayah.")
            send_whatsapp_message(phone, msg)
            update_user_state(conn, phone, last_ayah=next_ayah)
            return jsonify({"status": "ok"}), 200

        # ---------- FALLBACK ----------
        send_whatsapp_message(phone, "🤔 I didn’t understand. Type 'hi' for number game, 'create <name>' to create a circle (paid), 'join <name>' to join or 'circle' to see current circle ayah.")
        return jsonify({"status": "ok"}), 200

    except Exception as e:
        logging.exception("Error processing webhook")
        return "Server Error", 500
    finally:
        if cur:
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

# ------------------ Paddle Webhook (kept as requested) ------------------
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
