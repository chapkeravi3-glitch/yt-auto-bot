"""फ़ोटो सुधार: चेहरा न कटे, और स्टैंड वीडियो के लिए सही फ़ोटो कई जगह से खोजे।
workflow में PYTHONPATH: . होने पर Python इसे अपने-आप चलाता है।"""
import base64
import io
import os
import shutil
import subprocess
import sys

_rmtree = shutil.rmtree
_detector = None
UA = {"User-Agent": "yt-auto-bot/1.0 (https://github.com/chapkeravi3-glitch/yt-auto-bot)"}


def _faces(im):
    """चेहरों के डिब्बे (x, y, w, h)। पहचान न चले तो खाली सूची"""
    global _detector
    if _detector is False:
        return []
    try:
        if _detector is None:
            try:
                import cv2
            except ImportError:
                subprocess.run([sys.executable, "-m", "pip", "install", "-q",
                                "opencv-python-headless<5"], check=True, timeout=240,
                               env={**os.environ, "PYTHONPATH": ""})
                import cv2
            _detector = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        if _detector.empty():
            raise RuntimeError("चेहरे वाली फ़ाइल नहीं मिली")
        import numpy as np
        k = min(1.0, 900 / max(im.size))
        small = im.convert("L").resize((max(1, int(im.width * k)), max(1, int(im.height * k))))
        found = _detector.detectMultiScale(np.array(small), 1.1, 6, minSize=(40, 40))
        return [tuple(int(v / k) for v in f) for f in found]
    except Exception as e:
        print(f"  [photo_fix] चेहरा पहचान नहीं चली: {str(e)[:100]}", flush=True)
        _detector = False
        return []


def smart(im, W, H, top=None):
    from PIL import Image, ImageEnhance, ImageFilter
    im = im.convert("RGB")
    ratio = (im.width / im.height) / (W / H)
    kept = min(ratio, 1 / ratio)
    faces = _faces(im)
    scale = max(W / im.width, H / im.height)
    cw, ch = W / scale, H / scale
    box = None
    if faces:
        box = (min(f[0] for f in faces), min(f[1] for f in faces),
               max(f[0] + f[2] for f in faces), max(f[1] + f[3] for f in faces))
    fits = box and box[2] - box[0] <= cw * 0.7 and box[3] - box[1] <= ch * 0.7
    if kept >= 0.75 or (kept >= 0.5 and fits):
        cx = (box[0] + box[2]) / 2 if box else im.width / 2
        x = min(max(cx - cw / 2, 0), im.width - cw)
        cy = (box[1] + box[3]) / 2 - ch * 0.35 if box else (im.height - ch) * 0.25
        y = min(max(cy, 0), im.height - ch)
        return im.resize((W, H), Image.LANCZOS, box=(x, y, x + cw, y + ch))
    bg = im.resize((W, H), Image.LANCZOS, box=((im.width - cw) / 2, (im.height - ch) / 2,
                                               (im.width + cw) / 2, (im.height + ch) / 2))
    bg = ImageEnhance.Brightness(bg.filter(ImageFilter.GaussianBlur(W // 30))).enhance(0.55)
    k = min(W * 0.84 / im.width, H * 0.80 / im.height)
    fg = im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS)
    y = int(H * top) if top is not None else int((H - fg.height) * 0.45)
    bg.paste(fg, ((W - fg.width) // 2, min(y, H - fg.height)))
    return bg


def _matches(path, subject):
    """Gemini की जाँच: True = सही, False = बेमेल या जाँच नहीं हो पाई"""
    try:
        import requests
        from PIL import Image
        im = Image.open(path).convert("RGB")
        im.thumbnail((640, 640))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        keys = (os.environ.get("GEMINI_API_KEYS", "") + "," + os.environ.get("GEMINI_API_KEY", ""))
        keys = [k.strip() for k in keys.replace("\n", ",").split(",") if k.strip()]
        ask = (f'Is this a photograph that fits "{subject}"? Answer NO for unrelated things, '
               "advertisements, banners, collages, logos or large text. Reply only YES or NO.")
        body = {"contents": [{"parts": [{"text": ask}, {"inline_data": {
            "mime_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}}]}]}
        for key in keys[:3]:
            for model in ("gemini-2.5-flash", "gemini-flash-latest"):
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    params={"key": key}, json=body, timeout=60)
                if r.status_code == 200:
                    parts = r.json()["candidates"][0]["content"]["parts"]
                    return "".join(p.get("text", "") for p in parts).strip().upper().startswith("YES")
                print(f"  [photo_fix] जाँच नहीं हुई: {model} {r.status_code}", flush=True)
    except Exception as e:
        print(f"  [photo_fix] जाँच में दिक्कत: {type(e).__name__}", flush=True)
    return False


def _download(url, path):
    """फ़ोटो उतारता है; छोटी या खराब हो तो False"""
    try:
        import requests
        from PIL import Image
        r = requests.get(url, headers=UA, timeout=30)
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("RGB")
        if min(im.size) < 400:
            return False
        im.save(path, "JPEG", quality=93)
        return True
    except Exception:
        return False


def _wiki(subject, path):
    """1. Wikipedia पन्ने की मुख्य (मुफ़्त लाइसेंस वाली) फ़ोटो"""
    import requests
    r = requests.get("https://en.wikipedia.org/w/api.php", headers=UA, timeout=30, params={
        "action": "query", "format": "json", "generator": "search", "gsrsearch": subject,
        "gsrlimit": 1, "prop": "pageimages", "piprop": "thumbnail|name", "pithumbsize": 1280,
        "pilicense": "free"})
    for page in r.json().get("query", {}).get("pages", {}).values():
        url = page.get("thumbnail", {}).get("source")
        if url and _download(url, path):
            return "Wikimedia Commons: " + page.get("pageimage", "")
    return None


def _commons(subject, path):
    """2. Wikimedia Commons में खोज"""
    import requests
    r = requests.get("https://commons.wikimedia.org/w/api.php", headers=UA, timeout=30, params={
        "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
        "gsrsearch": subject + " filetype:bitmap", "gsrlimit": 6, "prop": "imageinfo",
        "iiprop": "url", "iiurlwidth": 1280})
    pages = r.json().get("query", {}).get("pages", {}).values()
    for page in sorted(pages, key=lambda p: p.get("index", 0)):
        url = page.get("imageinfo", [{}])[0].get("thumburl")
        if url and _download(url, path) and _matches(path, subject):
            return "Wikimedia Commons: " + page.get("title", "")
    return None


def _ddg(subject, path):
    """3. DuckDuckGo इमेज खोज"""
    from ddgs import DDGS
    for item in list(DDGS().images(subject + " photo", max_results=8)):
        if _download(item.get("image", ""), path) and _matches(path, subject):
            return item.get("url", "")
    return None


def _patch():
    for name in ("main", "__main__", "stat_video"):
        m = sys.modules.get(name)
        if m is None or getattr(m, "_photo_fixed", False):
            continue
        if hasattr(m, "cover"):
            m.cover = lambda im, W, H: smart(im, W, H)
            m._photo_fixed = True
        if hasattr(m, "cover_top"):
            m.cover_top = lambda im, W, H, focus=0.25: smart(im, W, H, top=0.19)
            m._photo_fixed = True
        if getattr(m, "_photo_fixed", False):
            print(f"🖼 photo_fix चालू ({name})", flush=True)
        finder = getattr(m, "IF", None)
        if finder and not getattr(finder, "_checked", False):
            _wrap(finder)


def _wrap(finder):
    original = finder.pick_media

    def pick_media(*args, **kw):
        director = args[16] if len(args) > 16 else {}
        if not isinstance(director, dict) or director.get("enabled", True):
            return original(*args, **kw)
        subject = args[0][0]
        path = os.path.join(str(args[3]), "found.jpg")
        for source in (_wiki, _commons, _ddg):
            try:
                credit = source(subject, path)
            except Exception as e:
                print(f"  [photo_fix] {source.__name__[1:]} नहीं चला: {type(e).__name__}", flush=True)
                continue
            if credit is not None:
                print(f"  [photo_fix] फ़ोटो मिली: {source.__name__[1:]} ({subject})", flush=True)
                return {"path": path, "kind": "image", "credit": credit}
            print(f"  [photo_fix] {source.__name__[1:]} पर सही फ़ोटो नहीं", flush=True)
        try:
            media = original(*args, **kw)
            if media and media["kind"] == "image" and _matches(media["path"], subject):
                return media
        except Exception as e:
            print(f"  [photo_fix] पुरानी खोज नहीं चली: {type(e).__name__}", flush=True)
        from PIL import Image
        Image.new("RGB", (1080, 1920), (30, 45, 100)).save(path)
        print(f"  [photo_fix] कहीं फ़ोटो नहीं मिली ({subject}), सादा बैकग्राउंड", flush=True)
        return {"path": path, "kind": "image", "credit": ""}

    finder.pick_media = pick_media
    finder._checked = True


def _hooked(path, *args, **kw):
    if os.path.basename(str(path)) == "work":
        try:
            _patch()
        except Exception as e:
            print(f"[photo_fix] नहीं जुड़ा: {e}", flush=True)
    return _rmtree(path, *args, **kw)


shutil.rmtree = _hooked
# ---- सुधार 2: चालू Gemini मॉडल, और जाँच बंद हो तब भी भरोसे वाली फ़ोटो ----
def _matches(path, subject):
    """True = सही, False = बेमेल, None = जाँच नहीं हो पाई"""
    try:
        import requests
        from PIL import Image
        im = Image.open(path).convert("RGB")
        im.thumbnail((640, 640))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        key = os.environ["GEMINI_API_KEY"].strip()
        ask = (f'Is this a picture (photo, painting or statue) that fits "{subject}"? Answer NO for '
               "unrelated things, advertisements, collages, logos or large text. Reply only YES or NO.")
        body = {"contents": [{"parts": [{"text": ask}, {"inline_data": {
            "mime_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}}]}]}
        main = sys.modules.get("main") or sys.modules.get("__main__")
        lister = getattr(main, "list_gemini_models", None)
        models = (lister(key)[:4] if lister else []) + ["gemini-flash-lite-latest", "gemini-flash-latest"]
        for model in models:
            try:
                r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                                  params={"key": key}, json=body, timeout=45)
                if r.status_code == 200:
                    parts = r.json()["candidates"][0]["content"]["parts"]
                    return "".join(p.get("text", "") for p in parts).strip().upper().startswith("YES")
                print(f"  [photo_fix] जाँच नहीं हुई: {model} {r.status_code}", flush=True)
            except Exception as e:
                print(f"  [photo_fix] जाँच में दिक्कत: {model} {type(e).__name__}", flush=True)
    except Exception as e:
        print(f"  [photo_fix] जाँच में दिक्कत: {type(e).__name__}", flush=True)
    return None


def _download(url, path):
    try:
        import requests
        from PIL import Image
        r = requests.get(url, headers=UA, timeout=30)
        if r.status_code == 429:
            import time
            time.sleep(10)
            r = requests.get(url, headers=UA, timeout=30)
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("RGB")
        if min(im.size) < 250:
            print(f"  [photo_fix] फ़ोटो बहुत छोटी: {im.size}", flush=True)
            return False
        im.save(path, "JPEG", quality=93)
        return True
    except Exception as e:
        print(f"  [photo_fix] डाउनलोड नहीं हुआ: {str(e)[:120]}", flush=True)
        return False


def _commons(subject, path):
    """Commons खोज। जाँच बंद हो तो वही फ़ोटो लो जिसके नाम में विषय लिखा हो"""
    import requests
    words = [w.strip(",.()").lower() for w in subject.split() if len(w.strip(",.()")) > 3]
    main_word = words[0] if words else subject.lower()
    r = requests.get("https://commons.wikimedia.org/w/api.php", headers=UA, timeout=30, params={
        "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
        "gsrsearch": subject.split(",")[0] + " filetype:bitmap", "gsrlimit": 8,
        "prop": "imageinfo", "iiprop": "url", "iiurlwidth": 1280})
    if r.status_code != 200:
        print(f"  [photo_fix] Commons ने {r.status_code} दिया", flush=True)
        return None
    pages = r.json().get("query", {}).get("pages", {}).values()
    for page in sorted(pages, key=lambda p: p.get("index", 0)):
        title = page.get("title", "")
        url = page.get("imageinfo", [{}])[0].get("thumburl")
        if url and _download(url, path):
            ok = _matches(path, subject)
            if ok or (ok is None and main_word in title.lower()):
                return "Wikimedia Commons: " + title
    return None
