"""設定管理 — .env 読み込み + データディレクトリ"""

import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

# データディレクトリ（DB保存先など）
DATA_DIR = Path(__file__).parent.parent / "data"
DATA_DIR.mkdir(exist_ok=True)
DEFAULT_DB_PATH = str(DATA_DIR / "xscraper.db")


def load_config(env_path: Optional[str] = None) -> dict:
    """.env ファイルを読み込み、設定辞書を返す"""
    if env_path is None:
        env_path = Path(__file__).parent.parent / ".env"

    load_dotenv(dotenv_path=env_path)

    api_key = os.getenv("APIFY_API_KEY", "").strip()
    timeout_str = os.getenv("APIFY_TIMEOUT_SECS", "300").strip()

    if not api_key:
        raise ConfigError(
            "APIFY_API_KEY が設定されていません。\n"
            "  .env ファイルに APIFY_API_KEY=your_key を記入してください。\n"
            "  または環境変数 APIFY_API_KEY を設定してください。"
        )

    return {
        "api_key": api_key,
        "timeout_secs": max(30, min(600, int(timeout_str))),
    }


def load_ai_config(env_path: Optional[str] = None) -> dict:
    """.env から Gemini API キーを読み込む"""
    if env_path is None:
        env_path = Path(__file__).parent.parent / ".env"

    load_dotenv(dotenv_path=env_path)

    api_key = os.getenv("GEMINI_API_KEY", "").strip()

    if not api_key:
        raise ConfigError(
            "GEMINI_API_KEY が設定されていません。\n"
            "  .env ファイルに GEMINI_API_KEY=your_key を記入してください。\n"
            "  または環境変数 GEMINI_API_KEY を設定してください。"
        )

    return {"api_key": api_key}


class ConfigError(Exception):
    """設定エラー"""
    pass
