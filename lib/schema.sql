-- xscraper — SQLite schema
-- Usage: .read schema.sql  or  db.conn.executescript(schema)

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ============================================================
-- tweets: 正規化ツイート（全タイプ統一）
-- ============================================================
CREATE TABLE IF NOT EXISTS tweets (
    id              TEXT PRIMARY KEY,         -- Xのtweet_id (文字列)
    created_at      TEXT,                     -- ISO 8601 UTC (QuotedTweetはNULL可)
    author_handle   TEXT NOT NULL COLLATE NOCASE,
    text            TEXT NOT NULL,
    display_text    TEXT,                     -- 引用/RT/返信マークアップ済み
    reply_count     INTEGER DEFAULT 0,
    retweet_count   INTEGER DEFAULT 0,
    like_count      INTEGER DEFAULT 0,
    quote_count     INTEGER DEFAULT 0,
    view_count      INTEGER DEFAULT 0,
    bookmark_count  INTEGER DEFAULT 0,
    url             TEXT,
    lang            TEXT,
    is_reply        INTEGER DEFAULT 0,
    is_quote        INTEGER DEFAULT 0,
    is_retweet      INTEGER DEFAULT 0,
    is_note_tweet   INTEGER DEFAULT 0,
    conversation_id TEXT,
    hashtags        TEXT DEFAULT '[]',        -- JSON array (str→json.dumps)
    mentions        TEXT DEFAULT '[]',        -- JSON array
    media_urls      TEXT DEFAULT '[]',        -- JSON array
    fetched_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE INDEX IF NOT EXISTS idx_tweets_author
    ON tweets(author_handle COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_tweets_created_at
    ON tweets(created_at);
CREATE INDEX IF NOT EXISTS idx_tweets_conversation
    ON tweets(conversation_id);

-- ============================================================
-- tweets_fts: 全文検索 (trigram tokenizer → 日本語対応)
-- ============================================================
CREATE VIRTUAL TABLE IF NOT EXISTS tweets_fts USING fts5(
    id UNINDEXED,
    text,
    display_text,
    content='tweets',
    content_rowid='rowid',
    tokenize='trigram'
);

-- INSERT trigger
CREATE TRIGGER IF NOT EXISTS tweets_ai AFTER INSERT ON tweets BEGIN
    INSERT INTO tweets_fts(rowid, id, text, display_text)
    VALUES (new.rowid, new.id, new.text, new.display_text);
END;

-- DELETE trigger
CREATE TRIGGER IF NOT EXISTS tweets_ad AFTER DELETE ON tweets BEGIN
    INSERT INTO tweets_fts(tweets_fts, rowid, id, text, display_text)
    VALUES ('delete', old.rowid, old.id, old.text, old.display_text);
END;

-- UPDATE trigger (delete old + insert new)
CREATE TRIGGER IF NOT EXISTS tweets_au AFTER UPDATE ON tweets BEGIN
    INSERT INTO tweets_fts(tweets_fts, rowid, id, text, display_text)
    VALUES ('delete', old.rowid, old.id, old.text, old.display_text);
    INSERT INTO tweets_fts(rowid, id, text, display_text)
    VALUES (new.rowid, new.id, new.text, new.display_text);
END;

-- ============================================================
-- tweet_relations: 引用/RT/返信の関連 (ポリモーフィック)
-- ============================================================
CREATE TABLE IF NOT EXISTS tweet_relations (
    source_id       TEXT NOT NULL REFERENCES tweets(id),
    target_id       TEXT NOT NULL,
    relation_type   TEXT NOT NULL CHECK(relation_type IN ('quote', 'retweet', 'reply')),
    UNIQUE(source_id, target_id, relation_type)
);

CREATE INDEX IF NOT EXISTS idx_tweet_relations_source
    ON tweet_relations(source_id);
CREATE INDEX IF NOT EXISTS idx_tweet_relations_target
    ON tweet_relations(target_id);

-- ============================================================
-- articles: ツイート内URLから抽出した記事本文
-- ============================================================
CREATE TABLE IF NOT EXISTS articles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tweet_id    TEXT NOT NULL REFERENCES tweets(id),
    url         TEXT NOT NULL,
    title       TEXT,
    text        TEXT,                  -- 抽出本文
    fetched_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(tweet_id, url)
);

CREATE INDEX IF NOT EXISTS idx_articles_tweet
    ON articles(tweet_id);

-- ============================================================
-- tweet_categories: ルートカテゴリ直割り
-- ============================================================
CREATE TABLE IF NOT EXISTS tweet_categories (
    tweet_id    TEXT NOT NULL REFERENCES tweets(id),
    category    TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY (tweet_id, category)
);

CREATE INDEX IF NOT EXISTS idx_tweet_categories_cat
    ON tweet_categories(category COLLATE NOCASE);

-- ============================================================
-- fetch_state: ユーザー別取得進捗（差分スクレイピング用）
-- ============================================================
CREATE TABLE IF NOT EXISTS fetch_state (
    user_handle  TEXT PRIMARY KEY COLLATE NOCASE,
    last_fetched TEXT NOT NULL,              -- ISO 8601 UTC
    status       TEXT DEFAULT 'active' CHECK(status IN ('active','paused'))
);
