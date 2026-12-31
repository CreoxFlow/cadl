"""Shared error types, structured error codes, source spans, and rustc-grade formatting for CADL."""
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


def _safe_relpath(path: str, start=None) -> str:
    try:
        return os.path.relpath(path) if start is None else os.path.relpath(path, start)
    except ValueError:
        return path


@dataclass
class SourceSpan:
    """1-based source location span (end_col is exclusive)."""
    filename: str
    line: int
    col: int = 1
    end_col: int = 0
    label: str = ""


# Structured CADL v13 Error Code Registry (E0001+)
ERROR_CATALOG: Dict[str, str] = {
    # E00xx: Lexer & Syntax
    "E0001": "unexpected character",
    "E0002": "unterminated string or interpolation error",
    "E0003": "invalid numeric or array length literal",
    "E0010": "unexpected token",
    "E0011": "expected token",
    "E0012": "invalid syntax construct",
    # E01xx: Modules, Imports, Visibility & C Interop
    "E0101": "module or file not found",
    "E0102": "item not found in module",
    "E0103": "private item access violation",
    "E0104": "duplicate declaration",
    "E0105": "cyclic alias or import",
    "E0106": "C interop / header error",
    "E0107": "invalid module item kind",
    # E02xx: Name Resolution
    "E0201": "undefined variable",
    "E0202": "undefined function",
    "E0203": "undefined type",
    "E0204": "undefined struct field",
    "E0205": "undefined method",
    "E0206": "undefined enum variant",
    "E0207": "unknown loop label",
    # E03xx: Type Checking, Generics, Match & Control Flow
    "E0301": "type mismatch",
    "E0302": "wrong number of arguments",
    "E0303": "invalid operator or call target",
    "E0304": "non-exhaustive match",
    "E0305": "invalid '?' try operator usage",
    "E0306": "generic type or trait bound error",
    "E0307": "invalid struct literal",
    "E0308": "invalid indexing or array/tuple bounds",
    "E0309": "invalid format specifier",
    "E0310": "invalid control flow statement",
    "E0311": "invalid trait implementation",
    "E0312": "invalid entry point (main)",
    "E0313": "invalid type cast",
    "E0314": "recursive value type",
    "E0315": "invalid assignment target",
    # E04xx: Ownership, Lifetimes, Escape & Concurrency Safety
    "E0401": "use of moved value",
    "E0402": "use of freed value",
    "E0403": "double free, double close, or double join",
    "E0404": "value moved or freed inside loop or branch",
    "E0405": "move conflicts with deferred cleanup",
    "E0406": "stack reference escape",
    "E0407": "arena resource escape",
    "E0408": "unsafe concurrency capture in spawn",
    "E0409": "operation on closed channel or joined task",
    # E05xx: Backend / Codegen Guard
    "E0501": "unsupported codegen construct or reserved identifier",
    "E0502": "backend compilation error",
}


def classify_error_code(message: str) -> str:
    """Deterministically map any CADL diagnostic message to its structured E0xxx code."""
    m = message.lower()

    # Ownership & concurrency (E04xx)
    if "double-free" in m or "double-join" in m or "double-close" in m:
        return "E0403"
    if "use-after-free risk" in m and "defer" in m:
        return "E0405"
    if "use-after-free" in m:
        return "E0402"
    if "cannot free moved value" in m or "use of moved value" in m:
        return "E0401"
    if "inside loop" in m and ("moved" in m or "freed" in m or "joined" in m):
        return "E0404"
    if "escape error" in m and "arena" in m:
        return "E0407"
    if "escape error" in m:
        return "E0406"
    if "concurrency safety error" in m or "inside 'spawn'" in m:
        return "E0408"
    if "closed channel" in m or "already-joined task" in m:
        return "E0409"

    # Lexer & syntax (E00xx)
    if "unexpected character" in m:
        return "E0001"
    if "unterminated" in m or "interpolated string" in m or "unclosed '{'" in m or "empty '{}'" in m:
        return "E0002"
    if "array length must be" in m or "repeat array length" in m:
        return "E0003"
    if m.startswith("expected "):
        return "E0011"
    if "unexpected token" in m:
        return "E0010"
    if "positional argument cannot follow" in m or "tuple destructuring" in m or "'parallel_for' requires" in m or "indexed 'for " in m or "'pub' can only precede" in m:
        return "E0012"

    # Modules, imports, visibility & C interop (E01xx)
    if "file not found" in m or "cannot find module" in m or "cannot resolve" in m or "package" in m and "not found" in m:
        return "E0101"
    if "is private" in m:
        return "E0103"
    if "has no item" in m:
        return "E0102"
    if "duplicate " in m or "already defined" in m or "redefinition" in m:
        return "E0104"
    if "cyclic " in m or "circular " in m:
        return "E0105"
    if "c header" in m or "extern \"c\"" in m or "c_import" in m or "header not found" in m or "c interop" in m:
        return "E0106"
    if "is not a type" in m or "is not a function" in m or "cannot access" in m and "as a value" in m:
        return "E0107"

    # Name resolution (E02xx)
    if "undefined variable" in m or "unknown variable" in m or "unknown identifier" in m:
        return "E0201"
    if "undefined function" in m or "unknown function" in m:
        return "E0202"
    if "unknown type" in m or "undefined type" in m or "unknown struct" in m or "undefined struct" in m or "unknown enum" in m or "unknown trait" in m:
        return "E0203"
    if "has no field" in m or "unknown field" in m or "undefined field" in m:
        return "E0204"
    if "has no method" in m or "unknown method" in m or "undefined method" in m:
        return "E0205"
    if "has no variant" in m or "unknown variant" in m:
        return "E0206"
    if "unknown loop label" in m or "unknown label" in m:
        return "E0207"

    # Type checking, generics, match, control flow (E03xx)
    if "non-exhaustive" in m or "match" in m and "missing" in m:
        return "E0304"
    if "'?' operator" in m or "try operator" in m or "operator '?'" in m or "cannot use '?'" in m:
        return "E0305"
    if "trait bound" in m or "generic" in m or "type parameter" in m or "type argument" in m:
        return "E0306"
    if "missing field" in m or "struct literal" in m:
        return "E0307"
    if "format specifier" in m or "f-string" in m:
        return "E0309"
    if "argument" in m and ("expected" in m or "takes" in m or "too many" in m or "too few" in m or "arity" in m or "missing required" in m or "unknown named" in m):
        return "E0302"
    if "recursive" in m and "struct" in m:
        return "E0314"
    if "cannot assign to" in m or "not an lvalue" in m or "immutable" in m or "constant" in m and "assign" in m:
        return "E0315"
    if "index" in m or "array length" in m or "out of bounds" in m or "tuple" in m and "length" in m:
        return "E0308"
    if "break" in m or "continue" in m or "return" in m and ("outside" in m or "missing" in m):
        return "E0310"
    if "trait" in m or "impl" in m:
        return "E0311"
    if "main" in m and ("entry" in m or "signature" in m or "missing" in m):
        return "E0312"
    if "cast" in m or "'as'" in m:
        return "E0313"
    if "operator" in m or "cannot call" in m or "not callable" in m or "modulo" in m or "bitwise" in m:
        return "E0303"
    if "type mismatch" in m or "cannot assign" in m or "expected" in m or "incompatible" in m or "void" in m:
        return "E0301"

    return "E0301"


class CadlError(Exception):
    def __init__(
        self,
        message: str,
        filename: str = "",
        line: int = 0,
        hint: str = "",
        *,
        code: str = "",
        col: int = 0,
        end_col: int = 0,
        label: str = "",
        notes: Optional[List[Tuple[str, int, int, int, str]]] = None,
        suggestion: Optional[str] = None,
        focus: str = "",
    ):
        super().__init__(message)
        self.message = message
        self.filename = filename
        self.line = line
        self.hint = hint
        self.code = code or classify_error_code(message)
        self.col = col
        self.end_col = end_col
        self.label = label
        self.notes: List[Tuple[str, int, int, int, str]] = list(notes) if notes else []
        self.suggestion = suggestion or ""
        self.focus = focus


def _lookup_source_lines(filename: str, source_map: Dict[str, List[str]]) -> Optional[List[str]]:
    if not filename:
        return None
    if filename in source_map:
        return source_map[filename]
    abs_fn = os.path.abspath(filename)
    if abs_fn in source_map:
        return source_map[abs_fn]
    for k, v in source_map.items():
        try:
            if os.path.abspath(k) == abs_fn:
                return v
        except Exception:
            pass
    if os.path.isfile(filename):
        try:
            with open(filename, "r", encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
            source_map[filename] = lines
            return lines
        except OSError:
            return None
    return None


def _infer_col_span(src_line: str, message: str, focus: str = "") -> Tuple[int, int]:
    """Infer 1-based (col, end_col) on src_line when explicit col was not provided."""
    stripped = src_line.lstrip(" \t")
    lead = len(src_line) - len(stripped)
    fallback = (lead + 1, lead + 1 + max(1, len(stripped)))

    candidates: List[str] = []
    if focus:
        candidates.append(focus)
    # Extract single-quoted identifiers/tokens from message (skip long type descriptions)
    for m in re.finditer(r"'([^']{1,48})'", message):
        tok = m.group(1)
        if tok and tok not in ("void", "i32", "i64", "f32", "f64", "bool", "str", "u8", "u32", "u64"):
            candidates.append(tok)

    for cand in candidates:
        # Prefer whole-word match for identifier-like tokens
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", cand):
            m = re.search(rf"(?<![A-Za-z0-9_]){re.escape(cand)}(?![A-Za-z0-9_])", src_line)
            if m:
                return (m.start() + 1, m.end() + 1)
        idx = src_line.find(cand)
        if idx != -1:
            return (idx + 1, idx + 1 + len(cand))

    return fallback


def _resolve_span(
    src_line: str,
    col: int,
    end_col: int,
    message: str,
    focus: str = "",
) -> Tuple[int, int]:
    if col > 0:
        c1 = min(col, max(1, len(src_line) + 1))
        c2 = end_col if end_col > c1 else c1 + 1
        return (c1, c2)
    return _infer_col_span(src_line, message, focus=focus)


def format_error(err: CadlError, source_map: Dict[str, List[str]], color: bool = False) -> str:
    """Format a CadlError in rustc-grade diagnostic style with error code, file:line:col, carets, notes, and help."""
    red = "\033[1;31m" if color else ""
    blue = "\033[1;34m" if color else ""
    cyan = "\033[1;36m" if color else ""
    yellow = "\033[1;33m" if color else ""
    bold = "\033[1m" if color else ""
    reset = "\033[0m" if color else ""

    code = err.code or classify_error_code(err.message)
    out = [f"{red}error[{code}]{reset}{bold}: {err.message}{reset}"]

    lines = _lookup_source_lines(err.filename, source_map)
    primary_col = err.col
    primary_end_col = err.end_col
    src_line: Optional[str] = None

    if err.filename and err.line > 0:
        if lines and 1 <= err.line <= len(lines):
            src_line = lines[err.line - 1].rstrip("\r\n")
            primary_col, primary_end_col = _resolve_span(
                src_line, err.col, err.end_col, err.message, focus=err.focus
            )
        else:
            primary_col = max(1, err.col) if err.col > 0 else 1
            primary_end_col = max(primary_col + 1, err.end_col)

        # Compute gutter width across primary line and any same-file notes
        same_file_notes: List[Tuple[int, int, int, str]] = []
        other_file_notes: List[Tuple[str, int, int, int, str]] = []
        for n_file, n_line, n_col, n_end, n_lbl in err.notes:
            if n_line <= 0:
                continue
            nf = n_file or err.filename
            if nf == err.filename or (nf and err.filename and os.path.abspath(nf) == os.path.abspath(err.filename)):
                if n_line != err.line:
                    same_file_notes.append((n_line, n_col, n_end, n_lbl))
            else:
                other_file_notes.append((nf, n_line, n_col, n_end, n_lbl))

        max_line = max([err.line] + [n[0] for n in same_file_notes])
        gutter_w = len(str(max_line))
        pad = " " * gutter_w

        out.append(f"  {blue}-->{reset} {err.filename}:{err.line}:{primary_col}")

        if src_line is not None:
            out.append(f"  {pad} {blue}|{reset}")

            # Render earlier same-file notes before primary line
            earlier = sorted([n for n in same_file_notes if n[0] < err.line], key=lambda x: x[0])
            later = sorted([n for n in same_file_notes if n[0] > err.line], key=lambda x: x[0])

            def _emit_note_line(n_line: int, n_col: int, n_end: int, n_lbl: str):
                if lines and 1 <= n_line <= len(lines):
                    n_src = lines[n_line - 1].rstrip("\r\n")
                    nc1, nc2 = _resolve_span(n_src, n_col, n_end, n_lbl or err.message, focus=err.focus)
                    g = str(n_line).rjust(gutter_w)
                    out.append(f"  {blue}{g} |{reset} {n_src}")
                    dashes = "-" * max(1, nc2 - nc1)
                    lbl_s = f" {n_lbl}" if n_lbl else ""
                    out.append(f"  {pad} {blue}|{reset} {' ' * (nc1 - 1)}{blue}{dashes}{lbl_s}{reset}")

            for idx, (n_line, n_col, n_end, n_lbl) in enumerate(earlier):
                _emit_note_line(n_line, n_col, n_end, n_lbl)
                next_ln = earlier[idx + 1][0] if idx + 1 < len(earlier) else err.line
                if next_ln - n_line > 1:
                    out.append(f"  {blue}...{reset}")

            # Primary error line + carets
            g = str(err.line).rjust(gutter_w)
            out.append(f"  {blue}{g} |{reset} {src_line}")
            carets = "^" * max(1, primary_end_col - primary_col)
            lbl_s = f" {err.label}" if err.label else ""
            out.append(f"  {pad} {blue}|{reset} {' ' * (primary_col - 1)}{red}{carets}{lbl_s}{reset}")

            # Render later same-file notes after primary line
            prev_ln = err.line
            for n_line, n_col, n_end, n_lbl in later:
                if n_line - prev_ln > 1:
                    out.append(f"  {blue}...{reset}")
                _emit_note_line(n_line, n_col, n_end, n_lbl)
                prev_ln = n_line

            out.append(f"  {pad} {blue}|{reset}")

        # Render cross-file notes if any
        for nf, n_line, n_col, n_end, n_lbl in other_file_notes:
            n_lines = _lookup_source_lines(nf, source_map)
            nc1 = max(1, n_col) if n_col > 0 else 1
            out.append(f"  {cyan}note{reset}: {n_lbl}")
            out.append(f"   {blue}-->{reset} {nf}:{n_line}:{nc1}")
            if n_lines and 1 <= n_line <= len(n_lines):
                n_src = n_lines[n_line - 1].rstrip("\r\n")
                nc1, nc2 = _resolve_span(n_src, n_col, n_end, n_lbl or err.message)
                ng = str(n_line)
                npad = " " * len(ng)
                out.append(f"   {npad} {blue}|{reset}")
                out.append(f"   {blue}{ng} |{reset} {n_src}")
                out.append(f"   {npad} {blue}|{reset} {' ' * (nc1 - 1)}{blue}{'-' * max(1, nc2 - nc1)}{reset}")

    if err.hint:
        out.append(f"  {cyan}help{reset}: {err.hint}")
    if err.suggestion:
        out.append(f"  {yellow}suggestion{reset}: {err.suggestion}")
    return "\n".join(out)
