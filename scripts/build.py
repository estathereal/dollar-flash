"""Fetch RSS feeds, have Claude condense them into English stories, write JSON for the site.

Usage:
    python scripts/build.py           # normal run (needs ANTHROPIC_API_KEY)
    python scripts/build.py --no-ai   # skip Claude; use raw titles (for local testing)
"""

import argparse
import html
import json
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic
import feedparser

ROOT = Path(__file__).resolve().parent.parent
FEEDS_FILE = ROOT / "feeds.json"
DATA_DIR = ROOT / "docs" / "data"
SEEN_FILE = ROOT / "state" / "seen.json"

TZ = ZoneInfo("Asia/Taipei")
MODEL = "claude-opus-5-5"
LOOKBACK_HOURS = 30       # only consider articles published within this window
MAX_STORIES = 10          # per category per day
SEEN_RETENTION_DAYS = 14  # forget seen URLs after this long
USER_AGENT = "Mozilla/5.0 (compatible; NewsDigestBot/1.0)"

STORY_SCHEMA = {
    "type": "object",
    "properties": {
        "stories": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "headline": {"type": "string"},
                    "summary": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "source_ids": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["headline", "summary", "tags", "source_ids"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["stories"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = f"""You are the editor of a daily English-language news digest.
You receive a numbered list of raw RSS items (some in English, some in Chinese) for one category.

Pick the {MAX_STORIES} most important, distinct stories (fewer if there are not enough worth reading).
When several items cover the same event, merge them into one story and list all their ids in source_ids.
Skip ads, sponsored posts, listicles, deals and trivial updates.

For each story write, in English only (translate Chinese sources):
- headline: a clear, factual news headline, max 14 words, no clickbait.
- summary: 2-4 sentences with the key facts (who, what, numbers, why it matters).
  Use only facts present in the items; do not invent details.
- tags: 2-3 short topic tags (e.g. "Nvidia", "Ransomware", "Fed").
Order stories from most to least important."""


def clean_text(raw: str, limit: int = 500) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return text[:limit]


def fetch_feed(url: str) -> list:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return feedparser.parse(resp.read()).entries


def entry_time(entry) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime(*parsed[:6], tzinfo=timezone.utc) if parsed else None


def collect_candidates(feeds: list, seen: dict, now: datetime) -> list:
    cutoff = now - timedelta(hours=LOOKBACK_HOURS)
    items = []
    for feed in feeds:
        try:
            entries = fetch_feed(feed["url"])
        except Exception as e:  # one broken feed should not stop the run
            print(f"  ! {feed['name']}: {e}", file=sys.stderr)
            continue
        count = 0
        for e in entries:
            link, published = e.get("link"), entry_time(e)
            if not link or link in seen or not published or published < cutoff:
                continue
            items.append({
                "title": clean_text(e.get("title", ""), 200),
                "snippet": clean_text(e.get("summary", "")),
                "link": link,
                "source": feed["name"],
                "published": published.isoformat(),
            })
            count += 1
        print(f"  {feed['name']}: {count} new")
    return items


def summarize(client: anthropic.Anthropic, label: str, items: list) -> list:
    listing = "\n\n".join(
        f"[{i}] ({it['source']}) {it['title']}\n{it['snippet']}" for i, it in enumerate(items)
    )
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": STORY_SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": f"Category: {label}\n\n{listing}"}],
    )
    if response.stop_reason == "refusal":
        print(f"  ! Claude declined category {label}", file=sys.stderr)
        return []
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)["stories"]


def no_ai_stories(items: list) -> list:
    return [
        {"headline": it["title"], "summary": it["snippet"], "tags": [], "source_ids": [i]}
        for i, it in enumerate(items[:MAX_STORIES])
    ]


def to_story(raw: dict, items: list, category: str) -> dict | None:
    sources = [items[i] for i in raw["source_ids"] if 0 <= i < len(items)]
    if not sources:
        return None
    return {
        "category": category,
        "headline": raw["headline"],
        "summary": raw["summary"],
        "tags": raw["tags"][:3],
        "published": min(s["published"] for s in sources),
        "sources": [{"name": s["source"], "url": s["link"]} for s in sources],
    }


def load_json(path: Path, default):
    return json.loads(path.read_text("utf-8")) if path.exists() else default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-ai", action="store_true", help="skip Claude, use raw RSS titles")
    args = parser.parse_args()

    now = datetime.now(timezone.utc)
    today = now.astimezone(TZ).date().isoformat()
    categories = load_json(FEEDS_FILE, {})
    seen = load_json(SEEN_FILE, {})
    client = None if args.no_ai else anthropic.Anthropic()

    new_stories = []
    for key, cat in categories.items():
        print(f"[{cat['label']}]")
        items = collect_candidates(cat["feeds"], seen, now)
        if not items:
            continue
        try:
            raw = no_ai_stories(items) if args.no_ai else summarize(client, cat["label"], items)
        except anthropic.APIError as e:
            print(f"  ! Claude API error for {cat['label']}: {e}", file=sys.stderr)
            continue  # leave these items unseen so tomorrow's run can retry them
        new_stories += [s for s in (to_story(r, items, key) for r in raw) if s]
        for it in items:  # mark every candidate seen, picked or not
            seen[it["link"]] = today
        print(f"  -> {len(raw)} stories")

    # Append to today's file (a second run on the same day adds, not replaces)
    day_file = DATA_DIR / f"{today}.json"
    day = load_json(day_file, {"date": today, "stories": []})
    day["stories"] += new_stories
    day["updated"] = now.isoformat()
    write_json(day_file, day)

    dates = sorted({p.stem for p in DATA_DIR.glob("????-??-??.json")}, reverse=True)
    write_json(DATA_DIR / "index.json", {"dates": dates, "categories": {k: c["label"] for k, c in categories.items()}})

    if not args.no_ai:  # test runs must not hide articles from the real run
        keep_after = (now - timedelta(days=SEEN_RETENTION_DAYS)).astimezone(TZ).date().isoformat()
        write_json(SEEN_FILE, {url: d for url, d in seen.items() if d >= keep_after})
    print(f"Done: {len(new_stories)} new stories -> {day_file.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
