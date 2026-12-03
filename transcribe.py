# -*- coding: utf-8 -*-
"""
תמלול כתבי יד, PDF ותמונות לטקסט (בעיקר עברית תורנית/תלמודית).

לכל עמוד יש שלושה שלבים, כל אחד הרצה נפרדת של Claude Code (claude -p):
  1. תמלול: העתקה מדויקת אות אחר אות, בלי לתקן ובלי להשלים.
  2. הגהה: Claude מקבל את התמונה ואת הטיוטה, משווה מילה מילה ומתקן.
  3. פענוח ראשי תיבות: מוסיף פענוח בסוגריים מרובעים אחרי כל ראשי תיבות וקיצור.
     בדיקה אוטומטית: אם מוחקים את הסוגריים, הטקסט חייב להיות זהה לתמלול המדויק -
     כך מוודאים שהפענוח לא שינה אף אות במקור.

התוצאה: שני קבצי טקסט - מדויק בלבד, ומדויק עם פענוח ראשי תיבות.
"""

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid

import common
from common import cfg

log = common.get_logger("transcribe")

JOBS_DIR = os.path.join(common.HERE, "transcribe_jobs")
MODEL = cfg("TRANSCRIBE_MODEL", "opus")
DPI = int(cfg("TRANSCRIBE_DPI", "300"))
CALL_TIMEOUT = int(cfg("TRANSCRIBE_TIMEOUT_SECONDS", "900"))
MAX_UPLOAD = 80 * 1024 * 1024
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff", ".bmp"}
BEGIN, END = "<<<BEGIN>>>", "<<<END>>>"

MODES = {"strict": "קפדני - לפי צורת האותיות בלבד", "normal": "רגיל - נעזר בהקשר, בלי לשנות את מספר האותיות"}

RULES_STRICT = """- תמלול לפי אותיות, לא לפי מילים. זהה כל אות בנפרד לפי הצורה שלה בלבד, ורק אחר כך חבר אותיות למילה.
  אסור לקבוע אות לפי מה שהגיוני בתוכן, לפי איזו מילה "סבירה" יותר, לפי מה שאתה מכיר מהספרות,
  או לפי שם של חכם/ספר שנראה לך מתאים. אם צורות האותיות יוצרות מילה לא מוכרת, לא תקינה או לא הגיונית -
  כתוב אותה בדיוק כך.
- אות לא ברורה: קבע אותה רק לפי השוואה לצורה שבה הכותב הזה כותב את האותיות במקומות אחרים במסמך
  (בתיאור כתב היד שלמטה, ובאותיות ברורות באותו עמוד). בחר באות שהצורה שלה הכי דומה לצורה הזאת
  אצל הכותב הזה - לא את האות שיוצרת מילה הגיונית.
  אם גם ההשוואה לא נותנת ודאות - כתוב ? במקום האות הזאת.
"""

RULES_NORMAL = """- זהה קודם כל כל אות לפי הצורה שלה. אות שהצורה שלה ברורה - נכתבת לפי הצורה, גם אם יוצאת מילה
  לא מוכרת או לא הגיונית. ההקשר לא יכול לשנות אות ברורה.
- אות לא ברורה (שיכולה להיות כמה אותיות, למשל ב/כ, ד/ר, ו/ז/י): קבע אותה קודם לפי השוואה לצורה שבה הכותב
  הזה כותב את האותיות במקומות אחרים במסמך (בתיאור כתב היד שלמטה). רק אם זה לא מכריע - מותר להיעזר
  במילה ובהקשר כדי לבחור ביניהן. אם גם ההקשר לא מכריע בוודאות - כתוב ? במקום האות.
- ההקשר יכול רק לבחור איזו אות עומדת במקום של צורת אות שכבר קיימת בתמונה - לא יותר מזה.
- אל תקבע מילה לפי שם של חכם/ספר או ביטוי מוכר אם צורות האותיות לא מתאימות לו.
"""

RULES_COMMON = """- הגבלה מחייבת: מספר האותיות בכל מילה שאתה כותב חייב להיות בדיוק כמספר צורות האותיות שכתובות בתמונה.
  אסור להוסיף אף אות (גם לא ו' או י' של כתיב מלא, ה' הידיעה, א' או ה' בסוף מילה), אסור להשמיט אות,
  אסור לחבר שתי מילים או לפצל מילה - גם אם המילה שתצא תהיה "נכונה" יותר. ספור את האותיות בתמונה
  וודא שהמספר זהה. אות שיש בה ספק נספרת כאות אחת ונכתבת כ-? אחד.
- השפה התלמודית מעורבת: יש בה עברית וגם ארמית (למשל: איתמר, מאי טעמא, הכא, התם, קא, ליה, ביה,
  דאמר, אמרינן, מיניה, תנן, תניא, היכי, אלמא, ותו, אי נמי, דהא). מילה ארמית היא לא שגיאה:
  אל תהפוך ארמית לעברית ולא עברית לארמית, ואל תחליף סיומות (א/ה, ין/ים, ן/ם). גם בארמית - העתק
  בדיוק את האותיות שבתמונה. היכרות עם ארמית עוזרת רק לזהות אות שהצורה שלה דו-משמעית.
- העתק בדיוק את מה שכתוב. אל תתקן שגיאות כתיב, אל תשלים מילים חסרות,
  אל תחליף כתיב חסר במלא או להפך, ואל "תשפר" לפי מה שנראה לך שצריך להיות כתוב.
  גם אם אתה מכיר את המקור (גמרא, רש"י, תוספות וכו') - העתק מה שכתוב בדף, לא מה שבספר.
- שמור על סימני הקיצור כפי שהם: גרשיים ("), גרש ('), נקודות, קווים מעל אותיות.
  גרשיים כתוב תמיד כ-" וגרש כ-'.
- התוצאה היא טקסט נקי לקריאה, כפי שהכותב התכוון שייקרא בסוף, בלי שום הערות או סימונים שלך:
  * מה שמחוק (קו עליו, קשקוש, מחיקה) - לא נכתב בכלל.
  * הוספה מעל השורה, מתחת לשורה או בין השורות - נכנסת לתוך השורה, במקום שסימן ההכנסה מראה
    (או במקום שמתאים לפי ההקשר), כחלק רגיל מהמשפט.
  * הוספה בשוליים עם סימן הפניה - נכנסת למקום שאליו היא מופנית. הוספה בשוליים בלי הפניה ברורה -
    נכנסת בסוף הפסקה שלידה.
  * מילה שהוחלפה (נמחקה ונכתבה אחרת מעליה) - כתוב רק את המילה החדשה.
  * טקסט שמוקף בעיגול או במסגרת - כתוב אותו כרגיל במקומו.
  * כמה טורים - תמלל טור אחר טור לפי סדר הקריאה, בלי כותרות כמו "טור ימני".
- בכל ספק - סימן שאלה, ורק סימן שאלה. אל תנחש: עדיף ? מאשר אות שאינך בטוח בה.
  * אות אחת שיש בה ספק - ? אחד במקומה, ושאר אותיות המילה כרגיל (למשל: אמ?ינן).
  * מילה שלא ניתן לקרוא בכלל אבל אפשר לספור בה אותיות - ? אחד לכל אות (למשל: ???).
  * קטע שאי אפשר לספור בו אותיות (דיו חסר, מרוח, קרוע) - ? אחד.
- מלבד ? אין שום הערה, הסבר או סימון בתוך הטקסט: לא סוגריים מרובעים, לא "לא ברור", לא שלוש נקודות.
- סוגריים עגולים ( ) שכתובים בדף עצמו - העתק אותם כמו שהם.
- שמור על חלוקת השורות והפסקאות של הדף. שורה ריקה בין פסקאות.
- ניקוד וטעמים: העתק רק אם הם כתובים בפועל.
- מספרי עמודים וכותרות - העתק גם אותם במקומם."""


def _rules(mode):
    head = RULES_STRICT if mode == "strict" else RULES_NORMAL
    return "כללי התמלול (חשוב מאוד, הקפד על כל אחד):\n" + head + RULES_COMMON


def _run_claude(prompt, cwd):
    cmd = [
        common.CLAUDE_BIN, "-p", prompt,
        "--model", MODEL,
        "--allowedTools", "Read",
        "--disallowedTools", "Bash", "Edit", "Write", "WebFetch", "WebSearch", "Agent",
        "--no-session-persistence",
        "--output-format", "text",
    ]
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, text=True)
    _current["proc"] = proc  # כדי שמחיקת העבודה תוכל לעצור את Claude באמצע
    try:
        out, err = proc.communicate(timeout=CALL_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise RuntimeError("Claude לא סיים בזמן")
    finally:
        _current["proc"] = None
    _check_cancel()
    out = out or ""
    if proc.returncode != 0 and BEGIN not in out:
        raise RuntimeError(f"Claude נכשל: {(err or out).strip()[-400:]}")
    if BEGIN not in out or END not in out:
        raise RuntimeError("Claude לא החזיר תמלול בפורמט הצפוי")
    return out.split(BEGIN, 1)[1].rsplit(END, 1)[0].strip("\n")


def _norm(text):
    return re.sub(r"\s+", " ", text).strip()


def _only_added_brackets(original, expanded):
    """בודק שהפענוח רק הוסיף [...] ולא שינה, הוסיף או מחק אף אות בטקסט המקורי."""
    a, b = _norm(original), _norm(expanded)
    br = re.compile(r" ?\[[^\[\]]*\]")
    # חיפוש עם חזרה לאחור: בכל מקום אפשר או להתאים אות לאות, או לדלג על פענוח [..] שנוסף
    stack, seen = [(0, 0)], set()
    while stack:
        i, j = stack.pop()
        if (i, j) in seen:
            continue
        seen.add((i, j))
        if j == len(b):
            if i == len(a):
                return True
            continue
        m = br.match(b, j)
        if m:
            k = m.end()
            # אם הפענוח נוסף לפני רווח שכבר עבר, מדלגים על הרווח הכפול
            if k < len(b) and b[k] == " " and i > 0 and a[i - 1] == " " and (i >= len(a) or a[i] != " "):
                k += 1
            stack.append((i, k))
        if i < len(a) and a[i] == b[j]:
            stack.append((i + 1, j + 1))
    return False


# ---------- הכנת תמונות ----------
def _prepare_pages(job_dir, src):
    """ממיר את הקובץ לתמונות עמוד. לכל עמוד: תמונה מלאה + חיתוכים מוגדלים לפרטים."""
    from PIL import Image, ImageOps

    pages_dir = os.path.join(job_dir, "pages")
    os.makedirs(pages_dir, exist_ok=True)
    ext = os.path.splitext(src)[1].lower()
    raw = []
    if ext == ".pdf":
        subprocess.run(["pdftoppm", "-r", str(DPI), "-png", src,
                        os.path.join(pages_dir, "raw")], check=True, timeout=1800)
        raw = sorted(os.path.join(pages_dir, f) for f in os.listdir(pages_dir) if f.startswith("raw"))
    elif ext in IMAGE_EXT:
        raw = [src]
    else:
        raise RuntimeError("סוג קובץ לא נתמך. אפשר PDF או תמונה (JPG, PNG, WEBP, TIFF)")
    if not raw:
        raise RuntimeError("לא נמצאו עמודים בקובץ")

    pages = []
    for i, path in enumerate(raw, 1):
        frames = []
        with Image.open(path) as im:
            # TIFF יכול להכיל כמה עמודים
            for f in range(getattr(im, "n_frames", 1)):
                im.seek(f)
                frames.append(ImageOps.exif_transpose(im.copy()).convert("RGB"))
        for im in frames:
            d = os.path.join(pages_dir, f"p{len(pages) + 1:03d}")
            os.makedirs(d, exist_ok=True)
            im.save(os.path.join(d, "orig.png"))
            pages.append({"dir": d, "files": _render_page(im, d)})
        if path != src:
            os.remove(path)
    return pages


def _trim(im):
    """חותך שוליים לבנים/ריקים, כדי שהכתב יתפוס את רוב התמונה."""
    from PIL import ImageOps
    g = ImageOps.autocontrast(im.convert("L"))
    box = g.point(lambda v: 255 if v < 150 else 0).getbbox()
    if not box:
        return im
    w, h = im.size
    pad = int(max(w, h) * 0.015)
    return im.crop((max(0, box[0] - pad), max(0, box[1] - pad),
                    min(w, box[2] + pad), min(h, box[3] + pad)))


def _render_page(im, d):
    """כותב לתיקיית העמוד: full.png (כל העמוד) ו-partN.png (רצועות מוגדלות עם חפיפה)."""
    for f in os.listdir(d):
        if f.startswith(("full", "part")):
            os.remove(os.path.join(d, f))
    im = _trim(im)
    full = im.copy()
    full.thumbnail((1800, 1800))
    full.save(os.path.join(d, "full.png"))
    files = ["full.png"]
    # רצועות ברוחב מלא, כל אחת בערך 1000 פיקסלים גובה, עם חפיפה - כדי שאותיות קטנות ייקראו בבירור
    w, h = im.size
    parts = max(1, min(6, round(h / 1000))) if max(w, h) > 1600 else 1
    if parts > 1:
        step = h / parts
        ov = int(step * 0.12)
        for k in range(parts):
            crop = im.crop((0, max(0, int(k * step) - ov), w, min(h, int((k + 1) * step) + ov)))
            crop.thumbnail((2000, 2000))
            name = f"part{k + 1}.png"
            crop.save(os.path.join(d, name))
            files.append(name)
    return files


# חמש אפשרויות לכיוון התמונה. Claude בוחר באיזו מהן הכתב קריא.
ORIENTATIONS = {"A": None, "B": "ROTATE_180", "C": "ROTATE_270", "D": "ROTATE_90",
                "E": "FLIP_LEFT_RIGHT"}


def _fix_orientation(page, n):
    """מכין את העמוד בחמישה כיוונים, שואל את Claude באיזה מהם הכתב קריא, ומסובב בהתאם."""
    from PIL import Image
    d = page["dir"]
    path = os.path.join(d, "orig.png")
    with Image.open(path) as im:
        im = _trim(im.convert("RGB"))
    names = []
    for letter, how in ORIENTATIONS.items():
        cand = im.transpose(getattr(Image.Transpose, how)) if how else im.copy()
        cand.thumbnail((1400, 1400))
        names.append(f"orient_{letter}.png")
        cand.save(os.path.join(d, names[-1]))
    prompt = f"""בתמונות {", ".join(names)} מופיע אותו עמוד כתוב עברית (כתב יד או דפוס), בכל פעם בכיוון אחר:
רגיל, מסובב חצי סיבוב, מסובב רבע סיבוב לכל צד, והפוך כמו במראה.
קרא את כל חמש התמונות בעזרת הכלי Read, ונסה לקרוא בכל אחת כמה מילים.
באיזו תמונה העברית עומדת ישר וקריאה (שורות אופקיות, נקראות מימין לשמאל, אותיות לא הפוכות)?
החזר בין {BEGIN} ו-{END} אות אחת בלבד: A, B, C, D או E."""
    choice = _run_claude(prompt, d).strip().upper()[:1]
    for f in names:
        os.remove(os.path.join(d, f))
    how = ORIENTATIONS.get(choice)
    _apply_orientation(page, n, how)
    return how


def _apply_orientation(page, n, how):
    """מסובב את העמוד לפי כיוון שכבר נקבע (בלי לשאול את Claude)."""
    if not how:
        return
    from PIL import Image
    path = os.path.join(page["dir"], "orig.png")
    log.info("עמוד %s: התמונה לא הייתה ישרה (%s) - מתקן", n, how)
    with Image.open(path) as im:
        im = im.transpose(getattr(Image.Transpose, how))
    im.save(path)
    page["files"] = _render_page(im, page["dir"])


# ---------- שלושת השלבים ----------
def _files_desc(files):
    if len(files) == 1:
        return "קרא את התמונה full.png (בעזרת הכלי Read)."
    parts = ", ".join(files[1:])
    return (f"קרא בעזרת הכלי Read את full.png (כל העמוד, להבנת המבנה) ואת {parts} "
            f"(העמוד מחולק מלמעלה למטה לחלקים מוגדלים, עם חפיפה קטנה ביניהם - "
            f"אל תכפיל שורות שמופיעות בשני חלקים). תמלל לפי החלקים המוגדלים.")


def _pass_profile(pages_dir, pages):
    """לומד את כתב היד של הכותב מכמה עמודים, ומחזיר תיאור של צורת כל אות אצלו."""
    imgs = []
    for p in pages[:3]:
        rel = os.path.basename(p["dir"])
        files = p["files"][1:] or p["files"]  # מעדיפים את החלקים המוגדלים
        imgs += [f"{rel}/{f}" for f in files]
    imgs = imgs[:8]
    prompt = f"""אתה פליאוגרף מומחה לכתבי יד עבריים.
קרא בעזרת הכלי Read את התמונות: {", ".join(imgs)}. כולן מאותו מסמך ומאותו כותב.
אל תתמלל את הטקסט. המשימה: ללמוד את כתב היד של הכותב הזה, ולכתוב "מפתח אותיות" שישמש מעתיק
שצריך לזהות כל אות לפי הצורה שלה בלבד.
- לכל אות מא' עד ת' (כולל ך ם ן ף ץ): תאר בקצרה איך הכותב הזה כותב אותה.
- פרט במיוחד איך מבדילים אצלו בין אותיות שדומות זו לזו: ב/כ, ד/ר/ך, ה/ח/ת, ו/ז/י/ן, ט/מ, ס/ם, ע/צ, ג/נ, ש/ע, א/ח.
  ציין סימני זיהוי ממשיים מהכתב (זווית, זנב, חיבור לאות הבאה, גודל, קו עליון), לא תיאור כללי.
- ציין הרגלים של הכותב: איך הוא כותב גרש וגרשיים, קיצורים שחוזרים, איך הוא מוחק, איך הוא מסמן הוספה.
- אם יש גם דפוס (לא כתב יד), ציין זאת בקצרה.
החזר את המפתח בין {BEGIN} ו-{END}."""
    return _run_claude(prompt, pages_dir)


def _profile_block(profile):
    if not profile:
        return ""
    return f"""
מפתח האותיות של הכותב הזה (נלמד משאר המסמך). השתמש בו כדי לזהות כל אות לפי הצורה שלה:
----
{profile}
----
"""


def _pass_transcribe(page, n, total, profile="", mode="normal"):
    prompt = f"""אתה מעתיק מומחה לכתבי יד ודפוסים עבריים תורניים (תלמוד, ראשונים, אחרונים, שו"ת, כתבי יד ישנים, רש"י).
המשימה: תמלול מדויק, אות אחר אות, של עמוד {n} מתוך {total}.
{_files_desc(page["files"])}
{_profile_block(profile)}
{_rules(mode)}

החזר רק את התמלול, בין השורות {BEGIN} ו-{END}, בלי שום הסבר לפני או אחרי."""
    return _run_claude(prompt, page["dir"])


def _pass_verify(page, draft, profile="", mode="normal"):
    with open(os.path.join(page["dir"], "draft.txt"), "w", encoding="utf-8") as f:
        f.write(draft)
    prompt = f"""אתה מגיה מומחה לכתבי יד ודפוסים עבריים תורניים.
בקובץ draft.txt יש טיוטת תמלול של העמוד שבתמונות. {_files_desc(page["files"])}
{_profile_block(profile)}
קרא את draft.txt והשווה אותו לתמונה שורה אחר שורה, מילה אחר מילה ואות אחר אות:
- בדוק כל אות מול הצורה שלה בתמונה ומול מפתח האותיות של הכותב. תקן כל אות שהועתקה לא נכון
  (שים לב במיוחד לאותיות דומות: ב/כ, ד/ר/ך, ה/ח/ת, ו/ז/ן/י, ט/מ, ס/ם, ע/צ, ג/נ).
- חפש במיוחד מילים שנקראו "לפי הידע": שם של חכם, ספר, או ביטוי מוכר שנכתב בטיוטה, אבל צורות האותיות
  בתמונה לא מתאימות לו בדיוק. במקרה כזה כתוב את מה שהאותיות אומרות, גם אם יוצאת מילה לא מוכרת.
- ספור את האותיות בכל מילה: מספר האותיות בטקסט חייב להיות זהה למספר צורות האותיות בתמונה.
- הוסף שורות או מילים שהושמטו, ומחק מה שנוסף ואינו כתוב.
- ודא שלא "תוקן" כתיב לפי הזיכרון ושהגרשיים והגרש במקומם.
- ודא שמה שמחוק בדף לא נכתב, ושכל הוספה (מעל השורה, מתחת לה, בשוליים) נכנסה למקום הנכון בתוך הטקסט.
- כל אות בטיוטה שאתה לא בטוח בה לפי התמונה - החלף ב-? (? אחד לכל אות). ? בטיוטה שבמקומו
  האות בתמונה ברורה לך בוודאות - החלף באות. אל תוסיף ואל תמחק אותיות כשאתה עושה זאת.
- ודא שמילים ארמיות לא "תוקנו" לעברית ולהפך.
- ודא שאין בטקסט שום הערה או סימון שלך מלבד ? (סוגריים מרובעים, "מחוק", "הוספה", שלוש נקודות וכדומה).
  אם יש - הסר אותם וסדר את הטקסט לפי הכללים.

{_rules(mode)}

החזר את התמלול המתוקן כולו (לא רשימת שינויים), בין {BEGIN} ו-{END}, בלי הסבר."""
    return _run_claude(prompt, page["dir"])


def _pass_expand(page, exact, prev_tail):
    with open(os.path.join(page["dir"], "exact.txt"), "w", encoding="utf-8") as f:
        f.write(exact)
    ctx = f"\nלהקשר, סוף העמוד הקודם:\n{prev_tail}\n" if prev_tail else ""
    prompt = f"""אתה תלמיד חכם בקיא בראשי תיבות ובקיצורים של הספרות התורנית (תלמוד, פוסקים, מפרשים, שו"ת).
בקובץ exact.txt יש תמלול מדויק של עמוד. {_files_desc(page["files"])} (התמונה רק לעזרה בהקשר.)
{ctx}
המשימה: הוסף פענוח אחרי כל ראשי תיבות וכל קיצור, בסוגריים מרובעים, למשל:
  א"ר [אמר רבי]  ת"ש [תא שמע]  וכו' [וכולי]  רמב"ם [רבי משה בן מימון]  ע"ש [עיין שם]
  ה"נ [הכי נמי]  קמ"ל [קא משמע לן]  מ' [מסכת / מאמר - לפי ההקשר]  ש"מ [שמע מינה]
- פענח לפי ההקשר. אם יש כמה פענוחים אפשריים - כתוב את הסביר ואחריו ?, למשל: ר"ת [רבנו תם?]
- אם אינך יודע מה פירוש הקיצור - כתוב [?].
- מספרים בגימטריה נשארים באותיות עבריות, לא בספרות: פ"ג [פרק ג']  ה"ב [הלכה ב']  ע"ב [עמוד ב']
  סי' קכ"ג [סימן קכ"ג]. מספר שעומד לבד (כמו דף י"ד) - אל תוסיף לו פענוח, הוא לא ראשי תיבות.
- אסור לשנות, להוסיף או למחוק אף אות מהטקסט עצמו. מותר רק להוסיף " [פענוח]" מיד אחרי הקיצור.
- סימן ? בטקסט מציין אות לא ודאית - השאר אותו בדיוק במקומו, אל תחליף אותו באות.
  קיצור שיש בו ? - פענח רק אם הפענוח ברור גם בלי האות החסרה, אחרת כתוב [?].
- חלק מהטקסט בארמית - פענח גם קיצורים ארמיים כמו שהם (למשל: ת"ש [תא שמע], מ"ט [מאי טעמא]).
- אל תשתמש בסוגריים מרובעים לשום דבר אחר.

החזר את כל הטקסט עם הפענוחים, בין {BEGIN} ו-{END}, בלי הסבר."""
    return _run_claude(prompt, page["dir"])


# ---------- עבודות ----------
_q = queue.Queue()
_lock = threading.Lock()
_current = {"jid": None, "proc": None}  # העבודה שרצה עכשיו
_cancelled = set()  # עבודות שנמחקו בזמן שהן בתור או רצות


class Cancelled(Exception):
    pass


def _check_cancel():
    if _current["jid"] in _cancelled:
        raise Cancelled()


def _job_path(jid):
    return os.path.join(JOBS_DIR, jid)


def _save(job):
    p = os.path.join(_job_path(job["id"]), "job.json")
    with _lock:
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(job, f, ensure_ascii=False, indent=1)
        os.replace(p + ".tmp", p)


def get_job(jid):
    if not re.fullmatch(r"[0-9a-f]{12}", jid or ""):
        return None
    p = os.path.join(_job_path(jid), "job.json")
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def list_jobs():
    os.makedirs(JOBS_DIR, exist_ok=True)
    jobs = [get_job(j) for j in os.listdir(JOBS_DIR)]
    jobs = [j for j in jobs if j]
    jobs.sort(key=lambda j: j["created"], reverse=True)
    return jobs


def create_job(filename, data, expand=True, verify=True, mode="normal", owner=""):
    if len(data) > MAX_UPLOAD:
        raise ValueError("הקובץ גדול מדי (עד 80MB)")
    filename = os.path.basename(filename or "file")
    ext = os.path.splitext(filename)[1].lower()
    if ext != ".pdf" and ext not in IMAGE_EXT:
        raise ValueError("אפשר להעלות PDF או תמונה (JPG, PNG, WEBP, TIFF)")
    jid = uuid.uuid4().hex[:12]
    d = _job_path(jid)
    os.makedirs(d)
    with open(os.path.join(d, "source" + ext), "wb") as f:
        f.write(data)
    job = {"id": jid, "name": filename, "created": time.time(), "status": "queued",
           "expand": bool(expand), "verify": bool(verify),
           "mode": mode if mode in MODES else "normal",
           "owner": owner or "",
           "pages": 0, "done": 0, "step": "ממתין בתור", "error": None, "warnings": []}
    _save(job)
    _q.put(jid)
    return job


def delete_job(jid):
    """מוחק עבודה וכל הקבצים שלה. אם היא רצה עכשיו - עוצר אותה."""
    if not get_job(jid):
        return False
    _cancelled.add(jid)
    proc = _current["proc"]
    if _current["jid"] == jid and proc:
        proc.kill()
    shutil.rmtree(_job_path(jid), ignore_errors=True)
    return True


def delete_finished(owner=None):
    """מוחק את כל העבודות שהסתיימו או נכשלו (של משתמש מסוים, או של כולם). מחזיר כמה נמחקו."""
    n = 0
    for job in list_jobs():
        if owner is not None and job.get("owner", "") != owner:
            continue
        if job["status"] in ("done", "error") and delete_job(job["id"]):
            n += 1
    return n


def source_path(jid):
    """הקובץ המקורי שהועלה."""
    d = _job_path(jid)
    if not get_job(jid):
        return None
    found = [f for f in os.listdir(d) if f.startswith("source")]
    return os.path.join(d, found[0]) if found else None


def page_image(jid, n):
    """תמונת העמוד (אחרי סיבוב וחיתוך שוליים), להשוואה מול התמלול."""
    if not get_job(jid) or not str(n).isdigit():
        return None
    p = os.path.join(_job_path(jid), "pages", f"p{int(n):03d}", "full.png")
    return p if os.path.exists(p) else None


def page_texts(jid, kind):
    """רשימת התמלולים לפי עמודים."""
    job = get_job(jid)
    if not job:
        return []
    if not job.get("expand"):
        kind = "exact"
    name = "out_expanded.txt" if kind == "expanded" else "out_exact.txt"
    out = []
    for n in range(1, job.get("done", 0) + 1):
        p = os.path.join(_job_path(jid), "pages", f"p{n:03d}", name)
        if not os.path.exists(p):
            break
        with open(p, encoding="utf-8") as f:
            out.append(f.read())
    if len(out) == job.get("done", 0):
        return out
    # עבודות ישנות: מחלקים את הקובץ המלא לפי כותרות העמודים
    full = output_path(jid, kind)
    if not full:
        return []
    with open(full, encoding="utf-8") as f:
        text = f.read()
    parts = re.split(r"^===== עמוד \d+ =====\n", text, flags=re.M)
    return [p.strip("\n") for p in parts if p.strip()] if len(parts) > 1 else [text]


def output_path(jid, kind):
    name = {"exact": "exact.txt", "expanded": "expanded.txt"}.get(kind)
    p = os.path.join(_job_path(jid), name) if name else None
    return p if p and os.path.exists(p) else None


def _process(jid):
    job = get_job(jid)
    d = _job_path(jid)
    src = next(os.path.join(d, f) for f in os.listdir(d) if f.startswith("source"))
    job.update(status="running", step="מכין את העמודים", started=time.time())
    _save(job)
    pages = _prepare_pages(d, src)
    job["pages"] = len(pages)
    _save(job)

    def status(text):
        _check_cancel()
        job["step"] = text
        _save(job)

    # 1. כיוון הדף: נבדק רק בעמוד הראשון, ושאר העמודים מסובבים באותו אופן (חוסך מכסה)
    status("בדיקת כיוון התמונה (עמוד ראשון)")
    how = _fix_orientation(pages[0], 1)
    for n, page in enumerate(pages[1:], 2):
        _apply_orientation(page, n, how)
    if how:
        job["warnings"].append("התמונה הייתה הפוכה או מסובבת, וכל העמודים סובבו אוטומטית לפי העמוד הראשון")

    # 2. לימוד כתב היד של הכותב מתוך המסמך
    status("לומד את כתב היד של הכותב")
    profile = _pass_profile(os.path.join(d, "pages"), pages)
    with open(os.path.join(d, "handwriting.txt"), "w", encoding="utf-8") as f:
        f.write(profile + "\n")

    # 3. תמלול כל עמוד
    exact_all, expanded_all = [], []
    for n, page in enumerate(pages, 1):
        head = f"===== עמוד {n} =====" if len(pages) > 1 else ""

        def step(name):
            status(f"עמוד {n} מתוך {len(pages)}: {name}")

        step("תמלול אות אחר אות")
        text = _pass_transcribe(page, n, len(pages), profile, job.get("mode", "normal"))
        if job["verify"]:
            step("הגהה מול התמונה")
            text = _pass_verify(page, text, profile, job.get("mode", "normal"))
        exact_all.append((head + "\n" if head else "") + text)

        if job["expand"]:
            step("פענוח ראשי תיבות")
            prev = exact_all[-2][-400:] if len(exact_all) > 1 else ""
            expanded = None
            for _ in range(2):
                cand = _pass_expand(page, text, prev)
                if _only_added_brackets(text, cand):
                    expanded = cand
                    break
            if expanded is None:
                job["warnings"].append(
                    f"עמוד {n}: הפענוח שינה את הטקסט המקורי, ולכן בעמוד הזה בקובץ עם הפענוח מופיע התמלול בלי פענוח")
                expanded = text
            expanded_all.append((head + "\n" if head else "") + expanded)

        # התמלול של העמוד לבד - לתצוגת ההשוואה מול התמונה
        with open(os.path.join(page["dir"], "out_exact.txt"), "w", encoding="utf-8") as f:
            f.write(text + "\n")
        if job["expand"]:
            with open(os.path.join(page["dir"], "out_expanded.txt"), "w", encoding="utf-8") as f:
                f.write(expanded + "\n")

        job["done"] = n
        _save(job)
        # שומרים כבר תוך כדי, כדי שאפשר יהיה להוריד חלקי
        with open(os.path.join(d, "exact.txt"), "w", encoding="utf-8") as f:
            f.write("\n\n".join(exact_all) + "\n")
        if job["expand"]:
            with open(os.path.join(d, "expanded.txt"), "w", encoding="utf-8") as f:
                f.write("\n\n".join(expanded_all) + "\n")

    job.update(status="done", step="הסתיים", finished=time.time())
    _save(job)


def _worker():
    while True:
        jid = _q.get()
        if jid in _cancelled or not get_job(jid):
            continue  # נמחקה בזמן שחיכתה בתור
        _current["jid"] = jid
        try:
            _process(jid)
        except Exception as e:
            if jid in _cancelled:
                log.info("עבודת תמלול %s נמחקה ונעצרה", jid)
                shutil.rmtree(_job_path(jid), ignore_errors=True)
                continue
            log.exception("תמלול נכשל")
            job = get_job(jid)
            if job:
                job.update(status="error", error=str(e) or e.__class__.__name__, finished=time.time())
                _save(job)
        finally:
            _current["jid"] = None


def start():
    """מפעיל את התור. עבודות שנקטעו (למשל בהפעלה מחדש של השרת) מתחילות מחדש."""
    os.makedirs(JOBS_DIR, exist_ok=True)
    for job in sorted(list_jobs(), key=lambda j: j["created"]):
        if job["status"] in ("queued", "running"):
            shutil.rmtree(os.path.join(_job_path(job["id"]), "pages"), ignore_errors=True)
            job.update(status="queued", step="ממתין בתור", done=0, warnings=[])
            _save(job)
            _q.put(job["id"])
    threading.Thread(target=_worker, daemon=True).start()
