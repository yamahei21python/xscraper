"""ツイートスクレイパー — since_time(JST) + 3段階アダプティブ細分化"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .client import ApifyClient
from .colorful_tenacity import print_step, print_ok, print_warn, print_err
from .models import Tweet
from .article_fetcher import extract_urls, fetch_articles

JST = timezone(timedelta(hours=9))
MAX_SEARCH_DAYS = 7   # validate_date_range で使用。外部から import 可能
PASS1_HOURS = 6      # 初期スライス幅



def _encode_non_ascii(text: str) -> str:
    return "".join(quote(ch, safe=":/@-") if ord(ch) > 127 else ch for ch in text)


class DateValidationError(ValueError):
    pass


def validate_date_range(since: Optional[str], until: Optional[str], date: Optional[str]):
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    cutoff = today_start - timedelta(days=MAX_SEARCH_DAYS)
    if date:
        dt = _parse_date(date)
        if dt < cutoff:
            raise DateValidationError(f"--date {date} は {MAX_SEARCH_DAYS}日以上過去です。")
        if dt > now:
            raise DateValidationError(f"--date {date} は未来日付です。")
        return
    if since:
        dt = _parse_date(since)
        if dt < cutoff:
            raise DateValidationError(f"--since {since} は {MAX_SEARCH_DAYS}日以上過去です。")
        if dt > now:
            raise DateValidationError(f"--since {since} は未来日付です。")
    if until:
        dt = _parse_date(until)
        if dt > now + timedelta(days=2):
            raise DateValidationError(f"--until {until} は未来すぎます。")


def _parse_date(s: str) -> datetime:
    try:
        parts = s.split("-")
        return datetime(int(parts[0]), int(parts[1]), int(parts[2]), tzinfo=timezone.utc)
    except (IndexError, ValueError) as e:
        raise DateValidationError(f"日付形式が不正: {s}")


class TweetScraper:
    """ツイートスクレイパー — since_time(JSTアライン) + 時間スライス"""

    def __init__(self, api_key: str, timeout_secs: int = 300):
        self._client = ApifyClient(api_key, timeout_secs)

    # ------------------------------------------------------------
    # 内部: JSTアライン時間スライス生成
    # ------------------------------------------------------------
    def _generate_jst_slices(
        self, since: str, until: Optional[str], slice_hours: int = PASS1_HOURS,
    ) -> List[dict]:
        """JST日付範囲を時間スライスに分割。
        各スライス: {start_ts, end_ts, label}
        """
        # since/until はUTC日付 → JST日付に変換
        since_utc = _parse_date(since)
        # JST 00:00 に合わせる（since_utcのJST日付）
        since_jst = since_utc.astimezone(JST).replace(hour=0, minute=0, second=0, microsecond=0)

        if until:
            until_utc = _parse_date(until)
            until_jst = until_utc.astimezone(JST).replace(hour=0, minute=0, second=0, microsecond=0)
        else:
            until_jst = datetime.now(JST).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)

        slices = []
        current = since_jst
        while current < until_jst:
            end = current + timedelta(hours=slice_hours)
            if end > until_jst:
                end = until_jst
            slices.append({
                "start_ts": int(current.astimezone(timezone.utc).timestamp()),
                "end_ts": int(end.astimezone(timezone.utc).timestamp()),
                "label": current.strftime("%m-%d %H:%M JST"),
            })
            current = end

        if len(slices) > 1:
            print_step("Slice", f"{since_jst.strftime('%m/%d')}→{until_jst.strftime('%m/%d')}"
                       f" = {len(slices)}スライス({slice_hours}h)", "📅")
        return slices

    # ------------------------------------------------------------
    # 内部: 1スライス実行
    # ------------------------------------------------------------
    def _run_slice_query(
        self, user: Optional[str], query: Optional[str],
        start_ts: int, end_ts: int, max_items: Optional[int],
        include_rts: bool = False,
    ) -> List[Dict[str, Any]]:
        """since_time: クエリで1スライスをAPI実行"""
        if query:
            q = query
            if start_ts:
                q += f" since_time:{start_ts} until_time:{end_ts}"
        elif user:
            if include_rts:
                q = (f"(from:{user} since_time:{start_ts} until_time:{end_ts})"
                     f" OR (from:{user} filter:retweets since_time:{start_ts} until_time:{end_ts})")
            else:
                q = f"from:{user} since_time:{start_ts} until_time:{end_ts}"
        else:
            raise ValueError("--user または --query が必要です")
        sq = _encode_non_ascii(q)
        cap = max_items or 20000
        run_input = {
            "searchTerms": [sq],
            "maxItems": cap, "maxTweets": cap, "sort": "Top",
        }
        return self._client.run_sync(run_input) or []

    # ------------------------------------------------------------
    # メインエントリ
    # ------------------------------------------------------------
    def fetch(
        self,
        user: Optional[str] = None,
        date: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        max_items: Optional[int] = None,
        include_rts: bool = False,
        query: Optional[str] = None,
        since_id: Optional[int] = None,
    ) -> List[Tweet]:
        """ツイート取得（JSTアライン + 時間スライス分割）

        --since/--until 時: JST6時間スライス（28クエリ/ユーザー）
        --date 時:        JST1日単位（since_time: JST00:00→翌00:00）
        """
        # 1. 日付バリデーション
        validate_date_range(since, until, date)

        # 2. スライス生成
        if since:
            slices = self._generate_jst_slices(since, until, PASS1_HOURS)
        elif date:
            # 単日 ← JST日付をそのまま1スライス
            dt_utc = _parse_date(date)
            jst_day = dt_utc.astimezone(JST).replace(hour=0, minute=0, second=0, microsecond=0)
            jst_next = jst_day + timedelta(days=1)
            slices = [{
                "start_ts": int(jst_day.astimezone(timezone.utc).timestamp()),
                "end_ts": int(jst_next.astimezone(timezone.utc).timestamp()),
                "label": f"{date} JST",
            }]
        else:
            # 日付指定なし → 1クエリ（範囲制限なし）
            slices = [{"start_ts": None, "end_ts": None, "label": "all"}]

        # 3. コスト概算
        cap = max_items or 20000
        total_q = len(slices)
        print_ok(f"推定費用最大: ${cap*0.00015*total_q:.6f} ({total_q}クエリ)")

        # 4. スマート再帰細分化
        all_rows: List[Dict[str, Any]] = []

        MIN_SLICE = 900           # 最小スライス幅（15min）

        def _sub_width(span: int) -> int | None:
            """CAP時: 現在幅→細分化幅。6h→1h→0.5h→0.25h"""
            if span > 3600:   return 3600   # 6h→1h
            if span > 1800:   return 1800   # 1h→0.5h
            if span > 900:    return 900    # 0.5h→0.25h
            return None                     # 最小到達

        def _refine(ts: int, te: int, label: str):
            """1スライス実行 + Top対応: CAP時は水平細分化再帰。"""
            rows = self._run_slice_query(user, query, ts, te, max_items, include_rts)
            n = len(rows)
            all_rows.extend(rows)
            print_step("Got", f"[{label}] {n}件", "✅" if n else "⬜")

            if n < 10:
                return  # CAP未達 → OK

            span = te - ts
            sub = _sub_width(span)
            if sub is None or sub >= span:
                return

            subs = []
            cur = ts
            while cur < te:
                nxt = min(cur + sub, te)
                subs.append((cur, nxt))
                cur = nxt
            if len(subs) <= 1:
                return

            print_step("Refine", f"[{label}] {n}件CAP → {len(subs)}×{sub//60}分スライス", "🔴")
            for i, (s_start, s_end) in enumerate(subs, 1):
                _refine(s_start, s_end, f"{label}_s{i}")

        # 4a. 初期スライス実行
        for sl in slices:
            if sl["start_ts"] is not None:
                _refine(sl["start_ts"], sl["end_ts"], sl["label"])
            else:
                # 日付なし：全文検索
                if include_rts and not query:
                    raw_q = f"(from:{user}) OR (from:{user} filter:retweets)"
                else:
                    raw_q = query or f"from:{user}"
                sq = _encode_non_ascii(raw_q)
                cap2 = max_items or 20000
                rows = self._client.run_sync({
                    "searchTerms": [sq], "maxItems": cap2,
                    "maxTweets": cap2, "sort": "Top",
                }) or []
                if rows:
                    all_rows.extend(rows)

        # --- 重複除去 ---
        if all_rows:
            seen = set()
            deduped = []
            for r in all_rows:
                rid = r.get("id")
                if rid and rid in seen:
                    continue
                if rid:
                    seen.add(rid)
                deduped.append(r)
            if len(deduped) < len(all_rows):
                print_ok(f"重複除去: {len(all_rows)-len(deduped)} 件")
            all_rows = deduped
            print_ok(f"合計: {len(all_rows)} 件")

        if not all_rows:
            print_warn("該当なし")
            return []

        # 5. モデル変換
        tweets: List[Tweet] = []
        for row in all_rows:
            try:
                tweets.append(Tweet.from_apify_row(row))
            except Exception as e:
                print_warn(f"パースskip: {e}")
        print_ok(f"パース成功: {len(tweets)}/{len(all_rows)}")

        # --- JST日付範囲フィルタ ---
        # 時間スライス時はスライス自身が境界を保証するのでフィルタ不要
        if since:
            pass  # スライス境界が正確なのでスキップ
        elif date:
            # --date: JST日付境界でフィルタ
            dt_utc = _parse_date(date)
            jst_day = dt_utc.astimezone(JST).replace(hour=0, minute=0, second=0, microsecond=0)
            jst_next = jst_day + timedelta(days=1)
            ts_start = jst_day.astimezone(timezone.utc)
            ts_end = jst_next.astimezone(timezone.utc)
            before = len(tweets)
            tweets = [t for t in tweets if ts_start <= t.created_at < ts_end]
            if len(tweets) < before:
                print_warn(f"JST日付範囲外除外: {before-len(tweets)} 件")

        # --- 増分フィルタ（since_id が指定された場合のみ） ---
        if tweets and since_id is not None:
            before = len(tweets)
            seen_ids = set()
            filtered = []
            for t in tweets:
                tid = t.tweet_id
                if tid and int(tid) > since_id:
                    if tid not in seen_ids:
                        seen_ids.add(tid)
                        filtered.append(t)
                elif not tid:
                    filtered.append(t)  # IDなしは通過
            tweets = filtered
            if len(tweets) < before:
                print_ok(f"since_idフィルタ: {before-len(tweets)}件スキップ")

        if not tweets:
            print_warn("該当なし")
            return []

        # --- 日付降順ソート (sort:"Top"対応) ---
        tweets.sort(key=lambda t: t.created_at, reverse=True)

        # --- 記事取得 ---
        all_urls: set[str] = set()
        for t in tweets:
            all_urls.update(extract_urls(t.text))
        if all_urls:
            articles = fetch_articles(list(all_urls))
            url_map = {a.url: a for a in articles}
            for t in tweets:
                t.articles = [url_map[u].model_dump()
                              for u in extract_urls(t.text) if u in url_map]
        return tweets
