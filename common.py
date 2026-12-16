# -*- coding: utf-8 -*-
"""הגדרות ופונקציות משותפות לבוט ול-hook."""

import contextlib
import email.utils
import fcntl
import hashlib
import hmac
import json
import logging
import os
import smtplib
import ssl
import sys
import time
import urllib.request
from email.mime.text import MIMEText

HERE = os.path.dirname(os.path.abspath(__file__))
WORK_DIR = os.path.join(HERE, "work")
STATE_FILE = os.path.join(HERE, "state.json")
LOCK_FILE = os.path.join(HERE, "state.lock")


def load_env(path):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


load_env(os.path.join(HERE, ".env"))


def cfg(name, default=None, required=False):
    val = os.environ.get(name, default)
    if required and not val:
        sys.exit(f"חסרה הגדרה בקובץ .env: {name}")
    return val


EMAIL_ADDRESS = cfg("EMAIL_ADDRESS", required=True)
EMAIL_PASSWORD = cfg("EMAIL_APP_PASSWORD", required=True)
IMAP_HOST = cfg("IMAP_HOST", "imap.gmail.com")
SMTP_HOST = cfg("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(cfg("SMTP_PORT", "465"))
ALLOWED_SENDERS = [
    s.strip().lower()
    for s in (cfg("ALLOWED_SENDERS", "") or EMAIL_ADDRESS).split(",")
    if s.strip()
]
SUBJECT_TAG = (cfg("SUBJECT_TAG", "שאלה") or "").strip()
CHECK_EVERY_SECONDS = int(cfg("CHECK_EVERY_SECONDS", "60"))
CLAUDE_BIN = cfg("CLAUDE_BIN", os.path.expanduser("~/.local/bin/claude"))


def get_logger(name):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(os.path.join(HERE, "bot.log"), encoding="utf-8"),
        ],
    )
    return logging.getLogger(name)


# ---------- מצב: איזה נושא שייך לאיזו שיחה, ואילו תשובות ממתינות ----------
@contextlib.contextmanager
def state():
    """פותח את קובץ המצב עם נעילה, ושומר אותו בסוף."""
    with open(LOCK_FILE, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = {"threads": {}, "pending": {}}
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, encoding="utf-8") as f:
                data = json.load(f)
        data.setdefault("threads", {})
        data.setdefault("pending", {})
        yield data
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_FILE)


# ---------- שליחת מייל ----------
def send_email(to_addr, subject, body, in_reply_to=None, references=None):
    if not subject.lower().startswith(("re:", "השב:")):
        subject = "Re: " + subject
    msg = MIMEText(body, "plain", "utf-8")
    msg["From"] = EMAIL_ADDRESS
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid()
    msg["X-Email-Claude-Bot"] = "1"  # כדי שהבוט לא יענה לעצמו
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = ((references or "") + " " + in_reply_to).strip()
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx, timeout=60) as s:
        s.login(EMAIL_ADDRESS, EMAIL_PASSWORD)
        s.send_message(msg)


# ---------- מצב המנוי והמכסה ----------
# כל השירותים (דף הניהול, דף התמלול) חולקים זיכרון אחד בקובץ, כדי שתצא רק בקשה אחת לשרת של Anthropic.
# המכסה נבדקת לכל היותר פעם בדקה, פרטי המנוי פעם ב-6 שעות, ואחרי כישלון מחכים כמה דקות לפני ניסיון נוסף.
USAGE_CACHE_FILE = os.path.join(HERE, "usage_cache.json")
USAGE_TTL = 60            # שניות בין בדיקות מכסה מוצלחות
PROFILE_TTL = 6 * 3600    # פרטי המנוי כמעט לא משתנים
MAX_BACKOFF = 3600


def _oauth_get(path, token):
    req = urllib.request.Request("https://api.anthropic.com/api/oauth/" + path, headers={
        "Authorization": "Bearer " + token, "anthropic-beta": "oauth-2025-04-20"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def _read_usage_cache():
    try:
        with open(USAGE_CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_usage_cache(c):
    tmp = USAGE_CACHE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False)
    os.replace(tmp, USAGE_CACHE_FILE)


def _retry_after(e):
    try:
        return min(MAX_BACKOFF, int(e.headers.get("Retry-After")))
    except (AttributeError, TypeError, ValueError):
        return 0


def _usage_result(c):
    if not c.get("data"):
        return {"error": "לא הצלחתי לקרוא את מצב המכסה כרגע"}
    if c.get("error"):
        # הבדיקה האחרונה נכשלה: מציגים את הנתונים הקודמים, עם סימון שהם ישנים
        return dict(c["data"], stale=True, checked_at=c.get("t"))
    return c["data"]


def get_usage():
    c = _read_usage_cache()
    now = time.time()
    if now < c.get("retry_at", 0) or (c.get("data") and not c.get("error") and now - c.get("t", 0) < USAGE_TTL):
        return _usage_result(c)
    # נעילה בין התהליכים: רק אחד פונה לשרת, והשני מחכה ומשתמש בתוצאה
    with open(USAGE_CACHE_FILE + ".lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        c = _read_usage_cache()
        now = time.time()
        if now < c.get("retry_at", 0) or (c.get("data") and not c.get("error") and now - c.get("t", 0) < USAGE_TTL):
            return _usage_result(c)
        try:
            with open(os.path.expanduser("~/.claude/.credentials.json")) as f:
                token = json.load(f)["claudeAiOauth"]["accessToken"]
            usage = _oauth_get("usage", token)
            profile = c.get("profile")
            if not profile or now - c.get("profile_t", 0) > PROFILE_TTL:
                try:
                    profile = _oauth_get("profile", token).get("organization") or {}
                    c["profile"], c["profile_t"] = profile, now
                except Exception as e:
                    get_logger("usage").warning("קריאת פרטי המנוי נכשלה: %s", e)
                    profile = profile or {}
            def part(x):
                return x and {"used": x.get("utilization"), "resets_at": x.get("resets_at")}
            c["data"] = {
                "plan": (profile.get("organization_type") or "").replace("claude_", "").capitalize(),
                "status": profile.get("subscription_status"),
                "session": part(usage.get("five_hour")),
                "week": part(usage.get("seven_day")),
            }
            c.update(t=now, error=None, retry_at=0, fails=0)
        except Exception as e:
            fails = c.get("fails", 0) + 1
            # ההמתנה מוכפלת בכל כישלון רצוף (2, 4, 8... דקות, עד שעה), ולא פחות ממה שהשרת ביקש
            wait = min(MAX_BACKOFF, max(_retry_after(e) if getattr(e, "code", None) == 429 else 0, 120 * 2 ** (fails - 1)))
            get_logger("usage").warning("קריאת המכסה נכשלה: %s (ניסיון הבא בעוד %d דקות)", e, wait // 60)
            c.update(error=str(e), retry_at=now + wait, fails=fails)
        try:
            _write_usage_cache(c)
        except OSError as e:
            get_logger("usage").warning("שמירת זיכרון המכסה נכשלה: %s", e)
        return _usage_result(c)


# ---------- כניסת מנהל ----------
# אסימון הכניסה של המנהל (לדף הניהול ולדף התמלול) נגזר מהסיסמה ומסוד שבקובץ admin_session.key.
# החלפת הסוד מנתקת מיד את כל מי שמחובר כמנהל, בכל המכשירים.
ADMIN_SECRET_FILE = os.path.join(HERE, "admin_session.key")


def admin_token():
    try:
        with open(ADMIN_SECRET_FILE, encoding="utf-8") as f:
            secret = f.read().strip()
    except FileNotFoundError:
        secret = ""
    msg = b"email-claude-admin" + (b"|" + secret.encode() if secret else b"")
    return hmac.new(cfg("ADMIN_PASSWORD", "").encode(), msg, hashlib.sha256).hexdigest()


def admin_cookie():
    return f"auth={admin_token()}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000"


def logout_all_admins():
    """מחליף את הסוד, וכך כל עוגיות הכניסה הקיימות של המנהל מפסיקות לעבוד."""
    tmp = ADMIN_SECRET_FILE + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(os.urandom(32).hex())
    os.replace(tmp, ADMIN_SECRET_FILE)
