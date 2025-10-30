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

def create_circle(conn, owner_phone, surah, max_members, name):
    """Create a new circle identified by its name."""
    cur = conn.cursor()
    try:
        # check if owner already owns a circle
        cur.execute("SELECT 1 FROM circles WHERE owner_phone = %s", (owner_phone,))
        if cur.fetchone():
            raise ValueError("User already owns a circle.")

        # check if name already exists
        cur.execute("SELECT 1 FROM circles WHERE name = %s", (name,))
        if cur.fetchone():
            raise ValueError("Circle name already exists.")

        # insert the circle
        cur.execute("""
            INSERT INTO circles (name, owner_phone, surah, max_members, current_ayah, created_at)
            VALUES (%s, %s, %s, %s, %s, NOW())
        """, (name, owner_phone, surah, max_members, 1))

        # add the owner as first member
        cur.execute("""
            INSERT INTO circle_members (circle_name, phone, joined_at, points, submitted)
            VALUES (%s, %s, NOW(), 0, FALSE)
        """, (name, owner_phone))

        conn.commit()
        return name

    except (Exception, psycopg2.Error) as e:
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
        """, (phone,))
        return cur.fetchone()
    finally:
        cur.close()




def find_circle_by_name(conn, name):
    """Find a circle by its name. Returns a dict or None."""
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT * FROM circles WHERE name = %s", (name,))
        return cur.fetchone()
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


def record_circle_submission(conn, circle_name, phone, score):
    """
    Records a member's audio submission.
    - Updates points if score >= 70
    - Tracks submitted per ayah
    - Tracks ayahs_completed per member
    - Determines if user completed the surah
    - Determines if circle is finished (all members done)
    """
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        # --- fetch member ---
        cur.execute("SELECT * FROM circle_members WHERE circle_name=%s AND phone=%s", (circle_name, phone))
        m = cur.fetchone()
        if not m:
            return {"error": "not_member"}

        already = m["submitted"]
        awarded = 0

        # --- mark submission and points ---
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

        # --- increment per-member ayahs_completed if not already submitted for this ayah ---
        if not already:
            cur.execute("""
                UPDATE circle_members
                SET ayahs_completed = ayahs_completed + 1
                WHERE circle_name=%s AND phone=%s
            """, (circle_name, phone))

        # --- fetch updated progress ---
        cur.execute("SELECT ayahs_completed FROM circle_members WHERE circle_name=%s AND phone=%s", (circle_name, phone))
        ayahs_completed = cur.fetchone()["ayahs_completed"]

        # --- fetch circle info ---
        cur.execute("SELECT surah, current_ayah, owner_phone, surah_finished FROM circles WHERE name=%s", (circle_name,))
        circle = cur.fetchone()

        # --- total ayahs for this surah ---
        cur.execute("SELECT ayat_count FROM surah_meta WHERE surah=%s", (circle["surah"],))
        meta = cur.fetchone()
        ayat_count = meta["ayat_count"] if meta else 999

        # --- counts ---
        cur.execute("SELECT COUNT(*) AS total FROM circle_members WHERE circle_name=%s", (circle_name,))
        total = cur.fetchone()["total"]

        cur.execute("SELECT COUNT(*) AS submitted_count FROM circle_members WHERE circle_name=%s AND submitted=TRUE", (circle_name,))
        submitted_count = cur.fetchone()["submitted_count"]

        # --- determine user completion ---
        user_completed = ayahs_completed >= ayat_count

        # --- determine if all members finished the surah ---
        cur.execute("""
            SELECT COUNT(*) AS remaining
            FROM circle_members
            WHERE circle_name=%s AND ayahs_completed < %s
        """, (circle_name, ayat_count))
        remaining = cur.fetchone()["remaining"]
        surah_finished = remaining == 0

        # --- advance current ayah if everyone submitted current ayah and not last ayah ---
        is_last_ayah = circle["current_ayah"] >= ayat_count
        if submitted_count >= total and total > 0 and not is_last_ayah:
            cur.execute("UPDATE circles SET current_ayah = current_ayah + 1 WHERE name=%s", (circle_name,))
            cur.execute("UPDATE circle_members SET submitted = FALSE WHERE circle_name=%s", (circle_name,))
            submitted_count = 0

        # --- mark circle finished if all done ---
        if surah_finished:
            cur.execute("UPDATE circles SET surah_finished = TRUE WHERE name=%s", (circle_name,))

        conn.commit()

        return {
            "ok": True,
            "points_awarded": awarded,
            "score": score,
            "submitted_count": submitted_count,
            "total": total,
            "user_completed": user_completed,
            "ayahs_completed": ayahs_completed,
            "surah_finished": surah_finished,
            "is_last_ayah": is_last_ayah,
            "remaining_members": remaining,  # owner can check overall status
            "owner_phone": circle["owner_phone"],
            "surah": circle["surah"],
        }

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
                send_whatsapp_message(phone, "❌ You are not in any circle. Join one with: join <circle_name>")
                return jsonify({"status": "ok"}), 200

            # For demo we don't fetch actual audio bytes from WhatsApp — replace with real logic if needed
            audio_bytes = b"FAKE"
            score = mock_audio_score(audio_bytes)


            res = record_circle_submission(conn, circle["name"], phone, score)
            if res.get("error"):
                send_whatsapp_message(phone, "Submission error: " + res["error"])
                return jsonify({"status": "ok"}), 200

            submitted_count = res.get("submitted_count", 0)
            total = res.get("total", 1)
            points_awarded = res.get("points_awarded", 0)
            is_last_ayah = res.get("is_last_ayah")

            # --- Always send evaluation ---
            if points_awarded > 0:
                msg = f"✅ Audio scored {int(score)}%. +{points_awarded} points awarded! ({submitted_count}/{total} completed)"
            else:
                msg = f"🔊 Audio scored {int(score)}%. ({submitted_count}/{total} completed) — threshold for points is 70%."

            # --- If this was the last ayah, include surah completion ---
            if is_last_ayah:
                msg += f"\n\n🎉 Surah {circle['surah']} completed! The circle is now idle."
                msg += "\n👉 Owner can send 'restart' anytime to pick the next surah."

            send_whatsapp_message(phone, msg)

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

            # check syntax
            if len(tokens) < 2:
                send_whatsapp_message(
                    phone,
                    "❌ Usage: create <circle_name> [surah_number]. Example: create mycircle 2"
                )
                return jsonify({"status": "ok"}), 200

            circle_name = tokens[1].strip().lower()

            # optional surah
            surah_num = 1
            if len(tokens) >= 3 and tokens[2].isdigit():
                surah_num = int(tokens[2])
                if not (1 <= surah_num <= 114):
                    send_whatsapp_message(phone, "❌ Surah number must be between 1–114.")
                    return jsonify({"status": "ok"}), 200

            # ✅ Check if user already in a circle (either owns or joined)
            existing_circle = find_user_circle(conn, phone)
            if existing_circle:
                send_whatsapp_message(
                    phone,
                    f"⚠️ You are already part of a circle ('{existing_circle['name']}'). "
                    "Please leave it before creating a new one."
                )
                return jsonify({"status": "ok"}), 200

            # ✅ Check if a circle with the same name already exists
            existing = find_circle_by_name(conn, circle_name)
            if existing:
                send_whatsapp_message(
                    phone,
                    f"⚠️ A circle named '{circle_name}' already exists. Try a different name."
                )
                return jsonify({"status": "ok"}), 200

            # ✅ Create the new circle
            create_circle(conn, phone, surah_num, 9, name=circle_name)

            # ✅ Fetch Surah name safely
            cur.execute("SELECT name FROM surah_meta WHERE surah = %s", (surah_num,))
            row = cur.fetchone()
            surah_name = row["name"] if row and row.get("name") else f"Surah {surah_num}"

            send_whatsapp_message(
                phone,
                f"🌸 Circle created!\n"
                f"Name: *{circle_name}*\n"
                f"Focus Surah: *{surah_name}* (#{surah_num})\n"
                f"Share this name so others can join:\n👉 join {circle_name}"
            )

            # store circle progress for owner
            update_user_state(conn, phone, circle_state=None, circle_last_surah=surah_num, circle_last_ayah=1)
            return jsonify({"status": "ok"}), 200



# ---------- JOIN circle ----------
# ---------- JOIN circle ----------
# command form: join <circle_name>
        if cmd == "join":
            if len(tokens) < 2:
                send_whatsapp_message(phone, "❌ Usage: join <circle_name>")
                return jsonify({"status": "ok"}), 200

            circle_name = tokens[1].strip().lower()

            # 1️⃣ Check if circle exists
            circle = find_circle_by_name(conn, circle_name)
            if not circle:
                send_whatsapp_message(phone, f"❌ No circle found with the name '{circle_name}'.")
                return jsonify({"status": "ok"}), 200

            # 2️⃣ Check if user already belongs to a circle
            existing_circle = find_user_circle(conn, phone)
            if existing_circle:
                send_whatsapp_message(
                    phone,
                    f"⚠️ You are already part of the circle '{existing_circle['name']}'. "
                    "Please leave it before joining another."
                )
                return jsonify({"status": "ok"}), 200

            # 3️⃣ Check if circle is full
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM circle_members WHERE circle_name = %s", (circle_name,))
            count = cur.fetchone()[0]
            if count >= circle['max_members']:
                send_whatsapp_message(phone, f"🚫 The circle '{circle_name}' is full.")
                cur.close()
                return jsonify({"status": "ok"}), 200

            # 4️⃣ Add user as a member
            cur.execute("""
                INSERT INTO circle_members (circle_name, phone, joined_at, points, submitted)
                VALUES (%s, %s, NOW(), 0, FALSE)
            """, (circle_name, phone))
            conn.commit()

            # ✅ Fetch Surah name for nice message
            cur.execute("SELECT name FROM surah_meta WHERE surah=%s", (circle["surah"],))
            sm = cur.fetchone()
            surah_name = sm["name"] if sm and "name" in sm else f"Surah {circle['surah']}"
            cur.close()

            # 5️⃣ Update user state
            update_user_state(
                conn,
                phone,
                circle_state="in_circle",
                circle_last_surah=circle["surah"],
                circle_last_ayah=circle["current_ayah"]
            )

            send_whatsapp_message(
                phone,
                f"🌙 You’ve successfully joined the circle *{circle_name}*!\n"
                f"Current Surah: *{surah_name}* (#{circle['surah']})\n"
                f"Current Ayah: {circle['current_ayah']}\n\n"
                "Type *0* anytime to view your current Ayah."
            )

            return jsonify({"status": "ok"}), 200


# ---------- GET CURRENT CIRCLE AYAH (triggered by '0') ----------
        if raw_text.strip() == "0":
            circle = get_circle_for_user(conn, phone)
            if not circle:
                send_whatsapp_message(
                    phone,
                    "📿 You are not part of any circle.\n"
                    "Create one with: create <name> [surah] (paid)\n"
                    "Or join an existing one with: join <name>."
                )
                return jsonify({"status": "ok"}), 200

            cur = conn.cursor(cursor_factory=RealDictCursor)

            # ✅ Always refresh from DB to avoid stale surah_finished or ayah values
            cur.execute("SELECT * FROM circles WHERE name=%s", (circle["name"],))
            latest_circle = cur.fetchone()
            if latest_circle:
                circle.update(latest_circle)

            surah_num = circle.get("surah") or 1
            current_ayah = circle.get("current_ayah") or 1

            # fetch surah meta
            cur.execute("SELECT name, ayat_count FROM surah_meta WHERE surah=%s", (surah_num,))
            sm = cur.fetchone()
            surah_name = sm["name"] if sm else f"Surah {surah_num}"
            ayat_count = sm["ayat_count"] if sm and sm.get("ayat_count") else None

            # ✅ Handle finished surah
            if (ayat_count and current_ayah > ayat_count) or circle.get("surah_finished"):
                if phone == circle["owner_phone"]:
                    send_whatsapp_message(
                        phone,
                        f"🎉 Surah {surah_num} is completed! Reply with the next Surah number (1–114) to continue."
                    )
                    update_user_state(conn, phone, circle_state="awaiting_owner_new_surah")
                else:
                    send_whatsapp_message(
                        phone,
                        f"🎉 Surah {surah_num} completed! Waiting for the owner to start the next Surah."
                    )
                cur.close()
                return jsonify({"status": "ok"}), 200

            # fetch ayah text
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
                    f" {english}\n\n"
                    f"{urdu}\n\n"
                    f"🎙️ Send your audio to submit your recitation and earn points."
                )
                send_whatsapp_message(phone, msg)
            else:
                send_whatsapp_message(
                    phone,
                    f"⚠️ Ayah {current_ayah} from Surah {surah_num} not found in database. Please email hi@knocktify.com"
                )

            update_user_state(conn, phone, circle_last_surah=surah_num, circle_last_ayah=current_ayah)
            return jsonify({"status": "ok"}), 200



# ---------- GREETINGS ----------
        greetings = {"hi", "hello", "salam", "assalamu alaikum"}

        if lower in greetings:
            # Check if this user still owns a circle (safeguard)
            cur.execute("SELECT 1 FROM circles WHERE owner_phone=%s LIMIT 1", (phone,))
            has_circle = cur.fetchone() is not None

            # Always allow greetings to override circle restart prompts
            if circle_state == "awaiting_owner_new_surah" and has_circle:
                send_whatsapp_message(
                    phone,
                    "🌙 Assalamu Alaikum! Your circle is currently idle.\n"
                    "You can start the number game, or send 'restart' to pick a new Surah."
                )
                # Allow hi to reset only number-game state but keep circle idle
                update_user_state(conn, phone, state=None, last_surah=None, last_ayah=None, circle_state="circle_idle")
            else:
                # Normal greeting (covers cases where circle was deleted)
                update_user_state(conn, phone, state=None, last_surah=None, last_ayah=None, circle_state=None)

            send_whatsapp_message(phone, "🌙 Pick a number between 1 and 114 (Surah).")
            update_user_state(conn, phone, state="awaiting_surah")
            return jsonify({"status": "ok"}), 200

        # ---------- OWNER RESTART ----------
        if lower == "restart":
            cur.execute("SELECT name FROM circles WHERE owner_phone=%s LIMIT 1", (phone,))
            c = cur.fetchone()
            if not c:
                send_whatsapp_message(phone, "⚠️ You don't own any circle.")
                return jsonify({"status": "ok"}), 200

            update_user_state(conn, phone, circle_state="awaiting_owner_new_surah")
            send_whatsapp_message(phone, "🔁 Send new Surah number (1–114) to restart your circle.")
            return jsonify({"status": "ok"}), 200



# ---------- OWNER ENTERS NEW SURAH ----------
        if circle_state == "awaiting_owner_new_surah" and raw_text.isdigit():
            new_surah = int(raw_text)
            if not (1 <= new_surah <= 114):
                send_whatsapp_message(phone, "❌ Surah number must be between 1 and 114.")
                return jsonify({"status": "ok"}), 200

            cur.execute("SELECT name FROM circles WHERE owner_phone=%s LIMIT 1", (phone,))
            c = cur.fetchone()
            if not c:
                send_whatsapp_message(phone, "⚠️ You don't own any circle.")
                return jsonify({"status": "ok"}), 200

            circle_name = c["name"]

            # ✅ Reset the circle for the new surah
            cur.execute("""
                UPDATE circles
                SET surah = %s,
                    current_ayah = 1,
                    surah_finished = FALSE
                WHERE name = %s
            """, (new_surah, circle_name))

            # ✅ Reset all members' submission + progress
            cur.execute("""
                UPDATE circle_members
                SET submitted = FALSE,
                    ayahs_completed = 0
                WHERE circle_name = %s
            """, (circle_name,))

            # ✅ Fetch surah name safely
            cur.execute("SELECT name FROM surah_meta WHERE surah=%s", (new_surah,))
            sm = cur.fetchone()
            surah_name = sm["name"] if sm and "name" in sm else f"Surah {new_surah}"

            conn.commit()

            # ✅ Notify only the owner — no messages to members yet
            send_whatsapp_message(
                phone,
                f"✅ Circle restarted with *{surah_name}* (#{new_surah}).\n"
                "Members will see the new Surah when they next type 0."
            )

            # ✅ Clear the owner's temporary state
            update_user_state(conn, phone, circle_state=None)
            return jsonify({"status": "ok"}), 200


# ---------- QUIT CIRCLE (instant, no confirmation) ----------

        if lower == "quit":
            # Check if user is in a circle
            cur.execute("""
                SELECT cm.circle_name, c.owner_phone
                FROM circle_members cm
                JOIN circles c ON cm.circle_name = c.name
                WHERE cm.phone = %s
                LIMIT 1
            """, (phone,))
            result = cur.fetchone()

            if not result:
                send_whatsapp_message(phone, "❌ You are not part of any circle.")
                return jsonify({"status": "ok"}), 200

            circle_name = result["circle_name"]
            owner_phone = result["owner_phone"]

            if phone == owner_phone:
                # Owner quitting → delete entire circle
                cur.execute("DELETE FROM circle_members WHERE circle_name=%s", (circle_name,))
                cur.execute("DELETE FROM circles WHERE name=%s", (circle_name,))
                conn.commit()
                update_user_state(conn, phone, circle_state=None, state=None, last_surah=None, last_ayah=None)
                send_whatsapp_message(phone, f"🗑️ Circle *{circle_name}* has been deleted.")
                return jsonify({"status": "ok"}), 200

            # Member quitting → remove themselves
            cur.execute("DELETE FROM circle_members WHERE circle_name=%s AND phone=%s", (circle_name, phone))
            conn.commit()
            update_user_state(conn, phone, circle_state=None)
            send_whatsapp_message(phone, f"👋 You have left the circle *{circle_name}*.")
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
