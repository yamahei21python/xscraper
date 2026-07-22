#!/usr/bin/env python3
"""xscraper — X (Twitter) ツイート取得 CLI

Usage:
  python main.py --user fanfan__fz --date 2026-07-21
  python main.py --user elonmusk --since 2026-07-15 --until 2026-07-22 --max-items 50 -o tweets.json
"""

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from typing import List, Optional

from lib.config import load_config, ConfigError
from lib.tweet_scraper import TweetScraper, DateValidationError
from lib.colorful_tenacity import print_step, print_ok, print_err, print_warn
from lib.models import Tweet
from lib import categories

JST = timezone(timedelta(hours=9))


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="xscraper",
        description="X (Twitter) ツイート取得ツール",
        epilog="例: python main.py --user fanfan__fz --date 2026-07-21 --max-items 5",
    )
    p.add_argument("--user", help="X ユーザー名 (@なし)")
    p.add_argument("--query", help="キーワード検索 (--user と排他)")
    p.add_argument("--date", help="取得日 (YYYY-MM-DD、1日単位)")
    p.add_argument("--since", help="開始日 (YYYY-MM-DD)")
    p.add_argument("--until", help="終了日 (YYYY-MM-DD)")
    p.add_argument("--max-items", type=int, default=None, help="最大取得件数 (デフォルト: 20)")
    p.add_argument("--timeout", type=int, default=None, help="Apify タイムアウト秒")
    p.add_argument("--display-text", action="store_true", help="引用を埋め込んだ表示用テキストを出力")
    p.add_argument("--include-rts", action="store_true", help="RTも検索結果に含める (filter:retweets)")
    p.add_argument("--since-id", type=int, default=None, help="このtweet_idより新しいツイートのみ取得（増分取得）")
    p.add_argument("--dry-run", action="store_true", help="推定費用を表示して終了 (実行しない)")
    p.add_argument("-o", "--output", help="出力ファイルパス (省略時は標準出力)")
    p.add_argument("--category", help="カテゴリ名（登録済みユーザーを一括取得）")
    p.add_argument("--add-user", action="store_true", help="カテゴリに --user を追加（--category と併用）")
    p.add_argument("--remove-user", action="store_true", help="カテゴリから --user を削除（--category と併用）")
    p.add_argument("--list-categories", action="store_true", help="登録済みカテゴリ一覧")
    p.add_argument("--migrate-categories", action="store_true", help="旧JSON→YAMLに移行（1回だけ実行）")
    p.add_argument("--fetch-all", action="store_true", help="全アクティブユーザーの差分取得（fetch_state参照）")

    # DB
    p.add_argument("--to-db", help="取得結果をSQLite DBに保存（保存先パス）")
    p.add_argument("--db", help="既存DBに対して検索/参照（後続オプションと併用）")
    p.add_argument("--search", help="DB内を全文検索（--db と併用）")
    p.add_argument("--by-author", help="指定アカウントのツイートをDBから取得")
    p.add_argument("--by-category", help="指定カテゴリのツイートをDBから取得")
    p.add_argument("--by-date", help="指定日(JST)のツイートをDBから取得 (YYYY-MM-DD)")
    return p.parse_args()


def _print_db_results(rows: list):
    """DB検索結果をJSON出力"""
    # datetime 文字列はそのまま（既にISO形式）
    out = json.dumps(rows, ensure_ascii=False, indent=2, default=str)
    print(out)


def _datetime_json_serializer(obj):
    """datetime → ISO string"""
    if isinstance(obj, datetime):
        return obj.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return str(obj)


def output_tweets(tweets: List[Tweet], output_path: Optional[str], display_text: bool = False):
    """Tweet 一覧を JSON 出力"""
    data = []
    for t in tweets:
        d = t.model_dump(by_alias=False, exclude={"raw"})
        d["created_at"] = t.created_at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        if display_text:
            d["display_text"] = t.display_text()
        data.append(d)

    out = json.dumps(data, ensure_ascii=False, indent=2, default=_datetime_json_serializer)

    if output_path:
        Path(output_path).write_text(out, encoding="utf-8")
        print_ok(f"出力完了: {output_path} ({len(tweets)} 件)")
    else:
        print(out)


def main():
    args = parse_args()

    # --- カテゴリ管理コマンド ---
    if args.list_categories:
        categories.list_categories()
        sys.exit(0)

    if args.migrate_categories:
        categories.migrate_from_json()
        sys.exit(0)

    if args.add_user:
        if not args.category:
            print_err("--add-user には --category が必要です")
            sys.exit(1)
        if not args.user:
            print_err("--add-user には --user が必要です")
            sys.exit(1)
        categories.add_user(args.category, args.user)
        sys.exit(0)

    if args.remove_user:
        if not args.category:
            print_err("--remove-user には --category が必要です")
            sys.exit(1)
        if not args.user:
            print_err("--remove-user には --user が必要です")
            sys.exit(1)
        categories.remove_user(args.category, args.user)
        sys.exit(0)

    # --- 差分一括取得（--fetch-all） ---
    if args.fetch_all:
        from lib.config import DATA_DIR, DEFAULT_DB_PATH
        from lib.db import Database
        from lib.tweet_scraper import TweetScraper, DateValidationError, MAX_SEARCH_DAYS

        cfg = load_config()
        db_path = args.db or DEFAULT_DB_PATH
        db = Database(db_path)
        scraper = TweetScraper(api_key=cfg["api_key"], timeout_secs=cfg["timeout_secs"])

        # 全アクティブユーザー取得（fetch_state 未登録は categories.yaml から）
        active = db.get_active_users()
        seen = set(r["user_handle"] for r in active)
        all_cats = categories.get_all()
        for cat, users in all_cats.items():
            for u in users:
                if u not in seen:
                    active.append({"user_handle": u, "last_fetched": None})
                    seen.add(u)

        # fetch_state 未登録ユーザーを既存DBデータで初期シード
        new_users = [e["user_handle"] for e in active if e["last_fetched"] is None]
        if new_users:
            db.seed_fetch_state_from_data(new_users)
            db.conn.commit()
            # シード後、再度読み込み
            active = db.get_active_users()
            seen = set(r["user_handle"] for r in active)
            # それでも未登録（DBにデータなし）= 初回ユーザー
            for cat, users in all_cats.items():
                for u in users:
                    if u not in seen:
                        active.append({"user_handle": u, "last_fetched": None})
                        seen.add(u)

        if not active:
            print_warn("取得対象ユーザーなし。 --add-user で登録してください")
            sys.exit(0)

        now_utc = datetime.now(timezone.utc)
        now_jst = now_utc.astimezone(JST)
        for entry in active:
            user = entry["user_handle"]
            last_fetched = entry["last_fetched"]
            label = f"@{user}"

            # since/until 決定
            # until は翌日付（排他的境界。tweet_scraper の _generate_jst_slices が
            # 受け取った日付の JST 00:00 に丸めるため）
            until_dt = now_jst + timedelta(days=1)
            if last_fetched:
                since_dt = datetime.fromisoformat(last_fetched.replace("Z", "+00:00")) - timedelta(minutes=5)
                # 7日クランプ（validate_date_range 回避）
                cutoff = now_jst.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=MAX_SEARCH_DAYS)
                if since_dt < cutoff:
                    old = since_dt
                    since_dt = cutoff
                    print_warn(f"{label}: 前回取得から{MAX_SEARCH_DAYS}日超過 → {cutoff.date()} から再取得")
                since_str = since_dt.strftime("%Y-%m-%d")
            else:
                # 初回: 最大7日遡る
                since_dt = now_jst - timedelta(days=MAX_SEARCH_DAYS)
                since_str = since_dt.strftime("%Y-%m-%d")
                print_step("New", f"{label}: 初回取得 ({since_str}〜)", "🆕")

            until_str = until_dt.strftime("%Y-%m-%d")
            print_step("Fetch", f"{label}: {since_str}〜{until_str}", "📥")
            try:
                tweets = scraper.fetch(
                    user=user,
                    since=since_str,
                    until=until_str,
                    include_rts=True,
                    max_items=args.max_items,
                )
            except DateValidationError as e:
                print_err(f"{label}: 日付エラー - {e}")
                continue
            except Exception as e:
                print_err(f"{label}: 取得失敗 - {e}")
                continue

            # DB保存
            if tweets:
                prep = []
                for t in tweets:
                    d = t.model_dump(exclude={"raw"})
                    d["display_text"] = t.display_text()
                    prep.append(d)
                # カテゴリ特定: categories.yaml をスキャン
                matched_cats = [c for c, us in all_cats.items() if user in us]
                cat = matched_cats[0] if matched_cats else None
                saved = db.save_tweets(prep, category=cat)
                print_ok(f"{label}: {saved}/{len(tweets)} 件保存")
            else:
                print_ok(f"{label}: 新規なし")

            # ユーザー単位即コミット（失敗は次回リトライ）
            # last_fetched は現在UTC時刻を保存（JSTラベル防止）
            db.update_fetch_state(user, now_utc.strftime("%Y-%m-%dT%H:%M:%S.000Z"))
            db.conn.commit()

        db.close()
        sys.exit(0)

    # --- DB クエリモード（--db + 検索フラグ） ---
    if args.db:
        from lib.db import Database

        db = Database(args.db)

        if args.search:
            rows = db.search(args.search, limit=args.max_items or 20)
            _print_db_results(rows)
        elif args.by_author:
            rows = db.get_by_author(args.by_author, limit=args.max_items or 20)
            _print_db_results(rows)
        elif args.by_category:
            rows = db.get_by_category(args.by_category, limit=args.max_items or 20)
            _print_db_results(rows)
        elif args.by_date:
            rows = db.get_by_date_jst(args.by_date, limit=args.max_items or 100)
            _print_db_results(rows)
        else:
            print_err("--db には --search / --by-author / --by-category / --by-date のいずれかが必要です")
            db.close()
            sys.exit(1)

        total = db.count()
        db.close()
        print_ok(f"DB総件数: {total} | 表示: {len(rows)} 件")
        sys.exit(0)

    # --- カテゴリ指定 → ユーザー展開 ---
    if args.category and not args.user and not args.query:
        users = categories.get_users(args.category)
        if not users:
            print_err(f"カテゴリ [{args.category}] にユーザーがいません")
            sys.exit(1)
        print_step("Category", f"[{args.category}]: {len(users)}ユーザー", "📂")
        # --user を順次設定（ループは main の後半で）
        args.users_to_fetch = users
    else:
        args.users_to_fetch = [args.user] if args.user else []

    # --- 日付引数チェック ---
    if not args.date and not args.since and not args.until:
        # デフォルト: 今日
        args.date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        print_warn(f"日付未指定 → 今日 ({args.date}) を取得")

    if args.date and (args.since or args.until):
        print_err("--date と --since/--until は併用できません")
        sys.exit(1)

    if not args.users_to_fetch and not args.query:
        print_err("--user（または --category）または --query のいずれかが必要です")
        sys.exit(1)

    if args.users_to_fetch and args.query:
        print_err("--user/--category と --query は併用できません")
        sys.exit(1)

    # --- 設定読み込み ---
    try:
        cfg = load_config()
    except ConfigError as e:
        print_err(str(e))
        sys.exit(1)

    timeout = args.timeout or cfg["timeout_secs"]

    # --- コスト事前計算 ---
    queries = 2 if args.include_rts else 1
    n_users = max(len(args.users_to_fetch), 1)
    if args.max_items:
        max_display = f"{args.max_items}行"
        est_rows = args.max_items * queries * n_users
    else:
        max_display = "無制限"
        est_rows = 500 * queries * n_users  # 概算
    est_cost = est_rows * 0.00015
    per = f"${0.00015:.6f}/行"
    if queries > 1:
        per += f" × {queries}回"
    if n_users > 1:
        per += f" × {n_users}ユーザー"
    print_step("Cost", f"最大 {max_display} × {per} = 約${est_cost:.6f}", "💰")

    if args.dry_run:
        print_ok("dry-run: 実行せず終了")
        sys.exit(0)

    scraper = TweetScraper(api_key=cfg["api_key"], timeout_secs=timeout)
    all_tweets = []

    # --- 取得対象ユーザー一覧 ---
    fetch_users = args.users_to_fetch if args.users_to_fetch else [None]

    for user in fetch_users:
        label = f"@{user}" if user else f"「{args.query}」"
        print_step("Start", f"{label} を取得中...", "📥")

        try:
            tweets = scraper.fetch(
                user=user,
                date=args.date,
                since=args.since,
                until=args.until,
                max_items=args.max_items,
                include_rts=args.include_rts,
                query=args.query if not user else None,
                since_id=args.since_id,
            )
            all_tweets.extend(tweets)
        except DateValidationError as e:
            print_err(str(e))
            sys.exit(1)
        except Exception as e:
            print_err(f"取得失敗 ({label}): {e}")
            if not args.category:
                sys.exit(1)
            # カテゴリの場合は次のユーザーへ
            continue

    # --- DB 保存（--to-db） ---
    if args.to_db:
        from lib.db import Database

        def _prep(t):
            d = t.model_dump(exclude={"raw"})
            d["display_text"] = t.display_text()
            return d

        db = Database(args.to_db)
        saved = db.save_tweets(
            [_prep(t) for t in all_tweets],
            category=args.category,
        )
        db.close()
        print_ok(f"DB保存: {saved}/{len(all_tweets)} 件 ({args.to_db})")

    # --- 出力 ---
    if not all_tweets:
        print_warn("ツイートが見つかりませんでした")
        sys.exit(0)

    output_tweets(all_tweets, args.output, display_text=args.display_text)
    print_ok(f"合計 {len(all_tweets)} 件のツイートを取得")


if __name__ == "__main__":
    main()
