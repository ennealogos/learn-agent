"""
终端安全输出：防止 agent_loop 的 print 与 input() 提示符重叠。

用法：
  在 input_reader 的 input() 前后设置 prompt_active 标志；
  所有 agent 内部 print 替换为 safe_print。
"""

import sys

try:
    import readline
    _HAS_READLINE = True
except ImportError:
    _HAS_READLINE = False

PROMPT = "\033[36m Agent (input) >> \033[0m"
prompt_active = False  # input_reader 设置，表示终端正在等待用户输入


def safe_print(text: str):
    """如果提示符正在显示（用户在输入），先清行再打印，然后重绘提示符。"""
    if not prompt_active:
        print(text)
        return

    line = ""
    if _HAS_READLINE:
        try:
            line = readline.get_line_buffer()
        except Exception:
            pass
    sys.stdout.write(f"\r\033[K{text}\n")
    sys.stdout.write(PROMPT + line)
    sys.stdout.flush()
