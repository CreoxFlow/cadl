"""CADL Lexer — tokenizes .cadl source into Token streams."""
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
    ("FSTRING", r"[f$]\"(?:[^\"\\\n]|\\.)*\""),
    ("STRING",  r"\"(?:[^\"\\\n]|\\.)*\""),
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


def lex(source: str, filename: str) -> List[Token]:
    tokens: List[Token] = []
    line = 1
    for m in MASTER_RE.finditer(source):
        kind = m.lastgroup
        value = m.group()
        if kind == "NEWLINE":
            line += 1
            continue
        if kind in ("SKIP", "COMMENT"):
            continue
        if kind == "MISMATCH":
            raise CadlError(f"Unexpected character {value!r}", filename, line)
        if kind == "IDENT" and value in KEYWORDS:
            kind = value.upper()
        tokens.append(Token(kind, value, line, filename))
    tokens.append(Token("EOF", "", line, filename))
    return tokens
