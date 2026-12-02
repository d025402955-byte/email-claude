#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
דף ניהול נפרד לתמלול כתבי יד, PDF ותמונות לקובץ טקסט.
העבודה עצמה נעשית ב-transcribe.py. נכנסים עם אותה סיסמה של דף הניהול (ADMIN_PASSWORD),
או בקישור האישי: /transcribe/login?key=<ADMIN_LINK_KEY>. מאחורי Caddy בנתיב /transcribe/.
"""

import email.utils
import hashlib
import hmac
import json
import os
import re
import smtplib
import ssl
import time
import urllib.parse
from email.message import EmailMessage
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import common
import transcribe
from common import cfg

log = common.get_logger("transcribe-web")
PASSWORD = cfg("ADMIN_PASSWORD", required=True)
PORT = int(cfg("TRANSCRIBE_PORT", "8092"))
# אותו אסימון כמו בדף הניהול, כך שכניסה לאחד מכניסה גם לשני
TOKEN = hmac.new(PASSWORD.encode(), b"email-claude-admin", hashlib.sha256).hexdigest()
LINK_KEY = cfg("ADMIN_LINK_KEY", "")
TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".webp": "image/webp", ".gif": "image/gif", ".tif": "image/tiff", ".tiff": "image/tiff", ".bmp": "image/bmp"}
MAX_MAIL = 18 * 1024 * 1024  # Gmail מגביל ל-25MB אחרי קידוד, כלומר כ-18MB של קבצים
EMAIL_RE = re.compile(r"[^@\s<>,;\"']+@[^@\s<>,;\"']+\.[A-Za-z]{2,}")


def send_job_email(jid, to, items):
    """שולח את קבצי העבודה (תמלול מדויק / עם פענוח / המקור) כצרופות, מכתובת המייל של הבוט."""
    job = transcribe.get_job(jid)
    if not job:
        raise ValueError("העבודה לא נמצאה")
    to = (to or "").strip()
    if not EMAIL_RE.fullmatch(to):
        raise ValueError("כתובת המייל לא תקינה")
    base = job["name"].rsplit(".", 1)[0]
    files = []
    if "exact" in items and transcribe.output_path(jid, "exact"):
        files.append((transcribe.output_path(jid, "exact"), f"{base} - תמלול מדויק.txt"))
    if "expanded" in items and job.get("expand") and transcribe.output_path(jid, "expanded"):
        files.append((transcribe.output_path(jid, "expanded"), f"{base} - עם פענוח ראשי תיבות.txt"))
    if "original" in items and transcribe.source_path(jid):
        files.append((transcribe.source_path(jid), job["name"]))
    if not files:
        raise ValueError("אין קבצים לשליחה (אולי התמלול עוד לא הסתיים)")
    if sum(os.path.getsize(f) for f, _ in files) > MAX_MAIL:
        raise ValueError("הקבצים גדולים מדי למייל (עד כ-18MB). נסה לשלוח בלי המקור.")
    msg = EmailMessage()
    msg["From"] = common.EMAIL_ADDRESS
    msg["To"] = to
    msg["Subject"] = f"תמלול: {job['name']}"
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid()
    msg["X-Email-Claude-Bot"] = "1"  # כדי שהבוט לא יענה לעצמו
    lines = [f"מצורפים הקבצים של התמלול: {job['name']}", ""]
    lines += [f"- {name}" for _, name in files]
    if job.get("warnings"):
        lines += ["", "הערות:"] + [f"- {w}" for w in job["warnings"]]
    msg.set_content("\n".join(lines))
    for path, name in files:
        ext = os.path.splitext(path)[1].lower()
        ctype = "text/plain" if ext == ".txt" else TYPES.get(ext, "application/octet-stream")
        maintype, subtype = ctype.split("/")
        with open(path, "rb") as f:
            data = f.read()
        if maintype == "text":
            msg.add_attachment(data.decode("utf-8"), subtype=subtype, filename=name)
        else:
            msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(common.SMTP_HOST, common.SMTP_PORT, context=ctx, timeout=120) as smtp:
        smtp.login(common.EMAIL_ADDRESS, common.EMAIL_PASSWORD)
        smtp.send_message(msg)
    log.info("עבודה %s נשלחה במייל (%d קבצים)", jid, len(files))
    return len(files)


COOKIE = f"auth={TOKEN}; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def logged_in(self):
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return "auth" in c and hmac.compare_digest(c["auth"].value, TOKEN)

    def reply(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def json(self, obj, code=200):
        self.reply(code, json.dumps(obj, ensure_ascii=False))

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        if url.path == "/login":
            if LINK_KEY and len(LINK_KEY) >= 20 and hmac.compare_digest(q.get("key", ""), LINK_KEY):
                return self.reply(302, "", headers={"Location": "./", "Set-Cookie": COOKIE})
            return self.reply(200, LOGIN_HTML, "text/html; charset=utf-8")
        if not self.logged_in():
            if url.path.startswith("/api/"):
                return self.json({"error": "צריך להתחבר"}, 401)
            return self.reply(302, "", headers={"Location": "login"})
        if url.path == "/":
            return self.reply(200, TRANSCRIBE_HTML, "text/html; charset=utf-8")
        if url.path == "/api/tr/jobs":
            return self.json(transcribe.list_jobs())
        if url.path == "/api/tr/mailto":
            return self.json({"to": (common.ALLOWED_SENDERS or [""])[0]})
        if url.path in ("/api/tr/download", "/api/tr/view"):
            job = transcribe.get_job(q.get("id", ""))
            path = job and transcribe.output_path(job["id"], q.get("kind", ""))
            if not path:
                return self.json({"error": "לא נמצא"}, 404)
            with open(path, "rb") as f:
                data = f.read()
            headers = {}
            if url.path == "/api/tr/download":
                base = job["name"].rsplit(".", 1)[0]
                suffix = "" if q.get("kind") == "exact" else " - עם פענוח"
                fname = urllib.parse.quote(f"{base}{suffix}.txt")
                headers["Content-Disposition"] = f"attachment; filename=\"transcript.txt\"; filename*=UTF-8''{fname}"
            return self.reply(200, data, "text/plain; charset=utf-8", headers)
        if url.path == "/api/tr/original":
            job = transcribe.get_job(q.get("id", ""))
            path = job and transcribe.source_path(job["id"])
            if not path:
                return self.json({"error": "לא נמצא"}, 404)
            with open(path, "rb") as f:
                data = f.read()
            ext = os.path.splitext(path)[1].lower()
            ctype = TYPES.get(ext, "application/octet-stream")
            fname = urllib.parse.quote(job["name"])
            how = "inline" if q.get("inline") else "attachment"
            return self.reply(200, data, ctype, {
                "Content-Disposition": f"{how}; filename=\"original{ext}\"; filename*=UTF-8''{fname}"})
        if url.path == "/api/tr/page":
            path = transcribe.page_image(q.get("id", ""), q.get("n", ""))
            if not path:
                return self.json({"error": "לא נמצא"}, 404)
            with open(path, "rb") as f:
                return self.reply(200, f.read(), "image/png")
        if url.path == "/api/tr/pages":
            jid = q.get("id", "")
            texts = transcribe.page_texts(jid, q.get("kind", ""))
            return self.json({"pages": [
                {"n": n, "text": t, "img": bool(transcribe.page_image(jid, n))}
                for n, t in enumerate(texts, 1)]})
        self.json({"error": "לא נמצא"}, 404)

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        if url.path == "/login":
            n = int(self.headers.get("Content-Length") or 0)
            data = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8"))
            if hmac.compare_digest((data.get("password") or [""])[0], PASSWORD):
                return self.reply(302, "", headers={"Location": "./", "Set-Cookie": COOKIE})
            time.sleep(2)  # האטה מול ניחוש סיסמאות
            return self.reply(302, "", headers={"Location": "login?bad=1"})
        if not self.logged_in():
            return self.json({"error": "צריך להתחבר"}, 401)
        n = int(self.headers.get("Content-Length") or 0)
        if url.path == "/api/tr/upload":
            if n > transcribe.MAX_UPLOAD:
                return self.json({"error": "הקובץ גדול מדי (עד 80MB)"}, 413)
            raw = self.rfile.read(n)
            name = urllib.parse.unquote(self.headers.get("X-Filename", ""))
            try:
                job = transcribe.create_job(name, raw,
                                            expand=self.headers.get("X-Expand") != "0",
                                            verify=self.headers.get("X-Verify") != "0",
                                            mode=self.headers.get("X-Mode", "normal"))
            except ValueError as e:
                return self.json({"error": str(e)}, 400)
            return self.json(job)
        if url.path == "/api/tr/delete":
            data = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            return self.json({"ok": transcribe.delete_job(data.get("id", ""))})
        if url.path == "/api/tr/delete_finished":
            return self.json({"ok": True, "deleted": transcribe.delete_finished()})
        if url.path == "/api/tr/email":
            data = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            try:
                sent = send_job_email(data.get("id", ""), data.get("to", ""), data.get("items") or [])
            except ValueError as e:
                return self.json({"error": str(e)}, 400)
            except Exception as e:
                log.exception("שליחת מייל נכשלה")
                return self.json({"error": f"השליחה נכשלה: {e}"}, 500)
            return self.json({"ok": True, "files": sent})
        self.json({"error": "לא נמצא"}, 404)


LOGIN_HTML = """<!doctype html><html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>כניסה - תמלול כתבי יד</title>
<style>body{font-family:Arial,sans-serif;background:#f4f1ea;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
form{background:#fff;padding:32px;border-radius:12px;box-shadow:0 2px 12px #0001;width:280px}
h1{font-size:20px;margin:0 0 16px}input{width:100%;box-sizing:border-box;padding:10px;font-size:16px;margin-bottom:12px;border:1px solid #ccc;border-radius:8px}
button{width:100%;padding:10px;font-size:16px;background:#c96442;color:#fff;border:0;border-radius:8px;cursor:pointer}
.bad{color:#b00;font-size:14px;margin-bottom:8px}</style></head><body>
<form method="post" action="login"><h1>📜 תמלול כתבי יד - כניסה</h1>
<div class="bad" id="bad" hidden>סיסמה שגויה</div>
<input type="password" name="password" placeholder="סיסמה" autofocus>
<button>כניסה</button></form>
<script>if(location.search.includes('bad'))document.getElementById('bad').hidden=false</script></body></html>"""

TRANSCRIBE_HTML = r"""<!doctype html><html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>תמלול כתבי יד</title>
<style>
*{box-sizing:border-box}body{margin:0;font-family:Arial,sans-serif;background:#f4f1ea;color:#222}
.wrap{max-width:900px;margin:0 auto;padding:16px}
h1{font-size:22px;margin:8px 0 4px}a{color:#c96442}
.card{background:#fff;border:1px solid #e5e0d8;border-radius:12px;padding:16px;margin:14px 0}
#drop{border:2px dashed #c9b8a8;border-radius:12px;padding:28px;text-align:center;cursor:pointer;color:#666}
#drop.over{background:#f3e7df}
label{display:block;margin:8px 0;font-size:15px}
button{padding:10px 20px;background:#c96442;color:#fff;border:0;border-radius:8px;font-size:15px;cursor:pointer}
button:disabled{opacity:.5}
.job{border-bottom:1px solid #f0f0f0;padding:12px 0}.job:last-child{border:0}
.job .n{font-weight:bold}.job .s{font-size:13px;color:#666;margin:4px 0}
.job .a{display:flex;gap:12px;flex-wrap:wrap;font-size:14px;align-items:center}
.del{padding:4px 12px;background:#fff;color:#b33;border:1px solid #d9a5a5;border-radius:6px;font-size:13px;cursor:pointer}
.del:hover{background:#fbeaea}
.jh{display:flex;align-items:center;justify-content:space-between;gap:8px}
.bar{height:6px;background:#eee;border-radius:3px;overflow:hidden;margin:6px 0}.bar div{height:100%;background:#c96442}
.err{color:#b00}.warn{color:#a60;font-size:13px}
pre{white-space:pre-wrap;background:#fbfaf7;border:1px solid #eee;border-radius:8px;padding:12px;font-family:"David Libre","Frank Ruehl CLM",David,serif;font-size:19px;line-height:1.7;max-height:70vh;overflow:auto}
.note{font-size:13px;color:#666;line-height:1.6}
.modes{border:1px solid #eee;border-radius:8px;padding:6px 12px;margin:10px 0}.modes label{margin:6px 0}
.modes small{display:block;color:#777;margin-right:24px}
.tag{display:inline-block;font-size:12px;background:#f3e7df;color:#8a4a30;border-radius:10px;padding:1px 8px;margin-right:6px;font-weight:normal}
#cmp{position:fixed;inset:0;background:#f4f1ea;z-index:10;display:flex;flex-direction:column}
#cmp[hidden]{display:none}
#cmph{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:10px 16px;background:#fff;border-bottom:1px solid #ddd}
#cmph b{flex:1;font-size:16px}
#cmph button{padding:6px 14px;font-size:14px}
#cmph .sec{background:#fff;color:#c96442;border:1px solid #c96442}
#cmpb{flex:1;overflow:auto;padding:12px 16px}
.row{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:22px;align-items:start}
.row .img{position:sticky;top:0;max-height:calc(100vh - 80px);overflow:auto;background:#fff;border:1px solid #e5e0d8;border-radius:8px}
.row .img img{width:100%;display:block;cursor:zoom-in}
.row .img.zoom img{width:220%;cursor:zoom-out}
.row pre{margin:0;max-height:none}
.ph{grid-column:1/-1;font-weight:bold;color:#8a4a30;border-bottom:1px solid #e5d5c8;padding-bottom:4px}
.mail{padding:4px 12px;background:#fff;color:#c96442;border:1px solid #c96442;border-radius:6px;font-size:13px;cursor:pointer}
#mbox{position:fixed;inset:0;background:#0005;z-index:20;display:flex;align-items:center;justify-content:center;padding:16px}
#mbox[hidden]{display:none}
#mbox .in{background:#fff;border-radius:12px;padding:20px;width:100%;max-width:420px}
#mbox input[type=email]{width:100%;padding:10px;font-size:16px;border:1px solid #ccc;border-radius:8px;direction:ltr;text-align:left}
#mbox .bt{display:flex;gap:10px;margin-top:14px;align-items:center}
@media(max-width:800px){.row{grid-template-columns:1fr}.row .img{position:static;max-height:60vh}}
</style></head><body><div class="wrap">

<h1>📜 תמלול כתבי יד, PDF ותמונות</h1>
<div class="note">קודם לומדים את כתב היד של הכותב מתוך המסמך. אחר כך כל עמוד מתומלל אות אחר אות, עובר הגהה נוספת מול התמונה, ואז מתווסף פענוח לראשי התיבות.
מתקבלים שני קבצי טקסט: תמלול מדויק בלבד, ותמלול עם פענוח בסוגריים מרובעים.
התמלול יוצא נקי: מה שמחוק לא נכתב, והוספות בין השורות ובשוליים נכנסות למקומן. כל אות שיש בה ספק מסומנת ב-? (סימן שאלה אחד לכל אות), ומספר האותיות נשמר כמו במקור. כל עמוד לוקח בערך 2 עד 5 דקות.</div>
<div class="card">
 <div id="drop" onclick="document.getElementById('file').click()">לחץ לבחירת קובץ, או גרור לכאן<br><small>PDF, JPG, PNG, WEBP, TIFF · אפשר כמה קבצים</small><div id="chosen"></div></div>
 <input type="file" id="file" accept=".pdf,image/*" multiple hidden>
 <div class="modes"><b>שיטת התמלול:</b>
  <label><input type="radio" name="mode" value="normal" checked> רגיל
   <small>כל אות נקבעת לפי הצורה שלה. רק באות לא ברורה מותר להיעזר בהקשר, ומספר האותיות בכל מילה חייב להישאר כמו בדף.</small></label>
  <label><input type="radio" name="mode" value="strict"> קפדני: לפי צורת האותיות בלבד
   <small>בלי שום היעזרות בהקשר. יוצאות יותר מילים לא הגיוניות, אבל אין "תיקונים" לפי מה שנראה סביר.</small></label>
 </div>
 <label><input type="checkbox" id="verify" checked> הגהה שנייה מול התמונה (מומלץ, מדויק יותר ואיטי יותר)</label>
 <label><input type="checkbox" id="expand" checked> פענוח ראשי תיבות</label>
 <button id="go" onclick="upload()">התחל תמלול</button> <span id="msg"></span>
</div>
<div class="card"><div class="jh"><b>עבודות</b><button class="del" id="delall" onclick="delFinished()" hidden>🗑 מחק את כל העבודות שהסתיימו</button></div><div id="jobs"></div></div>
</div>
<div id="mbox" hidden><div class="in"><b>✉️ שליחת הקבצים במייל</b>
 <div class="s" id="mname"></div>
 <label>לכתובת:<input type="email" id="mto" placeholder="name@example.com"></label>
 <label><input type="checkbox" id="m_exact" checked> תמלול מדויק</label>
 <label id="m_exp_l"><input type="checkbox" id="m_expanded" checked> תמלול עם פענוח ראשי תיבות</label>
 <label><input type="checkbox" id="m_original" checked> הקובץ המקורי</label>
 <div class="bt"><button id="msend" onclick="sendMail()">שלח</button>
  <button class="del" style="color:#555;border-color:#ccc" onclick="closeMail()">ביטול</button><span id="mmsg"></span></div>
</div></div>
<div id="cmp" hidden><div id="cmph"><b id="ctitle"></b>
 <span id="kinds"></span>
 <a id="corig" target="_blank">פתח את המקור</a>
 <button onclick="closeCmp()">סגור</button></div>
 <div id="cmpb"></div></div>
<script>
let files=[];
const f=document.getElementById('file'),drop=document.getElementById('drop');
function esc(s){return String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function pick(l){files=[...l];document.getElementById('chosen').innerHTML=files.map(x=>'<b>'+esc(x.name)+'</b>').join('<br>')}
f.onchange=()=>pick(f.files);
drop.ondragover=e=>{e.preventDefault();drop.classList.add('over')};drop.ondragleave=()=>drop.classList.remove('over');
drop.ondrop=e=>{e.preventDefault();drop.classList.remove('over');pick(e.dataTransfer.files)};
async function upload(){
 if(!files.length){alert('בחר קובץ');return}
 const b=document.getElementById('go'),m=document.getElementById('msg');b.disabled=true;
 for(const x of files){m.textContent='מעלה '+x.name+'...';
  const r=await fetch('api/tr/upload',{method:'POST',body:x,headers:{'X-Filename':encodeURIComponent(x.name),
   'X-Expand':document.getElementById('expand').checked?'1':'0','X-Verify':document.getElementById('verify').checked?'1':'0',
   'X-Mode':document.querySelector('input[name=mode]:checked').value}});
  if(r.status==401){location='login';return}
  const d=await r.json();if(d.error)alert(x.name+': '+d.error)}
 m.textContent='';b.disabled=false;files=[];f.value='';document.getElementById('chosen').innerHTML='';load()}
function dt(t){if(!t)return'';const d=new Date(t*1000),p=n=>String(n).padStart(2,'0');
 return `${d.getDate()}.${d.getMonth()+1}.${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`}
function when(j){const a=['הועלה '+dt(j.created)];
 if(j.started&&j.status!='queued')a.push('התחיל '+dt(j.started));
 if(j.finished&&(j.status=='done'||j.status=='error'))a.push((j.status=='done'?'הסתיים ':'נעצר ')+dt(j.finished));
 return a.join(' · ')}
function dur(j){const t=(j.finished||Date.now()/1000)-(j.started||j.created);return Math.round(t/60)+' דק׳'}
async function load(){
 const r=await fetch('api/tr/jobs');if(r.status==401){location='login';return}
 const jobs=await r.json();jobsById=Object.fromEntries(jobs.map(j=>[j.id,j]));
 document.getElementById('delall').hidden=!jobs.some(j=>j.status=='done'||j.status=='error');
 document.getElementById('jobs').innerHTML=jobs.map(j=>{
  const pct=j.pages?Math.round(100*j.done/j.pages):0;
  const st={queued:'ממתין בתור',running:j.step,done:'✅ הסתיים · '+j.pages+' עמודים · '+dur(j),error:'❌ נכשל'}[j.status];
  const links=j.done?`<a href="api/tr/download?id=${j.id}&kind=exact">הורד תמלול מדויק</a>
   ${j.expand?`<a href="api/tr/download?id=${j.id}&kind=expanded">הורד עם פענוח ראשי תיבות</a>`:''}
   <a href="#" onclick="view('${j.id}');return false">הצג והשווה למקור</a>`:'';
  const orig=`<a href="api/tr/original?id=${j.id}">הורד את המקור</a>`;
  const mode=j.mode=='strict'?'<span class="tag">קפדני</span>':(j.mode?'<span class="tag">רגיל</span>':'');
  return `<div class="job"><div class="n">${esc(j.name)} ${mode}</div>
   <div class="s">${esc(st)}${j.status=='running'&&j.done?' · אפשר כבר להוריד את מה שמוכן':''}</div>
   <div class="s">🕒 ${when(j)}</div>
   ${j.status=='running'?`<div class="bar"><div style="width:${pct}%"></div></div>`:''}
   ${j.error?`<div class="err">${esc(j.error)}</div>`:''}
   ${(j.warnings||[]).map(w=>`<div class="warn">⚠️ ${esc(w)}</div>`).join('')}
   <div class="a">${links}${orig}${j.done||j.status!='running'?`<button class="mail" onclick="openMail('${j.id}')">✉️ שלח במייל</button>`:''}<button class="del" onclick="del('${j.id}','${j.status}')">🗑 מחק</button></div></div>`}).join('')||'<div class="s">אין עדיין עבודות</div>'}
let jobsById={};
async function view(id,kind){
 const j=jobsById[id];if(!j)return;kind=kind||(j.expand?'expanded':'exact');
 document.getElementById('ctitle').textContent=j.name;
 document.getElementById('corig').href='api/tr/original?id='+id+'&inline=1';
 document.getElementById('kinds').innerHTML=j.expand?
  `<button class="${kind=='exact'?'':'sec'}" onclick="view('${id}','exact')">תמלול מדויק</button>
   <button class="${kind=='expanded'?'':'sec'}" onclick="view('${id}','expanded')">עם פענוח ראשי תיבות</button>`:'';
 const r=await fetch('api/tr/pages?id='+id+'&kind='+kind);const d=await r.json();
 const b=document.getElementById('cmpb');
 b.innerHTML=d.pages.map(p=>`<div class="row">${d.pages.length>1?`<div class="ph">עמוד ${p.n}</div>`:''}
  <div class="img">${p.img?`<img src="api/tr/page?id=${id}&n=${p.n}" onclick="this.parentNode.classList.toggle('zoom')" title="לחץ להגדלה">`:'<div class="s" style="padding:12px">אין תמונה לעמוד הזה</div>'}</div>
  <pre>${esc(p.text)}</pre></div>`).join('')||'<div class="s">אין עדיין תמלול</div>';
 document.getElementById('cmp').hidden=false;document.body.style.overflow='hidden'}
function closeCmp(){document.getElementById('cmp').hidden=true;document.body.style.overflow=''}
document.addEventListener('keydown',e=>{if(e.key=='Escape')closeCmp()});
async function delFinished(){if(!confirm('למחוק את כל העבודות שהסתיימו או נכשלו, ואת הקבצים שלהן?'))return;
 await fetch('api/tr/delete_finished',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});load()}
async function del(id,st){if(!confirm(st=='running'?'התמלול עדיין רץ. לעצור אותו ולמחוק את העבודה ואת הקבצים שלה?':'למחוק את העבודה ואת הקבצים שלה?'))return;
 await fetch('api/tr/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});load()}
let mailId=null,mailDefault='';
fetch('api/tr/mailto').then(r=>r.json()).then(d=>mailDefault=d.to||'').catch(()=>{});
function openMail(id){const j=jobsById[id];if(!j)return;mailId=id;
 let last='';try{last=localStorage.getItem('mailto')||''}catch(e){}
 document.getElementById('mto').value=last||mailDefault;
 document.getElementById('mname').textContent=j.name;
 const has=!!j.done;
 for(const k of ['exact','expanded']){const c=document.getElementById('m_'+k);c.disabled=!has;c.checked=has}
 document.getElementById('m_exp_l').hidden=!j.expand;
 document.getElementById('m_original').checked=true;
 document.getElementById('mmsg').textContent=has&&j.status=='running'?'התמלול עוד רץ - יישלח מה שמוכן עד עכשיו':'';
 document.getElementById('msend').disabled=false;
 document.getElementById('mbox').hidden=false;document.getElementById('mto').focus()}
function closeMail(){document.getElementById('mbox').hidden=true}
async function sendMail(){
 const to=document.getElementById('mto').value.trim(),m=document.getElementById('mmsg'),b=document.getElementById('msend');
 const items=['exact','expanded','original'].filter(k=>{const c=document.getElementById('m_'+k);return c.checked&&!c.disabled&&!c.closest('label').hidden});
 if(!to){alert('כתוב כתובת מייל');return}if(!items.length){alert('בחר לפחות קובץ אחד');return}
 b.disabled=true;m.textContent='שולח...';
 try{const r=await fetch('api/tr/email',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:mailId,to,items})});
  if(r.status==401){location='login';return}
  const d=await r.json();
  if(d.error){m.textContent='';alert(d.error);b.disabled=false;return}
  try{localStorage.setItem('mailto',to)}catch(e){}
  m.textContent='✅ נשלח';setTimeout(closeMail,1200)}
 catch(e){m.textContent='';alert('השליחה נכשלה');b.disabled=false}}
document.addEventListener('keydown',e=>{if(e.key=='Escape')closeMail()});
load();setInterval(load,5000);
</script></body></html>"""


def main():
    log.info("דף התמלול עולה על פורט %s", PORT)
    transcribe.start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
