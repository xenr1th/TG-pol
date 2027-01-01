import base64, gzip, json, os, re, sys, tempfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests
from bs4 import BeautifulSoup

STATE_FILE = Path("state.json")
MAX_LEN = 3500
MAX_VIDEO_BYTES = 12 * 1024 * 1024
IRAN_TZ = timezone(timedelta(hours=3, minutes=30))
HEADERS = {"User-Agent": "Mozilla/5.0"}

EMOJI_RE = re.compile(
    "["
    "\U0001F600-\U0001F64F"
    "\U0001F300-\U0001F5FF"
    "\U0001F680-\U0001F6FF"
    "\U0001F1E0-\U0001F1FF"
    "\U00002700-\U000027BF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000026FF"
    "\U0000200D"
    "\U0000FE0F"
    "]+",
    flags=re.UNICODE,
)

def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}

def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

def norm(s):
    return s.replace("ي", "ی").replace("ك", "ک").strip()

def clean_text(el):
    for br in el.find_all("br"):
        br.replace_with("\n")
    raw = el.get_text("", strip=False)
    raw = EMOJI_RE.sub("", raw)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text

def format_time(node):
    t = node.select_one("time[datetime]")
    if not t:
        return datetime.now(IRAN_TZ).strftime("%H:%M (%Y/%m/%d)")
    dt = datetime.fromisoformat(t["datetime"].replace("Z", "+00:00")).astimezone(IRAN_TZ)
    return dt.strftime("%H:%M (%Y/%m/%d)")

def extract_media(node):
    photo_el = node.select_one("a.tgme_widget_message_photo_wrap")
    if photo_el:
        m = re.search(r"url\(['\"]?(.*?)['\"]?\)", photo_el.get("style", ""))
        if m and m.group(1).startswith("http"):
            return "photo", m.group(1)
    vid_el = node.select_one("video[src]")
    if vid_el and vid_el["src"].startswith("http"):
        return "video", vid_el["src"]
    if node.select_one(".tgme_widget_message_video_player"):
        return "video_large", None
    return None, None

def download_media(kind, url, tmp_dir, idx):
    if not url:
        return None
    try:
        with requests.get(url, headers=HEADERS, stream=True, timeout=30) as r:
            r.raise_for_status()
            cl = r.headers.get("Content-Length")
            if kind == "video" and cl and int(cl) > MAX_VIDEO_BYTES:
                return None
            ext = ".mp4" if kind == "video" else ".jpg"
            path = Path(tmp_dir) / f"media_{idx}{ext}"
            size = 0
            with open(path, "wb") as f:
                for chunk in r.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    size += len(chunk)
                    if kind == "video" and size > MAX_VIDEO_BYTES:
                        path.unlink(missing_ok=True)
                        return None
                    f.write(chunk)
            print(f"MEDIA_DL_OK: {kind} ({size} bytes)")
            return str(path)
    except Exception as e:
        print(f"MEDIA_DL_ERR: {e}")
        return None

def fetch_new_messages(channel, last_id):
    url = f"https://t.me/s/{channel}"
    r = requests.get(url, timeout=20, headers=HEADERS)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    items = []
    for node in soup.select("div.tgme_widget_message"):
        post = node.get("data-post", "")
        if "/" not in post:
            continue
        msg_id = int(post.split("/")[-1])
        txt_el = node.select_one("div.tgme_widget_message_text")
        text = clean_text(txt_el) if txt_el else ""
        kind, media_url = extract_media(node)
        if not text and not kind:
            continue
        stamp = format_time(node)
        if kind == "video_large":
            body = f"{text[:MAX_LEN]}\n[ویدیو - حجم بالا]" if text else "[ویدیو - حجم بالا]"
        else:
            body = text[:MAX_LEN]
        footer = f"— @{channel} | ساعت {stamp}"
        formatted = f"{body}\n\n{footer}" if body else footer
        items.append((msg_id, {"text": formatted, "kind": kind, "url": media_url}))
    items.sort(key=lambda x: x[0])
    if last_id is None:
        return ([], items[-1][0]) if items else ([], None)
    new_items = [payload for mid, payload in items if mid > last_id]
    new_last = items[-1][0] if items else last_id
    return new_items, new_last

def wait_for_bale_ready(page, max_wait=20):
    page.wait_for_timeout(10000)
    for i in range(max_wait):
        if "/login" in page.url:
            return False
        body_len = len(page.inner_text("body") or "")
        if i == 0 or body_len > 600:
            print(f"BODY_LEN[{i}]: {body_len}")
        if body_len > 600:
            return True
        page.wait_for_timeout(1000)
    return True

def clear_search_if_needed(page):
    try:
        search = page.locator('input[placeholder*="جست"], input[placeholder*="Search"], input[type="search"]').first
        if search.count() > 0 and search.is_visible():
            val = search.input_value()
            if val:
                search.fill("")
                page.wait_for_timeout(800)
    except Exception:
        pass

def open_bale_chat(page, target):
    nt = norm(target)
    clear_search_if_needed(page)
    for cand in (target, nt):
        loc = page.get_by_text(cand, exact=False)
        cnt = loc.count()
        for i in range(min(cnt, 5)):
            el = loc.nth(i)
            try:
                if el.is_visible():
                    el.click()
                    page.wait_for_timeout(1500)
                    print(f"FOUND_DIRECT: {target}")
                    return True
            except Exception:
                pass
    search = page.locator('input[placeholder*="جست"], input[placeholder*="Search"], input[type="search"], input[type="text"]').first
    if search.count() > 0:
        try:
            search.click()
            search.fill(nt)
            page.wait_for_timeout(3000)
            loc = page.get_by_text(nt, exact=False)
            for i in range(loc.count() - 1, -1, -1):
                el = loc.nth(i)
                if el.is_visible():
                    el.click()
                    page.wait_for_timeout(1500)
                    print(f"FOUND_SEARCH: {target}")
                    return True
        except Exception as e:
            print(f"SEARCH_ERR: {target} -> {e}")
        clear_search_if_needed(page)
    return False

def submit_composer(page, box):
    page.keyboard.press("Enter")
    page.wait_for_timeout(1200)
    try:
        # If Enter didn't send (e.g., inside media caption modal), click send button
        still_has_text = box.is_visible() and len((box.inner_text() if box.get_attribute("contenteditable") else box.input_value()) or "") > 0
        if still_has_text:
            btn = page.locator('button[type="submit"], button[aria-label*="ارسال"], button[aria-label*="Send"]').last
            if btn.count() > 0 and btn.is_visible():
                btn.click()
                page.wait_for_timeout(1500)
    except Exception:
        pass

def send_one(page, msg, tmp_dir, idx):
    text = msg["text"]
    media_path = None
    if msg["kind"] in ("photo", "video") and msg["url"]:
        media_path = download_media(msg["kind"], msg["url"], tmp_dir, idx)

    if media_path:
        try:
            file_input = page.locator('input[type="file"]').first
            file_input.set_input_files(media_path)
            page.wait_for_timeout(3500)
            cap = page.locator('[contenteditable="true"], textarea').last
            cap.wait_for(state="visible", timeout=10000)
            cap.click()
            cap.fill(text)
            submit_composer(page, cap)
            page.wait_for_timeout(2000)
            return
        except Exception as e:
            print(f"MEDIA_UPLOAD_FALLBACK: {e}")

    box = page.locator('[contenteditable="true"], textarea').last
    box.wait_for(state="visible", timeout=15000)
    box.click()
    box.fill(text)
    submit_composer(page, box)
    time.sleep(1.2)

def send_grouped_to_bale(grouped, session_json):
    from playwright.sync_api import sync_playwright
    Path("bale_session.json").write_text(session_json, encoding="utf-8")
    sent_total = 0
    succeeded = set()
    failed = []
    with tempfile.TemporaryDirectory() as tmp_dir:
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            ctx = b.new_context(storage_state="bale_session.json", viewport={"width": 1280, "height": 900})
            page = ctx.new_page()
            page.goto("https://web.bale.ai/", wait_until="domcontentloaded", timeout=60000)
            ready = wait_for_bale_ready(page, 20)
            print("PAGE_URL:", page.url)
            if not ready or "/login" in page.url:
                b.close()
                raise RuntimeError("Bale session expired (redirected to /login)")

            idx = 0
            for target, messages in grouped.items():
                try:
                    if not open_bale_chat(page, target):
                        print(f"NOT_FOUND: {target}")
                        failed.append(target)
                        continue
                    for msg in messages:
                        idx += 1
                        send_one(page, msg, tmp_dir, idx)
                        sent_total += 1
                    succeeded.add(target)
                    print(f"OK: {target} ({len(messages)} msg)")
                except Exception as e:
                    print(f"ERR: {target} -> {e}")
                    failed.append(target)
            b.close()
    print(f"SUMMARY: sent={sent_total}, failed={failed}")
    return succeeded

def parse_channels(raw, default_target):
    pairs = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            ch, target = part.split(":", 1)
            pairs.append((ch.strip().lstrip("@"), target.strip() or default_target))
        else:
            pairs.append((part.lstrip("@"), default_target))
    return pairs

def main():
    raw_b64 = (os.environ.get("BALE_SESSION_1", "") + os.environ.get("BALE_SESSION_2", "")).strip()
    session_json = gzip.decompress(base64.b64decode(raw_b64)).decode("utf-8") if raw_b64 else ""
    default_target = os.environ.get("BALE_CHAT_URL", "").strip()
    pairs = parse_channels(os.environ.get("TG_CHANNELS", ""), default_target)
    if not pairs or not session_json:
        print("Missing secrets", file=sys.stderr)
        sys.exit(1)

    state = load_state()
    grouped = {}
    pending_ids = {}
    changed = False

    for ch, target in pairs:
        if not target:
            continue
        msgs, new_last = fetch_new_messages(ch, state.get(ch))
        if msgs:
            grouped.setdefault(target, []).extend(msgs)
            pending_ids.setdefault(target, []).append((ch, new_last))
        elif new_last is not None and new_last != state.get(ch):
            state[ch] = new_last
            changed = True

    if grouped:
        succeeded = send_grouped_to_bale(grouped, session_json)
        for target in succeeded:
            for ch, new_last in pending_ids.get(target, []):
                if new_last is not None and new_last != state.get(ch):
                    state[ch] = new_last
                    changed = True
    else:
        print("No new messages.")

    if changed:
        save_state(state)

if __name__ == "__main__":
    main()
