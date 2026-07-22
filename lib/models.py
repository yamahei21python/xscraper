"""Pydantic データモデル — Tweet 正規化・パース"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class Media(BaseModel):
    """メディア情報"""
    type: Optional[str] = None  # photo, video, animated_gif
    url: Optional[str] = None


MAX_QUOTE_DEPTH = 5


class QuotedTweet(BaseModel):
    """引用先ツイート情報 (再帰対応)"""
    tweet_id: str = Field(alias="id")
    text: str
    author_handle: str = ""
    url: Optional[str] = None
    created_at: Optional[datetime] = None
    like_count: int = 0
    retweet_count: int = 0
    media_urls: List[str] = Field(default_factory=list)
    quoted_tweet: Optional["QuotedTweet"] = None  # 再帰: 引用の引用

    model_config = {"populate_by_name": True}

    def build_quote_text(self) -> str:
        """再帰的に引用を [引用: @handle "text"] 形式で結合"""
        base = f'[引用: @{self.author_handle} "{self.text}"]'
        if self.quoted_tweet:
            inner = self.quoted_tweet.build_quote_text()
            return base.replace("]", f" {inner}]")
        return base

    @classmethod
    def from_apify_quoted(cls, qt: dict, depth: int = 0) -> Optional["QuotedTweet"]:
        """再帰的に引用ツイートをパース"""
        if not qt or depth >= MAX_QUOTE_DEPTH:
            return None
        author = qt.get("author") or {}
        handle = (author.get("userName") or author.get("username") or "").lstrip("@")
        tid = str(qt.get("id", ""))
        url = qt.get("url") or f"https://x.com/{handle}/status/{tid}"
        created = _parse_twitter_time(qt.get("createdAt") or qt.get("created_at", ""))
        media_urls = []
        for m in qt.get("media") or []:
            if isinstance(m, dict):
                u = m.get("url") or m.get("mediaUrl") or ""
                if u:
                    media_urls.append(u)

        # 再帰: 引用ツイート自身が引用を持っているか
        inner_raw = qt.get("quoted_tweet") or qt.get("quotedTweet")
        inner = cls.from_apify_quoted(inner_raw, depth + 1) if inner_raw else None

        return cls(
            id=tid,
            text=qt.get("text", ""),
            author_handle=handle,
            url=url,
            created_at=created,
            like_count=int(qt.get("likeCount", 0)),
            retweet_count=int(qt.get("retweetCount", 0)),
            media_urls=media_urls,
            quoted_tweet=inner,
        )


# Pydantic v2: 自己参照解決
QuotedTweet.model_rebuild()


class Tweet(BaseModel):
    """正規化されたツイートモデル (最低限必須フィールド)"""

    # === 必須 ===
    tweet_id: str = Field(alias="id")
    created_at: datetime
    text: str
    author_handle: str

    # === 任意（集計） ===
    reply_count: int = 0
    retweet_count: int = 0
    like_count: int = 0
    quote_count: int = 0
    view_count: int = 0

    # === 任意（メタ） ===
    url: Optional[str] = None
    lang: Optional[str] = None
    is_reply: bool = False
    is_quote: bool = False
    is_retweet: bool = False
    is_note_tweet: bool = False
    bookmark_count: int = 0

    # === 会話・スレッド ===
    conversation_id: Optional[str] = None

    # === 引用ツイート ===
    quoted_tweet: Optional[QuotedTweet] = None

    # === RT元ツイート ===
    retweeted_tweet: Optional[QuotedTweet] = None

    # === 返信先ツイート ===
    reply_to_tweet: Optional[QuotedTweet] = None

    # === 任意（メディア・メンション） ===
    media_urls: List[str] = Field(default_factory=list)
    hashtags: List[str] = Field(default_factory=list)
    mentions: List[str] = Field(default_factory=list)

    # === 記事本文（ツイート内URLから抽出） ===
    articles: List[Dict[str, Any]] = Field(default_factory=list)

    # === raw（元データ保持） ===
    raw: Optional[Dict[str, Any]] = None

    model_config = {"populate_by_name": True}

    @property
    def is_self_reply(self) -> bool:
        """自分自身へのリプライ（スレッド投稿）か"""
        return False  # inReplyToScreenName が Apify から返らないため保留

    def display_text(self) -> str:
        """表示用テキスト: 引用/RTを埋め込む"""
        result = self.text
        if self.quoted_tweet:
            quoted_part = self.quoted_tweet.build_quote_text()
            result = f"{result} {quoted_part}"
        if self.retweeted_tweet:
            # RT元は本文が同じなので @handle だけ表示
            rt_part = f"[RT元: @{self.retweeted_tweet.author_handle}]"
            result = f"{result} {rt_part}"
        if self.reply_to_tweet:
            result = f"{result} [返信先: @{self.reply_to_tweet.author_handle}]"
        return result

    @classmethod
    def from_apify_row(cls, row: dict) -> "Tweet":
        """Apify X Tweet Scraper の生JSON行から Tweet を生成"""
        author = row.get("author") or {}

        # created_at パース (複数フォーマット対応)
        created_raw = row.get("createdAt") or row.get("created_at", "")
        created_dt = _parse_twitter_time(created_raw)

        # URL 生成
        author_handle = (author.get("userName") or author.get("username") or "").lstrip("@")
        tid = str(row.get("id", ""))
        url = row.get("url") or f"https://x.com/{author_handle}/status/{tid}"

        # メディアURL抽出
        media_urls = []
        for m in row.get("media") or []:
            if isinstance(m, dict):
                u = m.get("url") or m.get("media_url_https") or ""
                if u:
                    media_urls.append(u)

        # ハッシュタグ・メンション
        hashtags = [h for h in (row.get("hashtags") or []) if h]
        mentions = [m for m in (row.get("mentions") or []) if m]

        # text 取得: fullText (xquik) / text (scrapesmith, 全文)
        text = (
            row.get("fullText")
            or row.get("full_text")
            or (row.get("noteTweet") or {}).get("text")
            or row.get("text", "")
        )

        # RT判定 + 元ユーザー抽出
        is_retweet = bool(row.get("isRetweet", False))
        rt_author: Optional[str] = None
        rt_text = text
        if text.strip().startswith("RT @"):
            is_retweet = True
            rest = text.strip()[3:]  # "RT " 除去
            if ":" in rest:
                rt_author, rt_text = rest.split(":", 1)
                rt_author = rt_author.strip().lstrip("@")
                rt_text = rt_text.strip()
        # RT本文: 元の本文だけに
        if is_retweet:
            text = rt_text

        # RT元ツイート情報（引用と同じ構造で表示）
        retweeted: Optional[QuotedTweet] = None
        if is_retweet and rt_author:
            retweeted = QuotedTweet(
                id="",
                text=rt_text,
                author_handle=rt_author,
                url=f"https://x.com/{rt_author}/status/",
            )

        # リプライ先ユーザー抽出
        is_reply = bool(row.get("isReply") or row.get("is_reply", False))
        reply_to_user = (row.get("replyToUser") or "").lstrip("@")
        conv_id = str(row.get("conversationId") or "")

        # 返信先情報（引用/RTと同じ構造）
        reply_to_tweet: Optional[QuotedTweet] = None
        if is_reply and reply_to_user:
            reply_to_tweet = QuotedTweet(
                id=conv_id,
                text="",
                author_handle=reply_to_user,
                url=f"https://x.com/{reply_to_user}/status/{conv_id}" if conv_id else f"https://x.com/{reply_to_user}/status/",
            )

        # 引用ツイート (再帰)
        quoted = QuotedTweet.from_apify_quoted(row.get("quoted_tweet") or row.get("quotedTweet"), depth=0)

        return cls(
            id=tid,
            created_at=created_dt,
            text=text,
            author_handle=author_handle,
            reply_count=int(row.get("replyCount") or row.get("reply_count", 0)),
            retweet_count=int(row.get("retweetCount") or row.get("retweet_count", 0)),
            like_count=int(row.get("likeCount") or row.get("like_count", 0)),
            quote_count=int(row.get("quoteCount") or row.get("quote_count", 0)),
            view_count=int(row.get("viewCount") or row.get("view_count", 0)),
            bookmark_count=int(row.get("bookmarkCount") or row.get("bookmark_count", 0)),
            url=url,
            lang=row.get("lang"),
            is_reply=is_reply,
            is_quote=bool(row.get("isQuote") or row.get("isQuoteStatus") or row.get("is_quote_status", False)),
            is_retweet=is_retweet,
            is_note_tweet=bool(row.get("isNoteTweet") or row.get("is_note_tweet", False)),
            conversation_id=conv_id,
            quoted_tweet=quoted,
            retweeted_tweet=retweeted,
            reply_to_tweet=reply_to_tweet,
            media_urls=media_urls,
            hashtags=hashtags,
            mentions=mentions,
            raw=row,
        )


def _parse_twitter_time(s: str) -> datetime:
    """X/Twitter 時刻文字列を UTC-aware datetime にパース"""
    if not s:
        return _utc_now()

    # ISO8601: "2026-07-21T12:34:56.000Z"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return _ensure_utc(dt)
    except (ValueError, TypeError):
        pass

    # Twitter native: "Sun Mar 15 12:00:00 +0000 2026"
    try:
        dt = datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y")
        return _ensure_utc(dt)
    except (ValueError, TypeError):
        pass

    # Twitter native (no tz): "Sun Mar 15 12:00:00 2026"
    try:
        dt = datetime.strptime(s, "%a %b %d %H:%M:%S %Y")
        return dt.replace(tzinfo=UTC)
    except (ValueError, TypeError):
        pass

    # try ISO 8601 compact: "2026-07-21 12:34:56"
    try:
        dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        return dt.replace(tzinfo=UTC)
    except (ValueError, TypeError):
        pass

    return _utc_now()


# UTC timezone オブジェクト
from datetime import timezone as _tz
UTC = _tz.utc


def _ensure_utc(dt: datetime) -> datetime:
    """datetime が tz-aware なら UTC 変換、naive なら UTC を付与"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _utc_now() -> datetime:
    return datetime.now(UTC)
