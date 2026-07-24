# 16 — 错误恢复与重试 (`recovery.py`)

## 概述

`recovery.py` 实现了 Agent 的**错误恢复与 API 调用重试**机制，处理 LLM API 调用中的常见错误：速率限制（429）、服务过载（529）、提示词超长、输出截断等。

## 核心类

### RecoveryState

```python
class RecoveryState:
    def __init__(self):
        self.has_escalated = False              # 是否已升级 max_tokens
        self.truncated_recovery_count = 0       # 输出截断恢复次数
        self.consecutive_529 = 0                # 连续 529 错误计数
        self.has_attempted_reactive_compact = False  # 是否已尝试响应式压缩
        self.current_model = PRIMARY_MODEL       # 当前使用的模型
```

**状态追踪**：在整个 `agent_loop` 生命周期中跟踪错误恢复状态，防止重复尝试无效的恢复策略。

## 指数退避重试

### 延迟计算

```python
def retry_delay(attempt, retry_after=None):
    """带随机抖动的指数退避策略。"""
    if retry_after:
        return retry_after  # 优先遵循服务器建议
    
    base = min(BASE_DELAY_MS * (2 ** attempt), 32000) / 1000  # 上限 32 秒
    jitter = random.uniform(0, base * 0.25)  # 25% 随机抖动
    return base + jitter
```

**退避计算**：
- 第 1 次重试：BASE + 0~25% 抖动
- 第 2 次重试：BASE×2 + 0~25% 抖动
- 第 3 次重试：BASE×4 + 0~25% 抖动
- ...
- 上限 32 秒后不再翻倍

**为什么需要随机抖动？**
防止多个 Agent/线程同时重试造成的**惊群效应**（thundering herd）。

### 重试逻辑

```python
def with_retry(fn, state: RecoveryState):
    for attempt in range(MAX_RETRIES):
        try:
            result = fn()
            state.consecutive_529 = 0  # 成功则重置计数器
            return result
        except Exception as e:
            name = type(e).__name__
            msg = str(e).lower()

            # 429: 速率限制 → 等待并重试
            if "ratelimit" in name.lower() or "429" in msg:
                delay = retry_delay(attempt)
                time.sleep(delay)
                continue

            # 529: 服务过载 → 可能切换备用模型
            if "overloaded" in name.lower() or "529" in msg or "overloaded" in msg:
                state.consecutive_529 += 1
                if state.consecutive_529 >= MAX_CONSECUTIVE_529:
                    if FALLBACK_MODEL:
                        state.current_model = FALLBACK_MODEL
                        print(f"[529 x{MAX_CONSECUTIVE_529}] switching to {FALLBACK_MODEL}")
                delay = retry_delay(attempt)
                time.sleep(delay)
                continue

            # 非瞬时错误：立即抛出
            raise

    raise RuntimeError(f"Max retries ({MAX_RETRIES}) exceeded")
```

**三类错误的处理策略**：

| 错误类型 | 策略 | 原因 |
|---------|------|------|
| 429 (Rate Limit) | 指数退避重试 | 瞬时错误，等待后恢复 |
| 529 (Overloaded) | 指数退避 + 模型切换 | 持续过载时切换到备用模型 |
| 其他错误 | 立即抛出 | 非瞬时错误，重试无意义 |

### 模型切换策略

```python
if state.consecutive_529 >= MAX_CONSECUTIVE_529:
    state.current_model = FALLBACK_MODEL
```

- 连续 N 次（默认 3 次）529 错误 → 切换到 `deepseek-v4-flash`
- `deepseek-v4-flash` 是轻量级模型，延迟更低，过载概率更小
- 切换后仍然重试（不立即放弃）

## 提示词超长检测

```python
def is_prompt_too_long_error(e: Exception) -> bool:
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
```

**兼容性**：不同的 API 提供商使用不同的错误消息，这个函数用多个条件覆盖了各种可能的表述。

## 输出截断恢复

当 LLM 的回复被截断（`finish_reason == "length"`）时，`agent_loop` 中的处理逻辑：

```python
if response.choices[0].finish_reason == "length":
    state.truncated_recovery_count += 1
    if state.truncated_recovery_count < MAX_RECOVERY_RETRIES:
        if not state.has_escalated:
            max_tokens = ESCALATED_MAX_TOKENS  # 升级 token 限制
            state.has_escalated = True
        messages.append({
            "role": "user",
            "content": CONTINUATION_PROMPT  # "Continue from where you stopped."
        })
        continue  # 继续循环，让 LLM 补充输出
```

**恢复策略**：
1. 第一次截断：升级 `max_tokens`（从 DEFAULT → ESCALATED）
2. 追加 `CONTINUATION_PROMPT` 让 LLM 继续
3. 最多尝试 `MAX_RECOVERY_RETRIES` 次

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `agent_loop.py` | 所有 API 调用包装在 `with_retry` 中 |
| `compression.py` | `is_prompt_too_long_error` 触发 `reactive_compact` |
| `config.py` | 使用 `PRIMARY_MODEL`、`FALLBACK_MODEL`、`MAX_RETRIES` 等配置 |

## 设计要点

1. **分类处理**：429（瞬时）vs 529（可能持久）vs 其他（直接抛出）
2. **指数退避 + 抖动**：标准的分布式系统重试策略
3. **渐进式降级**：重试 → 切换模型 → 最终放弃
4. **状态可追踪**：`RecoveryState` 记录所有恢复尝试
5. **语义匹配**：`is_prompt_too_long_error` 用关键词而非精确匹配，兼容不同 API 的错误格式
