"""Minimal EODHD client. Key comes ONLY from env EODHD_API_KEY; never printed or written.
Responses are cached on disk (data_cache/, git-ignored) so a rerun makes no repeat calls."""
import hashlib, json, os, time, urllib.parse, urllib.request, urllib.error

BASE = "https://eodhd.com/api/"
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data_cache", "eodhd")
CALLS = {"n": 0}


def _key():
    k = os.environ.get("EODHD_API_KEY", "").strip()
    if not k:
        raise RuntimeError("EODHD_API_KEY not set")
    return k


def scrub(text):
    k = os.environ.get("EODHD_API_KEY", "")
    return text.replace(k, "***") if k else text


def get(path, params=None, cache=True, retries=3):
    """Return (status, parsed_json_or_text). Cached by path+params (key excluded)."""
    params = dict(params or {})
    params.setdefault("fmt", "json")
    tag = hashlib.sha1((path + json.dumps(params, sort_keys=True)).encode()).hexdigest()
    fp = os.path.join(CACHE, tag[:2], tag + ".json")
    if cache and os.path.exists(fp):
        return 200, json.load(open(fp))
    q = urllib.parse.urlencode({**params, "api_token": _key()})
    url = BASE + path + "?" + q
    for a in range(retries):
        try:
            CALLS["n"] += 1
            raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "graham-research"}), timeout=90).read()
            try:
                data = json.loads(raw)
            except Exception:
                data = raw.decode("utf-8", "replace")[:500]
            if cache:
                os.makedirs(os.path.dirname(fp), exist_ok=True)
                json.dump(data, open(fp, "w"))
            return 200, data
        except urllib.error.HTTPError as e:
            body = scrub(e.read().decode("utf-8", "replace")[:300])
            if e.code == 429:
                time.sleep(20 * (a + 1)); continue
            return e.code, body
        except Exception as e:
            if a == retries - 1:
                return -1, scrub(str(e))[:300]
            time.sleep(5)
    return 429, "rate limited"
