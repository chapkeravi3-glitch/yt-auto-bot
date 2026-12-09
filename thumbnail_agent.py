#!/usr/bin/env python3
"""
thumbnail_agent.py  -  yt-auto-bot ke liye "Packaging Agent"

Ye ek hi file hai jo har video ke liye ye sab banati hai:
  1. Gemini se best TITLE (curiosity wala, 70 akshar ke andar)
  2. Gemini se THUMBNAIL ka chhota bada text + ek highlight shabd
  3. Gemini se 3 sahi HASHTAGS + 10-15 TAGS + DESCRIPTION
  4. Photo ke upar 1280x720 ka professional thumbnail (Pillow se, free)
  5. Thumbnail aur metadata YouTube par apne-aap lagana (thumbnails.set)

Sab kuch FREE hai. Gemini fail ho (429/503) to apne-aap fallback chalta hai,
isliye bot kabhi rukta nahi.

---------------------------------------------------------------------------
main.py MEIN JODNA  (sirf EK jagah, 2 line)
---------------------------------------------------------------------------
main.py me sabse neeche `if __name__ == "__main__":` ke theek upar ye 2 line:

    import thumbnail_agent
    thumbnail_agent.install(sys.modules[__name__])

Bas. Iske baad bot apne-aap:
  - script banne par title / hashtags / tags / description sudharta hai
  - saari photo/clip me se sabse achhi chunke naya thumbnail banata hai
  - YouTube par wahi thumbnail lagata hai (upload() pehle jaisa hi chalta hai)
Agar kuch bhi fail ho to bot purane tareeke par chalta rahta hai.
Font aur requirements me kuch badalna nahi hai (main.py ka font already use hota hai).

Test (bina YouTube ke):
    python thumbnail_agent.py --topic "चीन की सबसे ऊँची इमारत" --channel fact --photo photo.jpg
"""
import argparse
import json
import os
import re
import sys
import time

import requests
from PIL import (Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont,
                 ImageOps, ImageStat, features)

W, H = 1280, 720

# --------------------------------------------------------------------------
# Channel ke hisaab se style
# --------------------------------------------------------------------------
STYLES = {
    "fact": dict(accent=(255, 214, 0), bg=((6, 16, 52), (0, 96, 170)),
                 badge="FACT", defaults=["#facts", "#amazingfacts", "#hindifacts"]),
    "movie": dict(accent=(255, 70, 70), bg=((28, 0, 0), (130, 0, 24)),
                  badge="MOVIE", defaults=["#bollywood", "#movies", "#trending"]),
    "cricket": dict(accent=(70, 230, 120), bg=((0, 28, 20), (0, 112, 72)),
                    badge="CRICKET", defaults=["#cricket", "#cricketnews", "#shorts"]),
    "default": dict(accent=(255, 214, 0), bg=((10, 10, 30), (60, 60, 140)),
                    badge="NEW", defaults=["#trending", "#viral", "#hindi"]),
}


def pick_style(channel):
    n = (channel or "").lower()
    if any(k in n for k in ("movie", "film", "bollywood", "मूवी", "फिल्म")):
        return STYLES["movie"]
    if any(k in n for k in ("cricket", "क्रिकेट", "ipl")):
        return STYLES["cricket"]
    if any(k in n for k in ("fact", "फैक्ट", "gyan", "ज्ञान")):
        return STYLES["fact"]
    return STYLES["default"]


# --------------------------------------------------------------------------
# Font
# --------------------------------------------------------------------------
FONT_CANDIDATES = [
    os.environ.get("THUMB_FONT", ""),
    "fonts/NotoSansDevanagari-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagariUI-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def load_font(size):
    try:
        layout = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
    except Exception:
        layout = None
    for p in FONT_CANDIDATES:
        if p and os.path.exists(p):
            try:
                if layout is not None:
                    return ImageFont.truetype(p, size, layout_engine=layout)
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default()


# --------------------------------------------------------------------------
# Gemini (free) - retry ke saath
# --------------------------------------------------------------------------
def gemini_json(prompt, retries=4):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return None
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.9},
    }
    for i in range(retries):
        try:
            r = requests.post(url, params={"key": key}, json=body, timeout=60)
            if r.status_code == 200:
                text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
                return json.loads(text)
            if r.status_code in (429, 500, 503):
                time.sleep(6 * (i + 1))
                continue
            print("Gemini error", r.status_code, r.text[:200])
            break
        except Exception as e:  # network / json
            print("Gemini exception:", e)
            time.sleep(3)
    return None


PROMPT = """You are a YouTube packaging expert for Hindi/Indian audiences.
Channel type: {channel}
Video topic: {topic}
Script (short): {script}

Return ONLY JSON with these keys:
- "title": best single title, max 70 characters, curiosity-driven but TRUE to the video, Hindi (Devanagari) or natural Hinglish
- "alt_titles": 4 other title options
- "thumb_text": 2 to 4 words, max 22 characters, big punchy thumbnail text (Hindi Devanagari preferred), must match the video, no lies
- "highlight": ONE word taken exactly from thumb_text that deserves the accent colour
- "hashtags": exactly 3 hashtags, specific to this topic (not generic spam), each starting with #, no spaces
- "tags": 12 search tags (mix of Hindi and English, no # sign)
- Use ONLY facts present in the script above. Never invent anything.
- "description": 3 to 4 lines: first line is a hook with the main keyword, then short summary, then a call to subscribe. No hashtags inside.
"""


def _fallback_package(topic, channel):
    words = [w for w in re.split(r"\s+", topic.strip()) if w]
    thumb = ""
    for w in words[:4]:
        if len((thumb + " " + w).strip()) > 22:
            break
        thumb = (thumb + " " + w).strip()
    thumb = thumb or (words[0][:22] if words else "देखिए")
    style = pick_style(channel)
    tag_words = ["#" + re.sub(r"\W+", "", w) for w in words[:3] if re.sub(r"\W+", "", w)]
    hashtags = (tag_words + style["defaults"])[:3]
    return {
        "title": topic.strip()[:70],
        "alt_titles": [],
        "thumb_text": thumb,
        "highlight": words[0] if words else "",
        "hashtags": hashtags,
        "tags": [w for w in words[:10]] + [h.lstrip("#") for h in style["defaults"]],
        "description": f"{topic.strip()}\n\nऐसे और वीडियो के लिए चैनल को सब्सक्राइब करें।",
    }


def build_package(topic, script="", channel="", language="hindi", llm=None, label=None):
    """Title, thumbnail text, hashtags, tags, description - sab ek saath.
    llm: koi function prompt->dict (main.py ka Gemini); na ho to apna Gemini call."""
    prompt = PROMPT.format(channel=label or channel or "general",
                           topic=topic, script=(script or "")[:1800])
    data = (llm or gemini_json)(prompt)
    base = _fallback_package(topic, channel)
    if isinstance(data, dict):
        for k in base:
            if data.get(k):
                base[k] = data[k]
    pkg = base
    pkg["from_llm"] = isinstance(data, dict) and bool(data.get("title"))

    # saaf-safai
    pkg["title"] = str(pkg["title"]).strip()[:95]
    tt = str(pkg["thumb_text"]).strip()
    if len(tt) > 28:
        tt = " ".join(tt.split()[:4])
        tt = tt if len(tt) <= 28 else tt.split()[0]
    pkg["thumb_text"] = tt
    if pkg["highlight"] not in pkg["thumb_text"].split():
        parts = pkg["thumb_text"].split()
        pkg["highlight"] = max(parts, key=len) if parts else ""

    hs = []
    for h in pkg["hashtags"]:
        h = "#" + re.sub(r"[^\w]", "", str(h).lstrip("#"))
        if len(h) > 1 and h.lower() not in [x.lower() for x in hs]:
            hs.append(h)
    for h in pick_style(channel)["defaults"]:
        if len(hs) >= 3:
            break
        if h.lower() not in [x.lower() for x in hs]:
            hs.append(h)
    pkg["hashtags"] = hs[:3]

    tags, total = [], 0
    for t in pkg["tags"]:
        t = str(t).replace("#", "").strip()
        if t and total + len(t) + 1 < 450 and t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
            total += len(t) + 1
    pkg["tags"] = tags

    pkg["description_plain"] = str(pkg["description"]).strip()
    pkg["description"] = (pkg["description_plain"]
                          + "\n\n" + " ".join(pkg["hashtags"]))[:4800]
    return pkg


# --------------------------------------------------------------------------
# Thumbnail
# --------------------------------------------------------------------------
def photo_score(path):
    """Sabse saaf aur achhi roshni wali photo chunne ke liye."""
    try:
        im = Image.open(path).convert("L")
        im.thumbnail((400, 400))
        edges = ImageStat.Stat(im.filter(ImageFilter.FIND_EDGES)).var[0]
        mean = ImageStat.Stat(im).mean[0]
        light = 1.0 if 55 <= mean <= 200 else 0.5
        big = 1.0 if min(Image.open(path).size) >= 600 else 0.6
        return edges * light * big
    except Exception:
        return -1


def best_photo(paths):
    if isinstance(paths, str):
        paths = [paths]
    paths = [p for p in (paths or []) if p and os.path.exists(p)]
    return max(paths, key=photo_score) if paths else None


def _cover(im, w, h):
    return ImageOps.fit(im, (w, h), method=Image.LANCZOS, centering=(0.5, 0.4))


def _background(photo, style):
    if photo:
        try:
            im = _cover(Image.open(photo).convert("RGB"), W, H)
            im = ImageEnhance.Color(im).enhance(1.3)
            im = ImageEnhance.Contrast(im).enhance(1.12)
            im = ImageEnhance.Sharpness(im).enhance(1.4)
            return im
        except Exception as e:
            print("photo error:", e)
    c1, c2 = style["bg"]
    mask = Image.linear_gradient("L").resize((W, H))
    return Image.composite(Image.new("RGB", (W, H), c2), Image.new("RGB", (W, H), c1), mask)


def _measure(draw, text, font, sw):
    b = draw.textbbox((0, 0), text, font=font, stroke_width=sw)
    return b[2] - b[0], b[3] - b[1]


def _layout(draw, words, max_w, max_h):
    """Sabse bada font jo text ko max 3 line me box ke andar fit kare."""
    for size in range(190, 54, -6):
        font = load_font(size)
        sw = max(4, size // 14)
        space = _measure(draw, " ", font, 0)[0] or size // 4
        lines, cur, cur_w = [], [], 0
        for w in words:
            ww = _measure(draw, w, font, sw)[0]
            add = ww if not cur else space + ww
            if cur and cur_w + add > max_w:
                lines.append(cur)
                cur, cur_w = [w], ww
            else:
                cur.append(w)
                cur_w += add
        if cur:
            lines.append(cur)
        line_h = int(size * 1.28)
        if len(lines) <= 3 and len(lines) * line_h <= max_h and \
                all(sum(_measure(draw, w, font, sw)[0] for w in ln) + space * (len(ln) - 1) <= max_w
                    for ln in lines):
            return font, sw, space, lines, line_h
    font = load_font(54)
    return font, 4, 14, [words], 70


def make_thumbnail(photo_paths, thumb_text, highlight, channel, out_path="thumb.jpg"):
    style = pick_style(channel)
    photo = best_photo(photo_paths)
    img = _background(photo, style).convert("RGBA")

    # left side gaadha gradient taaki text saaf padhe
    grad = ImageOps.invert(Image.linear_gradient("L").rotate(90, expand=True)).resize((W, H))
    alpha = grad.point(lambda v: int(min(225, v * 1.6)))
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shade.putalpha(alpha)
    img = Image.alpha_composite(img, shade)

    # neeche halka kaala patta
    bottom = Image.linear_gradient("L").resize((W, H)).point(lambda v: int(max(0, v - 140) * 1.3))
    sh2 = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh2.putalpha(bottom)
    img = Image.alpha_composite(img, sh2)

    draw = ImageDraw.Draw(img)
    words = str(thumb_text).split() or ["देखिए"]
    font, sw, space, lines, line_h = _layout(draw, words, 800, 520)
    total_h = len(lines) * line_h
    y = (H - total_h) // 2 + 20
    hl = (highlight or "").strip().lower()
    for ln in lines:
        x = 56
        for w in ln:
            color = style["accent"] if w.lower() == hl else (255, 255, 255)
            draw.text((x + 5, y + 6), w, font=font, fill=(0, 0, 0, 255),
                      stroke_width=sw, stroke_fill=(0, 0, 0, 255))
            draw.text((x, y), w, font=font, fill=color,
                      stroke_width=sw, stroke_fill=(0, 0, 0, 255))
            x += _measure(draw, w, font, sw)[0] + space
        y += line_h

    # upar-bayen badge
    bf = load_font(34)
    bw = _measure(draw, style["badge"], bf, 0)[0] + 44
    draw.rounded_rectangle((40, 34, 40 + bw, 92), radius=14, fill=style["accent"])
    draw.text((62, 40), style["badge"], font=bf, fill=(0, 0, 0, 255))

    # neeche accent line
    draw.rectangle((0, H - 14, W, H), fill=style["accent"])

    out = img.convert("RGB")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    q = 92
    while True:
        out.save(out_path, "JPEG", quality=q, optimize=True)
        if os.path.getsize(out_path) < 1_900_000 or q <= 60:  # YouTube limit 2MB
            break
        q -= 8
    return out_path


# --------------------------------------------------------------------------
# YouTube par lagana
# --------------------------------------------------------------------------
def upload_thumbnail(youtube, video_id, path):
    from googleapiclient.http import MediaFileUpload
    try:
        youtube.thumbnails().set(
            videoId=video_id,
            media_body=MediaFileUpload(path, mimetype="image/jpeg"),
        ).execute()
        print("Thumbnail lag gaya:", video_id)
        return True
    except Exception as e:
        msg = str(e)
        if "403" in msg or "forbidden" in msg.lower():
            print("Thumbnail nahi laga: channel verify (phone number) nahi hai "
                  "ya API permission kam hai. YouTube Studio me verify karo.")
        else:
            print("Thumbnail error:", msg[:300])
        return False


def apply_metadata(youtube, video_id, pkg):
    """Pehle se upload hue video ka title/description/tags badalna."""
    try:
        resp = youtube.videos().list(part="snippet", id=video_id).execute()
        sn = resp["items"][0]["snippet"]
        sn["title"] = pkg["title"][:100]
        sn["description"] = pkg["description"]
        sn["tags"] = pkg["tags"]
        youtube.videos().update(part="snippet",
                                body={"id": video_id, "snippet": sn}).execute()
        print("Metadata update ho gaya:", video_id)
        return True
    except Exception as e:
        print("Metadata error:", str(e)[:300])
        return False


def run_all(youtube, video_id, topic, script, channel, photo_paths,
            out_dir="out", update_metadata=True):
    pkg = build_package(topic, script, channel)
    thumb = make_thumbnail(photo_paths, pkg["thumb_text"], pkg["highlight"],
                           channel, os.path.join(out_dir, f"thumb_{video_id}.jpg"))
    upload_thumbnail(youtube, video_id, thumb)
    if update_metadata:
        apply_metadata(youtube, video_id, pkg)
    pkg["thumbnail_path"] = thumb
    return pkg


# --------------------------------------------------------------------------
# main.py me jodne wala hook
# --------------------------------------------------------------------------
def install(m):
    """main.py ke 3 function ko surakshit tareeke se badalta hai:
    make_script (title/hashtag sudhare), build_scene (achhi photo jama kare),
    make_thumbnail (naya thumbnail). Koi bhi dikkat aaye to purana kaam hi chalta hai."""
    if getattr(m, "_packaging_installed", False):      # do baar jodne par bhi ek hi baar chale
        return
    m._packaging_installed = True
    if getattr(m, "FONT", None):
        FONT_CANDIDATES.insert(0, m.FONT)
    try:                                   # kai Gemini keys + dusre free AI (ai_keys.py ho to)
        import ai_keys
        ai_keys.install(m)
    except ImportError:
        pass
    except Exception as e:
        print("  [keys] ai_keys chalu nahi hua, purana tareeka:", str(e)[:150], flush=True)
    orig_script, orig_scene, orig_thumb = m.make_script, m.build_scene, m.make_thumbnail
    state = {"key": "", "pkg": None, "cands": []}

    def make_script(ch, kind, models, recent, headlines, trends=None):
        s = orig_script(ch, kind, models, recent, headlines, trends)
        state.update(key=f"{ch.get('library_category', '')} {ch.get('name', '')}",
                     pkg=None, cands=[])
        try:
            script_text = " ".join(sc.get("narration", "") for sc in s["scenes"])

            def llm(prompt):
                try:
                    return m.gemini_json(prompt, models, 4096)
                except Exception as e:
                    print("  [packaging] Gemini nahi chala, purana title/hashtag rahega:",
                          str(e)[:100], flush=True)
                    return None

            label = f"{ch.get('name', '')} - {ch.get('niche', '')}"
            pkg = build_package(s["title"], script_text, state["key"], llm=llm, label=label)
            if pkg["from_llm"]:
                s["title"] = pkg["title"]
                s["hashtags"] = pkg["hashtags"]
                s["tags"] = pkg["tags"]
                s["description"] = pkg["description_plain"]
                s["thumbnail_text"] = pkg["thumb_text"]
                print(f"  [packaging] naya title: {pkg['title']} | thumbnail: {pkg['thumb_text']} "
                      f"| {' '.join(pkg['hashtags'])}", flush=True)
            else:
                pkg["thumb_text"] = s.get("thumbnail_text") or pkg["thumb_text"]
                parts = str(pkg["thumb_text"]).split()
                pkg["highlight"] = max(parts, key=len) if parts else ""
            state["pkg"] = pkg
        except Exception as e:
            print("  [packaging] dikkat, purana tareeka chalega:", str(e)[:150], flush=True)
        return s

    def build_scene(i, media, dur, W, H, cap_png):
        try:
            if media and not media.get("textcard") and len(state["cands"]) < 10:
                if media.get("kind") == "image":
                    state["cands"].append(media["path"])
                elif media.get("kind") == "video":
                    fr = m.grab_frame(media["path"], m.WORK / f"tf_{i:02d}.jpg")
                    if fr:
                        state["cands"].append(fr)
        except Exception:
            pass
        return orig_scene(i, media, dur, W, H, cap_png)

    def make_thumbnail(img_path, text, out):
        try:
            pkg = state["pkg"] or {}
            cands = state["cands"] or ([img_path] if (img_path and text) else [])
            make_thumbnail_new(cands, text or pkg.get("thumb_text", ""),
                               pkg.get("highlight", ""), state["key"], str(out))
            print("  [packaging] naya thumbnail bana", flush=True)
        except Exception as e:
            print("  [packaging] naya thumbnail nahi bana, purana lagega:", str(e)[:150], flush=True)
            orig_thumb(img_path, text, out)

    make_thumbnail_new = globals()["make_thumbnail"]
    m.make_script, m.build_scene, m.make_thumbnail = make_script, build_scene, make_thumbnail
    print("  [packaging] thumbnail/title agent chalu", flush=True)


# --------------------------------------------------------------------------
if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", required=True)
    ap.add_argument("--channel", default="fact")
    ap.add_argument("--photo", nargs="*", default=[])
    ap.add_argument("--script", default="")
    ap.add_argument("--out", default="thumb_test.jpg")
    a = ap.parse_args()
    p = build_package(a.topic, a.script, a.channel)
    make_thumbnail(a.photo, p["thumb_text"], p["highlight"], a.channel, a.out)
    print(json.dumps(p, ensure_ascii=False, indent=2))
    print("Thumbnail:", a.out)
