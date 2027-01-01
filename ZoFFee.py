#!/usr/bin/env python3
"""
MODE=auto    -> state দেখে নিজেই ঠিক করে (ডিফল্ট)
MODE=full    -> discovery + API + slug probe
MODE=refresh -> শুধু edge-cache-token rotate
"""

import os, re, json, time, socket, random, sys, threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import requests

START = time.time()
MODE = os.getenv("MODE", "auto").lower()
WORKERS = int(os.getenv("WORKERS", "24"))
BUDGET = int(os.getenv("BUDGET", "150"))
FULL_BUDGET = int(os.getenv("FULL_BUDGET", "420"))
MAX_PROBE = int(os.getenv("MAX_PROBE", "8"))

_t = None
_lk = threading.Lock()

def _die():
    print(f"\n[!] watchdog @ {int(time.time()-START)}s", flush=True)
    os._exit(2)

def arm(sec):
    global _t
    with _lk:
        if _t:
            _t.cancel()
        _t = threading.Timer(sec, _die)
        _t.daemon = True
        _t.start()

def log(*a):
    print(f"[{int(time.time()-START):>3}s]", *a, flush=True)

# ---------------- Geo-DNS ----------------
ECS = os.getenv("BD_ECS", "103.4.145.0/24")
_rc = {}

def _doh(host):
    if host in _rc:
        return _rc[host]
    ips = []
    for rt in ("A", "AAAA"):
        try:
            r = requests.get("https://dns.google/resolve", timeout=6,
                             params={"name": host, "type": rt,
                                     "edns_client_subnet": ECS})
            for a in r.json().get("Answer", []):
                if a.get("type") in (1, 28):
                    ips.append(a["data"])
        except Exception:
            pass
    _rc[host] = ips
    return ips

_gai = socket.getaddrinfo
def _patched(host, port, family=0, type=0, proto=0, flags=0):
    try:
        return _gai(host, port, family, type, proto, flags)
    except socket.gaierror:
        ips = _doh(host)
        if not ips:
            raise
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET,
                 socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]
socket.getaddrinfo = _patched

# ---------------- Config ----------------
SITE = "https://toffeelive.com"
PAGES = [f"{SITE}/en/live", f"{SITE}/bn/live", f"{SITE}/en/sports"]
COMMUNITY = ("https://raw.githubusercontent.com/mrbro01x/toffee_v3/"
             "main/toffee_channels.json")
API = "https://entitlement-prod.services.toffeelive.com/toffee/BD/DK/web/playback"
TOKEN = os.getenv("DEVICE_TOKEN")
OUT, M3U = "results", "toffee.m3u"
STATE, META, SLUGS = f"{OUT}/results.json", f"{OUT}/meta.json", f"{OUT}/slugs.json"
os.makedirs(OUT, exist_ok=True)

UAS = [
 "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
 "Toffee (Linux;Android 14) AndroidXMedia3/1.1.1/64103898/4d2ec9b8c7534adc",
 "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
]
UA = UAS[1]
H = {"Accept": "application/json", "Content-Type": "application/json",
     "User-Agent": UA, "Origin": SITE, "Referer": SITE + "/"}
if TOKEN:
    H["Authorization"] = f"Bearer {TOKEN}"

# এমবেডেড seed: cid -> name (পেজ থেকে সংগৃহীত আসল ID)
SEED_IDS = {
 "kK2aX5UBrjBfS2_RBcKf": "Zee Bangla", "0C63X5UBv9knK3AHxaOs": "HUM",
 "T9O9X5UBm1RY_In7UXFv": "HUM Masala", "WtPBX5UBm1RY_In7mXEU": "HUM Sitaray",
 "DNMXs5UBm1RY_In7IJ72": "Toffee TV", "wHLVIJ4B7a1HdMSjaGLJ": "NTV",
 "xi6xX5UBv9knK3AH9aMk": "Sony Aath", "qnv835oBcqxnFHJBuQcB": "Channel i",
 "7x0Jd5YBEef-9-uVv_Gy": "Zee Anmol", "PS6F-JQBv9knK3AHqjVz": "B4U Music",
 "DK8dd5YBrjBfS2_Ru22e": "Zing", "-y50-JQBv9knK3AHLzSn": "Sony Entertainment Television HD",
 "py5j-JQBv9knK3AHxDTY": "Sony Ten Sports 1 HD", "sy5m-JQBv9knK3AHYTTk": "Sony Ten Sports 2 HD",
 "ltPQX5UBm1RY_In7b3F1": "Zee TV HD", "5cwRnZUBtpl-Sbt7wWrN": "&TV HD",
 "5y7HX5UBv9knK3AHs6Nk": "Zee Cinema HD", "Uy6Q-JQBv9knK3AHcDUQ": "Eurosport HD",
 "Xi_Ga5oBNnOkwJLWkhKP": "Somoy TV", "JiK-_poBEef-9-uVZv6L": "Bangla TV",
 "o3v235oBcqxnFHJBkAdC": "Ekhon TV", "0y_tDJsBNnOkwJLWNrdE": "Global TV",
 "b60Ss5UBrjBfS2_RJPb8": "Toffee Movies", "PiL635oBEef-9-uV2uCe": "Jamuna TV",
 "KECGB54BuUSiBsg_dHyj": "Rajdhani TV", "ES_cZZsBNnOkwJLW1Oz1": "Independent TV",
 "WyPuDJsBEef-9-uVUA_z": "Channel S", "JS1AqZgBNnOkwJLWlwg-": "EPL channel 1",
 "Mi1QqZgBNnOkwJLWxggo": "EPL channel 2", "Pi1TqZgBNnOkwJLWVggf": "EPL channel 3",
 "OyEz-ZgBEef-9-uVnhcx": "EPL Channel 4", "6CHi_5gBEef-9-uV-Bx_": "EPL Channel 5",
 "6y_b4poBNnOkwJLWmn7X": "EPL Channel 6", "li_llpsBNnOkwJLWzf3P": "EPL channel 7",
 "x3volpsBcqxnFHJBS5w8": "EPL channel 8", "HHnAgJkBcqxnFHJBabwO": "BFL Live 1",
 "MXnGgJkBcqxnFHJBILyR": "BFL Live 2", "nUB7JJ4BuUSiBsg_sKJF": "BFL Live 5",
 "F9UM56ABalKyvLQIr9B1": "AWSN TV", "S9bzFaEBalKyvLQIrh3b": "Al Jazeera",
 "vi5n-JQBv9knK3AHqzTC": "Sony Ten Sports 3 HD", "VC6Q-JQBv9knK3AHhTXt": "Sony Max HD",
 "PC6F-JQBv9knK3AHlTUO": "Sony Max", "QMwWnZUBtpl-Sbt7S2sx": "Sony Pix HD",
 "KC6x-JQBv9knK3AHqjYc": "Sony Sab HD", "1i6e-JQBv9knK3AHHTXR": "Sony Sab",
 "KS6x-JQBv9knK3AHwDZy": "Colors", "ny6W-JQBv9knK3AHujXC": "Colors Rishtey",
 "7C6j-JQBv9knK3AHVzUA": "& Pictures HD", "-C7MX5UBv9knK3AHdKOi": "Star Plus",
 "mC6W-JQBv9knK3AHfDWA": "Star Gold", "AS6s-JQBv9knK3AHDTZb": "Star Bharat",
 "1y6e-JQBv9knK3AHNDWb": "Star Jalsha", "7S6j-JQBv9knK3AHbzXC": "Zee Bollywood",
 "U3QEd5YBcqxnFHJBpYzc": "Zee Action", "Ny61-JQBv9knK3AHgzZ7": "Zee Cafe HD",
 "Pc3RD5YBtpl-Sbt7doxr": "Zee Bangla Cinema", "Ni61-JQBv9knK3AHcDYc": "Zee News",
 "2S5t-JQBv9knK3AHJTTW": "Zee Business", "Ai51-JQBv9knK3AH_jWs": "B4U Movies",
 "Ii5_-JQBv9knK3AHLDV3": "Sony Max 2", "ay7uX5UBv9knK3AHs6TI": "Sony Wah",
 "Ay6s-JQBv9knK3AHJTY1": "Sony Pal", "OnSlPJYBcqxnFHJB6lFX": "Sony BBC Earth HD",
 "ES55-JQBv9knK3AHNDWC": "Sony BBC Earth", "Ly6C-JQBv9knK3AHOjXt": "Animal Planet HD",
 "MC6C-JQBv9knK3AHUzUT": "Animal Planet", "IC5_-JQBv9knK3AHFDXh": "Discovery HD",
 "ra2x_pQBrjBfS2_RWG9l": "Discovery", "V__o054BObUt2AG6LL5C": "Discovery Science",
 "JNQA_58BalKyvLQIhiVD": "Discovery Turbo", "rYOv_p8BJIOHmUelrnXh": "TLC HD",
 "1YPq_p8BJIOHmUelSHXc": "TLC", "7oPt_p8BJIOHmUelhXWj": "History TV",
 "CNT2_p8BalKyvLQIBSUG": "Investigation Discovery HD", "G4ML_58BJIOHmUelNXZr": "Cartoon Network HD",
 "DYMI_58BJIOHmUelm3aK": "Cartoon Network", "FdT9_p8BalKyvLQIpCUP": "Discovery Kids",
 "30CTPp4BuUSiBsg_hsEF": "Nick", "9UCXPp4BuUSiBsg_TsEu": "Nick Jr",
 "NtUqvqABalKyvLQIAm9I": "Pogo", "O9UsvqABalKyvLQIY2-G": "Sonic",
 "I4fIpqEBJIOHmUelirBF": "Sony Yay", "itdbVKEBalKyvLQI94RR": "Quran TV",
 "JdjLpqEBalKyvLQIrDPD": "Sunnah TV", "9dijmqEBalKyvLQIIAFj": "Islamic TV",
}

SEED = {
 "zee bangla": "zee_bangla", "hum": "hum_tv", "hum masala": "hum_masala",
 "hum sitaray": "hum_sitaray", "toffee tv": "toffee_drama", "ntv": "n_tv",
 "sony aath": "sonyaath", "channel i": "channel_i", "zee anmol": "zee_anmol",
 "b4u music": "b4u_music", "zing": "zing_sd",
 "sony entertainment television hd": "sonyentertainmnt_hd",
 "sony sab hd": "sonysab_hd", "zee tv hd": "zee_tv_hd", "and tv hd": "and_tv_hd",
 "sony entertainment television": "sony_entertainment", "somoy tv": "somoy_tv",
 "bangla tv": "bangla_tv", "ekhon tv": "ekhon_tv", "global tv": "globaltv",
 "toffee movies": "toffee_movie", "jamuna tv": "jamuna_tv",
 "rajdhani tv": "rajdhani_tv", "independent tv": "independent_tv",
 "channel s": "channel_s_tv", "ekattor tv": "ekattor_tv", "ananda tv": "anandatv",
 "bijoy tv": "bijoytv", "asian tv hd": "asian_tv", "desh tv": "desh_tv",
 "nexus tv": "nexus_tv", "mohona tv": "mohona_tv", "euro sport hd": "euro_sports_hd",
 "eurosport hd": "euro_sports_hd", "awsn tv": "awsn",
 "sony ten sports 1 hd": "sony_sports_1_hd", "sony ten sports 2 hd": "sony_sports_2_hd",
 "sony ten sports 5 hd": "sony_sports_5_hd", "sony max hd": "sony_max_hd",
 "sony max": "sony_max", "sony pix hd": "sonypix_hd", "zee cafe hd": "zee_cafe_hd",
 "b4u movies": "b4u_movies", "sony max 2": "sonymax_2",
 "zee bangla cinema": "zee_bangla_cinema", "and pictures hd": "andpicture_hd",
 "zee bollywood": "zee_bolly", "zee action": "zee_action",
 "zee cinema hd": "zee_cinema_hd", "al jazeera": "al_jazeera",
 "france24": "france24", "dw": "dw_tv", "cnn": "cnn", "trt world": "trt_world",
 "tlc hd": "tlc_hd", "tlc": "tlc_sd", "animal planet hd": "animal_planet_hd",
 "animal planet": "animal_planet_sd", "sony bbc earth hd": "sonybbc_earth_hd",
 "discovery hd": "discovery_hd", "discovery": "discovery_sd",
 "discovery science": "discovery_science", "discovery turbo": "discovery_turbo",
 "investigation discovery hd": "discovary_investigation_hd",
 "cartoon network hd": "cartoon_network_hd", "cartoon network": "cartoon_network_sd",
 "discovery kids": "discovery_kids", "pogo": "pogo_sd", "sony yay": "sonyyay",
 "quran tv": "saudi_quran", "sunnah tv": "saudi_sunnah", "channel 24": "channel_24",
 "dbc news": "dbc_news", "atn news": "atn_news", "news24": "news24hd",
 "satv hd": "satv_hd", "rtv": "rtv_b", "banglavision": "bangla_vision",
 "atn bangla": "atn_bangla", "boishakhi tv": "boishakhi", "channel 9": "channel_9",
 "my tv": "my_tv", "btv hd": "btv_hd", "sangsad tv": "btv_sangshodh",
 "btv world": "btv_world", "ekushey tv": "ekushey_tv", "btv chattogram": "btv_ctg",
 "star gold": "star_gold", "star plus": "star_plus", "star bharat": "star_bharat",
 "colors": "colors", "colors rishtey": "colors_rishtey", "sony sab": "sony_sab",
 "sony wah": "sony_wah", "sony pal": "sony_pal", "zee news": "zee_news",
 "rtr planeta": "rtr_planet", "euro news": "euro_news", "arirang tv": "arirang",
 "channel news asia": "channel_n_asia", "zee business": "zee_business",
 "kbs world 24": "kbs_world24", "tv5monde": "tv5_monde",
 "nhk world-japan": "nhk_world", "rt": "rt", "zoom": "zoom_tv",
 "mtv beats hd": "mtv_beats_hd", "mtv india": "mtv", "vh1 hd": "vh1_hd",
 "nick": "nick", "nick jr": "nick_junior", "sonic": "sonic",
 "ngc": "ngc_sd", "ngc wild": "ngc_wild", "discovery asia": "discovery_asia",
 "fox life": "fox_life", "history tv": "history_tv", "tech storm": "tech_storm",
 "infinity hd": "colors_infinity_hd", "comedy central hd": "comedy_central_hd",
 "colors bangla": "colors_b", "colors bangla cinema": "colors_bangla_cinema",
 "star jalsha": "star_jalsha", "jalsha movies": "jalsha_movies",
 "sony pix": "sony_pix", "i film english": "iflim_english",
 "lotus macau": "lotus_macau", "ten cricket": "ten_cricket",
 "ten 1": "ten_1", "ten 2": "ten_2", "ten 3": "ten_3",
}

URL_RE = re.compile(r"(https?://[^/]+)(/(?:cdn/live|live)/[^?#]+)"
                    r"(?:\?[^\s]*?edge-cache-token=([^\s&]+))?")

def split_url(u):
    m = URL_RE.search(u or "")
    return (m.group(1), m.group(2), m.group(3)) if m else (None, None, None)

def build(host, path, tok):
    return f"{host}{path}?edge-cache-token={tok}"

def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()

def variants(name):
    b = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")
    out = [b, b[:-3] if b.endswith(("_hd", "_sd")) else b + "_hd",
           b + "_sd", b.replace("_hd", ""), b.replace("tv", "_tv"),
           b.replace("sony_ten_", "sony_sports_"), b.replace("sony_ten_", "sony_"),
           b.replace("television", "tv"), b.replace("sony_", ""), "sony_" + b]
    if b.endswith("_hd"):
        out.append(b[:-3] + "_hd")
    s = SEED.get(norm(name))
    if s:
        out.insert(0, s)
    return list(dict.fromkeys(x.strip("_") for x in out if x and x.strip("_")))

# ---------------- HTTP ----------------
def fetch(url, ua=None, timeout=15):
    return requests.get(url, timeout=timeout,
                        headers={"User-Agent": ua or UA, "Referer": SITE + "/",
                                 "Accept-Language": "en-US,en;q=0.9"})

def find_stream(o):
    r = []
    if isinstance(o, dict):
        for v in o.values():
            r += find_stream(v)
    elif isinstance(o, list):
        for v in o:
            r += find_stream(v)
    elif isinstance(o, str) and ".m3u8" in o:
        r.append(o)
    return r

def playback(cid, timeout=10):
    try:
        r = requests.post(f"{API}/{cid}", headers=H, json={}, timeout=timeout)
        if r.status_code >= 400:
            return ""
        d = r.json() if "json" in r.headers.get("content-type", "") else None
        return (find_stream(d) or [""])[0]
    except Exception:
        return ""

def alive(url, timeout=6):
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout,
                         stream=True)
        if r.status_code != 200:
            return False
        head = next(r.iter_content(64), b"")
        r.close()
        return head.lstrip().startswith(b"#EXTM3U")
    except Exception:
        return False

# ---------------- discovery ----------------
ANCHOR = re.compile(
    r'href="[^"]*/watch/([A-Za-z0-9_\-]{15,30})"[\s\S]{0,300}?alt="([^"]{1,80})"')
SLUG_IN_LINK = re.compile(r"/(?:cdn/live|live)/([^/?#]+)/")

def from_community(found, slug_map):
    try:
        r = fetch(COMMUNITY, timeout=20)
        if r.status_code != 200:
            log(f"community HTTP {r.status_code}")
            return
        data = r.json()
        chans = data.get("channels") or data
        n = 0
        for ch in chans:
            cid = ch.get("channel_id") or ch.get("id")
            name = ch.get("channel_name") or ch.get("name")
            if not cid or not name:
                continue
            found.setdefault(cid, {"id": cid, "name": name.strip(),
                                   "logo": ch.get("logo") or "",
                                   "premium": False})
            m = SLUG_IN_LINK.search(ch.get("link") or "")
            if m:
                slug_map[cid] = m.group(1)
            n += 1
        log(f"community: {n}")
    except Exception as e:
        log(f"community: {e}")

def from_pages(found):
    for p in PAGES:
        got = 0
        for ua in UAS[:2]:
            try:
                r = fetch(p, ua=ua, timeout=15)
            except Exception as e:
                log(f"{p}: {e}")
                continue
            body = r.text or ""
            if got == 0:
                log(f"{p} ua={UAS.index(ua)} HTTP {r.status_code} len={len(body)}")
            for cid, name in ANCHOR.findall(body):
                if cid not in found:
                    found[cid] = {"id": cid, "name": name.strip(),
                                  "logo": "", "premium": False}
                    got += 1
            if got:
                break
        if got == 0:
            log(f"  first: {body[:140].replace(chr(10), ' ')}")

def discover(slug_map):
    found = {}
    from_community(found, slug_map)
    if len(found) < 40:
        from_pages(found)
    for cid, name in SEED_IDS.items():
        found.setdefault(cid, {"id": cid, "name": name, "logo": "", "premium": False})
    for c in found.values():
        if not c["logo"]:
            c["logo"] = ("https://assets-prod.services.toffeelive.com/"
                         f"w_240,q_75,f_webp/{c['id']}/posters/x.png")
    return sorted(found.values(), key=lambda c: c["name"].lower())

# ---------------- MODE: full ----------------
def load_slugs():
    try:
        return json.load(open(SLUGS, encoding="utf-8"))
    except Exception:
        return {}

def run_full():
    arm(FULL_BUDGET)
    slug_map = load_slugs()
    chans = discover(slug_map)
    log(f"channels: {len(chans)}")
    if not chans:
        return 2

    with ThreadPoolExecutor(WORKERS) as ex:
        urls = list(ex.map(lambda c: playback(c["id"]), chans))

    entries, host, tok, tmpl = [], None, None, None
    for c, u in zip(chans, urls):
        h, path, t = split_url(u)
        if not (h and t):
            continue
        if not tok:
            host, tok = h, t
            tmpl = ("/live/{}/index.m3u8" if path.endswith("index.m3u8")
                    else "/cdn/live/{}/playlist.m3u8")
            log(f"token {host} tmpl={tmpl}")
        m = SLUG_IN_LINK.search(path)
        if m:
            slug_map[c["id"]] = m.group(1)
        entries.append({"name": c["name"], "group": "Free", "logo": c["logo"],
                        "url": u, "cid": c["id"]})
    log(f"free: {len(entries)}")
    if not tok:
        return 2

    done = {e["cid"] for e in entries}
    jobs = []
    for c in chans:
        if c["id"] in done:
            continue
        known = slug_map.get(c["id"])
        cands = ([known] if known else []) + variants(c["name"])[:MAX_PROBE]
        for s in dict.fromkeys(cands):
            jobs.append((c, s, tmpl.format(s)))
    log(f"probe {len(jobs)}")

    with ThreadPoolExecutor(WORKERS) as ex:
        res = list(ex.map(lambda j: (j[0], j[1], j[2],
                                     alive(build(host, j[2], tok))), jobs))
    won = {}
    for c, s, path, ok in res:
        if ok and c["id"] not in won:
            won[c["id"]] = (c, s, path)
    for c, s, path in won.values():
        slug_map[c["id"]] = s
        entries.append({"name": c["name"], "group": "Premium", "logo": c["logo"],
                        "url": build(host, path, tok), "cid": c["id"]})
    log(f"premium: {len(won)}")

    if not entries:
        return 2
    entries.sort(key=lambda e: (e["group"] != "Free", e["name"].lower()))
    json.dump({"entries": entries}, open(STATE, "w", encoding="utf-8"),
              indent=2, ensure_ascii=False)
    json.dump(slug_map, open(SLUGS, "w", encoding="utf-8"), indent=2)
    write_m3u(entries)
    set_meta(last_full_ts=int(time.time()))
    return 0

# ---------------- MODE: refresh ----------------
def mint(entries):
    pool = [e["cid"] for e in entries if e.get("cid") and e["group"] == "Free"]
    random.shuffle(pool)
    for cid in pool[:15]:
        h, _, t = split_url(playback(cid))
        if h and t:
            return h, t
    return None, None

def run_refresh():
    arm(BUDGET)
    try:
        entries = json.load(open(STATE, encoding="utf-8"))["entries"]
    except Exception:
        return 2
    if not entries:
        return 2

    nh, nt = mint(entries)
    if not nt:
        log("token নেই -> full")
        return 2

    def rw(swap):
        out = []
        for e in entries:
            h, path, _ = split_url(e["url"])
            out.append({**e, "url": build(nh if swap else h, path, nt)})
        return out

    sample = random.sample(entries, min(5, len(entries)))
    for swap in (False, True):
        cand = rw(swap)
        m = {e["name"]: e["url"] for e in cand}
        ok = sum(1 for e in sample if alive(m[e["name"]]))
        if ok >= max(2, len(sample) - 1):
            json.dump({"entries": cand}, open(STATE, "w", encoding="utf-8"),
                      indent=2, ensure_ascii=False)
            write_m3u(cand)
            set_meta(last_refresh_ts=int(time.time()))
            log(f"rotated swap={swap} {ok}/{len(sample)}")
            return 0
    log("token dead -> full")
    return 2

# ---------------- output ----------------
def write_m3u(entries):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    L = ["#EXTM3U", "#PLAYLIST:ZoFFee", "#AUTHOR:ironhook", f"#LAST-UPDATED:{now}"]
    for e in entries:
        L.append(f'#EXTINF:-1 tvg-id="{e["name"]}" tvg-name="{e["name"]}" '
                 f'tvg-logo="{e["logo"]}" group-title="{e["group"]}",{e["name"]}')
        L.append(f'#EXTVLCOPT:http-user-agent={UA}')
        L.append(e["url"])
    open(M3U, "w", encoding="utf-8").write("\n".join(L) + "\n")
    log(f"wrote {len(entries)} @ {now}")

def set_meta(**kw):
    try:
        m = json.load(open(META, encoding="utf-8"))
    except Exception:
        m = {}
    m.update(kw)
    json.dump(m, open(META, "w", encoding="utf-8"), indent=2)

def decide():
    if MODE != "auto":
        return MODE
    if not os.path.exists(STATE):
        return "full"
    try:
        age = time.time() - json.load(open(META)).get("last_full_ts", 0)
    except Exception:
        return "full"
    return "full" if age > 20 * 86400 else "refresh"

def main():
    mode = decide()
    log(f"MODE={mode}")
    if mode == "refresh" and run_refresh() == 0:
        sys.exit(0)
    if mode == "refresh":
        log("refresh ব্যর্থ -> full")
    sys.exit(run_full())

if __name__ == "__main__":
    main()
