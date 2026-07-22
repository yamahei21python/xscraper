"""Apify API クライアント — 同期実行 + tenacity リトライ"""

from typing import Any, Dict, List
import requests
from .colorful_tenacity import apify_retry, print_step, print_ok, print_err


APIFY_API_BASE = "https://api.apify.com/v2"
ACTOR_ID = "scrapesmith~twitter-x-scraper-tweets-profiles-replies"


class ApifyClient:
    """Apify API クライアント (X Tweet Scraper 専用)"""

    def __init__(self, api_key: str, timeout_secs: int = 300):
        self.api_key = api_key
        self.timeout_secs = timeout_secs
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        })

    # ------------------------------------------------------------
    # 同期実行: run-sync-get-dataset-items
    # POST /v2/acts/{actorId}/run-sync-get-dataset-items
    # 応答: { "items": [...], "estimatedChargeUsd": ... }
    # ------------------------------------------------------------
    @apify_retry(max_attempts=3)
    def run_sync(self, run_input: dict) -> List[Dict[str, Any]]:
        """scrapesmith Twitter X Scraper を同期的に実行"""
        url = f"{APIFY_API_BASE}/acts/{ACTOR_ID}/run-sync-get-dataset-items"
        params = {
            "timeout": self.timeout_secs,
            "waitForFinish": self.timeout_secs,
        }

        print_step("Request", "Apify Actor 起動中...", "🚀")
        resp = self._session.post(url, params=params, json=run_input)
        resp.raise_for_status()

        data = resp.json()

        # 応答構造対応:
        #   - 直接 list が返るケース
        #   - {"items": [...], "estimatedChargeUsd": ...}
        if isinstance(data, list):
            items = data
            charge = 0
        else:
            items = data.get("items") or data.get("data", [])
            charge = data.get("estimatedChargeUsd", 0)

        print_ok(f"取得完了: {len(items)} 件")
        if charge:
            print_ok(f"推定費用: ${charge:.6f}")

        return items
