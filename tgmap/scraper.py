"""Карта домов из канала: читает t.me/s/<канал>, берёт последние 100 постов с адресом,
геокодирует (Nominatim, с запасными вариантами запроса), считает км от Минска,
пишет docs/points.json. Каждый пост геокодируется один раз, всё кэшируется."""
import json, math, os, re, time
import requests
from bs4 import BeautifulSoup

CHANNEL = os.environ.get("CHANNEL") or "your_channel"
LIMIT = int(os.environ.get("LIMIT") or 100)              # сколько последних постов с адресом держать на карте
MAX_PAGES = int(os.environ.get("MAX_PAGES") or 8)        # ~20 постов на страницу; читаем только свежие страницы
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "")  # необязательно: запасной разбор нестандартных постов
LLM_MODEL = os.environ.get("LLM_MODEL") or "claude-haiku-5-5"
MAX_PHOTOS = int(os.environ.get("MAX_PHOTOS") or 3)      # фото на объявление
PHOTO_DIR = "docs/photos"
MINSK = (53.9006, 27.5590)
UA = {"User-Agent": "tgmap-script/2.0 (personal project)"}

CACHE = "data/geocache_v2.json"
OUT = "docs/points.json"
UNRESOLVED = "data/unresolved.txt"
MISS_TTL = 3 * 24 * 3600     # «не найдено» перепроверяем через 3 суток

# ---------- разбор поста ----------
LOC_RE = re.compile(r"📍\ufe0f?\s*(.+?)(?=\s*(?:\n|✅|🔔|💰|📐|ℹ|$))")
PLACE_RE = re.compile(r"^(?:аг|г\.п|г|д|п|х|к\.п|гп|дер|пос)\.\s*([А-ЯЁ][^\d]*)$")
STREET_RE = re.compile(r"^(ул|пер|пр-т|пр|просп|пл|б-р|мкр|тракт)\.?\s+(.+)$")
HOUSE_RE = re.compile(r"^(?:д\.\s*)?(\d+[А-Яа-яA-Za-z]?(?:/\d+)?)$")
STREET_FULL = {"ул": "улица", "пер": "переулок", "пр-т": "проспект", "пр": "проспект",
               "просп": "проспект", "пл": "площадь", "б-р": "бульвар", "мкр": "микрорайон", "тракт": "тракт"}

SETTLE = r"(?:г\.\s?п\.|аг\.|г\.|д\.|дер\.|пос\.|п\.|х\.)\s?[А-ЯЁ][А-Яа-яё\-]+(?:\s[А-ЯЁ][а-яё\-]+)?"
STREET_OLD = r"(?:ул\.|улица|пер\.|пр-т|просп\.|пл\.)\s?[А-ЯЁ][А-Яа-яё\-]+(?:\s[А-ЯЁ][А-Яа-яё\-]+)?,?\s?\d+[а-яА-Я]?(?:/\d+)?"
ADDR_RE = re.compile(rf"(?P<place>{SETTLE})(?:,\s*(?P<street>{STREET_OLD}))?")


def norm(s):
    return s.lower().replace("ё", "е")


def fix_yo(name):
    return name.replace("Могилев", "Могилёв")  # в OSM пишется с «ё»


def parse_structured(text):
    """«Республика Беларусь, Минская обл., Вилейский р-н, Вязынский с/с, д. Буйли, ул. Центральная, 17»"""
    m = LOC_RE.search(text)
    if not m:
        return None
    parts = [p.strip() for p in m.group(1).split(",") if p.strip()]
    a = {"obl": "", "rn": "", "ss": "", "place": "", "street": "", "house": "", "near": ""}
    for p in parts:
        low = p.lower()
        if low.startswith("республика"):
            continue
        if low.endswith("обл.") or low.endswith("область"):
            a["obl"] = re.sub(r"\s*обл\.?$", "", p).strip()
        elif low.endswith("р-н") or low.endswith("район"):
            a["rn"] = re.sub(r"\s*(р-н|район)$", "", p).strip()
        elif low.endswith("с/с") or low.endswith("сельсовет"):
            a["ss"] = re.sub(r"\s*(с/с|сельсовет)$", "", p).strip()
        elif re.match(r"^(возле|около|рядом|вблизи)\b", low):
            pm = PLACE_RE.match(re.sub(r"^(возле|около|рядом с|рядом|вблизи)\s+", "", p, flags=re.I))
            if pm:
                a["near"] = pm.group(1).strip()
        elif STREET_RE.match(p) and not a["street"]:
            sm = STREET_RE.match(p)
            a["street"] = f"{STREET_FULL.get(sm.group(1).lower(), 'улица')} {sm.group(2).strip()}"
        elif PLACE_RE.match(p) and not a["place"]:
            a["place"] = PLACE_RE.match(p).group(1).strip()
        else:
            hm = HOUSE_RE.match(p)
            if hm and not a["house"]:
                a["house"] = hm.group(1)
    if not a["place"] and a["near"]:
        a["place"], a["approx_only"] = a["near"], True
    if not a["place"] and not a["rn"]:
        return None
    a["obl"] = fix_yo(a["obl"])
    return a


def extract_regex(text):
    out = []
    for m in ADDR_RE.finditer(text):
        pm = PLACE_RE.match(m.group("place"))
        if pm:
            out.append({"obl": "", "rn": "", "ss": "", "place": pm.group(1), "street": "", "house": ""})
    return out[:1]


def extract_llm(text):
    if not ANTHROPIC_KEY:
        return []
    try:
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": LLM_MODEL, "max_tokens": 300, "messages": [{"role": "user", "content":
                  'Верни ТОЛЬКО JSON-массив объектов {"obl","rn","place","street","house"} (без слов «область/район») '
                  "с адресами Беларуси из текста. Если адресов нет, верни []. Текст:\n" + text[:2000]}]},
            timeout=30)
        out = r.json()["content"][0]["text"]
        arr = json.loads(re.search(r"\[.*\]", out, re.S).group(0))
        return [{"obl": x.get("obl", ""), "rn": x.get("rn", ""), "ss": "", "place": x.get("place", ""),
                 "street": x.get("street", ""), "house": x.get("house", "")}
                for x in arr if isinstance(x, dict) and x.get("place")]
    except Exception as e:
        print("LLM error:", e)
        return []


def post_meta(text):
    meta = {"sold": "ПРОДАН" in text.upper()}
    m = re.search(r"(\S+)\s+ID#(\d+)", text)
    if m:
        meta["kind"], meta["obj_id"] = m.group(1), m.group(2)
    m = re.search(r"Начальная цена:\s*([\d\s.,]+?)\s*BYN", text)
    if m:
        meta["price"] = m.group(1).strip()
    m = re.search(r"Износ\s*[—–-]\s*(\d+(?:[.,]\d+)?)\s*%", text)
    if m:
        meta["wear"] = float(m.group(1).replace(",", "."))
    m = re.search(r"Материал стен\s*[—–-]\s*(.+?)(?=\s*(?:\n|[🌿📞📐🛠🧱ℹ✅🔔💰‼]|$))", text)
    if m:
        meta["walls"] = m.group(1).strip().capitalize()
    m = re.search(r"Площадь\s*[—–-]\s*([\d.,]+)\s*м", text)
    if m:
        meta["area"] = m.group(1)
    m = re.search(r"Земельный участок\s*[—–-]\s*([\d.,]+)\s*га", text)
    if m:
        meta["land"] = m.group(1)
    m = re.search(r"Дата проведения:\s*(\d{2}\.\d{2}\.\d{4})", text)
    if m:
        meta["auction"] = m.group(1)
    return meta


# ---------- получение постов ----------
def fetch_posts():
    """Идём от свежих к старым и останавливаемся, когда набрали LIMIT постов с адресом."""
    posts, before, with_addr = [], None, 0
    for _ in range(MAX_PAGES):
        url = f"https://t.me/s/{CHANNEL}" + (f"?before={before}" if before else "")
        html = requests.get(url, headers=UA, timeout=30).text
        msgs = BeautifulSoup(html, "html.parser").select("div.tgme_widget_message[data-post]")
        if not msgs:
            break
        for m in msgs:
            pid = int(m["data-post"].split("/")[1])
            t = m.select_one(".tgme_widget_message_text")
            if not t:
                continue
            for br in t.find_all("br"):
                br.replace_with("\n")
            text = t.get_text()
            tm = m.select_one("time")
            photos = []
            for w in m.select("a.tgme_widget_message_photo_wrap"):
                mm = re.search(r"url\(['\"]?([^'\")]+)", w.get("style", ""))
                if mm:
                    photos.append(mm.group(1))
            posts.append({"id": pid, "text": text, "date": tm["datetime"] if tm else "", "photos": photos})
            if "📍" in text:
                with_addr += 1
        before = min(int(m["data-post"].split("/")[1]) for m in msgs)
        if with_addr >= LIMIT or before <= 1:
            break
        time.sleep(1)
    return posts


# ---------- геокодирование ----------
def km(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def nominatim(q):
    for attempt in range(3):
        time.sleep(1.1)  # лимит Nominatim: 1 запрос/сек
        try:
            r = requests.get("https://nominatim.openstreetmap.org/search", headers=UA, timeout=30,
                             params={"q": q, "format": "jsonv2", "limit": 5, "countrycodes": "by",
                                     "accept-language": "ru"})
            if r.status_code == 200:
                return [{"n": x.get("display_name", ""), "lat": float(x["lat"]), "lon": float(x["lon"])} for x in r.json()]
            print("nominatim HTTP", r.status_code, "|", q)
        except Exception as e:
            print("nominatim error:", e, "|", q)
        time.sleep(5 * (attempt + 1))
    return None  # сетевая ошибка: не кэшируем


def search(q, cache):
    c = cache.get(q)
    if c is not None and (c["res"] or time.time() - c["ts"] < MISS_TTL):
        return c["res"]
    res = nominatim(q)
    if res is None:
        return []
    cache[q] = {"ts": int(time.time()), "res": res}
    return res


def in_belarus(lat, lon):
    return 51.2 <= lat <= 56.2 and 23.1 <= lon <= 32.9


def geocode(a, cache):
    """Пробуем от точного адреса к приблизительному. Возвращает (lat, lon, level, query):
    level 1 = улица/дом, 2 = населённый пункт, 3 = сельсовет/район (приблизительно)."""
    obl = a["obl"] + " область" if a["obl"] else ""
    rn = a["rn"] + " район" if a["rn"] else ""
    ss = a["ss"] + " сельсовет" if a["ss"] else ""
    name = a["place"]
    obl_stem = norm(a["obl"])[:5] if a["obl"] else ""
    rn_stem = norm(a["rn"])[:6] if a["rn"] else ""

    tiers = []  # (запрос, уровень, проверять район)
    if a.get("street") and not a.get("approx_only"):
        house = f" {a['house']}" if a.get("house") else ""
        tiers.append((", ".join(x for x in [f"{a['street']}{house}", name, rn, obl, "Беларусь"] if x), 1, True))
    tiers.append((", ".join(x for x in [name, rn, obl, "Беларусь"] if x), 2, True))
    if rn:
        tiers.append((", ".join(x for x in [name, rn, "Беларусь"] if x), 2, True))
    if ss:
        tiers.append((", ".join(x for x in [ss, rn, obl, "Беларусь"] if x), 3, True))
    tiers.append((", ".join(x for x in [name, obl, "Беларусь"] if x), 2, False))
    if rn:
        tiers.append((", ".join(x for x in [rn, obl, "Беларусь"] if x), 3, True))

    seen = set()
    for q, level, need_rn in tiers:
        if q in seen:
            continue
        seen.add(q)
        for r in search(q, cache):
            n = norm(r["n"])
            if not in_belarus(r["lat"], r["lon"]):
                continue
            if obl_stem and obl_stem not in n:
                continue
            if need_rn and rn_stem and rn_stem not in n:
                continue
            return r["lat"], r["lon"], level, q
    return None


def addr_label(a):
    s = a["place"]
    if a.get("street"):
        s += f", {a['street']}" + (f" {a['house']}" if a.get("house") else "")
    return s


# ---------- фото ----------
def download(url):
    try:
        r = requests.get(url, headers=UA, timeout=30)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image"):
            return r.content
    except Exception as e:
        print("photo error:", e)
    return None


def save_photos(post_id, urls):
    """Скачиваем фото в docs/photos (один раз). Если не вышло, отдаём прямую ссылку Telegram."""
    out = []
    for n, url in enumerate(urls[:MAX_PHOTOS]):
        rel = f"photos/{post_id}_{n}.jpg"
        path = f"docs/{rel}"
        if not os.path.exists(path):
            data = download(url)
            if data:
                with open(path, "wb") as f:
                    f.write(data)
            else:
                out.append(url)
                continue
        out.append(rel)
    return out


def cleanup_photos(points):
    keep = {os.path.basename(p) for pt in points for p in pt.get("photos", []) if p.startswith("photos/")}
    for fn in os.listdir(PHOTO_DIR):
        if fn not in keep:
            os.remove(os.path.join(PHOTO_DIR, fn))


# ---------- основной цикл ----------
def main():
    os.makedirs("data", exist_ok=True)
    os.makedirs(PHOTO_DIR, exist_ok=True)
    cache = load(CACHE, {})
    raw = load(OUT, [])
    old_points = raw["points"] if isinstance(raw, dict) else raw
    old = {p["post"]: p for p in old_points}

    posts = fetch_posts()
    items = []
    for p in sorted(posts, key=lambda x: -x["id"]):
        a = parse_structured(p["text"])
        addrs = [a] if a else extract_regex(p["text"])
        if not addrs and len(p["text"]) > 20 and "📍" not in p["text"]:
            addrs = extract_llm(p["text"])
        if addrs:
            items.append((p, addrs[0]))
        if len(items) >= LIMIT:
            break
    print(f"прочитано постов: {len(posts)}, с адресом взято: {len(items)}")

    points, unresolved, levels = [], [], {1: 0, 2: 0, 3: 0}
    for p, a in items:
        label = addr_label(a)
        meta = post_meta(p["text"])
        prev = old.get(p["id"])
        if prev and prev.get("addr") == label and "lat" in prev:
            lat, lon, level = prev["lat"], prev["lon"], prev.get("level", 2)  # уже геокодирован
        else:
            g = geocode(a, cache)
            if not g:
                unresolved.append(f"{p['id']}\t{label}\t{a['rn']} / {a['obl']}")
                continue
            lat, lon, level, _ = g
        levels[level] += 1
        points.append({"post": p["id"], "addr": label, "region": ", ".join(x for x in [a["obl"], a["rn"]] if x),
                       "lat": lat, "lon": lon, "level": level, "km": round(km(MINSK, (lat, lon))),
                       "date": p["date"], "url": f"https://t.me/{CHANNEL}/{p['id']}",
                       "photos": save_photos(p["id"], p.get("photos", [])),
                       "snippet": p["text"][:140], **meta})

    print(f"на карте: {len(points)} (точный адрес: {levels[1]}, населённый пункт: {levels[2]}, район/сельсовет: {levels[3]})")
    print(f"не найдено: {len(unresolved)}")
    with open(UNRESOLVED, "w", encoding="utf-8") as f:
        f.write("\n".join(unresolved))

    # «updated» меняем только при реальных изменениях, чтобы не плодить лишние коммиты
    sig = lambda pts: json.dumps(pts, sort_keys=True, ensure_ascii=False)
    same = isinstance(raw, dict) and sig(old_points) == sig(points)
    updated = raw["updated"] if same else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if not same:
        save(OUT, {"updated": updated, "points": points})
    save(CACHE, cache)
    cleanup_photos(points)


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
