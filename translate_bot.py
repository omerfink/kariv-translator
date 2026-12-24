import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
from google import genai
from google.genai import types

# --- Configuration ---
X_USERNAME = "KarivGilad"
FACEBOOK_PAGE_URL = "https://www.facebook.com/RabbiGiladKariv/"
FACEBOOK_CHECK_INTERVAL_MINUTES = 15  # Uses onlyNew=True so quiet checks cost $0
ACTIVE_HOUR_START = 7   # 07:00 Israel time
ACTIVE_HOUR_END = 24    # 00:00 (midnight) Israel time
LOCAL_TZ = ZoneInfo("Asia/Jerusalem")
DEDUP_WINDOW_HOURS = 72
MAX_RECENT_POSTS = 60

STATE_FILE = Path("state.json")
TELEGRAM_CAPTION_LIMIT = 1024
GEMINI_MODEL = "gemini-3.8-flash"

# --- Secrets (loaded from GitHub Actions Secrets / environment variables) ---
X_BEARER_TOKEN = os.environ["X_BEARER_TOKEN"]
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "").strip()

EN_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
EN_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

AR_BOT_TOKEN = os.environ.get("AR_TELEGRAM_BOT_TOKEN", "").strip()
AR_CHAT_ID = os.environ.get("AR_TELEGRAM_CHAT_ID", "").strip()

SYSTEM_PROMPT = """You translate Israeli political X (Twitter) and Facebook posts from Hebrew into BOTH:
1. Natural, statesmanlike English matching the exact style, tone, and terminology of Gilad Kariv's official English statements.
2. Natural, authoritative Modern Standard Arabic (الفصحى) matching the exact style, tone, and terminology of Gilad Kariv's official Arabic Facebook page.

Rules:
1. Preserve the author's tone, register, and emphasis without adding commentary or bias.
2. Keep both translations concise, polished, and faithful to the original Hebrew (never stiff literal calques).
3. Expand Israeli political, military, or legal acronyms cleanly on first mention when helpful (e.g., MK [Member of Knesset], IDF [Israel Defense Forces], Bagatz [High Court of Justice], and equivalent concise explanations in Arabic).
4. For English, match this official style and terminology:
   - Register: polished, direct, civic/ministerial English with clean parallel phrasing and natural rhythm.
   - Preferred names & terms:
     * Gilad Kariv; Minister of Culture and Sport of the State of Israel (always singular "Sport", not "Sports")
     * Ministry of Culture and Sport; government ministries; 38th Government of Israel
     * MK (before Knesset members' names, e.g., MK Yair Golan)
     * Jews, Arabs, and Druze; secular, religious, traditional, and ultra-Orthodox
     * Israel's Arab citizens; sovereign Israel; Israelis with disabilities
     * elected officials; local authorities; coalition agreements; state authorities
     * values of democracy, equality, and pluralism
     * freedom of expression and creation; democratic resilience; loyalty tests
     * manifestations of racism and violence; Jewish terrorism; civic engagement
     * Administration for Democracy; Division for the Advancement of the LGBTQ+ Community; Administration for Pluralistic Jewish Renewal; Administration for Cultivating Democratic Values
5. For Arabic, match this official style and terminology:
   - Register: crisp, elevated institutional/ministerial Modern Standard Arabic (e.g., use "أوعزت بـ" for "הנחיתי/directed", "من باب أولى" for "all the more so", "من الآن فصاعداً" for "from now on", "تحويل المحنة إلى منحة" for turning adversity into opportunity, "تضافر الجهود" for joined efforts, "نصب عينيّ" for keeping top of mind, "وقد آن الأوان" for "the time has come", and natural connectors like "كما", "إن", "أما").
   - Inclusive phrasing: use paired gender forms where natural (e.g., "المبدعين والمبدعات", "كل طفل وطفلة", "كل فتى وفتاة", "الرجال والنساء").
   - Preferred names & terms:
     * جِلعاد كَريڤ (Gilad Kariv — always use this exact Arabic spelling)
     * وزير الثقافة والرياضة في دولة إسرائيل (Minister of Culture and Sport of the State of Israel)
     * وزارة الثقافة والرياضة (Ministry of Culture and Sport)
     * الوزارات الحكومية / سلطات الدولة (government ministries / state authorities)
     * الوثائق الرسمية / الشعار الرسمي للوزارة (official documents / Ministry's official logo)
     * منتخبي الجمهور / السلطات المحلية / المجتمع المدني (elected officials / local authorities / civil society)
     * الجيش الإسرائيلي / الشرطة / جهاز الشاباك (IDF / Police / Shin Bet)
     * جميع مواطني إسرائيل: اليهود والعرب والدروز، العلمانيين والمتدينين والتقليديين والحريديم (all citizens of Israel)
     * المواطنين العرب / المدن والبلدات العربية (Arab citizens / Arab cities and towns)
     * فئات المجتمع الإسرائيلي / شرائح المجتمع الإسرائيلي (segments of Israeli society)
     * الإسرائيليين من ذوي الإعاقة (Israelis with disabilities)
     * وثيقة الاستقلال (Declaration of Independence)
     * قيم الديمقراطية والمساواة والتعددية (values of democracy, equality, and pluralism)
     * مناعة ديمقراطية (חוסן דמוקרטי / democratic resilience)
     * النضال من أجل الديمقراطية الإسرائيلية (struggle for Israeli democracy)
     * حرية التعبير والإبداع / فرض الرقابة والوصاية / اختبارات الولاء
     * العيش المشترك / التسامح والاحترام المتبادل (coexistence / tolerance and mutual respect)
     * كبح موجة العنصرية والتحريض والعنف / استئصال مظاهر العنصرية والعنف / مكافحة العنصرية
     * الأراضي الفلسطينية (Palestinian territories)
     * اليمين القومي المتطرف / المستوطنون المتطرفون / العنف القومي
     * الإرهاب اليهودي / بنية تحتية إرهابية (Jewish terrorism / terrorist infrastructure)
     * التدابير الإدارية / سياسة غضّ الطرف / الحصانة الفعلية / معالجة جذرية
     * يجسد هذا الالتزام (embodies this commitment)
6. If quoted-post text is included, translate it clearly under a separate label ("Quoted post:" in English, "منشور مقتبس:" in Arabic).
7. Return ONLY valid JSON with exactly two string keys: "english" and "arabic"."""


# --- State Management ---
def load_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}


def save_state(state: dict[str, Any]) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


# --- Cross-Platform Deduplication ---
def normalize_text(text: str) -> str:
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[#@]\S+", "", text)
    text = re.sub(r"[^\w\u0590-\u05FF\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def prune_recent_posts(recent_posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=DEDUP_WINDOW_HOURS)
    kept = []
    for entry in recent_posts:
        try:
            ts = datetime.fromisoformat(entry["timestamp"])
            if ts >= cutoff:
                kept.append(entry)
        except (KeyError, ValueError):
            continue
    return kept[-MAX_RECENT_POSTS:]


def is_duplicate_post(new_text: str, recent_posts: list[dict[str, Any]]) -> bool:
    norm_new = normalize_text(new_text)
    if len(norm_new) < 20:
        return False

    new_words = set(norm_new.split())
    cutoff = datetime.now(timezone.utc) - timedelta(hours=DEDUP_WINDOW_HOURS)

    for entry in recent_posts:
        try:
            ts = datetime.fromisoformat(entry["timestamp"])
            if ts < cutoff:
                continue
        except (KeyError, ValueError):
            continue

        norm_old = entry.get("normalized", "")
        if not norm_old:
            continue

        # 1. Overall similarity (catches near-identical cross-posts)
        if SequenceMatcher(None, norm_new, norm_old).ratio() >= 0.80:
            return True

        # 2. Subset word overlap (catches short X post vs. longer Facebook post)
        old_words = set(norm_old.split())
        smaller = min(len(new_words), len(old_words))
        if smaller >= 5 and len(new_words & old_words) / smaller >= 0.80:
            return True

    return False


def record_sent_post(state: dict[str, Any], platform: str, post_id: str, text: str) -> None:
    recent = prune_recent_posts(state.get("recent_posts", []))
    recent.append({
        "platform": platform,
        "id": post_id,
        "normalized": normalize_text(text),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })
    state["recent_posts"] = recent[-MAX_RECENT_POSTS:]


# --- X API v2 Fetcher ---
def x_get(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {X_BEARER_TOKEN}"}
    resp = requests.get(url, headers=headers, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def get_x_user_id(username: str) -> str:
    data = x_get(f"https://api.x.com/2/users/by/username/{username}")
    return data["data"]["id"]


def fetch_x_posts(state: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    user_id = state.get("x_user_id")
    if not user_id:
        user_id = get_x_user_id(X_USERNAME)
        state["x_user_id"] = user_id
        save_state(state)

    since_id = state.get("x_last_seen_id")
    params: dict[str, Any] = {
        "max_results": 10 if since_id else 5,
        "exclude": "retweets",
        "expansions": "attachments.media_keys,referenced_tweets.id",
        "tweet.fields": "created_at,note_tweet,referenced_tweets,attachments",
        "media.fields": "url,preview_image_url,type",
    }
    if since_id:
        params["since_id"] = since_id

    payload = x_get(f"https://api.x.com/2/users/{user_id}/tweets", params=params)
    raw_posts = payload.get("data", [])
    if not raw_posts:
        return [], False

    includes = payload.get("includes", {})
    media_map = {m["media_key"]: m for m in includes.get("media", [])}
    ref_map = {t["id"]: t for t in includes.get("tweets", [])}

    is_first_run = since_id is None
    if is_first_run:
        raw_posts = [raw_posts[0]]

    # Oldest -> newest so messages arrive in order
    raw_posts.sort(key=lambda p: int(p["id"]))

    items = []
    for post in raw_posts:
        post_id = post["id"]
        text = post.get("note_tweet", {}).get("text") or post.get("text", "")
        quoted_parts = []
        for ref in post.get("referenced_tweets", []):
            if ref.get("type") == "quoted" and ref["id"] in ref_map:
                qt = ref_map[ref["id"]]
                qt_text = qt.get("note_tweet", {}).get("text") or qt.get("text", "")
                quoted_parts.append(qt_text)
        if quoted_parts:
            text += "\n\nQuoted post:\n" + "\n".join(quoted_parts)

        image_urls = []
        has_video = False
        for key in post.get("attachments", {}).get("media_keys", []):
            media = media_map.get(key)
            if not media:
                continue
            m_type = media.get("type")
            if m_type == "photo" and media.get("url"):
                image_urls.append(media["url"])
            elif m_type in ("video", "animated_gif"):
                has_video = True
                if media.get("preview_image_url"):
                    image_urls.append(media["preview_image_url"])

        items.append({
            "platform": "X",
            "id": post_id,
            "url": f"https://x.com/{X_USERNAME}/status/{post_id}",
            "text": text,
            "images": image_urls[:10],
            "has_video": has_video,
        })

    return items, is_first_run


# --- Facebook Fetcher (via Apify Free Plan) ---
def should_check_facebook(state: dict[str, Any]) -> bool:
    if not APIFY_TOKEN:
        return False
    last_checked = state.get("fb_last_checked")
    if not last_checked:
        return True
    try:
        dt = datetime.fromisoformat(last_checked)
    except ValueError:
        return True
    return datetime.now(timezone.utc) - dt >= timedelta(minutes=FACEBOOK_CHECK_INTERVAL_MINUTES)


def extract_fb_media(post: dict[str, Any]) -> tuple[list[str], bool]:
    images: list[str] = []
    has_video = bool(post.get("isVideo") or post.get("videoUrl"))

    for media in post.get("media", []) or []:
        if not isinstance(media, dict):
            continue
        typename = str(media.get("__typename", "")).lower()
        if "video" in typename or media.get("playable_url") or media.get("is_playable"):
            has_video = True
        url = (
            (media.get("photo_image") or {}).get("uri")
            or (media.get("image") or {}).get("uri")
            or media.get("thumbnail")
            or media.get("url")
        )
        if url and url.startswith("http") and url not in images:
            images.append(url)

    if not images:
        for key in ("thumbnail", "image", "full_picture"):
            val = post.get(key)
            if isinstance(val, str) and val.startswith("http"):
                images.append(val)
                break

    return images[:10], has_video


def fetch_facebook_posts(state: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    if not should_check_facebook(state):
        return [], False

    endpoint = (
        "https://api.apify.com/v2/actors/laptime~facebook-posts-scraper/"
        f"run-sync-get-dataset-items?token={APIFY_TOKEN}"
    )
    body = {
        "startUrls": [FACEBOOK_PAGE_URL],
        "maxPostsPerPage": 3,
        "onlyNew": True,
        "monitorName": "kariv-facebook",
    }
    resp = requests.post(endpoint, json=body, timeout=120)
    resp.raise_for_status()
    raw_posts = resp.json()

    # Record check time right away so we don't overspend Apify credits
    state["fb_last_checked"] = datetime.now(timezone.utc).isoformat()
    save_state(state)

    if not isinstance(raw_posts, list) or not raw_posts:
        return [], False

    seen_ids = set(state.get("fb_seen_ids", []))
    is_first_run = "fb_seen_ids" not in state

    normalized_items = []
    for post in raw_posts:
        post_id = str(post.get("postId") or post.get("id") or post.get("url") or "")
        if not post_id:
            continue
        post_url = post.get("url") or post.get("topLevelUrl") or FACEBOOK_PAGE_URL
        text = post.get("text") or post.get("message") or post.get("caption") or ""
        images, has_video = extract_fb_media(post)
        time_str = post.get("time") or post.get("timestamp") or ""
        normalized_items.append({
            "platform": "Facebook",
            "id": post_id,
            "url": post_url,
            "text": text,
            "images": images,
            "has_video": has_video,
            "time_str": str(time_str),
        })

    if not normalized_items:
        return [], is_first_run

    normalized_items.sort(key=lambda item: item["time_str"])

    if is_first_run:
        # Mark older posts as seen, but leave the newest post to be recorded only after sending
        state["fb_seen_ids"] = [i["id"] for i in normalized_items[:-1]][-50:]
        save_state(state)
        return [normalized_items[-1]], True

    unseen = [i for i in normalized_items if i["id"] not in seen_ids]
    return unseen, False


# --- Translation (Gemini API: English + Arabic in 1 call) ---
def translate_post(client: genai.Client, text: str) -> dict[str, str]:
    if not text.strip():
        return {
            "english": "(Photo/media post with no text caption)",
            "arabic": "(منشور صورة/وسائط بدون نص)",
        }

    last_exc = None
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=text,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    temperature=0.2,
                ),
            )
            raw = (response.text or "").strip()
            break
        except Exception as exc:
            last_exc = exc
            if attempt < 2 and ("503" in str(exc) or "UNAVAILABLE" in str(exc) or "429" in str(exc)):
                wait = 5 * (attempt + 1)
                print(f"Gemini busy ({exc}); retrying in {wait}s...")
                time.sleep(wait)
            else:
                raise last_exc
    data = json.loads(raw)
    return {
        "english": str(data.get("english", "")).strip(),
        "arabic": str(data.get("arabic", "")).strip(),
    }


# --- Telegram Sender ---
def tg_call(bot_token: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    resp = requests.post(url, json=payload, timeout=30)
    resp.raise_for_status()
    return resp.json()


def send_to_telegram(
    bot_token: str,
    chat_id: str,
    message: str,
    image_urls: list[str],
    caption_placeholder: str,
) -> None:
    if not image_urls:
        tg_call(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": message,
        })
        return

    fits_caption = len(message) <= TELEGRAM_CAPTION_LIMIT
    caption = message if fits_caption else caption_placeholder

    try:
        if len(image_urls) == 1:
            res = tg_call(bot_token, "sendPhoto", {
                "chat_id": chat_id,
                "photo": image_urls[0],
                "caption": caption,
            })
            reply_id = res["result"]["message_id"]
        else:
            media_group = []
            for idx, img_url in enumerate(image_urls):
                item = {"type": "photo", "media": img_url}
                if idx == 0:
                    item["caption"] = caption
                media_group.append(item)
            res = tg_call(bot_token, "sendMediaGroup", {
                "chat_id": chat_id,
                "media": media_group,
            })
            reply_id = res["result"][0]["message_id"]
    except requests.RequestException as exc:
        print(f"Image send failed ({exc}); falling back to text message.")
        tg_call(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": message,
        })
        return

    if not fits_caption:
        tg_call(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": message,
            "reply_to_message_id": reply_id,
        })


# --- Main Loop ---
def process_items(
    client: genai.Client,
    state: dict[str, Any],
    items: list[dict[str, Any]],
    platform_key: str,
) -> None:
    for item in items:
        post_id = item["id"]
        text = item["text"]
        platform = item["platform"]

        if is_duplicate_post(text, state.get("recent_posts", [])):
            print(f"Skipping duplicate {platform} post {post_id}")
        else:
            translations = translate_post(client, text)

            # 1. Send English version to English bot
            en_footer = (
                f"\n\nVideo/GIF — watch on {platform}: {item['url']}"
                if item["has_video"]
                else f"\n\nOriginal on {platform}: {item['url']}"
            )
            en_message = f"[{platform}]\n{translations['english']}{en_footer}"
            send_to_telegram(
                EN_BOT_TOKEN,
                EN_CHAT_ID,
                en_message,
                item["images"],
                "Translated post below ↓",
            )

            # 2. Send Arabic version to Arabic bot (if configured)
            if AR_BOT_TOKEN and AR_CHAT_ID and translations["arabic"]:
                ar_footer = (
                    f"\n\nفيديو/GIF — شاهد على {platform}: {item['url']}"
                    if item["has_video"]
                    else f"\n\nالمنشور الأصلي على {platform}: {item['url']}"
                )
                ar_message = f"[{platform}]\n{translations['arabic']}{ar_footer}"
                send_to_telegram(
                    AR_BOT_TOKEN,
                    AR_CHAT_ID,
                    ar_message,
                    item["images"],
                    "الترجمة أدناه ↓",
                )

            record_sent_post(state, platform, post_id, text)
            print(f"Sent {platform} post {post_id}")

        # Persist progress after every processed item
        if platform_key == "x":
            state["x_last_seen_id"] = post_id
        else:
            seen = state.get("fb_seen_ids", [])
            if post_id not in seen:
                seen.append(post_id)
            state["fb_seen_ids"] = seen[-50:]
        save_state(state)


def main() -> None:
    local_now = datetime.now(LOCAL_TZ)
    if not (ACTIVE_HOUR_START <= local_now.hour < ACTIVE_HOUR_END):
        print(f"Outside active hours ({local_now.strftime('%H:%M')} Israel time). Skipping scan.")
        return

    state = load_state()
    state["recent_posts"] = prune_recent_posts(state.get("recent_posts", []))
    client = genai.Client()  # Reads GEMINI_API_KEY automatically

    # 1. Check X (@KarivGilad)
    try:
        x_items, _ = fetch_x_posts(state)
        if x_items:
            process_items(client, state, x_items, "x")
        else:
            print("No new X posts.")
    except Exception as exc:
        print(f"X check failed: {exc}")

    # 2. Check Facebook (RabbiGiladKariv) every 45 minutes
    try:
        if should_check_facebook(state):
            fb_items, _ = fetch_facebook_posts(state)
            if fb_items:
                process_items(client, state, fb_items, "facebook")
            else:
                print("No new Facebook posts.")
        else:
            print("Skipping Facebook check (interval not reached yet).")
    except Exception as exc:
        print(f"Facebook check failed: {exc}")


if __name__ == "__main__":
    main()
