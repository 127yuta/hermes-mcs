"""MCSコマンドの日本語ヘルプと入力値を再掲しない引数エラーを共通化する。"""
import argparse
import re
import shutil
import sys
import unicodedata


# Keep an option, identifier or number intact. Wrap Japanese at a character
# boundary, keeping opening and closing punctuation with the adjacent text.
_TOKEN = re.compile(r"[「（【]*(?:[\x21-\x2b\x2d-\x7e]+|.)[,。、」）】！？]*")


def _cells(text):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in text)


def _wrap(text, width):
    for raw in text.split("\n"):
        line = ""
        used = 0
        for token in _TOKEN.findall(raw):
            size = _cells(token)
            if used and used + size > width:
                yield line.rstrip()
                line, used = "", 0
                if token.isspace():
                    continue
            line += token
            used += size
        yield line.rstrip()


def _columns():
    return min(108, max(40, shutil.get_terminal_size().columns - 2))


class _Help(argparse.HelpFormatter):
    """Wrap both the options and the prose in terminal cells instead of code points."""

    def __init__(self, *args, **kwargs):
        width = _columns()
        # In a narrow terminal leave the entire next line for the explanation.
        if width < 60:
            kwargs.setdefault("max_help_position", 6)
        super().__init__(*args, width=width, **kwargs)

    def _format_usage(self, *args, **kwargs):
        usage = super()._format_usage(*args, **kwargs)
        # argparse aligns continuations to the full command, which may leave
        # almost no room when a command has several levels.
        return re.sub(r"\n +(?=\S)", "\\n    ", usage)

    def _split_lines(self, text, width):
        return list(_wrap(text, width))

    def _fill_text(self, text, width, indent):
        lines = []
        for raw in text.split("\n"):
            if raw.startswith("  ") and _cells(raw) > width:
                first = "    " if raw.startswith("    ") else "  "
                lines.extend(indent + ("    " if i else first) + part
                             for i, part in enumerate(_wrap(raw.lstrip(), width - 4)))
            else:
                lines.extend(indent + part for part in _wrap(raw, width))
        return "\n".join(lines)


def terminal_value(value) -> str:
    """Keep a stored or remote value on one line, making invisible controls explicit."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]",
                  lambda m: f"\\u{ord(m[0]):04x}", str(value))


def terminal_text(text: str) -> str:
    """Fold interactive guidance without adding wraps to redirected output or command examples."""
    return _fold_lines(text) if sys.stdout.isatty() else text


def print_guidance(text: str) -> None:
    """Print human-readable guidance using the current terminal width."""
    print(terminal_text(text))


def operator_hint(text: str) -> None:
    """Keep instructions next to JSON for interactive users, outside machine output."""
    if sys.stderr.isatty() and sys.stdout.isatty():
        print(terminal_text(text), file=sys.stderr, flush=True)


def _fold_lines(output):
    # argparse still measures the usage synopsis and option labels itself.
    width = _columns()
    out = []
    for line in output.split("\n"):
        if _cells(line) <= width:
            out.append(line)
            continue
        indent = " " * min(4, len(line) - len(line.lstrip()))
        out.extend(indent + part for part in _wrap(line.lstrip(), width - len(indent)))
    return "\n".join(out)


def _display(output):
    return _fold_lines(output.replace("usage: ", "使い方: ", 1))


class JapaneseArgumentParser(argparse.ArgumentParser):
    error_title = "入力内容を確認してください。"

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("formatter_class", _Help)
        super().__init__(*args, **kwargs)
        if hasattr(self, "color"):
            self.color = False
        self._positionals.title = "操作"
        self._optionals.title = "オプション"
        for action in self._actions:
            if isinstance(action, argparse._HelpAction):
                action.help = "この説明を表示して終了する"

    def format_help(self):
        return _display(super().format_help())

    def format_usage(self):
        return _display(super().format_usage())

    def guidance_error(self, instruction):
        """Only pass application-authored instructions, never user input."""
        self.print_usage(sys.stderr)
        self.exit(2, _display(f"{self.error_title}\n{instruction}\n{self.prog} --help で指定方法を確認できます。\n"))

    def error(self, message):
        # Even an invalid choice or an unknown option can contain a patient
        # name, credential or terminal control sequence. Show only known labels.
        for action in self._actions:
            if not action.option_strings:
                continue
            label = "/".join(action.option_strings)
            if message.startswith("argument " + label + ":"):
                if isinstance(action.choices, (tuple, list)) and len(action.choices) <= 8:
                    options = " / ".join(map(str, action.choices))
                    self.guidance_error(f"{label} に指定できる値は {options} です。")
                self.guidance_error(f"{label} の値と、指定できる組み合わせを確認してください。")
        if message.startswith("unrecognized arguments:"):
            self.guidance_error("認識できない引数があります。オプション名と、値を置く位置を確認してください。")
        if "arguments are required:" in message:
            self.guidance_error("必須の操作またはオプションが足りません。")
        self.guidance_error("操作名とオプションを確認してください。")
