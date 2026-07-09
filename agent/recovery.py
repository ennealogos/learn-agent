"""
错误恢复模块：RecoveryState、指数退避重试、prompt_too_long 检测。
"""

import random
import time

from .config import (
    PRIMARY_MODEL, FALLBACK_MODEL,
    BASE_DELAY_MS, MAX_RETRIES, MAX_CONSECUTIVE_529
)


class RecoveryState:
    """在循环中跟踪错误恢复尝试状态。"""
    def __init__(self):
        self.has_escalated = False
        self.truncated_recovery_count = 0
        self.consecutive_529 = 0
        self.has_attempted_reactive_compact = False
        self.current_model = PRIMARY_MODEL


def retry_delay(attempt, retry_after=None):
    """带随机抖动的指数退避策略；若提供 Retry-After 则优先遵循。"""
    if retry_after:
        return retry_after
    base = min(BASE_DELAY_MS * (2 ** attempt), 32000) / 1000
    jitter = random.uniform(0, base * 0.25)
    return base + jitter


def with_retry(fn, state: RecoveryState):
    """对瞬时错误（429/529）采用指数退避重试；非瞬时错误直接抛出。"""
    for attempt in range(MAX_RETRIES):
        try:
            result = fn()
            state.consecutive_529 = 0
            return result
        except Exception as e:
            name = type(e).__name__
            msg = str(e).lower()

            # 429 请求过多
            if "ratelimit" in name.lower() or "429" in msg:
                delay = retry_delay(attempt)
                print(f"\033[33m> [429 rate limit] retry {attempt+1}/{MAX_RETRIES}"
                      f" wait {delay:.1f}s\033[0m")
                time.sleep(delay)
                continue

            # 529 服务过载
            if "overloaded" in name.lower() or "529" in msg or "overloaded" in msg:
                state.consecutive_529 += 1
                if state.consecutive_529 >= MAX_CONSECUTIVE_529:
                    if FALLBACK_MODEL:
                        state.current_model = FALLBACK_MODEL
                        state.consecutive_529 = 0
                        print(f"\033[31m> [529 x{MAX_CONSECUTIVE_529}]"
                              f" switching to {FALLBACK_MODEL}\033[0m")
                    else:
                        state.consecutive_529 = 0
                        print(f"\033[31m> [529 x{MAX_CONSECUTIVE_529}]"
                              f" no FALLBACK_MODEL configured, continuing retry\033[0m")
                delay = retry_delay(attempt)
                print(f"\033[33m> [529 overloaded] retry {attempt+1}/{MAX_RETRIES},"
                      f" wait {delay:.1f}s\033[0m")
                time.sleep(delay)
                continue

            # 非瞬时错误：立即抛出
            raise

    raise RuntimeError(f"Max retries ({MAX_RETRIES}) exceeded")


def is_prompt_too_long_error(e: Exception) -> bool:
    """检查 API 错误是否为提示词超限。"""
    msg = str(e).lower()
    return (
        ("prompt" in msg and "long" in msg)
        or "prompt_is_too_long" in msg
        or "context_length_exceeded" in msg
        or "max_context_window" in msg
        or "maximum context length" in msg
        or ("context" in msg and "length" in msg and "exceed" in msg)
        or "too many token" in msg
    )
