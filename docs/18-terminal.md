# 18 — 终端安全输出 (`terminal.py`)

## 概述

`terminal.py` 解决了一个微妙但重要的 UX 问题：当 Agent 在后台输出日志时，用户的输入提示符可能被覆盖或打断。

## 问题场景

```
Agent (input) >> 用户正在输入...  ← 提示符正在显示
[Agent 突然打印一条日志]           ← 这会破坏输入体验
用户看到的是混乱的输出
```

## 解决方案

```python
PROMPT = "\033[36m Agent (input) >> \033[0m"
prompt_active = False  # 由 input_reader 设置

def safe_print(text: str):
    """如果提示符正在显示（用户在输入），先清行再打印，然后重绘提示符。"""
    if not prompt_active:
        print(text)
        return

    # 保存用户已输入的内容
    line = ""
    if _HAS_READLINE:
        try:
            line = readline.get_line_buffer()
        except Exception:
            pass
    
    # 清空当前行 → 打印日志 → 重绘提示符 + 用户已输入内容
    sys.stdout.write(f"\r\033[K{text}\n")
    sys.stdout.write(PROMPT + line)
    sys.stdout.flush()
```

## 工作原理

1. **`prompt_active` 标志**：`input_reader` 线程在调用 `input()` 前后设置此标志
2. **检测到用户正在输入时**：
   - 使用 `\r\033[K` 清除当前行
   - 打印 Agent 的日志消息
   - 使用 `readline.get_line_buffer()` 获取用户已输入的内容
   - 重绘提示符 + 用户输入的内容
3. **空闲时**：直接 `print(text)`，不产生额外开销

## 视觉效果

```
# 正常情况（用户未在输入）
[Agent 日志直接打印]
> bash$ ls

# 用户输入中（提示符保护）
用户输入了 "List all Pytho"
                        ↓
[Agent 打印日志] → 清行 → 打印日志 → 重绘
Agent (input) >> List all Pytho   ← 输入内容完好无损
```

## readline 兼容性

```python
try:
    import readline
    _HAS_READLINE = True
except ImportError:
    _HAS_READLINE = False
```

- macOS/Linux 通常有 `readline`
- Windows 可能没有，此时优雅降级（无法保存用户输入内容，但不会崩溃）

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `main.py` | `input_reader` 设置 `prompt_active` 标志 |
| `hooks.py` | 所有 Hook 日志通过 `safe_print` 输出 |
| `agent_loop.py` | 所有 Agent 日志通过 `safe_print` 输出 |
| 几乎所有模块 | 凡是有 `print()` 的模块都替换为 `safe_print()` |

## 设计要点

1. **无侵入性**：其他模块只需将 `print` 替换为 `safe_print`，无需关心终端状态
2. **优雅降级**：无 `readline` 时仍能正常工作（只是无法保存输入内容）
3. **ANSI 转义码**：`\r\033[K` 清行 + 颜色代码 `\033[36m` 实现彩色提示符
4. **全局标志**：`prompt_active` 是模块级变量，所有线程共享
