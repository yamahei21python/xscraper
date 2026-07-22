"""記事本文取得 — URL抽出 → t.co解決 → trafilatura抽出"""

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Optional

import requests
import trafilatura
from pydantic import BaseModel

from .colorful_tenacity import print_step, print_ok, print_warn, print_err

REQUEST_TIMEOUT = 10  # 1URLあたりのタイムアウト(秒)
MAX_WORKERS = 5       # 並列取得数


class Article(BaseModel):
    """抽出された記事"""
    url: str
    title: Optional[str] = None
    text: Optional[str] = None
    site_name: Optional[str] = None
    published_at: Optional[str] = None
    status: str = "success"  # success / failed
    error: Optional[str] = None


def extract_urls(text: str) -> List[str]:
    """ツイート本文から URL を抽出（t.co以外も含む）"""
    urls = re.findall(r"https?://[^\s]+", text)
    # 重複除去（出現順維持）
    seen = set()
    return [u for u in urls if u not in seen and not seen.add(u)]


def resolve_url(url: str) -> str:
    """短縮URLをリダイレクト追跡で展開"""
    try:
        r = requests.head(url, allow_redirects=True, timeout=REQUEST_TIMEOUT,
                          headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
        return r.url
    except requests.RequestException:
        return url  # 展開失敗時は元URL維持


def fetch_one(url: str) -> Article:
    """1URLの記事本文を取得"""
    # t.co 展開
    resolved = resolve_url(url)

    # requests で HTML 取得
    try:
        resp = requests.get(
            resolved,
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
        )
        resp.raise_for_status()
        html = resp.text
    except requests.RequestException as e:
        return Article(url=url, status="failed", error=f"http_{e}")

    if not html:
        return Article(url=url, status="failed", error="empty_response")

    # trafilatura で本文抽出
    try:
        result = trafilatura.extract(
            html,
            include_formatting=False,
            include_links=False,
            include_images=False,
            include_tables=False,
            output_format="json",
        )
    except Exception as e:
        return Article(url=url, status="failed", error=f"extract_error: {e}")

    if not result:
        return Article(url=url, status="failed", error="no_content")

    # trafilatura JSON パース
    try:
        data = json.loads(result)
    except json.JSONDecodeError:
        return Article(url=url, status="failed", error="parse_error")

    return Article(
        url=url,
        title=data.get("title"),
        text=data.get("text"),
        site_name=data.get("sitename"),
        published_at=data.get("date"),
        status="success",
    )


def fetch_articles(urls: List[str]) -> List[Article]:
    """複数URLから並列で記事取得"""
    if not urls:
        return []

    print_step("Articles", f"{len(urls)}件のURLを記事抽出中...", "📄")

    articles: List[Article] = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futmap = {ex.submit(fetch_one, u): u for u in urls}
        for fut in as_completed(futmap):
            url = futmap[fut]
            try:
                a = fut.result()
                articles.append(a)
                if a.status == "success":
                    print_ok(f"  記事取得成功: {a.title or url[:50]}")
                else:
                    print_warn(f"  記事取得失敗: {url[:50]} → {a.error}")
            except Exception as e:
                articles.append(Article(url=url, status="failed", error=str(e)))
                print_warn(f"  記事取得例外: {url[:50]} → {e}")

    return articles
