#!/usr/bin/env python3
"""
trend_brain.py - रोज़ सुबह चलती है (GitHub Actions)।
हर चैनल (config.json से) के लिए:
  1. अपने चैनल का असली हाल (refresh token से, handle नहीं चाहिए)
  2. भारत के ट्रेंड की कच्ची सूची (Google Trends, YouTube, इंटरनेट search)
  3. Gemini हर ट्रेंड को चैनल के विषय से मिलाकर 0-10 अंक देता है; सिर्फ़ 7+ बचते हैं
  4. हर ट्रेंड सिर्फ़ एक चैनल को जाता है
आउटपुट: trends.json, channel_report.json, trend_report.md
"""
import os
import re
import json
import time
import statistics
import datetime
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
CHANNELS = CFG["channels"]
REGION = "IN"
MIN_SCORE = 7
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
NOW = datetime.datetime.now(IST)
TODAY = NOW.strftime("%d %B %Y, %A")
GEMINI_KEY = (os.environ.get("GEMINI_API_KEY_TREND", "").strip() or os.environ.get("GEMINI_API_KEY", "").strip())
API_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()


def log(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ YouTube (OAuth token से, API key वैकल्पिक)
def access_token(ch):
    cid = os.environ.get(ch["client_id_secret"], "").strip()
    sec = os.environ.get(ch["client_secret_secret"], "").strip()
    rt = os.environ.get(ch["token_secret"], "").strip()
    if not (cid and sec and rt):
        return None
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": cid, "client_secret": sec, "refresh_token": rt, "grant_type": "refresh_token"}, timeout=30)
    if r.status_code != 200:
        log(f"  टोकन नहीं मिला ({ch['name']}): {r.text[:150]}")
        return None
    return r.json().get("access_token")


def yt(path, token=None, **params):
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    elif API_KEY:
        params["key"] = API_KEY
    r = requests.get(f"https://www.googleapis.com/youtube/v3/{path}", params=params, headers=headers, timeout=30)
    r.raise_for_status()
    return r.json()


def dur_secs(iso):
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s


def own_report(key, ch, token):
    """अपने चैनल का असली हाल और कमज़ोरियाँ (सिर्फ़ असली आँकड़ों से)"""
    if not token:
        return {"error": "टोकन/secret नहीं मिला"}
    try:
        c = yt("channels", token, part="snippet,statistics,contentDetails", mine="true")["items"][0]
        up = c["contentDetails"]["relatedPlaylists"]["uploads"]
        ids = [x["contentDetails"]["videoId"] for x in
               yt("playlistItems", token, part="contentDetails", playlistId=up, maxResults=25).get("items", [])]
        vids = yt("videos", token, part="snippet,statistics,contentDetails,status", id=",".join(ids)).get("items", []) if ids else []
        rows = []
        for v in vids:
            s = v["statistics"]
            rows.append({"title": v["snippet"]["title"], "date": v["snippet"]["publishedAt"][:10],
                         "views": int(s.get("viewCount", 0)), "likes": int(s.get("likeCount", 0)),
                         "secs": dur_secs(v["contentDetails"]["duration"]),
                         "privacy": v.get("status", {}).get("privacyStatus", "")})
        st = c["statistics"]
        rep = {"channel_id": c["id"], "title": c["snippet"]["title"],
               "subscribers": st.get("subscriberCount", "छुपे"), "total_views": st.get("viewCount", "0"),
               "videos": st.get("videoCount", "0")}
        weak = []
        if rows:
            last = max(datetime.date.fromisoformat(r["date"]) for r in rows)
            days = (NOW.date() - last).days
            views = [r["views"] for r in rows]
            med = int(statistics.median(views))
            rep.update({"days_since_last_upload": days, "median_views": med})
            shorts = [r["views"] for r in rows if r["secs"] <= 60]
            longs = [r["views"] for r in rows if r["secs"] > 60]
            if days >= 3:
                weak.append(f"{days} दिन से कोई नया वीडियो नहीं: ऑटो सिस्टम का रन जाँचो")
            if shorts and longs:
                sa, la = sum(shorts) // len(shorts), sum(longs) // len(longs)
                better = "Shorts" if sa > la else "लंबे वीडियो"
                weak.append(f"औसत व्यूज़: Shorts {sa}, लंबे {la}: अभी {better} ज़्यादा चल रहे हैं, उन्हें बढ़ाओ")
            low = [r for r in rows if med and r["views"] < med * 0.3]
            if len(low) >= max(3, len(rows) // 3):
                weak.append(f"{len(low)} वीडियो median ({med}) के 30% से कम चले: टॉपिक/टाइटल बदलो")
            nonpub = [r for r in rows if r["privacy"] and r["privacy"] != "public"]
            if nonpub:
                weak.append(f"{len(nonpub)} वीडियो public नहीं हैं (private/unlisted)")
            fmt = lambda r: f"{r['title'][:60]} ({r['date']}, {r['views']} views, {r['secs']}s)"
            srt = sorted(rows, key=lambda r: -r["views"])
            rep["best"] = [fmt(r) for r in srt[:3]]
            rep["worst"] = [fmt(r) for r in srt[-3:]]
            rep["recent_titles"] = [r["title"] for r in rows[:12]]
        rep["weak_points"] = weak
        return rep
    except Exception as e:
        return {"error": str(e)[:150]}


def trending(token, category):
    try:
        items = yt("videos", token, part="snippet,statistics", chart="mostPopular", regionCode=REGION,
                   videoCategoryId=category or None, maxResults=15).get("items", [])
        return [f"{v['snippet']['title']} | {v['snippet']['channelTitle']} | {int(v['statistics'].get('viewCount', 0))} views"
                for v in items]
    except Exception as e:
        log("  trending नहीं मिला:", str(e)[:100])
        return []


def hot_week(token, query, duration):
    try:
        after = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ids = [x["id"]["videoId"] for x in yt("search", token, part="id", q=query, type="video", order="viewCount",
               publishedAfter=after, regionCode=REGION, relevanceLanguage="hi", videoDuration=duration,
               maxResults=6).get("items", [])]
        if not ids:
            return []
        vids = yt("videos", token, part="snippet,statistics", id=",".join(ids)).get("items", [])
        return [f"{v['snippet']['title']} | {v['snippet']['channelTitle']} | {int(v['statistics'].get('viewCount', 0))} views" for v in vids]
    except Exception as e:
        log("  hot search नहीं मिला:", str(e)[:100])
        return []


def google_trends():
    out = []
    for url in ("https://trends.google.com/trending/rss?geo=IN",
                "https://trends.google.com/trends/trendingsearches/daily/rss?geo=IN"):
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
            if r.status_code != 200:
                continue
            for it in ET.fromstring(r.content).findall(".//item")[:30]:
                title, traffic, news = (it.findtext("title") or "").strip(), "", ""
                for c in it:
                    tag = c.tag.split("}")[-1]
                    if tag == "approx_traffic":
                        traffic = (c.text or "").strip()
                    elif tag == "news_item" and not news:
                        for n in c:
                            if n.tag.split("}")[-1] == "news_item_title":
                                news = (n.text or "").strip()
                                break
                if title:
                    out.append(f"{title} ({traffic}) - {news}" if news else f"{title} ({traffic})")
            if out:
                break
        except Exception as e:
            log("  Google Trends नहीं मिला:", str(e)[:100])
    return out


# ------------------------------------------------------------------ Gemini (REST)
MODELS = list(dict.fromkeys(CFG.get("gemini_models", []) + ["gemini-flash-latest", "gemini-2.5-flash"]))
GEM = "https://generativelanguage.googleapis.com/v1beta/models"
_dead = set()          # जो मॉडल 404 दे चुके, उन्हें दोबारा नहीं आज़माते
_no_think = set()      # जिनमें thinkingConfig नहीं चलता
_quota = {"hits": 0}   # कितनी बार quota ख़त्म मिला


def list_models():
    """Gemini से अभी चालू flash मॉडल (main.py जैसा तरीका)"""
    try:
        r = requests.get(GEM, params={"key": GEMINI_KEY, "pageSize": 200}, timeout=60)
        if r.status_code != 200:
            log(f"  मॉडल लिस्ट {r.status_code}: {r.text[:120]}")
            return []
        skip = ("image", "tts", "audio", "live", "embedding", "vision", "robotics", "computer",
                "native", "thinking", "learnlm", "gemma", "aqa")
        found = []
        for m in r.json().get("models", []):
            name = m.get("name", "").replace("models/", "")
            if "generateContent" not in m.get("supportedGenerationMethods", []):
                continue
            if "flash" not in name or any(x in name for x in skip):
                continue
            ver = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
            found.append((any(x in name for x in ("preview", "exp", "-0")), "lite" in name,
                          -(float(ver.group(1)) if ver else 0), name))
        return [f[3] for f in sorted(found)]
    except Exception as e:
        log("  मॉडल लिस्ट नहीं मिली:", str(e)[:80])
        return []


def _try(m, prompt, json_mode, search):
    """एक मॉडल पर कोशिश। (नतीजा, कारण); नतीजा None हो तो अगला मॉडल"""
    why = ""
    for attempt in range(2):
        body = {"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.5, "maxOutputTokens": 16000}}
        if json_mode:
            body["generationConfig"]["responseMimeType"] = "application/json"
        if search:
            body["tools"] = [{"google_search": {}}]
        if m not in _no_think and re.search(r"gemini-(2\.5|3)", m) and "pro" not in m:
            body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
        try:
            r = requests.post(f"{GEM}/{m}:generateContent", params={"key": GEMINI_KEY}, json=body, timeout=240)
        except Exception as e:
            why = "नेटवर्क: " + str(e)[:80]
            time.sleep(6)
            continue
        if r.status_code == 400 and "think" in r.text.lower() and m not in _no_think:
            _no_think.add(m)                       # बिना thinkingConfig के उसी मॉडल पर दोबारा
            continue
        if r.status_code == 429:
            _quota["hits"] += 1
            return None, f"429 quota: {r.text[:100]}"      # quota 8 सेकंड में नहीं खुलता, दोबारा कोशिश बेकार
        if r.status_code in (500, 502, 503, 504):
            why = f"{r.status_code} {r.text[:100]}"
            log(f"  gemini {m}: {r.status_code}, रुककर दोबारा")
            time.sleep(10 * (attempt + 1))
            continue
        if r.status_code == 404:
            _dead.add(m)
            return None, f"404 {r.text[:100]}"
        if r.status_code != 200:
            return None, f"{r.status_code} {r.text[:120]}"
        try:
            txt = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"]).strip()
            if json_mode:
                txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt)
                return json.loads(txt), ""
            return txt, ""
        except Exception as e:
            why = "जवाब पढ़ने में दिक्कत: " + str(e)[:80]
            time.sleep(4)
    return None, why


def gem(prompt, json_mode=False, search=False):
    last = ""
    tried = set()
    for m in MODELS:
        if m in _dead:
            continue
        tried.add(m)
        out, why = _try(m, prompt, json_mode, search)
        if out is not None:
            return out
        last = why
        log(f"  gemini {m} नहीं चला: {why[:140]}")
        if _quota["hits"] >= 2:
            log("  ⚠ Gemini का quota ख़त्म दिख रहा है, और मॉडल नहीं आज़माते")
            return None
    avail = [m for m in list_models() if m not in tried and m not in _dead]
    log(f"  चालू मॉडल (Gemini की लिस्ट से): {avail[:5]}")
    for m in avail[:4]:
        out, why = _try(m, prompt, json_mode, search)
        if out is not None:
            log(f"  ✔ {m} चल गया। config.json के gemini_models में इसे सबसे ऊपर लिख दो")
            return out
        last = why
        log(f"  gemini {m} नहीं चला: {why[:140]}")
    return None


def news_headlines(ch):
    """चैनल के news_queries पर Google News की ताज़ा हेडलाइन (Gemini नहीं लगता)"""
    heads, seen = [], set()
    for q in ch.get("news_queries", [])[:5]:
        try:
            r = requests.get("https://news.google.com/rss/search",
                             params={"q": f"{q} when:2d", "hl": "hi", "gl": "IN", "ceid": "IN:hi"},
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
            for it in ET.fromstring(r.content).findall(".//item")[:6]:
                t = (it.findtext("title") or "").strip()
                if t and t not in seen:
                    seen.add(t)
                    heads.append(t)
        except Exception as e:
            log(f"  खबर नहीं मिली ({q}):", str(e)[:70])
    return "\n".join(heads[:20])


# ------------------------------------------------------------------ मुख्य
def main():
    if not GEMINI_KEY:
        raise SystemExit("GEMINI_API_KEY चाहिए")
    keys = list(CHANNELS)
    tokens = {k: access_token(CHANNELS[k]) for k in keys}
    any_token = next((t for t in tokens.values() if t), None)

    log("== अपने चैनलों का हाल")
    reports = {k: own_report(k, CHANNELS[k], tokens[k]) for k in keys}

    log("== ट्रेंड की कच्ची सूची")
    gtrends = google_trends()
    pool_yt = trending(any_token, "") if any_token or API_KEY else []
    per = {}
    for k in keys:
        ch = CHANNELS[k]
        qs = ch.get("news_queries", [])[:3]
        per[k] = {
            "yt_category_trending": trending(any_token, ch.get("category", "24")) if (any_token or API_KEY) else [],
            "hot_short": sum((hot_week(any_token, q, "short") for q in qs[:2]), []),
            "hot_long": sum((hot_week(any_token, q, "long") for q in qs[:1]), []),
            "web": news_headlines(ch),
        }
        time.sleep(3)

    chan_txt = ""
    for k in keys:
        ch = CHANNELS[k]
        rep = reports[k]
        recent = "; ".join(rep.get("recent_titles", [])[:8]) if isinstance(rep, dict) else ""
        chan_txt += (f"\n### चैनल '{k}' ({ch['name']})\nविषय: {ch['niche']}\nनियम: {ch.get('focus_rule', '')}\n"
                     f"मुख्य themes: {', '.join(ch.get('themes', []))}\nअपने हाल के वीडियो: {recent or 'पता नहीं'}\n"
                     f"अपने चैनल की कमज़ोरियाँ: {'; '.join(rep.get('weak_points', [])) if isinstance(rep, dict) else ''}\n"
                     f"इस हफ़्ते इस विषय में सबसे ज़्यादा चलने वाले Shorts:\n" + "\n".join(per[k]['hot_short'][:8]) +
                     "\nलंबे वीडियो:\n" + "\n".join(per[k]['hot_long'][:6]) +
                     "\nइस कैटेगरी की YouTube trending:\n" + "\n".join(per[k]['yt_category_trending'][:10]) +
                     f"\nइस विषय की आज की ताज़ा खबरें (Google News):\n{per[k]['web'][:2500]}\n")

    prompt = f"""तुम एक सख़्त YouTube content strategist हो। आज {TODAY}। भारत का हिंदी दर्शक।
मेरे {len(keys)} चैनल हैं। नीचे हर चैनल का विषय और नियम है, फिर आज की ट्रेंड सूचियाँ।

{chan_txt}

भारत में आज Google पर ट्रेंडिंग (सब विषय मिले हुए, गाने/राजनीति/अपराध वगैरह समेत):
{chr(10).join(gtrends[:30]) or '(नहीं मिला)'}

YouTube इंडिया की सामान्य trending (सब विषय):
{chr(10).join(pool_yt[:15]) or '(नहीं मिला)'}

तुम्हारा काम:
1. हर ट्रेंड/खबर को हर चैनल के विषय से मिलाकर 0-10 अंक दो कि वह उस चैनल के लिए कितना सही है। विषय से बाहर की चीज़ (गाने, राजनीति, अपराध, बेमेल खबर) को 0-3 दो।
2. हर चैनल के लिए सिर्फ़ {MIN_SCORE} या ज़्यादा अंक वाले चुनो, ज़्यादा से ज़्यादा 6।
3. एक ट्रेंड सिर्फ़ एक चैनल को जाए (जिससे सबसे ज़्यादा मेल हो)।
4. कोई चैनल के लायक पक्का ट्रेंड न हो तो उसकी relevant सूची खाली रखो। ज़बरदस्ती मत भरो।
5. कोई तथ्य, आँकड़ा या नाम खुद मत गढ़ो; सिर्फ़ ऊपर दिए डेटा से लो।
6. हर चैनल की 'strategy' 2-3 वाक्य हिंदी में: इस हफ़्ते क्या चल रहा है, इसलिए Shorts/लंबे में क्या और किस तरह के टाइटल।
7. dropped में 6-10 ऐसे ट्रेंड लिखो जो हटाए और क्यों (छोटा कारण)।

सिर्फ़ यह JSON दो:
{{"channels": {{"<चैनल की key>": {{"strategy": "", "avoid": ["क्या न बनाएँ, क्यों"],
  "relevant": [{{"trend": "ट्रेंड/खबर का सटीक नाम", "score": 8, "why": "क्यों इस चैनल के लायक और क्यों अभी चल रहा", "format": "short या long", "title_idea": "हिंदी टाइटल 70 अक्षर से कम"}}]}}}},
 "dropped": [{{"item": "", "reason": ""}}]}}"""

    log("== Gemini छँटाई")
    plan = gem(prompt, json_mode=True)
    if not plan or "channels" not in plan:
        log("⚠ Gemini छँटाई नहीं हुई; चैनल की अपनी niche-खोज के नतीजे सादे विकल्प की तरह रख रहे हैं")
        plan = {"channels": {}, "dropped": [], "fallback": True}
        for k in keys:
            rel = []
            for fmt, lst in (("short", per[k]["hot_short"]), ("long", per[k]["hot_long"])):
                for line in lst[:3]:
                    rel.append({"trend": line.split(" | ")[0], "score": MIN_SCORE, "format": fmt, "title_idea": "",
                                "why": "इस हफ़्ते इस विषय की खोज में सबसे ज़्यादा देखा गया (Gemini छँटाई उपलब्ध नहीं थी)"})
            plan["channels"][k] = {"strategy": "", "avoid": [], "relevant": rel}

    # असली सुरक्षा: अंक कम हो या ट्रेंड दो चैनलों में हो तो हटाओ
    seen, out = set(), {}
    for k in keys:
        c = plan["channels"].get(k, {})
        rel = []
        for r in sorted(c.get("relevant", []), key=lambda x: -float(x.get("score", 0) or 0)):
            name = str(r.get("trend", "")).strip().lower()
            if float(r.get("score", 0) or 0) < MIN_SCORE or not name or name in seen:
                continue
            seen.add(name)
            rel.append(r)
        c["relevant"] = rel[:6]
        out[k] = c

    (ROOT / "trends.json").write_text(json.dumps(
        {"generated_at": NOW.isoformat(timespec="minutes"), "min_score": MIN_SCORE, "fallback": bool(plan.get("fallback")), "channels": out,
         "dropped": plan.get("dropped", [])}, ensure_ascii=False, indent=1), encoding="utf-8")
    (ROOT / "channel_report.json").write_text(json.dumps(
        {"generated_at": NOW.isoformat(timespec="minutes"), "channels": reports}, ensure_ascii=False, indent=1), encoding="utf-8")

    md = [f"# ट्रेंड रिपोर्ट - {TODAY}\n"]
    for k in keys:
        c, rep = out[k], reports[k]
        md.append(f"## {CHANNELS[k]['name']}\n**रणनीति:** {c.get('strategy', '')}\n")
        if isinstance(rep, dict) and rep.get("weak_points"):
            md.append("**कमज़ोरियाँ:**\n" + "\n".join(f"- {w}" for w in rep["weak_points"]) + "\n")
        md.append("**आज के छँटे ट्रेंड:**\n" + ("\n".join(
            f"{i + 1}. [{r.get('format', '?')}] {r.get('title_idea') or r['trend']} (अंक {r['score']}) - {r.get('why', '')}"
            for i, r in enumerate(c["relevant"])) or "- आज कोई पक्का मेल खाता ट्रेंड नहीं, चैनल अपनी खबरों/themes से बनाएगा") + "\n")
    md.append("## हटाए गए ट्रेंड (जाँच के लिए)\n" + "\n".join(f"- {d.get('item')}: {d.get('reason')}" for d in plan.get("dropped", [])[:12]))
    (ROOT / "trend_report.md").write_text("\n".join(md), encoding="utf-8")
    log("तैयार: trends.json, channel_report.json, trend_report.md")


if __name__ == "__main__":
    main()
