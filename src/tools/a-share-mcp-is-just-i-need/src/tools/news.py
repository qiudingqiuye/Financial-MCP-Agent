"""News crawling tools for the MCP server."""
import html
import logging
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from typing import List
from urllib.parse import quote, unquote, urljoin, urlparse, parse_qs

import httpx
from mcp.server.fastmcp import FastMCP
from src.services.tool_runner import run_tool_with_handling

logger = logging.getLogger(__name__)


class ParagraphParser(HTMLParser):
    """Small HTML parser that extracts readable paragraph text."""

    def __init__(self):
        super().__init__()
        self._in_paragraph = False
        self._current: List[str] = []
        self.paragraphs: List[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "p":
            self._in_paragraph = True
            self._current = []

    def handle_endtag(self, tag):
        if tag.lower() == "p" and self._in_paragraph:
            text = clean_text("".join(self._current))
            if len(text) >= 25:
                self.paragraphs.append(text)
            self._in_paragraph = False
            self._current = []

    def handle_data(self, data):
        if self._in_paragraph:
            self._current.append(data)


def clean_text(value: str) -> str:
    value = re.sub(r"<script[\s\S]*?</script>", " ", value, flags=re.I)
    value = re.sub(r"<style[\s\S]*?</style>", " ", value, flags=re.I)
    value = re.sub(r"<[^>]+>", " ", value)
    value = html.unescape(value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize_baidu_link(href: str) -> str:
    if not href:
        return ""
    href = html.unescape(href.strip())
    if href.startswith("//"):
        href = "https:" + href
    if href.startswith("/"):
        href = urljoin("https://www.baidu.com", href)
    parsed = urlparse(href)
    if parsed.netloc.endswith("baidu.com") and parsed.path == "/link":
        values = parse_qs(parsed.query).get("url")
        if values:
            return unquote(values[0])
    return href


def extract_search_results(page_html: str, top_k: int) -> list[dict]:
    candidates = []
    seen = set()

    # Baidu/Baidu News commonly renders news titles as h3 links.
    h3_blocks = re.findall(r"<h3[\s\S]*?</h3>", page_html, flags=re.I)
    for block in h3_blocks:
        link_match = re.search(r"<a[^>]+href=[\"']([^\"']+)[\"'][^>]*>([\s\S]*?)</a>", block, flags=re.I)
        if not link_match:
            continue
        href, title_html = link_match.groups()
        title = clean_text(title_html)
        if len(title) < 4:
            continue
        if any(skip in title for skip in ("百度百科", "官方网站", "移动官网", "登录", "图片")):
            continue
        url = normalize_baidu_link(href)
        key = (title, url)
        if key in seen:
            continue
        seen.add(key)
        candidates.append({"title": title, "url": url, "summary": ""})
        if len(candidates) >= top_k:
            return candidates

    # Fallback: inspect all anchors when h3 extraction is insufficient.
    for href, title_html in re.findall(r"<a[^>]+href=[\"']([^\"']+)[\"'][^>]*>([\s\S]*?)</a>", page_html, flags=re.I):
        title = clean_text(title_html)
        if len(title) < 8 or len(title) > 120:
            continue
        if any(skip in title for skip in ("百度", "登录", "图片", "视频", "地图", "贴吧")):
            continue
        url = normalize_baidu_link(href)
        key = (title, url)
        if key in seen:
            continue
        seen.add(key)
        candidates.append({"title": title, "url": url, "summary": ""})
        if len(candidates) >= top_k:
            break

    return candidates


def extract_rss_results(feed_xml: str, top_k: int) -> list[dict]:
    results = []
    try:
        root = ET.fromstring(feed_xml)
    except ET.ParseError as exc:
        logger.warning("Failed to parse news RSS feed: %s", exc)
        return results

    for item in root.findall(".//channel/item"):
        title = clean_text(item.findtext("title") or "")
        link = html.unescape(item.findtext("link") or "").strip()
        published = clean_text(item.findtext("pubDate") or "")
        description = clean_text(item.findtext("description") or "")
        if not title:
            continue
        results.append(
            {
                "title": title,
                "url": link,
                "summary": description[:500],
                "published": published,
            }
        )
        if len(results) >= top_k:
            break
    return results


def fetch_article_excerpt(client: httpx.Client, url: str, max_chars: int = 600) -> str:
    if not url or not url.startswith(("http://", "https://")):
        return ""
    try:
        response = client.get(url, timeout=8, follow_redirects=True)
        response.raise_for_status()
    except Exception as exc:
        logger.warning("Failed to fetch article content from %s: %s", url, exc)
        return ""

    parser = ParagraphParser()
    try:
        parser.feed(response.text)
    except Exception as exc:
        logger.warning("Failed to parse article content from %s: %s", url, exc)
        return ""

    text = clean_text(" ".join(parser.paragraphs))
    return text[:max_chars]


def crawl_news_impl(query: str, top_k: int = 5) -> str:
    query = (query or "").strip()
    if not query:
        raise ValueError("query cannot be empty")
    top_k = max(1, min(int(top_k or 5), 10))

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    rss_url = f"https://news.google.com/rss/search?q={quote(query)}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
    html_search_urls = [
        ("Baidu News search", f"https://www.baidu.com/s?tn=news&wd={quote(query)}&ie=utf-8"),
        ("Bing News search", f"https://cn.bing.com/news/search?q={quote(query)}&setlang=zh-CN&cc=CN"),
    ]

    with httpx.Client(headers=headers, timeout=12, follow_redirects=True) as client:
        results = []
        source_name = ""
        failures = []

        try:
            response = client.get(rss_url)
            response.raise_for_status()
            results = extract_rss_results(response.text, top_k)
            if results:
                source_name = "Google News RSS"
        except Exception as exc:
            failures.append(f"Google News RSS: {exc}")

        for candidate_source, search_url in ([] if results else html_search_urls):
            try:
                response = client.get(search_url)
                response.raise_for_status()
                page_text = response.text
            except Exception as exc:
                failures.append(f"{candidate_source}: {exc}")
                continue

            if candidate_source.startswith("Baidu") and ("百度安全验证" in page_text or "安全验证" in page_text):
                failures.append(f"{candidate_source}: security verification page")
                continue

            results = extract_search_results(page_text, top_k)
            if results:
                source_name = candidate_source
                break
            failures.append(f"{candidate_source}: no parseable results")

        if not results:
            return "No news search results were found. " + " | ".join(failures)

        lines = [
            f"News search results for: {query}",
            f"Data source: {source_name} crawled at runtime. If article text is unavailable, only title/link is returned.",
            "",
        ]
        for index, item in enumerate(results, 1):
            excerpt = item.get("summary") or fetch_article_excerpt(client, item["url"])
            lines.append(f"## {index}. {item['title']}")
            lines.append(f"- Source: {source_name}")
            lines.append(f"- URL: {item['url'] or 'N/A'}")
            if item.get("published"):
                lines.append(f"- Published: {item['published']}")
            if excerpt:
                lines.append(f"- Article excerpt: {excerpt}")
            else:
                lines.append("- Article excerpt: unavailable")
            lines.append("")

        return "\n".join(lines).strip()


def register_news_tools(app: FastMCP):
    """Register news crawling tools with the MCP app."""

    @app.tool()
    def crawl_news(query: str, top_k: int = 5) -> str:
        """
        Crawls recent Chinese news search results for a company or stock topic.

        Args:
            query: Search query, such as company name plus stock code.
            top_k: Number of news results to return, 1-10.

        Returns:
            Markdown text containing news titles, links, and article excerpts when available.
        """
        logger.info("Tool 'crawl_news' called query=%s, top_k=%s", query, top_k)
        return run_tool_with_handling(
            lambda: crawl_news_impl(query=query, top_k=top_k),
            context=f"crawl_news:{query}",
        )
