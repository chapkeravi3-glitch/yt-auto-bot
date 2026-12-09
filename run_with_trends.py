#!/usr/bin/env python3
"""
run_with_trends.py - main.py को बिना छेड़े चलाता है, पर हर चैनल को सिर्फ़ उसी के विषय के छँटे हुए ट्रेंड और आज की रणनीति देता है।
auto.yml में `python main.py ...` की जगह `python run_with_trends.py ...` चलता है (वही arguments)।
trends.json न मिले या 3 दिन से पुरानी हो तो बेमेल ट्रेंड नहीं दिए जाते; चैनल अपनी खबरों/themes से बनाता है।

नया: थंबनेल/टाइटल/हैशटैग एजेंट (thumbnail_agent.py) और कई Gemini keys (ai_keys.py) यहीं से जुड़ते हैं,
इसलिए main.py में कुछ जोड़ना ज़रूरी नहीं।
"""
import sys
import json
import datetime
from pathlib import Path

import main as M

ROOT = Path(__file__).parent

# थंबनेल/टाइटल/हैशटैग एजेंट + कई Gemini keys। कुछ भी दिक्कत हो तो बोट पुराने तरीक़े से चलता रहता है
try:
    import thumbnail_agent
    thumbnail_agent.install(M)
except Exception as e:
    M.log(f"  [packaging] एजेंट चालू नहीं हुआ, पुराना तरीक़ा चलेगा: {str(e)[:150]}")


def arg(name):
    a = sys.argv
    return a[a.index(name) + 1] if name in a and a.index(name) + 1 < len(a) else None


def load_plan(key):
    try:
        data = json.loads((ROOT / "trends.json").read_text(encoding="utf-8"))
        gen = datetime.datetime.fromisoformat(data["generated_at"])
        if gen.tzinfo is None:
            gen = gen.replace(tzinfo=datetime.timezone.utc)
        if (datetime.datetime.now(datetime.timezone.utc) - gen).days > 3:
            M.log("  ⚠ trends.json 3 दिन से पुरानी है, ट्रेंड नहीं दे रहे")
            return None
        return data["channels"].get(key)
    except Exception as e:
        M.log(f"  trends.json नहीं पढ़ी ({str(e)[:60]}), ट्रेंड नहीं दे रहे")
        return None


KEY = arg("--channel")
FMT = arg("--type")
PLAN = load_plan(KEY) if KEY else None


def only_relevant_trends():
    if not PLAN:
        return []
    out = []
    for r in PLAN.get("relevant", []):
        if FMT and r.get("format") in ("short", "long") and r["format"] != FMT:
            continue                                    # Short के रन में सिर्फ़ Short वाले आइडिया
        out.append(f"{r['trend']} - {r.get('why', '')} (सुझाया टाइटल: {r.get('title_idea', '')})")
    M.log(f"  इस चैनल के लिए छँटे ट्रेंड: {len(out)}")
    return out


_orig_make_script = M.make_script


def make_script_with_strategy(ch, kind, models, recent, headlines, trends=None):
    if PLAN and PLAN.get("strategy"):
        ch = dict(ch)
        extra = " TODAY'S CHANNEL STRATEGY (from real trend research): " + PLAN["strategy"]
        if PLAN.get("avoid"):
            extra += " DO NOT make: " + "; ".join(PLAN["avoid"])
        ch["focus_rule"] = (ch.get("focus_rule", "") + extra).strip()
    return _orig_make_script(ch, kind, models, recent, headlines, trends)


M.fetch_trends = only_relevant_trends
M.make_script = make_script_with_strategy

if __name__ == "__main__":
    try:
        M.main()
    except Exception as e:
        M.log(f"❌ फेल: {e}")
        sys.exit(1)
