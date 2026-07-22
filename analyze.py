#!/usr/bin/env python3
"""xscraper analyze — ツイート分析レポート生成

Usage:
  python analyze.py --db data/energy.db --category エネルギー --date 2026-07-21
  python analyze.py --db data/energy.db --category エネルギー --date 2026-07-21 -o report.html
  python analyze.py --db data/energy.db --category エネルギー --date 2026-07-21 --dry-run
"""

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from lib.config import load_ai_config, ConfigError
from lib.db import Database
from lib.analyzer import (
    get_report_data,
    compute_stats,
    build_user_prompt,
    call_analysis,
    render_html,
)
from lib.colorful_tenacity import print_step, print_ok, print_err, print_warn

JST = timezone(timedelta(hours=9))


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="xscraper analyze",
        description="X (Twitter) ツイート分析レポート生成",
        epilog="例: python analyze.py --db data/energy.db --category エネルギー --date 2026-07-21",
    )
    p.add_argument("--db", required=True, help="SQLite DB パス")
    p.add_argument("--category", required=True, help="分析カテゴリ名")
    p.add_argument("--date", help="分析対象日 (YYYY-MM-DD, デフォルト=今日JST)")
    p.add_argument("-o", "--output", help="出力HTMLファイルパス")
    p.add_argument("--model", default="gemini-3.6-flash", help="Gemini モデル名")
    p.add_argument("--dry-run", action="store_true", help="プロンプトを表示して終了（APIは呼ばない）")
    return p.parse_args()


def main():
    args = parse_args()

    # 日付
    date_str = args.date or datetime.now(JST).strftime("%Y-%m-%d")

    # DB
    db_path = Path(args.db)
    if not db_path.exists():
        print_err(f"DB が見つかりません: {args.db}")
        sys.exit(1)

    db = Database(str(db_path))

    # データ抽出
    print_step("Extract", f"{args.category} / {date_str}", "📦")
    report_data = get_report_data(db, args.category, date_str)
    if not report_data:
        print_warn(f"該当データなし: {args.category} / {date_str}")
        sys.exit(0)

    stats = compute_stats(report_data)
    print_ok(f"{stats['total_tweets']} ツイート, {stats['total_articles']} 記事")

    # 前日データ（比較用）
    prev_date = datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=1)
    prev_date_str = prev_date.strftime("%Y-%m-%d")
    prev_stats: Optional[Dict[str, Any]] = None
    prev_report_data = get_report_data(db, args.category, prev_date_str)
    if prev_report_data:
        prev_stats = compute_stats(prev_report_data)
        print_step("Compare", f"前日 {prev_date_str}: {prev_stats['total_tweets']} ツイート", "📊")
    else:
        print_warn(f"前日データなし: {prev_date_str}")

    # プロンプト構築
    user_prompt = build_user_prompt(
        args.category, date_str, report_data, stats,
        prev_stats=prev_stats, prev_date_str=prev_date_str,
    )

    if args.dry_run:
        print("=" * 60)
        print(user_prompt)
        print("=" * 60)
        print_ok(f"dry-run: プロンプト {len(user_prompt)} 文字")
        sys.exit(0)

    # AI API 呼び出し
    try:
        ai_cfg = load_ai_config()
    except ConfigError as e:
        print_err(str(e))
        sys.exit(1)

    print_step("AI", f"Gemini ({args.model}) 分析中...", "🤖")
    try:
        report = call_analysis(
            api_key=ai_cfg["api_key"],
            user_prompt=user_prompt,
            stats=stats,
            category=args.category,
            model_name=args.model,
        )
    except ImportError as e:
        print_err(str(e))
        sys.exit(1)
    except Exception as e:
        print_err(f"AI API 呼び出し失敗: {e}")
        sys.exit(1)
    print_ok("分析完了")

    # HTML 描画
    output_path = args.output or f"report_{args.category}_{date_str}.html"
    try:
        html = render_html(args.category, date_str, report, stats=stats, prev_stats=prev_stats)
    except ImportError as e:
        print_err(str(e))
        sys.exit(1)

    Path(output_path).write_text(html, encoding="utf-8")
    print_ok(f"レポート出力: {output_path}")


if __name__ == "__main__":
    main()
