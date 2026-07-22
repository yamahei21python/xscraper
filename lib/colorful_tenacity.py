"""色付きリトライデコレータ — colorful + tenacity 統合"""

from datetime import datetime

import colorful
from tenacity import (
    before_sleep_log,
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
)

import logging

logger = logging.getLogger("xscraper")


def _colorful_before_sleep(retry_state):
    """リトライ前に色付きログを出力"""
    attempt = retry_state.attempt_number
    wait = retry_state.next_action.sleep
    exc = retry_state.outcome.exception()
    msg = f"  Retry #{attempt}: waiting {wait:.1f}s | {exc.__class__.__name__}: {exc}"
    print(colorful.yellow(msg))


def apify_retry(
    max_attempts: int = 3,
    min_wait: int = 2,
    max_wait: int = 30,
):
    """Apify API 用リトライデコレータ
    - 429 (Rate Limit) → リトライ
    - 5xx (Server Error) → リトライ
    - ConnectionError → リトライ
    - その他 → 即時例外
    """
    from requests.exceptions import ConnectionError, HTTPError, Timeout

    def _predicate(exc):
        if isinstance(exc, (ConnectionError, Timeout)):
            return True
        if isinstance(exc, HTTPError):
            status = exc.response.status_code if exc.response is not None else 0
            return status in (429,) or (500 <= status < 600)
        return False

    def decorator(fn):
        return retry(
            retry=retry_if_exception_type(
                (ConnectionError, HTTPError, Timeout)
            ),
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=min_wait, max=max_wait),
            before_sleep=_colorful_before_sleep,
            reraise=True,
        )(fn)
    return decorator


def print_step(label: str, msg: str = "", emoji: str = ""):
    """統一された色付きステップログ出力"""
    ts = datetime.now().strftime("%H:%M:%S")
    print(f" {colorful.cyan(f'[{ts}]')} {emoji} {colorful.bold(label)} {msg}")


def print_ok(msg: str):
    print(f"  {colorful.green('✓')} {msg}")


def print_err(msg: str):
    print(f"  {colorful.red('✗')} {msg}")


def print_warn(msg: str):
    print(f"  {colorful.yellow('⚠')} {msg}")
