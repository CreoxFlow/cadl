"""Shared error types, formatting, and path helpers for CADL."""
import os
from typing import Dict, List, Optional

def _safe_relpath(path: str, start=None) -> str:
    try:
        return os.path.relpath(path) if start is None else os.path.relpath(path, start)
    except ValueError:
        return path


class CadlError(Exception):
    def __init__(self, message: str, filename: str = "", line: int = 0, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.filename = filename
        self.line = line
        self.hint = hint


def format_error(err: CadlError, source_map: Dict[str, List[str]]) -> str:
    out = [f"error: {err.message}"]
    if err.filename and err.line > 0:
        out.append(f"  --> {err.filename}:{err.line}")
        lines = source_map.get(err.filename)
        if lines and 1 <= err.line <= len(lines):
            src_line = lines[err.line - 1].rstrip("\r\n")
            gutter = str(err.line)
            pad = " " * len(gutter)
            out.append(f"  {pad} |")
            out.append(f"  {gutter} | {src_line}")
            stripped = src_line.lstrip(" \t")
            lead = len(src_line) - len(stripped)
            carets = "^" * max(1, len(stripped))
            out.append(f"  {pad} | {' ' * lead}{carets}")
    if err.hint:
        out.append(f"  help: {err.hint}")
    return "\n".join(out)
