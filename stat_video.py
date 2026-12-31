#!/usr/bin/env python3
"""
stat_video.py - "स्टैट एडिट" शॉर्ट, अब 3 अलग स्टाइल में जो बारी-बारी से बनते हैं:

  sidebar  - फ़ोटो हल्की हिलती-ज़ूम होती रहे, साइड में आँकड़े एक-एक करके उभरें (पहले वाला स्टाइल)
  counter  - बड़ा काउंटर: पूरी स्क्रीन पर एक बड़ी संख्या 0 से गिनती हुई चढ़ती है, नीचे उसका नाम
  guess    - "पहचानो कौन?": फ़ोटो शुरू में बहुत धुंधली, हर आँकड़े (संकेत) के साथ थोड़ी साफ़, आख़िर में नाम खुलता है

हर रन में स्टाइल अपने-आप बदलता है (पिछली बार वाला नहीं दोहराता), साथ में रंग, कार्ड की जगह (बाएँ/दाएँ)
और बीट की रफ़्तार भी बदलती है। पीछे गाना चलता है (बिना बोलती आवाज़ के)।

चलाने का तरीका (main.py/config.json/photos/ वही इस्तेमाल होते हैं):
    python stat_video.py --channel cricket
    python stat_video.py --channel cricket --person "Virat Kohli"
    python stat_video.py --channel cricket --person "Virat Kohli" --style guess
    python stat_video.py --channel movies --no-upload        # सिर्फ़ टेस्ट
Actions के person वाले खाने में स्टाइल चुनने के लिए ऐसे लिखो:  Virat Kohli | guess   (या | counter, | sidebar)

गाना: रिपो के music/ फ़ोल्डर में .mp3/.wav/.m4a डालो (YouTube Audio Library से "No attribution
required" वाले)। फ़ोल्डर खाली हो तो कोड अपनी बनाई हुई बीट लगाता है।
आँकड़े: सिर्फ़ वही संख्याएँ लगती हैं जो Wikipedia के पन्ने में सच में लिखी हों।
फ़ोटो: आड़ी/चौकोर फ़ोटो में पूरा चेहरा दिखे, इसलिए उसे धुंधले बैकग्राउंड पर पूरी चौड़ाई में लगाता है।
"""
import argparse
import json
import random
import re
import shutil
import sys
import wave
from datetime import datetime
from pathlib import Path

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

STYLES = ("sidebar", "counter", "guess")
ACCENTS = [(255, 235, 59), (0, 229, 255), (255, 138, 76), (105, 240, 174), (255, 82, 160)]
WIKI_UA = {"User-Agent": "yt-auto-bot/1.0 (https://github.com; automated video maker)"}
MUSIC_EXT = (".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac")
FPS = 30
INTRO, OUTRO = 1.3, 2.2
PER_SIDE, PER_COUNT, PER_GUESS, REVEAL, OUTRO_G = 2.5, 2.6, 2.4, 2.4, 1.8
FOLLOW = "ऐसे और आँकड़ों के लिए फ़ॉलो करें"


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- Wikipedia से असली संख्याएँ
def wiki_text(person):
    """(पन्ने का शीर्षक, wikitext) लौटाता है। wikitext में infobox की संख्याएँ भी होती हैं"""
    r = requests.get("https://en.wikipedia.org/w/api.php", headers=WIKI_UA, timeout=30,
                     params={"action": "query", "list": "search", "srsearch": person,
                             "srlimit": 1, "format": "json"})
    hits = r.json().get("query", {}).get("search", [])
    if not hits:
        raise RuntimeError(f"Wikipedia पर '{person}' नहीं मिला")
    title = hits[0]["title"]
    r = requests.get("https://en.wikipedia.org/w/api.php", headers=WIKI_UA, timeout=30,
                     params={"action": "parse", "page": title, "prop": "wikitext",
                             "redirects": 1, "format": "json"})
    text = r.json().get("parse", {}).get("wikitext", {}).get("*", "")
    if len(text) < 500:
        raise RuntimeError(f"Wikipedia पन्ना ({title}) खाली मिला")
    return title, text[:14000]


def valid_stats(stats, text):
    """हर value की हर संख्या Wikipedia के टेक्स्ट में होनी चाहिए, वरना वह आँकड़ा हटा देते हैं"""
    flat = text.replace(",", "")
    out, seen = [], set()
    for s in stats or []:
        label = str(s.get("label_hi", "")).strip()
        value = str(s.get("value", "")).strip()
        toks = [t.rstrip(".") for t in re.findall(r"\d[\d,\.]*", value)]
        toks = [t.replace(",", "") for t in toks if t]
        if not label or not value or len(value) > 9 or not toks:
            continue
        if not all(t in flat for t in toks):
            log(f"  ✘ आँकड़ा हटाया (Wikipedia में नहीं मिला): {label} = {value}")
            continue
        if (label, value) in seen:
            continue
        seen.add((label, value))
        out.append({"label_hi": label[:40], "value": value})
    return out[:5]


# ---------------------------------------------------------------- फ़ोटो / गाना
def cover_top(im, W, H, focus=0.18):
    r = max(W / im.width, H / im.height)
    im = im.resize((int(im.width * r) + 1, int(im.height * r) + 1), Image.LANCZOS)
    x = (im.width - W) // 2
    y = int((im.height - H) * focus)
    return im.crop((x, y, x + W, y + H))


def make_bg(photo, W, H, path):
    """वीडियो के आकार का बैकग्राउंड बनाता है, ताकि चेहरा आधा न कटे:
    बहुत लंबी (खड़ी) फ़ोटो हो तो ऊपर के हिस्से को रखते हुए भरता है;
    आड़ी/चौकोर हो तो धुंधले बैकग्राउंड पर पूरी चौड़ाई में, ऊपर की तरफ़ रखता है"""
    im = Image.open(photo).convert("RGB")
    if im.width / im.height <= 0.70:
        cover_top(im, W, H).save(path, quality=94)
        return
    bg = cover_top(im, W, H, 0.5).filter(ImageFilter.GaussianBlur(28))
    bg = ImageEnhance.Brightness(bg).enhance(0.55)
    fw = int(W * 0.94)
    fh = int(im.height * fw / im.width)
    if fh > H * 0.9:
        fh = int(H * 0.9)
        fw = int(im.width * fh / im.height)
    fg = im.resize((fw, fh), Image.LANCZOS)
    bg.paste(fg, ((W - fw) // 2, int((H - fh) * 0.30)))
    bg.save(path, quality=94)


def pick_music(root):
    d = Path(root) / "music"
    files = [p for p in d.iterdir() if p.suffix.lower() in MUSIC_EXT] if d.is_dir() else []
    return random.choice(files) if files else None


def synth_beat(D, path, bpm=124):
    """कॉपीराइट-मुक्त अपनी बनाई बीट (किक, क्लैप, हैट, बेस, हल्की धुन)"""
    sr = 44100
    n = int((D + 1) * sr)
    y = np.zeros(n)
    rng = np.random.default_rng(7)
    beat = 60.0 / bpm

    def put(sig, at):
        i = int(at * sr)
        if i < n:
            j = min(n, i + len(sig))
            y[i:j] += sig[:j - i]

    kt = np.arange(int(0.35 * sr)) / sr
    kick = np.sin(2 * np.pi * (45 * kt + (90 / 25) * (1 - np.exp(-25 * kt)))) * np.exp(-8 * kt)
    ht = np.arange(int(0.08 * sr)) / sr
    hat = rng.standard_normal(len(ht)) * np.exp(-60 * ht) * 0.25
    ct = np.arange(int(0.22 * sr)) / sr
    clap = rng.standard_normal(len(ct)) * np.exp(-18 * ct) * 0.45
    bass_notes = [55.0, 55.0, 65.4, 49.0]
    lead = [220.0, 261.6, 329.6, 261.6]
    t = 0.0
    k = 0
    while t < D + 0.5:
        bar_note = bass_notes[(k // 4) % 4]
        put(kick * 1.0, t)
        if k % 2 == 1:
            put(clap, t)
        put(hat, t + beat / 2)
        bt = np.arange(int(beat * 0.9 * sr)) / sr
        put(np.sin(2 * np.pi * bar_note * bt) * np.exp(-3 * bt) * 0.55, t)
        for h in range(2):
            lt = np.arange(int(beat / 2 * sr)) / sr
            f = lead[(k * 2 + h) % 4]
            tone = (np.sin(2 * np.pi * f * lt) + 0.4 * np.sin(2 * np.pi * 2 * f * lt)) * np.exp(-6 * lt) * 0.16
            put(tone, t + h * beat / 2)
        t += beat
        k += 1
    y = np.tanh(y * 1.3)
    y = y / (np.abs(y).max() + 1e-9) * 0.85
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((y * 32767).astype(np.int16).tobytes())
    return path


# ---------------------------------------------------------------- तस्वीरों की परतें (PNG)
def _font(M, size):
    return ImageFont.truetype(M.FONT, size, layout_engine=ImageFont.Layout.RAQM)


def _fit(M, d, text, max_w, start, minimum=22):
    s = start
    while s > minimum:
        f = _font(M, s)
        if d.textlength(text, font=f) <= max_w:
            return f
        s -= 2
    return _font(M, minimum)


def shade_png(W, H, path, base=0):
    """ऊपर-नीचे की गहराई; base > 0 हो तो पूरी स्क्रीन पर भी हल्का अँधेरा (काउंटर के लिए)"""
    ys = np.arange(H) / H
    top = np.clip((0.28 - ys) / 0.28, 0, 1) * 170
    bot = np.clip((ys - 0.42) / 0.58, 0, 1) * 215
    col = np.maximum(np.maximum(top, bot), base).astype(np.uint8)
    rgba = np.zeros((H, W, 4), dtype=np.uint8)
    rgba[..., 3] = col[:, None]
    Image.fromarray(rgba, "RGBA").save(path)


def title_png(M, name, tagline, W, H, path, acc):
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    bx, by, bw, bh = int(W * 0.07), int(H * 0.055), int(W * 0.86), int(H * 0.075)
    d.rounded_rectangle([bx, by, bx + bw, by + bh], radius=18, fill=acc)
    f = _fit(M, d, name, bw - 40, int(bh * 0.66))
    tw = d.textlength(name, font=f)
    d.text((bx + (bw - tw) / 2, by + bh * 0.10), name, font=f, fill=(20, 20, 20))
    if tagline:
        f2 = _fit(M, d, tagline, int(W * 0.86), int(H * 0.034))
        tw = d.textlength(tagline, font=f2)
        d.text(((W - tw) / 2, by + bh + int(H * 0.018)), tagline, font=f2, fill=(255, 255, 255),
               stroke_width=3, stroke_fill=(0, 0, 0))
    im.save(path)


def stat_png(M, label, value, k, W, H, path, acc, side="left", prefix=""):
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    w, h = int(W * 0.70), int(H * 0.062)
    x = int(W * 0.05) if side == "left" else int(W * 0.95) - w
    y = int(H * 0.42) + k * int(H * 0.074)
    d.rounded_rectangle([x, y, x + w, y + h], radius=16, fill=(0, 0, 0, 195))
    d.rectangle([x, y + 7, x + 9, y + h - 7], fill=acc)
    fv = _fit(M, d, value, int(w * 0.34), int(h * 0.66), 26)
    vw = d.textlength(value, font=fv)
    d.text((x + 26, y + h * 0.13), value, font=fv, fill=acc, stroke_width=2, stroke_fill=(0, 0, 0))
    lx = x + 26 + max(vw, w * 0.18) + 20
    text = (prefix + label).strip()
    fl = _fit(M, d, text, x + w - lx - 16, int(h * 0.46), 20)
    d.text((lx, y + h * 0.24), text, font=fl, fill=(255, 255, 255), stroke_width=2, stroke_fill=(0, 0, 0))
    im.save(path)


def outro_png(M, W, H, path, acc):
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    bx, by, bw, bh = int(W * 0.07), int(H * 0.80), int(W * 0.86), int(H * 0.06)
    d.rounded_rectangle([bx, by, bx + bw, by + bh], radius=16, fill=(0, 0, 0, 200))
    f = _fit(M, d, FOLLOW, bw - 40, int(bh * 0.55))
    tw = d.textlength(FOLLOW, font=f)
    d.text((bx + (bw - tw) / 2, by + bh * 0.16), FOLLOW, font=f, fill=acc)
    note = "आँकड़े: Wikipedia के अनुसार"
    f2 = _font(M, int(H * 0.02))
    tw = d.textlength(note, font=f2)
    d.text(((W - tw) / 2, by + bh + int(H * 0.012)), note, font=f2, fill=(220, 220, 220),
           stroke_width=2, stroke_fill=(0, 0, 0))
    im.save(path)


# ---------------------------------------------------------------- ffmpeg के साझा हिस्से
class Inputs:
    """ffmpeg के -i इनपुट गिनता है, ताकि फ़िल्टर में सही नंबर लिखे जाएँ"""

    def __init__(self):
        self.args, self.n = [], 0

    def photo(self, path):
        self.args += ["-i", str(path)]
        self.n += 1
        return self.n - 1

    def loop(self, path, D):
        self.args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{D:.3f}", "-i", str(path)]
        self.n += 1
        return self.n - 1

    def seq(self, pattern):
        self.args += ["-framerate", str(FPS), "-i", str(pattern)]
        self.n += 1
        return self.n - 1


def motion(frames, W, H, amp=14):
    """फ़ोटो हल्की ज़ूम और डोलती रहे; [b0] बनाता है"""
    return (f"[0:v]zoompan=z='1.08+0.10*on/{frames}':"
            f"x='iw/2-(iw/zoom/2)+sin(on/14)*{amp}':y='ih/2-(ih/zoom/2)+cos(on/17)*{amp}':"
            f"d={frames}:s={W}x{H}:fps={FPS},setsar=1,format=yuv420p[b0];")


def finish(M, inp, fc, last, flash_times, D, music, out):
    flash = "+".join(f"0.18*gte(t,{t:.2f})*max(0,1-(t-{t:.2f})/0.15)" for t in flash_times) or "0"
    fc += f"[{last}]eq=brightness='{flash}':eval=frame,format=yuv420p[v]"
    af = (f"afade=t=in:st=0:d=0.3,afade=t=out:st={D - 1.5:.2f}:d=1.5,"
          f"loudnorm=I=-14:TP=-1.5:LRA=11")
    cmd = ["ffmpeg", "-y", "-loglevel", "error"] + inp.args + ["-stream_loop", "-1", "-i", str(music)]
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", f"{inp.n}:a", "-af", af,
            "-t", f"{D:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-r", str(FPS), "-c:a", "aac", "-ar", "44100", "-b:a", "160k",
            "-movflags", "+faststart", str(out)]
    M.sh(cmd)


def prepare(M, photo, W, H):
    work = Path(M.WORK)
    big = work / "stat_big.jpg"
    make_bg(photo, int(W * 1.4), int(H * 1.4), big)
    return work, big


# ---------------------------------------------------------------- स्टाइल 1: साइड में आँकड़े
def render_sidebar(M, photo, name, tagline, stats, music, out, W, H, acc, side):
    n = len(stats)
    T = [INTRO + k * PER_SIDE for k in range(n)]
    D = INTRO + n * PER_SIDE + OUTRO
    frames = int(round(D * FPS))
    work, big = prepare(M, photo, W, H)
    inp = Inputs()
    inp.photo(big)
    shade_png(W, H, work / "st_shade.png")
    title_png(M, name, tagline, W, H, work / "st_title.png", acc)
    i_shade, i_title = inp.loop(work / "st_shade.png", D), inp.loop(work / "st_title.png", D)
    idx = []
    for k, s in enumerate(stats):
        p = work / f"st_stat_{k}.png"
        stat_png(M, s["label_hi"], s["value"], k, W, H, p, acc, side)
        idx.append(inp.loop(p, D))
    outro_png(M, W, H, work / "st_outro.png", acc)
    i_out = inp.loop(work / "st_outro.png", D)

    fc = motion(frames, W, H)
    fc += f"[b0][{i_shade}:v]overlay=0:0:format=auto[c0];"
    fc += f"[c0][{i_title}:v]overlay=x=0:y='-h*max(0,1-t/0.3)':format=auto[c1];"
    cur = "c1"
    sign = "-" if side == "left" else ""
    for k in range(n):
        nxt = f"c{k + 2}"
        fc += (f"[{cur}][{idx[k]}:v]overlay=x='{sign}w*max(0,1-(t-{T[k]:.2f})/0.22)':y=0:"
               f"enable='gte(t,{T[k]:.2f})':format=auto[{nxt}];")
        cur = nxt
    fc += f"[{cur}][{i_out}:v]overlay=0:0:enable='gte(t,{D - OUTRO:.2f})':format=auto[o1];"
    finish(M, inp, fc, "o1", T, D, music, out)
    return D


# ---------------------------------------------------------------- स्टाइल 2: बड़ा काउंटर
def parse_num(value):
    v = str(value).replace(",", "").strip()
    if re.fullmatch(r"\d+(\.\d+)?", v):
        return float(v), (len(v.split(".")[1]) if "." in v else 0), ("," in str(value))
    return None


def fmt_num(x, dec, comma):
    return f"{x:,.{dec}f}" if comma else f"{x:.{dec}f}"


def counter_frames(M, s, k, n, W, H, work, acc):
    """एक आँकड़े की स्क्रीन के सारे फ़्रेम (PNG क्रम)। शुरू के 1.3 सेकंड में संख्या गिनती चढ़ती है"""
    total = int(round(PER_COUNT * FPS))
    count_f = int(1.3 * FPS)
    num = parse_num(s["value"])
    start = target = dec = comma = 0
    if num:
        target, dec, comma = num
        start = target - 40 if (dec == 0 and 1800 <= target <= 2100 and not comma) else 0

    def draw(text, path):
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        dot_y, r = int(H * 0.225), int(W * 0.014)
        gap = int(W * 0.05)
        x0 = (W - (n - 1) * gap) // 2
        for j in range(n):
            cx = x0 + j * gap
            d.ellipse([cx - r, dot_y - r, cx + r, dot_y + r], fill=acc if j == k else (255, 255, 255, 110))
        f = _fit(M, d, text, int(W * 0.88), int(H * 0.17), 60)
        tw = d.textlength(text, font=f)
        d.text(((W - tw) / 2, int(H * 0.40)), text, font=f, fill=acc, stroke_width=6, stroke_fill=(0, 0, 0))
        lh, lw = int(H * 0.07), int(W * 0.84)
        lx, ly = (W - lw) // 2, int(H * 0.62)
        d.rounded_rectangle([lx, ly, lx + lw, ly + lh], radius=20, fill=(0, 0, 0, 200))
        fl = _fit(M, d, s["label_hi"], lw - 40, int(lh * 0.55), 22)
        tw = d.textlength(s["label_hi"], font=fl)
        d.text(((W - tw) / 2, ly + lh * 0.16), s["label_hi"], font=fl, fill=(255, 255, 255))
        im.save(path)

    final = work / f"cs{k}_final.png"
    draw(s["value"], final)
    for f_i in range(total):
        path = work / f"cs{k}_{f_i:03d}.png"
        if num and f_i < count_f:
            p = f_i / count_f
            e = 1 - (1 - p) ** 3
            draw(fmt_num(start + (target - start) * e, dec, comma), path)
        else:
            shutil.copyfile(final, path)


def render_counter(M, photo, name, tagline, stats, music, out, W, H, acc, side):
    n = len(stats)
    T = [INTRO + k * PER_COUNT for k in range(n)]
    D = INTRO + n * PER_COUNT + OUTRO
    frames = int(round(D * FPS))
    work, big = prepare(M, photo, W, H)
    inp = Inputs()
    inp.photo(big)
    shade_png(W, H, work / "st_shade.png", base=120)
    title_png(M, name, tagline, W, H, work / "st_title.png", acc)
    i_shade, i_title = inp.loop(work / "st_shade.png", D), inp.loop(work / "st_title.png", D)
    idx = []
    for k, s in enumerate(stats):
        counter_frames(M, s, k, n, W, H, work, acc)
        idx.append(inp.seq(work / f"cs{k}_%03d.png"))
    outro_png(M, W, H, work / "st_outro.png", acc)
    i_out = inp.loop(work / "st_outro.png", D)

    fc = motion(frames, W, H)
    fc += f"[b0][{i_shade}:v]overlay=0:0:format=auto[c0];"
    fc += f"[c0][{i_title}:v]overlay=x=0:y='-h*max(0,1-t/0.3)':format=auto[c1];"
    cur = "c1"
    for k in range(n):
        fc += f"[{idx[k]}:v]setpts=PTS+{T[k]:.3f}/TB[s{k}];"
        nxt = f"c{k + 2}"
        fc += (f"[{cur}][s{k}]overlay=0:0:eof_action=pass:"
               f"enable='between(t,{T[k]:.2f},{T[k] + PER_COUNT:.2f})':format=auto[{nxt}];")
        cur = nxt
    fc += f"[{cur}][{i_out}:v]overlay=0:0:enable='gte(t,{D - OUTRO:.2f})':format=auto[o1];"
    finish(M, inp, fc, "o1", T, D, music, out)
    return D


# ---------------------------------------------------------------- स्टाइल 3: पहचानो कौन
def render_guess(M, photo, name, tagline, stats, music, out, W, H, acc, side):
    n = len(stats)
    T = [INTRO + 0.2 + k * PER_GUESS for k in range(n)]
    Tr = INTRO + 0.2 + n * PER_GUESS
    D = Tr + REVEAL + OUTRO_G
    frames = int(round(D * FPS))
    work, big = prepare(M, photo, W, H)
    inp = Inputs()
    inp.photo(big)
    shade_png(W, H, work / "st_shade.png")
    title_png(M, "यह कौन है?", "", W, H, work / "st_title_q.png", acc)
    title_png(M, name, "यही हैं!", W, H, work / "st_title_a.png", acc)
    i_shade = inp.loop(work / "st_shade.png", D)
    i_tq, i_ta = inp.loop(work / "st_title_q.png", D), inp.loop(work / "st_title_a.png", D)
    idx = []
    for k, s in enumerate(stats):
        p = work / f"st_stat_{k}.png"
        stat_png(M, s["label_hi"], s["value"], k, W, H, p, acc, side, prefix=f"संकेत {k + 1}: ")
        idx.append(inp.loop(p, D))
    outro_png(M, W, H, work / "st_outro.png", acc)
    i_out = inp.loop(work / "st_outro.png", D)

    # धुंधलेपन के चरण: शुरू में बहुत धुंधली, हर संकेत पर थोड़ी साफ़, नाम खुलने पर बिल्कुल साफ़
    starts = [0.0] + T + [Tr]
    sig = [round(46 - (46 - 8) * i / max(1, n), 1) for i in range(n + 1)] + [0]
    fc = motion(frames, W, H)
    k_ = len(starts)
    fc += f"[b0]split={k_}" + "".join(f"[a{i}]" for i in range(k_)) + ";"
    for i in range(k_):
        fc += f"[a{i}]gblur=sigma={sig[i]}[g{i}];" if sig[i] > 0 else f"[a{i}]null[g{i}];"
    cur = "g0"
    for i in range(1, k_):
        fc += f"[{cur}][g{i}]overlay=0:0:enable='gte(t,{starts[i]:.2f})'[m{i}];"
        cur = f"m{i}"
    fc += f"[{cur}][{i_shade}:v]overlay=0:0:format=auto[c0];"
    fc += f"[c0][{i_tq}:v]overlay=x=0:y='-h*max(0,1-t/0.3)':enable='lt(t,{Tr:.2f})':format=auto[c1];"
    fc += f"[c1][{i_ta}:v]overlay=0:0:enable='gte(t,{Tr:.2f})':format=auto[c2];"
    cur = "c2"
    for k in range(n):
        nxt = f"c{k + 3}"
        sign = "-" if side == "left" else ""
        fc += (f"[{cur}][{idx[k]}:v]overlay=x='{sign}w*max(0,1-(t-{T[k]:.2f})/0.22)':y=0:"
               f"enable='gte(t,{T[k]:.2f})':format=auto[{nxt}];")
        cur = nxt
    fc += f"[{cur}][{i_out}:v]overlay=0:0:enable='gte(t,{D - OUTRO_G:.2f})':format=auto[o1];"
    finish(M, inp, fc, "o1", T + [Tr], D, music, out)
    return D


RENDER = {"sidebar": render_sidebar, "counter": render_counter, "guess": render_guess}


# ---------------------------------------------------------------- मुख्य
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", required=True)
    ap.add_argument("--person", default="")
    ap.add_argument("--style", default="")
    ap.add_argument("--no-upload", action="store_true")
    args = ap.parse_args()

    import main as M                       # main.py के सारे औज़ार (Gemini keys, फ़ोटो खोज, अपलोड)

    cfg = json.loads(M.CONFIG.read_text(encoding="utf-8"))
    ch = cfg["channels"][args.channel]
    models = cfg.get("gemini_models", ["gemini-2.5-flash"])
    W, H = 720, 1280

    shutil.rmtree(M.WORK, ignore_errors=True)
    M.WORK.mkdir()
    M.OUT.mkdir(exist_ok=True)
    used_topics = json.loads(M.USED.read_text(encoding="utf-8")) if M.USED.exists() else {}
    recent = used_topics.get(args.channel, [])
    if not M.CAPTIONS_OK:
        raise RuntimeError("हिंदी फ़ॉन्ट/raqm नहीं मिला, स्टैट एडिट नहीं बन सकता")

    if not args.no_upload:
        for k in ("client_id_secret", "client_secret_secret", "token_secret"):
            if not __import__("os").environ.get(ch[k], "").strip():
                raise RuntimeError(f"GitHub Secret '{ch[k]}' नहीं मिला या खाली है")

    # "नाम | स्टाइल" वाला तरीका: Actions के person खाने में स्टाइल भी चुन सकते हो
    person, forced = args.person.strip(), args.style.strip().lower()
    if "|" in person:
        person, forced = [x.strip() for x in person.split("|", 1)]
        forced = forced.lower()
    last = (used_topics.get("_stat_style") or {}).get(args.channel)
    if forced in STYLES:
        style = forced
    else:
        style = random.choice([s for s in STYLES if s != last] or list(STYLES))
    acc, side = random.choice(ACCENTS), random.choice(["left", "right"])
    log(f"▶ स्टैट एडिट | चैनल: {ch['name']} | स्टाइल: {style} (पिछला: {last or 'कोई नहीं'})")

    # 1) किस पर बनाना है
    if not person:
        heads = M.fetch_news(ch, recent) if ch.get("use_news", True) else []
        trends = M.fetch_trends() if ch.get("use_trends", True) else []
        items = "\n".join(f"- {x}" for x in (trends + heads)[:30]) or "- (कोई ताज़ा खबर नहीं)"
        used = [r[5:].strip() for r in recent if r.startswith("stat:")][-30:]
        prompt = (f'You choose the subject of a Hindi YouTube Shorts "stat edit" for the channel '
                  f'"{ch["name"]}" (niche: {ch["niche"]}). Today is {datetime.utcnow():%d %B %Y}.\n'
                  f"Trending items and news:\n{items}\n\n"
                  "Pick ONE real, famous PERSON (player, actor, scientist...) who fits the channel and is "
                  "in or closely related to these items. He/she MUST have an English Wikipedia page. "
                  f"Do not pick any of: {json.dumps(used, ensure_ascii=False)}.\n"
                  'Return ONLY JSON: {"person":"<exact English Wikipedia title>","reason":"<short>"}')
        person = str(M.gemini_json(prompt, models, 1024).get("person", "")).strip()
        if not person:
            raise RuntimeError("किस पर बनाना है यह तय नहीं हुआ")
    log(f"  विषय: {person}")

    # 2) Wikipedia से असली संख्याएँ, फिर Gemini से आँकड़ों की सूची
    title, text = wiki_text(person)
    log(f"  Wikipedia पन्ना: {title}")
    prompt = (f'You write a Hindi YouTube Shorts "stat edit" for the channel "{ch["name"]}".\n'
              f"Source text (Wikipedia wikitext about {title}, may contain an infobox):\n<<<\n{text}\n>>>\n\n"
              "Return ONLY JSON:\n"
              '{"name_hi":"<name in Hindi Devanagari>","tagline_hi":"<max 6 Hindi words, catchy>",'
              '"title_hi":"<Hindi title under 70 chars>","description":"<2 short Hindi lines>",'
              '"tags":["8-10 tags, Hindi and English"],"hashtags":["#a","#b","#c"],'
              '"stats":[{"label_hi":"<max 4 Hindi words>","value":"<short number or year>"}]}\n'
              "RULES for stats: give 5 items. Every value MUST be a number or year copied EXACTLY from the "
              "source text. Never use a number that is not in the text, never calculate anything. "
              "Value max 8 characters, like 80 or 295 or 2008. Labels like 'अंतरराष्ट्रीय शतक', 'वनडे मैच'.")
    s = M.gemini_json(prompt, models, 4096)
    stats = valid_stats(s.get("stats"), text)
    if len(stats) < 3:
        raise RuntimeError(f"सही आँकड़े 3 से कम मिले ({len(stats)}), वीडियो नहीं बना")
    name_hi = str(s.get("name_hi") or title).strip()
    log(f"  आँकड़े: {[(x['label_hi'], x['value']) for x in stats]}")

    # 3) फ़ोटो
    used_ids = set()
    media = M.IF.pick_media([person], f"portrait photo of {person}", "portrait", M.WORK, 0, used_ids,
                            False, ch.get("visual_anchor", []), ch.get("generic_queries", []), [person],
                            cfg.get("web_images", True), str(M.ROOT / "photos"),
                            ch.get("library_category", args.channel), {}, cfg.get("library_block", []),
                            cfg.get("library_tags", {}), {"enabled": False})
    photo = None
    if media:
        photo = media["path"] if media["kind"] == "image" else M.grab_frame(media["path"], M.WORK / "sf.jpg")
    if not photo:
        raise RuntimeError(f"{person} की फ़ोटो नहीं मिली, वीडियो नहीं बना")
    credit = media.get("credit", "") if media else ""

    # 4) गाना
    music = pick_music(M.ROOT)
    if music:
        log(f"  🎵 गाना: {music.name}")
    else:
        music = synth_beat(INTRO + len(stats) * 2.6 + 6, M.WORK / "beat.wav", bpm=random.choice([100, 110, 124, 132]))
        log("  🎵 music/ फ़ोल्डर खाली है, अपनी बनाई बीट लगाई")

    # 5) वीडियो
    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M")
    final = M.OUT / f"{args.channel}_stat_{stamp}.mp4"
    D = RENDER[style](M, photo, name_hi, str(s.get("tagline_hi", "")).strip(), stats, music, final, W, H, acc, side)
    log(f"🎬 वीडियो तैयार: {final.name} ({D:.0f} सेकंड, स्टाइल: {style})")
    if args.no_upload:
        log("(--no-upload: अपलोड छोड़ दिया)")
        return

    s["title"] = str(s.get("title_hi") or name_hi)
    s["description"] = str(s.get("description", "")).strip() + "\n\nआँकड़े: Wikipedia के अनुसार"
    M.upload(ch, final, None, s, "short", [credit] if credit else [])
    used_topics.setdefault(args.channel, []).append("stat: " + title)
    used_topics[args.channel] = used_topics[args.channel][-100:]
    used_topics.setdefault("_stat_style", {})[args.channel] = style
    M.USED.write_text(json.dumps(used_topics, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"❌ फेल: {e}")
        sys.exit(1)
