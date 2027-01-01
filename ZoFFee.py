#!/usr/bin/env python3
"""
ZoFFee - Toffee Live
MODE=discover -> sitemap + live + capped BFS       -> results/channels.json
MODE=probe    -> শার্ডের চ্যানেলে API + premium probe -> results/shard-N.json
MODE=merge    -> শার্ড merge + toffee.m3u + meta
MODE=refresh  -> শুধু edge-cache-token rotate (~৪০ সে)
"""

import os, re, json, time, socket, signal, random, sys, glob
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import requests

MODE = os.getenv("MODE", "refresh").lower()
WORKERS = int(os.getenv("WORKERS", "16"))
SHARD, SHARDS = int(os.getenv("SHARD", "0")), int(os.getenv("SHARDS", "1"))
BFS_MAX = int(os.getenv("BFS_MAX", "80"))
BUDGET = int(os.getenv("BUDGET", "480"))

# ---------------- Geo-DNS fix ----------------
ECS = os.getenv("BD_ECS", "103.4.145.0/24")
_res_cache = {}

def _doh_resolve(host):
    if host in _res_cache:
        return _res_cache[host]
    ips = []
    for rtype in ("A", "AAAA"):
        try:
            r = requests.get("https://dns.google/resolve", timeout=8,
                             params={"name": host, "type": rtype,
                                     "edns_client_subnet": ECS})
            for a in r.json().get("Answer", []):
                if a.get("type") in (1, 28):
                    ips.append(a["data"])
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
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET,
                 socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]
socket.getaddrinfo = _gai
print("[*] Geo-DNS DoH patch active")

# ---------------- Config ----------------
BASE_SITE = "https://toffeelive.com"
LIVE_URL  = f"{BASE_SITE}/en/live"
API_BASE  = "https://entitlement-prod.services.toffeelive.com/toffee/BD/DK/web/playback"
DEVICE_TOKEN = os.getenv("DEVICE_TOKEN")
OUTPUT_DIR, M3U_FILE = "results", "toffee.m3u"
STATE, META = f"{OUTPUT_DIR}/results.json", f"{OUTPUT_DIR}/meta.json"
CHANS = f"{OUTPUT_DIR}/channels.json"
os.makedirs(OUTPUT_DIR, exist_ok=True)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
API_HEADERS = {"Accept": "application/json", "Content-Type": "application/json",
               "User-Agent": UA, "Origin": BASE_SITE, "Referer": BASE_SITE + "/"}
if DEVICE_TOKEN:
    API_HEADERS["Authorization"] = f"Bearer {DEVICE_TOKEN}"

ALIASES = {
    "sony ten sports 1 hd": ["sony_sports_1_hd", "sony_ten_1_hd"],
    "sony ten sports 2 hd": ["sony_sports_2_hd", "sony_ten_2_hd"],
    "sony ten sports 5 hd": ["sony_sports_5_hd", "sony_ten_5_hd"],
    "cartoon network hd +": ["cartoon_network_hd_plus", "cartoon_network_hd"],
    "investigation discovery hd": ["discovary_investigation_hd",
                                   "investigation_discovery_hd"],
    "sony entertainment television hd": ["sonyentertainmnt_hd",
                                         "sony_entertainment_hd"],
    "sony entertainment television": ["sony_entertainment", "sonyentertainmnt"],
    "sony aath": ["sonyaath", "sony_aath"],
    "sony yay": ["sonyyay", "sony_yay"],
    "sony bbc earth hd": ["sonybbc_earth_hd", "sony_bbc_earth_hd"],
    "&tv hd": ["and_tv_hd", "andtv_hd"],
    "& pictures hd": ["andpicture_hd", "and_pictures_hd"],
}

URL_RE = re.compile(
    r"(https?://[^/]+)(/cdn/live/[^?#]+)(?:\?[^\s]*?edge-cache-token=([^\s&]+))?")

def split_url(u):
    m = URL_RE.search(u or "")
    return (m.group(1), m.group(2), m.group(3)) if m else (None, None, None)

def build_url(host, path, token):
    return f"{host}{path}?edge-cache-token={token}"

def name_from_slug(s):
    return re.sub(r"[_\s]+", " ", s).strip().title()

# ---------------- MODE: discover ----------------
def run_discover():
    ids = {}

    # ১) sitemap — সবচেয়ে সস্তা, সবার আগে
    for sm in [f"{BASE_SITE}/sitemap.xml", f"{BASE_SITE}/sitemap-0.xml"]:
        try:
            r = requests.get(sm, timeout=15)
            for m in re.finditer(r"/watch/([A-Za-z0-9_\-]+)", r.text):
                cid = m.group(1).rstrip("/")
                ids.setdefault(cid, {"id": cid, "name": name_from_slug(cid),
                                     "logo": ""})
        except Exception:
            pass
    print(f"[+] sitemap: {len(ids)}")

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, args=["--blink-settings=imagesEnabled=false"])

        def mkpage():
            pg = browser.new_page(user_agent=UA)
            pg.route("**/*", lambda rt: rt.abort()
                     if rt.request.resource_type in
                     {"image", "media", "font", "stylesheet"} else rt.continue_())
            return pg

        def collect(pg):
            try:
                for it in pg.eval_on_selector_all('a[href*="/watch/"]', """
                    els => els.map(el => ({href: el.href,
                        name: el.getAttribute('title')
                              || (el.querySelector('img')?.alt) || ''}))"""):
                    m = re.search(r"/watch/([^/?#]+)", it.get("href", ""))
                    if not m:
                        continue
                    cid = m.group(1).rstrip("/")
                    nm = (it.get("name") or "").strip()
                    if cid not in ids:
                        ids[cid] = {"id": cid,
                                    "name": nm or name_from_slug(cid),
                                    "logo": ""}
            except Exception:
                pass

        # ২) live page — এক পেজ, ৩ স্ক্রল
        pg = mkpage()
        try:
            pg.goto(LIVE_URL, wait_until="domcontentloaded", timeout=40000)
            for _ in range(3):
                pg.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                time.sleep(0.3)
            collect(pg)
        except Exception as e:
            print(f"[!] live: {e}")
        print(f"[+] live page: {len(ids)}")

        # ৩) BFS — ৪ ট্যাব প্যারালাল, ক্যাপড
        seen, queue = set(), list(ids)
        tabs = [mkpage() for _ in range(4)]
        ti = 0
        while queue and len(seen) < BFS_MAX:
            cid = queue.pop(0)
            if cid in seen:
                continue
            seen.add(cid)
            pg = tabs[ti % 4]
            ti += 1
            try:
                pg.goto(f"{BASE_SITE}/en/watch/{cid}",
                        wait_until="domcontentloaded", timeout=20000)
                try:
                    t = (pg.title() or "").split("|")[0].split("-")[0].strip()
                    if t and len(t) < 60:
                        ids.setdefault(cid, {})["name"] = t
                    og = pg.get_attribute('meta[property="og:image"]', "content")
                    if og:
                        ids.setdefault(cid, {})["logo"] = og
                except Exception:
                    pass
                collect(pg)
                for n in list(ids):
                    if n not in seen and n not in queue:
                        queue.append(n)
            except Exception:
                pass
        print(f"[+] BFS visited {len(seen)}")
        browser.close()

    out = sorted((v for v in ids.values() if v.get("id")),
                 key=lambda c: c["name"].lower())
    json.dump(out, open(CHANS, "w", encoding="utf-8"), indent=2,
              ensure_ascii=False)
    print(f"[+] channels: {len(out)}")

# ---------------- API + verify ----------------
def find_stream(obj):
    out = []
    if isinstance(obj, dict):
        for v in obj.values():
            out += find_stream(v)
    elif isinstance(obj, list):
        for v in obj:
            out += find_stream(v)
    elif isinstance(obj, str) and ".m3u8" in obj:
        out.append(obj)
    return out

def call_api(cid, timeout=10):
    try:
        r = requests.post(f"{API_BASE}/{cid}", headers=API_HEADERS, json={},
                          timeout=timeout)
        d = r.json() if r.headers.get("content-type", "").startswith(
            "application/json") else None
        return (find_stream(d) or [""])[0]
    except Exception:
        return ""

def is_alive(url, timeout=6):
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

def slug_variants(name):
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    v = [base]
    v.append(base[:-3] if base.endswith(("_hd", "_sd")) else base + "_hd")
    v += [base.replace("sony_ten_", "sony_"), base.replace("sony_", "sony_ten_"),
          base.replace("television", "tv"),
          base.replace("_plus", "").replace("plus", ""),
          base.replace("ten_sports", "sports")]
    v += ALIASES.get(name.lower().strip(), [])
    v += ALIASES.get(base.replace("_", " "), [])
    return list(dict.fromkeys(x.strip("_") for x in v if x and x.strip("_")))

# ---------------- MODE: probe (shard) ----------------
def _token_from(cids):
    for cid in cids:
        h, _, t = split_url(call_api(cid))
        if h and t:
            return h, t
    return None, None

def run_probe():
    chans = json.load(open(CHANS, encoding="utf-8"))
    mine = [c for i, c in enumerate(chans) if i % SHARDS == SHARD]
    print(f"[*] shard {SHARD}/{SHARDS}: {len(mine)} channels")

    with ThreadPoolExecutor(WORKERS) as ex:
        urls = list(ex.map(lambda c: call_api(c["id"]), mine))

    entries, host, token = [], None, None
    for c, u in zip(mine, urls):
        h, path, t = split_url(u)
        if h and t:
            host = host or h
            token = token or t
            entries.append({"name": c["name"], "group": "Free", "logo": c["logo"],
                            "url": u, "cid": c["id"], "path": path or ""})
    print(f"[+] free: {len(entries)}")

    denied = [c for c, u in zip(mine, urls) if not u]
    if denied and not token:
        host, token = _token_from([x["id"] for x in chans[:25]])
    if denied and token:
        jobs = [(c, s) for c in denied for s in slug_variants(c["name"])[:8]]
        with ThreadPoolExecutor(WORKERS) as ex:
            res = list(ex.map(
                lambda j: (j[0], j[1], f"/cdn/live/{j[1]}/playlist.m3u8",
                           is_alive(build_url(host,
                                              f"/cdn/live/{j[1]}/playlist.m3u8",
                                              token))),
                jobs))
        won = {}
        for c, s, path, ok in res:
            if ok and c["id"] not in won:
                won[c["id"]] = (c, s, path)
        for c, s, path in won.values():
            entries.append({"name": c["name"], "group": "Premium",
                            "logo": c["logo"],
                            "url": build_url(host, path, token),
                            "cid": c["id"], "path": path})
        print(f"[+] premium: {len(won)}")

    json.dump(entries, open(f"{OUTPUT_DIR}/shard-{SHARD}.json", "w",
                            encoding="utf-8"), indent=2, ensure_ascii=False)

# ---------------- output helpers ----------------
def write_m3u(entries):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines = ["#EXTM3U", "#PLAYLIST:ZoFFee", "#AUTHOR:ironhook",
             f"#LAST-UPDATED:{now}"]
    for e in entries:
        lines.append(f'#EXTINF:-1 tvg-id="{e["name"]}" tvg-name="{e["name"]}" '
                     f'tvg-logo="{e["logo"]}" group-title="{e["group"]}",'
                     f'{e["name"]}')
        lines.append(e["url"])
    open(M3U_FILE, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print(f"[+] wrote {len(entries)} -> {M3U_FILE} @ {now}")

def set_meta(**kw):
    try:
        m = json.load(open(META, encoding="utf-8"))
    except Exception:
        m = {}
    m.update(kw)
    json.dump(m, open(META, "w", encoding="utf-8"), indent=2)

# ---------------- MODE: merge ----------------
def run_merge():
    entries, seen = [], set()
    for f in sorted(glob.glob(f"{OUTPUT_DIR}/shard-*.json")):
        try:
            data = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        for e in data:
            if e["name"] in seen:
                continue
            seen.add(e["name"])
            entries.append(e)
    entries.sort(key=lambda e: (e["group"] != "Free", e["name"].lower()))
    json.dump({"entries": entries}, open(STATE, "w", encoding="utf-8"),
              indent=2, ensure_ascii=False)
    write_m3u(entries)
    set_meta(last_full_ts=int(time.time()))
    for f in glob.glob(f"{OUTPUT_DIR}/shard-*.json"):
        os.remove(f)

# ---------------- MODE: refresh ----------------
def _fresh_token(entries):
    pool = [e["cid"] for e in entries if e.get("cid")
            and e.get("group") == "Free"]
    random.shuffle(pool)
    return _token_from(pool[:15])

def run_refresh():
    try:
        entries = json.load(open(STATE, encoding="utf-8"))["entries"]
    except Exception:
        return 2
    if not entries:
        return 2

    new_host, new_tok = _fresh_token(entries)
    if not new_tok:
        print("[!] token নেই -> full দরকার")
        return 2

    def rewrite(swap):
        out = []
        for e in entries:
            h, path, _ = split_url(e["url"])
            out.append({**e,
                        "url": build_url(new_host if swap else h,
                                         path or e.get("path") or "",
                                         new_tok)})
        return out

    sample = random.sample(entries, min(5, len(entries)))
    for swap in (False, True):
        cand = rewrite(swap)
        smap = {e["name"]: e["url"] for e in cand}
        ok = sum(1 for e in sample if is_alive(smap[e["name"]]))
        if ok >= max(2, len(sample) - 1):
            json.dump({"entries": cand}, open(STATE, "w", encoding="utf-8"),
                      indent=2, ensure_ascii=False)
            write_m3u(cand)
            set_meta(last_refresh_ts=int(time.time()))
            print(f"[+] rotated (swap={swap}) sample {ok}/{len(sample)}")
            return 0
    print("[!] token dead -> full দরকার")
    return 2

# ---------------- main ----------------
def _alarm(*_):
    print("[!] budget শেষ")
    os._exit(2)

def main():
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(BUDGET)
    fn = {"discover": run_discover, "probe": run_probe,
          "merge": run_merge, "refresh": run_refresh}.get(MODE)
    if not fn:
        print(f"[!] unknown MODE={MODE}")
        sys.exit(1)
    sys.exit(fn() or 0)

if __name__ == "__main__":
    main()
