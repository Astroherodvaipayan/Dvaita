#!/usr/bin/env python3
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://dvaitavedanta.in"
OUTPUT_JSON = "dvaita_full.json"
RAW_HTML_DIR = "raw_html"
REQUEST_DELAY_SECONDS = 2.0

SECTION_KEYWORDS = [
    "सूत्रप्रस्थानम्",
    "श्रीमद्भगवद्गीताप्रस्थानम्",
    "श्रुतिप्रस्थानम्",
    "इतिहासप्रस्थानम्",
    "पुराणप्रस्थानम्",
    "उपनिषत्प्रस्थानम्",
    "दशप्रकरणानि",
    "न्यायसुधा",
    "व्यासतीर्थ",
]

SECTION_LOOKUP = {key.replace(" ", ""): key for key in SECTION_KEYWORDS}
HEADER_TAGS = ["h1", "h2", "h3", "h4", "h5", "h6", "strong", "b"]
NUM_PREFIX_RE = re.compile(r"^\s*([0-9०-९]+[.)])\s*(.+)?$")


def clean_text(text):
    return re.sub(r"\s+", " ", text or "").strip()


def normalize_title(title):
    return re.sub(r"^\s*[0-9०-९]+[.)]\s*", "", title or "").strip()


def match_section(text):
    normalized = re.sub(r"\s+", "", text or "")
    for key, value in SECTION_LOOKUP.items():
        if key in normalized:
            return value
    return None


def parse_numbered_title(text):
    match = NUM_PREFIX_RE.match(text or "")
    if not match:
        return None, text
    return match.group(1), (match.group(2) or "").strip()


def is_section_header(tag):
    if tag.name not in HEADER_TAGS:
        return False
    return bool(match_section(clean_text(tag.get_text(" ", strip=True))))


def ensure_dir(path):
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)


def url_to_filename(url):
    parsed = urlparse(url)
    path = parsed.path.strip("/") or "index"
    safe = re.sub(r"[^a-zA-Z0-9]+", "_", path).strip("_") or "page"
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
    return f"{safe}_{digest}.html"


def save_raw_html(url, html):
    ensure_dir(RAW_HTML_DIR)
    filename = url_to_filename(url)
    path = os.path.join(RAW_HTML_DIR, filename)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(html)
    return path


def throttle(last_request_at):
    if last_request_at[0] is None:
        return
    elapsed = time.time() - last_request_at[0]
    if elapsed < REQUEST_DELAY_SECONDS:
        time.sleep(REQUEST_DELAY_SECONDS - elapsed)


def fetch_html(session, url, last_request_at):
    throttle(last_request_at)
    try:
        response = session.get(url, timeout=30)
    except requests.RequestException as exc:
        print(f"Request failed: {url} ({exc})", file=sys.stderr)
        return None
    last_request_at[0] = time.time()
    if response.encoding is None:
        response.encoding = "utf-8"
    if response.status_code != 200:
        print(f"Non-200 response: {url} ({response.status_code})", file=sys.stderr)
    html = response.text or ""
    save_raw_html(url, html)
    return html


def parse_grantha_item(tag):
    if tag is None:
        return None
    if tag.name == "p" and tag.find_parent("li"):
        return None
    text = clean_text(tag.get_text(" ", strip=True))
    if not text:
        return None
    anchor = tag.find("a", href=True)
    prefix, remainder = parse_numbered_title(text)
    has_number = prefix is not None
    if not has_number and not anchor:
        return None
    anchor_text = clean_text(anchor.get_text(" ", strip=True)) if anchor else ""
    if has_number:
        title_body = remainder or anchor_text or text
        title = clean_text(f"{prefix} {title_body}")
    else:
        title = anchor_text or text
    url = urljoin(BASE_URL, anchor["href"]) if anchor else ""
    return {"title": title, "url": url}


def collect_section_items(section_tag):
    items = []
    seen = set()
    for element in section_tag.next_elements:
        if getattr(element, "name", None) in HEADER_TAGS and is_section_header(element):
            break
        if getattr(element, "name", None) in ("li", "p"):
            if id(element) in seen:
                continue
            seen.add(id(element))
            item = parse_grantha_item(element)
            if item:
                items.append(item)
    return items


def extract_main_text(soup):
    container = soup.select_one("#content")
    if container is None:
        for selector in ("article", "main", "div.content", "div#main", "div#primary", "div.entry-content"):
            container = soup.select_one(selector)
            if container is not None:
                break
    if container is None:
        container = soup.body or soup
    for tag in container.select("nav, footer, header, aside, script, style, noscript"):
        tag.decompose()
    parts = []
    for el in container.find_all(["p", "pre"]):
        text = clean_text(el.get_text(" ", strip=True))
        if text:
            parts.append(text)
    if not parts:
        text = clean_text(container.get_text(" ", strip=True))
        if text:
            parts.append(text)
    return "\n".join(parts).strip()


def main():
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
            )
        }
    )
    last_request_at = [None]

    homepage_html = fetch_html(session, BASE_URL, last_request_at)
    if not homepage_html:
        print("Failed to fetch homepage.", file=sys.stderr)
        return 1
    soup = BeautifulSoup(homepage_html, "lxml")

    section_headers = []
    for tag in soup.find_all(HEADER_TAGS):
        section_name = match_section(clean_text(tag.get_text(" ", strip=True)))
        if section_name:
            section_headers.append((tag, section_name))

    sections = []
    grantha_cache = {}
    total_words = 0

    for header_tag, section_name in section_headers:
        grantha_items = collect_section_items(header_tag)
        if not grantha_items:
            continue
        granthas = []
        seen = set()
        for item in grantha_items:
            title = item["title"]
            url = item["url"]
            key = (title, url)
            if key in seen:
                continue
            seen.add(key)
            content = ""
            preview = ""
            words = 0
            if url:
                if url in grantha_cache:
                    content, preview, words = grantha_cache[url]
                else:
                    page_html = fetch_html(session, url, last_request_at)
                    if page_html:
                        page_soup = BeautifulSoup(page_html, "lxml")
                        content = extract_main_text(page_soup)
                        preview = content[:200]
                        words = len(content.split())
                        grantha_cache[url] = (content, preview, words)
                    else:
                        grantha_cache[url] = ("", "", 0)
            granthas.append(
                {
                    "title": title,
                    "url": url,
                    "content": content,
                    "preview": preview,
                    "words": words,
                }
            )
            total_words += words
        sections.append({"name": section_name, "granthas": granthas})

    total_granthas = sum(len(section["granthas"]) for section in sections)
    authors_works = {}
    for section in sections:
        for grantha in section["granthas"]:
            normalized = normalize_title(grantha["title"])
            if not normalized:
                continue
            authors_works.setdefault(normalized, []).append(
                {
                    "section": section["name"],
                    "title": grantha["title"],
                    "url": grantha["url"],
                    "words": grantha["words"],
                }
            )

    payload = {
        "site": "dvaitavedanta.in",
        "scraped_at": datetime.now(timezone.utc).isoformat(),
        "sections": sections,
        "total_granthas": total_granthas,
        "authors_works": authors_works,
    }

    with open(OUTPUT_JSON, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    with open(OUTPUT_JSON, "r", encoding="utf-8") as handle:
        json.load(handle)

    total_words_k = total_words / 1000
    print(
        f"Scraped {len(sections)} sections, {total_granthas} granthas, "
        f"{total_words_k:.1f}k words total"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
