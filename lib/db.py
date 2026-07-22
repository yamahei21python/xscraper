"""Database — SQLite保存・全文検索"""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA_PATH = Path(__file__).parent / "schema.sql"

JST = timezone(timedelta(hours=9))


class Database:
    """xscraper SQLite DB 操作クラス"""

    def __init__(self, db_path: str):
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._create_schema()

    # -----------------------------------------------------------
    # Schema
    # -----------------------------------------------------------
    def _create_schema(self):
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        self.conn.executescript(schema)

    def close(self):
        """接続を閉じる"""
        self.conn.close()

    # -----------------------------------------------------------
    # Save — 単体
    # -----------------------------------------------------------
    def save_tweet(
        self, tweet_dict: dict, category: Optional[str] = None, _depth: int = 0
    ) -> bool:
        """1ツイート保存。引用/RT/返信も再帰保存。

        Args:
            tweet_dict: Tweet.model_dump(exclude={'raw'}) の結果。
                        display_text は呼び出し側で付与推奨（省略可）。
            category: ルートカテゴリ名（省略可）
            _depth: 内部再帰深さ（外部からは使わない）

        Returns:
            True=新規INSERT, False=重複SKIP
        """
        if _depth > 30:
            return False  # 安全弁
        tweet_id = str(tweet_dict["tweet_id"])

        # --- created_at: datetime|None → str|None ---
        created = tweet_dict.get("created_at")
        created_str = _fmt_dt(created)

        # --- List[str] → JSON文字列 ---
        hashtags_json = _list_to_json(tweet_dict.get("hashtags"))
        mentions_json = _list_to_json(tweet_dict.get("mentions"))
        media_urls_json = _list_to_json(tweet_dict.get("media_urls"))

        display_text = tweet_dict.get("display_text") or tweet_dict.get("text", "")

        cur = self.conn.execute(
            """INSERT OR IGNORE INTO tweets (
                    id, created_at, author_handle, text, display_text,
                    reply_count, retweet_count, like_count, quote_count,
                    view_count, bookmark_count, url, lang,
                    is_reply, is_quote, is_retweet, is_note_tweet,
                    conversation_id, hashtags, mentions, media_urls
                ) VALUES (?,?,?,?,?, ?,?,?,?,?, ?,?,?,?, ?,?,?,?, ?,?,?)""",
                (
                    tweet_id,
                    created_str,
                    tweet_dict.get("author_handle", ""),
                    tweet_dict.get("text", ""),
                    display_text,
                    tweet_dict.get("reply_count", 0),
                    tweet_dict.get("retweet_count", 0),
                    tweet_dict.get("like_count", 0),
                    tweet_dict.get("quote_count", 0),
                    tweet_dict.get("view_count", 0),
                    tweet_dict.get("bookmark_count", 0),
                    tweet_dict.get("url"),
                    tweet_dict.get("lang"),
                    int(tweet_dict.get("is_reply", False)),
                    int(tweet_dict.get("is_quote", False)),
                    int(tweet_dict.get("is_retweet", False)),
                    int(tweet_dict.get("is_note_tweet", False)),
                    tweet_dict.get("conversation_id"),
                    hashtags_json,
                    mentions_json,
                    media_urls_json,
                ),
            )
        inserted = cur.rowcount > 0
        if inserted:
            # --- articles ---
            for art in tweet_dict.get("articles", []):
                self._insert_article(tweet_id, art)

            # --- tweet_relations + 再帰保存 ---
            rel_map = [
                ("quote", "quoted_tweet"),
                ("retweet", "retweeted_tweet"),
                ("reply", "reply_to_tweet"),
            ]
            for rel_type, key in rel_map:
                related = tweet_dict.get(key)
                if not isinstance(related, dict):
                    continue
                # target_id 解決: 空文字列 → 合成ID (API非対応対策)
                target_id = str(related.get("tweet_id", ""))
                if not target_id:
                    target_id = f"unknown:{tweet_id}:{rel_type}"
                    related = {**related, "tweet_id": target_id}
                self._insert_relation(tweet_id, target_id, rel_type)
                # 再帰保存（models.py側で MAX_QUOTE_DEPTH=5 制限済み）
                self.save_tweet(related, _depth=_depth + 1)

        # 新規・既存問わず毎回実行（複数カテゴリ帰属対応）
        if category:
            self.conn.execute(
                "INSERT OR IGNORE INTO tweet_categories (tweet_id, category) VALUES (?, ?)",
                (tweet_id, category),
            )

        self.conn.commit()
        return inserted

    def save_tweets(
        self, tweet_dicts: List[dict], category: Optional[str] = None
    ) -> int:
        """バッチ保存。成功件数を返す。1件失敗しても残りは継続。"""
        count = 0
        for d in tweet_dicts:
            try:
                if self.save_tweet(d, category=category):
                    count += 1
            except Exception as exc:
                tid = d.get("tweet_id", "?")
                print(f"[warn] save_tweet skipped ({tid}): {exc}")
                continue
        return count

    # -----------------------------------------------------------
    # Internal helpers
    # -----------------------------------------------------------
    def _insert_article(self, tweet_id: str, art: dict):
        """articles テーブルに1行INSERT"""
        self.conn.execute(
            "INSERT OR IGNORE INTO articles (tweet_id, url, title, text) VALUES (?,?,?,?)",
            (
                tweet_id,
                art.get("url", ""),
                art.get("title"),
                art.get("text"),
            ),
        )

    def _insert_relation(self, source_id: str, target_id: str, rel_type: str):
        """tweet_relations に1行INSERT。重複は IGNORE。"""
        self.conn.execute(
            "INSERT OR IGNORE INTO tweet_relations (source_id, target_id, relation_type) VALUES (?,?,?)",
            (source_id, target_id, rel_type),
        )

    # -----------------------------------------------------------
    # Search — FTS5全文検索
    # -----------------------------------------------------------
    def search(
        self, query: str, limit: int = 20, offset: int = 0
    ) -> List[Dict[str, Any]]:
        """FTS5全文検索（trigram）。短いクエリ(1-2文字)はLIKEフォールバック。

        Returns:
            tweetsテーブルの行を dict のリストで返す。
            各 dict のキーはカラム名（id, created_at, ...）。
        """
        if len(query) < 3:
            rows = self.conn.execute(
                """SELECT * FROM tweets
                   WHERE text LIKE ? OR display_text LIKE ?
                   ORDER BY created_at DESC
                   LIMIT ? OFFSET ?""",
                (f"%{query}%", f"%{query}%", limit, offset),
            ).fetchall()
        else:
            # trigram の MATCH はそのまま文字列を渡す
            rows = self.conn.execute(
                """SELECT tweets.* FROM tweets
                   JOIN tweets_fts ON tweets.rowid = tweets_fts.rowid
                   WHERE tweets_fts MATCH ?
                   ORDER BY rank
                   LIMIT ? OFFSET ?""",
                (query, limit, offset),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_by_author(
        self, author_handle: str, limit: int = 20, offset: int = 0
    ) -> List[Dict[str, Any]]:
        """指定アカウントのツイート一覧（大文字小文字区別なし）"""
        rows = self.conn.execute(
            """SELECT * FROM tweets
               WHERE author_handle = ? COLLATE NOCASE
               ORDER BY created_at DESC
               LIMIT ? OFFSET ?""",
            (author_handle, limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_by_category(
        self, category: str, limit: int = 20, offset: int = 0
    ) -> List[Dict[str, Any]]:
        """指定カテゴリのツイート一覧"""
        rows = self.conn.execute(
            """SELECT tweets.* FROM tweets
               JOIN tweet_categories ON tweets.id = tweet_categories.tweet_id
               WHERE tweet_categories.category = ? COLLATE NOCASE
               ORDER BY tweets.created_at DESC
               LIMIT ? OFFSET ?""",
            (category, limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_by_date_jst(
        self,
        date_str: str,
        author_handle: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """指定日（JST）のツイート。author_handle で絞り込み可。

        内部の created_at はUTCなので、JST 0:00〜翌JST 0:00 をUTC範囲に変換して検索。
        """
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=JST)
        except ValueError:
            return []
        start_utc = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        end_utc = (dt + timedelta(days=1)).astimezone(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z"
        )

        if author_handle:
            rows = self.conn.execute(
                """SELECT * FROM tweets
                   WHERE created_at >= ? AND created_at < ?
                     AND author_handle = ? COLLATE NOCASE
                   ORDER BY created_at DESC
                   LIMIT ? OFFSET ?""",
                (start_utc, end_utc, author_handle, limit, offset),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """SELECT * FROM tweets
                   WHERE created_at >= ? AND created_at < ?
                   ORDER BY created_at DESC
                   LIMIT ? OFFSET ?""",
                (start_utc, end_utc, limit, offset),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_by_id(self, tweet_id: str) -> Optional[Dict[str, Any]]:
        """tweet_id で1件取得"""
        row = self.conn.execute(
            "SELECT * FROM tweets WHERE id = ?", (str(tweet_id),)
        ).fetchone()
        return dict(row) if row else None

    def get_related_tweets(self, tweet_id: str) -> List[Dict[str, Any]]:
        """指定ツイートに関連する（引用/RT/返信）ツイート一覧"""
        rows = self.conn.execute(
            """SELECT target_id, relation_type FROM tweet_relations
               WHERE source_id = ?
               UNION
               SELECT source_id, relation_type FROM tweet_relations
               WHERE target_id = ?
               ORDER BY relation_type""",
            (str(tweet_id), str(tweet_id)),
        ).fetchall()
        return [dict(r) for r in rows]

    def count(self) -> int:
        """総ツイート数"""
        row = self.conn.execute("SELECT COUNT(*) AS cnt FROM tweets").fetchone()
        return row["cnt"] if row else 0

    # -----------------------------------------------------------
    # Fetch State（差分取得進捗管理）
    # -----------------------------------------------------------
    def get_fetch_state(self, user_handle: str) -> Optional[str]:
        """指定ユーザーの最終取得時刻を取得。未登録なら None。"""
        row = self.conn.execute(
            "SELECT last_fetched FROM fetch_state WHERE user_handle = ? COLLATE NOCASE",
            (user_handle,),
        ).fetchone()
        return row["last_fetched"] if row else None

    def update_fetch_state(self, user_handle: str, last_fetched: str):
        """最終取得時刻を upsert。status は変更しない（paused を尊重）。"""
        cur = self.conn.execute(
            "UPDATE fetch_state SET last_fetched = ? WHERE user_handle = ?",
            (last_fetched, user_handle),
        )
        if cur.rowcount == 0:
            # 未登録 → INSERT（status はデフォルト active）
            self.conn.execute(
                "INSERT INTO fetch_state (user_handle, last_fetched) VALUES (?, ?)",
                (user_handle, last_fetched),
            )

    def get_active_users(self) -> List[Dict[str, str]]:
        """status='active' の全ユーザーと最終取得時刻。"""
        rows = self.conn.execute(
            "SELECT user_handle, last_fetched FROM fetch_state WHERE status = 'active'"
        ).fetchall()
        return [{"user_handle": r["user_handle"], "last_fetched": r["last_fetched"]} for r in rows]

    def pause_user(self, user_handle: str):
        """ユーザーの取得を一時停止。"""
        self.conn.execute(
            "UPDATE fetch_state SET status = 'paused' WHERE user_handle = ?",
            (user_handle,),
        )

    def seed_fetch_state_from_data(self, user_handles: List[str]):
        """既存DBデータから fetch_state を初期シードする。
        各ユーザーの最新 created_at を last_fetched として設定。未登録のみ。"""
        for user in user_handles:
            row = self.conn.execute(
                "SELECT MAX(created_at) AS latest FROM tweets WHERE author_handle = ? COLLATE NOCASE",
                (user,),
            ).fetchone()
            if row and row["latest"]:
                self.conn.execute(
                    "INSERT OR IGNORE INTO fetch_state (user_handle, last_fetched, status) VALUES (?, ?, 'active')",
                    (user, row["latest"]),
                )


# -----------------------------------------------------------
# Utility
# -----------------------------------------------------------
def _fmt_dt(dt) -> Optional[str]:
    """datetime→ISO文字列。None→None。"""
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return str(dt)


def _list_to_json(val) -> str:
    """list→JSON文字列。None→'[]'。"""
    if val is None:
        return "[]"
    if isinstance(val, list):
        return json.dumps(val, ensure_ascii=False)
    return str(val)
