# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "feedparser>=6.0.14",
#     "httpx>=0.28.0",
#     "trafilatura>=2.0.0",
# ]
# ///

import hashlib
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import feedparser
import httpx
import trafilatura

DB_PATH = Path("data/feeds.db")

FEEDS: dict[str, str] = {
    "Shreya Shankar": "https://shreya360.substack.com/feed",
    "Melanie Mitchell": "https://aiguide.substack.com/feed",
    "Nathan Lambert": "https://www.interconnects.ai/feed",
    "Hamel Husain": "https://hamel.dev/index.xml",
    "Avi Chawla": "https://blog.dailydoseofds.com/feed",
    "Paul Roetzer": "https://www.marketingaiinstitute.com/blog/rss.xml",
    "Philipp Schmid": "https://www.philschmid.de/rss",
    "Cassie Kozyrkov": "https://decision.substack.com/feed",
    "Santiago Valdarrama": "https://medium.com/feed/@svpino",
    "Ethan Mollick": "https://www.oneusefulthing.org/feed",
    "Sebastian Raschka": "https://magazine.sebastianraschka.com/feed",
    # Andrew Ng / The Batch: the old https://www.deeplearning.ai/the-batch/feed/ now
    # returns 404 (the site migrated and no longer publishes an RSS feed).
    # "Andrew Ng": "https://www.deeplearning.ai/the-batch/feed/",
    "Fei-Fei Li": "https://drfeifei.substack.com/feed",
    "Jay Alammar": "https://jalammar.github.io/feed.xml",
    "Harrison Chase": "https://blog.langchain.dev/rss/",
    "Chip Huyen": "https://huyenchip.com/feed.xml",
    "Maarten Grootendorst": "https://newsletter.maartengrootendorst.com/feed",
    "Alex Xu": "https://blog.bytebytego.com/feed",
    "Sarah Guo": "https://saranormous.substack.com/feed",
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PersonalRSSArchiver/1.0)"
}


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS posts (
            id TEXT PRIMARY KEY,
            author TEXT NOT NULL,
            feed_url TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL UNIQUE,
            published_at TEXT,
            fetched_at TEXT NOT NULL,
            summary TEXT,
            full_text TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_posts_author ON posts(author);
        CREATE INDEX IF NOT EXISTS idx_posts_published ON posts(published_at DESC);

        CREATE VIRTUAL TABLE IF NOT EXISTS posts_fts USING fts5(
            title,
            author,
            full_text,
            content='posts',
            content_rowid='rowid'
        );

        CREATE TRIGGER IF NOT EXISTS posts_ai AFTER INSERT ON posts BEGIN
            INSERT INTO posts_fts(rowid, title, author, full_text)
            VALUES (new.rowid, new.title, new.author, new.full_text);
        END;
        """
    )


def entry_id(entry: dict, link: str) -> str:
    raw = entry.get("id") or link or entry.get("title", "")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def parse_published(entry: dict) -> str | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed:
        return datetime.fromtimestamp(time.mktime(parsed), tz=timezone.utc).isoformat()
    return entry.get("published") or entry.get("updated")


def extract_feed_content(entry: dict) -> str:
    if "content" in entry and entry["content"]:
        return "\n".join(c.get("value", "") for c in entry["content"])
    return entry.get("summary", "") or ""


def fetch_full_text(client: httpx.Client, url: str, fallback_html: str) -> str:
    # Substack and full-text feeds often include complete HTML in the RSS payload
    clean_from_feed = trafilatura.extract(
        fallback_html, include_links=True, include_formatting=True
    )
    if clean_from_feed and len(clean_from_feed) > 800:
        return clean_from_feed

    try:
        resp = client.get(url, follow_redirects=True)
        resp.raise_for_status()
        extracted = trafilatura.extract(
            resp.text, include_links=True, include_formatting=True
        )
        if extracted:
            return extracted
    except Exception as exc:
        print(f"  [warn] full-text fetch failed for {url}: {exc}")

    return clean_from_feed or fallback_html


def collect() -> int:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    init_db(conn)

    inserted = 0
    now_iso = datetime.now(timezone.utc).isoformat()

    with httpx.Client(headers=HEADERS, timeout=20.0) as client:
        for author, feed_url in FEEDS.items():
            print(f"Checking {author} ({feed_url})...")
            try:
                resp = client.get(feed_url, follow_redirects=True)
                resp.raise_for_status()
                parsed = feedparser.parse(resp.text)
            except Exception as exc:
                print(f"  [error] failed feed {feed_url}: {exc}")
                continue

            for entry in parsed.entries:
                link = (entry.get("link") or "").strip()
                if not link:
                    continue

                pid = entry_id(entry, link)
                exists = conn.execute(
                    "SELECT 1 FROM posts WHERE id = ? OR url = ?", (pid, link)
                ).fetchone()
                if exists:
                    continue

                raw_html = extract_feed_content(entry)
                full_text = fetch_full_text(client, link, raw_html)
                summary = (
                    trafilatura.extract(entry.get("summary", ""))
                    or entry.get("summary", "")
                )[:1000]

                conn.execute(
                    """
                    INSERT OR IGNORE INTO posts
                        (id, author, feed_url, title, url, published_at, fetched_at, summary, full_text)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        author,
                        feed_url,
                        (entry.get("title") or "Untitled").strip(),
                        link,
                        parse_published(entry),
                        now_iso,
                        summary,
                        full_text,
                    ),
                )
                inserted += 1
                print(f"  + Saved: {entry.get('title', link)}")

    conn.commit()
    conn.execute("VACUUM;")
    conn.close()
    print(f"Done. Added {inserted} new posts.")
    return inserted


if __name__ == "__main__":
    collect()
