"""Add newly published Naver Blog posts to the existing static home page."""

import argparse
import html
import json
import re
from datetime import date
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen
from xml.etree import ElementTree

FEED = "https://rss.blog.naver.com/kcdh777.xml"
BLOG_ID = "kcdh777"
ANCHOR = '<main><h2>건설업 실무 글</h2>'
STATE_FILE = Path(".github/naver-rss-state.json")


class DescriptionText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignored = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.ignored += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.ignored:
            self.ignored -= 1

    def handle_data(self, text):
        if not self.ignored:
            self.parts.append(text)


def post_id(link):
    parsed = urlparse(link.strip())
    if parsed.hostname not in {"blog.naver.com", "m.blog.naver.com"}:
        return None
    parts = parsed.path.strip("/").split("/")
    if len(parts) == 2 and parts[0].lower() == BLOG_ID and parts[1].isdigit():
        return parts[1]
    query = parse_qs(parsed.query)
    log_no = query.get("logNo", [""])[0]
    if parsed.path == "/PostView.naver" and query.get("blogId", [""])[0].lower() == BLOG_ID and log_no.isdigit():
        return log_no
    return None


def description_summary(raw):
    parser = DescriptionText()
    parser.feed(raw or "")
    value = " ".join(" ".join(parser.parts).split())
    return value[:120].rstrip() + ("…" if len(value) > 120 else "")


def fetch_feed():
    request = Request(FEED, headers={"User-Agent": "JbidBlogFeedSync/1.0"})
    with urlopen(request, timeout=30) as response:
        return response.read(5_000_000)


def parse_feed(payload):
    root = ElementTree.fromstring(payload)
    entries = {}
    for item in root.findall("./channel/item"):
        log_no = post_id(item.findtext("link", ""))
        title = " ".join(item.findtext("title", "").split())
        if not log_no or not title:
            continue
        published = parsedate_to_datetime(item.findtext("pubDate", ""))
        if not published or published.tzinfo is None:
            raise ValueError(f"Missing time zone for post {log_no}")
        entries[log_no] = {
            "id": log_no,
            "title": title,
            "summary": description_summary(item.findtext("description", "")),
            "timestamp": int(published.timestamp()),
        }
    if not entries:
        raise RuntimeError("No posts for the expected blog were found in the RSS feed.")
    return sorted(entries.values(), key=lambda entry: (entry["timestamp"], int(entry["id"])), reverse=True)


def card(entry):
    title = html.escape(entry["title"])
    summary = html.escape(entry["summary"])
    url = f'https://blog.naver.com/{BLOG_ID}/{entry["id"]}'
    paragraph = f"<p>{summary}</p>" if summary else ""
    return (
        f'  <article class="card"><h3>{title}</h3>{paragraph}'
        f'<a href="{url}">네이버 블로그에서 읽기 →</a></article>\n'
    )


def sync(index_path, state_path, rss, today):
    original = index_path.read_text(encoding="utf-8")
    if original.count(ANCHOR) != 1:
        raise RuntimeError("Expected one blog list heading in index.html.")
    existing = {
        log_no
        for link in re.findall(r'href=["\']([^"\']+)["\']', original)
        if (log_no := post_id(html.unescape(link)))
    }
    if not existing:
        raise RuntimeError("Existing blog links were not found; refusing to overwrite the page.")

    entries = parse_feed(rss)
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        cutoff = int(state["initial_cutoff_timestamp"])
    else:
        dates = [entry["timestamp"] for entry in entries if entry["id"] in existing]
        cutoff = max(dates, default=0)

    additions = [
        entry for entry in entries
        if entry["id"] not in existing and entry["timestamp"] >= cutoff
    ]
    if additions:
        _, _, after = original.partition(ANCHOR)
        if not after.startswith("\n"):
            raise RuntimeError("Unexpected formatting after the blog list heading.")
        updated = original.replace(ANCHOR + "\n", ANCHOR + "\n" + "".join(map(card, additions)), 1)
        index_path.write_text(updated, encoding="utf-8")

    week = today.isocalendar()
    new_state = {
        "initial_cutoff_timestamp": cutoff,
        "last_successful_check_week": f"{week.year}-W{week.week:02d}",
        "last_feed_item_count": len(entries),
        "latest_post_id": entries[0]["id"],
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_text = json.dumps(new_state, ensure_ascii=False, indent=2) + "\n"
    if not state_path.exists() or state_path.read_text(encoding="utf-8") != state_text:
        state_path.write_text(state_text, encoding="utf-8")
    print(f"RSS contained {len(entries)} posts; added {len(additions)} new links.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, default=Path("index.html"))
    parser.add_argument("--state", type=Path, default=STATE_FILE)
    parser.add_argument("--feed-file", type=Path, help="Use a saved RSS XML file for testing.")
    args = parser.parse_args()
    payload = args.feed_file.read_bytes() if args.feed_file else fetch_feed()
    sync(args.index, args.state, payload, date.today())
