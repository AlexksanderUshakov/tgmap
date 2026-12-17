"""Читает публичный канал через t.me/s/<канал>, достаёт адреса, геокодирует,
считает км от Минска и пишет docs/points.json. Работает инкрементально.
Обрабатывает только последние 100 сообщений с адресами."""
import json, math, os, re, time
import requests
from bs4 import BeautifulSoup

CHANNEL = os.environ.get("CHANNEL", "your_channel")      # без @
MAX_PAGES = int(os.environ.get("MAX_PAGES", "5"))         # ~20 постов на страницу
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "")   # необязательно
LLM_MODEL = os.environ.get("LLM_MODEL", "claude-haiku-5-5")
MINSK = (53.9006, 27.5590)
UA = {"User-Agent": "tgmap-script/1.0 (personal project)"}

STATE = "data/state.json"
CACHE = "data/geocache.json"
OUT = "docs/points.json"
LAST_100_TXT = "data/last_100_addresses.txt"

SETTLE = r"(?:г\.\s?п\.|аг\.|г\.|д\.|дер\.|пос\.|п\.|х\.)\s?[А-ЯЁ][А-Яа-яё\-]+(?:\s[А-ЯЁ][а-яё\-]+)?"
STREET = r"(?:ул\.|улица|пер\.|пр-т|просп\.|пл\.)\s?[А-ЯЁ][А-Яа-яё\-]+(?:\s[А-ЯЁ][А-Яа-яё\-]+)?,?\s?\d+[а-яА-Я]?(?:/\d+)?"
ADDR_RE = re.compile(rf"(?P<place>{SETTLE})(?:,\s*(?P<street>{STREET}))?")
MINSK_STREET_RE = re.compile(rf"(?P<place>Минск)\s*,\s*(?P<street>{STREET})")


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def km(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def extract_regex(text):
    found = []
    for rx in (MINSK_STREET_RE, ADDR_RE):
        for m in rx.finditer(text):
            addr = m.group("place")
            if m.group("street"):
                addr += ", " + m.group("street")
            addr = re.sub(r"^г\.\s?(?=Минск)", "", addr)
            if addr not in found:
                found.append(addr)
    return found


def extract_llm(text):
    if not ANTHROPIC_KEY:
        return []
    try:
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": LLM_MODEL, "max_tokens": 300,
                  "messages": [{"role": "user", "content":
                      "Верни ТОЛЬКО JSON-массив строк с адресами/населёнными пунктами Беларуси из текста. "
                      "Если их нет, верни []. Текст:\n" + text[:2000]}]},
            timeout=30)
        out = r.json()["content"][0]["text"]
        return [a for a in json.loads(re.search(r"\[.*\]", out, re.S).group(0)) if isinstance(a, str)]
    except Exception as e:
        print("LLM error:", e)
        return []


def fetch_posts(known_ids):
    posts, before = [], None
    for _ in range(MAX_PAGES):
        url = f"https://t.me/s/{CHANNEL}" + (f"?before={before}" if before else "")
        html = requests.get(url, headers=UA, timeout=30).text
        soup = BeautifulSoup(html, "html.parser")
        msgs = soup.select("div.tgme_widget_message[data-post]")
        if not msgs:
            break
        new_on_page = 0
        for m in msgs:
            pid = int(m["data-post"].split("/")[1])
            if str(pid) in known_ids:
                continue
            new_on_page += 1
            t = m.select_one(".tgme_widget_message_text")
            if t:
                for br in t.find_all("br"):
                    br.replace_with("\n")
                date = m.select_one("time")
                posts.append({"id": pid, "text": t.get_text(), "date": date["datetime"] if date else ""})
            else:
                posts.append({"id": pid, "text": "", "date": ""})
        before = min(int(m["data-post"].split("/")[1]) for m in msgs)
        if new_on_page == 0 or before <= 1:
            break
        time.sleep(1)
    return posts


def geocode(addr, cache):
    if addr in cache:
        return cache[addr]
    time.sleep(1.1)
    try:
        r = requests.get("https://nominatim.openstreetmap.org/search", headers=UA, timeout=30,
                         params={"q": addr + ", Беларусь", "format": "json", "limit": 1, "countrycodes": "by"})
        j = r.json()
        res = [float(j[0]["lat"]), float(j[0]["lon"])] if j else None
    except Exception as e:
        print("geocode error:", addr, e)
        return None
    cache[addr] = res
    return res


def main():
    state = load(STATE, {"done": []})
    cache = load(CACHE, {})
    points = load(OUT, [])
    done = set(state["done"])

    posts = fetch_posts(done)
    print(f"новых постов: {len(posts)}")

    posts_with_addr = []
    for p in posts:
        addrs = extract_regex(p["text"]) if p["text"] else []
        if not addrs and len(p["text"]) > 20:
            addrs = extract_llm(p["text"])
        if addrs:
            posts_with_addr.append((p, addrs))

    posts_with_addr.sort(key=lambda x: x[0]["id"])
    last_100 = posts_with_addr[-100:]

    not_found = 0
    processed_ids = set()

    for p, addrs in last_100:
        for a in addrs:
            ll = geocode(a, cache)
            if not ll:
                not_found += 1
                continue
            points.append({"post": p["id"], "addr": a, "lat": ll[0], "lon": ll[1],
                           "km": round(km(MINSK, ll)), "date": p["date"],
                           "url": f"https://t.me/{CHANNEL}/{p['id']}",
                           "snippet": p["text"][:140]})
        processed_ids.add(str(p["id"]))

    done.update(processed_ids)

    suggestion = "\n".join(
        (p["text"] or "").strip().replace("\n", " ")
        for p, _ in last_100
    )
    with open(LAST_100_TXT, "w", encoding="utf-8") as f:
        f.write(suggestion)

    print(f"обработано постов с адресами (последние 100): {len(last_100)}")
    print(f"не найдено адресов: {not_found}")
    print(f"предложение сохранено в {LAST_100_TXT}")

    save(OUT, points)
    save(CACHE, cache)
    save(STATE, {"done": sorted(done, key=int)})


if __name__ == "__main__":
    main()
