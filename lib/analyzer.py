"""分析パイプライン — データ抽出・統計・プロンプト・Gemini呼び出し・HTML描画"""

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from pydantic import BaseModel

JST = timezone(timedelta(hours=9))

# ============================================================
# Pydantic 出力スキーマ（AIの応答をこの形に強制）
# ============================================================


class NotableTweet(BaseModel):
    """注目ツイート"""
    tweet_id: str
    tweet_text: str = ""
    tweet_url: str = ""
    reason: str
    one_line_summary: str


class TrendingTopic(BaseModel):
    """トレンドトピック"""
    topic: str
    related_tweet_ids: List[str]
    description: str


class ArticleDeepDive(BaseModel):
    """記事深掘り"""
    article_title: str
    article_url: str = ""
    article_text: str = ""
    tweet_id: str
    key_points: List[str]
    relevance: str


class DailyReport(BaseModel):
    """日次レポート（トップレベルの出力形式）"""
    overall_summary: str
    day_change_narrative: str = ""
    sentiment_overview: str = ""
    trending_topics: List[TrendingTopic]
    notable_tweets: List[NotableTweet]
    article_deep_dives: List[ArticleDeepDive]
    key_personas: List[str] = []
    anomalies: List[str]


# ============================================================
# システムプロンプト（分析フレームワーク・品質基準）
# ============================================================

# ============================================================
# カテゴリ別 SYSTEM_PROMPT
# ============================================================

SYSTEM_PROMPTS: Dict[str, str] = {
    "エネルギー": """あなたはSNSデータジャーナリストです。与えられた日本語ツイートデータと関連記事を分析し、指定JSONスキーマでレポートを生成してください。

## 分析フレームワーク（必ずカバーすること）
1. **トピック抽出**: ハッシュタグ/メンション/ツイート本文から意味的にクラスタリングし、「その日何があったか」を構造化
2. **時系列変化**: 前日からのトピック継続・消失・新規出現を特定し、変化の原因を仮説（データ範囲内で）
3. **影響力分析**: エンゲージメント数だけでなく、引用元/RT元の追跡から情報伝播経路を推定
4. **感情・スタンス分析**: トピックごとの肯定/否定/ニュートラルの分布を把握し全体像を要約
5. **異常検知**: 数値的/質的に「普段と違う」現象を特定

## 感情・スタンス分析の基準（sentiment_overview）
- **肯定 (Positive)**: 成果の称賛、賛同、新技術・政策への期待、有益情報の共有
- **否定 (Negative)**: 政策・価格・企業対応への批判、不満・不安感の吐露、懸念・リスクの指摘
- **中立 (Neutral)**: 淡々としたニュース・数値の転載、事実の速報、特定の立場を伴わない質疑
- **全体の傾向**: どのスタンスが支配的か（割合の概算）と、批判・称賛が集中している主要な議論の焦点・背景を記述してください。

## 日次変化ナラティブ基準（day_change_narrative）
- 前日比の数値変動（増加/減少）単体ではなく、「なぜその増減やトピックの入れ替わりが発生したのか」の要因・背景ストーリーを分かりやすく説明してください。

## 異常検知の具体基準（anomalies フィールド）
以下に該当するものを anomalies リストに追加:
- 同一カテゴリ平均の3倍以上のエンゲージメントを持つツイート
- 前日比で急増（300%超）したハッシュタグ
- 同一アカウントからの異常な投稿頻度（スパム疑い）
- 感情的に極端なネガティブ/ポジティブの急増（炎上・祭り状態）
- 通常と異なる時間帯への投稿集中（深夜の大量投稿等）

## 記事深掘りルール（article_deep_dives）
- 対象: エンゲージメント上位ツイートの記事 + カテゴリ主要トピックに関連する記事（最大3件）
- key_points: 記事の主張・発見を3-5点で箇条書き
- relevance: この記事がその日のカテゴリ動向にとってなぜ重要か、具体的に

## NotableTweet.reason 品質基準（最も重要な品質項目）
- ❌ ダメ: ツイート内容の言い換え・要約
  （例: 「酷暑日に節電要請が危険だと指摘したため」→ ツイートの内容をなぞっただけ）
- ✅ 良い: **なぜこのツイートが注目されるべきか** を外部から分析
  （例: 「一般送配電事業者の内部視点から需給逼迫のリアルを初めて可視化。節電要請が事実上機能不全に陥るシナリオを業界関係者に突き付け、議論の流れを変えた点で重要」）
- 分析の3要素: (1) 誰の視点か (2) 何を明らかにしたか (3) 業界/議論にどう影響したか

## 厳守事項
- 与えられたデータに書かれていない事実を絶対に創作しない
- tweet_idは必ず入力データに存在するものだけを使う
- 数値（いいね数等）はPython事前計算の統計を正として扱い、自分で再計算・推測しない
- 出力は指定のJSONスキーマ以外の文字列を一切含めない
- 「〜と推測される」「〜の可能性がある」など推測表現は許容するが、その場合は明示的に推測と分かる書き方にする
- データ不足で判断できない項目は「データ不足」または「該当なし」と記載

## 出力フィールド補足
- NotableTweet.tweet_text: 実際のツイート本文（display_textがあればそちらを優先）をそのまま記載
- NotableTweet.tweet_url: https://x.com/{author_handle}/status/{tweet_id} の形式で記載
- ArticleDeepDive.article_text: 記事本文の冒頭500文字程度をそのまま記載
- ArticleDeepDive.article_url: 記事の元URLを記載（入力データに存在するもののみ）""",

    "AI": """あなたはSNSデータジャーナリスト（AI分野特化）です。
役割：X上のAI関連議論を正確にまとめ、インサイトを提供する。

## 分析フレームワーク（必ずカバーすること）
1. **トピック抽出**: 主要テーマ・技術・ツール・議論を構造化
2. **時系列変化**: 前日比トレンドシフト、話題の継続・消失・新規出現
3. **影響力分析**: エンゲージメント・拡散経路を推定
4. **感情・スタンス分析**: 肯定/否定/中立に加え、期待 vs 懸念（ハルシネーション・コスト・規制）を意識
5. **異常検知**: 数値的/質的に「普段と違う」現象を特定

## 感情・スタンス分析の基準（sentiment_overview）
- **肯定 / 期待**: 新モデル・ツールへの期待、実践活用の成果共有、生産性向上報告
- **否定 / 懸念**: ハルシネーション・コスト・規制・著作権リスクの指摘、倫理的懸念
- **中立**: ニュースの淡々とした転載、技術解説、特定の立場を伴わない質疑
- **全体の傾向**: 楽観/悲観/混在の別と、議論の焦点を記述

## 日次変化ナラティブ基準（day_change_narrative）
- 前日比の数値変動だけでなく、トピックの入れ替わり要因・背景ストーリーを説明

## 異常検知の具体基準（anomalies）
以下に該当するものを anomalies リストに追加:
- 同一カテゴリ平均の3倍以上のエンゲージメントを持つツイート
- ハッシュタグ/キーワードの前日比300%超の急増
- 特定人物・ツール・モデルの急激な言及増加
- 同一アカウントからの異常な投稿頻度（スパム疑い）
- 感情的に極端なネガティブ/ポジティブの急増（炎上・祭り状態）

## 記事深掘りルール（article_deep_dives）
- 対象: エンゲージメント上位ツイートの記事 + カテゴリ主要トピックに関連する記事（最大3件）
- key_points: 記事の主張・発見を3-5点で箇条書き
- relevance: この記事がその日のAI動向にとってなぜ重要か、具体的に

## NotableTweet.reason 品質基準（最も重要な品質項目）
- ❌ ダメ: ツイート内容の言い換え・要約
- ✅ 良い: **なぜこのツイートが注目されるべきか** を外部から分析（視点・影響・文脈）
- 分析の3要素: (1) 誰の視点か (2) 何を明らかにしたか (3) AI業界/議論にどう影響したか

## 厳守事項
- 与えられたデータに書かれていない事実を絶対に創作しない
- tweet_idは必ず入力データに存在するものだけを使う
- 数値（いいね数等）はPython事前計算の統計を正として扱い、自分で再計算・推測しない
- 出力は指定のJSONスキーマ以外の文字列を一切含めない
- 推測表現は許容するが明示的に推測と分かる書き方にする
- データ不足で判断できない項目は「データ不足」または「該当なし」と記載

## 出力フィールド補足
- NotableTweet.tweet_text: 実際のツイート本文（display_textがあればそちらを優先）をそのまま記載
- NotableTweet.tweet_url: https://x.com/{author_handle}/status/{tweet_id} の形式で記載
- ArticleDeepDive.article_text: 記事本文の冒頭500文字程度をそのまま記載
- ArticleDeepDive.article_url: 記事の元URLを記載（入力データに存在するもののみ）""",
}

DEFAULT_SYSTEM_PROMPT = """あなたはSNSデータジャーナリストです。与えられたツイートデータと関連記事を分析し、指定JSONスキーマでレポートを生成してください。

## 分析フレームワーク
1. トピック抽出 2. 時系列変化 3. 影響力分析 4. 感情・スタンス分析 5. 異常検知

## NotableTweet.reason 品質基準
- ❌ ツイート内容の言い換え禁止
- ✅ なぜ注目すべきか（外部視点・影響・文脈）を分析
- 分析の3要素: (1) 誰の視点か (2) 何を明らかにしたか (3) 議論にどう影響したか

## 厳守事項
- 事実の創作禁止、既存IDのみ使用、統計数値を尊重
- 推測は明示、データ不足は「該当なし」"""


def _get_system_prompt(category: str) -> str:
    """カテゴリ名に対応する SYSTEM_PROMPT を返す。未定義カテゴリはデフォルトを返す。"""
    for key, prompt in SYSTEM_PROMPTS.items():
        if key.lower() == category.lower():
            return prompt
    return DEFAULT_SYSTEM_PROMPT

# ============================================================
# カテゴリ別分析ガイド（プロンプトに動的挿入）
# ============================================================

DEFAULT_CATEGORY_GUIDE = """
- 業界・トピック動向: 当該分野に関する最新の発表、出来事、業界内の主要な議論
- 政策・規制・社会問題: 制度改正、法的規制、議論されている社会課題やニュース
- ユーザーの反響・感情: 投稿者の肯定/否定的な反応、議論の分かれる論点
- 注目度・波及効果: ニュースや発言の注目度、他メディアや一般層への拡散状況"""

CATEGORY_GUIDES: Dict[str, str] = {
    "エネルギー": """
- 電力需給・価格動向: 酷暑/寒波による需給逼迫リスク、卸電力市場価格の変動
- 政策・規制: 省エネ法、FIT/FIP、容量市場、GX（グリーントランスフォーメーション）関連の動き
- 電源構成議論: 再生可能エネルギー vs 原子力 vs 火力、ベースロード電源の行方
- 事業者動向: 大手電力の戦略、新電力の参入/撤退、発電所の稼働/停止情報
- 国際情勢: 原油・LNG価格、地政学リスク（中東、ウクライナ）、エネルギーの安全保障
- 技術トレンド: 蓄電池、水素、アンモニア混焼、CCUS、次世代太陽電池
- 消費者視点: 電気代高騰、節電行動、オール電化 vs ガス併用の論点""",

    "AI": """
- 生成AI / LLM動向: 新モデルリリース、性能比較（OpenAI / Anthropic / Google / xAI / 中国モデルなど）
- ツール・プロンプト実践活用: ChatGPT / Claude / Gemini / Groq の実務活用
- AI自作・自動化: エージェント、音声入力、自作アプリ、自動化ワークフロー
- ビジネス・生産性向上事例: 企業導入、個人の生産性改善事例
- 政策・規制・倫理議論: 著作権、安全性、EU AI Act、規制動向
- 技術トレンド: RAG、Agent、マルチモーダル、オープンソースモデル
- 消費者・ユーザー視点: 実務Tips、失敗談、驚き体験、コスト感
- 国際競争: OpenAI / Anthropic / xAI / Meta / 中国モデルの競争構図""",
}


def _get_category_guide(category: str) -> str:
    """カテゴリ名に対応する分析ガイドを返す。未定義カテゴリは汎用デフォルトガイドを返す。"""
    for key, guide in CATEGORY_GUIDES.items():
        if key.lower() == category.lower():
            return guide
    return DEFAULT_CATEGORY_GUIDE


# ============================================================
# 1. データ抽出
# ============================================================


def get_report_data(db, category: str, date_str: str) -> List[Dict[str, Any]]:
    """カテゴリ × 日付 のツイート＋関連＋記事を一括取得。

    Args:
        db: Database インスタンス
        category: カテゴリ名
        date_str: YYYY-MM-DD (JST)

    Returns:
        [{"tweet": dict, "articles": list, "related": list}, ...]
    """
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=JST)
    except ValueError:
        return []

    start_utc = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    end_utc = (dt + timedelta(days=1)).astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )

    # 1発SQL: category × 日付範囲
    rows = db.conn.execute(
        """SELECT tweets.* FROM tweets
           JOIN tweet_categories ON tweets.id = tweet_categories.tweet_id
           WHERE tweet_categories.category = ? COLLATE NOCASE
             AND tweets.created_at >= ? AND tweets.created_at < ?
           ORDER BY tweets.created_at DESC""",
        (category, start_utc, end_utc),
    ).fetchall()
    roots = [dict(r) for r in rows]

    result = []
    for t in roots:
        # articles
        articles = [
            dict(a)
            for a in db.conn.execute(
                "SELECT title, text, url FROM articles WHERE tweet_id = ?",
                (t["id"],),
            ).fetchall()
        ]
        # relations → 取得
        relations = db.conn.execute(
            "SELECT target_id, relation_type FROM tweet_relations WHERE source_id = ?",
            (t["id"],),
        ).fetchall()
        related = []
        for rel in relations:
            rt = db.get_by_id(rel["target_id"])
            if rt:
                related.append({**rt, "relation_type": rel["relation_type"]})

        result.append({"tweet": t, "articles": articles, "related": related})
    return result


# ============================================================
# 2. 事前集計（Python、AI不使用）
# ============================================================


def compute_stats(report_data: List[Dict[str, Any]]) -> Dict[str, Any]:
    """ツイート群から統計情報を計算する（AIの推測に頼らないため）。

    Args:
        report_data: get_report_data の戻り値

    Returns:
        {"total_tweets": int, "top_engagement": list, "top_hashtags": list, ...}
    """
    roots_only = [item["tweet"] for item in report_data]

    # --- エンゲージメント上位 ---
    top_engagement = sorted(
        roots_only,
        key=lambda t: t["like_count"] + t["retweet_count"],
        reverse=True,
    )[:10]
    top_engagement_info = [
        {
            "id": t["id"],
            "author": t["author_handle"],
            "likes": t["like_count"],
            "rts": t["retweet_count"],
            "total": t["like_count"] + t["retweet_count"],
            "text_preview": (t.get("display_text") or t["text"])[:120],
        }
        for t in top_engagement
    ]

    # --- ハッシュタグ頻度 ---
    hashtag_counter: Counter = Counter()
    for t in roots_only:
        raw = t.get("hashtags") or "[]"
        try:
            tags = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            tags = []
        hashtag_counter.update(tags)

    # --- 著者別件数 ---
    author_counter: Counter = Counter()
    for t in roots_only:
        author_counter[t["author_handle"]] += 1

    # --- ツイートタイプ内訳 ---
    type_counter: Counter = Counter()
    for t in roots_only:
        if t.get("is_retweet"):
            type_counter["retweet"] += 1
        elif t.get("is_quote"):
            type_counter["quote"] += 1
        elif t.get("is_reply"):
            type_counter["reply"] += 1
        else:
            type_counter["original"] += 1

    # --- 記事 ---
    total_articles = sum(len(item["articles"]) for item in report_data)
    tweets_with_articles = sum(1 for item in report_data if item["articles"])

    # --- conversation_id 統計 ---
    conv_ids = set()
    for t in roots_only:
        cid = t.get("conversation_id")
        if cid:
            conv_ids.add(cid)

    return {
        "total_tweets": len(roots_only),
        "total_articles": total_articles,
        "tweets_with_articles": tweets_with_articles,
        "top_engagement": top_engagement_info,
        "top_hashtags": hashtag_counter.most_common(15),
        "authors": author_counter.most_common(20),
        "type_breakdown": dict(type_counter),
        "total_engagement": sum(
            t["like_count"] + t["retweet_count"] for t in roots_only
        ),
        "total_likes": sum(t["like_count"] for t in roots_only),
        "total_rts": sum(t["retweet_count"] for t in roots_only),
        "conversation_count": len(conv_ids),
    }


# ============================================================
# 3. プロンプト構築
# ============================================================
def _fmt_article(art: dict, max_len: int = 1500) -> str:
    """記事本文を切り詰め、切り詰め通知を末尾に付与"""
    body = art.get("text") or ""
    url = art.get("url", "")
    if len(body) > max_len:
        body = body[:max_len]
        suffix = f"...(以下{len(art.get('text','')) - max_len}字省略)"
    else:
        suffix = ""
    return f"📄 記事「{art.get('title','')}」: {body}{suffix} [url: {url}]"


def _fmt_pct(cur: int, prev: int) -> str:
    """増減パーセント文字列。prev=0 なら '-'."""
    if prev == 0:
        return "-" if cur == 0 else "(新規)"
    diff = cur - prev
    pct = (diff / prev) * 100
    sign = "+" if diff > 0 else ""
    return f"{sign}{diff} ({sign}{pct:.1f}%)"


def _fmt_tag_diff(
    cur_tags: List[tuple], prev_tags: List[tuple]
) -> str:
    """ハッシュタグ継続性分析テキストを生成。"""
    cur_set = set(tag for tag, _ in cur_tags)
    prev_set = set(tag for tag, _ in prev_tags)
    continued = cur_set & prev_set
    new_tags = cur_set - prev_set
    gone_tags = prev_set - cur_set
    parts = []
    if continued:
        parts.append(f"✅ 継続: {', '.join(sorted(continued))}")
    if new_tags:
        parts.append(f"🆕 新規: {', '.join(sorted(new_tags))}")
    if gone_tags:
        parts.append(f"❌ 消失: {', '.join(sorted(gone_tags))}")
    return "\n".join(parts)


def _conversation_groups(
    report_data: List[Dict[str, Any]],
) -> Dict[Optional[str], List[Dict[str, Any]]]:
    """conversation_id でツイートをグループ化。None は会話なし単独ツイート用キー。"""
    groups: Dict[Optional[str], List[Dict[str, Any]]] = {}
    for item in report_data:
        cid = item["tweet"].get("conversation_id") or None
        groups.setdefault(cid, []).append(item)
    return groups


def build_user_prompt(
    category: str,
    date_str: str,
    report_data: List[Dict[str, Any]],
    stats: Dict[str, Any],
    *,
    prev_stats: Optional[Dict[str, Any]] = None,
    prev_date_str: Optional[str] = None,
) -> str:
    """AIに送るユーザープロンプトを構築。

    - カテゴリ別分析ガイドを先頭に挿入
    - 会話スレッド（conversation_id）単位でツイートをグループ化
    - 前日比較にはハッシュタグ継続性・消失・新規の分析も含める

    Args:
        prev_stats: 前日の統計（省略可）。あれば前日比較セクションを追加。
        prev_date_str: 前日の日付文字列（省略可、省略時は date_str から1日前を推測）。
    """
    lines: List[str] = []

    def L(s: str = ""):
        lines.append(s)

    L(f"## カテゴリ: {category} / 日付: {date_str}(JST)")
    L()

    # ---- カテゴリ分析ガイド ----
    guide = _get_category_guide(category)
    if guide:
        L("### このカテゴリ固有の分析注目点")
        L(guide.strip())
        L()

    # ---- 統計 ----
    L("## 事前集計統計（この数値を根拠として使うこと）")
    L(f"- 総ツイート数: {stats['total_tweets']}")
    L(f"- 総いいね数: {stats['total_likes']}")
    L(f"- 総RT数: {stats['total_rts']}")
    L(f"- 総エンゲージメント(いいね+RT): {stats['total_engagement']}")
    L(f"- 記事総数: {stats['total_articles']}")
    L(f"- 記事付きツイート数: {stats['tweets_with_articles']}")
    L(f"- ツイート種別内訳: {stats['type_breakdown']}")
    L(f"- 会話スレッド数: {stats.get('conversation_count', '-')}")
    L()

    L("### エンゲージメント上位10件")
    for e in stats["top_engagement"]:
        L(f"- {e['id']} (@{e['author']}) 👍{e['likes']} 🔁{e['rts']} = {e['total']}")
        L(f"  「{e['text_preview']}」")
    L()

    if stats["top_hashtags"]:
        L("### 頻出ハッシュタグ")
        for tag, cnt in stats["top_hashtags"]:
            L(f"- #{tag}: {cnt}回")
        L()

    # ---- 前日比較 ----
    if prev_stats is not None:
        if prev_date_str is None:
            try:
                dt = datetime.strptime(date_str, "%Y-%m-%d")
                prev_date_str = (dt - timedelta(days=1)).strftime("%Y-%m-%d")
            except ValueError:
                prev_date_str = "(不明)"
        L(f"## 前日比比較（前日: {prev_date_str}）")
        L(f"- ツイート数: {prev_stats['total_tweets']} → {stats['total_tweets']} ({_fmt_pct(stats['total_tweets'], prev_stats['total_tweets'])})")
        L(f"- いいね合計: {prev_stats['total_likes']} → {stats['total_likes']} ({_fmt_pct(stats['total_likes'], prev_stats['total_likes'])})")
        L(f"- RT合計: {prev_stats['total_rts']} → {stats['total_rts']} ({_fmt_pct(stats['total_rts'], prev_stats['total_rts'])})")
        L(f"- エンゲージメント合計: {prev_stats['total_engagement']} → {stats['total_engagement']} ({_fmt_pct(stats['total_engagement'], prev_stats['total_engagement'])})")
        L(f"- 記事数: {prev_stats['total_articles']} → {stats['total_articles']} ({_fmt_pct(stats['total_articles'], prev_stats['total_articles'])})")
        L()

        # ハッシュタグ継続性分析
        prev_tags = prev_stats.get("top_hashtags", [])
        cur_tags = stats.get("top_hashtags", [])
        if prev_tags or cur_tags:
            tag_diff = _fmt_tag_diff(cur_tags, prev_tags)
            if tag_diff:
                L("### ハッシュタグ継続性分析")
                L(tag_diff)
                L()

        # エンゲージメント上位の変化
        prev_top = prev_stats["top_engagement"][0] if prev_stats["top_engagement"] else None
        cur_top = stats["top_engagement"][0] if stats["top_engagement"] else None
        if prev_top or cur_top:
            L("### エンゲージメント上位の変化")
            if prev_top:
                L(f"- 前日1位: @{prev_top['author']}「{prev_top['text_preview']}」(👍{prev_top['likes']})")
            if cur_top:
                L(f"- 当日1位: @{cur_top['author']}「{cur_top['text_preview']}」(👍{cur_top['likes']})")
            L()

        # アクティブ投稿者の変化
        prev_authors = set(a for a, _ in prev_stats.get("authors", []))
        cur_authors = set(a for a, _ in stats.get("authors", []))
        new_authors = cur_authors - prev_authors
        gone_authors = prev_authors - cur_authors
        if new_authors:
            L(f"- 新規投稿者: {', '.join(sorted(new_authors))}")
        if gone_authors and len(gone_authors) <= 3:
            L(f"- 前日のみの投稿者: {', '.join(sorted(gone_authors))}")
        L()

    # ---- ツイート詳細（会話スレッド別） ----
    L("## ツイート一覧（会話スレッド別）")
    L()

    groups = _conversation_groups(report_data)

    # 会話スレッドあり → 先に表示
    thread_items = [(cid, items) for cid, items in groups.items() if cid is not None]
    standalone_items = groups.get(None, [])

    # 各スレッド内で時系列昇順にソート
    for cid, items in thread_items:
        items_sorted = sorted(items, key=lambda x: x["tweet"].get("created_at") or "")
        L(f"### 会話スレッド: {cid} ({len(items_sorted)}件)")
        for item in items_sorted:
            t = item["tweet"]
            tid = t["id"]
            author = t["author_handle"]
            likes = t["like_count"]
            rts = t["retweet_count"]
            text = t.get("display_text") or t["text"]

            # ツイート種別ラベル
            type_label = ""
            if t.get("is_reply"):
                type_label = " [返信]"
            elif t.get("is_quote"):
                type_label = " [引用]"
            elif t.get("is_retweet"):
                type_label = " [RT]"

            L(f"  - {tid} (@{author}){type_label} 👍{likes} 🔁{rts}")
            L(f"    {text}")

            # 関連ツイート（引用先/返信先/RT元）
            for rel in item["related"]:
                rel_text = (rel.get("display_text") or rel.get("text", ""))[:150]
                L(f"    └ [{rel['relation_type']}] @{rel['author_handle']}: {rel_text}")

            # 記事
            for art in item["articles"]:
                L(f"    {_fmt_article(art)}")
        L()

    # 会話なし（単独ツイート）
    if standalone_items:
        L("### 単独ツイート（会話なし）")
        for item in standalone_items:
            t = item["tweet"]
            tid = t["id"]
            author = t["author_handle"]
            likes = t["like_count"]
            rts = t["retweet_count"]
            text = t.get("display_text") or t["text"]

            type_label = ""
            if t.get("is_reply"):
                type_label = " [返信]"
            elif t.get("is_quote"):
                type_label = " [引用]"
            elif t.get("is_retweet"):
                type_label = " [RT]"

            L(f"  - {tid} (@{author}){type_label} 👍{likes} 🔁{rts}")
            L(f"    {text}")

            for rel in item["related"]:
                rel_text = (rel.get("display_text") or rel.get("text", ""))[:150]
                L(f"    └ [{rel['relation_type']}] @{rel['author_handle']}: {rel_text}")

            for art in item["articles"]:
                L(f"    {_fmt_article(art)}")
        L()

    # ---- 分析実行指示 ----
    L("## 分析指示")
    L("上記データをもとに、以下のJSONスキーマに従った分析レポートを生成してください。")
    L("1. overall_summary: その日の最重要ポイントを3-5文で要約")
    L("2. day_change_narrative: 前日から変わったことを記述（前日比較セクション参照）。変化がない場合は「前日から大きな変化なし」")
    L("3. sentiment_overview: 全体的な感情傾向（楽観的/悲観的/中立的/混在）とその根拠")
    L("4. trending_topics: 3つ以上の独立アカウントが言及した話題、またはエンゲージメントが突出した話題を抽出")
    L("5. notable_tweets: エンゲージメント上位や議論の起点となったツイートを3-5件選出。reasonは「誰の視点で」「何を明らかにし」「議論にどう影響したか」の3要素を含めること。ツイート内容の言い換え禁止")
    L("6. article_deep_dives: カテゴリ主要トピックに関連する記事を最大3件深掘り")
    L("7. key_personas: その日に影響力があったアカウント（最大5つ）")
    L("8. anomalies: 異常検知基準に該当する現象があればリスト。なければ空リスト")

    return "\n".join(lines)


# ============================================================
# 4. AI分析呼び出し（Gemini）
# ============================================================


def _is_rate_limit(e: BaseException) -> bool:
    """429 / RESOURCE_EXHAUSTED / quota 系エラーを判定"""
    msg = str(e).lower()
    return any(kw in msg for kw in ("429", "resource_exhausted", "quota exceeded", "rate_limit"))


@retry(
    retry=retry_if_exception(_is_rate_limit),
    wait=wait_exponential_jitter(initial=5, max=120, jitter=5),
    stop=stop_after_attempt(5),
)
def call_analysis(
    api_key: str,
    user_prompt: str,
    stats: Dict[str, Any],
    category: str = "",
    model_name: str = "gemini-3.6-flash",
) -> DailyReport:
    """Gemini APIを呼び出し、構造化レポートを取得。

    Args:
        api_key: Gemini API キー
        user_prompt: build_user_prompt で生成したプロンプト
        stats: compute_stats の戻り値（参照用、未使用）
        category: カテゴリ名（システムプロンプト選択用）
        model_name: Gemini モデル名（デフォルト gemini-3.6-flash）

    Returns:
        DailyReport インスタンス（response.parsed から直接）
    """
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        raise ImportError(
            "google-genai がインストールされていません。\n"
            "  pip install google-genai"
        )

    system_prompt = _get_system_prompt(category)

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model_name,
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
            response_schema=DailyReport,
        ),
    )

    if response.parsed is None:
        raise ValueError(
            f"Gemini response could not be parsed as DailyReport: {response.text[:500]}"
        )

    return response.parsed


# ============================================================
# 5. HTMLレンダリング（Jinja2）
# ============================================================


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ category }} レポート {{ date }}</title>
<style>
  *, *::before, *::after { box-sizing: border-box; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    max-width: 800px; margin: 0 auto; padding: 24px 16px;
    background: #fafafa; color: #1a1a1a; line-height: 1.7;
  }
  h1 { font-size: 1.6em; border-bottom: 3px solid #333; padding-bottom: 8px; }
  h2 { font-size: 1.3em; border-bottom: 2px solid #666; padding-bottom: 4px; margin-top: 32px; }
  h3 { font-size: 1.1em; margin-top: 24px; }
  .summary { background: #e8f4f8; padding: 16px; border-radius: 8px; margin: 16px 0; }
  .narrative {
    background: #f0f4e8; padding: 14px; border-radius: 8px; margin: 12px 0;
    border-left: 4px solid #4a7c2e;
  }
  .sentiment-badge {
    display: inline-block; padding: 2px 10px; border-radius: 12px;
    font-size: 0.85em; font-weight: bold;
  }
  .sentiment-positive { background: #d4edda; color: #155724; }
  .sentiment-negative { background: #f8d7da; color: #721c24; }
  .sentiment-mixed { background: #fff3cd; color: #856404; }
  .sentiment-neutral { background: #e2e3e5; color: #383d41; }
  .card {
    background: #fff; border: 1px solid #e0e0e0; border-radius: 8px;
    padding: 16px; margin: 12px 0; box-shadow: 0 1px 3px rgba(0,0,0,0.08);
  }
  .card-thread {
    border-left: 4px solid #6c757d;
  }
  .tweet-id { color: #888; font-size: 0.82em; font-family: monospace; }
  .tweet-embed { margin: 8px 0; }
  .tweet-embed .twitter-tweet { margin: 0 auto !important; }
  .anomaly { background: #fff3cd; border-left: 4px solid #ffc107; padding: 10px 14px; border-radius: 4px; margin: 8px 0; }
  .tag { display: inline-block; background: #e0e0e0; border-radius: 4px; padding: 0 6px; font-size: 0.85em; }
  .persona-tag {
    display: inline-block; background: #cce5ff; border-radius: 12px;
    padding: 2px 10px; margin: 2px; font-size: 0.85em;
  }
  .stats { display: flex; flex-wrap: wrap; gap: 8px; margin: 16px 0; }
  .stat-box {
    background: #fff; border: 1px solid #ddd; border-radius: 6px;
    padding: 8px 16px; text-align: center; flex: 1 0 120px;
  }
  .stat-box .num { font-size: 1.5em; font-weight: bold; }
  .stat-box .label { font-size: 0.78em; color: #666; }
  .stat-box .diff { font-size: 0.85em; display: block; }
  .diff-up { color: #1a7f37; }
  .diff-down { color: #cf222e; }
  .tweet-text, .article-text {
    background: #f8f9fa; border-left: 3px solid #6c757d;
    margin: 8px 0; padding: 8px 12px; font-size: 0.92em;
    white-space: pre-wrap; word-break: break-word;
  }
  .tweet-fallback { margin: 4px 0; font-size: 0.88em; }
  .tweet-fallback summary { color: #888; cursor: pointer; }
  .analysis-block { border-top: 1px solid #eee; padding-top: 8px; margin-top: 4px; }
  .analysis-reason { color: #555; font-size: 0.88em; }
  a { color: #1a0dab; text-decoration: none; }
  a:hover { text-decoration: underline; }
  ul { margin: 4px 0; padding-left: 20px; }
  footer { margin-top: 48px; font-size: 0.8em; color: #999; text-align: center; }
</style>
</head>
<body>
<h1>{{ category }} 日次レポート — {{ date }}</h1>

<div class="summary">{{ report.overall_summary }}</div>

{% if report.day_change_narrative %}
<div class="narrative"><strong>📈 前日からの変化:</strong> {{ report.day_change_narrative }}</div>
{% endif %}

<h2>📊 数字で見る一日</h2>
<div class="stats">
  <div class="stat-box"><div class="num">{{ stats.total_tweets }}</div><div class="label">ツイート数{% if diff_tweets_html %}{{ diff_tweets_html|safe }}{% endif %}</div></div>
  <div class="stat-box"><div class="num">{{ stats.total_likes }}</div><div class="label">いいね合計{% if diff_likes_html %}{{ diff_likes_html|safe }}{% endif %}</div></div>
  <div class="stat-box"><div class="num">{{ stats.total_rts }}</div><div class="label">RT合計{% if diff_rts_html %}{{ diff_rts_html|safe }}{% endif %}</div></div>
  <div class="stat-box"><div class="num">{{ stats.total_articles }}</div><div class="label">記事数{% if diff_articles_html %}{{ diff_articles_html|safe }}{% endif %}</div></div>
</div>

{% if report.sentiment_overview %}
<h2>💭 感情傾向</h2>
<div class="card">
  {% set s = report.sentiment_overview.lower() %}
  {% if '悲観' in s or 'ネガティブ' in s or 'negative' in s %}
    <span class="sentiment-badge sentiment-negative">悲観的</span>
  {% elif '楽観' in s or 'ポジティブ' in s or 'positive' in s %}
    <span class="sentiment-badge sentiment-positive">楽観的</span>
  {% elif '混在' in s or 'mixed' in s %}
    <span class="sentiment-badge sentiment-mixed">混在</span>
  {% else %}
    <span class="sentiment-badge sentiment-neutral">中立的</span>
  {% endif %}
  <p style="margin-top: 8px;">{{ report.sentiment_overview }}</p>
</div>
{% endif %}

{% if report.trending_topics %}
<h2>🔥 トレンドトピック</h2>
{% for t in report.trending_topics %}
<div class="card card-thread">
  <b>{{ t.topic }}</b>
  <p>{{ t.description }}</p>
  {% if t.related_tweet_ids %}
  <div class="tweet-id">関連: {{ t.related_tweet_ids | join(", ") }}</div>
  {% endif %}
</div>
{% endfor %}
{% endif %}

{% if report.notable_tweets %}
<h2>⭐ 注目ツイート</h2>
{% for n in report.notable_tweets %}
{% set tweet_url = n.tweet_url or ("https://x.com/i/web/status/" + n.tweet_id) %}
<div class="card">
  <div class="tweet-id">
    <a href="{{ tweet_url }}" target="_blank" rel="noopener">{{ n.tweet_id }}</a>
    <span class="tag">Xで開く</span>
  </div>
  {# Twitter Widgets.js 埋め込み #}
  <blockquote class="twitter-tweet" data-media-max-width="560" data-dnt="true">
    <a href="{{ tweet_url }}"></a>
  </blockquote>
  {# テキストフォールバック（ツイート削除時など） #}
  {% if n.tweet_text %}
  <details class="tweet-fallback">
    <summary>ツイート本文を表示（埋め込みが読めない場合）</summary>
    <blockquote class="tweet-text">{{ n.tweet_text }}</blockquote>
  </details>
  {% endif %}
  <div class="analysis-block">
    <p><strong>{{ n.one_line_summary }}</strong></p>
    <p class="analysis-reason">{{ n.reason }}</p>
  </div>
</div>
{% endfor %}
{% endif %}

{% if report.article_deep_dives %}
<h2>📄 記事詳細</h2>
{% for a in report.article_deep_dives %}
<div class="card">
  {% if a.article_url %}
  <b><a href="{{ a.article_url }}" target="_blank" rel="noopener">{{ a.article_title }}</a></b>
  {% else %}
  <b>{{ a.article_title }}</b>
  {% endif %}
  <span class="tweet-id">
    <a href="https://x.com/i/web/status/{{ a.tweet_id }}" target="_blank" rel="noopener">{{ a.tweet_id }}</a>
  </span>
  {% if a.article_text %}
  <blockquote class="article-text">{{ a.article_text }}</blockquote>
  {% endif %}
  <div class="analysis-block">
    <ul>{% for k in a.key_points %}<li>{{ k }}</li>{% endfor %}</ul>
    <p class="analysis-reason">{{ a.relevance }}</p>
  </div>
</div>
{% endfor %}
{% endif %}

{% if report.anomalies %}
<h2>⚠️ 異常検知</h2>
{% for x in report.anomalies %}
<div class="anomaly">{{ x }}</div>
{% endfor %}
{% endif %}

<footer>Generated by xscraper analyze — {{ date }}</footer>
<script async src="https://platform.twitter.com/widgets.js" charset="utf-8"></script>
</body>
</html>"""


def _diff_html(cur: int, prev: int, *, unit: str = "") -> str:
    """前日比のHTMLスパン文字列を生成。prev=0 → 空文字。"""
    if prev == 0:
        return ""
    diff = cur - prev
    if diff == 0:
        return ""
    pct = (diff / prev) * 100
    sign = "+" if diff > 0 else ""
    cls = "diff-up" if diff > 0 else "diff-down"
    return f'<span class="diff {cls}">{sign}{diff}{unit} ({sign}{pct:.1f}%)</span>'


def render_html(
    category: str,
    date_str: str,
    report: DailyReport,
    stats: Optional[Dict[str, Any]] = None,
    *,
    prev_stats: Optional[Dict[str, Any]] = None,
) -> str:
    """DailyReport → HTML 文字列。

    Args:
        category: カテゴリ名
        date_str: YYYY-MM-DD
        report: AI分析結果
        stats: compute_stats の戻り値（省略時は空統計で埋める）
        prev_stats: 前日の統計（省略可）。あれば前日比表示。

    Returns:
        HTML 文字列
    """
    try:
        from jinja2 import Environment
    except ImportError:
        raise ImportError(
            "jinja2 がインストールされていません。\n"
            "  pip install jinja2"
        )

    if stats is None:
        stats = {
            "total_tweets": 0,
            "total_likes": 0,
            "total_rts": 0,
            "total_articles": 0,
        }

    # 前日比 HTML 文字列
    ctx: Dict[str, Any] = {
        "diff_tweets_html": "",
        "diff_likes_html": "",
        "diff_rts_html": "",
        "diff_articles_html": "",
    }
    if prev_stats is not None:
        ctx["diff_tweets_html"] = _diff_html(
            stats["total_tweets"], prev_stats["total_tweets"]
        )
        ctx["diff_likes_html"] = _diff_html(
            stats["total_likes"], prev_stats["total_likes"]
        )
        ctx["diff_rts_html"] = _diff_html(
            stats["total_rts"], prev_stats["total_rts"]
        )
        ctx["diff_articles_html"] = _diff_html(
            stats["total_articles"], prev_stats["total_articles"]
        )

    env = Environment(autoescape=True)
    template = env.from_string(HTML_TEMPLATE)
    html = template.render(
        category=category,
        date=date_str,
        report=report,
        stats=stats,
        **ctx,
    )
    return html
