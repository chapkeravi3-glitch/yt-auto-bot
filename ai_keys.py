#!/usr/bin/env python3
"""
ai_keys.py  -  yt-auto-bot ke liye "kaam chalta rahe" system

Kya karta hai:
  1. Gemini ki KAI keys ek ke baad ek (round-robin) use karta hai.
     Ek key/model ki limit (429) bhar jaye to turant agli key par chala jata hai,
     lambi der intezaar nahi karta. Script, packaging aur Gemini ki aawaz (TTS) teeno me.
  2. Saari Gemini keys/models fail ho jayen to dusre FREE AI (Groq, Cerebras,
     OpenRouter, Mistral) se script banwata hai.
  3. Kharab/galat key apne-aap hata deta hai aur log me batata hai (key kabhi print nahi hoti).

Keys sirf GitHub Secrets me rakho (repo public hai, code me kabhi nahi):
    GEMINI_API_KEYS      = key1,key2,key3,...   (comma se alag)   <- sabse aasan
    GEMINI_API_KEY       = (purani wali, chalti rahegi)
    GROQ_API_KEY         = ...      (ya GROQ_API_KEYS = a,b,c)
    CEREBRAS_API_KEY     = ...
    OPENROUTER_API_KEY   = ...
    MISTRAL_API_KEY      = ...
Model badalna ho to: GROQ_MODEL, CEREBRAS_MODEL, OPENROUTER_MODEL, MISTRAL_MODEL.

Jodna: thumbnail_agent.install(...) ise apne-aap chalu kar deta hai (alag line nahi chahiye),
bas ye file repo me ho aur auto.yml ke env me upar wale secrets ho.
"""
import base64
import json
import os
import re
import time
import wave
from pathlib import Path

import requests


def log(*a):
    print(*a, flush=True)


def _split(v):
    return [x.strip() for x in re.split(r"[,\s;]+", v or "") if x.strip()]


def _collect(names, numbered=None):
    keys = []
    for n in names:
        keys += _split(os.environ.get(n, ""))
    if numbered:
        for i in range(2, 21):
            keys += _split(os.environ.get(f"{numbered}_{i}", ""))
    out = []
    for k in keys:
        if k not in out:
            out.append(k)
    return out


# --------------------------------------------------------------------------
# Keys ka pool (round-robin + limit bhar jaye to kuch der ke liye band)
# --------------------------------------------------------------------------
class Pool:
    def __init__(self, keys):
        self.keys = list(keys)
        self.rr = 0
        self.blocked = {}          # (key, model) -> kab tak band

    def _free(self, key, model, now):
        return self.blocked.get((key, model), 0) <= now and self.blocked.get((key, "*"), 0) <= now

    def take(self, model, wait_max=70):
        for _ in range(2):
            now = time.time()
            n = len(self.keys)
            for j in range(n):
                idx = (self.rr + j) % n
                if self._free(self.keys[idx], model, now):
                    self.rr = idx + 1
                    return self.keys[idx]
            soon = min((max(self.blocked.get((k, model), 0), self.blocked.get((k, "*"), 0))
                        for k in self.keys), default=0)
            if now < soon <= now + wait_max:
                time.sleep(soon - now + 1)
            else:
                return None
        return None

    def block(self, key, model, kind):
        until = time.time() + (86400 if kind == "day" else 65)
        self.blocked[(key, model)] = until
        no = self.keys.index(key) + 1
        if model == "*":
            log(f"  [keys] key #{no} काम की नहीं (गलत/बंद), हटा दी")
        else:
            log(f"  [keys] key #{no} ({model}) की {'आज की' if kind == 'day' else 'मिनट की'} "
                f"सीमा भर गई, अगली key पर")


def _limit_kind(text):
    return "day" if re.search(r"per.?day|daily|PerDay", text or "", re.I) else "minute"


def _bad_key(status, text):
    return status in (400, 401, 403) and bool(
        re.search(r"API key not valid|API_KEY_INVALID|PERMISSION_DENIED|expired|key.*(invalid|disabled)",
                  text or "", re.I))


def _parse_json_text(txt):
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", (txt or "").strip())
    return json.loads(txt)


# --------------------------------------------------------------------------
# Gemini (text/JSON) - main._gemini_try ki jagah
# --------------------------------------------------------------------------
def gemini_try(pool, model, prompt, max_tokens):
    """(nateeja, karan) lautata hai - main.py ke _gemini_try jaisa hi."""
    use_think = bool(re.search(r"gemini-(2\.5|3)", model)) and "pro" not in model
    last, server_fails = "कुछ नहीं", 0
    for attempt in range(1, 3 * max(2, len(pool.keys)) + 3):
        key = pool.take(model)
        if key is None:
            return None, f"{model}: सारी keys की सीमा भर गई"
        gen = {"temperature": 0.9, "responseMimeType": "application/json",
               "maxOutputTokens": max_tokens}
        if use_think:
            gen["thinkingConfig"] = {"thinkingBudget": 0}
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                params={"key": key},
                json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": gen},
                timeout=300)
        except Exception as e:
            last = str(e)[:150]
            time.sleep(5)
            continue
        sc = r.status_code
        if sc == 429:
            pool.block(key, model, _limit_kind(r.text))
            last = f"{model} 429"
            continue
        if sc in (500, 502, 503, 504):
            server_fails += 1
            last = f"{model} {sc}"
            if server_fails >= 3:
                return None, last
            time.sleep(min(8 * server_fails, 30))
            continue
        if sc == 404:
            log(f"  मॉडल {model} नहीं मिला (बंद हो चुका होगा)")
            return None, f"{model} 404"
        if sc == 400 and use_think and "think" in r.text.lower():
            use_think = False
            continue
        if _bad_key(sc, r.text):
            pool.block(key, "*", "day")
            last = f"key खराब ({sc})"
            continue
        if sc != 200:
            return None, f"{model} {sc}: {r.text[:150]}"
        try:
            parts = r.json()["candidates"][0]["content"]["parts"]
            data = _parse_json_text("".join(p.get("text", "") for p in parts))
            os.environ["GEMINI_API_KEY"] = key       # baaki code (photo-jaanch) isi chalti key ko use kare
            return data, ""
        except Exception as e:
            last = f"JSON पढ़ने में दिक्कत: {str(e)[:100]}"
            time.sleep(3)
    return None, last


# --------------------------------------------------------------------------
# Gemini aawaz (TTS) - main.tts_gemini ki jagah
# --------------------------------------------------------------------------
def gemini_tts(pool, text, voice_name, model, path):
    prompt = ("Read the following in natural, warm, conversational Hindi, like a friendly human "
              "storyteller. Smooth flow, natural short pauses, never robotic:\n\n" + text)
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {
                                     "prebuiltVoiceConfig": {"voiceName": voice_name}}}}}
    server_fails = 0
    for attempt in range(1, 3 * max(2, len(pool.keys)) + 3):
        key = pool.take(model)
        if key is None:
            return False
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                params={"key": key}, json=body, timeout=180)
        except Exception as e:
            log(f"  Gemini आवाज़: नेटवर्क दिक्कत {str(e)[:80]}")
            time.sleep(8)
            continue
        sc = r.status_code
        if sc == 429:
            pool.block(key, model, _limit_kind(r.text))
            continue
        if sc in (500, 502, 503, 504):
            server_fails += 1
            if server_fails >= 3:
                return False
            time.sleep(min(10 * server_fails, 40))
            continue
        if _bad_key(sc, r.text):
            pool.block(key, "*", "day")
            continue
        if sc != 200:
            log(f"  Gemini आवाज़ {sc}: {r.text[:200]}")
            return False
        try:
            parts = r.json()["candidates"][0]["content"]["parts"]
            b64 = next(p["inlineData"]["data"] for p in parts if "inlineData" in p)
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(24000)
                w.writeframes(base64.b64decode(b64))
            if Path(path).stat().st_size > 5000:
                return True
        except Exception as e:
            log(f"  Gemini आवाज़ में ऑडियो नहीं आया ({str(e)[:80]}), दोबारा")
            time.sleep(4)
    return False


# --------------------------------------------------------------------------
# Dusre free AI (OpenAI jaisa API) - Gemini sab fail ho to
# --------------------------------------------------------------------------
def _providers():
    spec = [
        ("Groq", "https://api.groq.com/openai/v1/chat/completions",
         ["GROQ_API_KEYS", "GROQ_API_KEY"], "GROQ_MODEL", "llama-3.3-70b-versatile"),
        ("Cerebras", "https://api.cerebras.ai/v1/chat/completions",
         ["CEREBRAS_API_KEYS", "CEREBRAS_API_KEY"], "CEREBRAS_MODEL", "llama-3.3-70b"),
        ("OpenRouter", "https://openrouter.ai/api/v1/chat/completions",
         ["OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"], "OPENROUTER_MODEL",
         "meta-llama/llama-3.3-70b-instruct:free"),
        ("Mistral", "https://api.mistral.ai/v1/chat/completions",
         ["MISTRAL_API_KEYS", "MISTRAL_API_KEY"], "MISTRAL_MODEL", "mistral-small-latest"),
    ]
    out = []
    for name, url, envs, model_env, default in spec:
        keys = _collect(envs)
        if keys:
            out.append({"name": name, "url": url, "keys": keys,
                        "model": os.environ.get(model_env, default)})
    return out


def other_ai(provs, prompt, max_tokens):
    mx = min(max_tokens, 12000)
    for p in provs:
        for i, key in enumerate(p["keys"]):
            body = {"model": p["model"], "temperature": 0.9, "max_tokens": mx,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"}}
            for attempt in range(2):
                try:
                    r = requests.post(p["url"], json=body, timeout=240,
                                      headers={"Authorization": f"Bearer {key}"})
                except Exception as e:
                    log(f"  [{p['name']}] नेटवर्क दिक्कत: {str(e)[:80]}")
                    break
                if r.status_code == 400 and "response_format" in body:
                    body.pop("response_format")          # कुछ मॉडल JSON-मोड नहीं मानते
                    continue
                if r.status_code == 200:
                    try:
                        txt = r.json()["choices"][0]["message"]["content"]
                        data = _parse_json_text(txt)
                        log(f"  ✔ {p['name']} ({p['model']}) से स्क्रिप्ट मिल गई")
                        return data
                    except Exception as e:
                        log(f"  [{p['name']}] जवाब पढ़ने में दिक्कत: {str(e)[:80]}")
                        break
                log(f"  [{p['name']}] key #{i + 1}: {r.status_code} {r.text[:100]}")
                break
    return None


# --------------------------------------------------------------------------
def install(m):
    keys = _collect(["GEMINI_API_KEYS", "GEMINI_API_KEY"], "GEMINI_API_KEY")
    if keys:
        os.environ["GEMINI_API_KEY"] = keys[0]
    pool = Pool(keys)
    provs = _providers()
    log(f"  [keys] Gemini keys: {len(keys)} | दूसरे AI: "
        f"{', '.join(p['name'] + '×' + str(len(p['keys'])) for p in provs) or 'कोई नहीं'}")

    if keys:
        m._gemini_try = lambda key, model, prompt, max_tokens: gemini_try(pool, model, prompt, max_tokens)
        m.tts_gemini = lambda text, voice_name, model, path: gemini_tts(pool, text, voice_name, model, path)

    orig = m.gemini_json

    def gemini_json(prompt, models, max_tokens):
        try:
            return orig(prompt, models, max_tokens)
        except Exception as e:
            if not provs:
                raise
            log(f"  Gemini से नहीं बना ({str(e)[:80]}), दूसरे मुफ़्त AI आज़मा रहे हैं")
            data = other_ai(provs, prompt, max_tokens)
            if data is not None:
                return data
            raise

    m.gemini_json = gemini_json
