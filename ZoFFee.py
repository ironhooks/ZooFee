#!/usr/bin/env python3
"""
Toffee Live -> full channel discovery + premium token bypass + M3U
CDN geo-DNS, তাই DoH + BD EDNS client subnet দিয়ে resolve।
"""

import os, re, json, time, socket
import requests
from playwright.sync_api import sync_playwright

# ---------------- Geo-DNS fix ----------------
ECS = os.getenv("BD_ECS", "103.4.145.0/24")
_res_cache = {}

def _doh_resolve(host):
    if host in _res_cache:
        return _res_cache[host]
    ips = []
    for rtype in ("A", "AAAA"):
        try:
            r = requests.get("https://dns.google/resolve", timeout=10,
                             params={"name": host, "type": rtype, "edns_client_subnet": ECS})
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
    "investigation discovery hd": ["discovary_investigation_hd", "investigation_discovery_hd"],
    "sony entertainment television hd": ["sonyentertainmnt_hd", "sony_entertainment_hd"],
    "sony entertainment television": ["sony_entertainment", "sonyentertainmnt"],
    "sony aath": ["sonyaath", "sony_aath"],
    "sony yay": ["sonyyay", "sony_yay"],
    "sony bbc earth hd": ["sonybbc_earth_hd", "sony_bbc_earth_hd"],
    "&tv hd": ["and_tv_hd", "andtv_hd"],
    "& pictures hd": ["andpicture_hd", "and_pictures_hd"],
}

# ---------------- discovery ----------------
def discover_channels():
    """live page + sitemap + related-rail BFS মিলিয়ে সব channel id।"""
    ids = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(user_agent=UA)

        def collect():
            for it in page.eval_on_selector_all('a[href*="/watch/"]', """
                els => els.map(el => {
                    const img = el.querySelector('img');
                    let name = el.getAttribute('title') || (img && img.getAttribute('alt')) || '';
                    if (!name) {
                        const t = el.querySelector(
                            'h1,h2,h3,h4,h5,span,p,[class*="title"],[class*="name"]');
                        if (t) name = (t.textContent || '').trim();
                    }
                    const logo = img ? (img.getAttribute('src')
                                     || img.getAttribute('data-src') || '') : '';
                    return { href: el.href, name: name, logo: logo };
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

        def load_all():
            for _ in range(10):
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                time.sleep(0.9)
            for txt in ["See all", "See All", "More", "Load more", "Show more", "সব", "আরও"]:
                try:
                    for el in page.query_selector_all(f'text="{txt}"'):
                        try:
                            el.click(timeout=700)
                            time.sleep(0.5)
                        except Exception:
                            pass
                except Exception:
                    pass
            for _ in range(4):
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                time.sleep(0.8)

        # ১) live page
        page.goto(LIVE_URL, wait_until="networkidle", timeout=90000)
        load_all(); collect()
        print(f"[+] live page: {len(ids)}")

        # ২) sitemap
        for sm in [f"{BASE_SITE}/sitemap.xml", f"{BASE_SITE}/sitemap-0.xml"]:
            try:
                r = requests.get(sm, timeout=20)
                for m in re.finditer(r"/watch/([A-Za-z0-9_\-]+)", r.text):
                    cid = m.group(1).rstrip("/")
                    ids.setdefault(cid, {"id": cid, "name": cid, "logo": ""})
            except Exception:
                pass
        print(f"[+] after sitemap: {len(ids)}")

        # ৩) related-rail BFS
        seen, queue = set(), list(ids)
        while queue and len(seen) < 300:
            cid = queue.pop(0)
            if cid in seen:
                continue
            seen.add(cid)
            try:
                page.goto(f"{BASE_SITE}/en/watch/{cid}",
                          wait_until="domcontentloaded", timeout=45000)
                time.sleep(1.0)
                try:
                    t = (page.title() or "").split("|")[0].split("-")[0].strip()
                    if t and ids.get(cid, {}).get("name") == cid:
                        ids[cid]["name"] = t
                    og = page.get_attribute('meta[property="og:image"]', "content")
                    if og and not ids.get(cid, {}).get("logo"):
                        ids[cid]["logo"] = og
                except Exception:
                    pass
                load_all(); collect()
                for n in list(ids):
                    if n not in seen and n not in queue:
                        queue.append(n)
            except Exception:
                pass

        browser.close()
        print(f"[+] BFS done, visited {len(seen)}")

    return sorted(ids.values(), key=lambda c: c["name"].lower())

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

def call_api(cid):
    try:
        r = requests.post(f"{API_BASE}/{cid}", headers=API_HEADERS, json={}, timeout=30)
        d = r.json() if r.headers.get("content-type", "").startswith("application/json") else None
        return (find_stream(d) or [""])[0]
    except Exception:
        return ""

def is_alive(url):
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=15)
        return r.status_code == 200 and r.text.lstrip().startswith("#EXTM3U")
    except Exception:
        return False

def slug_variants(name):
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    v = [base]
    v.append(base[:-3] if base.endswith(("_hd", "_sd")) else base + "_hd")
    v += [base.replace("sony_ten_", "sony_"), base.replace("sony_", "sony_ten_"),
          base.replace("television", "tv"), base.replace("_plus", "").replace("plus", ""),
          base.replace("ten_sports", "sports")]
    v += ALIASES.get(name.lower().strip(), [])
    v += ALIASES.get(base.replace("_", " "), [])
    return list(dict.fromkeys(x.strip("_") for x in v if x and x.strip("_")))


def write_m3u(entries):
    from datetime import datetime, timezone

    playlist_name = "ZoFFee"
    author = "ironhook"
    last_updated = datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )

    lines = [
        "#EXTM3U",
        f"#PLAYLIST:{playlist_name}",
        f"#AUTHOR:{author}",
        f"#LAST-UPDATED:{last_updated}",
    ]

    for e in entries:
        lines.append(
            f'#EXTINF:-1 tvg-id="{e["name"]}" '
            f'tvg-name="{e["name"]}" '
            f'tvg-logo="{e["logo"]}" '
            f'group-title="{e["group"]}",{e["name"]}'
        )
        lines.append(e["url"])

    with open(M3U_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print(f"\n[+] wrote {len(entries)} channels -> {M3U_FILE}")
    print(f"[+] Playlist: {playlist_name}")
    print(f"[+] Author: {author}")
    print(f"[+] Last update: {last_updated}")


# ---------------- main ----------------
def main():
    chans = discover_channels()
    json.dump(chans, open(f"{OUTPUT_DIR}/channels.json", "w", encoding="utf-8"),
              indent=2, ensure_ascii=False)

    host = token = None
    entries = []

    for i, c in enumerate(chans, 1):
        url = call_api(c["id"])
        if url:
            m = re.search(r"(https?://[^/]+)/cdn/live/([^/]+)/", url)
            if m and not host:
                host = m.group(1)
                t = re.search(r"edge-cache-token=(.+)$", url)
                token = t.group(1) if t else None
                print(f"[+] token host -> {host}")
            entries.append({"name": c["name"], "group": "Free", "logo": c["logo"], "url": url})
            print(f"  [{i}/{len(chans)}] OK   {c['name'][:30]}")
        else:
            print(f"  [{i}/{len(chans)}] deny {c['name'][:30]}")
        time.sleep(0.35)

    if host and token:
        ctrl = f"{host}/cdn/live/bangla_tv/playlist.m3u8?edge-cache-token={token}"
        print(f"\n[*] control -> {'OK' if is_alive(ctrl) else 'FAIL'}")
        done = {e["name"] for e in entries}
        for c in [x for x in chans if x["name"] not in done]:
            for s in slug_variants(c["name"]):
                u = f"{host}/cdn/live/{s}/playlist.m3u8?edge-cache-token={token}"
                if is_alive(u):
                    entries.append({"name": c["name"], "group": "Premium",
                                    "logo": c["logo"], "url": u})
                    print(f"  [+] PREMIUM {c['name'][:26]:26s} -> {s}")
                    break
            else:
                print(f"  [-] miss    {c['name'][:26]}")

    json.dump(entries, open(f"{OUTPUT_DIR}/results.json", "w", encoding="utf-8"),
              indent=2, ensure_ascii=False)
    write_m3u(entries)

if __name__ == "__main__":
    main()