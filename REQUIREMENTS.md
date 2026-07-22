# xscraper 要件定義書

## 1. プロジェクト概要

X (Twitter) のツイート取得ツール。Apify X Tweet Scraper アクター経由で、
指定ユーザーの指定日(or 範囲)のツイートをJSON出力する。

今後のX関連ツール群の基盤として設計する。

---

## 2. ユースケース

### UC1: 指定ユーザーの1日分ツイート取得
```
> python main.py --user elonmusk --date 2026-07-21
→ elonmusk の 2026-07-21 のツイート一覧を JSON 出力
```

### UC2: 日付範囲指定
```
> python main.py --user elonmusk --since 2026-07-01 --until 2026-07-22
→ 範囲内のツイートを全件取得
```

### UC3: 出力ファイル指定
```
> python main.py --user nasa --date 2026-07-21 -o nasa_july21.json
```

---

## 3. 制約・前提

| 項目 | 内容 |
|------|------|
| 取得可能期間 | **最新7日以内** (X Search 仕様) |
| レート制限 | なし (Apify 従量課金) |
| 認証 | Apify API トークン (`.env` 管理) |
| 出力形式 | JSON (Phase 4 でCSV拡張可) |
| 上限制御 | `--max-items` で制御。未指定＝全件 |
| タイムアウト | デフォルト300秒 (APIFY_TIMEOUT_SECS) |

---

## 4. アーキテクチャ

```
CLI (main.py)
  │
  ├── config.py              # .env → APIキー + 設定読み込み
  ├── scrapers/
  │   └── tweet_scraper.py   # 検索条件構築 + Apify API同期実行
  ├── core/
  │   ├── client.py          # Apify REST API クライアント
  │   └── colorful_tenacity.py  # リトライ + 色付きログ
  └── models/
      └── tweet.py       # Pydantic データモデル
```

### データフロー

```
CLI args (user, date/since, until, max-items)
  → 日付バリデーション（7日以内チェック）
  → 検索条件生成 ("from:elonmusk since:2026-07-21 until:2026-07-22")
  → Apify API: POST /v2/acts/xquik~x-tweet-scraper/run-sync-get-dataset-items
    （同期実行、polling不要）
  → Pydantic モデルにパース・正規化
  → JSON ファイル出力
```

---

## 5. モデル定義 (Pydantic)

### Tweet モデル（最低限保持フィールド）

| フィールド | 型 | 必須 | 説明 |
|-----------|------|------|------|
| tweet_id | str | Yes | ツイートID |
| created_at | datetime | Yes | 作成日時 |
| text | str | Yes | 本文 |
| author_handle | str | Yes | ユーザー名 (@抜き) |
| reply_count | int | No | 返信数 |
| retweet_count | int | No | RT数 |
| like_count | int | No | いいね数 |
| quote_count | int | No | 引用数 |
| view_count | int | No | 表示数 |
| url | str | No | ツイートURL |
| lang | str | No | 言語コード |
| is_reply | bool | No | リプライか |
| is_quote | bool | No | 引用か |
| media_urls | list[str] | No | メディアURL一覧 |

---

## 6. CLI 仕様

```
Usage: python main.py [OPTIONS]

Options:
  --user TEXT        X ユーザー名 (@なし)  [required]
  --date TEXT        取得日 (YYYY-MM-DD、1日単位)
  --since TEXT       開始日 (YYYY-MM-DD)
  --until TEXT       終了日 (YYYY-MM-DD)
  --max-items INT    最大取得件数 (デフォルト: 全件)
  --timeout INT      Apify タイムアウト秒 (デフォルト: 300)
  -o, --output TEXT  出力ファイルパス (デフォルト: 標準出力)
  --help             ヘルプ表示

日付指定ルール:
  --date 2026-07-21
    → since:2026-07-21 until:2026-07-22  (翌日00:00まで)

  --since 2026-07-01 --until 2026-07-22
    → since:2026-07-01 until:2026-07-22  (指定通り)
    ※ until は exclusive (その日00:00含まない)

  日付は UTC 基準。7日以上過去の指定はエラー。
```

---

## 7. 非機能要件

| 要件 | 詳細 |
|------|------|
| リトライ | API 429/5xx → exponential backoff (tenacity) |
| 色付きログ | 進捗・成功・失敗を colorful で表示 |
| 日付バリデーション | CLI入力時に7日以内チェック、違反は早期終了 |
| エラーハンドリング | APIエラー、タイムアウト、空結果に対応 |
| 拡張性 | 新しいスクレイパー追加しやすい設計 |
| 設定管理 | `.env` でAPIキー+タイムアウト管理 |
| 非同期polling回避 | run-sync-get-dataset-items で同期的に結果取得 |

---

## 8. ディレクトリ構造

```
/Users/kohei/Myproject/X/scraping/
├── .env                  # APIキー (git管理外)
├── .env.example          # サンプル
├── .gitignore
├── requirements.txt
├── main.py               # CLIエントリポイント
└── xscraper/
    ├── __init__.py
    ├── config.py
    ├── core/
    │   ├── __init__.py
    │   ├── client.py
    │   └── colorful_tenacity.py
    ├── models/
    │   ├── __init__.py
    │   └── tweet.py
    └── scrapers/
        ├── __init__.py
        └── tweet_scraper.py
```

---

## 9. ロードマップ

| Phase | 内容 |
|-------|------|
| Phase 1 (今回) | ユーザー指定 + 日付範囲 でツイート取得 |
| Phase 2 | ユーザープロフィール情報取得 |
| Phase 3 | 複数ユーザー一括取得 |
| Phase 4 | CSV/Excel 出力対応 |
| Phase 5 | 定期実行 (cron / scheduling) |
| Phase 6 | 過去ツイート取得 (別方式) |

---

## 10. 変更履歴

| 日付 | 変更内容 |
|------|---------|
| v0.1 | 初版 |
| v0.2 | フィードバック反映: until日付挙動修正、Pydanticモデル定義追加、7日バリデーション追加、同期API採用、タイムアウト設定追加 |
