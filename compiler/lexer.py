"""CADL Lexer — tokenizes .cadl source into Token streams with exact file:line:col spans."""
import re
from dataclasses import dataclass
from typing import List

from .errors import CadlError

KEYWORDS = {
    "import", "extern", "enum", "match", "struct", "fn", "let", "mut",
    "arena", "soa", "pool", "handle", "vec", "map", "defer", "for", "parallel_for", "in", "while", "if", "else",
    "return", "break", "continue", "true", "false", "null", "impl", "trait", "interface", "dyn", "use", "as", "const", "type", "pub",
}

TOKEN_SPEC = [
    ("COMMENT",  r"//[^\n]*"),
    ("HEX",      r"0[xX][0-9a-fA-F]+"),
    ("FLOAT",    r"\d+\.\d+"),
    ("INT",      r"\d+"),
    ("FSTRING",  r"[f$]\"(?:[^\"\\\n]|\\.)*\""),
    ("STRING",   r"\"(?:[^\"\\\n]|\\.)*\""),
    ("UNTERM_FSTRING", r"[f$]\"(?:[^\"\\\n]|\\.)*"),
    ("UNTERM_STRING",  r"\"(?:[^\"\\\n]|\\.)*"),
    ("FATARROW", r"=>"),
    ("ARROW",    r"->"),
    ("COLON2",   r"::"),
    ("DOTDOTEQ", r"\.\.="),
    ("DOTDOT",   r"\.\."),
    ("LABEL",    r"'[A-Za-z_][A-Za-z0-9_]*"),
    ("SHLEQ",    r"<<="),
    ("SHREQ",    r">>="),
    ("PLUSEQ",   r"\+="),
    ("MINUSEQ",  r"-="),
    ("STAREQ",   r"\*="),
    ("SLASHEQ",  r"/="),
    ("AMPEQ",    r"&="),
    ("PIPEEQ",   r"\|="),
    ("CARETEQ",  r"\^="),
    ("SHL",      r"<<"),
    ("SHR",      r">>"),
    ("EQEQ",     r"=="),
    ("NEQ",      r"!="),
    ("LTE",      r"<="),
    ("GTE",      r">="),
    ("ANDAND",   r"&&"),
    ("OROR",     r"\|\|"),
    ("AMP",      r"&"),
    ("PIPE",     r"\|"),
    ("CARET",    r"\^"),
    ("TILDE",    r"~"),
    ("IDENT",    r"[A-Za-z_][A-Za-z0-9_]*"),
    ("PLUS",     r"\+"),
    ("MINUS",    r"-"),
    ("STAR",     r"\*"),
    ("SLASH",    r"/"),
    ("PERCENT",  r"%"),
    ("EQ",       r"="),
    ("LT",       r"<"),
    ("GT",       r">"),
    ("LPAREN",   r"\("),
    ("RPAREN",   r"\)"),
    ("LBRACE",   r"\{"),
    ("RBRACE",   r"\}"),
    ("LBRACK",   r"\["),
    ("RBRACK",   r"\]"),
    ("COMMA",    r","),
    ("COLON",    r":"),
    ("SEMI",     r";"),
    ("DOT",      r"\."),
    ("BANG",     r"!"),
    ("QUESTION", r"\?"),
    ("NEWLINE",  r"\n"),
    ("SKIP",     r"[ \t\r]+"),
    ("MISMATCH", r"."),
]

MASTER_RE = re.compile("|".join(f"(?P<{name}>{pat})" for name, pat in TOKEN_SPEC))


@dataclass
class Token:
    kind: str
    value: str
    line: int
    filename: str
    col: int = 1
    end_col: int = 1


def _unexpected_char_hint(ch: str) -> str:
    if ch == "'":
        return "CADL uses double quotes for strings (e.g. \"hello\"); single quotes are only for loop labels like 'outer:"
    if ch == "#":
        return "CADL uses '//' for line comments, not '#'"
    if ch == "`":
        return "CADL uses double quotes for strings (or f\"...\" for interpolated strings), not backticks"
    if ch == "$":
        return "Use f\"...\" or $\"...\" for interpolated strings"
    if ch == "@":
        return "Remove '@' — CADL does not use '@' decorators or annotations"
    return "Remove or replace this invalid character"


def lex(source: str, filename: str) -> List[Token]:
    tokens: List[Token] = []
    line = 1
    line_start = 0
    for m in MASTER_RE.finditer(source):
        kind = m.lastgroup
        value = m.group()
        col = m.start() - line_start + 1
        end_col = col + len(value)
        if kind == "NEWLINE":
            line += 1
            line_start = m.end()
            continue
        if kind in ("SKIP", "COMMENT"):
            continue
        if kind in ("UNTERM_STRING", "UNTERM_FSTRING"):
            kind_label = "interpolated string" if kind == "UNTERM_FSTRING" else "string"
            raise CadlError(
                f"Unterminated {kind_label} literal",
                filename,
                line,
                "Add a closing '\"' before the end of the line.",
                code="E0002",
                col=col,
                end_col=end_col,
                label="missing closing quote '\"'",
            )
        if kind == "MISMATCH":
            raise CadlError(
                f"Unexpected character {value!r}",
                filename,
                line,
                _unexpected_char_hint(value),
                code="E0001",
                col=col,
                end_col=end_col,
                label="unexpected character",
            )
        if kind == "IDENT" and value in KEYWORDS:
            kind = value.upper()
        tokens.append(Token(kind, value, line, filename, col, end_col))
    eof_col = max(1, len(source) - line_start + 1)
    tokens.append(Token("EOF", "", line, filename, eof_col, eof_col + 1))
    return tokens
