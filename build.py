#!/usr/bin/env python3
"""Builds the Slovenian news comparison site.

Fetches RSS feeds from Slovenian outlets across the political spectrum,
keeps politics / economy / world news, groups articles that report the same
event, and writes a single static page: site/index.html (data embedded).

Standard library only. Run:  python3 build.py
"""
import email.utils
import html
import json
import math
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "site" / "index.html"
TEMPLATE = ROOT / "template.html"
MAX_AGE_HOURS = 72
UA = "Mozilla/5.0 (compatible; SloNovice/1.0; +https://github.com/)"

# Bias: L = levo, C = sredina, R = desno. Editorial estimate, change freely.
SOURCES = [
    {"id": "mladina", "name": "Mladina", "bias": "L", "home": "https://www.mladina.si",
     "feeds": ["https://www.mladina.si/media/rss/rss-fb-mladina.xml"]},
    {"id": "n1", "name": "N1 Slovenija", "bias": "L", "home": "https://n1info.si",
     "feeds": ["https://n1info.si/feed/", "https://n1info.si/novice/slovenija/feed/"]},
    {"id": "dnevnik", "name": "Dnevnik", "bias": "L", "home": "https://www.dnevnik.si",
     "feeds": ["https://www.dnevnik.si/rss.xml"],
     "fallback": "dnevnik.si"},
    {"id": "necenzurirano", "name": "Necenzurirano", "bias": "L", "home": "https://necenzurirano.si",
     "feeds": ["https://necenzurirano.si/rss"], "fallback": "necenzurirano.si"},
    {"id": "rtv", "name": "RTV SLO", "bias": "C", "home": "https://www.rtvslo.si",
     "feeds": ["https://img.rtvslo.si/feeds/01.xml", "https://img.rtvslo.si/feeds/02.xml",
               "https://img.rtvslo.si/feeds/04.xml"]},
    {"id": "delo", "name": "Delo", "bias": "C", "home": "https://www.delo.si",
     "feeds": ["https://www.delo.si/rss"]},
    {"id": "siol", "name": "Siol", "bias": "C", "home": "https://siol.net",
     "feeds": ["https://siol.net/feeds/section/novice", "https://siol.net/feeds/latest"]},
    {"id": "24ur", "name": "24ur", "bias": "C", "home": "https://www.24ur.com",
     "feeds": ["https://www.24ur.com/rss"]},
    {"id": "vecer", "name": "Večer", "bias": "C", "home": "https://vecer.com",
     "feeds": ["https://vecer.com/rss"]},
    {"id": "sta", "name": "STA", "bias": "C", "home": "https://www.sta.si",
     "feeds": ["https://www.sta.si/rss-0"], "fallback": "sta.si"},
    {"id": "nova24", "name": "Nova24TV", "bias": "R", "home": "https://nova24tv.si",
     "feeds": ["https://nova24tv.si/feed/"]},
    {"id": "demokracija", "name": "Demokracija", "bias": "R", "home": "https://demokracija.si",
     "feeds": ["https://demokracija.si/feed/", "https://demokracija.si/feed/?paged=2"]},
    {"id": "reporter", "name": "Reporter", "bias": "R", "home": "https://reporter.si",
     "feeds": ["https://reporter.si/rss"], "fallback": "reporter.si"},
    {"id": "domovina", "name": "Domovina", "bias": "R", "home": "https://www.domovina.je",
     "feeds": ["https://www.domovina.je/feed/"], "fallback": "domovina.je"},
]

# ---------------------------------------------------------------- topics
EXCLUDE = re.compile(
    r"/(sport|sportal|kultura|zabava|trendi|lifestyle|magazin|avto|zdravje|okusno|"
    r"svet-zabave|vreme|horoskop|tehnologija|scena|film|glasba|kronika|kri)\b|"
    r"\b(šport|nogomet|rokomet|košark|smuč|tenis|kolesar|olimpij|liga prvakov|"
    r"horoskop|recept|film|koncert|glasb|igralec|igralka|pevk|pevec|kultura|"
    r"zvezdnik|tekma|reprezentanc)", re.I)

WORLD_PATH = re.compile(r"/svet/|/tujina/|evropa-in-svet|^svet$|^tujina$|novice/svet", re.I)
ECON = re.compile(
    r"\b(gospodar|posel|poslov|financ|inflacij|davk|davč|proračun|bdp|bank|borz|podjetj|"
    r"plač|pokojnin|zaposlen|brezposeln|sindikat|energet|elektrik|cen[aeio]?\b|pocen|podraž|"
    r"investicij|nepremičnin|izvoz|delnic|ekonom|minimaln|gorivo|bencin|dizel|subvencij|"
    r"omrežnin|trošar|carin|tarif|dobiček|izgub|prihodk|razvojn)", re.I)
POLI = re.compile(
    r"\b(politi|vlad|minist|parlament|poslan|strank|sds|nsi|levica|svoboda|golob|janša|"
    r"referend|volit|volišč|predsedni|zakon|koalicij|opozicij|državn|državni zbor|sova|"
    r"ustavn|interpelacij|dvk|glasovan|kandidat|župan|diplomac|veleposla|sankcij|nato|"
    r"premier|kancler|evropsk[a-z]* komisij|evropsk[a-z]* parlament)", re.I)


def topic_of(text, link, cats):
    blob = text + " " + " ".join(cats)
    if WORLD_PATH.search(link) or any(WORLD_PATH.search(c.lower()) for c in cats):
        return "Svet" if (ECON.search(blob) or POLI.search(blob)) else None
    e, p = len(ECON.findall(blob)), len(POLI.findall(blob))
    if not e and not p:
        return None
    return "Gospodarstvo" if e > p else "Politika"


# ---------------------------------------------------------------- fetching
def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, */*"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code not in (406, 415):
            raise
    # Some servers reject the specific Accept list; retry with a plain one.
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read()


TAG_RX = re.compile(r"<[^>]+>")
IMG_RX = re.compile(r"<img[^>]+src=[\"']([^\"']+)", re.I)


def clean(s):
    s = html.unescape(TAG_RX.sub(" ", s or ""))
    s = re.sub(r"The post .* appeared first on .*$", "", s, flags=re.S)
    return re.sub(r"\s+", " ", s).strip()


def parse_date(s):
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(raw, src):
    root = ET.fromstring(raw)
    out = []
    for it in root.iter():
        if local(it.tag) not in ("item", "entry"):
            continue
        f = {}
        cats, img = [], None
        for ch in it:
            t = local(ch.tag)
            if t == "link":
                f.setdefault("link", (ch.text or "").strip() or ch.get("href", ""))
            elif t == "category":
                cats.append(ch.text or ch.get("term") or "")
            elif t in ("content", "thumbnail") and ch.get("url"):
                img = img or ch.get("url")
            elif t == "enclosure" and (ch.get("type") or "").startswith("image"):
                img = img or ch.get("url")
            elif t == "encoded":
                f.setdefault("encoded", ch.text or "")
            else:
                f.setdefault(t, ch.text or "")
        desc_raw = f.get("description") or f.get("summary") or f.get("encoded") or ""
        if not img:
            m = IMG_RX.search(desc_raw) or IMG_RX.search(f.get("encoded", ""))
            img = m.group(1) if m else None
        title = clean(f.get("title"))
        link = f.get("link", "")
        if not title or not link:
            continue
        out.append({
            "source": src["id"], "title": title, "link": link,
            "desc": clean(desc_raw)[:400], "img": img,
            "date": parse_date(f.get("pubDate") or f.get("published") or f.get("updated") or f.get("date")),
            "cats": [c.strip() for c in cats if c],
        })
    return out


def google_news_url(domain):
    q = urllib.parse.urlencode({"q": f"site:{domain} when:3d", "hl": "sl", "gl": "SI", "ceid": "SI:sl"})
    return "https://news.google.com/rss/search?" + q


def fetch_source(src):
    """Read the outlet's own feeds. If none work and the outlet has a fallback
    domain, use Google News' public RSS search for that domain instead
    (headlines and links only, no summaries or photos)."""
    items, errors = [], []
    for url in src["feeds"]:
        try:
            items += parse_feed(fetch(url), src)
        except Exception as e:
            errors.append(f"{url}: {e}")
    src["via"] = "rss"
    if not items and src.get("fallback"):
        try:
            gn = parse_feed(fetch(google_news_url(src["fallback"])), src)
            for a in gn:
                a["title"] = re.sub(r"\s+[-–|]\s+[^-–|]{2,40}$", "", a["title"]).strip()
                a["desc"] = ""
                a["img"] = None
            items = gn
            src["via"] = "google"
        except Exception as e:
            errors.append(f"google news: {e}")
    return src, items, errors


OG_RX = re.compile(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]*>', re.I)


def og_image(url):
    """Look up the article's share image (og:image) when the feed has none."""
    if "news.google.com" in url:
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            head = r.read(200_000).decode("utf-8", "ignore")
        m = OG_RX.search(head)
        if m:
            c = re.search(r'content=["\']([^"\']+)', m.group(0))
            if c and c.group(1).startswith("http"):
                return html.unescape(c.group(1))
    except Exception:
        pass
    return None


# ---------------------------------------------------------------- coverage summary
WORD_RX = re.compile(r"[a-zA-ZčšžćđČŠŽĆĐ]{4,}")


def side_words(articles, bias_of):
    """For each side, the words it uses that the other sides use less.
    Words are grouped by a crude stem so inflected forms count together;
    the most common spelling is shown."""
    per = {"L": {}, "C": {}, "R": {}}
    forms = {}
    in_title = set()
    for a in articles:
        side = bias_of[a["source"]]
        seen = set()
        title_stems = {norm(w.lower())[:6] for w in WORD_RX.findall(a["title"])}
        for w in WORD_RX.findall(a["title"] + " " + a["desc"]):
            lw = w.lower()
            if lw in STOP or lw in EXTRA_STOP:
                continue
            st = norm(lw)[:6]
            if st in seen:
                continue
            seen.add(st)
            per[side][st] = per[side].get(st, 0) + 1
            if st in title_stems:
                in_title.add(st)
            forms.setdefault(st, {})
            forms[st][lw] = forms[st].get(lw, 0) + 1
    n = {k: max(1, sum(1 for a in articles if bias_of[a["source"]] == k)) for k in per}
    out = {}
    for k in per:
        if not per[k]:
            continue
        scored = []
        for st, c in per[k].items():
            mine = c / n[k]
            others = max((per[o].get(st, 0) / n[o]) for o in per if o != k and per[o]) if any(per[o] for o in per if o != k) else 0
            score = mine - others
            if score > 0.25:
                scored.append((score + (0.5 if st in in_title else 0) + len(st) / 50, c, st))
        scored.sort(reverse=True)
        out[k] = [max(forms[st], key=forms[st].get) for _, _, st in scored[:5]]
    common = set(per["L"]) & set(per["C"]) & set(per["R"]) if all(per.values()) else set()
    if not common:
        nonempty = [set(v) for v in per.values() if v]
        common = set.intersection(*nonempty) if len(nonempty) > 1 else set()
    common_words = sorted(common, key=lambda st: -sum(per[k].get(st, 0) for k in per))[:5]
    return out, [max(forms[st], key=forms[st].get) for st in common_words]


# ---------------------------------------------------------------- grouping
STOP = set("""in ali pa da je so se na za v z s k h o po pri od do iz ob pred med nad pod
brez kot ki ko če ter tudi še že ne bo bi bil bila bilo bili bodo smo ste sem si ga jo jih
mu ji jim to ta te ti tega temu tem tej teh tisti kaj kdo kje kako zakaj kateri katera
katero ima imajo imel lahko več manj zelo samo vse vsi vseh ker saj kar pa a ampak
leta leto let dan dni danes včeraj jutri ura ur novi nova novo nov prvi prva video foto
slovenija slovenije sloveniji slovenski slovenska slovensko mladina""".split())
EXTRA_STOP = set("""bodo bila bilo bili bomo boste niso nismo nima nimajo tudi zato zaradi
glede pravi pravijo dejal dejala dejali poročali poroča poročajo letos lani danes sicer
okoli skoraj prav tako sedaj zdaj nato potem kjer tisto takšen takšna takšne svoje svoj
svojo svojega njegov njegova njihov njihova njene vendar ampak čeprav medtem
post piše pišejo vaše naša naše vaša povedal povedala kakor njih enega ena eno spet znova
zopet nazadnje teden tednu dneva prej pozneje kasneje več vsaj nekaj nekateri drugi druga
drugo novih nove novega tega teden lahko morajo mora bodo bilo prvič drugič zelo dobro""".split())


def norm(s):
    s = unicodedata.normalize("NFKD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def stems(text):
    out = set()
    for w in re.findall(r"[a-zA-ZčšžćđČŠŽĆĐ0-9]+", text):
        lw = w.lower()
        if lw in STOP or len(lw) < 3:
            continue
        n = norm(lw)
        out.add(n[:6] if len(n) > 6 else n)
    return out


def group(articles):
    df = {}
    for a in articles:
        a["_t"] = stems(a["title"])
        a["_d"] = stems(" ".join(a["desc"].split()[:35])) | a["_t"]
        for s in a["_d"]:
            df[s] = df.get(s, 0) + 1
    n = len(articles) or 1
    idf = {s: math.log(n / c) for s, c in df.items()}

    def sim(a, b):
        shared_t = a["_t"] & b["_t"]
        shared = a["_d"] & b["_d"]
        if len(shared) < 3 or not shared_t:
            return 0
        w = sum(idf[s] for s in shared)
        wa = sum(idf[s] for s in a["_d"])
        wb = sum(idf[s] for s in b["_d"])
        return w / max(1e-9, min(wa, wb) ** 0.5 * max(wa, wb) ** 0.5)

    # union-find over strong pairs from different sources, close in time
    parent = list(range(len(articles)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(articles)):
        for j in range(i + 1, len(articles)):
            a, b = articles[i], articles[j]
            if a["source"] == b["source"]:
                continue
            if a["date"] and b["date"] and abs((a["date"] - b["date"]).total_seconds()) > 48 * 3600:
                continue
            if sim(a, b) >= 0.28:
                parent[find(i)] = find(j)

    clusters = {}
    for i, a in enumerate(articles):
        clusters.setdefault(find(i), []).append(a)
    return list(clusters.values())


# ---------------------------------------------------------------- main
def main():
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=MAX_AGE_HOURS)
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(fetch_source, SOURCES))

    status, articles, seen = [], [], set()
    for src, items, errors in results:
        kept = 0
        for a in items:
            if a["link"] in seen:
                continue
            seen.add(a["link"])
            if a["date"] and a["date"] < cutoff:
                continue
            text = a["title"] + " " + a["desc"]
            if EXCLUDE.search(a["link"]) or EXCLUDE.search(a["title"]) or \
                    EXCLUDE.search(" ".join(a["cats"])):
                continue
            t = topic_of(text, a["link"], a["cats"])
            if not t:
                continue
            a["topic"] = t
            articles.append(a)
            kept += 1
        status.append({"id": src["id"], "name": src["name"], "bias": src["bias"],
                       "home": src["home"], "ok": bool(items), "count": kept, "via": src.get("via", "rss")})
        print(f"{src['name']:15} fetched {len(items):3}  kept {kept:3}  {'; '.join(errors)[:120]}", file=sys.stderr)

    bias_of = {s["id"]: s["bias"] for s in SOURCES}
    stories = []
    for c in group(articles):
        c.sort(key=lambda a: a["date"] or now, reverse=True)
        srcs = {a["source"] for a in c}
        counts = {"L": 0, "C": 0, "R": 0}
        for s in srcs:
            counts[bias_of[s]] += 1
        topics = {}
        for a in c:
            topics[a["topic"]] = topics.get(a["topic"], 0) + 1
        # headline: prefer a center source, then the earliest
        lead = next((a for a in c if bias_of[a["source"]] == "C"), c[-1])
        img = next((a["img"] for a in c if a["img"]), None)
        words, common = side_words(c, bias_of) if len(srcs) > 1 else ({}, [])
        first = min((a for a in c if a["date"]), key=lambda a: a["date"], default=None)
        latest = max((a["date"] for a in c if a["date"]), default=None)
        stories.append({
            "title": lead["title"], "summary": lead["desc"][:260], "img": img,
            "topic": max(topics, key=topics.get), "counts": counts, "nsources": len(srcs),
            "updated": latest.isoformat() if latest else None,
            "words": words, "common": common,
            "first": {"source": first["source"], "date": first["date"].isoformat()} if first and len(srcs) > 1 else None,
            "articles": [{"source": a["source"], "title": a["title"], "link": a["link"],
                          "desc": a["desc"][:220],
                          "date": a["date"].isoformat() if a["date"] else None} for a in c],
        })
    stories.sort(key=lambda s: (s["nsources"], s["updated"] or ""), reverse=True)

    # photos for the top stories: feed image first, else the article's share image
    need = [s for s in stories if s["nsources"] > 1 and not s["img"]][:30]
    def find_img(s):
        for a in s["articles"][:4]:
            u = og_image(a["link"])
            if u:
                return u
        return None
    with ThreadPoolExecutor(8) as ex:
        for s, u in zip(need, ex.map(find_img, need)):
            s["img"] = u
    print(f"photos: {sum(1 for s in stories if s['nsources'] > 1 and s['img'])}/{sum(1 for s in stories if s['nsources'] > 1)} top stories", file=sys.stderr)

    data = {"generated": now.isoformat(), "sources": status, "stories": stories}
    page = TEMPLATE.read_text(encoding="utf-8").replace(
        "/*__DATA__*/null", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    # artifact.html: body-only version (for claude.ai Artifact publishing)
    (OUT.parent / "artifact.html").write_text(page, encoding="utf-8")
    # index.html: complete document (for GitHub Pages or any static host)
    OUT.write_text('<!doctype html>\n<html lang="sl">\n<head>\n<meta charset="utf-8">\n'
                   '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
                   + page
                   + "\n</html>\n", encoding="utf-8")
    multi = sum(1 for s in stories if s["nsources"] > 1)
    print(f"{len(articles)} articles -> {len(stories)} stories ({multi} covered by 2+ outlets) -> {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
