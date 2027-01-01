import base64, gzip, json, os, sys, time
from pathlib import Path
import requests
from bs4 import BeautifulSoup

STATE_FILE = Path("state.json")
MAX_LEN = 3500

def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}

def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

def norm(s):
    return s.replace("ي", "ی").replace("ك", "ک").strip()

def fetch_new_messages(channel, last_id):
    url = f"https://t.me/s/{channel}"
    r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    items = []
    for node in soup.select("div.tgme_widget_message"):
        post = node.get("data-post", "")
        if "/" not in post:
            continue
        msg_id = int(post.split("/")[-1])
        txt_el = node.select_one("div.tgme_widget_message_text")
        if not txt_el:
            continue
        text = txt_el.get_text("\n", strip=True)
        if text:
            items.append((msg_id, f"@{channel}:\n{text[:MAX_LEN]}"))
    items.sort(key=lambda x: x[0])
    if last_id is None:
        return ([], items[-1][0]) if items else ([], None)
    new_items = [t for mid, t in items if mid > last_id]
    new_last = items[-1][0] if items else last_id
    return new_items, new_last

def send_to_bale(messages, session_json, target):
    from playwright.sync_api import sync_playwright
    Path("bale_session.json").write_text(session_json, encoding="utf-8")
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        ctx = b.new_context(storage_state="bale_session.json", viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        page.goto("https://web.bale.ai/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(10000)

        body = page.inner_text("body")
        print("PAGE_URL:", page.url)
        print("PAGE_TITLE:", page.title())
        print("BODY_LEN:", len(body))
        print("TARGET_IN_BODY:", norm(target) in norm(body))

        item = page.get_by_text(target, exact=False).first
        if item.count() == 0:
            item = page.get_by_text(norm(target), exact=False).first
        item.wait_for(state="visible", timeout=25000)
        item.click()
        page.wait_for_timeout(2000)

        box = page.locator('[contenteditable="true"], textarea').last
        box.wait_for(state="visible", timeout=25000)
        for msg in messages:
            box.click()
            box.fill(msg)
            page.keyboard.press("Enter")
            time.sleep(1.5)
        b.close()

def main():
    channels = [c.strip().lstrip("@") for c in os.environ.get("TG_CHANNELS", "").split(",") if c.strip()]
    raw_b64 = (os.environ.get("BALE_SESSION_1", "") + os.environ.get("BALE_SESSION_2", "")).strip()
    session_json = gzip.decompress(base64.b64decode(raw_b64)).decode("utf-8") if raw_b64 else ""
    target = os.environ.get("BALE_CHAT_URL", "").strip()
    if not channels or not session_json or not target:
        print("Missing secrets", file=sys.stderr)
        sys.exit(1)

    state = load_state()
    to_send = []
    changed = False
    for ch in channels:
        msgs, new_last = fetch_new_messages(ch, state.get(ch))
        if new_last is not None and new_last != state.get(ch):
            state[ch] = new_last
            changed = True
        to_send.extend(msgs)

    if to_send:
        send_to_bale(to_send, session_json, target)
        print(f"Sent {len(to_send)} message(s).")
    else:
        print("No new messages.")

    if changed:
        save_state(state)

if __name__ == "__main__":
    main()
