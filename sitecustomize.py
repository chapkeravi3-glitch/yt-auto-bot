"""फ़ोटो सुधार: चेहरा न कटे, चौड़ी फ़ोटो पूरी दिखे, स्टैंड वीडियो में बेमेल फ़ोटो न लगे।
workflow में PYTHONPATH: . होने पर Python इसे अपने-आप चलाता है।"""
import base64
import io
import json
import os
import shutil
import subprocess
import sys

_rmtree = shutil.rmtree
_detector = None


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
    kept = min(ratio, 1 / ratio)                      # सीधे काटने पर फ़ोटो का कितना हिस्सा बचेगा
    faces = _faces(im)
    scale = max(W / im.width, H / im.height)
    cw, ch = W / scale, H / scale                     # मूल फ़ोटो में काटने की खिड़की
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
    """Gemini से पूछता है कि फ़ोटो विषय से मेल खाती है या नहीं। जाँच न हो पाए तो True"""
    try:
        import requests
        from PIL import Image
        im = Image.open(path).convert("RGB")
        im.thumbnail((640, 640))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        try:
            with open("config.json", encoding="utf-8") as f:
                models = json.load(f).get("gemini_models", ["gemini-2.5-flash"])
        except Exception:
            models = ["gemini-2.5-flash"]
        ask = (f'This photo is meant to illustrate "{subject}" in a video. Answer NO if it clearly shows '
               "something else, or is mainly a logo, map, chart, signature or text. Otherwise YES. "
               "One word only.")
        body = {"contents": [{"parts": [{"text": ask}, {"inline_data": {
            "mime_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}}]}]}
        for model in models[:3]:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              params={"key": os.environ["GEMINI_API_KEY"].strip()}, json=body, timeout=60)
            if r.status_code == 200:
                parts = r.json()["candidates"][0]["content"]["parts"]
                return not "".join(p.get("text", "") for p in parts).strip().upper().startswith("NO")
        print("  [photo_fix] फ़ोटो जाँच नहीं हो पाई (Gemini)", flush=True)
    except Exception as e:
        print(f"  [photo_fix] फ़ोटो जाँच नहीं हो पाई: {type(e).__name__}", flush=True)
    return True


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
            return original(*args, **kw)              # सामान्य वीडियो में पुरानी जाँच ही चलेगी
        subject = args[0][0]
        for n in range(4):
            a = list(args)
            a[4] = args[4] + n * 100                  # हर कोशिश की अलग फ़ाइल
            media = original(*a, **kw)
            if not media or media["kind"] != "image" or _matches(media["path"], subject):
                return media
            print(f"  [photo_fix] बेमेल फ़ोटो हटाई ({subject}), दूसरी ढूँढ रहे हैं", flush=True)
        return None

    finder.pick_media = pick_media
    finder._checked = True


def _hooked(path, *args, **kw):
    # हर वीडियो स्क्रिप्ट शुरू में 'work' फ़ोल्डर साफ़ करती है, तब तक सारे हिस्से लोड हो चुके होते हैं
    if os.path.basename(str(path)) == "work":
        try:
            _patch()
        except Exception as e:
            print(f"[photo_fix] नहीं जुड़ा: {e}", flush=True)
    return _rmtree(path, *args, **kw)


shutil.rmtree = _hooked
