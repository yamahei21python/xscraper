"""カテゴリ管理 — ユーザーをカテゴリでグループ化 (YAML backend)

設定ファイル: config/users.yaml
旧ファイル: ~/.xscraper_categories.json（--migrate-categories で移行）
"""

import shutil
from datetime import datetime
from pathlib import Path
from typing import Dict, List

import yaml

from .colorful_tenacity import print_ok, print_warn, print_err

CATEGORY_FILE = Path(__file__).parent.parent / "config" / "users.yaml"
OLD_JSON_FILE = Path.home() / ".xscraper_categories.json"


def _load() -> Dict[str, List[str]]:
    """YAML 読み込み。ファイルなし → {}。"""
    if not CATEGORY_FILE.exists():
        return {}
    try:
        with open(CATEGORY_FILE, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return _validate(data)
    except (yaml.YAMLError, OSError) as e:
        print_warn(f"YAML読み込み失敗: {e}")
        return {}


def _validate(data: dict) -> Dict[str, List[str]]:
    """{categories: {...}} と {...} 両形式に対応。"""
    if not isinstance(data, dict):
        return {}
    source = data.get("categories", data)
    if not isinstance(source, dict):
        return {}
    result: Dict[str, List[str]] = {}
    for k, v in source.items():
        if isinstance(v, list):
            result[str(k)] = [str(u).lstrip("@") for u in v if isinstance(u, str)]
    return result


def _save(data: Dict[str, List[str]]):
    """カテゴリ → YAML 書き出し。"""
    CATEGORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(CATEGORY_FILE, "w", encoding="utf-8") as f:
        yaml.dump(
            {"categories": data},
            f,
            default_flow_style=False,
            allow_unicode=True,
            sort_keys=True,
        )


def add_user(category: str, user: str):
    """カテゴリにユーザー追加。"""
    data = _load()
    if category not in data:
        data[category] = []
    user = user.lstrip("@")
    if user not in data[category]:
        data[category].append(user)
        _save(data)
        print_ok(f"@{user} → [{category}] に追加")
    else:
        print_warn(f"@{user} は既に [{category}] に登録済み")


def remove_user(category: str, user: str):
    """カテゴリからユーザー削除。"""
    data = _load()
    if category not in data:
        print_err(f"カテゴリ [{category}] は存在しません")
        return
    user = user.lstrip("@")
    if user in data[category]:
        data[category].remove(user)
        if not data[category]:
            del data[category]
            print_ok(f"カテゴリ [{category}] を削除（ユーザー0件）")
        _save(data)
        print_ok(f"@{user} → [{category}] から削除")
    else:
        print_err(f"@{user} は [{category}] に登録されていません")


def list_categories() -> Dict[str, List[str]]:
    """全カテゴリ表示。"""
    data = _load()
    if not data:
        print_warn("カテゴリなし。 --category <name> --add-user <handle> で登録")
        return {}
    for cat, users in sorted(data.items()):
        handles = ", ".join(f"@{u}" for u in users)
        print_ok(f"[{cat}]: {handles}")
    return data


def get_users(category: str) -> List[str]:
    """カテゴリに属するユーザー一覧。"""
    data = _load()
    return data.get(category, [])


def get_all() -> Dict[str, List[str]]:
    """全カテゴリとユーザーのマップを返す（表示なし）。"""
    return _load()


def migrate_from_json() -> int:
    """~/.xscraper_categories.json → config/users.yaml に移行。

    Returns:
        移行した新規ユーザー数（重複はカウントしない）。
    """
    if not OLD_JSON_FILE.exists():
        print_warn(f"移行元ファイルなし: {OLD_JSON_FILE}")
        return 0

    import json

    try:
        old_data = json.loads(OLD_JSON_FILE.read_text())
    except (json.JSONDecodeError, OSError) as e:
        print_err(f"JSON読み込み失敗: {e}")
        return 0

    if not isinstance(old_data, dict):
        print_err("JSON形式が不正: dict ではありません")
        return 0

    # 既存YAMLとマージ
    yaml_data = _load()
    merged = {**yaml_data}
    total = 0
    for cat, users in old_data.items():
        if not isinstance(users, list):
            continue
        cleaned = [u.lstrip("@") for u in users if isinstance(u, str)]
        if cat not in merged:
            merged[cat] = []
        existing = set(merged[cat])
        for u in cleaned:
            if u not in existing:
                merged[cat].append(u)
                existing.add(u)
                total += 1

    _save(merged)

    # JSON → .bak.YYYYMMDD
    suffix = datetime.now().strftime("%Y%m%d")
    bak = OLD_JSON_FILE.with_suffix(f".bak.{suffix}")
    if not bak.exists():
        shutil.copy2(OLD_JSON_FILE, bak)
        print_ok(f"JSONバックアップ: {bak}")
    else:
        print_warn(f"バックアップ既存（上書き防止）: {bak}")

    print_ok(f"マイグレーション完了: {total} ユーザー移行")
    return total
