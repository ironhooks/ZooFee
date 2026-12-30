#!/usr/bin/env python3
"""
ZooFee — Toffee Live -> ZooFee.m3u

দুই মোড:
  FULL        — পূর্ণ ডিসকভারি + স্লাগ ম্যাপিং (প্রথমবার, প্রতি ৩০ দিনে, বা FORCE_FULL=true)
  INCREMENTAL — শুধু টোকেন রিফ্রেশ + URL রিবিল্ড + লাইভনেস চেক

আউটপুট: ZooFee.m3u একটাই। state.json শুধু বুককিপিং।
"""

import os, re, json, time, socket, sys
from concurrent.futures import ThreadPoolExecutor
import requests
from requests.adapters import HTTPAdapter
from playwright.sync_api import sync_playwright

# ---------------- Geo-DNS ----------------
ECS = os.getenv("BD_ECS", "103.4.145.0/24")
_res_cache = {}

def _doh_resolve(host):
    if host in _res_cache:
        return _res_cache[host]
    ips = []
    try:
        r = requests.get("https://dns.google/resolve", timeout=10,
                         params={"name": host, "type": "A", "edns_client_subnet": ECS})
        ips = [a["data"] for a in r.json().get("Answer", []) if a.get("type") == 1]
    except Exception:
        pass
    _res_cache[host] = ips
    return ips

_orig_gai = socket.getaddrinfo

def _gai(host, port, family=0, type=0, proto=0, flags=0):
    try:
        return _orig_gai(host, port, family, type, proto, flags)
    except socket.gaierror:
        ips = _doh_resolve(host)
        if not ips:
            raise
        return [(family or socket.AF_INET, type or socket.SOCK_STREAM,
                 proto or 6, "", (ip, port)) for ip in ips]

socket.getaddrinfo = _gai

# ---------------- Config ----------------
BASE_SITE = "https://toffeelive.com"
LIVE_URL  = f"{BASE_SITE}/en/live"
API_BASE  = "https://entitlement-prod.services.toffeelive.com/toffee/BD/DK/web/playback"

DEVICE_TOKEN = os.getenv("DEVICE_TOKEN")
STATE_FILE = "state.json"
M3U_FILE   = "ZooFee.m3u"

FULL_EVERY_DAYS = 30
TOKEN_MAX_AGE   = 20 * 60
DEAD_AFTER      = 3
DEADLINE        = 0.0

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

API_HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "User-Agent": UA,
    "Origin": BASE_SITE,
    "Referer": BASE_SITE + "/",
}
if DEVICE_TOKEN:
    API_HEADERS["Authorization"] = f"Bearer {DEVICE_TOKEN}"

SESSION = requests.Session()
SESSION.mount("https://", HTTPAdapter(pool_connections=32, pool_maxsize=32))

ALIASES = {
    "sony ten sports 1 hd": ["sony_sports_1_hd", "sony_ten_1_hd"],
    "sony ten sports 2 hd": ["sony_sports_2_hd", "sony_ten_2_hd"],
    "sony ten sports 5 hd": ["sony_sports_5_hd", "sony_ten_5_hd"],
    "cartoon network hd +": ["cartoon_network_hd_plus", "cartoon_network_hd"],
    "investigation discovery hd": ["discovary_investigation_hd", "investigation_discovery_hd"],
    "sony entertainment television hd": ["sonyentertainmnt_hd", "sony_entertainment_hd"],
    "sony entertainment television": ["sony_entertainment", "sonyentertainmnt"],
    "sony aath": ["sonyaath", "sony_aath"],
    "sony yay": ["sonyyay", "sony_yay"],
    "sony bbc earth hd": ["sonybbc_earth_hd", "sony_bbc_earth_hd"],
    "&tv hd": ["and_tv_hd", "andtv_hd"],
    "& pictures hd": ["andpicture_hd", "and_pictures_hd"],
}

def left():
    return DEADLINE - time.time()

# ---------------- State ----------------
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)

def slug_from_url(url):
    m = re.search(r"/cdn/live/([^/]+)/", url or "")
    return m.group(1) if m else None

def host_from_url(url):
    m = re.search(r"(https?://[^/]+)/cdn/live/", url or "")
    return m.group(1) if m else None

def token_from_url(url):
    m = re.search(r"[?&]edge-cache-token=([^&]+)", url or "")
    return m.group(1) if m else None

# ---------------- API ----------------
def find_stream(obj, out=None):
    out = [] if out is None else out
    if isinstance(obj, dict):
        for v in obj.values():
            find_stream(v, out)
    elif isinstance(obj, list):
        for v in obj:
            find_stream(v, out)
    elif isinstance(obj, str) and ".m3u8" in obj:
        out.append(obj)
    return out

def pick_stream(data):
    urls = find_stream(data)
    for u in urls:
        if "/cdn/live/" in u:
            return u
    return urls[0] if urls else ""

def call_api(cid):
    for attempt in range(3):
        try:
            r = SESSION.post(f"{API_BASE}/{cid}", headers=API_HEADERS, json={}, timeout=20)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(int(r.headers.get("Retry-After", 2 ** attempt)))
                continue
            if r.status_code == 401:
                raise SystemExit("401: DEVICE_TOKEN expired/invalid")
            data = r.json() if "json" in r.headers.get("content-type", "") else None
            return pick_stream(data)
        except SystemExit:
            raise
        except Exception:
            time.sleep(2 ** attempt)
    return ""

def is_alive(url):
    for attempt in range(2):
        try:
            r = SESSION.get(url, headers={"User-Agent": UA, "Range": "bytes=0-2047"},
                            timeout=10)
            body = r.text.lstrip()
            return (r.status_code in (200, 206)
                    and body.startswith("#EXTM3U")
                    and "#EXTINF" in body)
        except Exception:
            time.sleep(1 + attempt)
    return False

# ---------------- Discovery (শুধু FULL) ----------------
def discover_channels():
    ids = {}
    hosts = ["toffeelive.com", "entitlement-prod.services.toffeelive.com"]
    rules = ["EXCLUDE localhost"] + [
        f"MAP {h} {_doh_resolve(h)[0]}" for h in hosts if _doh_resolve(h)
    ]

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--host-resolver-rules=" + ",".join(rules)],
        )
        page = browser.new_page(user_agent=UA)
        try:
            def collect():
                for it in page.eval_on_selector_all('a[href*="/watch/"]', """
                    els => els.map(el => {
                        const img = el.querySelector('img');
                        let name = el.getAttribute('title')
                            || (img && img.getAttribute('alt')) || '';
                        if (!name) {
                            const t = el.querySelector(
                                'h1,h2,h3,h4,h5,span,p,[class*="title"],[class*="name"]');
                            if (t) name = (t.textContent || '').trim();
                        }
                        const logo = img
                            ? (img.getAttribute('src') || img.getAttribute('data-src') || '')
                            : '';
                        return { href: el.href, name, logo };
                    })
                """):
                    m = re.search(r"/watch/([^/?#]+)", it.get("href", ""))
                    if not m:
                        continue
                    cid = m.group(1).rstrip("/")
                    nm = (it.get("name") or "").strip()
                    if cid not in ids:
                        ids[cid] = {"id": cid, "name": nm or cid, "logo": it.get("logo", "")}
                    elif ids[cid]["name"] == cid and nm:
                        ids[cid]["name"] = nm

            def quick_scroll(n=3):
                for _ in range(n):
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    time.sleep(0.35)

            def load_all():
                quick_scroll(8)
                for txt in ["See all", "See All", "More", "Load more", "Show more"]:
                    for el in page.query_selector_all(f'text="{txt}"'):
                        try:
                            el.click(timeout=700)
                            time.sleep(0.4)
                        except Exception:
                            pass
                quick_scroll(3)

            page.goto(LIVE_URL, wait_until="domcontentloaded", timeout=60000)
            load_all()
            collect()
            print(f"[+] live page: {len(ids)}")

            for sm in (f"{BASE_SITE}/sitemap.xml", f"{BASE_SITE}/sitemap-0.xml"):
                try:
                    r = SESSION.get(sm, timeout=15)
                    for m in re.finditer(r"/watch/([A-Za-z0-9_\-]+)", r.text):
                        cid = m.group(1)
                        ids.setdefault(cid, {"id": cid, "name": cid, "logo": ""})
                except Exception:
                    pass
            print(f"[+] after sitemap: {len(ids)}")

            seen, queue = set(), list(ids)
            while queue and len(seen) < 300 and left() > 120:
                cid = queue.pop(0)
                if cid in seen:
                    continue
                seen.add(cid)
                try:
                    page.goto(f"{BASE_SITE}/en/watch/{cid}",
                              wait_until="domcontentloaded", timeout=40000)
                    time.sleep(0.6)
                    try:
                        t = (page.title() or "").split("|")[0].split("-")[0].strip()
                        if t and ids.get(cid, {}).get("name") == cid:
                            ids[cid]["name"] = t
                        og = page.get_attribute('meta[property="og:image"]', "content")
                        if og and not ids.get(cid, {}).get("logo"):
                            ids[cid]["logo"] = og
                    except Exception:
                        pass
                    quick_scroll(2)
                    collect()
                    for n in list(ids):
                        if n not in seen and n not in queue:
                            queue.append(n)
                except Exception:
                    pass
            print(f"[+] BFS done, visited {len(seen)}")
        finally:
            browser.close()

    return sorted(ids.values(), key=lambda c: c["name"].lower())

def slug_variants(name):
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    variants = [base, base[:-3] if base.endswith(("_hd", "_sd")) else base + "_hd"]
    variants += [
        base.replace("sony_ten_", "sony_"),
        base.replace("sony_", "sony_ten_"),
        base.replace("television", "tv"),
        base.replace("_plus", "").replace("plus", ""),
        base.replace("ten_sports", "sports"),
    ]
    variants += ALIASES.get(name.lower().strip(), [])
    return list(dict.fromkeys(v.strip("_") for v in variants if v and v.strip("_")))

# ---------------- Token ----------------
def control_url(state):
    host, token = state.get("host"), state.get("token")
    slug = state.get("control_slug") or "bangla_tv"
    if not (host and token):
        return ""
    return f"{host}/cdn/live/{slug}/playlist.m3u8?edge-cache-token={token}"

def refresh_token(state):
    if state.get("token") and time.time() - state.get("token_at", 0) < TOKEN_MAX_AGE:
        if is_alive(control_url(state)):
            print("[=] cached token still valid")
            return state["token"], state["host"]

    ctl = state.get("control_slug") or "bangla_tv"
    order = sorted(state.get("channels", []), key=lambda c: c.get("slug") != ctl)
    for ch in order:
        if ch.get("group") != "Free":
            continue
        url = call_api(ch["id"])
        host, token = host_from_url(url), token_from_url(url)
        if host and token:
            state.update(host=host, token=token, token_at=time.time(),
                         control_slug=ch["slug"])
            save_state(state)
            print(f"[+] token refreshed via {ch['slug']}")
            return token, host
    return None, None

# ---------------- M3U ----------------
def write_m3u(entries):
    if not entries:
        raise SystemExit("কোনো চ্যানেল নেই — পুরনো ZooFee.m3u অপরিবর্তিত রাখা হলো")
    lines = ["#EXTM3U"]
    for e in entries:
        name = e["name"].replace('"', "'")
        lines.append(
            f'#EXTINF:-1 tvg-id="{e["id"]}" tvg-name="{name}" '
            f'tvg-logo="{e["logo"]}" group-title="{e["group"]}",{name}'
        )
        lines.append(e["url"])
    with open(M3U_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"[+] wrote {len(entries)} channels -> {M3U_FILE}")

# ---------------- Rebuild + verify ----------------
def rebuild(state, token, host):
    kept, entries = [], []

    def check(ch):
        url = f"{host}/cdn/live/{ch['slug']}/playlist.m3u8?edge-cache-token={token}"
        if is_alive(url):
            return ch, url
        for s in slug_variants(ch["name"]):
            if s == ch["slug"]:
                continue
            alt = f"{host}/cdn/live/{s}/playlist.m3u8?edge-cache-token={token}"
            if is_alive(alt):
                ch["slug"] = s
                return ch, alt
        return ch, None

    with ThreadPoolExecutor(16) as pool:
        for ch, url in pool.map(check, state["channels"]):
            if url:
                ch["dead"] = 0
                kept.append(ch)
                entries.append({"id": ch["id"], "name": ch["name"],
                                "group": ch["group"], "logo": ch["logo"], "url": url})
            else:
                ch["dead"] = ch.get("dead", 0) + 1
                if ch["dead"] < DEAD_AFTER:
                    kept.append(ch)
                print(f"  [-] dead {ch['name'][:26]} ({ch['dead']})")

    total = len(state["channels"])
    if total and len(entries) / total < 0.2:
        state["force_full"] = True
        print("[!] ফেইল রেট বেশি — পরের রান ফুল হবে")

    write_m3u(entries)
    return kept

# ---------------- Modes ----------------
def full_run(state):
    chans = discover_channels()
    host = token = None
    staged = []

    for c in chans:
        if left() < 180:
            break
        url = call_api(c["id"])
        slug = slug_from_url(url)
        if slug:
            host = host or host_from_url(url)
            token = token or token_from_url(url)
        staged.append({"id": c["id"], "name": c["name"], "logo": c["logo"],
                       "slug": slug, "group": "Free" if slug else "Premium", "dead": 0})

    if host and token:
        state.update(host=host, token=token, token_at=time.time())
        targets = [c for c in staged if not c["slug"]]

        def try_slug(ch):
            for s in slug_variants(ch["name"]):
                u = f"{host}/cdn/live/{s}/playlist.m3u8?edge-cache-token={token}"
                if is_alive(u):
                    return ch, s
            return ch, None

        with ThreadPoolExecutor(12) as pool:
            for ch, s in pool.map(try_slug, targets):
                if s:
                    ch["slug"] = s
                    print(f"  [+] PREMIUM {ch['name'][:26]} -> {s}")

    state["channels"] = [c for c in staged if c["slug"]]
    state["last_full_run"] = time.time()
    state.pop("force_full", None)
    save_state(state)
    print(f"[+] full run mapped {len(state['channels'])}")
    return state

def incremental(state):
    known = {c["id"] for c in state["channels"]}
    found = set()
    for sm in (f"{BASE_SITE}/sitemap.xml", f"{BASE_SITE}/sitemap-0.xml"):
        try:
            r = SESSION.get(sm, timeout=15)
            found |= set(re.findall(r"/watch/([A-Za-z0-9_\-]+)", r.text))
        except Exception:
            pass

    for cid in found - known:
        slug = slug_from_url(call_api(cid))
        if not slug:
            continue
        state["channels"].append({
            "id": cid, "name": slug.replace("_", " "), "logo": "",
            "slug": slug, "group": "Free", "dead": 0,
        })
        print(f"[+] new channel {cid} -> {slug}")

    token, host = refresh_token(state)
    if not token:
        print("[!] token refresh failed -> full run")
        return full_run(state)

    state["channels"] = rebuild(state, token, host)
    save_state(state)
    return state

# ---------------- main ----------------
def main():
    global DEADLINE

    if not DEVICE_TOKEN:
        raise SystemExit("DEVICE_TOKEN সেট নেই")

    state = load_state()
    age_days = (time.time() - state.get("last_full_run", 0)) / 86400

    full = (
        not state.get("channels")
        or age_days >= FULL_EVERY_DAYS
        or state.get("force_full")
        or os.getenv("FORCE_FULL") == "true"
    )

    DEADLINE = time.time() + (55 * 60 if full else 4 * 60)
    print(f"[*] mode={'FULL' if full else 'INCREMENTAL'} age={age_days:.1f}d")

    state = full_run(state) if full else incremental(state)
    save_state(state)

if __name__ == "__main__":
    main()
