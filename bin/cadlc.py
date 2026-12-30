#!/usr/bin/env python3
"""
cadlc - CADL compiler and toolchain.

Compiles CADL source files to native binaries via C99 (or WebAssembly with --target wasm).
Includes package management, incremental build caching, micro-benchmarks, formatting,
and a stdio Language Server Protocol implementation.
"""

import difflib
import base64
import os
import re
import shutil
import hashlib
import json
import subprocess
import sys
import tempfile

def _safe_relpath(path: str, start=None) -> str:
    try:
        return os.path.relpath(path) if start is None else os.path.relpath(path, start)
    except ValueError:
        return path

import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


# =====================================================================
# Diagnostics
# =====================================================================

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


# =====================================================================
# Lexer
# =====================================================================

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


# =====================================================================
# AST & Parser
# =====================================================================

@dataclass
class ImportDecl:
    target: str
    filename: str
    line: int
    alias: Optional[str] = None
    namespaced: bool = False
    is_c_import: bool = False
    is_c_system: bool = False
    c_links: List[str] = field(default_factory=list)
    c_sources: List[str] = field(default_factory=list)

@dataclass
class FromImportDecl:
    target: str
    items: List[Tuple[str, Optional[str]]]  # [(orig_name, alias_or_none), ...]
    filename: str
    line: int

@dataclass
class UseDecl:
    pkg: str
    items: List[Tuple[str, Optional[str]]]  # [(orig_name, alias_or_none), ...]
    is_glob: bool
    filename: str
    line: int

@dataclass
class EnumDecl:
    name: str
    variants: List[str]
    filename: str
    line: int
    payloads: Dict[str, List[str]] = field(default_factory=dict)
    is_pub: bool = False
    is_c_import: bool = False
    c_is_typedef: bool = False

    def is_tagged(self) -> bool:
        return any(bool(ts) for ts in self.payloads.values())

@dataclass
class StructDecl:
    name: str
    fields: List[Tuple[str, str]]
    filename: str
    line: int
    type_params: List[str] = field(default_factory=list)
    type_bounds: Dict[str, List[str]] = field(default_factory=dict)
    is_pub: bool = False
    is_c_import: bool = False
    c_is_typedef: bool = False

@dataclass
class Param:
    name: str
    type_name: str
    is_soa: bool = False
    is_mut: bool = False
    default_expr: Optional[object] = None

@dataclass
class TraitMethodSig:
    name: str
    params: List[Param]
    ret_type: str
    default_body: Optional[list]
    filename: str
    line: int

@dataclass
class TraitDecl:
    name: str
    methods: List[TraitMethodSig]
    filename: str
    line: int
    is_pub: bool = False

@dataclass
class ImplDecl:
    target_type: str
    trait_name: Optional[str]
    methods: List["FnDecl"]
    filename: str
    line: int
    type_params: List[str] = field(default_factory=list)
    type_bounds: Dict[str, List[str]] = field(default_factory=dict)

@dataclass
class ExternFnDecl:
    name: str
    params: List[Param]
    ret_type: str
    abi: str
    filename: str
    line: int
    is_c_import: bool = False

@dataclass
class FnDecl:
    name: str
    params: List[Param]
    ret_type: str
    body: list
    filename: str
    line: int
    type_params: List[str] = field(default_factory=list)
    type_bounds: Dict[str, List[str]] = field(default_factory=dict)
    is_pub: bool = False

@dataclass
class LetStmt:
    name: str
    type_name: Optional[str]
    expr: object
    filename: str
    line: int

@dataclass
class LetTupleStmt:
    names: List[str]
    type_names: List[Optional[str]]
    expr: object
    filename: str
    line: int
    tuple_type: Optional[str] = None

@dataclass
class ArenaStmt:
    name: str
    size_expr: object
    body: list
    filename: str
    line: int

@dataclass
class AssignStmt:
    target: object
    op: str
    expr: object
    filename: str
    line: int

@dataclass
class ForRangeStmt:
    var: str
    start: object
    end: object
    body: list
    filename: str
    line: int
    parallel: bool = False
    inclusive: bool = False
    label: Optional[str] = None

@dataclass
class WhileStmt:
    cond: object
    body: list
    filename: str
    line: int
    label: Optional[str] = None

@dataclass
class ConstDecl:
    name: str
    type_name: str
    expr: object
    filename: str
    line: int
    is_pub: bool = False

@dataclass
class TypeAliasDecl:
    name: str
    target_type: str
    filename: str
    line: int
    is_pub: bool = False

@dataclass
class IfStmt:
    cond: object
    then_body: list
    else_body: Optional[list]
    filename: str
    line: int

@dataclass
class IfLetStmt:
    pattern: object
    expr: object
    then_body: list
    else_body: Optional[list]
    filename: str
    line: int

@dataclass
class MatchArm:
    pattern: Optional[object]  # None means wildcard '_'
    body: list
    filename: str
    line: int
    guard: Optional[object] = None
    alt_patterns: List[object] = field(default_factory=list)

@dataclass
class MatchStmt:
    expr: object
    arms: List[MatchArm]
    filename: str
    line: int

@dataclass
class ReturnStmt:
    expr: Optional[object]
    filename: str
    line: int

@dataclass
class BreakStmt:
    filename: str
    line: int
    label: Optional[str] = None

@dataclass
class ContinueStmt:
    filename: str
    line: int
    label: Optional[str] = None

@dataclass
class ForInStmt:
    var: str
    iterable: object
    body: list
    filename: str
    line: int
    index_var: Optional[str] = None
    label: Optional[str] = None


@dataclass
class DeferStmt:
    body: List[object]
    filename: str
    line: int

@dataclass
class ExprStmt:
    expr: object
    filename: str
    line: int

@dataclass
class IntLit:
    value: str
    filename: str
    line: int

@dataclass
class FloatLit:
    value: str
    filename: str
    line: int

@dataclass
class StrLit:
    value: str
    filename: str
    line: int

@dataclass
class BoolLit:
    value: str
    filename: str
    line: int

@dataclass
class NullLit:
    filename: str
    line: int

@dataclass
class Ident:
    name: str
    filename: str
    line: int

@dataclass
class EnumVariantExpr:
    enum_name: str
    variant: str
    filename: str
    line: int
    args: List[object] = field(default_factory=list)

@dataclass
class SoaAlloc:
    struct_name: str
    count_expr: object
    filename: str
    line: int

@dataclass
class PoolAlloc:
    struct_name: str
    cap_expr: object
    filename: str
    line: int


@dataclass
class VecAlloc:
    elem_type: str
    filename: str
    line: int

@dataclass
class ChanAlloc:
    elem_type: str
    cap_expr: Optional[object]
    filename: str
    line: int

@dataclass
class VecLit:
    elems: List[object]
    filename: str
    line: int
    elem_type: Optional[str] = None

@dataclass
class ArrayRepeatLit:
    value: object
    count: int
    filename: str
    line: int
    elem_type: Optional[str] = None

@dataclass
class TupleLit:
    elems: List[object]
    filename: str
    line: int

@dataclass
class FStrExpr:
    parts: List[object]
    filename: str
    line: int
    fmts: List[Optional[str]] = field(default_factory=list)


@dataclass
class MapAlloc:
    key_type: str
    val_type: str
    filename: str
    line: int

@dataclass
class MethodCall:
    obj: object
    method: str
    args: list
    filename: str
    line: int
    named_args: List[Tuple[str, object]] = field(default_factory=list)

@dataclass
class TryExpr:
    expr: object
    filename: str
    line: int

@dataclass
class SpawnExpr:
    body: List[object]
    filename: str
    line: int

@dataclass
class ClosureExpr:
    params: List[Tuple[str, Optional[str]]]  # [(name, optional_type), ...]
    body: object  # Expr or List[stmt] when is_block=True
    is_block: bool
    filename: str
    line: int

@dataclass
class UnaryOp:
    op: str
    expr: object
    filename: str
    line: int

@dataclass
class BinOp:
    op: str
    left: object
    right: object
    filename: str
    line: int

@dataclass
class StructLit:
    struct_name: str
    fields: List[Tuple[str, object]]
    filename: str
    line: int

@dataclass
class CallExpr:
    callee: str
    args: list
    filename: str
    line: int
    type_args: List[str] = field(default_factory=list)
    named_args: List[Tuple[str, object]] = field(default_factory=list)

@dataclass
class IndirectCall:
    callee: object
    args: list
    filename: str
    line: int

@dataclass
class FieldAccess:
    obj: object
    field: str
    filename: str
    line: int

@dataclass
class IndexAccess:
    obj: object
    index: object
    filename: str
    line: int


class Parser:
    def __init__(self, tokens: List[Token], filename: str):
        self.tokens = tokens
        self.filename = filename
        self.pos = 0

    def peek(self, offset: int = 0) -> Token:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def expect(self, kind: str, hint: str = "") -> Token:
        tok = self.peek()
        if tok.kind != kind:
            raise CadlError(
                f"Expected {kind}, got {tok.kind} ({tok.value!r})",
                tok.filename, tok.line, hint,
            )
        return self.advance()

    def match(self, *kinds: str) -> Optional[Token]:
        if self.peek().kind in kinds:
            return self.advance()
        return None

    def parse_file(self):
        imports: List[ImportDecl] = []
        enums: List[EnumDecl] = []
        structs: List[StructDecl] = []
        externs: List[ExternFnDecl] = []
        funcs: List[FnDecl] = []
        traits: List[TraitDecl] = []
        impls: List[ImplDecl] = []
        self.consts: List[ConstDecl] = []
        self.type_aliases: List[TypeAliasDecl] = []
        while self.peek().kind != "EOF":
            k = self.peek().kind
            if k == "IMPORT":
                imports.append(self.parse_import())
            elif k == "IDENT" and self.peek().value == "from":
                imports.append(self.parse_from_import())
            elif k == "USE":
                imports.append(self.parse_use())
            elif k == "PUB":
                pub_tok = self.advance()
                nk = self.peek().kind
                if nk == "CONST":
                    d = self.parse_const(); d.is_pub = True; self.consts.append(d)
                elif nk == "TYPE":
                    d = self.parse_type_alias(); d.is_pub = True; self.type_aliases.append(d)
                elif nk == "ENUM":
                    d = self.parse_enum(); d.is_pub = True; enums.append(d)
                elif nk == "STRUCT":
                    d = self.parse_struct(); d.is_pub = True; structs.append(d)
                elif nk == "FN":
                    d = self.parse_fn(); d.is_pub = True; funcs.append(d)
                elif nk in ("TRAIT", "INTERFACE"):
                    d = self.parse_trait(); d.is_pub = True; traits.append(d)
                else:
                    raise CadlError(
                        f"'pub' can only precede fn, struct, enum, const, type, or trait/interface, got {self.peek().value!r}",
                        pub_tok.filename, pub_tok.line,
                    )
            elif k == "CONST":
                self.consts.append(self.parse_const())
            elif k == "TYPE":
                self.type_aliases.append(self.parse_type_alias())
            elif k == "ENUM":
                enums.append(self.parse_enum())
            elif k == "STRUCT":
                structs.append(self.parse_struct())
            elif k == "EXTERN":
                externs.extend(self.parse_extern_block())
            elif k == "FN":
                funcs.append(self.parse_fn())
            elif k in ("TRAIT", "INTERFACE"):
                traits.append(self.parse_trait())
            elif k == "IMPL":
                impls.append(self.parse_impl())
            else:
                tok = self.peek()
                raise CadlError(
                    f"Expected 'import', 'enum', 'struct', 'trait', 'impl', 'extern', or 'fn', got {tok.value!r}",
                    tok.filename, tok.line,
                )
        return imports, enums, structs, externs, funcs, traits, impls

    def parse_const(self) -> ConstDecl:
        tok = self.expect("CONST")
        name = self.expect("IDENT", "Expected constant name after 'const'").value
        self.expect("COLON", "Constants require an explicit type, e.g. 'const MAX: i32 = 100;'")
        tname, is_soa = self.parse_type()
        full_t = f"soa<{tname}>" if is_soa else tname
        self.expect("EQ", "Constants must be initialized with '='")
        expr = self.parse_expr()
        self.match("SEMI")
        return ConstDecl(name, full_t, expr, tok.filename, tok.line)

    def parse_type_alias(self) -> TypeAliasDecl:
        tok = self.expect("TYPE")
        name = self.expect("IDENT", "Expected alias name after 'type'").value
        self.expect("EQ", "Use '=' in type alias, e.g. 'type Vec3 = (f32, f32, f32);'")
        tname, is_soa = self.parse_type()
        full_t = f"soa<{tname}>" if is_soa else tname
        self.match("SEMI")
        return TypeAliasDecl(name, full_t, tok.filename, tok.line)

    def parse_import(self) -> ImportDecl:
        tok = self.expect("IMPORT")
        # CADL v10.2.0: Automatic C header interop:
        #   import c "my_lib.h" [as alias] [with "impl.c"] [link "m"];
        #   import c <math.h> [as cmath] [link "m"];
        if (
            self.peek().kind == "IDENT"
            and self.peek().value == "c"
            and self.peek(1).kind in ("STRING", "LT")
        ):
            self.advance()  # consume contextual 'c'
            is_sys = False
            if self.peek().kind == "STRING":
                raw = self.advance().value[1:-1]
                if raw.startswith("<") and raw.endswith(">"):
                    raw = raw[1:-1].strip()
                    is_sys = True
            else:
                self.expect("LT")
                parts: List[str] = []
                while self.peek().kind not in ("GT", "EOF"):
                    parts.append(self.advance().value)
                self.expect("GT", "Expected '>' to close system C header path")
                raw = "".join(parts).strip()
                is_sys = True
            alias: Optional[str] = None
            c_links: List[str] = []
            c_sources: List[str] = []
            while True:
                if self.match("AS"):
                    alias = self.expect("IDENT", "Expected alias identifier after 'as'").value
                elif self.peek().kind == "IDENT" and self.peek().value == "link":
                    self.advance()
                    lib_tok = self.expect("STRING", "Expected library name string after 'link'")
                    c_links.append(lib_tok.value[1:-1])
                elif self.peek().kind == "IDENT" and self.peek().value == "with":
                    self.advance()
                    src_tok = self.expect("STRING", "Expected C source file path string after 'with'")
                    c_sources.append(src_tok.value[1:-1])
                else:
                    break
            self.match("SEMI")
            return ImportDecl(
                raw, tok.filename, tok.line,
                alias=alias, namespaced=bool(alias),
                is_c_import=True, is_c_system=is_sys,
                c_links=c_links, c_sources=c_sources,
            )

        is_str = False
        if self.peek().kind == "STRING":
            raw = self.advance().value[1:-1]
            is_str = True
        elif self.peek().kind == "IDENT":
            raw = self.advance().value
        else:
            t = self.peek()
            raise CadlError(f"Expected module name after 'import', got {t.value!r}", t.filename, t.line)
        alias: Optional[str] = None
        namespaced = not is_str
        if self.match("AS"):
            alias = self.expect("IDENT", "Expected alias identifier after 'as'").value
            namespaced = True
        elif namespaced:
            alias = raw
        self.match("SEMI")
        return ImportDecl(raw, tok.filename, tok.line, alias=alias, namespaced=namespaced)

    def parse_from_import(self) -> FromImportDecl:
        tok = self.advance()  # contextual 'from'
        if self.peek().kind == "STRING":
            target = self.advance().value[1:-1]
        elif self.peek().kind == "IDENT":
            target = self.advance().value
        else:
            t = self.peek()
            raise CadlError(f"Expected module name after 'from', got {t.value!r}", t.filename, t.line)
        self.expect("IMPORT", "Expected 'import' after module name in 'from <mod> import ...'")
        has_paren = bool(self.match("LPAREN"))
        items: List[Tuple[str, Optional[str]]] = []
        while True:
            if has_paren and self.peek().kind == "RPAREN":
                break
            orig = self.expect("IDENT", "Expected item name in 'from ... import ...'").value
            alias = self.expect("IDENT", "Expected alias name after 'as'").value if self.match("AS") else None
            items.append((orig, alias))
            if not self.match("COMMA"):
                break
        if has_paren:
            self.expect("RPAREN")
        if not items:
            raise CadlError("Expected at least one item in 'from ... import ...'", tok.filename, tok.line)
        self.match("SEMI")
        return FromImportDecl(target, items, tok.filename, tok.line)

    def parse_use(self) -> UseDecl:
        tok = self.expect("USE")
        pkg = self.expect("IDENT", "Expected package or module name after 'use'.").value
        items: List[Tuple[str, Optional[str]]] = []
        is_glob = False
        if self.match("COLON2"):
            if self.match("STAR"):
                is_glob = True
            elif self.match("LBRACE"):
                while self.peek().kind != "RBRACE":
                    orig = self.expect("IDENT").value
                    alias = None
                    if self.match("AS"):
                        alias = self.expect("IDENT").value
                    items.append((orig, alias))
                    if not self.match("COMMA"):
                        break
                self.expect("RBRACE")
            else:
                orig = self.expect("IDENT").value
                alias = None
                if self.match("AS"):
                    alias = self.expect("IDENT").value
                items.append((orig, alias))
        self.match("SEMI")
        return UseDecl(pkg, items, is_glob, tok.filename, tok.line)

    def parse_enum(self) -> EnumDecl:
        tok = self.expect("ENUM")
        name = self.expect("IDENT").value
        self.expect("LBRACE")
        variants: List[str] = []
        payloads: Dict[str, List[str]] = {}
        while self.peek().kind != "RBRACE":
            vname = self.expect("IDENT").value
            variants.append(vname)
            ptypes: List[str] = []
            if self.match("LPAREN"):
                while self.peek().kind != "RPAREN":
                    pt, is_soa = self.parse_type()
                    ptypes.append(f"soa<{pt}>" if is_soa else pt)
                    if not self.match("COMMA"):
                        break
                self.expect("RPAREN")
            payloads[vname] = ptypes
            self.match("COMMA")
        self.expect("RBRACE")
        return EnumDecl(name, variants, tok.filename, tok.line, payloads)

    def _parse_type_params(self) -> Tuple[List[str], Dict[str, List[str]]]:
        tparams: List[str] = []
        bounds: Dict[str, List[str]] = {}
        if self.match("LT"):
            while self.peek().kind != "GT":
                tp = self.expect("IDENT").value
                tparams.append(tp)
                if self.match("COLON"):
                    b_list: List[str] = [self.expect("IDENT").value]
                    while self.match("PLUS"):
                        b_list.append(self.expect("IDENT").value)
                    bounds[tp] = b_list
                if not self.match("COMMA"):
                    break
            self.expect("GT")
        return tparams, bounds

    def parse_struct(self) -> StructDecl:
        tok = self.expect("STRUCT")
        name = self.expect("IDENT").value
        tparams, tbounds = self._parse_type_params()
        self.expect("LBRACE")
        fields = []
        while self.peek().kind != "RBRACE":
            fname = self.expect("IDENT").value
            self.expect("COLON")
            ftype, _ = self.parse_type()
            fields.append((fname, ftype))
            self.match("COMMA")
        self.expect("RBRACE")
        return StructDecl(name, fields, tok.filename, tok.line, tparams, tbounds)

    def parse_extern_block(self) -> List[ExternFnDecl]:
        self.expect("EXTERN")
        abi_tok = self.expect("STRING", 'Use: extern "C" { fn name(...) -> ret }')
        abi = abi_tok.value[1:-1]
        self.expect("LBRACE")
        decls: List[ExternFnDecl] = []
        while self.peek().kind != "RBRACE":
            fn_tok = self.expect("FN")
            name = self.expect("IDENT").value
            self.expect("LPAREN")
            params: List[Param] = []
            while self.peek().kind != "RPAREN":
                pname = self.expect("IDENT").value
                self.expect("COLON")
                self.match("MUT")
                tname, is_soa = self.parse_type()
                params.append(Param(pname, tname, is_soa))
                if not self.match("COMMA"):
                    break
            self.expect("RPAREN")
            ret_type = "void"
            if self.match("ARROW"):
                ret_type = self.expect("IDENT").value
            self.match("SEMI")
            decls.append(ExternFnDecl(name, params, ret_type, abi, fn_tok.filename, fn_tok.line))
        self.expect("RBRACE")
        return decls

    def _expect_gt(self) -> Token:
        if self.peek().kind == "GT":
            return self.advance()
        if self.peek().kind == "SHR":
            tok = self.peek()
            self.tokens[self.pos] = Token("GT", ">", tok.filename, tok.line)
            self.tokens.insert(self.pos + 1, Token("GT", ">", tok.filename, tok.line))
            return self.advance()
        return self.expect("GT")

    def parse_type(self) -> Tuple[str, bool]:
        if self.match("LBRACK"):
            elem_t, _ = self.parse_type()
            self.expect("SEMI", "Fixed-size array type syntax: [T; N]")
            n_tok = self.expect("INT", "Fixed-size array length must be a positive integer literal")
            arr_n = int(n_tok.value)
            if arr_n <= 0:
                raise CadlError(f"Fixed-size array length must be > 0, got {arr_n}", n_tok.filename, n_tok.line)
            self.expect("RBRACK")
            return f"[{elem_t}; {arr_n}]", False
        if self.match("DYN"):
            tname = self.expect("IDENT", "Expected interface/trait name after 'dyn'").value
            if self.match("DOT"):
                tname = f"{tname}.{self.expect('IDENT').value}"
            return f"dyn<{tname}>", False
        if self.match("FN"):
            self.expect("LPAREN", "Function type syntax: fn(T1, T2) -> R")
            ptypes: List[str] = []
            while self.peek().kind != "RPAREN":
                pt, is_soa = self.parse_type()
                ptypes.append(f"soa<{pt}>" if is_soa else pt)
                if not self.match("COMMA"):
                    break
            self.expect("RPAREN")
            ret_t = "void"
            if self.match("ARROW"):
                rt, rt_soa = self.parse_type()
                ret_t = f"soa<{rt}>" if rt_soa else rt
            return f"fn({','.join(ptypes)})->{ret_t}", False
        if self.match("LPAREN"):
            if self.match("RPAREN"):
                return "void", False
            ts: List[str] = []
            first_t, first_soa = self.parse_type()
            ts.append(first_t)
            if self.match("COMMA"):
                while self.peek().kind != "RPAREN":
                    nt, _ = self.parse_type()
                    ts.append(nt)
                    if not self.match("COMMA"):
                        break
                self.expect("RPAREN")
                if len(ts) == 1:
                    return first_t, first_soa
                return f"({','.join(ts)})", False
            self.expect("RPAREN")
            return first_t, first_soa
        if self.match("SOA"):
            self.expect("LT")
            inner = self.expect("IDENT").value
            self._expect_gt()
            return inner, True
        if self.match("POOL"):
            self.expect("LT")
            inner = self.expect("IDENT").value
            self._expect_gt()
            return f"pool<{inner}>", False
        if self.match("HANDLE"):
            self.expect("LT")
            inner = self.expect("IDENT").value
            self._expect_gt()
            return f"handle<{inner}>", False
        if self.match("VEC"):
            self.expect("LT")
            inner, _ = self.parse_type()
            self._expect_gt()
            return f"vec<{inner}>", False
        if self.peek().kind == "IDENT" and self.peek().value == "chan" and self.peek(1).kind == "LT":
            self.advance()
            self.expect("LT")
            inner, _ = self.parse_type()
            self._expect_gt()
            return f"chan<{inner}>", False
        if self.match("MAP"):
            self.expect("LT")
            kt, _ = self.parse_type()
            self.expect("COMMA")
            vt, _ = self.parse_type()
            self._expect_gt()
            return f"map<{kt},{vt}>", False
        name = self.expect("IDENT").value
        if self.match("DOT"):
            name = f"{name}.{self.expect('IDENT').value}"
        if self.match("LT"):
            targs: List[str] = []
            while True:
                t, _ = self.parse_type()
                targs.append(t)
                if not self.match("COMMA"):
                    break
            self._expect_gt()
            return f"{name}<{','.join(targs)}>", False
        return name, False

    def _parse_fn_params(self, self_type: Optional[str] = None) -> List[Param]:
        self.expect("LPAREN")
        params: List[Param] = []
        while self.peek().kind != "RPAREN":
            if self_type is not None and len(params) == 0:
                if self.peek().kind == "MUT" and self.peek(1).kind == "IDENT" and self.peek(1).value == "self":
                    self.advance()
                    self.advance()
                    params.append(Param("self", self_type, is_soa=False, is_mut=True))
                    if not self.match("COMMA"):
                        break
                    continue
                if self.peek().kind == "IDENT" and self.peek().value == "self" and self.peek(1).kind in ("COMMA", "RPAREN"):
                    self.advance()
                    params.append(Param("self", self_type, is_soa=False, is_mut=False))
                    if not self.match("COMMA"):
                        break
                    continue
            pname = self.expect("IDENT").value
            self.expect("COLON")
            is_mut = bool(self.match("MUT"))
            tname, is_soa = self.parse_type()
            default_expr = None
            if self.match("EQ"):
                default_expr = self.parse_expr()
            elif any(p.default_expr is not None for p in params):
                tok_err = self.peek()
                raise CadlError(
                    f"Required parameter '{pname}' cannot follow a parameter with a default value",
                    tok_err.filename, tok_err.line,
                )
            params.append(Param(pname, tname, is_soa, is_mut=is_mut, default_expr=default_expr))
            if not self.match("COMMA"):
                break
        self.expect("RPAREN")
        return params

    def _parse_call_args(self) -> Tuple[List[object], List[Tuple[str, object]]]:
        pos_args: List[object] = []
        named_args: List[Tuple[str, object]] = []
        seen_named = False
        while self.peek().kind != "RPAREN":
            if self.peek().kind == "IDENT" and self.peek(1).kind == "COLON":
                ntok = self.advance()
                self.advance()  # ':'
                val = self.parse_expr()
                named_args.append((ntok.value, val))
                seen_named = True
            else:
                if seen_named:
                    tok_err = self.peek()
                    raise CadlError("Positional argument cannot follow a named argument", tok_err.filename, tok_err.line)
                pos_args.append(self.parse_expr())
            if not self.match("COMMA"):
                break
        self.expect("RPAREN")
        return pos_args, named_args

    def parse_fn(self, self_type: Optional[str] = None) -> FnDecl:
        tok = self.expect("FN")
        name = self.expect("IDENT").value
        tparams, tbounds = self._parse_type_params()
        params = self._parse_fn_params(self_type=self_type)
        ret_type = "void"
        if self.match("ARROW"):
            ret_type, _ = self.parse_type()
        body = self.parse_block()
        return FnDecl(name, params, ret_type, body, tok.filename, tok.line, tparams, tbounds)

    def parse_trait(self) -> TraitDecl:
        tok = self.advance() if self.peek().kind in ("TRAIT", "INTERFACE") else self.expect("INTERFACE")
        name = self.expect("IDENT").value
        self.expect("LBRACE")
        methods: List[TraitMethodSig] = []
        while self.peek().kind != "RBRACE":
            ftok = self.expect("FN")
            mname = self.expect("IDENT").value
            params = self._parse_fn_params(self_type="Self")
            ret_type = "void"
            if self.match("ARROW"):
                ret_type, _ = self.parse_type()
            default_body = None
            if self.peek().kind == "LBRACE":
                default_body = self.parse_block()
            else:
                self.match("SEMI")
            methods.append(TraitMethodSig(mname, params, ret_type, default_body, ftok.filename, ftok.line))
        self.expect("RBRACE")
        return TraitDecl(name, methods, tok.filename, tok.line)

    def parse_impl(self) -> ImplDecl:
        tok = self.expect("IMPL")
        tparams, tbounds = self._parse_type_params()
        first, _ = self.parse_type()
        trait_name: Optional[str] = None
        target_type = first
        if self.peek().kind == "FOR":
            self.advance()
            trait_name = first
            target_type, _ = self.parse_type()
        self.expect("LBRACE")
        methods: List[FnDecl] = []
        while self.peek().kind != "RBRACE":
            m_pub = bool(self.match("PUB"))
            m_fn = self.parse_fn(self_type=target_type)
            m_fn.is_pub = m_pub
            methods.append(m_fn)
        self.expect("RBRACE")
        return ImplDecl(target_type, trait_name, methods, tok.filename, tok.line, tparams, tbounds)

    def parse_block(self) -> list:
        self.expect("LBRACE")
        stmts = []
        while self.peek().kind != "RBRACE":
            stmts.append(self.parse_stmt())
            self.match("SEMI")
        self.expect("RBRACE")
        return stmts

    def parse_stmt(self):
        tok = self.peek()
        kind = tok.kind
        if kind == "LET":
            return self.parse_let()
        if kind == "ARENA":
            return self.parse_arena()
        if kind == "LABEL":
            lbl_tok = self.advance()
            self.expect("COLON", "Expected ':' after loop label, e.g. 'outer: for ...")
            nxt_kind = self.peek().kind
            if nxt_kind in ("FOR", "PARALLEL_FOR"):
                loop_node = self.parse_for()
                loop_node.label = lbl_tok.value[1:]
                return loop_node
            if nxt_kind == "WHILE":
                loop_node = self.parse_while()
                loop_node.label = lbl_tok.value[1:]
                return loop_node
            raise CadlError(
                f"Loop label '{lbl_tok.value}' can only be attached to 'for' or 'while'",
                lbl_tok.filename, lbl_tok.line,
            )
        if kind in ("FOR", "PARALLEL_FOR"):
            return self.parse_for()
        if kind == "WHILE":
            return self.parse_while()
        if kind == "IF":
            return self.parse_if()
        if kind == "MATCH":
            return self.parse_match()
        if kind == "IDENT" and self.peek().value == "spawn" and self.peek(1).kind == "LBRACE":
            sp_tok = self.advance()
            body = self.parse_block()
            return ExprStmt(SpawnExpr(body, sp_tok.filename, sp_tok.line), sp_tok.filename, sp_tok.line)
        if kind == "DEFER":
            self.advance()
            if self.peek().kind == "LBRACE":
                body = self.parse_block()
            else:
                body = [self.parse_stmt()]
            return DeferStmt(body, tok.filename, tok.line)
        if kind == "RETURN":
            self.advance()
            if self.peek().kind in ("RBRACE", "SEMI"):
                return ReturnStmt(None, tok.filename, tok.line)
            return ReturnStmt(self.parse_expr(), tok.filename, tok.line)
        if kind == "BREAK":
            self.advance()
            lbl = self.advance().value[1:] if self.peek().kind == "LABEL" else None
            return BreakStmt(tok.filename, tok.line, label=lbl)
        if kind == "CONTINUE":
            self.advance()
            lbl = self.advance().value[1:] if self.peek().kind == "LABEL" else None
            return ContinueStmt(tok.filename, tok.line, label=lbl)

        expr = self.parse_expr()
        if self.peek().kind in ("EQ", "PLUSEQ", "MINUSEQ", "STAREQ", "SLASHEQ", "AMPEQ", "PIPEEQ", "CARETEQ", "SHLEQ", "SHREQ"):
            op_tok = self.advance()
            rhs = self.parse_expr()
            return AssignStmt(expr, op_tok.value, rhs, op_tok.filename, op_tok.line)
        return ExprStmt(expr, tok.filename, tok.line)

    def parse_let(self):
        tok = self.expect("LET")
        self.match("MUT")
        if self.match("LPAREN"):
            names: List[str] = []
            type_names: List[Optional[str]] = []
            while self.peek().kind != "RPAREN":
                self.match("MUT")
                ntok = self.expect("IDENT", "Expected variable name or '_' in tuple destructuring")
                names.append(ntok.value)
                t_ann: Optional[str] = None
                if self.match("COLON"):
                    tn, is_soa = self.parse_type()
                    t_ann = f"soa<{tn}>" if is_soa else tn
                type_names.append(t_ann)
                if not self.match("COMMA"):
                    break
            self.expect("RPAREN")
            if len(names) < 2:
                raise CadlError("Tuple destructuring requires at least 2 bindings, e.g. 'let (a, b) = ...'", tok.filename, tok.line)
            tup_type: Optional[str] = None
            if self.match("COLON"):
                tup_type, _ = self.parse_type()
            self.expect("EQ", "Tuple bindings must be initialized, e.g. 'let (a, b) = pair()'")
            expr = self.parse_expr()
            return LetTupleStmt(names, type_names, expr, tok.filename, tok.line, tuple_type=tup_type)
        name = self.expect("IDENT").value
        type_name = None
        if self.match("COLON"):
            tname, is_soa = self.parse_type()
            type_name = f"soa<{tname}>" if is_soa else tname
        self.expect("EQ", "Variables must be initialized, e.g. 'let x: f32 = 0.0'")
        expr = self.parse_expr()
        return LetStmt(name, type_name, expr, tok.filename, tok.line)

    def parse_arena(self) -> ArenaStmt:
        tok = self.expect("ARENA")
        name = self.expect("IDENT").value
        self.expect("LPAREN")
        size_expr = self.parse_expr()
        self.expect("RPAREN")
        body = self.parse_block()
        return ArenaStmt(name, size_expr, body, tok.filename, tok.line)

    def parse_for(self):
        is_parallel = self.peek().kind == "PARALLEL_FOR"
        tok = self.advance()
        first_var = self.expect("IDENT").value
        idx_var: Optional[str] = None
        if self.match("COMMA"):
            idx_var = first_var
            var = self.expect("IDENT", "Expected element variable name after ',' in indexed loop").value
        else:
            var = first_var
        self.expect("IN")
        start = self.parse_expr()
        is_inc = False
        if self.match("DOTDOTEQ"):
            is_inc = True
            if idx_var is not None:
                raise CadlError("Indexed 'for i, v in ...' is for collections, not integer ranges", tok.filename, tok.line)
            end = self.parse_expr()
            body = self.parse_block()
            return ForRangeStmt(var, start, end, body, tok.filename, tok.line, parallel=is_parallel, inclusive=True)
        if self.match("DOTDOT"):
            if idx_var is not None:
                raise CadlError("Indexed 'for i, v in ...' is for collections, not integer ranges", tok.filename, tok.line)
            end = self.parse_expr()
            body = self.parse_block()
            return ForRangeStmt(var, start, end, body, tok.filename, tok.line, parallel=is_parallel, inclusive=False)
        if is_parallel:
            raise CadlError("'parallel_for' requires a range 'start..end' or 'start..=end'", tok.filename, tok.line)
        body = self.parse_block()
        return ForInStmt(var, start, body, tok.filename, tok.line, index_var=idx_var)

    def parse_while(self) -> WhileStmt:
        tok = self.expect("WHILE")
        cond = self.parse_expr()
        body = self.parse_block()
        return WhileStmt(cond, body, tok.filename, tok.line)

    def _parse_match_atom(self):
        tok = self.peek()
        if tok.kind == "IDENT" and tok.value == "_":
            self.advance()
            return None
        if tok.kind == "MINUS" and self.peek(1).kind in ("INT", "HEX", "FLOAT"):
            self.advance()
            lit = self.parse_primary()
            return UnaryOp("-", lit, tok.filename, tok.line)
        return self.parse_primary()

    def parse_if(self):
        tok = self.expect("IF")
        if self.match("LET"):
            pat = self._parse_match_atom()
            self.expect("EQ", "Use '=' in 'if let', e.g. 'if let Some(x) = opt { ... }'")
            expr = self.parse_expr()
            then_body = self.parse_block()
            else_body = None
            if self.match("ELSE"):
                if self.peek().kind == "IF":
                    else_body = [self.parse_if()]
                else:
                    else_body = self.parse_block()
            return IfLetStmt(pat, expr, then_body, else_body, tok.filename, tok.line)
        cond = self.parse_expr()
        then_body = self.parse_block()
        else_body = None
        if self.match("ELSE"):
            if self.peek().kind == "IF":
                else_body = [self.parse_if()]
            else:
                else_body = self.parse_block()
        return IfStmt(cond, then_body, else_body, tok.filename, tok.line)

    def parse_match(self) -> MatchStmt:
        tok = self.expect("MATCH")
        target = self.parse_expr()
        self.expect("LBRACE")
        arms: List[MatchArm] = []
        while self.peek().kind != "RBRACE":
            arm_tok = self.peek()
            pat = self._parse_match_atom()
            alt_pats: List[object] = []
            while self.match("PIPE"):
                alt_pats.append(self._parse_match_atom())
            guard = None
            if self.match("IF"):
                guard = self.parse_expr()
            self.expect("FATARROW", "Use '=>' between a match pattern and its body.")
            if self.peek().kind == "LBRACE":
                body = self.parse_block()
            else:
                body = [self.parse_stmt()]
            self.match("COMMA")
            arms.append(MatchArm(pat, body, arm_tok.filename, arm_tok.line, guard=guard, alt_patterns=alt_pats))
        self.expect("RBRACE")
        return MatchStmt(target, arms, tok.filename, tok.line)

    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        expr = self.parse_and()
        while self.peek().kind == "OROR":
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_and(), op.filename, op.line)
        return expr

    def parse_and(self):
        expr = self.parse_bitor()
        while self.peek().kind == "ANDAND":
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_bitor(), op.filename, op.line)
        return expr

    def parse_bitor(self):
        expr = self.parse_bitxor()
        while self.peek().kind == "PIPE":
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_bitxor(), op.filename, op.line)
        return expr

    def parse_bitxor(self):
        expr = self.parse_bitand()
        while self.peek().kind == "CARET":
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_bitand(), op.filename, op.line)
        return expr

    def parse_bitand(self):
        expr = self.parse_comparison()
        while self.peek().kind == "AMP":
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_comparison(), op.filename, op.line)
        return expr

    def parse_comparison(self):
        expr = self.parse_shift()
        while self.peek().kind in ("EQEQ", "NEQ", "LT", "LTE", "GT", "GTE"):
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_shift(), op.filename, op.line)
        return expr

    def parse_shift(self):
        expr = self.parse_term()
        while self.peek().kind in ("SHL", "SHR"):
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_term(), op.filename, op.line)
        return expr

    def parse_term(self):
        expr = self.parse_factor()
        while self.peek().kind in ("PLUS", "MINUS"):
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_factor(), op.filename, op.line)
        return expr

    def parse_factor(self):
        expr = self.parse_unary()
        while self.peek().kind in ("STAR", "SLASH", "PERCENT"):
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_unary(), op.filename, op.line)
        return expr

    def parse_unary(self):
        if self.peek().kind in ("MINUS", "BANG", "TILDE"):
            op = self.advance()
            return UnaryOp(op.value, self.parse_unary(), op.filename, op.line)
        return self.parse_postfix()

    def parse_postfix(self):
        expr = self.parse_primary()
        while True:
            if self.peek().kind == "DOT":
                dot = self.advance()
                if self.peek().kind == "INT":
                    idx_tok = self.advance()
                    expr = FieldAccess(expr, idx_tok.value, dot.filename, dot.line)
                    continue
                if self.peek().kind == "FLOAT" and all(p.isdigit() for p in self.peek().value.split(".")):
                    ftok = self.advance()
                    for part in ftok.value.split("."):
                        expr = FieldAccess(expr, part, dot.filename, dot.line)
                    continue
                if self.peek().kind in ("IDENT", "MAP", "VEC", "POOL", "HANDLE", "SOA", "MATCH", "IN", "TYPE", "CONST"):
                    field_name = self.advance().value
                else:
                    field_name = self.expect("IDENT").value
                if self.match("LPAREN"):
                    args, named_args = self._parse_call_args()
                    expr = MethodCall(expr, field_name, args, dot.filename, dot.line, named_args)
                else:
                    expr = FieldAccess(expr, field_name, dot.filename, dot.line)
            elif self.peek().kind == "LBRACK":
                lb = self.advance()
                idx = self.parse_expr()
                self.expect("RBRACK")
                expr = IndexAccess(expr, idx, lb.filename, lb.line)
            elif self.peek().kind == "QUESTION":
                q = self.advance()
                expr = TryExpr(expr, q.filename, q.line)
            elif self.peek().kind == "LPAREN" and self.peek().line == getattr(expr, "line", self.peek().line):
                lp = self.advance()
                args = []
                while self.peek().kind != "RPAREN":
                    args.append(self.parse_expr())
                    if not self.match("COMMA"):
                        break
                self.expect("RPAREN")
                expr = IndirectCall(expr, args, lp.filename, lp.line)
            else:
                break
        return expr

    def _parse_fstring(self, tok: Token) -> FStrExpr:
        raw = tok.value[2:-1]  # strip f" / $" and trailing "
        parts: List[object] = []
        fmts: List[Optional[str]] = []
        buf: List[str] = []
        idx = 0
        n = len(raw)
        while idx < n:
            ch = raw[idx]
            if ch == "\\" and idx + 1 < n:
                nxt = raw[idx + 1]
                if nxt in ("{", "}"):
                    buf.append(nxt)
                else:
                    buf.append(ch)
                    buf.append(nxt)
                idx += 2
                continue
            if ch == "{":
                if idx + 1 < n and raw[idx + 1] == "{":
                    buf.append("{")
                    idx += 2
                    continue
                if buf:
                    parts.append(StrLit('"' + "".join(buf) + '"', tok.filename, tok.line))
                    fmts.append(None)
                    buf = []
                depth = 1
                j = idx + 1
                in_q = False
                while j < n and depth > 0:
                    c2 = raw[j]
                    if c2 == "\\" and in_q and j + 1 < n:
                        j += 2
                        continue
                    if c2 == '"':
                        in_q = not in_q
                    elif not in_q:
                        if c2 == "{":
                            depth += 1
                        elif c2 == "}":
                            depth -= 1
                            if depth == 0:
                                break
                    j += 1
                if depth != 0:
                    raise CadlError("Unclosed '{' in interpolated string", tok.filename, tok.line)
                expr_src = raw[idx + 1:j].strip()
                if not expr_src:
                    raise CadlError("Empty '{}' in interpolated string", tok.filename, tok.line)
                # Split optional top-level format specifier: {expr:spec} (ignoring '::')
                fmt_spec: Optional[str] = None
                colon_idx = -1
                d_paren = 0
                q_in = False
                k = 0
                while k < len(expr_src):
                    ck = expr_src[k]
                    if ck == "\\" and q_in and k + 1 < len(expr_src):
                        k += 2
                        continue
                    if ck == '"':
                        q_in = not q_in
                    elif not q_in:
                        if ck in "([{":
                            d_paren += 1
                        elif ck in ")]}":
                            d_paren -= 1
                        elif ck == ":" and d_paren == 0:
                            if k + 1 < len(expr_src) and expr_src[k + 1] == ":":
                                k += 2
                                continue
                            colon_idx = k
                            break
                    k += 1
                if colon_idx >= 0:
                    fmt_spec = expr_src[colon_idx + 1:].strip()
                    expr_src = expr_src[:colon_idx].strip()
                    if not re.match(r"^[0-9]*(\.[0-9]+)?[fFxXd]$", fmt_spec):
                        raise CadlError(
                            f"Invalid f-string format specifier ':{fmt_spec}'",
                            tok.filename, tok.line,
                            "Supported specifiers: .2f, 04d, x, X, 08x, 08X, etc.",
                        )
                sub_toks = lex(expr_src, tok.filename)
                for st in sub_toks:
                    st.line = tok.line
                sub_expr = Parser(sub_toks, tok.filename).parse_expr()
                parts.append(sub_expr)
                fmts.append(fmt_spec)
                idx = j + 1
                continue
            if ch == "}" and idx + 1 < n and raw[idx + 1] == "}":
                buf.append("}")
                idx += 2
                continue
            buf.append(ch)
            idx += 1
        if buf or not parts:
            parts.append(StrLit('"' + "".join(buf) + '"', tok.filename, tok.line))
            fmts.append(None)
        return FStrExpr(parts, tok.filename, tok.line, fmts=fmts)

    def parse_primary(self):
        tok = self.peek()
        if tok.kind in ("INT", "HEX"):
            self.advance()
            return IntLit(tok.value, tok.filename, tok.line)
        if tok.kind == "FLOAT":
            self.advance()
            return FloatLit(tok.value, tok.filename, tok.line)
        if tok.kind == "FSTRING":
            self.advance()
            return self._parse_fstring(tok)
        if tok.kind == "STRING":
            self.advance()
            return StrLit(tok.value, tok.filename, tok.line)
        if tok.kind == "LBRACK":
            self.advance()
            elems: List[object] = []
            if self.peek().kind != "RBRACK":
                first_el = self.parse_expr()
                if self.match("SEMI"):
                    cnt_tok = self.expect("INT", "Repeat array length must be a positive integer literal")
                    cnt_val = int(cnt_tok.value)
                    if cnt_val <= 0:
                        raise CadlError(f"Repeat array length must be > 0, got {cnt_val}", cnt_tok.filename, cnt_tok.line)
                    self.expect("RBRACK")
                    return ArrayRepeatLit(first_el, cnt_val, tok.filename, tok.line)
                elems.append(first_el)
                while self.match("COMMA"):
                    if self.peek().kind == "RBRACK":
                        break
                    elems.append(self.parse_expr())
            self.expect("RBRACK")
            return VecLit(elems, tok.filename, tok.line)
        if tok.kind in ("TRUE", "FALSE"):
            self.advance()
            return BoolLit(tok.value, tok.filename, tok.line)
        if tok.kind == "NULL":
            self.advance()
            return NullLit(tok.filename, tok.line)
        if tok.kind == "SOA":
            self.advance()
            self.expect("LT")
            sname = self.expect("IDENT").value
            self.expect("GT")
            self.expect("LPAREN")
            count = self.parse_expr()
            self.expect("RPAREN")
            return SoaAlloc(sname, count, tok.filename, tok.line)
        if tok.kind == "POOL":
            self.advance()
            self.expect("LT")
            sname = self.expect("IDENT").value
            self.expect("GT")
            self.expect("LPAREN")
            cap = self.parse_expr()
            self.expect("RPAREN")
            return PoolAlloc(sname, cap, tok.filename, tok.line)
        if tok.kind == "VEC":
            self.advance()
            self.expect("LT")
            etype, _ = self.parse_type()
            self._expect_gt()
            self.expect("LPAREN")
            self.expect("RPAREN")
            return VecAlloc(etype, tok.filename, tok.line)
        if tok.kind == "IDENT" and tok.value == "chan" and self.peek(1).kind == "LT":
            self.advance()
            self.expect("LT")
            etype, _ = self.parse_type()
            self._expect_gt()
            self.expect("LPAREN")
            cap_expr = None
            if self.peek().kind != "RPAREN":
                cap_expr = self.parse_expr()
            self.expect("RPAREN")
            return ChanAlloc(etype, cap_expr, tok.filename, tok.line)
        if tok.kind == "MAP":
            self.advance()
            self.expect("LT")
            kt, _ = self.parse_type()
            self.expect("COMMA")
            vt, _ = self.parse_type()
            self.expect("GT")
            self.expect("LPAREN")
            self.expect("RPAREN")
            return MapAlloc(kt, vt, tok.filename, tok.line)
        if tok.kind == "IDENT" and tok.value == "spawn" and self.peek(1).kind == "LBRACE":
            sp_tok = self.advance()
            body = self.parse_block()
            return SpawnExpr(body, sp_tok.filename, sp_tok.line)
        if tok.kind == "IDENT":
            self.advance()
            # Speculatively parse generic type arguments: IDENT<T1, T2> followed by '::', '(', or '{ field:'
            if self.peek().kind == "LT":
                saved_pos = self.pos
                try:
                    self.advance()  # consume '<'
                    targs: List[str] = []
                    while True:
                        t, _ = self.parse_type()
                        targs.append(t)
                        if not self.match("COMMA"):
                            break
                    self.expect("GT")
                    nxt = self.peek().kind
                    full_name = f"{tok.value}<{','.join(targs)}>"
                    if nxt == "COLON2":
                        self.advance()
                        variant = self.expect("IDENT").value
                        args = []
                        if self.match("LPAREN"):
                            while self.peek().kind != "RPAREN":
                                args.append(self.parse_expr())
                                if not self.match("COMMA"):
                                    break
                            self.expect("RPAREN")
                        return EnumVariantExpr(full_name, variant, tok.filename, tok.line, args)
                    elif nxt == "LPAREN":
                        self.advance()
                        args, named_args = self._parse_call_args()
                        return CallExpr(tok.value, args, tok.filename, tok.line, targs, named_args)
                    elif nxt == "LBRACE" and self.peek(1).kind == "IDENT" and self.peek(2).kind == "COLON":
                        self.advance()
                        fields_init: List[Tuple[str, object]] = []
                        while self.peek().kind != "RBRACE":
                            fn_field = self.expect("IDENT").value
                            self.expect("COLON")
                            fval = self.parse_expr()
                            fields_init.append((fn_field, fval))
                            if not self.match("COMMA"):
                                break
                        self.expect("RBRACE")
                        return StructLit(full_name, fields_init, tok.filename, tok.line)
                    else:
                        self.pos = saved_pos
                except CadlError:
                    self.pos = saved_pos
            if (self.peek().kind == "DOT"
                and self.peek(1).kind == "IDENT"
                and self.peek(2).kind == "COLON2"):
                self.advance()  # '.'
                sub_name = self.advance().value
                self.advance()  # '::'
                variant = self.expect("IDENT").value
                args = []
                if self.match("LPAREN"):
                    while self.peek().kind != "RPAREN":
                        args.append(self.parse_expr())
                        if not self.match("COMMA"):
                            break
                    self.expect("RPAREN")
                return EnumVariantExpr(f"{tok.value}.{sub_name}", variant, tok.filename, tok.line, args)
            if (self.peek().kind == "DOT"
                and self.peek(1).kind == "IDENT"
                and self.peek(2).kind == "LBRACE"
                and self.peek(3).kind == "IDENT"
                and self.peek(4).kind == "COLON"):
                self.advance()  # '.'
                sub_name = self.advance().value
                self.advance()  # '{'
                fields_init: List[Tuple[str, object]] = []
                while self.peek().kind != "RBRACE":
                    fn_field = self.expect("IDENT").value
                    self.expect("COLON")
                    fval = self.parse_expr()
                    fields_init.append((fn_field, fval))
                    if not self.match("COMMA"):
                        break
                self.expect("RBRACE")
                return StructLit(f"{tok.value}.{sub_name}", fields_init, tok.filename, tok.line)
            if self.match("COLON2"):
                variant = self.expect("IDENT").value
                args = []
                if self.match("LPAREN"):
                    while self.peek().kind != "RPAREN":
                        args.append(self.parse_expr())
                        if not self.match("COMMA"):
                            break
                    self.expect("RPAREN")
                return EnumVariantExpr(tok.value, variant, tok.filename, tok.line, args)
            if self.match("LPAREN"):
                args, named_args = self._parse_call_args()
                return CallExpr(tok.value, args, tok.filename, tok.line, [], named_args)
            if (self.peek().kind == "LBRACE"
                and self.peek(1).kind == "IDENT"
                and self.peek(2).kind == "COLON"):
                self.advance()  # consume '{'
                fields_init: List[Tuple[str, object]] = []
                while self.peek().kind != "RBRACE":
                    fn_field = self.expect("IDENT").value
                    self.expect("COLON")
                    fval = self.parse_expr()
                    fields_init.append((fn_field, fval))
                    if not self.match("COMMA"):
                        break
                self.expect("RBRACE")
                return StructLit(tok.value, fields_init, tok.filename, tok.line)
            return Ident(tok.value, tok.filename, tok.line)
        if tok.kind == "PIPE":
            self.advance()
            cparams: List[Tuple[str, Optional[str]]] = []
            while self.peek().kind != "PIPE":
                pname = self.expect("IDENT", "Expected closure parameter name.").value
                ptype = None
                if self.match("COLON"):
                    ptype, _ = self.parse_type()
                cparams.append((pname, ptype))
                if not self.match("COMMA"):
                    break
            self.expect("PIPE", "Expected closing '|' for closure parameters.")
            if self.peek().kind == "LBRACE":
                cbody = self.parse_block()
                return ClosureExpr(cparams, cbody, True, tok.filename, tok.line)
            cbody = self.parse_expr()
            return ClosureExpr(cparams, cbody, False, tok.filename, tok.line)
        if tok.kind == "OROR":
            self.advance()
            if self.peek().kind == "LBRACE":
                cbody = self.parse_block()
                return ClosureExpr([], cbody, True, tok.filename, tok.line)
            cbody = self.parse_expr()
            return ClosureExpr([], cbody, False, tok.filename, tok.line)
        if tok.kind == "LPAREN":
            self.advance()
            expr = self.parse_expr()
            if self.match("COMMA"):
                elems = [expr]
                while self.peek().kind != "RPAREN":
                    elems.append(self.parse_expr())
                    if not self.match("COMMA"):
                        break
                self.expect("RPAREN")
                if len(elems) >= 2:
                    return TupleLit(elems, tok.filename, tok.line)
                return elems[0]
            self.expect("RPAREN")
            return expr
        raise CadlError(f"Unexpected token {tok.kind} ({tok.value!r})", tok.filename, tok.line)


# =====================================================================
# Module Loader
# =====================================================================

import copy

def _is_array_type(t: str) -> bool:
    if not (bool(t) and t.startswith("[") and t.endswith("]") and ";" in t):
        return False
    inner = t[1:-1]
    depth = 0
    for ch in inner:
        if ch in "([<":
            depth += 1
        elif ch in ")]>":
            depth -= 1
        elif ch == ";" and depth == 0:
            return True
    return False

def _split_array_type(t: str) -> Tuple[str, int]:
    inner = t[1:-1]
    depth = 0
    semi_idx = -1
    for i, ch in enumerate(inner):
        if ch in "([<":
            depth += 1
        elif ch in ")]>":
            depth -= 1
        elif ch == ";" and depth == 0:
            semi_idx = i
            break
    if semi_idx < 0:
        return "i32", 1
    return inner[:semi_idx].strip(), int(inner[semi_idx + 1:].strip())

def _is_tuple_type(t: str) -> bool:
    return bool(t) and t.startswith("(") and t.endswith(")") and len(t) > 2

def _split_tuple_types(t: str) -> List[str]:
    if not _is_tuple_type(t):
        return []
    return _split_top_level_args(t[1:-1])

def _is_fn_type(t: str) -> bool:
    return bool(t) and t.startswith("fn(") and ")->" in t

def _split_fn_type(t: str) -> Tuple[List[str], str]:
    depth = 0
    close_idx = -1
    for i in range(2, len(t)):
        ch = t[i]
        if ch in ("(", "<"):
            depth += 1
        elif ch in (")", ">"):
            depth -= 1
            if depth == 0:
                close_idx = i
                break
    if close_idx < 0 or not t[close_idx:].startswith(")->"):
        return [], "void"
    params_str = t[3:close_idx].strip()
    ret_t = t[close_idx + 3:].strip()
    params = _split_top_level_args(params_str) if params_str else []
    return params, ret_t

def _resolve_self_type_str(t: str, target_type: str) -> str:
    if t == "Self":
        return target_type
    if _is_fn_type(t):
        ps, rt = _split_fn_type(t)
        return f"fn({','.join(_resolve_self_type_str(p, target_type) for p in ps)})->{_resolve_self_type_str(rt, target_type)}"
    if _is_tuple_type(t):
        return f"({','.join(_resolve_self_type_str(e, target_type) for e in _split_tuple_types(t))})"
    if t.startswith("vec<") and t.endswith(">"):
        return f"vec<{_resolve_self_type_str(t[4:-1], target_type)}>"
    if t.startswith("map<") and t.endswith(">"):
        kt, vt = t[4:-1].split(",", 1)
        return f"map<{_resolve_self_type_str(kt, target_type)},{_resolve_self_type_str(vt, target_type)}>"
    if t.startswith("soa<") and t.endswith(">"):
        return f"soa<{_resolve_self_type_str(t[4:-1], target_type)}>"
    if t.startswith("pool<") and t.endswith(">"):
        return f"pool<{_resolve_self_type_str(t[5:-1], target_type)}>"
    if t.startswith("handle<") and t.endswith(">"):
        return f"handle<{_resolve_self_type_str(t[7:-1], target_type)}>"
    return t

def _resolve_self_in_ast(node, target_type: str):
    if node is None:
        return
    if isinstance(node, list):
        for item in node:
            _resolve_self_in_ast(item, target_type)
        return
    if isinstance(node, tuple):
        for item in node:
            _resolve_self_in_ast(item, target_type)
        return
    if isinstance(node, Param):
        node.type_name = _resolve_self_type_str(node.type_name, target_type)
        return
    if isinstance(node, FnDecl):
        node.ret_type = _resolve_self_type_str(node.ret_type, target_type)
        for p in node.params:
            _resolve_self_in_ast(p, target_type)
        _resolve_self_in_ast(node.body, target_type)
        return
    if isinstance(node, LetStmt) and node.type_name:
        node.type_name = _resolve_self_type_str(node.type_name, target_type)
    elif isinstance(node, LetTupleStmt):
        node.type_names = [_resolve_self_type_str(tn, target_type) if tn else None for tn in node.type_names]
        if node.tuple_type:
            node.tuple_type = _resolve_self_type_str(node.tuple_type, target_type)
    elif isinstance(node, StructLit):
        if node.struct_name == "Self":
            node.struct_name = target_type
        for _, fv in node.fields:
            _resolve_self_in_ast(fv, target_type)
        return
    elif isinstance(node, EnumVariantExpr):
        if node.enum_name == "Self":
            node.enum_name = target_type
    elif isinstance(node, VecAlloc):
        node.elem_type = _resolve_self_type_str(node.elem_type, target_type)
    elif isinstance(node, MapAlloc):
        node.val_type = _resolve_self_type_str(node.val_type, target_type)
    if hasattr(node, "__dict__"):
        for v in node.__dict__.values():
            if isinstance(v, (list, tuple)) or hasattr(v, "__dict__"):
                _resolve_self_in_ast(v, target_type)

def lower_impls(traits: List[TraitDecl], impls: List[ImplDecl]) -> Tuple[Dict[Tuple[str, str], FnDecl], List[FnDecl]]:
    trait_map = {t.name: t for t in traits}
    methods_map: Dict[Tuple[str, str], FnDecl] = {}
    lowered_fns: List[FnDecl] = []
    for imp in impls:
        provided_names: Set[str] = set()
        for m in imp.methods:
            provided_names.add(m.name)
            m_copy = copy.deepcopy(m)
            _resolve_self_in_ast(m_copy, imp.target_type)
            m_copy.name = f"{imp.target_type}__{m.name}"
            key = (imp.target_type, m.name)
            if key in methods_map:
                raise CadlError(f"Duplicate method '{m.name}' on type '{imp.target_type}'", m.filename, m.line)
            methods_map[key] = m_copy
            lowered_fns.append(m_copy)
        # Inherit default trait methods if not overridden in impl Trait for Type
        if imp.trait_name and imp.trait_name in trait_map:
            tdecl = trait_map[imp.trait_name]
            for tm in tdecl.methods:
                if tm.name not in provided_names and tm.default_body is not None:
                    def_fn = FnDecl(
                        f"{imp.target_type}__{tm.name}",
                        copy.deepcopy(tm.params),
                        tm.ret_type,
                        copy.deepcopy(tm.default_body),
                        tm.filename,
                        tm.line,
                    )
                    _resolve_self_in_ast(def_fn, imp.target_type)
                    key = (imp.target_type, tm.name)
                    if key not in methods_map:
                        methods_map[key] = def_fn
                        lowered_fns.append(def_fn)
    return methods_map, lowered_fns


# =====================================================================
# Generics Monomorphization
# =====================================================================

_BUILTIN_GENERIC_CONTAINERS = {"vec", "map", "soa", "pool", "handle", "Option", "Result", "dyn", "chan", "Task"}

def _is_dyn_type(t: str) -> bool:
    return bool(t) and t.startswith("dyn<") and t.endswith(">")

def _dyn_trait_name(t: str) -> str:
    return t[4:-1]

_OP_INTERFACES: Dict[str, Tuple[str, int]] = {
    "Add": ("add", 2),
    "Sub": ("sub", 2),
    "Mul": ("mul", 2),
    "Div": ("div", 2),
    "Rem": ("rem", 2),
    "Eq":  ("eq",  2),
    "Ord": ("cmp", 2),
    "Neg": ("neg", 1),
}

_BINOP_METHOD: Dict[str, str] = {
    "+": "add",
    "-": "sub",
    "*": "mul",
    "/": "div",
    "%": "rem",
    "==": "eq",
    "!=": "eq",
    "<": "cmp",
    "<=": "cmp",
    ">": "cmp",
    ">=": "cmp",
}

def _resolve_call_args(
    params: List[Param],
    pos_args: list,
    named_args: List[Tuple[str, object]],
    call_label: str,
    filename: str,
    line: int,
) -> list:
    if not named_args and len(pos_args) == len(params):
        return list(pos_args)
    if len(pos_args) > len(params):
        raise CadlError(
            f"{call_label} expects at most {len(params)} arg(s), got {len(pos_args)}",
            filename, line,
        )
    slots: List[Optional[object]] = [None] * len(params)
    filled: List[bool] = [False] * len(params)
    for i, a in enumerate(pos_args):
        slots[i] = a
        filled[i] = True
    name_to_idx = {p.name: i for i, p in enumerate(params)}
    for aname, aval in named_args:
        if aname not in name_to_idx:
            valid = ", ".join(p.name for p in params) or "(none)"
            raise CadlError(
                f"Unknown named argument '{aname}' in {call_label}",
                filename, line,
                f"Valid parameter names: {valid}.",
            )
        idx = name_to_idx[aname]
        if filled[idx]:
            raise CadlError(
                f"Duplicate argument for parameter '{aname}' in {call_label}",
                filename, line,
            )
        slots[idx] = aval
        filled[idx] = True
    resolved: list = []
    for i, p in enumerate(params):
        if filled[i]:
            resolved.append(slots[i])
        elif p.default_expr is not None:
            resolved.append(p.default_expr)
        else:
            raise CadlError(
                f"Missing required argument '{p.name}' in {call_label}",
                filename, line,
            )
    return resolved

def _split_top_level_args(s: str) -> List[str]:
    parts: List[str] = []
    depth = 0
    cur: List[str] = []
    for ch in s:
        if ch in ("<", "("):
            depth += 1
            cur.append(ch)
        elif ch in (">", ")"):
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())
    return parts

def _parse_generic_type_str(t: str) -> Tuple[str, List[str]]:
    if "<" in t and t.endswith(">"):
        idx = t.index("<")
        base = t[:idx]
        inner = t[idx + 1:-1]
        return base, _split_top_level_args(inner)
    return t, []

def _mangle_type_atom(t: str) -> str:
    if _is_array_type(t):
        et, n = _split_array_type(t)
        return f"Arr_{_mangle_type_atom(et)}_{n}"
    if _is_dyn_type(t):
        return f"Dyn_{_dyn_trait_name(t)}"
    if _is_fn_type(t):
        ps, rt = _split_fn_type(t)
        p_part = "_".join(_mangle_type_atom(p) for p in ps) if ps else "void"
        return f"Fn_{len(ps)}_{p_part}__{_mangle_type_atom(rt)}"
    if _is_tuple_type(t):
        elems = _split_tuple_types(t)
        return "Tup_" + str(len(elems)) + "_" + "_".join(_mangle_type_atom(e) for e in elems)
    base, args = _parse_generic_type_str(t)
    if not args:
        return base
    if base in _BUILTIN_GENERIC_CONTAINERS:
        return base + "_" + "_".join(_mangle_type_atom(a) for a in args)
    return base + "__" + "__".join(_mangle_type_atom(a) for a in args)

def _subst_type_str(t: str, subst: Dict[str, str]) -> str:
    if t in subst:
        return subst[t]
    if _is_array_type(t):
        et, n = _split_array_type(t)
        return f"[{_subst_type_str(et, subst)}; {n}]"
    if _is_fn_type(t):
        ps, rt = _split_fn_type(t)
        return f"fn({','.join(_subst_type_str(p, subst) for p in ps)})->{_subst_type_str(rt, subst)}"
    if _is_tuple_type(t):
        return f"({','.join(_subst_type_str(e, subst) for e in _split_tuple_types(t))})"
    base, args = _parse_generic_type_str(t)
    if not args:
        return t
    new_args = [_subst_type_str(a, subst) for a in args]
    return f"{base}<{','.join(new_args)}>"

def _subst_in_ast(node, subst: Dict[str, str]):
    if node is None:
        return
    if isinstance(node, list):
        for item in node:
            _subst_in_ast(item, subst)
        return
    if isinstance(node, tuple):
        for item in node:
            _subst_in_ast(item, subst)
        return
    if isinstance(node, Param):
        node.type_name = _subst_type_str(node.type_name, subst)
        return
    if isinstance(node, FnDecl):
        node.ret_type = _subst_type_str(node.ret_type, subst)
        for p in node.params:
            _subst_in_ast(p, subst)
        _subst_in_ast(node.body, subst)
        return
    if isinstance(node, LetStmt) and node.type_name:
        node.type_name = _subst_type_str(node.type_name, subst)
    elif isinstance(node, LetTupleStmt):
        node.type_names = [_subst_type_str(tn, subst) if tn else None for tn in node.type_names]
        if node.tuple_type:
            node.tuple_type = _subst_type_str(node.tuple_type, subst)
    elif isinstance(node, StructLit):
        node.struct_name = _subst_type_str(node.struct_name, subst)
        for _, fv in node.fields:
            _subst_in_ast(fv, subst)
        return
    elif isinstance(node, EnumVariantExpr):
        node.enum_name = _subst_type_str(node.enum_name, subst)
    elif isinstance(node, CallExpr):
        if node.type_args:
            node.type_args = [_subst_type_str(a, subst) for a in node.type_args]
    elif isinstance(node, VecAlloc):
        node.elem_type = _subst_type_str(node.elem_type, subst)
    elif isinstance(node, MapAlloc):
        node.key_type = _subst_type_str(node.key_type, subst)
        node.val_type = _subst_type_str(node.val_type, subst)
    elif isinstance(node, SoaAlloc):
        node.struct_name = _subst_type_str(node.struct_name, subst)
    elif isinstance(node, PoolAlloc):
        node.struct_name = _subst_type_str(node.struct_name, subst)
    elif isinstance(node, ClosureExpr):
        node.params = [(pn, _subst_type_str(pt, subst) if pt else None) for pn, pt in node.params]
        _subst_in_ast(node.body, subst)
        return
    if hasattr(node, "__dict__"):
        for v in node.__dict__.values():
            if isinstance(v, (list, tuple)) or hasattr(v, "__dict__"):
                _subst_in_ast(v, subst)

def _unify_type(pattern: str, concrete: str, tparam_set: Set[str], bindings: Dict[str, str]):
    if pattern in tparam_set:
        if pattern not in bindings:
            bindings[pattern] = concrete
        return
    if _is_fn_type(pattern) and _is_fn_type(concrete):
        pp, pr = _split_fn_type(pattern)
        cp, cr = _split_fn_type(concrete)
        if len(pp) == len(cp):
            for pa, ca in zip(pp, cp):
                _unify_type(pa, ca, tparam_set, bindings)
            _unify_type(pr, cr, tparam_set, bindings)
        return
    if _is_tuple_type(pattern) and _is_tuple_type(concrete):
        pe = _split_tuple_types(pattern)
        ce = _split_tuple_types(concrete)
        if len(pe) == len(ce):
            for pa, ca in zip(pe, ce):
                _unify_type(pa, ca, tparam_set, bindings)
        return
    pbase, pargs = _parse_generic_type_str(pattern)
    cbase, cargs = _parse_generic_type_str(concrete)
    if pbase == cbase and len(pargs) == len(cargs):
        for pa, ca in zip(pargs, cargs):
            _unify_type(pa, ca, tparam_set, bindings)

def monomorphize_program(
    enums: List[EnumDecl],
    structs: List[StructDecl],
    externs: List[ExternFnDecl],
    funcs: List[FnDecl],
    traits: List[TraitDecl],
    impls: List[ImplDecl],
):
    gen_structs: Dict[str, StructDecl] = {s.name: s for s in structs if s.type_params}
    concrete_structs: List[StructDecl] = [s for s in structs if not s.type_params]
    struct_by_name: Dict[str, StructDecl] = {s.name: s for s in concrete_structs}

    gen_funcs: Dict[str, FnDecl] = {f.name: f for f in funcs if f.type_params}
    concrete_funcs: List[FnDecl] = [f for f in funcs if not f.type_params]
    fn_by_name: Dict[str, FnDecl] = {f.name: f for f in concrete_funcs}

    gen_impls: List[ImplDecl] = [im for im in impls if im.type_params or "<" in im.target_type]
    concrete_impls: List[ImplDecl] = [im for im in impls if not im.type_params and "<" not in im.target_type]

    if not gen_structs and not gen_funcs and not gen_impls:
        return enums, structs, externs, funcs, traits, impls

    instantiated_structs: Dict[str, str] = {}   # canonical "Pair<i32,str>" -> mangled "Pair__i32__str"
    instantiated_funcs: Dict[str, str] = {}     # canonical "clamp<f32>" -> mangled "clamp__f32"
    extern_by_name: Dict[str, ExternFnDecl] = {ex.name: ex for ex in externs}
    trait_by_name: Dict[str, TraitDecl] = {tr.name: tr for tr in traits}
    trait_impls_map: Dict[str, Set[str]] = {}
    for im in concrete_impls:
        if im.trait_name:
            trait_impls_map.setdefault(im.trait_name, set()).add(im.target_type)

    def _check_bounds(kind_label: str, name: str, tparams: List[str], tbounds: Dict[str, List[str]], concrete_args: List[str], err_file: str, err_line: int):
        if not tbounds:
            return
        for tp, targ in zip(tparams, concrete_args):
            for req_trait in tbounds.get(tp, []):
                if req_trait not in trait_by_name and req_trait not in _OP_INTERFACES:
                    raise CadlError(
                        f"Unknown interface/trait '{req_trait}' in bound on type parameter '{tp}' of {kind_label} '{name}'",
                        err_file, err_line,
                    )
                if _is_dyn_type(targ) and _dyn_trait_name(targ) == req_trait:
                    continue
                if targ not in trait_impls_map.get(req_trait, set()):
                    raise CadlError(
                        f"Type '{targ}' does not satisfy bound '{req_trait}' required by type parameter '{tp}' of {kind_label} '{name}'",
                        err_file, err_line,
                        f"Implement it with: impl {req_trait} for {targ} {{ ... }}",
                    )

    # Pre-index methods on concrete impls for lightweight type inference
    def _find_method_ret(obj_t: str, mname: str) -> Optional[str]:
        for im in concrete_impls:
            if im.target_type == obj_t:
                for m in im.methods:
                    if m.name == mname:
                        return _resolve_self_type_str(m.ret_type, obj_t)
        return None

    def ensure_struct_type(t: str) -> str:
        """Recursively instantiate any generic structs inside type string `t` and return its mangled CADL type."""
        if _is_fn_type(t):
            ps, rt = _split_fn_type(t)
            return f"fn({','.join(ensure_struct_type(p) for p in ps)})->{ensure_struct_type(rt)}"
        if _is_tuple_type(t):
            return f"({','.join(ensure_struct_type(e) for e in _split_tuple_types(t))})"
        base, args = _parse_generic_type_str(t)
        if not args:
            return t
        new_args = [ensure_struct_type(a) for a in args]
        if base in _BUILTIN_GENERIC_CONTAINERS:
            return f"{base}<{','.join(new_args)}>"
        if base not in gen_structs:
            return f"{base}<{','.join(new_args)}>"
        canon = f"{base}<{','.join(new_args)}>"
        if canon in instantiated_structs:
            return instantiated_structs[canon]
        tmpl = gen_structs[base]
        if len(new_args) != len(tmpl.type_params):
            raise CadlError(
                f"Generic struct '{base}' expects {len(tmpl.type_params)} type argument(s), got {len(new_args)}",
                tmpl.filename, tmpl.line,
            )
        _check_bounds("struct", base, tmpl.type_params, tmpl.type_bounds, new_args, tmpl.filename, tmpl.line)
        mangled = _mangle_type_atom(canon)
        instantiated_structs[canon] = mangled
        subst = dict(zip(tmpl.type_params, new_args))
        new_fields = [(fn, ensure_struct_type(_subst_type_str(ft, subst))) for fn, ft in tmpl.fields]
        c_struct = StructDecl(mangled, new_fields, tmpl.filename, tmpl.line, [])
        concrete_structs.append(c_struct)
        struct_by_name[mangled] = c_struct

        # Instantiate all matching generic impl blocks for this struct!
        for gim in gen_impls:
            gbase, gargs = _parse_generic_type_str(gim.target_type)
            if gbase == base and len(gargs) == len(new_args):
                im_subst = dict(zip(gargs, new_args))
                im_subst["Self"] = mangled
                new_methods: List[FnDecl] = []
                for gm in gim.methods:
                    mc = copy.deepcopy(gm)
                    _subst_in_ast(mc, im_subst)
                    mc.type_params = []
                    new_methods.append(mc)
                cim = ImplDecl(mangled, gim.trait_name, new_methods, gim.filename, gim.line, [])
                concrete_impls.append(cim)
                if gim.trait_name:
                    trait_impls_map.setdefault(gim.trait_name, set()).add(mangled)
                # Process newly instantiated impl methods so nested generic types/calls get instantiated too
                for mc in new_methods:
                    _process_fn(mc)
        return mangled

    def ensure_fn_inst(fname: str, targs: List[str], err_file: str, err_line: int) -> str:
        tmpl = gen_funcs[fname]
        if len(targs) != len(tmpl.type_params):
            raise CadlError(
                f"Generic function '{fname}' expects {len(tmpl.type_params)} type argument(s), got {len(targs)}",
                err_file, err_line,
            )
        concrete_args = [ensure_struct_type(a) for a in targs]
        _check_bounds("function", fname, tmpl.type_params, tmpl.type_bounds, concrete_args, err_file, err_line)
        canon = f"{fname}<{','.join(concrete_args)}>"
        if canon in instantiated_funcs:
            return instantiated_funcs[canon]
        mangled = f"{fname}__{'__'.join(_mangle_type_atom(a) for a in concrete_args)}"
        instantiated_funcs[canon] = mangled
        subst = dict(zip(tmpl.type_params, concrete_args))
        fn_copy = copy.deepcopy(tmpl)
        fn_copy.name = mangled
        fn_copy.type_params = []
        _subst_in_ast(fn_copy, subst)
        concrete_funcs.append(fn_copy)
        fn_by_name[mangled] = fn_copy
        _process_fn(fn_copy)
        return mangled

    def _infer_light(expr, env: Dict[str, str]) -> str:
        if isinstance(expr, IntLit): return "i32"
        if isinstance(expr, FloatLit): return "f32"
        if isinstance(expr, StrLit): return "str"
        if isinstance(expr, BoolLit): return "bool"
        if isinstance(expr, NullLit): return "ptr"
        if isinstance(expr, Ident): return env.get(expr.name, "i32")
        if isinstance(expr, StructLit): return ensure_struct_type(expr.struct_name)
        if isinstance(expr, VecAlloc): return f"vec<{ensure_struct_type(expr.elem_type)}>"
        if isinstance(expr, ChanAlloc): return f"chan<{ensure_struct_type(expr.elem_type)}>"
        if isinstance(expr, VecLit):
            if expr.elems: return f"vec<{_infer_light(expr.elems[0], env)}>"
            return f"vec<{expr.elem_type}>" if expr.elem_type else "vec<i32>"
        if isinstance(expr, TupleLit):
            return f"({','.join(_infer_light(e, env) for e in expr.elems)})"
        if isinstance(expr, FStrExpr): return "str"
        if isinstance(expr, MapAlloc): return f"map<{expr.key_type},{ensure_struct_type(expr.val_type)}>"
        if isinstance(expr, SoaAlloc): return f"soa<{ensure_struct_type(expr.struct_name)}>"
        if isinstance(expr, PoolAlloc): return f"pool<{ensure_struct_type(expr.struct_name)}>"
        if isinstance(expr, EnumVariantExpr):
            et = ensure_struct_type(expr.enum_name)
            mret = _find_method_ret(et, expr.variant)
            return ensure_struct_type(mret) if mret else et
        if isinstance(expr, TryExpr):
            it = _infer_light(expr.expr, env)
            b, a = _parse_generic_type_str(it)
            if b in ("Option", "Result") and a:
                return a[0]
            return it
        if isinstance(expr, UnaryOp):
            return "bool" if expr.op == "!" else _infer_light(expr.expr, env)
        if isinstance(expr, BinOp):
            if expr.op in ("==", "!=", "<", "<=", ">", ">=", "&&", "||"): return "bool"
            lt, rt = _infer_light(expr.left, env), _infer_light(expr.right, env)
            if "f64" in (lt, rt): return "f64"
            if "f32" in (lt, rt): return "f32"
            return lt
        if isinstance(expr, FieldAccess):
            ot = _infer_light(expr.obj, env)
            if ot in struct_by_name:
                for fn, ft in struct_by_name[ot].fields:
                    if fn == expr.field:
                        return ft
            return "i32"
        if isinstance(expr, IndexAccess):
            ot = _infer_light(expr.obj, env)
            if ot.startswith("vec<") and ot.endswith(">"): return ot[4:-1]
            if ot.startswith("map<") and ot.endswith(">"): return ot[4:-1].split(",", 1)[1]
            if ot.startswith("pool<") and ot.endswith(">"): return ot[5:-1]
            return "i32"
        if isinstance(expr, MethodCall):
            ot = _infer_light(expr.obj, env)
            if ot.startswith("vec<") and ot.endswith(">") and expr.method == "pop": return ot[4:-1]
            if ot.startswith("map<") and ot.endswith(">") and expr.method == "get": return ot[4:-1].split(",", 1)[1]
            mret = _find_method_ret(ot, expr.method)
            return ensure_struct_type(mret) if mret else "void"
        if isinstance(expr, CallExpr):
            if expr.callee in BUILTIN_SIGS: return BUILTIN_SIGS[expr.callee][1]
            if expr.callee in extern_by_name: return extern_by_name[expr.callee].ret_type
            if expr.callee in fn_by_name: return fn_by_name[expr.callee].ret_type
            return "i32"
        return "i32"

    def _process_expr(expr, env: Dict[str, str]):
        if expr is None:
            return
        if isinstance(expr, StructLit):
            expr.struct_name = ensure_struct_type(expr.struct_name)
            for _, fv in expr.fields:
                _process_expr(fv, env)
        elif isinstance(expr, EnumVariantExpr):
            expr.enum_name = ensure_struct_type(expr.enum_name)
            for a in expr.args:
                _process_expr(a, env)
        elif isinstance(expr, VecAlloc):
            expr.elem_type = ensure_struct_type(expr.elem_type)
        elif isinstance(expr, ChanAlloc):
            expr.elem_type = ensure_struct_type(expr.elem_type)
            if expr.cap_expr is not None:
                _process_expr(expr.cap_expr, env)
        elif isinstance(expr, MapAlloc):
            expr.key_type = ensure_struct_type(expr.key_type)
            expr.val_type = ensure_struct_type(expr.val_type)
        elif isinstance(expr, SoaAlloc):
            expr.struct_name = ensure_struct_type(expr.struct_name)
            _process_expr(expr.count_expr, env)
        elif isinstance(expr, PoolAlloc):
            expr.struct_name = ensure_struct_type(expr.struct_name)
            _process_expr(expr.cap_expr, env)
        elif isinstance(expr, CallExpr):
            for a in expr.args:
                _process_expr(a, env)
            for _, na in expr.named_args:
                _process_expr(na, env)
            if expr.callee in gen_funcs:
                tmpl = gen_funcs[expr.callee]
                if expr.type_args:
                    targs = [ensure_struct_type(a) for a in expr.type_args]
                else:
                    # Automatic type inference from call arguments (including named & default args)!
                    bindings: Dict[str, str] = {}
                    tparam_set = set(tmpl.type_params)
                    eff_args = _resolve_call_args(tmpl.params, expr.args, expr.named_args, f"Function '{expr.callee}'", expr.filename, expr.line)
                    for p, arg_e in zip(tmpl.params, eff_args):
                        arg_t = _infer_light(arg_e, env)
                        _unify_type(p.type_name, arg_t, tparam_set, bindings)
                    missing = [tp for tp in tmpl.type_params if tp not in bindings]
                    if missing:
                        raise CadlError(
                            f"Cannot infer type parameter(s) {', '.join(missing)} for generic function '{expr.callee}'",
                            expr.filename, expr.line,
                            f"Specify explicit type arguments, e.g. '{expr.callee}<i32>(...)'.",
                        )
                    targs = [bindings[tp] for tp in tmpl.type_params]
                mangled = ensure_fn_inst(expr.callee, targs, expr.filename, expr.line)
                expr.callee = mangled
                expr.type_args = []
        elif isinstance(expr, MethodCall):
            _process_expr(expr.obj, env)
            for a in expr.args:
                _process_expr(a, env)
            for _, na in expr.named_args:
                _process_expr(na, env)
        elif isinstance(expr, BinOp):
            _process_expr(expr.left, env)
            _process_expr(expr.right, env)
        elif isinstance(expr, TryExpr):
            _process_expr(expr.expr, env)
        elif isinstance(expr, UnaryOp):
            _process_expr(expr.expr, env)
        elif isinstance(expr, FieldAccess):
            _process_expr(expr.obj, env)
        elif isinstance(expr, IndexAccess):
            _process_expr(expr.obj, env)
            _process_expr(expr.index, env)
        elif isinstance(expr, TupleLit):
            for e in expr.elems:
                _process_expr(e, env)

    def _process_stmts(stmts: list, env: Dict[str, str]):
        local_env = dict(env)
        for st in stmts:
            if isinstance(st, LetStmt):
                if st.type_name:
                    st.type_name = ensure_struct_type(st.type_name)
                _process_expr(st.expr, local_env)
                local_env[st.name] = st.type_name or _infer_light(st.expr, local_env)
            elif isinstance(st, LetTupleStmt):
                st.type_names = [ensure_struct_type(tn) if tn else None for tn in st.type_names]
                if st.tuple_type:
                    st.tuple_type = ensure_struct_type(st.tuple_type)
                _process_expr(st.expr, local_env)
                rt = st.tuple_type or _infer_light(st.expr, local_env)
                rt_elems = _split_tuple_types(rt) if _is_tuple_type(rt) else []
                for idx_t, nm in enumerate(st.names):
                    if nm != "_":
                        local_env[nm] = st.type_names[idx_t] or (rt_elems[idx_t] if idx_t < len(rt_elems) else "i32")
            elif isinstance(st, AssignStmt):
                _process_expr(st.target, local_env)
                _process_expr(st.expr, local_env)
            elif isinstance(st, ReturnStmt):
                _process_expr(st.expr, local_env)
            elif isinstance(st, ExprStmt):
                _process_expr(st.expr, local_env)
            elif isinstance(st, ArenaStmt):
                _process_expr(st.size_expr, local_env)
                _process_stmts(st.body, local_env)
            elif isinstance(st, ForRangeStmt):
                _process_expr(st.start, local_env)
                _process_expr(st.end, local_env)
                sub = dict(local_env)
                sub[st.var] = "i32"
                _process_stmts(st.body, sub)
            elif isinstance(st, ForInStmt):
                _process_expr(st.iterable, local_env)
                it_t = _infer_light(st.iterable, local_env)
                el_t = it_t[4:-1] if (it_t.startswith("vec<") and it_t.endswith(">")) else "i32"
                sub = dict(local_env)
                sub[st.var] = el_t
                _process_stmts(st.body, sub)
            elif isinstance(st, WhileStmt):
                _process_expr(st.cond, local_env)
                _process_stmts(st.body, local_env)
            elif isinstance(st, IfStmt):
                _process_expr(st.cond, local_env)
                _process_stmts(st.then_body, local_env)
                if st.else_body:
                    _process_stmts(st.else_body, local_env)
            elif isinstance(st, IfLetStmt):
                _process_expr(st.expr, local_env)
                _process_stmts(st.then_body, local_env)
                if st.else_body:
                    _process_stmts(st.else_body, local_env)
            elif isinstance(st, MatchStmt):
                _process_expr(st.target, local_env)
                for arm in st.arms:
                    _process_stmts(arm.body, local_env)
            elif isinstance(st, DeferStmt):
                _process_stmts(st.body, local_env)

    def _process_fn(fn: FnDecl):
        fn.ret_type = ensure_struct_type(fn.ret_type)
        env: Dict[str, str] = {}
        for p in fn.params:
            p.type_name = ensure_struct_type(p.type_name)
            env[p.name] = f"soa<{p.type_name}>" if p.is_soa else p.type_name
        _process_stmts(fn.body, env)

    # Process concrete structs, concrete impls, and concrete functions
    for s in list(concrete_structs):
        s.fields = [(fn, ensure_struct_type(ft)) for fn, ft in s.fields]
    for im in list(concrete_impls):
        for m in im.methods:
            _process_fn(m)
    for fn in list(concrete_funcs):
        _process_fn(fn)

    return enums, concrete_structs, externs, concrete_funcs, traits, concrete_impls

def _find_project_root(start_dir: str) -> Optional[str]:
    cur = os.path.abspath(start_dir)
    for _ in range(4):
        if os.path.isfile(os.path.join(cur, "cadl.toml")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def _resolve_pkg_entry_from_dir(pkg_dir: str, pkg_name: str) -> Optional[str]:
    if os.path.isfile(pkg_dir):
        return pkg_dir
    if not os.path.isdir(pkg_dir):
        return None
    toml_p = os.path.join(pkg_dir, "cadl.toml")
    if os.path.isfile(toml_p):
        try:
            cfg = _parse_cadl_toml(toml_p)
            ent = cfg.get("package", {}).get("entry")
            if ent and os.path.isfile(os.path.join(pkg_dir, ent)):
                return os.path.join(pkg_dir, ent)
        except Exception:
            pass
    for rel in ("src/lib.cadl", "lib.cadl", f"{pkg_name}.cadl", "src/main.cadl"):
        cand = os.path.join(pkg_dir, rel)
        if os.path.isfile(cand):
            return cand
    return None


def _rewrite_use_refs_in_ast(node, pkg_fns: Dict[str, Dict[str, str]], aliases: Dict[str, str]):
    if node is None:
        return
    if isinstance(node, list):
        for i, item in enumerate(node):
            node[i] = _rewrite_use_refs_in_ast(item, pkg_fns, aliases)
        return node
    if isinstance(node, EnumVariantExpr):
        for i, a in enumerate(node.args):
            node.args[i] = _rewrite_use_refs_in_ast(a, pkg_fns, aliases)
        if node.enum_name in pkg_fns and node.variant in pkg_fns[node.enum_name]:
            return CallExpr(pkg_fns[node.enum_name][node.variant], node.args, node.filename, node.line)
        return node
    if isinstance(node, CallExpr):
        if node.callee in aliases:
            node.callee = aliases[node.callee]
        for i, a in enumerate(node.args):
            node.args[i] = _rewrite_use_refs_in_ast(a, pkg_fns, aliases)
        return node
    if hasattr(node, "__dict__"):
        for k, v in list(node.__dict__.items()):
            if isinstance(v, (list, LetStmt, LetTupleStmt, AssignStmt, ArenaStmt, ForRangeStmt, ForInStmt, BreakStmt, ContinueStmt, WhileStmt, IfStmt, IfLetStmt, MatchStmt, MatchArm, ReturnStmt, DeferStmt, ExprStmt, EnumVariantExpr, StructLit, TryExpr, ClosureExpr, SpawnExpr, VecAlloc, ChanAlloc, VecLit, TupleLit, FStrExpr, MapAlloc, CallExpr, IndirectCall, MethodCall, BinOp, UnaryOp, FieldAccess, IndexAccess, FnDecl, ImplDecl, ConstDecl)):
                setattr(node, k, _rewrite_use_refs_in_ast(v, pkg_fns, aliases))
    return node


_LAST_LOADED_CONSTS: List[ConstDecl] = []

def _resolve_type_aliases(
    aliases: List[TypeAliasDecl],
    enums: List[EnumDecl],
    structs: List[StructDecl],
    externs: List[ExternFnDecl],
    funcs: List[FnDecl],
    traits: List[TraitDecl],
    impls: List[ImplDecl],
    consts: List[ConstDecl],
):
    if not aliases:
        return
    raw_map: Dict[str, TypeAliasDecl] = {}
    for a in aliases:
        if a.name in raw_map:
            raise CadlError(f"Duplicate type alias '{a.name}'", a.filename, a.line)
        raw_map[a.name] = a
    resolved: Dict[str, str] = {}
    visiting: Set[str] = set()

    def expand_type(t: str, err_file: str = "", err_line: int = 0) -> str:
        if not t:
            return t
        if t in resolved:
            return resolved[t]
        if t in raw_map:
            if t in visiting:
                ad = raw_map[t]
                raise CadlError(f"Cyclic type alias detected involving '{t}'", ad.filename, ad.line)
            visiting.add(t)
            ad = raw_map[t]
            res = expand_type(ad.target_type, ad.filename, ad.line)
            visiting.remove(t)
            resolved[t] = res
            return res
        if _is_array_type(t):
            et, n = _split_array_type(t)
            return f"[{expand_type(et, err_file, err_line)}; {n}]"
        if _is_fn_type(t):
            ps, rt = _split_fn_type(t)
            return f"fn({','.join(expand_type(p, err_file, err_line) for p in ps)})->{expand_type(rt, err_file, err_line)}"
        if _is_tuple_type(t):
            return f"({','.join(expand_type(e, err_file, err_line) for e in _split_tuple_types(t))})"
        base, args = _parse_generic_type_str(t)
        if args:
            new_args = [expand_type(a, err_file, err_line) for a in args]
            return f"{base}<{','.join(new_args)}>"
        return t

    for a in aliases:
        expand_type(a.name, a.filename, a.line)

    for s in structs:
        s.fields = [(fn, expand_type(ft, s.filename, s.line)) for fn, ft in s.fields]
    for e in enums:
        for v, ptypes in list(e.payloads.items()):
            e.payloads[v] = [expand_type(pt, e.filename, e.line) for pt in ptypes]
    for ex in externs:
        ex.ret_type = expand_type(ex.ret_type, ex.filename, ex.line)
        for p in ex.params:
            p.type_name = expand_type(p.type_name, ex.filename, ex.line)
    for tr in traits:
        for m in tr.methods:
            m.ret_type = expand_type(m.ret_type, m.filename, m.line)
            for p in m.params:
                p.type_name = expand_type(p.type_name, m.filename, m.line)
    for im in impls:
        im.target_type = expand_type(im.target_type, im.filename, im.line)
        for m in im.methods:
            _subst_in_ast(m, resolved)
    for fn in funcs:
        _subst_in_ast(fn, resolved)
    for c in consts:
        c.type_name = expand_type(c.type_name, c.filename, c.line)
        _subst_in_ast(c.expr, resolved)



@dataclass
class _ModuleInfo:
    mod_id: str
    abs_path: str
    items: Dict[str, Tuple[str, str, bool]]  # orig_name -> (kind, mangled_name, is_pub)


def _rewrite_module_type(
    t: str,
    ns_bindings: Dict[str, _ModuleInfo],
    type_aliases_map: Dict[str, str],
    filename: str,
    line: int,
) -> str:
    if not t or t in PRIMITIVE_TYPES or t == "Self":
        return t
    if _is_array_type(t):
        et, n = _split_array_type(t)
        return f"[{_rewrite_module_type(et, ns_bindings, type_aliases_map, filename, line)}; {n}]"
    if _is_fn_type(t):
        ps, rt = _split_fn_type(t)
        nps = [_rewrite_module_type(p, ns_bindings, type_aliases_map, filename, line) for p in ps]
        nrt = _rewrite_module_type(rt, ns_bindings, type_aliases_map, filename, line)
        return f"fn({','.join(nps)})->{nrt}"
    if _is_tuple_type(t):
        els = [_rewrite_module_type(e, ns_bindings, type_aliases_map, filename, line) for e in _split_tuple_types(t)]
        return f"({','.join(els)})"
    if _is_dyn_type(t):
        tr = _dyn_trait_name(t)
        return f"dyn<{_rewrite_module_type(tr, ns_bindings, type_aliases_map, filename, line)}>"
    base, args = _parse_generic_type_str(t)
    if args:
        nbase = _rewrite_module_type(base, ns_bindings, type_aliases_map, filename, line)
        nargs = [_rewrite_module_type(a, ns_bindings, type_aliases_map, filename, line) for a in args]
        return f"{nbase}<{','.join(nargs)}>"
    if "." in t:
        ns, item = t.split(".", 1)
        if ns in ns_bindings:
            minfo = ns_bindings[ns]
            if item not in minfo.items:
                raise CadlError(f"Module '{ns}' has no item '{item}'", filename, line)
            kind, mangled, is_pub = minfo.items[item]
            if not is_pub:
                raise CadlError(
                    f"'{item}' in module '{ns}' is private; mark it 'pub' to access it",
                    filename, line,
                )
            if kind not in ("struct", "enum", "type", "trait"):
                raise CadlError(f"'{ns}.{item}' is not a type", filename, line)
            return mangled
    if t in type_aliases_map:
        return type_aliases_map[t]
    return t


def _rewrite_module_ast(
    enums: List[EnumDecl],
    structs: List[StructDecl],
    externs: List[ExternFnDecl],
    funcs: List[FnDecl],
    traits: List[TraitDecl],
    impls: List[ImplDecl],
    consts: List[ConstDecl],
    type_aliases: List[TypeAliasDecl],
    ns_bindings: Dict[str, _ModuleInfo],
    val_aliases: Dict[str, str],
    type_aliases_map: Dict[str, str],
):
    if not ns_bindings and not val_aliases and not type_aliases_map:
        return

    def rw_t(t: str, fn: str, ln: int) -> str:
        return _rewrite_module_type(t, ns_bindings, type_aliases_map, fn, ln)

    def rw_expr(node, local_vars: Set[str]):
        if node is None:
            return None
        if isinstance(node, list):
            return [rw_expr(x, local_vars) for x in node]
        if isinstance(node, Ident):
            if node.name in val_aliases and node.name not in local_vars:
                node.name = val_aliases[node.name]
            return node
        if isinstance(node, FieldAccess):
            if isinstance(node.obj, Ident) and node.obj.name in ns_bindings and node.obj.name not in local_vars:
                ns = node.obj.name
                minfo = ns_bindings[ns]
                if node.field not in minfo.items:
                    raise CadlError(f"Module '{ns}' has no item '{node.field}'", node.filename, node.line)
                kind, mangled, is_pub = minfo.items[node.field]
                if not is_pub:
                    raise CadlError(
                        f"'{node.field}' in module '{ns}' is private; mark it 'pub' to access it",
                        node.filename, node.line,
                    )
                if kind not in ("const", "fn"):
                    raise CadlError(f"Cannot access '{ns}.{node.field}' as a value", node.filename, node.line)
                return Ident(mangled, node.filename, node.line)
            node.obj = rw_expr(node.obj, local_vars)
            return node
        if isinstance(node, MethodCall):
            node.args = [rw_expr(a, local_vars) for a in node.args]
            node.named_args = [(k, rw_expr(v, local_vars)) for k, v in node.named_args]
            if isinstance(node.obj, Ident) and node.obj.name in ns_bindings and node.obj.name not in local_vars:
                ns = node.obj.name
                minfo = ns_bindings[ns]
                if node.method not in minfo.items:
                    raise CadlError(f"Module '{ns}' has no item '{node.method}'", node.filename, node.line)
                kind, mangled, is_pub = minfo.items[node.method]
                if not is_pub:
                    raise CadlError(
                        f"'{node.method}' in module '{ns}' is private; mark it 'pub' to access it",
                        node.filename, node.line,
                    )
                if kind != "fn":
                    raise CadlError(f"'{ns}.{node.method}' is not a function", node.filename, node.line)
                return CallExpr(mangled, node.args, node.filename, node.line, [], node.named_args)
            node.obj = rw_expr(node.obj, local_vars)
            return node
        if isinstance(node, CallExpr):
            node.args = [rw_expr(a, local_vars) for a in node.args]
            node.named_args = [(k, rw_expr(v, local_vars)) for k, v in node.named_args]
            node.type_args = [rw_t(ta, node.filename, node.line) for ta in node.type_args]
            if node.callee in val_aliases and node.callee not in local_vars:
                node.callee = val_aliases[node.callee]
            return node
        if isinstance(node, StructLit):
            node.struct_name = rw_t(node.struct_name, node.filename, node.line)
            node.fields = [(k, rw_expr(v, local_vars)) for k, v in node.fields]
            return node
        if isinstance(node, EnumVariantExpr):
            node.args = [rw_expr(a, local_vars) for a in node.args]
            if node.enum_name not in ("Option", "Result"):
                node.enum_name = rw_t(node.enum_name, node.filename, node.line)
            return node
        if isinstance(node, VecAlloc):
            node.elem_type = rw_t(node.elem_type, node.filename, node.line)
            return node
        if isinstance(node, ChanAlloc):
            node.elem_type = rw_t(node.elem_type, node.filename, node.line)
            if node.cap_expr is not None:
                node.cap_expr = rw_expr(node.cap_expr, local_vars)
            return node
        if isinstance(node, MapAlloc):
            node.key_type = rw_t(node.key_type, node.filename, node.line)
            node.val_type = rw_t(node.val_type, node.filename, node.line)
            return node
        if isinstance(node, SoaAlloc):
            node.struct_name = rw_t(node.struct_name, node.filename, node.line)
            node.cap_expr = rw_expr(node.cap_expr, local_vars)
            return node
        if isinstance(node, PoolAlloc):
            node.struct_name = rw_t(node.struct_name, node.filename, node.line)
            node.cap_expr = rw_expr(node.cap_expr, local_vars)
            return node
        if isinstance(node, ClosureExpr):
            inner_locals = set(local_vars)
            new_params = []
            for pname, ptype in node.params:
                inner_locals.add(pname)
                new_params.append((pname, rw_t(ptype, node.filename, node.line) if ptype else None))
            node.params = new_params
            if node.is_block:
                node.body = rw_block(node.body, inner_locals)
            else:
                node.body = rw_expr(node.body, inner_locals)
            return node
        if isinstance(node, SpawnExpr):
            node.body = rw_block(node.body, set(local_vars))
            return node
        if isinstance(node, BinOp):
            node.left = rw_expr(node.left, local_vars)
            node.right = rw_expr(node.right, local_vars)
            return node
        if isinstance(node, UnaryOp):
            node.operand = rw_expr(node.operand, local_vars)
            return node
        if isinstance(node, IndexAccess):
            node.obj = rw_expr(node.obj, local_vars)
            node.index = rw_expr(node.index, local_vars)
            return node
        if isinstance(node, IndirectCall):
            node.callee = rw_expr(node.callee, local_vars)
            node.args = [rw_expr(a, local_vars) for a in node.args]
            return node
        if isinstance(node, TryExpr):
            node.expr = rw_expr(node.expr, local_vars)
            return node
        if isinstance(node, VecLit):
            node.elems = [rw_expr(e, local_vars) for e in node.elems]
            return node
        if isinstance(node, ArrayRepeatLit):
            node.value = rw_expr(node.value, local_vars)
            return node
        if isinstance(node, TupleLit):
            node.elems = [rw_expr(e, local_vars) for e in node.elems]
            return node
        if isinstance(node, FStrExpr):
            node.parts = [rw_expr(p, local_vars) for p in node.parts]
            return node
        return node

    def rw_block(stmts: List[object], local_vars: Set[str]) -> List[object]:
        cur = set(local_vars)
        out = []
        for s in stmts:
            out.append(rw_stmt(s, cur))
        return out

    def rw_stmt(stmt, local_vars: Set[str]):
        if isinstance(stmt, LetStmt):
            if stmt.type_name:
                stmt.type_name = rw_t(stmt.type_name, stmt.filename, stmt.line)
            stmt.expr = rw_expr(stmt.expr, local_vars)
            local_vars.add(stmt.name)
            return stmt
        if isinstance(stmt, LetTupleStmt):
            if stmt.tuple_type:
                stmt.tuple_type = rw_t(stmt.tuple_type, stmt.filename, stmt.line)
            stmt.type_names = [rw_t(tn, stmt.filename, stmt.line) if tn else None for tn in stmt.type_names]
            stmt.expr = rw_expr(stmt.expr, local_vars)
            for nm in stmt.names:
                local_vars.add(nm)
            return stmt
        if isinstance(stmt, AssignStmt):
            stmt.target = rw_expr(stmt.target, local_vars)
            stmt.expr = rw_expr(stmt.expr, local_vars)
            return stmt
        if isinstance(stmt, ExprStmt):
            stmt.expr = rw_expr(stmt.expr, local_vars)
            return stmt
        if isinstance(stmt, ReturnStmt):
            if stmt.expr is not None:
                stmt.expr = rw_expr(stmt.expr, local_vars)
            return stmt
        if isinstance(stmt, IfStmt):
            stmt.cond = rw_expr(stmt.cond, local_vars)
            stmt.then_body = rw_block(stmt.then_body, local_vars)
            if stmt.else_body is not None:
                stmt.else_body = rw_block(stmt.else_body, local_vars)
            return stmt
        if isinstance(stmt, IfLetStmt):
            stmt.expr = rw_expr(stmt.expr, local_vars)
            stmt.pattern = rw_expr(stmt.pattern, local_vars)
            inner = set(local_vars)
            if isinstance(stmt.pattern, EnumVariantExpr):
                for a in stmt.pattern.args:
                    if isinstance(a, Ident):
                        inner.add(a.name)
            stmt.then_body = rw_block(stmt.then_body, inner)
            if stmt.else_body is not None:
                stmt.else_body = rw_block(stmt.else_body, local_vars)
            return stmt
        if isinstance(stmt, MatchStmt):
            stmt.expr = rw_expr(stmt.expr, local_vars)
            for arm in stmt.arms:
                if arm.pattern is not None:
                    arm.pattern = rw_expr(arm.pattern, local_vars)
                inner = set(local_vars)
                if isinstance(arm.pattern, EnumVariantExpr):
                    for a in arm.pattern.args:
                        if isinstance(a, Ident):
                            inner.add(a.name)
                arm.body = rw_block(arm.body, inner)
            return stmt
        if isinstance(stmt, ForRangeStmt):
            stmt.start = rw_expr(stmt.start, local_vars)
            stmt.end = rw_expr(stmt.end, local_vars)
            inner = set(local_vars)
            inner.add(stmt.var)
            stmt.body = rw_block(stmt.body, inner)
            return stmt
        if isinstance(stmt, ForInStmt):
            stmt.iterable = rw_expr(stmt.iterable, local_vars)
            inner = set(local_vars)
            inner.add(stmt.var)
            if stmt.index_var:
                inner.add(stmt.index_var)
            stmt.body = rw_block(stmt.body, inner)
            return stmt
        if isinstance(stmt, WhileStmt):
            stmt.cond = rw_expr(stmt.cond, local_vars)
            stmt.body = rw_block(stmt.body, local_vars)
            return stmt
        if isinstance(stmt, ArenaStmt):
            stmt.size_expr = rw_expr(stmt.size_expr, local_vars)
            inner = set(local_vars)
            inner.add(stmt.name)
            stmt.body = rw_block(stmt.body, inner)
            return stmt
        if isinstance(stmt, DeferStmt):
            stmt.body = rw_block(stmt.body, local_vars)
            return stmt
        return stmt

    for s in structs:
        s.fields = [(fn, rw_t(ft, s.filename, s.line)) for fn, ft in s.fields]
        for tp, blist in list(s.type_bounds.items()):
            s.type_bounds[tp] = [rw_t(b, s.filename, s.line) for b in blist]
    for e in enums:
        for v, ptypes in list(e.payloads.items()):
            e.payloads[v] = [rw_t(pt, e.filename, e.line) for pt in ptypes]
    for ta in type_aliases:
        ta.target_type = rw_t(ta.target_type, ta.filename, ta.line)
    for c in consts:
        c.type_name = rw_t(c.type_name, c.filename, c.line)
        c.expr = rw_expr(c.expr, set())
    for ex in externs:
        for p in ex.params:
            p.type_name = rw_t(p.type_name, ex.filename, ex.line)
        ex.ret_type = rw_t(ex.ret_type, ex.filename, ex.line)
    for tr in traits:
        for m in tr.methods:
            for p in m.params:
                p.type_name = rw_t(p.type_name, m.filename, m.line)
                if p.default_expr is not None:
                    p.default_expr = rw_expr(p.default_expr, set())
            m.ret_type = rw_t(m.ret_type, m.filename, m.line)
            if m.default_body is not None:
                m.default_body = rw_block(m.default_body, {p.name for p in m.params})
    for fn in funcs:
        for p in fn.params:
            p.type_name = rw_t(p.type_name, fn.filename, fn.line)
            if p.default_expr is not None:
                p.default_expr = rw_expr(p.default_expr, set())
        fn.ret_type = rw_t(fn.ret_type, fn.filename, fn.line)
        for tp, blist in list(fn.type_bounds.items()):
            fn.type_bounds[tp] = [rw_t(b, fn.filename, fn.line) for b in blist]
        fn.body = rw_block(fn.body, {p.name for p in fn.params})
    for imp in impls:
        imp.target_type = rw_t(imp.target_type, imp.filename, imp.line)
        if imp.trait_name:
            imp.trait_name = rw_t(imp.trait_name, imp.filename, imp.line)
        for tp, blist in list(imp.type_bounds.items()):
            imp.type_bounds[tp] = [rw_t(b, imp.filename, imp.line) for b in blist]
        for m in imp.methods:
            for p in m.params:
                p.type_name = rw_t(p.type_name, m.filename, m.line)
                if p.default_expr is not None:
                    p.default_expr = rw_expr(p.default_expr, set())
            m.ret_type = rw_t(m.ret_type, m.filename, m.line)
            m.body = rw_block(m.body, {p.name for p in m.params})


# =====================================================================
# CADL v10.2.0: Automatic C Header Interop (`import c "header.h"`)
# =====================================================================

_LAST_C_IMPORTS: Dict[str, List] = {
    "headers": [],       # list of (header_spec: str, is_system: bool)
    "include_dirs": [],  # list of abs directory paths for -I
    "link_libs": [],     # list of -l<lib> flags
    "c_sources": [],     # list of abs .c file paths to compile & link
    "header_files": [],  # list of abs .h file paths for build cache hashing
}


def _reset_c_imports() -> None:
    _LAST_C_IMPORTS["headers"] = []
    _LAST_C_IMPORTS["include_dirs"] = []
    _LAST_C_IMPORTS["link_libs"] = []
    _LAST_C_IMPORTS["c_sources"] = []
    _LAST_C_IMPORTS["header_files"] = []


def _c_add_unique(lst: list, item) -> None:
    if item not in lst:
        lst.append(item)


# Curated C99 standard header signatures so `import c "<math.h>"` etc. work identically
# across Windows MinGW-w64, Linux GCC, and macOS Clang without macro noise.
_C_STD_HEADERS: Dict[str, Dict[str, object]] = {
    "math.h": {
        "consts": [
            ("M_PI", "f64", 3.14159265358979323846),
            ("M_E", "f64", 2.71828182845904523536),
            ("M_SQRT2", "f64", 1.41421356237309504880),
        ],
        "funcs": [
            ("sin", [("x", "f64")], "f64"),
            ("cos", [("x", "f64")], "f64"),
            ("tan", [("x", "f64")], "f64"),
            ("asin", [("x", "f64")], "f64"),
            ("acos", [("x", "f64")], "f64"),
            ("atan", [("x", "f64")], "f64"),
            ("atan2", [("y", "f64"), ("x", "f64")], "f64"),
            ("sinh", [("x", "f64")], "f64"),
            ("cosh", [("x", "f64")], "f64"),
            ("tanh", [("x", "f64")], "f64"),
            ("sqrt", [("x", "f64")], "f64"),
            ("cbrt", [("x", "f64")], "f64"),
            ("pow", [("x", "f64"), ("y", "f64")], "f64"),
            ("exp", [("x", "f64")], "f64"),
            ("log", [("x", "f64")], "f64"),
            ("log10", [("x", "f64")], "f64"),
            ("log2", [("x", "f64")], "f64"),
            ("fabs", [("x", "f64")], "f64"),
            ("floor", [("x", "f64")], "f64"),
            ("ceil", [("x", "f64")], "f64"),
            ("round", [("x", "f64")], "f64"),
            ("trunc", [("x", "f64")], "f64"),
            ("fmod", [("x", "f64"), ("y", "f64")], "f64"),
            ("hypot", [("x", "f64"), ("y", "f64")], "f64"),
            ("fmin", [("x", "f64"), ("y", "f64")], "f64"),
            ("fmax", [("x", "f64"), ("y", "f64")], "f64"),
            ("sinf", [("x", "f32")], "f32"),
            ("cosf", [("x", "f32")], "f32"),
            ("sqrtf", [("x", "f32")], "f32"),
            ("powf", [("x", "f32"), ("y", "f32")], "f32"),
            ("fabsf", [("x", "f32")], "f32"),
            ("floorf", [("x", "f32")], "f32"),
            ("ceilf", [("x", "f32")], "f32"),
            ("hypotf", [("x", "f32"), ("y", "f32")], "f32"),
        ],
    },
    "string.h": {
        "consts": [],
        "funcs": [
            ("strlen", [("s", "str")], "i64"),
            ("strcmp", [("a", "str"), ("b", "str")], "i32"),
            ("strncmp", [("a", "str"), ("b", "str"), ("n", "i64")], "i32"),
            ("memcmp", [("a", "ptr"), ("b", "ptr"), ("n", "i64")], "i32"),
            ("memcpy", [("dst", "ptr"), ("src", "ptr"), ("n", "i64")], "ptr"),
            ("memset", [("dst", "ptr"), ("val", "i32"), ("n", "i64")], "ptr"),
        ],
    },
    "stdlib.h": {
        "consts": [],
        "funcs": [
            ("atoi", [("s", "str")], "i32"),
            ("atof", [("s", "str")], "f64"),
            ("abs", [("x", "i32")], "i32"),
            ("malloc", [("size", "i64")], "ptr"),
            ("calloc", [("count", "i64"), ("size", "i64")], "ptr"),
            ("realloc", [("p", "ptr"), ("size", "i64")], "ptr"),
            ("free", [("p", "ptr")], "void"),
        ],
    },
    "ctype.h": {
        "consts": [],
        "funcs": [
            ("isalpha", [("c", "i32")], "i32"),
            ("isdigit", [("c", "i32")], "i32"),
            ("isalnum", [("c", "i32")], "i32"),
            ("isspace", [("c", "i32")], "i32"),
            ("isupper", [("c", "i32")], "i32"),
            ("islower", [("c", "i32")], "i32"),
            ("toupper", [("c", "i32")], "i32"),
            ("tolower", [("c", "i32")], "i32"),
        ],
    },
    "stdio.h": {
        "consts": [],
        "funcs": [
            ("puts", [("s", "str")], "i32"),
            ("putchar", [("c", "i32")], "i32"),
            ("remove", [("path", "str")], "i32"),
            ("rename", [("old_path", "str"), ("new_path", "str")], "i32"),
        ],
    },
}


def _strip_c_comments(text: str) -> str:
    """Strip C /* ... */ and // ... comments while preserving string/char literals."""
    out: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c2 = text[i]
                out.append(c2)
                if c2 == "\\" and i + 1 < n:
                    out.append(text[i + 1])
                    i += 2
                    continue
                i += 1
                if c2 == quote:
                    break
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                if text[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _strip_c_balanced_attr(text: str, kw: str) -> str:
    """Remove __attribute__((...)) or __declspec(...) cleanly."""
    idx = 0
    res: List[str] = []
    while True:
        pos = text.find(kw, idx)
        if pos == -1:
            res.append(text[idx:])
            break
        res.append(text[idx:pos])
        j = pos + len(kw)
        while j < len(text) and text[j].isspace():
            j += 1
        if j < len(text) and text[j] == "(":
            depth = 0
            while j < len(text):
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                    if depth == 0:
                        j += 1
                        break
                j += 1
        idx = j
    return "".join(res)


def _map_c_type(
    raw_type: str,
    typedef_map: Dict[str, str],
    known_structs: Set[str],
    known_enums: Set[str],
) -> Optional[str]:
    """Map a C99 type specifier string to a CADL type name, or None if unsupported."""
    t = raw_type.strip()
    if not t:
        return None
    # Strip qualifiers & storage specifiers
    t = re.sub(r"\b(static|extern|inline|__inline__|__inline|register|volatile|restrict|__restrict__|__restrict|__cdecl|__stdcall|__fastcall)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        return None

    # Pointer types
    star_count = t.count("*")
    if star_count > 0:
        base = t.replace("*", " ")
        base_no_const = re.sub(r"\bconst\b", " ", base)
        base_no_const = re.sub(r"\s+", " ", base_no_const).strip()
        # `const char *` or `char *` (single indirection) -> CADL `str`
        if star_count == 1 and base_no_const == "char":
            return "str"
        return "ptr"

    # Non-pointer: remove const
    t = re.sub(r"\bconst\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()

    # Unwrap `struct Name` / `enum Name`
    if t.startswith("struct "):
        sname = t[7:].strip()
        if sname in known_structs:
            return sname
        return None
    if t.startswith("enum "):
        ename = t[5:].strip()
        if ename in known_enums:
            return ename
        return "i32"

    # Resolve typedef chains iteratively
    seen_td: Set[str] = set()
    while t in typedef_map and t not in seen_td:
        seen_td.add(t)
        t = typedef_map[t]
        if t in ("i32", "i64", "f32", "f64", "bool", "str", "ptr", "void"):
            return t
        if t in known_structs or t in known_enums:
            return t

    if t in known_structs or t in known_enums:
        return t

    # Primitive C99 types
    if t == "void":
        return "void"
    if t in ("bool", "_Bool"):
        return "bool"
    if t == "float":
        return "f32"
    if t in ("double", "long double"):
        return "f64"
    if t in (
        "int64_t", "uint64_t", "long long", "long long int",
        "signed long long", "signed long long int",
        "unsigned long long", "unsigned long long int",
        "size_t", "ssize_t", "ptrdiff_t", "intptr_t", "uintptr_t",
        "intmax_t", "uintmax_t",
    ):
        return "i64"
    if t in (
        "int", "signed", "signed int", "unsigned", "unsigned int",
        "int32_t", "uint32_t", "int16_t", "uint16_t", "int8_t", "uint8_t",
        "short", "short int", "signed short", "signed short int",
        "unsigned short", "unsigned short int",
        "char", "signed char", "unsigned char",
        "long", "long int", "signed long", "signed long int",
        "unsigned long", "unsigned long int",
    ):
        return "i32"
    return None


def _split_c_top_level(text: str, sep: str = ",") -> List[str]:
    """Split a C string on `sep` at paren/brace/bracket depth 0."""
    parts: List[str] = []
    cur: List[str] = []
    depth = 0
    for ch in text:
        if ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == sep and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_c_param_or_field(
    decl: str,
    typedef_map: Dict[str, str],
    known_structs: Set[str],
    known_enums: Set[str],
    default_name: str,
) -> Optional[Tuple[str, str]]:
    """Parse a single C parameter or field declarator into (name, cadl_type)."""
    d = decl.strip()
    if not d or d == "void" or d == "...":
        return None
    # Reject function pointers and array fields for now
    if "(" in d or "[" in d or ":" in d:
        return None
    # Split off trailing identifier name, keeping any `*` attached to type
    m = re.match(r"^(.*?[\s*])([A-Za-z_][A-Za-z0-9_]*)$", d)
    if m:
        raw_t = m.group(1).strip()
        name = m.group(2).strip()
        ct = _map_c_type(raw_t, typedef_map, known_structs, known_enums)
        if ct is not None:
            return (name, ct)
    # Unnamed parameter (e.g. `int`, `const char *`)
    ct_only = _map_c_type(d, typedef_map, known_structs, known_enums)
    if ct_only is not None:
        return (default_name, ct_only)
    return None


def _parse_c_header_text(
    raw_text: str,
    header_display: str,
    typedef_map: Dict[str, str],
    known_structs: Set[str],
    known_enums: Set[str],
    out_enums: List[EnumDecl],
    out_structs: List[StructDecl],
    out_externs: List[ExternFnDecl],
    out_consts: List[ConstDecl],
    out_aliases: List[TypeAliasDecl],
    seen_names: Dict[str, Set[str]],
) -> List[str]:
    """Parse C99 header source text, populating AST lists and returning local #include paths."""
    cleaned = _strip_c_comments(raw_text)
    # Join backslash-continued lines
    cleaned = re.sub(r"\\\r?\n", " ", cleaned)

    local_includes: List[str] = []
    non_pp_lines: List[str] = []

    for line_no, raw_line in enumerate(cleaned.splitlines(), 1):
        s = raw_line.strip()
        if s.startswith("#"):
            # Local #include "other.h"
            m_inc = re.match(r'^#\s*include\s*"([^"]+)"', s)
            if m_inc:
                local_includes.append(m_inc.group(1))
                continue
            # #define NAME VALUE (object-like macro only: no `(` immediately after NAME)
            m_def = re.match(r"^#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s+(.*))?$", s)
            if m_def:
                dname = m_def.group(1)
                dval = (m_def.group(2) or "").strip()
                # Skip function-like macros (where original line had `NAME(`)
                if re.match(rf"^#\s*define\s+{re.escape(dname)}\(", s):
                    continue
                if not dval or dname in seen_names["consts"]:
                    continue
                # Strip outer parens e.g. (-1), (9.81f)
                inner = dval
                while inner.startswith("(") and inner.endswith(")"):
                    depth = 0
                    balanced = True
                    for idx_c, ch_c in enumerate(inner):
                        if ch_c == "(":
                            depth += 1
                        elif ch_c == ")":
                            depth -= 1
                            if depth == 0 and idx_c < len(inner) - 1:
                                balanced = False
                                break
                    if balanced:
                        inner = inner[1:-1].strip()
                    else:
                        break
                # String literal
                m_str = re.match(r'^"((?:[^"\\]|\\.)*)"$', inner)
                if m_str:
                    out_consts.append(ConstDecl(dname, "str", StrLit(inner, header_display, line_no), header_display, line_no, is_pub=True))
                    seen_names["consts"].add(dname)
                    continue
                # Integer literal (decimal or hex)
                m_int = re.match(r"^([+-]?(?:0[xX][0-9a-fA-F]+|\d+))([uUlL]*)$", inner)
                if m_int:
                    num_str, suf = m_int.group(1), m_int.group(2).lower()
                    iv = int(num_str, 0)
                    ctype = "i64" if ("ll" in suf or iv > 2147483647 or iv < -2147483648) else "i32"
                    out_consts.append(ConstDecl(dname, ctype, IntLit(iv, header_display, line_no), header_display, line_no, is_pub=True))
                    seen_names["consts"].add(dname)
                    continue
                # Float literal
                m_flt = re.match(r"^([+-]?(?:\d+\.\d*|\.\d+|\d+[eE][+-]?\d+)(?:[eE][+-]?\d+)?)([fFlL]?)$", inner)
                if m_flt:
                    fv = float(m_flt.group(1))
                    suf = m_flt.group(2).lower()
                    ctype = "f32" if suf == "f" else "f64"
                    out_consts.append(ConstDecl(dname, ctype, FloatLit(fv, header_display, line_no), header_display, line_no, is_pub=True))
                    seen_names["consts"].add(dname)
                    continue
            continue
        non_pp_lines.append(raw_line)

    body = "\n".join(non_pp_lines)
    # Strip extern "C" { ... } wrappers
    body = re.sub(r'extern\s+"C"\s*\{', "", body)
    # Strip GCC/MSVC attributes
    body = _strip_c_balanced_attr(body, "__attribute__")
    body = _strip_c_balanced_attr(body, "__declspec")

    # Walk top-level C declarations statement-by-statement
    i = 0
    n = len(body)
    line_num = 1
    while i < n:
        # Skip whitespace and stray semicolons/closing braces (from extern "C" })
        while i < n and body[i] in " \t\r\n;}":
            if body[i] == "\n":
                line_num += 1
            i += 1
        if i >= n:
            break

        decl_line = line_num
        start = i
        brace_depth = 0
        saw_brace = False
        while i < n:
            ch = body[i]
            if ch == "\n":
                line_num += 1
            elif ch == "{":
                brace_depth += 1
                saw_brace = True
            elif ch == "}":
                brace_depth -= 1
                if brace_depth <= 0:
                    brace_depth = 0
                    i += 1
                    # For `typedef struct { ... } Name;` or `struct Foo { ... };`, consume up to `;`
                    # For `static inline int fn(...) { ... }`, stop right after `}`
                    head_so_far = body[start:i].lstrip()
                    if re.match(r"^(?:typedef\s+)?(?:struct|enum|union)\b", head_so_far):
                        while i < n and body[i] != ";":
                            if body[i] == "\n":
                                line_num += 1
                            i += 1
                        if i < n and body[i] == ";":
                            i += 1
                    break
            elif ch == ";" and brace_depth == 0:
                i += 1
                break
            i += 1

        stmt = body[start:i].strip()
        if not stmt:
            continue

        # 1. Enum declaration: `typedef enum [Tag] { ... } Name;` or `enum [Tag] { ... };`
        m_enum = re.match(
            r"^(typedef\s+)?enum(?:\s+([A-Za-z_][A-Za-z0-9_]*))?\s*\{(.*)\}\s*([A-Za-z_][A-Za-z0-9_]*)?\s*;$",
            stmt, re.S,
        )
        if m_enum:
            is_td = bool(m_enum.group(1))
            tag_name = m_enum.group(2)
            inner_e = m_enum.group(3)
            td_name = m_enum.group(4)
            ename = td_name or tag_name
            variants: List[str] = []
            anon_vals: List[Tuple[str, int]] = []
            cur_val = 0
            for item in _split_c_top_level(inner_e, ","):
                item = item.strip()
                if not item:
                    continue
                if "=" in item:
                    vname, vexpr = item.split("=", 1)
                    vname = vname.strip()
                    vexpr = vexpr.strip()
                    try:
                        cur_val = int(vexpr, 0)
                    except ValueError:
                        pass
                else:
                    vname = item
                if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", vname):
                    variants.append(vname)
                    anon_vals.append((vname, cur_val))
                    cur_val += 1
            if ename:
                if ename not in seen_names["enums"]:
                    out_enums.append(EnumDecl(
                        ename, variants, header_display, decl_line,
                        is_pub=True, is_c_import=True, c_is_typedef=is_td,
                    ))
                    seen_names["enums"].add(ename)
                    known_enums.add(ename)
                if tag_name and td_name and tag_name != td_name:
                    typedef_map[tag_name] = td_name
            else:
                # Anonymous enum -> expose enumerators as i32 constants
                for vname, iv in anon_vals:
                    if vname not in seen_names["consts"]:
                        out_consts.append(ConstDecl(
                            vname, "i32", IntLit(iv, header_display, decl_line),
                            header_display, decl_line, is_pub=True,
                        ))
                        seen_names["consts"].add(vname)
            continue

        # 2. Struct declaration: `typedef struct [Tag] { ... } Name;` or `struct Name { ... };`
        m_struct = re.match(
            r"^(typedef\s+)?struct(?:\s+([A-Za-z_][A-Za-z0-9_]*))?\s*\{(.*)\}\s*([A-Za-z_][A-Za-z0-9_]*)?\s*;$",
            stmt, re.S,
        )
        if m_struct:
            is_td = bool(m_struct.group(1))
            tag_name = m_struct.group(2)
            inner_s = m_struct.group(3)
            td_name = m_struct.group(4)
            sname = td_name or tag_name
            if sname and sname not in seen_names["structs"]:
                known_structs.add(sname)
                fields: List[Tuple[str, str]] = []
                for fstmt in inner_s.split(";"):
                    fstmt = fstmt.strip()
                    if not fstmt:
                        continue
                    # Handle multi-declarator fields: `float x, y;` or `int *a, *b;`
                    parts = _split_c_top_level(fstmt, ",")
                    if len(parts) == 1:
                        pf = _parse_c_param_or_field(parts[0], typedef_map, known_structs, known_enums, "")
                        if pf and pf[0]:
                            fields.append(pf)
                    else:
                        first_m = re.match(r"^(.*?[\s*])([A-Za-z_][A-Za-z0-9_]*)$", parts[0].strip())
                        if first_m:
                            base_t = first_m.group(1).strip()
                            base_no_star = base_t.rstrip("*").strip()
                            pf0 = _parse_c_param_or_field(parts[0], typedef_map, known_structs, known_enums, "")
                            if pf0 and pf0[0]:
                                fields.append(pf0)
                            for extra_p in parts[1:]:
                                extra_p = extra_p.strip()
                                combined = f"{base_no_star} {extra_p}"
                                pfe = _parse_c_param_or_field(combined, typedef_map, known_structs, known_enums, "")
                                if pfe and pfe[0]:
                                    fields.append(pfe)
                out_structs.append(StructDecl(
                    sname, fields, header_display, decl_line,
                    is_pub=True, is_c_import=True, c_is_typedef=is_td,
                ))
                seen_names["structs"].add(sname)
                if tag_name and td_name and tag_name != td_name:
                    typedef_map[tag_name] = td_name
            continue

        # 3. Simple typedef: `typedef <existing_type> <AliasName>;`
        if stmt.startswith("typedef ") and stmt.endswith(";") and "{" not in stmt:
            inner_td = stmt[len("typedef "):-1].strip()
            # Skip function pointer typedefs
            if "(" not in inner_td and "[" not in inner_td:
                m_td = re.match(r"^(.*?[\s*])([A-Za-z_][A-Za-z0-9_]*)$", inner_td)
                if m_td:
                    raw_base = m_td.group(1).strip()
                    alias_name = m_td.group(2).strip()
                    mapped = _map_c_type(raw_base, typedef_map, known_structs, known_enums)
                    # Handle opaque struct forward typedef: `typedef struct Foo Foo;`
                    if mapped is None and raw_base.startswith("struct "):
                        mapped = "ptr"
                    if mapped is not None and mapped != alias_name:
                        typedef_map[alias_name] = mapped
                        if alias_name not in seen_names["aliases"] and alias_name not in known_structs and alias_name not in known_enums:
                            out_aliases.append(TypeAliasDecl(alias_name, mapped, header_display, decl_line, is_pub=True))
                            seen_names["aliases"].add(alias_name)
            continue

        # 4. Function prototype or `static inline` function definition
        # Strip `{ ... }` body if present
        sig_text = stmt
        if "{" in sig_text:
            sig_text = sig_text[:sig_text.find("{")].strip()
        else:
            sig_text = sig_text.rstrip(";").strip()
        m_fn = re.match(r"^(.*?[\s*])([A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)$", sig_text, re.S)
        if m_fn:
            raw_ret = m_fn.group(1).strip()
            fn_name = m_fn.group(2).strip()
            raw_params = m_fn.group(3).strip()
            if fn_name in ("if", "while", "for", "switch", "return", "sizeof"):
                continue
            if fn_name in seen_names["externs"]:
                continue
            cadl_ret = _map_c_type(raw_ret, typedef_map, known_structs, known_enums)
            if cadl_ret is None:
                continue
            params_list: List[Param] = []
            ok = True
            if raw_params and raw_params != "void":
                for pidx, pdecl in enumerate(_split_c_top_level(raw_params, ",")):
                    if pdecl.strip() == "...":
                        ok = False
                        break
                    pp = _parse_c_param_or_field(pdecl, typedef_map, known_structs, known_enums, f"arg{pidx}")
                    if pp is None:
                        ok = False
                        break
                    params_list.append(Param(pp[0], pp[1]))
            if ok:
                out_externs.append(ExternFnDecl(
                    fn_name, params_list, cadl_ret, "C", header_display, decl_line, is_c_import=True,
                ))
                seen_names["externs"].add(fn_name)

    return local_includes


def _load_c_import(
    imp: ImportDecl,
    base_dir: str,
    visited_c_headers: Set[str],
    shared_typedefs: Dict[str, str],
    shared_structs: Set[str],
    shared_enums: Set[str],
    seen_names: Dict[str, Set[str]],
) -> Tuple[List[EnumDecl], List[StructDecl], List[ExternFnDecl], List[ConstDecl], List[TypeAliasDecl]]:
    """Resolve and parse a C header (and any recursively included local headers)."""
    out_enums: List[EnumDecl] = []
    out_structs: List[StructDecl] = []
    out_externs: List[ExternFnDecl] = []
    out_consts: List[ConstDecl] = []
    out_aliases: List[TypeAliasDecl] = []

    # Register explicit `link "lib"` flags
    for lib in imp.c_links:
        flag = lib if lib.startswith("-") else f"-l{lib}"
        _c_add_unique(_LAST_C_IMPORTS["link_libs"], flag)

    # Register explicit `with "file.c"` sources
    for csrc in imp.c_sources:
        abs_c = os.path.abspath(os.path.join(base_dir, csrc))
        if not os.path.isfile(abs_c):
            raise CadlError(
                f"Cannot find C source file '{csrc}' specified in 'with' clause",
                imp.filename, imp.line,
                f"Expected file at: {abs_c}",
            )
        _c_add_unique(_LAST_C_IMPORTS["c_sources"], abs_c)

    if imp.is_c_system:
        _c_add_unique(_LAST_C_IMPORTS["headers"], (imp.target, True))
        if imp.target in _C_STD_HEADERS:
            spec = _C_STD_HEADERS[imp.target]
            for cname, ctype, cval in spec["consts"]:  # type: ignore[index]
                if cname not in seen_names["consts"]:
                    lit = FloatLit(cval, f"<{imp.target}>", imp.line) if ctype in ("f32", "f64") else IntLit(cval, f"<{imp.target}>", imp.line)
                    out_consts.append(ConstDecl(cname, ctype, lit, f"<{imp.target}>", imp.line, is_pub=True))
                    seen_names["consts"].add(cname)
            for fname, fparams, fret in spec["funcs"]:  # type: ignore[index]
                if fname not in seen_names["externs"]:
                    out_externs.append(ExternFnDecl(
                        fname, [Param(pn, pt) for pn, pt in fparams], fret, "C", f"<{imp.target}>", imp.line, is_c_import=True,
                    ))
                    seen_names["externs"].add(fname)
            return out_enums, out_structs, out_externs, out_consts, out_aliases

        # Non-builtin system header: try preprocessing with gcc/clang -E -P
        cc = shutil.which("gcc") or shutil.which("clang")
        if cc:
            res = subprocess.run(
                [cc, "-E", "-P", "-x", "c", "-"],
                input=f"#include <{imp.target}>\n",
                capture_output=True, text=True,
            )
            if res.returncode == 0 and res.stdout.strip():
                _parse_c_header_text(
                    res.stdout, f"<{imp.target}>",
                    shared_typedefs, shared_structs, shared_enums,
                    out_enums, out_structs, out_externs, out_consts, out_aliases, seen_names,
                )
                return out_enums, out_structs, out_externs, out_consts, out_aliases
        raise CadlError(
            f"Cannot resolve system C header '<{imp.target}>'",
            imp.filename, imp.line,
            "Ensure the C library development headers are installed and visible to gcc/clang.",
        )

    # Local header resolution
    def _parse_local(h_path: str, req_file: str, req_line: int, is_root: bool) -> None:
        abs_h = os.path.abspath(h_path)
        if not os.path.isfile(abs_h):
            # Fallback: try relative to cadl.toml root if present
            mf = _find_manifest(base_dir)
            if mf:
                alt = os.path.abspath(os.path.join(os.path.dirname(mf), imp.target))
                if os.path.isfile(alt):
                    abs_h = alt
        if not os.path.isfile(abs_h):
            raise CadlError(
                f"Cannot find C header '{h_path}'",
                req_file, req_line,
                "Check the relative path to the '.h' file (or use '<header.h>' for system C headers).",
            )
        h_dir = os.path.dirname(abs_h)
        _c_add_unique(_LAST_C_IMPORTS["include_dirs"], h_dir)
        _c_add_unique(_LAST_C_IMPORTS["header_files"], abs_h)
        if is_root:
            _c_add_unique(_LAST_C_IMPORTS["headers"], (abs_h, False))

        if abs_h in visited_c_headers:
            return
        visited_c_headers.add(abs_h)

        # Auto-discover companion `<stem>.c` next to `<stem>.h`
        stem, _ = os.path.splitext(abs_h)
        companion_c = stem + ".c"
        if os.path.isfile(companion_c):
            _c_add_unique(_LAST_C_IMPORTS["c_sources"], companion_c)

        with open(abs_h, "r", encoding="utf-8", errors="replace") as hf:
            h_src = hf.read()

        # First scan & recursively parse local `#include "..."` dependencies
        pre_clean = _strip_c_comments(h_src)
        for inc_m in re.finditer(r'^\s*#\s*include\s*"([^"]+)"', pre_clean, re.M):
            sub_rel = inc_m.group(1)
            sub_abs = os.path.abspath(os.path.join(h_dir, sub_rel))
            if os.path.isfile(sub_abs):
                _parse_local(sub_abs, abs_h, 1, is_root=False)

        _parse_c_header_text(
            h_src, _safe_relpath(abs_h),
            shared_typedefs, shared_structs, shared_enums,
            out_enums, out_structs, out_externs, out_consts, out_aliases, seen_names,
        )

    _parse_local(os.path.join(base_dir, imp.target), imp.filename, imp.line, is_root=True)
    return out_enums, out_structs, out_externs, out_consts, out_aliases


def load_program(entry_path: str, source_overrides: Optional[Dict[str, str]] = None):
    global _LAST_LOADED_CONSTS
    _LAST_LOADED_CONSTS = []
    source_map: Dict[str, List[str]] = {}
    _reset_c_imports()
    visited_c_headers: Set[str] = set()
    c_shared_typedefs: Dict[str, str] = {}
    c_shared_structs: Set[str] = set()
    c_shared_enums: Set[str] = set()
    c_seen_names: Dict[str, Set[str]] = {"enums": set(), "structs": set(), "externs": set(), "consts": set(), "aliases": set()}
    c_mod_cache: Dict[str, _ModuleInfo] = {}

    visited: Set[str] = set()
    all_enums: List[EnumDecl] = []
    all_structs: List[StructDecl] = []
    all_externs: List[ExternFnDecl] = []
    all_funcs: List[FnDecl] = []
    all_traits: List[TraitDecl] = []
    all_impls: List[ImplDecl] = []
    all_consts: List[ConstDecl] = []
    all_aliases: List[TypeAliasDecl] = []

    entry_dir = os.path.dirname(os.path.abspath(entry_path))
    project_root = _find_project_root(entry_dir) or entry_dir
    deps_cfg: Dict[str, object] = {}
    manifest_path = os.path.join(project_root, "cadl.toml")
    if os.path.isfile(manifest_path):
        try:
            deps_cfg = _parse_cadl_toml(manifest_path).get("dependencies", {}) or {}
        except Exception:
            deps_cfg = {}

    pkg_exports: Dict[str, Set[str]] = {}
    pkg_fn_exports: Dict[str, Dict[str, str]] = {}
    pkg_file_cache: Dict[str, str] = {}
    mod_registry: Dict[str, _ModuleInfo] = {}
    used_mod_ids: Set[str] = set()

    def _alloc_mod_id(file_path: str) -> str:
        stem = os.path.splitext(os.path.basename(file_path))[0]
        base = re.sub(r"[^A-Za-z0-9_]", "_", stem)
        if not base or base[0].isdigit():
            base = "m_" + base
        cand = base
        idx = 2
        while cand in used_mod_ids:
            cand = f"{base}_{idx}"
            idx += 1
        used_mod_ids.add(cand)
        return cand

    def _resolve_mod_file(target: str, base_dir: str, req_from: Tuple[str, int]) -> str:
        cand_rel = target if target.endswith(".cadl") else target + ".cadl"
        for root_d in (base_dir, project_root, os.path.join(project_root, "src")):
            p = os.path.join(root_d, cand_rel)
            if os.path.isfile(p):
                return os.path.abspath(p)
        return resolve_package(target, base_dir, req_from)

    def resolve_package(pkg: str, base_dir: str, req_from: Tuple[str, int]) -> str:
        if pkg in pkg_file_cache:
            return pkg_file_cache[pkg]
        candidates: List[str] = []
        if pkg in deps_cfg:
            spec = deps_cfg[pkg]
            if isinstance(spec, dict) and "path" in spec:
                p = os.path.join(project_root, str(spec["path"]))
                ent = _resolve_pkg_entry_from_dir(p, pkg)
                if ent:
                    pkg_file_cache[pkg] = ent
                    return ent
            pkg_dir = os.path.join(project_root, ".cadl", "packages", pkg)
            ent = _resolve_pkg_entry_from_dir(pkg_dir, pkg)
            if ent:
                pkg_file_cache[pkg] = ent
                return ent
        # Check installed packages folder even without cadl.toml entry
        for root_cand in (project_root, base_dir):
            pkg_dir = os.path.join(root_cand, ".cadl", "packages", pkg)
            ent = _resolve_pkg_entry_from_dir(pkg_dir, pkg)
            if ent:
                pkg_file_cache[pkg] = ent
                return ent
            # Check local module file or folder
            for rel in (f"{pkg}.cadl", os.path.join(pkg, "src", "lib.cadl"), os.path.join(pkg, "lib.cadl")):
                c = os.path.join(root_cand, rel)
                if os.path.isfile(c):
                    pkg_file_cache[pkg] = c
                    return c
        raise CadlError(
            f"Cannot find package or module '{pkg}'",
            req_from[0], req_from[1],
            f"Install it with 'cadlc add {pkg}' (or 'cadlc add {pkg} --path <dir>'), or place '{pkg}.cadl' in your project.",
        )

    def visit(
        file_path: str,
        req_from: Optional[Tuple[str, int]] = None,
        as_pkg: Optional[str] = None,
        as_module: bool = False,
    ) -> Optional[_ModuleInfo]:
        abs_path = os.path.abspath(file_path)
        if abs_path in visited:
            return mod_registry.get(abs_path)
        override_src = source_overrides.get(abs_path) if source_overrides else None
        if override_src is None and not os.path.isfile(abs_path):
            if req_from:
                raise CadlError(
                    f"Cannot find imported module '{file_path}'",
                    req_from[0], req_from[1],
                    "Make sure the .cadl file is in the same folder (or pass a relative path).",
                )
            raise CadlError(f"File not found: '{file_path}'")

        visited.add(abs_path)
        display_name = _safe_relpath(abs_path)
        if override_src is not None:
            src = override_src
        else:
            with open(abs_path, "r", encoding="utf-8") as f:
                src = f.read()
        source_map[display_name] = src.splitlines()

        tokens = lex(src, display_name)
        parser_inst = Parser(tokens, display_name)
        imports, enums, structs, externs, funcs, traits, impls = parser_inst.parse_file()
        consts = parser_inst.consts
        type_aliases = parser_inst.type_aliases

        local_aliases: Dict[str, str] = {}
        ns_bindings: Dict[str, _ModuleInfo] = {}
        mod_val_aliases: Dict[str, str] = {}
        mod_type_aliases: Dict[str, str] = {}
        cur_mod_info: Optional[_ModuleInfo] = None

        if as_module:
            mod_id = _alloc_mod_id(abs_path)
            mod_items: Dict[str, Tuple[str, str, bool]] = {}
            for fn in funcs:
                orig = fn.name
                mangled = f"{mod_id}__{orig}"
                mod_items[orig] = ("fn", mangled, fn.is_pub)
                mod_val_aliases[orig] = mangled
                fn.name = mangled
            for c in consts:
                orig = c.name
                mangled = f"{mod_id}__{orig}"
                mod_items[orig] = ("const", mangled, c.is_pub)
                mod_val_aliases[orig] = mangled
                c.name = mangled
            for s in structs:
                orig = s.name
                mangled = f"{mod_id}__{orig}"
                mod_items[orig] = ("struct", mangled, s.is_pub)
                mod_type_aliases[orig] = mangled
                s.name = mangled
            for e in enums:
                orig = e.name
                mangled = f"{mod_id}__{orig}"
                mod_items[orig] = ("enum", mangled, e.is_pub)
                mod_type_aliases[orig] = mangled
                e.name = mangled
            for ta in type_aliases:
                orig = ta.name
                mangled = f"{mod_id}__{orig}"
                mod_items[orig] = ("type", mangled, ta.is_pub)
                mod_type_aliases[orig] = mangled
                ta.name = mangled
            for tr in traits:
                orig = tr.name
                mangled = f"{mod_id}__{orig}"
                mod_items[orig] = ("trait", mangled, tr.is_pub)
                mod_type_aliases[orig] = mangled
                tr.name = mangled
            cur_mod_info = _ModuleInfo(mod_id, abs_path, mod_items)
            mod_registry[abs_path] = cur_mod_info
        elif as_pkg:
            pkg_exports.setdefault(as_pkg, set())
            pkg_fn_exports.setdefault(as_pkg, {})
            for fn in funcs:
                orig_fn = fn.name
                mangled_fn = f"{as_pkg}__{orig_fn}"
                pkg_exports[as_pkg].add(orig_fn)
                pkg_fn_exports[as_pkg][orig_fn] = mangled_fn
                local_aliases[orig_fn] = mangled_fn
                fn.name = mangled_fn
            for s in structs:
                pkg_exports[as_pkg].add(s.name)
            for e in enums:
                pkg_exports[as_pkg].add(e.name)
            for t in traits:
                pkg_exports[as_pkg].add(t.name)

        base_dir = os.path.dirname(abs_path)
        for imp in imports:
            if isinstance(imp, UseDecl):
                pkg_entry = resolve_package(imp.pkg, base_dir, (imp.filename, imp.line))
                visit(pkg_entry, (imp.filename, imp.line), as_pkg=imp.pkg)
                avail = pkg_exports.get(imp.pkg, set())
                fn_map = pkg_fn_exports.get(imp.pkg, {})
                if imp.is_glob:
                    for orig_fn, mangled_fn in fn_map.items():
                        local_aliases[orig_fn] = mangled_fn
                for orig, alias in imp.items:
                    if orig not in avail:
                        avail_str = ", ".join(sorted(avail)) or "(none)"
                        raise CadlError(
                            f"Package '{imp.pkg}' has no exported item '{orig}'",
                            imp.filename, imp.line,
                            f"Available exports in '{imp.pkg}': {avail_str}",
                        )
                    if orig in fn_map:
                        local_aliases[alias or orig] = fn_map[orig]
            elif isinstance(imp, FromImportDecl):
                mod_file = _resolve_mod_file(imp.target, base_dir, (imp.filename, imp.line))
                minfo = visit(mod_file, (imp.filename, imp.line), as_module=True)
                assert minfo is not None
                for orig, alias in imp.items:
                    if orig not in minfo.items:
                        pub_names = sorted(k for k, (_, _, ip) in minfo.items.items() if ip)
                        hint = f"Public exports in '{imp.target}': {', '.join(pub_names) or '(none)'}"
                        raise CadlError(f"Module '{imp.target}' has no item '{orig}'", imp.filename, imp.line, hint)
                    kind, mangled, is_pub = minfo.items[orig]
                    if not is_pub:
                        raise CadlError(
                            f"'{orig}' in module '{imp.target}' is private; mark it 'pub' to import it",
                            imp.filename, imp.line,
                        )
                    bind_name = alias or orig
                    if kind in ("fn", "const"):
                        mod_val_aliases[bind_name] = mangled
                    else:
                        mod_type_aliases[bind_name] = mangled
            elif isinstance(imp, ImportDecl) and imp.is_c_import:
                c_key = ("sys:" if imp.is_c_system else "loc:") + (imp.target if imp.is_c_system else os.path.abspath(os.path.join(base_dir, imp.target)))
                c_enums, c_structs, c_externs, c_consts, c_aliases = _load_c_import(
                    imp, base_dir, visited_c_headers,
                    c_shared_typedefs, c_shared_structs, c_shared_enums, c_seen_names,
                )
                all_enums.extend(c_enums)
                all_structs.extend(c_structs)
                all_externs.extend(c_externs)
                all_consts.extend(c_consts)
                all_aliases.extend(c_aliases)
                if imp.namespaced and imp.alias:
                    c_items: Dict[str, Tuple[str, str, bool]] = {}
                    for ex in c_externs:
                        c_items[ex.name] = ("fn", ex.name, True)
                    for cc_item in c_consts:
                        c_items[cc_item.name] = ("const", cc_item.name, True)
                    for cs in c_structs:
                        c_items[cs.name] = ("struct", cs.name, True)
                    for ce in c_enums:
                        c_items[ce.name] = ("enum", ce.name, True)
                    for ca in c_aliases:
                        c_items[ca.name] = ("type", ca.name, True)
                    if c_key in c_mod_cache:
                        c_mod_cache[c_key].items.update(c_items)
                        c_minfo = c_mod_cache[c_key]
                    else:
                        c_minfo = _ModuleInfo(f"c_{imp.alias}", c_key, c_items)
                        c_mod_cache[c_key] = c_minfo
                    ns_bindings[imp.alias] = c_minfo
            elif isinstance(imp, ImportDecl) and imp.namespaced:
                mod_file = _resolve_mod_file(imp.target, base_dir, (imp.filename, imp.line))
                minfo = visit(mod_file, (imp.filename, imp.line), as_module=True)
                assert minfo is not None
                ns_bindings[imp.alias or imp.target] = minfo
            else:
                target = imp.target if imp.target.endswith(".cadl") else imp.target + ".cadl"
                visit(os.path.join(base_dir, target), (imp.filename, imp.line))

        if ns_bindings or mod_val_aliases or mod_type_aliases:
            _rewrite_module_ast(
                enums, structs, externs, funcs, traits, impls, consts, type_aliases,
                ns_bindings, mod_val_aliases, mod_type_aliases,
            )

        if pkg_fn_exports or local_aliases:
            _rewrite_use_refs_in_ast(funcs, pkg_fn_exports, local_aliases)
            _rewrite_use_refs_in_ast(impls, pkg_fn_exports, local_aliases)

        all_enums.extend(enums)
        all_structs.extend(structs)
        all_externs.extend(externs)
        all_funcs.extend(funcs)
        all_traits.extend(traits)
        all_impls.extend(impls)
        all_consts.extend(consts)
        all_aliases.extend(type_aliases)
        return cur_mod_info

    visit(entry_path)
    _resolve_type_aliases(all_aliases, all_enums, all_structs, all_externs, all_funcs, all_traits, all_impls, all_consts)
    _LAST_LOADED_CONSTS = all_consts
    all_enums, all_structs, all_externs, all_funcs, all_traits, all_impls = monomorphize_program(
        all_enums, all_structs, all_externs, all_funcs, all_traits, all_impls
    )
    return all_enums, all_structs, all_externs, all_funcs, all_traits, all_impls, source_map


# =====================================================================
# Type Checker
# =====================================================================

PRIMITIVE_TYPES = {"i32", "i64", "f32", "f64", "bool", "str", "ptr", "void"}
NUMERIC_TYPES = {"i32", "i64", "f32", "f64"}

BUILTIN_SIGS: Dict[str, Tuple[Optional[List[str]], str]] = {
    "print":          (None, "void"),
    "println":        (None, "void"),
    "assert": (["bool", "str"], "void"),
    "panic": (["str"], "void"),
    "print_stack_trace": ([], "void"),
    "clock_ms":       ([], "f64"),
    "cpu_cores":      ([], "i32"),
    "to_f32":         (["num"], "f32"),
    "to_i32":         (["num"], "i32"),
    "rand_f32":       ([], "f32"),
    "win_open":       (["str", "i32", "i32"], "void"),
    "win_running":    ([], "bool"),
    "win_clear":      (["i32"], "void"),
    "win_fade":       ([], "void"),
    "win_plot":       (["i32", "i32", "i32"], "void"),
    "win_plot_add":   (["i32", "i32", "i32", "i32", "i32"], "void"),
    "win_rect":       (["i32", "i32", "i32", "i32", "i32"], "void"),
    "win_circle":     (["i32", "i32", "i32", "i32"], "void"),
    "win_present":    ([], "void"),
    "mouse_x":        ([], "f32"),
    "mouse_y":        ([], "f32"),
    "mouse_left":     ([], "bool"),
    "mouse_right":    ([], "bool"),
    "key_down":       (["i32"], "bool"),
    "key_w":          ([], "bool"),
    "key_a":          ([], "bool"),
    "key_s":          ([], "bool"),
    "key_d":          ([], "bool"),
    "key_up":         ([], "bool"),
    "key_down_arrow": ([], "bool"),
    "key_left":       ([], "bool"),
    "key_right":      ([], "bool"),
    "key_space":      ([], "bool"),
    "key_shift":      ([], "bool"),
    "sfx_beep":       (["f32", "f32", "i32", "i32"], "void"),
    "sfx_play":       (["f32", "f32", "i32", "i32", "f32"], "void"),
    "sprite_load":    (["str"], "i32"),
    "sprite_w":       (["i32"], "i32"),
    "sprite_h":       (["i32"], "i32"),
    "win_sprite":     (["i32", "i32", "i32", "i32"], "void"),
    "win_sprite_rot": (["i32", "i32", "i32", "i32", "f32"], "void"),
    "win_text":       (["str", "i32", "i32", "i32", "i32"], "void"),
    "win_int":        (["i32", "i32", "i32", "i32", "i32"], "void"),
    "win_text_int":   (["str", "i32", "i32", "i32", "i32", "i32"], "void"),
    "sqrt":           (["f32"], "f32"),
    "sin":            (["f32"], "f32"),
    "cos":            (["f32"], "f32"),
    "atan2":          (["f32", "f32"], "f32"),
    "abs_f32":        (["f32"], "f32"),
    "min_f32":        (["f32", "f32"], "f32"),
    "max_f32":        (["f32", "f32"], "f32"),
    "clamp":          (["f32", "f32", "f32"], "f32"),
    "lerp":           (["f32", "f32", "f32"], "f32"),
    "dist":           (["f32", "f32", "f32", "f32"], "f32"),
    "dist_sq":        (["f32", "f32", "f32", "f32"], "f32"),
    "vec_len":        (["f32", "f32"], "f32"),
    "vec_dot":        (["f32", "f32", "f32", "f32"], "f32"),
    "angle_to":       (["f32", "f32", "f32", "f32"], "f32"),
    "circle_overlap": (["f32", "f32", "f32", "f32", "f32", "f32"], "bool"),
    "rect_overlap":   (["f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32"], "bool"),
    "point_in_rect":  (["f32", "f32", "f32", "f32", "f32", "f32"], "bool"),
    "point_in_circle":(["f32", "f32", "f32", "f32", "f32"], "bool"),
    "str_len":        (["str"], "i32"),
    "str_eq":         (["str", "str"], "bool"),
    "str_contains":   (["str", "str"], "bool"),
    "str_concat":     (["str", "str"], "str"),
    "str_slice":      (["str", "i32", "i32"], "str"),
    "str_from_i32":   (["i32"], "str"),
    "str_from_f32":   (["f32"], "str"),
    "str_to_i32":     (["str"], "i32"),
    "str_split":      (["str", "str"], "vec<str>"),
    "file_read":      (["str"], "str"),
    "file_write":     (["str", "str"], "bool"),
    "file_append":    (["str", "str"], "bool"),
    "file_exists":    (["str"], "bool"),
    "arg_count":      ([], "i32"),
    "arg_get":        (["i32"], "str"),
    "str_to_f32":     (["str"], "f32"),
    "str_trim":       (["str"], "str"),
    "file_delete":    (["str"], "bool"),
    "env_get":        (["str"], "str"),
    "time_ms":        ([], "i64"),
    "sleep_ms":       (["i32"], "void"),
    "json_get_str":   (["str", "str"], "str"),
    "json_get_i32":   (["str", "str"], "i32"),
    "json_get_f32":   (["str", "str"], "f32"),
    "json_get_bool":  (["str", "str"], "bool"),
    "json_has":       (["str", "str"], "bool"),
    "json_array_len": (["str"], "i32"),
    "json_array_get": (["str", "i32"], "str"),
    "json_escape":    (["str"], "str"),
    "tcp_listen":     (["i32"], "i32"),
    "tcp_accept":     (["i32"], "i32"),
    "tcp_connect":    (["str", "i32"], "i32"),
    "tcp_send":       (["i32", "str"], "i32"),
    "tcp_recv":       (["i32", "i32"], "str"),
    "tcp_close":      (["i32"], "void"),
    "http_reply":     (["i32", "i32", "str", "str"], "i32"),
    "http_req_method":(["str"], "str"),
    "http_req_path":  (["str"], "str"),
    "http_req_body":  (["str"], "str"),
    "http_get":       (["str", "i32", "str"], "str"),
    "http_post":      (["str", "i32", "str", "str"], "str"),
    "thread_join":    (["i32"], "void"),
    "task_workers":   ([], "i32"),
    "task_pending":   ([], "i32"),
    "join_all":       ([], "void"),
    "task_wait":      (["i32"], "void"),
    "_cadl_sha256_hex":       (["str"], "str"),
    "_cadl_hmac_sha256_hex":  (["str", "str"], "str"),
    "_cadl_ct_eq":            (["str", "str"], "bool"),
    "_cadl_rand_hex":         (["i32"], "str"),
    "_cadl_unix_secs":        ([], "i64"),
    "_cadl_unix_ms":          ([], "i64"),
    "_cadl_iso_utc_now":      ([], "str"),
    "_cadl_unix_to_iso":      (["i64"], "str"),
    "_cadl_sleep_ms":         (["i32"], "void"),
    "_cadl_csv_count_cols":   (["str"], "i32"),
    "_cadl_csv_get":          (["str", "i32"], "str"),
    "_cadl_csv_escape":       (["str"], "str"),
    "_cadl_csv_count_rows":   (["str"], "i32"),
    "_cadl_csv_row":          (["str", "i32"], "str"),
    "_cadl_regex_match":      (["str", "str"], "bool"),
    "_cadl_regex_full_match": (["str", "str"], "bool"),
    "_cadl_regex_find_pos":   (["str", "str"], "i32"),
    "_cadl_regex_replace_first": (["str", "str", "str"], "str"),
    "thread_detach":  (["i32"], "void"),
    "mutex_new":      ([], "i32"),
    "mutex_lock":     (["i32"], "void"),
    "mutex_unlock":   (["i32"], "void"),
    "mutex_free":     (["i32"], "void"),
    "chan_new":       (["i32"], "i32"),
    "chan_send":      (["i32", "str"], "bool"),
    "chan_recv":      (["i32"], "str"),
    "chan_try_recv":  (["i32"], "str"),
    "chan_len":       (["i32"], "i32"),
    "chan_close":     (["i32"], "void"),
    "chan_free":      (["i32"], "void"),
    "shared_set":     (["i32", "i32"], "void"),
    "shared_get":     (["i32"], "i32"),
    "shared_add":     (["i32", "i32"], "i32"),
    "ws_is_upgrade":  (["str"], "bool"),
    "ws_accept":      (["i32", "str"], "bool"),
    "ws_send":        (["i32", "str"], "i32"),
    "ws_client_send": (["i32", "str"], "i32"),
    "ws_recv":        (["i32"], "str"),
    "ws_connect":     (["str", "i32", "str"], "i32"),
    "ws_close":       (["i32"], "void"),
    "tcp_set_nonblock": (["i32", "bool"], "bool"),
    "tcp_poll":       (["i32", "i32"], "i32"),
    "https_get":      (["str"], "str"),
    "https_post":     (["str", "str"], "str"),
    "kv_open":        (["str"], "i32"),
    "kv_set":         (["i32", "str", "str"], "bool"),
    "kv_get":         (["i32", "str"], "str"),
    "kv_has":         (["i32", "str"], "bool"),
    "kv_del":         (["i32", "str"], "bool"),
    "kv_count":       (["i32"], "i32"),
    "kv_compact":     (["i32"], "bool"),
    "kv_close":       (["i32"], "void"),
    "mouse_clicked":  ([], "bool"),
    "ui_badge":       (["i32", "i32", "str", "i32", "i32"], "void"),
    "ui_progress":    (["i32", "i32", "i32", "i32", "f32", "i32"], "void"),
    "ui_input":       (["i32", "i32", "i32", "i32", "i32", "str"], "str"),
    "ui_input_focus": (["i32"], "void"),
    "ui_input_clear": (["i32"], "void"),
    "ui_input_submitted": (["i32"], "bool"),
    "voice_relay_start": (["i32"], "bool"),
    "voice_start":       (["str", "i32", "i32"], "bool"),
    "voice_stop":        ([], "void"),
    "voice_set_muted":   (["bool"], "void"),
    "voice_is_active":   ([], "bool"),
    "voice_mic_level":   ([], "f32"),
    "gl_open":           (["str", "i32", "i32"], "void"),
    "gl_running":        ([], "bool"),
    "gl_begin":          (["f32", "f32", "f32"], "void"),
    "gl_end":            ([], "void"),
    "gl_camera":         (["f32", "f32", "f32", "f32", "f32", "f32", "f32"], "void"),
    "gl_light":          (["f32", "f32", "f32"], "void"),
    "gl_cube":           (["f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "i32"], "void"),
    "gl_pyramid":        (["f32", "f32", "f32", "f32", "f32", "i32"], "void"),
    "gl_sphere":         (["f32", "f32", "f32", "f32", "i32"], "void"),
    "gl_grid":           (["i32", "f32", "f32", "i32"], "void"),
    "gl_line3d":         (["f32", "f32", "f32", "f32", "f32", "f32", "i32"], "void"),
    "gl_hud_begin":      ([], "void"),
    "gl_rect2d":         (["f32", "f32", "f32", "f32", "i32"], "void"),
    "gl_hud_end":        ([], "void"),
    "gl_mouse_lock":     (["bool"], "void"),
    "gl_mouse_locked":   ([], "bool"),
    "gl_mouse_dx":       ([], "f32"),
    "gl_mouse_dy":       ([], "f32"),
    "gl_tex_load":       (["str"], "i32"),
    "gl_tex_checker":    (["i32", "i32", "i32"], "i32"),
    "gl_tex_bind":       (["i32"], "void"),
    "gl_tex_cube":       (["f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "i32"], "void"),
    "gl_mesh_load_obj":  (["str"], "i32"),
    "gl_mesh_tris":      (["i32"], "i32"),
    "gl_mesh_draw":      (["i32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "i32", "i32"], "void"),
    "gl_shader_new":     (["str", "str"], "i32"),
    "gl_shader_use":     (["i32"], "void"),
    "gl_shader_f32":     (["i32", "str", "f32"], "void"),
    "gl_shader_vec3":    (["i32", "str", "f32", "f32", "f32"], "void"),
    "gl_shader_i32":     (["i32", "str", "i32"], "void"),
    "gl_text":           (["str", "f32", "f32", "f32", "i32"], "void"),
    "gl_text3d":         (["str", "f32", "f32", "f32", "f32", "i32"], "void"),
    "gl_fps":            ([], "f32"),
    "gl_shadow_init":    (["i32"], "bool"),
    "gl_shadow_begin":   (["f32", "f32", "f32", "f32", "f32", "f32", "f32"], "void"),
    "gl_shadow_end":     ([], "void"),
    "gl_shadow_tex":     ([], "i32"),
    "gl_pbr_init":       ([], "i32"),
    "gl_pbr_use":        (["i32", "f32", "f32", "f32", "f32", "f32", "f32"], "void"),
    "gl_pbr_material":       (["i32", "f32", "f32", "f32", "f32"], "void"),
    "gl_point_light":        (["i32", "f32", "f32", "f32", "i32", "f32", "f32"], "void"),
    "gl_point_lights_clear": ([], "void"),
    "gl_particles_clear":    ([], "void"),
    "gl_particles_burst":    (["f32", "f32", "f32", "i32", "f32", "f32", "f32", "i32"], "void"),
    "gl_particles_emit":     (["f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "i32"], "void"),
    "gl_particles_update":   (["f32", "f32"], "void"),
    "gl_particles_draw":     ([], "void"),
    "gl_particles_count":    ([], "i32"),
    "aabb_overlap3d":        (["f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32"], "bool"),
    "sphere_aabb3d":         (["f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32"], "bool"),
    "sphere_overlap3d":      (["f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32"], "bool"),
    "ray_aabb3d":            (["f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32"], "f32"),
    "ray_sphere3d":          (["f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32"], "f32"),
    "ray_plane_y":           (["f32", "f32", "f32", "f32", "f32", "f32", "f32"], "f32"),
    "gl_shader_load_files": (["str", "str"], "i32"),
    "gl_shader_reload":  (["i32"], "bool"),
    "gl_tex_reload":     (["i32", "str"], "bool"),
    "gl_file_mtime":     (["str"], "i64"),
    "audio_listener":    (["f32", "f32", "f32", "f32", "f32", "f32"], "void"),
    "sfx_play3d":        (["f32", "f32", "i32", "i32", "f32", "f32", "f32", "f32", "f32"], "void"),
    "audio_pan_at":      (["f32", "f32", "f32"], "f32"),
    "audio_atten_at":    (["f32", "f32", "f32", "f32"], "f32"),
    # Standard library: strings, paths, directories, PRNG, game math
    "str_starts_with":   (["str", "str"], "bool"),
    "str_ends_with":     (["str", "str"], "bool"),
    "str_replace":       (["str", "str", "str"], "str"),
    "str_to_lower":      (["str"], "str"),
    "str_to_upper":      (["str"], "str"),
    "str_index_of":      (["str", "str"], "i32"),
    "str_repeat":        (["str", "i32"], "str"),
    "str_join":          (["vec<str>", "str"], "str"),
    "path_join":         (["str", "str"], "str"),
    "path_ext":          (["str"], "str"),
    "path_basename":     (["str"], "str"),
    "path_dirname":      (["str"], "str"),
    "dir_exists":        (["str"], "bool"),
    "dir_create":        (["str"], "bool"),
    "dir_list":          (["str"], "vec<str>"),
    "rand_seed":         (["i32"], "void"),
    "rand_range_i32":    (["i32", "i32"], "i32"),
    "rand_range_f32":    (["f32", "f32"], "f32"),
    "clamp_f32":         (["f32", "f32", "f32"], "f32"),
    "smoothstep":        (["f32", "f32", "f32"], "f32"),
    "remap":             (["f32", "f32", "f32", "f32", "f32"], "f32"),
    # 3D Engine Polish: fog, sky dome, gizmos, billboards, frustum culling, terrain
    "gl_fog":            (["bool", "i32", "f32", "f32"], "void"),
    "gl_sky_gradient":   (["i32", "i32", "i32"], "void"),
    "gl_wire_box":       (["f32", "f32", "f32", "f32", "f32", "f32", "i32"], "void"),
    "gl_wire_sphere":    (["f32", "f32", "f32", "f32", "i32"], "void"),
    "gl_axes3d":         (["f32", "f32", "f32", "f32"], "void"),
    "gl_billboard":      (["f32", "f32", "f32", "f32", "f32", "i32", "i32"], "void"),
    "gl_cam_forward_x":  ([], "f32"),
    "gl_cam_forward_y":  ([], "f32"),
    "gl_cam_forward_z":  ([], "f32"),
    "gl_in_view":        (["f32", "f32", "f32", "f32"], "bool"),
    "gl_terrain_height": (["f32", "f32", "f32", "f32"], "f32"),
    "gl_terrain_draw":   (["f32", "f32", "f32", "i32", "f32", "f32", "i32", "i32"], "void"),
    # Phase 3 (v8.8.0): Capsule character controller, PBR normal/roughness maps, FBO bloom/vignette
    "gl_char_create":          (["f32", "f32", "f32", "f32", "f32"], "i32"),
    "gl_char_set_pos":         (["i32", "f32", "f32", "f32"], "void"),
    "gl_char_set_gravity":     (["i32", "f32"], "void"),
    "gl_char_jump":            (["i32", "f32"], "bool"),
    "gl_char_clear_colliders": ([], "void"),
    "gl_char_add_aabb":        (["f32", "f32", "f32", "f32", "f32", "f32"], "void"),
    "gl_char_set_terrain":     (["bool", "f32", "f32"], "void"),
    "gl_char_move":            (["i32", "f32", "f32", "f32"], "void"),
    "gl_char_x":               (["i32"], "f32"),
    "gl_char_y":               (["i32"], "f32"),
    "gl_char_z":               (["i32"], "f32"),
    "gl_char_vy":              (["i32"], "f32"),
    "gl_char_grounded":        (["i32"], "bool"),
    "gl_tex_bind_normal":      (["i32"], "void"),
    "gl_tex_bind_roughness":   (["i32"], "void"),
    "gl_tex_gen_brick_normal": (["i32"], "i32"),
    "gl_tex_gen_noise_roughness": (["i32", "f32", "f32"], "i32"),
    "gl_post_enable":          (["f32", "f32", "f32"], "void"),
    "gl_post_disable":         ([], "void"),
    # Phase 4 (v8.8.0): glTF/GLB 3D model loader + node animation & anchored HUD widgets
    "gl_gltf_load":            (["str"], "i32"),
    "gl_gltf_tris":            (["i32"], "i32"),
    "gl_gltf_nodes":           (["i32"], "i32"),
    # CADL v10.3.0: Live DLL/SO Hot-Reload & Persistent State Block API
    "hot_open":                (["str"], "ptr"),
    "hot_reload":              (["ptr"], "bool"),
    "hot_force_reload":        (["ptr"], "bool"),
    "hot_version":             (["ptr"], "i32"),
    "hot_call_i32":            (["ptr", "str", "i32"], "i32"),
    "hot_call_f32":            (["ptr", "str", "f32"], "f32"),
    "hot_call_state":          (["ptr", "str", "ptr", "f32"], "i32"),
    "hot_close":               (["ptr"], "void"),
    "hot_state_alloc":         (["i32"], "ptr"),
    "hot_state_free":          (["ptr"], "void"),
    "hot_state_get_i32":       (["ptr", "i32"], "i32"),
    "hot_state_set_i32":       (["ptr", "i32", "i32"], "void"),
    "hot_state_get_f32":       (["ptr", "i32"], "f32"),
    "hot_state_set_f32":       (["ptr", "i32", "f32"], "void"),
    # CADL v10.4.0: Skinned skeletal glTF, 3D raycast picking, and immediate-mode UI
    "gl_gltf_joints":          (["i32"], "i32"),
    "gl_gltf_is_skinned":      (["i32"], "bool"),
    "gl_gltf_skinned_pos_x":   (["i32", "f32", "i32"], "f32"),
    "gl_gltf_skinned_pos_y":   (["i32", "f32", "i32"], "f32"),
    "gl_gltf_skinned_pos_z":   (["i32", "f32", "i32"], "f32"),
    "ray_from_screen":         (["f32", "f32"], "void"),
    "ray_set":                 (["f32", "f32", "f32", "f32", "f32", "f32"], "void"),
    "ray_origin_x":            ([], "f32"),
    "ray_origin_y":            ([], "f32"),
    "ray_origin_z":            ([], "f32"),
    "ray_dir_x":               ([], "f32"),
    "ray_dir_y":               ([], "f32"),
    "ray_dir_z":               ([], "f32"),
    "ray_hit_sphere":          (["f32", "f32", "f32", "f32"], "f32"),
    "ray_hit_aabb":            (["f32", "f32", "f32", "f32", "f32", "f32"], "f32"),
    "ray_hit_terrain":         (["f32", "f32", "f32"], "f32"),
    "ray_hit_x":               ([], "f32"),
    "ray_hit_y":               ([], "f32"),
    "ray_hit_z":               ([], "f32"),
    "ui_set_input":            (["f32", "f32", "bool"], "void"),
    "ui_clear_input":          ([], "void"),
    "ui_begin":                ([], "void"),
    "ui_end":                  ([], "void"),
    "ui_panel":                (["str", "f32", "f32", "f32", "f32"], "void"),
    "ui_label":                (["str", "f32", "f32", "i32"], "void"),
    "ui_button":               (["str", "f32", "f32", "f32", "f32"], "bool"),
    "ui_slider":               (["str", "f32", "f32", "f32", "f32", "f32", "f32"], "f32"),
    "ui_checkbox":             (["str", "f32", "f32", "bool"], "bool"),
    "ui_wants_mouse":          ([], "bool"),
    "gl_gltf_anim_duration":   (["i32"], "f32"),
    "gl_gltf_node_y":          (["i32", "i32", "f32"], "f32"),
    "gl_gltf_draw":            (["i32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "i32", "i32"], "void"),
    "gl_gltf_draw_anim":       (["i32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "f32", "i32", "i32"], "void"),
    "gl_hud_anchor_x":         (["i32", "f32"], "f32"),
    "gl_hud_anchor_y":         (["i32", "f32"], "f32"),
    "gl_hud_bar":              (["i32", "f32", "f32", "f32", "f32", "f32", "f32", "i32", "i32", "str"], "void"),
    "gl_hud_crosshair":        (["f32", "f32", "f32", "i32"], "void"),
    "gl_hud_minimap_begin":    (["i32", "f32", "f32", "f32", "f32", "f32", "f32", "f32"], "void"),
    "gl_hud_minimap_blip":     (["f32", "f32", "i32", "f32"], "void"),
    "gl_hud_text_anchored":    (["i32", "f32", "f32", "f32", "i32", "str"], "void"),
}


class TypeChecker:
    def __init__(
        self,
        enums: List[EnumDecl],
        structs: List[StructDecl],
        externs: List[ExternFnDecl],
        funcs: List[FnDecl],
        traits: Optional[List[TraitDecl]] = None,
        impls: Optional[List[ImplDecl]] = None,
        consts: Optional[List[ConstDecl]] = None,
    ):
        self.const_decls: List[ConstDecl] = list(_LAST_LOADED_CONSTS) if consts is None else list(consts)
        self.consts: Dict[str, str] = {}
        self.enums: Dict[str, EnumDecl] = {}
        self.structs: Dict[str, StructDecl] = {}
        self.externs: Dict[str, ExternFnDecl] = {}
        self.funcs: Dict[str, FnDecl] = {}
        self.traits: Dict[str, TraitDecl] = {}
        self.impls: List[ImplDecl] = impls or []
        self.methods: Dict[Tuple[str, str], FnDecl] = {}
        self.scopes: List[Dict[str, str]] = []
        self.closures: Dict[str, Tuple[ClosureExpr, List[str], str]] = {}
        self.arena_depth = 0
        self.loop_depth = 0
        self.loop_labels: List[Optional[str]] = []
        self.current_fn: Optional[FnDecl] = None
        self.expected_type: Optional[str] = None

        for e in enums:
            if e.name in self.enums:
                raise CadlError(f"Duplicate enum '{e.name}'", e.filename, e.line)
            self.enums[e.name] = e
        for s in structs:
            if s.name in self.structs:
                raise CadlError(f"Duplicate struct '{s.name}'", s.filename, s.line)
            self.structs[s.name] = s
        for ex in externs:
            self.externs[ex.name] = ex
        for fn in funcs:
            if fn.name in self.funcs:
                raise CadlError(f"Duplicate function '{fn.name}'", fn.filename, fn.line)
            self.funcs[fn.name] = fn
        for tr in (traits or []):
            if tr.name in self.traits:
                raise CadlError(f"Duplicate trait '{tr.name}'", tr.filename, tr.line)
            self.traits[tr.name] = tr
        self.trait_impls: Dict[str, Set[str]] = {}
        for imp in self.impls:
            if imp.trait_name:
                self.trait_impls.setdefault(imp.trait_name, set()).add(imp.target_type)
        self.methods, lowered_fns = lower_impls(traits or [], self.impls)
        for lfn in lowered_fns:
            self.funcs[lfn.name] = lfn

    def is_valid_type(self, t: str) -> bool:
        if t in PRIMITIVE_TYPES or t in self.structs or t in self.enums:
            return True
        if t.startswith("soa<") and t.endswith(">"):
            return t[4:-1] in self.structs
        if t.startswith("pool<") and t.endswith(">"):
            return t[5:-1] in self.structs
        if t.startswith("handle<") and t.endswith(">"):
            return t[7:-1] in self.structs
        if t.startswith("vec<") and t.endswith(">"):
            return self.is_valid_type(t[4:-1])
        if t.startswith("chan<") and t.endswith(">"):
            return self.is_valid_type(t[5:-1])
        if t.startswith("Task<") and t.endswith(">"):
            inner = t[5:-1]
            return inner == "void" or self.is_valid_type(inner)
        if t.startswith("map<") and t.endswith(">"):
            inner = t[4:-1]
            if "," in inner:
                kt, vt = inner.split(",", 1)
                return kt == "str" and self.is_valid_type(vt)
            return False
        if t.startswith("Option<") and t.endswith(">"):
            return self.is_valid_type(t[7:-1])
        if t.startswith("Result<") and t.endswith(">"):
            parts = _split_top_level_args(t[7:-1])
            return len(parts) == 2 and self.is_valid_type(parts[0]) and self.is_valid_type(parts[1])
        if _is_dyn_type(t):
            return _dyn_trait_name(t) in self.traits
        if _is_fn_type(t):
            ps, rt = _split_fn_type(t)
            return all(self.is_valid_type(p) for p in ps) and self.is_valid_type(rt)
        if _is_array_type(t):
            et, n = _split_array_type(t)
            return n > 0 and self.is_valid_type(et)
        if _is_tuple_type(t):
            parts = _split_tuple_types(t)
            return len(parts) >= 2 and all(self.is_valid_type(p) for p in parts)
        return False

    def compatible(self, expected: str, actual: str) -> bool:
        if expected == actual:
            return True
        if expected == "num" and actual in NUMERIC_TYPES:
            return True
        if expected in ("f32", "f64") and actual in ("f32", "f64"):
            return True
        if expected in ("i32", "i64") and actual in ("i32", "i64"):
            return True
        if _is_dyn_type(expected):
            tname = _dyn_trait_name(expected)
            if actual == expected:
                return True
            if actual in self.trait_impls.get(tname, set()):
                return True
            return False
        if _is_fn_type(expected) and _is_fn_type(actual):
            ep, er = _split_fn_type(expected)
            ap, ar = _split_fn_type(actual)
            return len(ep) == len(ap) and all(self.compatible(e, a) for e, a in zip(ep, ap)) and self.compatible(er, ar)
        if _is_tuple_type(expected) and _is_tuple_type(actual):
            ep = _split_tuple_types(expected)
            ap = _split_tuple_types(actual)
            return len(ep) == len(ap) and all(self.compatible(e, a) for e, a in zip(ep, ap))
        return False

    def all_visible_vars(self) -> List[str]:
        names = []
        for s in self.scopes:
            names.extend(s.keys())
        return names

    def lookup_var(self, name: str) -> Optional[str]:
        for s in reversed(self.scopes):
            if name in s:
                return s[name]
        if name in self.consts:
            return self.consts[name]
        return None

    def check_program(self, require_main: bool = True):
        if require_main and "main" not in self.funcs:
            raise CadlError(
                "Missing entry point 'fn main()'",
                hint="Every runnable CADL program needs a 'fn main() { ... }' function.",
            )

        for s in self.structs.values():
            for fname, ftype in s.fields:
                if not self.is_valid_type(ftype):
                    raise CadlError(
                        f"Unknown type '{ftype}' for field '{fname}' in struct '{s.name}'",
                        s.filename, s.line,
                    )

        for ex in self.externs.values():
            if not self.is_valid_type(ex.ret_type):
                raise CadlError(f"Unknown return type '{ex.ret_type}' in extern fn '{ex.name}'", ex.filename, ex.line)
            for p in ex.params:
                t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                if not self.is_valid_type(t):
                    raise CadlError(f"Unknown param type '{t}' in extern fn '{ex.name}'", ex.filename, ex.line)

        # Validate impl blocks and trait conformance
        for imp in self.impls:
            if imp.target_type not in self.structs and imp.target_type not in self.enums:
                raise CadlError(f"Cannot impl for unknown type '{imp.target_type}'", imp.filename, imp.line)
            if imp.trait_name is not None:
                if imp.trait_name not in self.traits:
                    if imp.trait_name in _OP_INTERFACES:
                        req_m, req_arity = _OP_INTERFACES[imp.trait_name]
                        key = (imp.target_type, req_m)
                        if key not in self.methods:
                            raise CadlError(
                                f"Type '{imp.target_type}' is missing required operator method '{req_m}' for interface '{imp.trait_name}'",
                                imp.filename, imp.line,
                                f"Add 'fn {req_m}(...)' inside 'impl {imp.trait_name} for {imp.target_type}'.",
                            )
                        impl_fn = self.methods[key]
                        if len(impl_fn.params) != req_arity:
                            raise CadlError(
                                f"Operator method '{req_m}' in 'impl {imp.trait_name} for {imp.target_type}' must take {req_arity} parameter(s) (including 'self')",
                                impl_fn.filename, impl_fn.line,
                            )
                        if imp.trait_name == "Eq" and impl_fn.ret_type != "bool":
                            raise CadlError(
                                f"Operator method 'eq' in 'impl Eq for {imp.target_type}' must return 'bool', got '{impl_fn.ret_type}'",
                                impl_fn.filename, impl_fn.line,
                            )
                        if imp.trait_name == "Ord" and impl_fn.ret_type != "i32":
                            raise CadlError(
                                f"Operator method 'cmp' in 'impl Ord for {imp.target_type}' must return 'i32', got '{impl_fn.ret_type}'",
                                impl_fn.filename, impl_fn.line,
                            )
                        continue
                    raise CadlError(f"Unknown trait '{imp.trait_name}'", imp.filename, imp.line)
                tdecl = self.traits[imp.trait_name]
                for tm in tdecl.methods:
                    key = (imp.target_type, tm.name)
                    if key not in self.methods:
                        raise CadlError(
                            f"Type '{imp.target_type}' is missing required trait method '{tm.name}' from trait '{tdecl.name}'",
                            imp.filename, imp.line,
                            f"Add 'fn {tm.name}(...)' inside 'impl {tdecl.name} for {imp.target_type}'.",
                        )
                    impl_fn = self.methods[key]
                    exp_ret = _resolve_self_type_str(tm.ret_type, imp.target_type)
                    if impl_fn.ret_type != exp_ret:
                        raise CadlError(
                            f"Method '{tm.name}' in 'impl {tdecl.name} for {imp.target_type}' returns '{impl_fn.ret_type}', expected '{exp_ret}'",
                            impl_fn.filename, impl_fn.line,
                        )
                    if len(impl_fn.params) != len(tm.params):
                        raise CadlError(
                            f"Method '{tm.name}' in 'impl {tdecl.name} for {imp.target_type}' expects {len(tm.params)} parameter(s), got {len(impl_fn.params)}",
                            impl_fn.filename, impl_fn.line,
                        )
                    for idx, (ip, tp) in enumerate(zip(impl_fn.params, tm.params)):
                        exp_pt = _resolve_self_type_str(tp.type_name, imp.target_type)
                        if ip.type_name != exp_pt or ip.is_mut != tp.is_mut:
                            raise CadlError(
                                f"Parameter {idx+1} of '{tm.name}' in 'impl {tdecl.name} for {imp.target_type}' does not match trait '{tdecl.name}' signature",
                                impl_fn.filename, impl_fn.line,
                            )

        # Validate module-level constants
        for c in self.const_decls:
            if c.name in self.consts:
                raise CadlError(f"Duplicate constant '{c.name}'", c.filename, c.line)
            if not self.is_valid_type(c.type_name):
                raise CadlError(f"Unknown type '{c.type_name}' for constant '{c.name}'", c.filename, c.line)
            prev_exp = self.expected_type
            self.expected_type = c.type_name
            got_t = self.check_expr(c.expr)
            self.expected_type = prev_exp
            if not self.compatible(c.type_name, got_t):
                raise CadlError(
                    f"Constant '{c.name}' expects '{c.type_name}', got '{got_t}'",
                    c.filename, c.line,
                )
            self.consts[c.name] = c.type_name

        for fn in self.funcs.values():
            for p in fn.params:
                if p.default_expr is not None:
                    self.scopes = [{}]
                    prev_exp = self.expected_type
                    exp_pt = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                    self.expected_type = exp_pt
                    dt = self.check_expr(p.default_expr)
                    self.expected_type = prev_exp
                    if not self.compatible(exp_pt, dt):
                        raise CadlError(
                            f"Default value for parameter '{p.name}' of '{fn.name}' has type '{dt}', expected '{exp_pt}'",
                            fn.filename, fn.line,
                        )
            self.check_fn(fn)
        OwnershipChecker(self).check_program()

    def check_fn(self, fn: FnDecl):
        self.current_fn = fn
        if not self.is_valid_type(fn.ret_type):
            raise CadlError(f"Unknown return type '{fn.ret_type}' in function '{fn.name}'", fn.filename, fn.line)

        self.scopes.append({})
        for p in fn.params:
            t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
            if not self.is_valid_type(t):
                raise CadlError(f"Unknown parameter type '{t}' for '{p.name}'", fn.filename, fn.line)
            self.scopes[-1][p.name] = t

        for stmt in fn.body:
            self.check_stmt(stmt)
        self.scopes.pop()
        self.current_fn = None

    def check_stmt(self, stmt):
        if isinstance(stmt, LetStmt):
            prev_exp = self.expected_type
            self.expected_type = stmt.type_name
            actual = self.check_expr(stmt.expr)
            self.expected_type = prev_exp
            if stmt.type_name:
                if not self.is_valid_type(stmt.type_name):
                    raise CadlError(f"Unknown type '{stmt.type_name}'", stmt.filename, stmt.line)
                if not self.compatible(stmt.type_name, actual):
                    hint = ""
                    if stmt.type_name == "f32" and actual == "i32":
                        hint = "Use a decimal point (e.g. 10.0) or to_f32(...)."
                    elif stmt.type_name == "i32" and actual in ("f32", "f64"):
                        hint = "Convert explicitly with to_i32(...)."
                    raise CadlError(
                        f"Type mismatch in 'let {stmt.name}': expected '{stmt.type_name}', got '{actual}'",
                        stmt.filename, stmt.line, hint,
                    )
                self.scopes[-1][stmt.name] = stmt.type_name
            else:
                if actual == "void":
                    raise CadlError(f"Cannot assign 'void' to variable '{stmt.name}'", stmt.filename, stmt.line)
                self.scopes[-1][stmt.name] = actual

        elif isinstance(stmt, LetTupleStmt):
            exp_tup = stmt.tuple_type
            if exp_tup:
                if not self.is_valid_type(exp_tup) or not _is_tuple_type(exp_tup):
                    raise CadlError(f"Expected a tuple type annotation, got '{exp_tup}'", stmt.filename, stmt.line)
            elif all(t is not None for t in stmt.type_names):
                exp_tup = f"({','.join(t for t in stmt.type_names if t)})"
            prev_exp = self.expected_type
            self.expected_type = exp_tup
            actual = self.check_expr(stmt.expr)
            self.expected_type = prev_exp
            if not _is_tuple_type(actual):
                raise CadlError(
                    f"Cannot destructure non-tuple value of type '{actual}'",
                    stmt.filename, stmt.line,
                    "Tuple destructuring requires an expression returning a tuple like '(i32, i32)'.",
                )
            actual_elems = _split_tuple_types(actual)
            if len(actual_elems) != len(stmt.names):
                raise CadlError(
                    f"Tuple destructuring arity mismatch: expected {len(actual_elems)} binding(s) for '{actual}', got {len(stmt.names)}",
                    stmt.filename, stmt.line,
                )
            if stmt.tuple_type:
                if not self.compatible(stmt.tuple_type, actual):
                    raise CadlError(
                        f"Tuple type mismatch: expected '{stmt.tuple_type}', got '{actual}'",
                        stmt.filename, stmt.line,
                    )
                tup_ann_elems = _split_tuple_types(stmt.tuple_type)
            else:
                tup_ann_elems = [None] * len(stmt.names)
            for idx_t, (nm, ann_t, elem_t) in enumerate(zip(stmt.names, stmt.type_names, actual_elems)):
                target_t = ann_t or tup_ann_elems[idx_t]
                if target_t:
                    if not self.is_valid_type(target_t):
                        raise CadlError(f"Unknown type '{target_t}' in tuple binding '{nm}'", stmt.filename, stmt.line)
                    if not self.compatible(target_t, elem_t):
                        raise CadlError(
                            f"Type mismatch in tuple element {idx_t} ('{nm}'): expected '{target_t}', got '{elem_t}'",
                            stmt.filename, stmt.line,
                        )
                    bound_t = target_t
                else:
                    bound_t = elem_t
                if nm != "_":
                    self.scopes[-1][nm] = bound_t

        elif isinstance(stmt, ArenaStmt):
            sz_t = self.check_expr(stmt.size_expr)
            if sz_t not in ("i32", "i64"):
                raise CadlError(f"Arena size must be an integer, got '{sz_t}'", stmt.filename, stmt.line)
            self.arena_depth += 1
            self.scopes.append({})
            for s in stmt.body:
                self.check_stmt(s)
            self.scopes.pop()
            self.arena_depth -= 1

        elif isinstance(stmt, AssignStmt):
            if isinstance(stmt.target, Ident) and stmt.target.name in self.consts:
                if not any(stmt.target.name in s for s in self.scopes):
                    raise CadlError(
                        f"Cannot assign to constant '{stmt.target.name}'",
                        stmt.filename, stmt.line,
                        "Module-level 'const' values are immutable.",
                    )
            lt = self.check_expr(stmt.target)
            rt = self.check_expr(stmt.expr)
            if stmt.op in ("&=", "|=", "^=", "<<=", ">>="):
                if lt not in ("i32", "i64") or rt not in ("i32", "i64"):
                    raise CadlError(f"Bitwise assignment '{stmt.op}' requires integers, got '{lt}' and '{rt}'", stmt.filename, stmt.line)
            elif stmt.op in ("+=", "-=", "*=", "/=", "%=") and lt not in NUMERIC_TYPES:
                base_op = stmt.op[0]
                mname = _BINOP_METHOD.get(base_op)
                if mname and (lt, mname) in self.methods:
                    mfn = self.methods[(lt, mname)]
                    if len(mfn.params) != 2 or not self.compatible(mfn.params[1].type_name, rt):
                        raise CadlError(f"Operator '{stmt.op}' on '{lt}' expects '{mfn.params[1].type_name if len(mfn.params) == 2 else '?'}', got '{rt}'", stmt.filename, stmt.line)
                    if not self.compatible(lt, mfn.ret_type):
                        raise CadlError(f"Compound assignment '{stmt.op}' on '{lt}' requires '{mname}()' to return '{lt}', got '{mfn.ret_type}'", stmt.filename, stmt.line)
                else:
                    raise CadlError(f"Cannot apply '{stmt.op}' to '{lt}' and '{rt}' (implement 'impl { { '+':'Add','-':'Sub','*':'Mul','/':'Div','%':'Rem' }[base_op] } for {lt}')", stmt.filename, stmt.line)
            elif not self.compatible(lt, rt):
                raise CadlError(f"Cannot assign '{rt}' to target of type '{lt}'", stmt.filename, stmt.line)

        elif isinstance(stmt, BreakStmt):
            if self.loop_depth <= 0:
                raise CadlError("'break' can only be used inside a loop", stmt.filename, stmt.line)
            if stmt.label and stmt.label not in self.loop_labels:
                raise CadlError(f"Unknown loop label ''{stmt.label}' in 'break'", stmt.filename, stmt.line)

        elif isinstance(stmt, ContinueStmt):
            if self.loop_depth <= 0:
                raise CadlError("'continue' can only be used inside a loop", stmt.filename, stmt.line)
            if stmt.label and stmt.label not in self.loop_labels:
                raise CadlError(f"Unknown loop label ''{stmt.label}' in 'continue'", stmt.filename, stmt.line)

        elif isinstance(stmt, ForRangeStmt):
            st = self.check_expr(stmt.start)
            et = self.check_expr(stmt.end)
            if st not in ("i32", "i64") or et not in ("i32", "i64"):
                op = "..=" if stmt.inclusive else ".."
                raise CadlError(f"Range bounds must be integers, got '{st}{op}{et}'", stmt.filename, stmt.line)
            self.loop_depth += 1
            self.loop_labels.append(stmt.label)
            self.scopes.append({stmt.var: "i32"})
            for s in stmt.body:
                self.check_stmt(s)
            self.scopes.pop()
            self.loop_labels.pop()
            self.loop_depth -= 1

        elif isinstance(stmt, ForInStmt):
            it_t = self.check_expr(stmt.iterable)
            if it_t.startswith("vec<") and it_t.endswith(">"):
                elem_t = it_t[4:-1]
            elif it_t.startswith("chan<") and it_t.endswith(">"):
                elem_t = it_t[5:-1]
            elif _is_array_type(it_t):
                elem_t, _ = _split_array_type(it_t)
            else:
                raise CadlError(
                    f"'for {stmt.var} in ...' requires a vec<T>, [T; N], or chan<T>, got '{it_t}'",
                    stmt.filename, stmt.line,
                    "Use 'for i in 0..n' or '0..=n' for integer ranges, or iterate over a vec<T>, [T; N], or chan<T>.",
                )
            stmt._elem_type = elem_t
            self.loop_depth += 1
            self.loop_labels.append(stmt.label)
            loop_scope = {stmt.var: elem_t}
            if stmt.index_var:
                loop_scope[stmt.index_var] = "i32"
            self.scopes.append(loop_scope)
            for s in stmt.body:
                self.check_stmt(s)
            self.scopes.pop()
            self.loop_labels.pop()
            self.loop_depth -= 1

        elif isinstance(stmt, WhileStmt):
            ct = self.check_expr(stmt.cond)
            if ct != "bool":
                raise CadlError(f"'while' condition must be 'bool', got '{ct}'", stmt.filename, stmt.line)
            self.loop_depth += 1
            self.loop_labels.append(stmt.label)
            self.scopes.append({})
            for s in stmt.body:
                self.check_stmt(s)
            self.scopes.pop()
            self.loop_labels.pop()
            self.loop_depth -= 1

        elif isinstance(stmt, IfStmt):
            ct = self.check_expr(stmt.cond)
            if ct != "bool":
                raise CadlError(f"'if' condition must be 'bool', got '{ct}'", stmt.filename, stmt.line)
            self.scopes.append({})
            for s in stmt.then_body:
                self.check_stmt(s)
            self.scopes.pop()
            if stmt.else_body:
                self.scopes.append({})
                for s in stmt.else_body:
                    self.check_stmt(s)
                self.scopes.pop()

        elif isinstance(stmt, IfLetStmt):
            target_t = self.check_expr(stmt.expr)
            bindings: Dict[str, str] = {}
            self._check_match_pattern(stmt.pattern, target_t, bindings, stmt.filename, stmt.line)
            self.scopes.append(bindings)
            for s in stmt.then_body:
                self.check_stmt(s)
            self.scopes.pop()
            if stmt.else_body:
                self.scopes.append({})
                for s in stmt.else_body:
                    self.check_stmt(s)
                self.scopes.pop()

        elif isinstance(stmt, MatchStmt):
            target_t = self.check_expr(stmt.expr)
            is_opt = target_t.startswith("Option<") and target_t.endswith(">")
            is_res = target_t.startswith("Result<") and target_t.endswith(">")
            is_tup = _is_tuple_type(target_t)
            if target_t not in self.enums and target_t not in ("i32", "i64", "bool", "str") and not is_opt and not is_res and not is_tup:
                raise CadlError(
                    f"'match' target must be an enum, Option, Result, tuple, integer, bool, or str, got '{target_t}'",
                    stmt.filename, stmt.line,
                )
            has_wildcard = False
            covered_variants: Set[str] = set()
            for arm in stmt.arms:
                bindings: Dict[str, str] = {}
                is_unguarded = arm.guard is None
                if arm.alt_patterns:
                    all_pats = [arm.pattern] + list(arm.alt_patterns)
                    for ap in all_pats:
                        sub_b: Dict[str, str] = {}
                        cov = self._check_match_pattern(ap, target_t, sub_b, arm.filename, arm.line)
                        if sub_b:
                            raise CadlError("OR-patterns ('|') cannot introduce variable bindings", arm.filename, arm.line)
                        if is_unguarded:
                            if cov == "*":
                                has_wildcard = True
                            elif cov:
                                covered_variants.add(cov)
                else:
                    cov = self._check_match_pattern(arm.pattern, target_t, bindings, arm.filename, arm.line)
                    if is_unguarded:
                        if cov == "*":
                            has_wildcard = True
                        elif cov:
                            covered_variants.add(cov)
                self.scopes.append(bindings)
                if arm.guard is not None:
                    gt = self.check_expr(arm.guard)
                    if gt != "bool":
                        raise CadlError(f"Match guard must be 'bool', got '{gt}'", arm.filename, arm.line)
                for s in arm.body:
                    self.check_stmt(s)
                self.scopes.pop()

            # Exhaustiveness check for Option<T>, Result<T, E>, and enums
            if is_opt and not has_wildcard:
                missing = [v for v in ("Some", "None") if v not in covered_variants]
                if missing:
                    raise CadlError(
                        f"Non-exhaustive match on '{target_t}': missing {', '.join(missing)}",
                        stmt.filename, stmt.line, "Handle both Some(v) and None, or add '_ => { ... }'.",
                    )
            if is_res and not has_wildcard:
                missing = [v for v in ("Ok", "Err") if v not in covered_variants]
                if missing:
                    raise CadlError(
                        f"Non-exhaustive match on '{target_t}': missing {', '.join(missing)}",
                        stmt.filename, stmt.line, "Handle both Ok(v) and Err(e), or add '_ => { ... }'.",
                    )
            if target_t in self.enums and not has_wildcard:
                all_vars = self.enums[target_t].variants
                missing = [v for v in all_vars if v not in covered_variants]
                if missing:
                    missing_str = ", ".join(f"{target_t}::{v}" for v in missing)
                    raise CadlError(
                        f"Non-exhaustive match on enum '{target_t}': missing {missing_str}",
                        stmt.filename, stmt.line,
                        "Add the missing variant arm(s) or a default '_ => { ... }' arm.",
                    )

        elif isinstance(stmt, DeferStmt):
            for s in stmt.body:
                self.check_stmt(s)

        elif isinstance(stmt, ReturnStmt):
            expected = self.current_fn.ret_type if self.current_fn else "void"
            if expected == "__infer__":
                prev_exp = self.expected_type
                self.expected_type = getattr(self, "_spawn_inferred_ret", None)
                actual = "void" if stmt.expr is None else self.check_expr(stmt.expr)
                self.expected_type = prev_exp
                if getattr(self, "_spawn_inferred_ret", None) is None:
                    self._spawn_inferred_ret = actual
                elif not self.compatible(self._spawn_inferred_ret, actual):
                    raise CadlError(
                        f"Inconsistent return types in spawn block: expected '{self._spawn_inferred_ret}', got '{actual}'",
                        stmt.filename, stmt.line,
                    )
            else:
                prev_exp = self.expected_type
                self.expected_type = expected
                actual = "void" if stmt.expr is None else self.check_expr(stmt.expr)
                self.expected_type = prev_exp
                if not self.compatible(expected, actual):
                    raise CadlError(
                        f"Return type mismatch in '{self.current_fn.name}': expected '{expected}', got '{actual}'",
                        stmt.filename, stmt.line,
                    )

        elif isinstance(stmt, ExprStmt):
            self.check_expr(stmt.expr)

    def _check_match_pattern(self, pat, target_t: str, bindings: Dict[str, str], filename: str, line: int) -> Optional[str]:
        if pat is None:
            return "*"
        is_opt = target_t.startswith("Option<") and target_t.endswith(">")
        is_res = target_t.startswith("Result<") and target_t.endswith(">")
        is_tup = _is_tuple_type(target_t)
        if is_opt:
            inner_t = target_t[7:-1]
            if isinstance(pat, CallExpr) and pat.callee == "Some":
                if len(pat.args) != 1:
                    raise CadlError("Pattern 'Some(v)' expects 1 inner pattern", filename, line)
                inner_p = pat.args[0]
                if isinstance(inner_p, Ident):
                    if inner_p.name != "_":
                        bindings[inner_p.name] = inner_t
                elif isinstance(inner_p, TupleLit) and _is_tuple_type(inner_t):
                    self._check_match_pattern(inner_p, inner_t, bindings, filename, line)
                else:
                    raise CadlError("Pattern 'Some(...)' expects a variable name, '_', or tuple pattern", filename, line)
                return "Some"
            if isinstance(pat, Ident) and pat.name == "None":
                return "None"
            raise CadlError(f"Expected 'Some(v)' or 'None' in pattern for '{target_t}'", filename, line)
        if is_res:
            ok_t, err_t = _split_top_level_args(target_t[7:-1])
            if isinstance(pat, CallExpr) and pat.callee == "Ok":
                if len(pat.args) != 1:
                    raise CadlError("Pattern 'Ok(v)' expects 1 inner pattern", filename, line)
                inner_p = pat.args[0]
                if isinstance(inner_p, Ident):
                    if inner_p.name != "_":
                        bindings[inner_p.name] = ok_t
                elif isinstance(inner_p, TupleLit) and _is_tuple_type(ok_t):
                    self._check_match_pattern(inner_p, ok_t, bindings, filename, line)
                else:
                    raise CadlError("Pattern 'Ok(...)' expects a variable name, '_', or tuple pattern", filename, line)
                return "Ok"
            if isinstance(pat, CallExpr) and pat.callee == "Err":
                if len(pat.args) != 1 or not isinstance(pat.args[0], Ident):
                    raise CadlError("Pattern 'Err(e)' expects 1 variable binding", filename, line)
                if pat.args[0].name != "_":
                    bindings[pat.args[0].name] = err_t
                return "Err"
            raise CadlError(f"Expected 'Ok(v)' or 'Err(e)' in pattern for '{target_t}'", filename, line)
        if is_tup:
            elems_t = _split_tuple_types(target_t)
            if isinstance(pat, Ident):
                if pat.name != "_":
                    bindings[pat.name] = target_t
                return "*"
            if not isinstance(pat, TupleLit) or len(pat.elems) != len(elems_t):
                raise CadlError(
                    f"Expected tuple pattern of length {len(elems_t)} for '{target_t}'",
                    filename, line,
                )
            all_wild = True
            for pe, et in zip(pat.elems, elems_t):
                sub_cov = self._check_match_pattern(pe, et, bindings, filename, line)
                if sub_cov != "*":
                    all_wild = False
            return "*" if all_wild else None
        if isinstance(pat, EnumVariantExpr) and target_t in self.enums:
            edecl = self.enums[target_t]
            if pat.enum_name != target_t:
                raise CadlError(f"Pattern has enum '{pat.enum_name}', expected '{target_t}'", filename, line)
            if pat.variant not in edecl.variants:
                avail = ", ".join(edecl.variants)
                raise CadlError(f"Enum '{target_t}' has no variant '{pat.variant}'", filename, line, f"Available variants: {avail}")
            ptypes = edecl.payloads.get(pat.variant, [])
            if len(pat.args) != len(ptypes):
                raise CadlError(f"Pattern '{target_t}::{pat.variant}' expects {len(ptypes)} binding(s), got {len(pat.args)}", filename, line)
            for bind_expr, ptype in zip(pat.args, ptypes):
                if not isinstance(bind_expr, Ident):
                    raise CadlError("Match payload pattern must be a variable name or '_'", filename, line)
                if bind_expr.name != "_":
                    bindings[bind_expr.name] = ptype
            return pat.variant
        if isinstance(pat, Ident) and pat.name not in self.consts and pat.name != "None":
            if pat.name != "_":
                bindings[pat.name] = target_t
            return "*"
        pt = self.check_expr(pat)
        if not self.compatible(target_t, pt):
            raise CadlError(f"Match pattern has type '{pt}', expected '{target_t}'", filename, line)
        return None

    def check_expr(self, expr) -> str:
        if isinstance(expr, IntLit):
            return "i32"
        if isinstance(expr, FloatLit):
            return "f32"
        if isinstance(expr, StrLit):
            return "str"
        if isinstance(expr, BoolLit):
            return "bool"
        if isinstance(expr, NullLit):
            return "ptr"

        if isinstance(expr, StructLit):
            if expr.struct_name not in self.structs:
                raise CadlError(f"Unknown struct '{expr.struct_name}'", expr.filename, expr.line)
            sdecl = self.structs[expr.struct_name]
            expected_fields = {fn: ft for fn, ft in sdecl.fields}
            seen_fields: Set[str] = set()
            for fname, fval in expr.fields:
                if fname not in expected_fields:
                    avail = ", ".join(expected_fields.keys())
                    raise CadlError(
                        f"Struct '{expr.struct_name}' has no field '{fname}'",
                        expr.filename, expr.line, f"Available fields: {avail}",
                    )
                if fname in seen_fields:
                    raise CadlError(f"Duplicate field '{fname}' in '{expr.struct_name}' literal", expr.filename, expr.line)
                seen_fields.add(fname)
                prev_exp = self.expected_type
                self.expected_type = expected_fields[fname]
                got_t = self.check_expr(fval)
                self.expected_type = prev_exp
                if not self.compatible(expected_fields[fname], got_t):
                    raise CadlError(
                        f"Field '{fname}' of '{expr.struct_name}' expects '{expected_fields[fname]}', got '{got_t}'",
                        expr.filename, expr.line,
                    )
            missing = [fn for fn, _ in sdecl.fields if fn not in seen_fields]
            if missing:
                raise CadlError(
                    f"Missing field(s) {', '.join(missing)} in '{expr.struct_name}' literal",
                    expr.filename, expr.line,
                )
            return expr.struct_name

        if isinstance(expr, TryExpr):
            inner_t = self.check_expr(expr.expr)
            fn_ret = self.current_fn.ret_type if self.current_fn else "void"
            if inner_t.startswith("Option<") and inner_t.endswith(">"):
                if not (fn_ret.startswith("Option<") and fn_ret.endswith(">")):
                    raise CadlError(
                        f"Cannot use '?' on '{inner_t}' in function returning '{fn_ret}'",
                        expr.filename, expr.line,
                        "Change the function return type to 'Option<...>' or use '.unwrap_or(...)' / 'match'.",
                    )
                return inner_t[7:-1]
            if inner_t.startswith("Result<") and inner_t.endswith(">"):
                ok_t, err_t = _split_top_level_args(inner_t[7:-1])
                if not (fn_ret.startswith("Result<") and fn_ret.endswith(">")):
                    raise CadlError(
                        f"Cannot use '?' on '{inner_t}' in function returning '{fn_ret}'",
                        expr.filename, expr.line,
                        f"Change the function return type to 'Result<..., {err_t}>' or use '.unwrap_or(...)' / 'match'.",
                    )
                _, fn_err_t = _split_top_level_args(fn_ret[7:-1])
                if not self.compatible(fn_err_t, err_t):
                    raise CadlError(
                        f"Error type mismatch in '?': expression has error '{err_t}', but function returns error '{fn_err_t}'",
                        expr.filename, expr.line,
                    )
                return ok_t
            raise CadlError(
                f"Operator '?' can only be used on 'Option<T>' or 'Result<T, E>', got '{inner_t}'",
                expr.filename, expr.line,
            )

        if isinstance(expr, EnumVariantExpr):
            if expr.enum_name.startswith("Option<") and expr.enum_name.endswith(">"):
                inner_t = expr.enum_name[7:-1]
                if not self.is_valid_type(inner_t):
                    raise CadlError(f"Unknown type '{inner_t}' in '{expr.enum_name}'", expr.filename, expr.line)
                if expr.variant == "Some":
                    if len(expr.args) != 1:
                        raise CadlError(f"'{expr.enum_name}::Some' expects 1 argument", expr.filename, expr.line)
                    gt = self.check_expr(expr.args[0])
                    if not self.compatible(inner_t, gt):
                        raise CadlError(f"'{expr.enum_name}::Some' expects '{inner_t}', got '{gt}'", expr.filename, expr.line)
                    return expr.enum_name
                if expr.variant == "None":
                    if len(expr.args) != 0:
                        raise CadlError(f"'{expr.enum_name}::None' takes 0 arguments", expr.filename, expr.line)
                    return expr.enum_name
                raise CadlError(f"Option has no variant '{expr.variant}' (use Some or None)", expr.filename, expr.line)
            if expr.enum_name.startswith("Result<") and expr.enum_name.endswith(">"):
                ok_t, err_t = _split_top_level_args(expr.enum_name[7:-1])
                if not self.is_valid_type(ok_t) or not self.is_valid_type(err_t):
                    raise CadlError(f"Invalid type in '{expr.enum_name}'", expr.filename, expr.line)
                if expr.variant == "Ok":
                    if len(expr.args) != 1:
                        raise CadlError(f"'{expr.enum_name}::Ok' expects 1 argument", expr.filename, expr.line)
                    gt = self.check_expr(expr.args[0])
                    if not self.compatible(ok_t, gt):
                        raise CadlError(f"'{expr.enum_name}::Ok' expects '{ok_t}', got '{gt}'", expr.filename, expr.line)
                    return expr.enum_name
                if expr.variant == "Err":
                    if len(expr.args) != 1:
                        raise CadlError(f"'{expr.enum_name}::Err' expects 1 argument", expr.filename, expr.line)
                    gt = self.check_expr(expr.args[0])
                    if not self.compatible(err_t, gt):
                        raise CadlError(f"'{expr.enum_name}::Err' expects '{err_t}', got '{gt}'", expr.filename, expr.line)
                    return expr.enum_name
                raise CadlError(f"Result has no variant '{expr.variant}' (use Ok or Err)", expr.filename, expr.line)
            if (expr.enum_name, expr.variant) in self.methods:
                mfn = self.methods[(expr.enum_name, expr.variant)]
                if len(expr.args) != len(mfn.params):
                    raise CadlError(
                        f"Associated function '{expr.enum_name}::{expr.variant}' expects {len(mfn.params)} argument(s), got {len(expr.args)}",
                        expr.filename, expr.line,
                    )
                for idx, (arg_e, p) in enumerate(zip(expr.args, mfn.params)):
                    exp_t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                    got_t = self.check_expr(arg_e)
                    if not self.compatible(exp_t, got_t):
                        raise CadlError(
                            f"Argument {idx+1} of '{expr.enum_name}::{expr.variant}' expects '{exp_t}', got '{got_t}'",
                            expr.filename, expr.line,
                        )
                return mfn.ret_type
            if expr.enum_name not in self.enums:
                raise CadlError(f"Unknown enum or type '{expr.enum_name}'", expr.filename, expr.line)
            edecl = self.enums[expr.enum_name]
            if expr.variant not in edecl.variants:
                avail = ", ".join(edecl.variants)
                raise CadlError(
                    f"Enum '{expr.enum_name}' has no variant '{expr.variant}'",
                    expr.filename, expr.line,
                    f"Available variants: {avail}",
                )
            ptypes = edecl.payloads.get(expr.variant, [])
            if len(expr.args) != len(ptypes):
                raise CadlError(
                    f"Variant '{expr.enum_name}::{expr.variant}' expects {len(ptypes)} argument(s), got {len(expr.args)}",
                    expr.filename, expr.line,
                )
            for idx, (arg_e, expected_t) in enumerate(zip(expr.args, ptypes)):
                got_t = self.check_expr(arg_e)
                if not self.compatible(expected_t, got_t):
                    raise CadlError(
                        f"Payload argument {idx+1} of '{expr.enum_name}::{expr.variant}' expects '{expected_t}', got '{got_t}'",
                        expr.filename, expr.line,
                    )
            return expr.enum_name

        if isinstance(expr, ClosureExpr):
            exp_ps: Optional[List[str]] = None
            exp_ret: Optional[str] = None
            if self.expected_type and _is_fn_type(self.expected_type):
                ep, er = _split_fn_type(self.expected_type)
                if len(ep) == len(expr.params):
                    exp_ps, exp_ret = ep, er
            ptypes: List[str] = []
            cl_scope: Dict[str, str] = {}
            for idx_p, (pn, pt) in enumerate(expr.params):
                eff_t = pt or (exp_ps[idx_p] if exp_ps else None)
                if not eff_t:
                    raise CadlError(
                        f"Closure parameter '{pn}' needs a type annotation (e.g. |{pn}: i32| ...)",
                        expr.filename, expr.line,
                        "Annotate the parameter or provide a target 'fn(...) -> ...' type.",
                    )
                if not self.is_valid_type(eff_t):
                    raise CadlError(f"Unknown type '{eff_t}' in closure parameter '{pn}'", expr.filename, expr.line)
                ptypes.append(eff_t)
                cl_scope[pn] = eff_t
            self.scopes.append(cl_scope)
            if expr.is_block:
                saved_fn = self.current_fn
                ret_t = exp_ret or "void"
                self.current_fn = FnDecl("__closure__", [], ret_t, expr.body, expr.filename, expr.line)
                for s in expr.body:
                    self.check_stmt(s)
                self.current_fn = saved_fn
            else:
                prev_exp = self.expected_type
                self.expected_type = exp_ret
                ret_t = self.check_expr(expr.body)
                self.expected_type = prev_exp
                if exp_ret and self.compatible(exp_ret, ret_t):
                    ret_t = exp_ret
            self.scopes.pop()
            fn_t = f"fn({','.join(ptypes)})->{ret_t}"
            expr._fn_type = fn_t
            return fn_t

        if isinstance(expr, IndirectCall):
            ct = self.check_expr(expr.callee)
            if not _is_fn_type(ct):
                raise CadlError(f"Cannot call non-function value of type '{ct}'", expr.filename, expr.line)
            ep, er = _split_fn_type(ct)
            if len(expr.args) != len(ep):
                raise CadlError(f"Function value of type '{ct}' expects {len(ep)} arg(s), got {len(expr.args)}", expr.filename, expr.line)
            prev_exp = self.expected_type
            for idx_a, (a, pt) in enumerate(zip(expr.args, ep), 1):
                self.expected_type = pt
                at = self.check_expr(a)
                if not self.compatible(pt, at):
                    raise CadlError(f"Arg {idx_a} of call expects '{pt}', got '{at}'", expr.filename, expr.line)
            self.expected_type = prev_exp
            expr._ret_type = er
            return er

        if isinstance(expr, Ident):
            if expr.name == "None":
                exp = self.expected_type or ""
                if exp.startswith("Option<") and exp.endswith(">"):
                    return exp
                raise CadlError(
                    "Cannot infer type of 'None'",
                    expr.filename, expr.line,
                    "Add a type annotation (e.g. 'let x: Option<i32> = None') or use 'Option<i32>::None'.",
                )
            t = self.lookup_var(expr.name)
            if t is None:
                if expr.name in self.funcs:
                    fdecl = self.funcs[expr.name]
                    pts = [f"soa<{p.type_name}>" if p.is_soa else p.type_name for p in fdecl.params]
                    return f"fn({','.join(pts)})->{fdecl.ret_type}"
                close = difflib.get_close_matches(expr.name, self.all_visible_vars(), n=1)
                hint = f"Did you mean '{close[0]}'?" if close else "Declare it first with 'let'."
                raise CadlError(f"Undefined variable '{expr.name}'", expr.filename, expr.line, hint)
            return t

        if isinstance(expr, MapAlloc):
            if expr.key_type != "str":
                raise CadlError(
                    f"map key type must be 'str', got '{expr.key_type}'",
                    expr.filename, expr.line,
                    "Use map<str, i32>, map<str, str>, map<str, f32>, etc.",
                )
            if not self.is_valid_type(expr.val_type):
                raise CadlError(f"Unknown value type '{expr.val_type}' in map<str, {expr.val_type}>", expr.filename, expr.line)
            return f"map<{expr.key_type},{expr.val_type}>"

        if isinstance(expr, VecAlloc):
            if not self.is_valid_type(expr.elem_type):
                raise CadlError(f"Unknown element type '{expr.elem_type}' in vec<{expr.elem_type}>", expr.filename, expr.line)
            return f"vec<{expr.elem_type}>"
        if isinstance(expr, TupleLit):
            exp_elems = _split_tuple_types(self.expected_type) if (self.expected_type and _is_tuple_type(self.expected_type)) else None
            if exp_elems and len(exp_elems) != len(expr.elems):
                exp_elems = None
            elem_types: List[str] = []
            prev_exp = self.expected_type
            for idx_t, e in enumerate(expr.elems):
                self.expected_type = exp_elems[idx_t] if exp_elems else None
                elem_types.append(self.check_expr(e))
            self.expected_type = prev_exp
            return f"({','.join(elem_types)})"

        if isinstance(expr, ArrayRepeatLit):
            prev_exp = self.expected_type
            exp_el = None
            if self.expected_type and _is_array_type(self.expected_type):
                exp_el, exp_n = _split_array_type(self.expected_type)
                if exp_n != expr.count:
                    raise CadlError(
                        f"Fixed array length mismatch: expected {exp_n}, got {expr.count}",
                        expr.filename, expr.line,
                    )
            self.expected_type = exp_el
            vt = self.check_expr(expr.value)
            self.expected_type = prev_exp
            et = exp_el if (exp_el and self.compatible(exp_el, vt)) else vt
            expr.elem_type = et
            expr._inferred_type = f"[{et}; {expr.count}]"
            return expr._inferred_type
        if isinstance(expr, VecLit):
            if self.expected_type and _is_array_type(self.expected_type):
                exp_et, exp_n = _split_array_type(self.expected_type)
                if len(expr.elems) != exp_n:
                    raise CadlError(
                        f"Fixed array literal length mismatch: expected {exp_n} element(s), got {len(expr.elems)}",
                        expr.filename, expr.line,
                    )
                prev_exp = self.expected_type
                for el in expr.elems:
                    self.expected_type = exp_et
                    et = self.check_expr(el)
                    if not self.compatible(exp_et, et):
                        self.expected_type = prev_exp
                        raise CadlError(
                            f"Fixed array element type mismatch: expected '{exp_et}', got '{et}'",
                            expr.filename, expr.line,
                        )
                self.expected_type = prev_exp
                expr.elem_type = exp_et
                expr._is_fixed_array = True
                expr._array_len = exp_n
                expr._inferred_type = self.expected_type
                return self.expected_type
            if not expr.elems:
                if self.expected_type and self.expected_type.startswith("vec<") and self.expected_type.endswith(">"):
                    et = self.expected_type[4:-1]
                    expr.elem_type = et
                    expr._inferred_type = self.expected_type
                    return self.expected_type
                raise CadlError(
                    "Cannot infer element type of empty vector literal '[]'",
                    expr.filename, expr.line,
                    "Add a type annotation (e.g. let v: vec<i32> = []) or use vec<i32>().",
                )
            expected_elem = None
            if self.expected_type and self.expected_type.startswith("vec<") and self.expected_type.endswith(">"):
                expected_elem = self.expected_type[4:-1]
            prev_exp = self.expected_type
            first_t = expected_elem or self.check_expr(expr.elems[0])
            for el in expr.elems:
                self.expected_type = first_t
                et = self.check_expr(el)
                if not self.compatible(first_t, et):
                    self.expected_type = prev_exp
                    raise CadlError(
                        f"Vector literal element type mismatch: expected '{first_t}', got '{et}'",
                        expr.filename, expr.line,
                    )
            self.expected_type = prev_exp
            expr.elem_type = first_t
            expr._inferred_type = f"vec<{first_t}>"
            return expr._inferred_type
        if isinstance(expr, FStrExpr):
            for idx_p, p in enumerate(expr.parts):
                pt = self.check_expr(p)
                if pt not in ("str", "i32", "i64", "f32", "f64", "bool"):
                    raise CadlError(
                        f"Cannot interpolate value of type '{pt}' in string",
                        expr.filename, expr.line,
                        "Supported interpolation types: str, i32, i64, f32, f64, bool.",
                    )
                fspec = expr.fmts[idx_p] if idx_p < len(expr.fmts) else None
                if fspec:
                    kind_ch = fspec[-1]
                    if kind_ch in ("f", "F") and pt not in ("f32", "f64", "i32", "i64"):
                        raise CadlError(f"Format specifier ':{fspec}' requires numeric value, got '{pt}'", expr.filename, expr.line)
                    if kind_ch in ("d", "x", "X") and pt not in ("i32", "i64"):
                        raise CadlError(f"Format specifier ':{fspec}' requires integer value, got '{pt}'", expr.filename, expr.line)
            return "str"

        if isinstance(expr, PoolAlloc):
            if self.arena_depth == 0:
                raise CadlError(
                    f"pool<{expr.struct_name}> must be allocated inside an 'arena' block",
                    expr.filename, expr.line,
                    "Wrap it in: arena mem(1000000) { let items = pool<...>(256) }",
                )
            if expr.struct_name not in self.structs:
                close = difflib.get_close_matches(expr.struct_name, list(self.structs.keys()), n=1)
                hint = f"Did you mean '{close[0]}'?" if close else "Define it with 'struct Name { ... }'."
                raise CadlError(f"Unknown struct '{expr.struct_name}'", expr.filename, expr.line, hint)
            ct = self.check_expr(expr.cap_expr)
            if ct not in ("i32", "i64"):
                raise CadlError(f"pool capacity must be an integer, got '{ct}'", expr.filename, expr.line)
            return f"pool<{expr.struct_name}>"

        if isinstance(expr, ChanAlloc):
            if not self.is_valid_type(expr.elem_type):
                raise CadlError(f"Unknown channel element type '{expr.elem_type}'", expr.filename, expr.line)
            if expr.cap_expr is not None:
                ct = self.check_expr(expr.cap_expr)
                if ct not in ("i32", "i64"):
                    raise CadlError(f"chan<{expr.elem_type}>(cap) capacity must be an integer, got '{ct}'", expr.filename, expr.line)
            return f"chan<{expr.elem_type}>"
        if isinstance(expr, SpawnExpr):
            exp_ret = None
            if self.expected_type and self.expected_type.startswith("Task<") and self.expected_type.endswith(">"):
                exp_ret = self.expected_type[5:-1]
            saved_fn = self.current_fn
            saved_inf = getattr(self, "_spawn_inferred_ret", None)
            self._spawn_inferred_ret = None
            self.current_fn = FnDecl("spawn", [], exp_ret if exp_ret is not None else "__infer__", expr.body, expr.filename, expr.line)
            self.scopes.append({})
            for s in expr.body:
                self.check_stmt(s)
            self.scopes.pop()
            inferred_ret = exp_ret if exp_ret is not None else (self._spawn_inferred_ret or "void")
            self.current_fn = saved_fn
            self._spawn_inferred_ret = saved_inf
            expr._task_ret = inferred_ret
            expr._inferred_type = f"Task<{inferred_ret}>"
            return f"Task<{inferred_ret}>"
        if isinstance(expr, MethodCall):
            ot = self.check_expr(expr.obj)
            if ot.startswith("chan<") and ot.endswith(">"):
                et = ot[5:-1]
                if expr.method == "send":
                    if len(expr.args) != 1 or expr.named_args:
                        raise CadlError(f"chan<{et}>.send() expects 1 argument", expr.filename, expr.line)
                    prev_exp = self.expected_type
                    self.expected_type = et
                    at0 = self.check_expr(expr.args[0])
                    self.expected_type = prev_exp
                    if not self.compatible(et, at0):
                        raise CadlError(f"chan<{et}>.send() expects '{et}', got '{at0}'", expr.filename, expr.line)
                    return "bool"
                if expr.method in ("recv", "try_recv"):
                    if len(expr.args) != 0 or expr.named_args:
                        raise CadlError(f"chan<{et}>.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    res_t = f"Option<{et}>"
                    expr._inferred_type = res_t
                    return res_t
                if expr.method in ("close", "free"):
                    if len(expr.args) != 0 or expr.named_args:
                        raise CadlError(f"chan<{et}>.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    return "void"
                if expr.method == "len":
                    if len(expr.args) != 0 or expr.named_args:
                        raise CadlError(f"chan<{et}>.len() takes 0 arguments", expr.filename, expr.line)
                    return "i32"
                if expr.method == "is_closed":
                    if len(expr.args) != 0 or expr.named_args:
                        raise CadlError(f"chan<{et}>.is_closed() takes 0 arguments", expr.filename, expr.line)
                    return "bool"
                raise CadlError(
                    f"chan<{et}> has no method '{expr.method}'",
                    expr.filename, expr.line,
                    "Available chan methods: send(val), recv(), try_recv(), close(), len(), is_closed(), free().",
                )
            if ot.startswith("Task<") and ot.endswith(">"):
                et = ot[5:-1]
                if expr.method in ("join", "await"):
                    if len(expr.args) != 0 or expr.named_args:
                        raise CadlError(f"Task<{et}>.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    expr._inferred_type = et
                    return et
                if expr.method == "is_done":
                    if len(expr.args) != 0 or expr.named_args:
                        raise CadlError(f"Task<{et}>.is_done() takes 0 arguments", expr.filename, expr.line)
                    return "bool"
                raise CadlError(
                    f"Task<{et}> has no method '{expr.method}'",
                    expr.filename, expr.line,
                    "Available Task methods: join(), await(), is_done().",
                )
            if ot.startswith("vec<") and ot.endswith(">") and expr.method == "push":
                et = ot[4:-1]
                if len(expr.args) != 1:
                    raise CadlError(f"vec<{et}>.push() expects 1 argument, got {len(expr.args)}", expr.filename, expr.line)
                prev_exp = self.expected_type
                self.expected_type = et
                at0 = self.check_expr(expr.args[0])
                self.expected_type = prev_exp
                if not self.compatible(et, at0):
                    raise CadlError(f"vec<{et}>.push() expects '{et}', got '{at0}'", expr.filename, expr.line)
                return "void"
            if _is_dyn_type(ot):
                tname = _dyn_trait_name(ot)
                tdecl = self.traits.get(tname)
                if not tdecl:
                    raise CadlError(f"Unknown interface/trait '{tname}'", expr.filename, expr.line)
                tm_match = None
                for tm in tdecl.methods:
                    if tm.name == expr.method:
                        tm_match = tm
                        break
                if not tm_match:
                    raise CadlError(f"Interface/trait '{tname}' has no method '{expr.method}'", expr.filename, expr.line)
                if not tm_match.params or tm_match.params[0].name != "self":
                    raise CadlError(f"Cannot call static method '{tname}::{expr.method}' dynamically on 'dyn {tname}'", expr.filename, expr.line)
                call_params = tm_match.params[1:]
                resolved_args = _resolve_call_args(call_params, expr.args, expr.named_args, f"Method 'dyn {tname}.{expr.method}()'", expr.filename, expr.line)
                prev_exp = self.expected_type
                for idx_a, (a, p) in enumerate(zip(resolved_args, call_params), 1):
                    self.expected_type = p.type_name
                    at = self.check_expr(a)
                    if not self.compatible(p.type_name, at):
                        self.expected_type = prev_exp
                        raise CadlError(f"Arg {idx_a} of 'dyn {tname}.{expr.method}()' expects '{p.type_name}', got '{at}'", expr.filename, expr.line)
                self.expected_type = prev_exp
                expr._inferred_type = tm_match.ret_type
                return tm_match.ret_type
            if (ot, expr.method) in self.methods:
                mfn = self.methods[(ot, expr.method)]
                if not mfn.params or mfn.params[0].name != "self":
                    raise CadlError(
                        f"'{ot}::{expr.method}' is an associated function (no 'self' parameter)",
                        expr.filename, expr.line,
                        f"Call it as '{ot}::{expr.method}(...)' instead.",
                    )
                exp_params = mfn.params[1:]
                resolved_args = _resolve_call_args(exp_params, expr.args, expr.named_args, f"Method '{ot}.{expr.method}()'", expr.filename, expr.line)
                prev_exp = self.expected_type
                for idx_a, (a, p) in enumerate(zip(resolved_args, exp_params), 1):
                    exp_t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                    self.expected_type = exp_t
                    got_t = self.check_expr(a)
                    if not self.compatible(exp_t, got_t):
                        self.expected_type = prev_exp
                        raise CadlError(
                            f"Argument {idx_a} ('{p.name}') of '{ot}.{expr.method}()' expects '{exp_t}', got '{got_t}'",
                            expr.filename, expr.line,
                        )
                self.expected_type = prev_exp
                expr._inferred_type = mfn.ret_type
                return mfn.ret_type
            if ot in self.structs:
                for fn_f, ft_f in self.structs[ot].fields:
                    if fn_f == expr.method and _is_fn_type(ft_f):
                        ep, er = _split_fn_type(ft_f)
                        if len(expr.args) != len(ep):
                            raise CadlError(f"Field '{ot}.{expr.method}' expects {len(ep)} arg(s), got {len(expr.args)}", expr.filename, expr.line)
                        prev_exp = self.expected_type
                        for idx_a, (a, pt) in enumerate(zip(expr.args, ep), 1):
                            self.expected_type = pt
                            at = self.check_expr(a)
                            if not self.compatible(pt, at):
                                raise CadlError(f"Arg {idx_a} of '{ot}.{expr.method}()' expects '{pt}', got '{at}'", expr.filename, expr.line)
                        self.expected_type = prev_exp
                        expr._inferred_type = er
                        return er
            if ot.startswith("vec<") and ot.endswith(">") and expr.method in ("filter", "map", "par_map", "any", "all", "find", "count", "fold", "for_each", "sort_by"):
                et = ot[4:-1]
                def _resolve_closure_arg(arg_node, expected_param_types: List[str], method_name: str):
                    if isinstance(arg_node, Ident) and arg_node.name in self.closures:
                        cl_node, cl_ptypes, _ = self.closures[arg_node.name]
                        if len(cl_ptypes) != len(expected_param_types):
                            raise CadlError(
                                f"vec<{et}>.{method_name}() expects closure with {len(expected_param_types)} param(s), got {len(cl_ptypes)}",
                                expr.filename, expr.line,
                            )
                        return cl_node
                    if not isinstance(arg_node, ClosureExpr):
                        raise CadlError(
                            f"vec<{et}>.{method_name}() expects a closure (e.g. |x| ...)",
                            expr.filename, expr.line,
                        )
                    if len(arg_node.params) != len(expected_param_types):
                        raise CadlError(
                            f"vec<{et}>.{method_name}() closure expects {len(expected_param_types)} param(s), got {len(arg_node.params)}",
                            arg_node.filename, arg_node.line,
                        )
                    return arg_node

                def _check_closure_with(cl: ClosureExpr, param_types: List[str]) -> str:
                    cl_scope: Dict[str, str] = {}
                    for (pn, pt), inf_t in zip(cl.params, param_types):
                        if pt and not self.compatible(pt, inf_t):
                            raise CadlError(
                                f"Closure parameter '{pn}' annotated as '{pt}', expected '{inf_t}'",
                                cl.filename, cl.line,
                            )
                        cl_scope[pn] = pt or inf_t
                    self.scopes.append(cl_scope)
                    if cl.is_block:
                        for s in cl.body:
                            self.check_stmt(s)
                        rt = "void"
                    else:
                        rt = self.check_expr(cl.body)
                    self.scopes.pop()
                    return rt

                if expr.method in ("filter", "any", "all", "find", "count"):
                    if len(expr.args) != 1:
                        raise CadlError(f"vec<{et}>.{expr.method}() expects 1 closure argument", expr.filename, expr.line)
                    cl = _resolve_closure_arg(expr.args[0], [et], expr.method)
                    rt = _check_closure_with(cl, [et])
                    if rt != "bool":
                        raise CadlError(
                            f"vec<{et}>.{expr.method}() predicate must return 'bool', got '{rt}'",
                            cl.filename, cl.line,
                        )
                    if expr.method == "filter":
                        res_t = f"vec<{et}>"
                    elif expr.method in ("any", "all"):
                        res_t = "bool"
                    elif expr.method == "find":
                        res_t = f"Option<{et}>"
                    else:
                        res_t = "i32"
                    expr._inferred_type = res_t
                    return res_t

                if expr.method in ("map", "par_map"):
                    if len(expr.args) != 1:
                        raise CadlError(f"vec<{et}>.{expr.method}() expects 1 closure argument", expr.filename, expr.line)
                    cl = _resolve_closure_arg(expr.args[0], [et], expr.method)
                    rt = _check_closure_with(cl, [et])
                    if rt == "void":
                        raise CadlError(f"vec.{expr.method}() closure cannot return 'void'", cl.filename, cl.line)
                    res_t = f"vec<{rt}>"
                    expr._inferred_type = res_t
                    return res_t

                if expr.method == "fold":
                    if len(expr.args) != 2:
                        raise CadlError(f"vec<{et}>.fold(init, |acc, x| ...) expects 2 arguments", expr.filename, expr.line)
                    init_t = self.check_expr(expr.args[0])
                    cl = _resolve_closure_arg(expr.args[1], [init_t, et], "fold")
                    rt = _check_closure_with(cl, [init_t, et])
                    if not self.compatible(init_t, rt):
                        raise CadlError(
                            f"vec<{et}>.fold() closure must return '{init_t}', got '{rt}'",
                            cl.filename, cl.line,
                        )
                    expr._inferred_type = init_t
                    return init_t

                if expr.method == "for_each":
                    if len(expr.args) != 1:
                        raise CadlError(f"vec<{et}>.for_each() expects 1 closure argument", expr.filename, expr.line)
                    cl = _resolve_closure_arg(expr.args[0], [et], "for_each")
                    _check_closure_with(cl, [et])
                    expr._inferred_type = "void"
                    return "void"

                if expr.method == "sort_by":
                    if len(expr.args) != 1:
                        raise CadlError(f"vec<{et}>.sort_by() expects 1 comparator closure |a, b| ...", expr.filename, expr.line)
                    cl = _resolve_closure_arg(expr.args[0], [et, et], "sort_by")
                    rt = _check_closure_with(cl, [et, et])
                    if rt not in ("bool", "i32"):
                        raise CadlError(
                            f"vec<{et}>.sort_by() comparator must return 'bool' (a < b) or 'i32' (a - b), got '{rt}'",
                            cl.filename, cl.line,
                        )
                    expr._cmp_ret_type = rt
                    expr._inferred_type = "void"
                    return "void"

            arg_types = [self.check_expr(a) for a in expr.args]
            if ot.startswith("pool<") and ot.endswith(">"):
                sname = ot[5:-1]
                ht = f"handle<{sname}>"
                if expr.method == "spawn":
                    if len(arg_types) != 0:
                        raise CadlError(f"pool<{sname}>.spawn() takes 0 arguments", expr.filename, expr.line)
                    return ht
                if expr.method == "despawn":
                    if len(arg_types) != 1 or arg_types[0] != ht:
                        raise CadlError(
                            f"pool<{sname}>.despawn() expects 1 argument of type '{ht}'",
                            expr.filename, expr.line,
                        )
                    return "void"
                if expr.method == "alive":
                    if len(arg_types) != 1 or arg_types[0] != ht:
                        raise CadlError(
                            f"pool<{sname}>.alive() expects 1 argument of type '{ht}'",
                            expr.filename, expr.line,
                        )
                    return "bool"
                raise CadlError(
                    f"pool<{sname}> has no method '{expr.method}'",
                    expr.filename, expr.line,
                    "Available pool methods: spawn(), despawn(handle), alive(handle).",
                )
            if ot.startswith("vec<") and ot.endswith(">"):
                et = ot[4:-1]
                if expr.method == "push":
                    if len(arg_types) != 1 or not self.compatible(et, arg_types[0]):
                        raise CadlError(f"vec<{et}>.push() expects 1 argument of type '{et}'", expr.filename, expr.line)
                    return "void"
                if expr.method == "pop":
                    if len(arg_types) != 0:
                        raise CadlError(f"vec<{et}>.pop() takes 0 arguments", expr.filename, expr.line)
                    return et
                if expr.method in ("clear", "free"):
                    if len(arg_types) != 0:
                        raise CadlError(f"vec<{et}>.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    return "void"
                raise CadlError(
                    f"vec<{et}> has no method '{expr.method}'",
                    expr.filename, expr.line,
                    "Available vec methods: push(val), pop(), clear(), free(), filter, map, any, all, find, count, fold, for_each, sort_by.",
                )
            if ot.startswith("map<") and ot.endswith(">"):
                kt, vt = ot[4:-1].split(",", 1)
                if expr.method == "set":
                    if len(arg_types) != 2 or arg_types[0] != kt or not self.compatible(vt, arg_types[1]):
                        raise CadlError(f"map<{kt}, {vt}>.set() expects ({kt}, {vt})", expr.filename, expr.line)
                    return "void"
                if expr.method == "get":
                    if len(arg_types) != 1 or arg_types[0] != kt:
                        raise CadlError(f"map<{kt}, {vt}>.get() expects 1 argument of type '{kt}'", expr.filename, expr.line)
                    return vt
                if expr.method in ("has", "del"):
                    if len(arg_types) != 1 or arg_types[0] != kt:
                        raise CadlError(f"map<{kt}, {vt}>.{expr.method}() expects 1 argument of type '{kt}'", expr.filename, expr.line)
                    return "bool"
                if expr.method in ("clear", "free"):
                    if len(arg_types) != 0:
                        raise CadlError(f"map<{kt}, {vt}>.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    return "void"
                raise CadlError(
                    f"map<{kt}, {vt}> has no method '{expr.method}'",
                    expr.filename, expr.line,
                    "Available map methods: set(k, v), get(k), has(k), del(k), clear(), free().",
                )
            if ot.startswith("Option<") and ot.endswith(">"):
                inner_t = ot[7:-1]
                if expr.method in ("is_some", "is_none"):
                    if len(arg_types) != 0:
                        raise CadlError(f"{ot}.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    return "bool"
                if expr.method == "unwrap":
                    if len(arg_types) != 0:
                        raise CadlError(f"{ot}.unwrap() takes 0 arguments", expr.filename, expr.line)
                    return inner_t
                if expr.method == "unwrap_or":
                    if len(arg_types) != 1 or not self.compatible(inner_t, arg_types[0]):
                        raise CadlError(f"{ot}.unwrap_or() expects 1 argument of type '{inner_t}'", expr.filename, expr.line)
                    return inner_t
                raise CadlError(
                    f"{ot} has no method '.{expr.method}()'",
                    expr.filename, expr.line,
                    "Available Option methods: is_some(), is_none(), unwrap(), unwrap_or(default).",
                )
            if ot.startswith("Result<") and ot.endswith(">"):
                ok_t, err_t = _split_top_level_args(ot[7:-1])
                if expr.method in ("is_ok", "is_err"):
                    if len(arg_types) != 0:
                        raise CadlError(f"{ot}.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    return "bool"
                if expr.method == "unwrap":
                    if len(arg_types) != 0:
                        raise CadlError(f"{ot}.unwrap() takes 0 arguments", expr.filename, expr.line)
                    return ok_t
                if expr.method == "unwrap_or":
                    if len(arg_types) != 1 or not self.compatible(ok_t, arg_types[0]):
                        raise CadlError(f"{ot}.unwrap_or() expects 1 argument of type '{ok_t}'", expr.filename, expr.line)
                    return ok_t
                if expr.method == "unwrap_err":
                    if len(arg_types) != 0:
                        raise CadlError(f"{ot}.unwrap_err() takes 0 arguments", expr.filename, expr.line)
                    return err_t
                raise CadlError(
                    f"{ot} has no method '.{expr.method}()'",
                    expr.filename, expr.line,
                    "Available Result methods: is_ok(), is_err(), unwrap(), unwrap_or(default), unwrap_err().",
                )
            if ot.startswith("Option<") and ot.endswith(">"):
                if expr.method in ("is_some", "is_none"): return "bool"
                return ot[7:-1]
            if ot.startswith("Result<") and ot.endswith(">"):
                ok_t, err_t = _split_top_level_args(ot[7:-1])
                if expr.method in ("is_ok", "is_err"): return "bool"
                if expr.method == "unwrap_err": return err_t
                return ok_t
            if (ot, expr.method) in self.methods:
                mfn = self.methods[(ot, expr.method)]
                if not mfn.params or mfn.params[0].name != "self":
                    raise CadlError(
                        f"'{ot}::{expr.method}' is an associated function (no 'self' parameter)",
                        expr.filename, expr.line,
                        f"Call it as '{ot}::{expr.method}(...)' instead.",
                    )
                exp_params = mfn.params[1:]
                if len(arg_types) != len(exp_params):
                    raise CadlError(
                        f"Method '{ot}.{expr.method}()' expects {len(exp_params)} argument(s), got {len(arg_types)}",
                        expr.filename, expr.line,
                    )
                for idx, (got_t, p) in enumerate(zip(arg_types, exp_params)):
                    exp_t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                    if not self.compatible(exp_t, got_t):
                        raise CadlError(
                            f"Argument {idx+1} of '{ot}.{expr.method}()' expects '{exp_t}', got '{got_t}'",
                            expr.filename, expr.line,
                        )
                return mfn.ret_type
            raise CadlError(f"Type '{ot}' has no method '.{expr.method}()'", expr.filename, expr.line)

        if isinstance(expr, SoaAlloc):
            if self.arena_depth == 0:
                raise CadlError(
                    f"soa<{expr.struct_name}> must be allocated inside an 'arena' block",
                    expr.filename, expr.line,
                    "Wrap it in: arena mem(4000000) { let items = soa<...>(count) }",
                )
            if expr.struct_name not in self.structs:
                close = difflib.get_close_matches(expr.struct_name, list(self.structs.keys()), n=1)
                hint = f"Did you mean '{close[0]}'?" if close else "Define it with 'struct Name { ... }'."
                raise CadlError(f"Unknown struct '{expr.struct_name}'", expr.filename, expr.line, hint)
            ct = self.check_expr(expr.count_expr)
            if ct not in ("i32", "i64"):
                raise CadlError(f"soa count must be an integer, got '{ct}'", expr.filename, expr.line)
            return f"soa<{expr.struct_name}>"

        if isinstance(expr, UnaryOp):
            t = self.check_expr(expr.expr)
            if expr.op == "!" and t != "bool":
                raise CadlError(f"Operator '!' requires 'bool', got '{t}'", expr.filename, expr.line)
            if expr.op == "~" and t not in ("i32", "i64"):
                raise CadlError(f"Bitwise '~' requires an integer, got '{t}'", expr.filename, expr.line)
            if expr.op == "-" and t not in NUMERIC_TYPES:
                if (t, "neg") in self.methods:
                    mfn = self.methods[(t, "neg")]
                    if len(mfn.params) != 1:
                        raise CadlError(f"Operator method '{t}.neg()' must take only 'self'", expr.filename, expr.line)
                    expr._op_ret = mfn.ret_type
                    return mfn.ret_type
                raise CadlError(f"Unary '-' requires a number or 'impl Neg for {t}', got '{t}'", expr.filename, expr.line)
            return t

        if isinstance(expr, BinOp):
            lt = self.check_expr(expr.left)
            rt = self.check_expr(expr.right)
            if expr.op in ("&&", "||"):
                if lt != "bool" or rt != "bool":
                    raise CadlError(f"Operator '{expr.op}' requires 'bool', got '{lt}' and '{rt}'", expr.filename, expr.line)
                return "bool"
            if expr.op in ("&", "|", "^", "<<", ">>"):
                if lt not in ("i32", "i64") or rt not in ("i32", "i64"):
                    raise CadlError(f"Bitwise operator '{expr.op}' requires integers, got '{lt}' and '{rt}'", expr.filename, expr.line)
                return "i64" if "i64" in (lt, rt) else "i32"
            if lt not in NUMERIC_TYPES and not (lt == "str" and rt == "str" and expr.op in ("+", "==", "!=")):
                mname = _BINOP_METHOD.get(expr.op)
                if mname and (lt, mname) in self.methods:
                    mfn = self.methods[(lt, mname)]
                    if len(mfn.params) != 2 or not self.compatible(mfn.params[1].type_name, rt):
                        exp_r = mfn.params[1].type_name if len(mfn.params) == 2 else "?"
                        raise CadlError(f"Operator '{expr.op}' on '{lt}' expects rhs of type '{exp_r}', got '{rt}'", expr.filename, expr.line)
                    if expr.op in ("==", "!="):
                        if mfn.ret_type != "bool":
                            raise CadlError(f"Operator method '{lt}.eq()' must return 'bool', got '{mfn.ret_type}'", expr.filename, expr.line)
                        expr._op_ret = "bool"
                        return "bool"
                    if expr.op in ("<", "<=", ">", ">="):
                        if mfn.ret_type != "i32":
                            raise CadlError(f"Operator method '{lt}.cmp()' must return 'i32', got '{mfn.ret_type}'", expr.filename, expr.line)
                        expr._op_ret = "bool"
                        return "bool"
                    expr._op_ret = mfn.ret_type
                    return mfn.ret_type
            if expr.op in ("==", "!=", "<", "<=", ">", ">="):
                if not self.compatible(lt, rt) and not (lt in NUMERIC_TYPES and rt in NUMERIC_TYPES):
                    raise CadlError(f"Cannot compare '{lt}' with '{rt}'", expr.filename, expr.line)
                return "bool"
            if expr.op == "+" and lt == "str" and rt == "str":
                return "str"
            if lt not in NUMERIC_TYPES or rt not in NUMERIC_TYPES:
                raise CadlError(f"Operator '{expr.op}' requires numbers or an operator interface impl, got '{lt}' and '{rt}'", expr.filename, expr.line)
            if "f64" in (lt, rt):
                return "f64"
            if "f32" in (lt, rt):
                return "f32"
            if "i64" in (lt, rt):
                return "i64"
            return lt

        if isinstance(expr, FieldAccess):
            ot = self.check_expr(expr.obj)
            if _is_tuple_type(ot):
                elems = _split_tuple_types(ot)
                if not expr.field.isdigit():
                    raise CadlError(
                        f"Tuple '{ot}' elements must be accessed by integer index (e.g. '.0', '.1'), got '.{expr.field}'",
                        expr.filename, expr.line,
                    )
                idx_t = int(expr.field)
                if idx_t < 0 or idx_t >= len(elems):
                    raise CadlError(
                        f"Tuple '{ot}' index '.{idx_t}' out of bounds (length is {len(elems)})",
                        expr.filename, expr.line,
                    )
                return elems[idx_t]
            if ot.startswith("map<") and ot.endswith(">"):
                if expr.field in ("len", "cap"):
                    return "i32"
                raise CadlError(
                    f"map has no field '.{expr.field}'",
                    expr.filename, expr.line,
                    "Available fields: len, cap. Use m.get(key) or m[key] to read values.",
                )
            if ot.startswith("vec<") and ot.endswith(">"):
                if expr.field in ("len", "cap"):
                    return "i32"
                raise CadlError(
                    f"vec has no field '.{expr.field}'",
                    expr.filename, expr.line,
                    "Available fields: len, cap. Use v[i] to access elements.",
                )
            if ot.startswith("pool<") and ot.endswith(">"):
                if expr.field in ("count", "cap"):
                    return "i32"
                raise CadlError(
                    f"pool has no field '.{expr.field}'",
                    expr.filename, expr.line,
                    "Available fields: count, cap. Use pool[handle].field to access an entity.",
                )
            if ot.startswith("handle<") and ot.endswith(">"):
                if expr.field in ("idx", "gen"):
                    return "i32"
                raise CadlError(
                    f"handle has no field '.{expr.field}'",
                    expr.filename, expr.line,
                    "Available handle fields: idx, gen. Access entity fields via pool[handle].field.",
                )
            if _is_array_type(ot):
                if expr.field == "len":
                    return "i32"
                raise CadlError(f"Fixed array '{ot}' has no field '.{expr.field}' (only '.len' is supported)", expr.filename, expr.line)
            if ot.startswith("soa<") and ot.endswith(">"):
                if expr.field == "len":
                    return "i32"
                sname = ot[4:-1]
                sdecl = self.structs[sname]
                for fn, ft in sdecl.fields:
                    if fn == expr.field:
                        return f"ptr<{ft}>"
                avail = ", ".join(fn for fn, _ in sdecl.fields)
                raise CadlError(f"soa<{sname}> has no field '{expr.field}'", expr.filename, expr.line, f"Available: len, {avail}")
            if ot in self.structs:
                sdecl = self.structs[ot]
                for fn, ft in sdecl.fields:
                    if fn == expr.field:
                        return ft
                avail = ", ".join(fn for fn, _ in sdecl.fields)
                raise CadlError(f"Struct '{ot}' has no field '{expr.field}'", expr.filename, expr.line, f"Available: {avail}")
            raise CadlError(f"Cannot access '.{expr.field}' on type '{ot}'", expr.filename, expr.line)

        if isinstance(expr, IndexAccess):
            ot = self.check_expr(expr.obj)
            it = self.check_expr(expr.index)
            if ot.startswith("map<") and ot.endswith(">"):
                kt, vt = ot[4:-1].split(",", 1)
                if it != kt:
                    raise CadlError(f"Indexing '{ot}' requires '{kt}', got '{it}'", expr.filename, expr.line)
                return vt
            if ot.startswith("pool<") and ot.endswith(">"):
                sname = ot[5:-1]
                expected_h = f"handle<{sname}>"
                if it != expected_h:
                    raise CadlError(
                        f"Indexing '{ot}' requires '{expected_h}', got '{it}'",
                        expr.filename, expr.line,
                        "Pools are indexed safely with generational handles from pool.spawn().",
                    )
                return sname
            if it not in ("i32", "i64"):
                raise CadlError(f"Index must be integer, got '{it}'", expr.filename, expr.line)
            if _is_array_type(ot):
                return _split_array_type(ot)[0]
            if ot.startswith("vec<") and ot.endswith(">"):
                return ot[4:-1]
            if ot.startswith("ptr<") and ot.endswith(">"):
                return ot[4:-1]
            raise CadlError(f"Type '{ot}' cannot be indexed", expr.filename, expr.line)

        if isinstance(expr, CallExpr):
            if expr.callee == "Some":
                if len(expr.args) != 1:
                    raise CadlError("Some(val) expects 1 argument", expr.filename, expr.line)
                exp = self.expected_type or ""
                prev_exp = self.expected_type
                if exp.startswith("Option<") and exp.endswith(">"):
                    self.expected_type = exp[7:-1]
                vt = self.check_expr(expr.args[0])
                self.expected_type = prev_exp
                if exp.startswith("Option<") and exp.endswith(">") and self.compatible(exp[7:-1], vt):
                    return exp
                return f"Option<{vt}>"
            if expr.callee == "Ok":
                if len(expr.args) != 1:
                    raise CadlError("Ok(val) expects 1 argument", expr.filename, expr.line)
                exp = self.expected_type or ""
                prev_exp = self.expected_type
                if exp.startswith("Result<") and exp.endswith(">"):
                    ok_t, _ = _split_top_level_args(exp[7:-1])
                    self.expected_type = ok_t
                vt = self.check_expr(expr.args[0])
                self.expected_type = prev_exp
                if exp.startswith("Result<") and exp.endswith(">"):
                    ok_t, _ = _split_top_level_args(exp[7:-1])
                    if not self.compatible(ok_t, vt):
                        raise CadlError(f"Ok(...) expects '{ok_t}', got '{vt}'", expr.filename, expr.line)
                    return exp
                raise CadlError(
                    "Cannot infer error type of 'Ok(...)'",
                    expr.filename, expr.line,
                    "Return it from a '-> Result<T, E>' function, annotate 'let r: Result<T, E> = Ok(...)', or use 'Result<T, E>::Ok(...)'.",
                )
            if expr.callee == "Err":
                if len(expr.args) != 1:
                    raise CadlError("Err(err) expects 1 argument", expr.filename, expr.line)
                exp = self.expected_type or ""
                prev_exp = self.expected_type
                if exp.startswith("Result<") and exp.endswith(">"):
                    _, err_t = _split_top_level_args(exp[7:-1])
                    self.expected_type = err_t
                et = self.check_expr(expr.args[0])
                self.expected_type = prev_exp
                if exp.startswith("Result<") and exp.endswith(">"):
                    _, err_t = _split_top_level_args(exp[7:-1])
                    if not self.compatible(err_t, et):
                        raise CadlError(f"Err(...) expects '{err_t}', got '{et}'", expr.filename, expr.line)
                    return exp
                raise CadlError(
                    "Cannot infer ok type of 'Err(...)'",
                    expr.filename, expr.line,
                    "Return it from a '-> Result<T, E>' function, annotate 'let r: Result<T, E> = Err(...)', or use 'Result<T, E>::Err(...)'.",
                )
            if expr.callee == "thread_spawn":
                if len(expr.args) != 2:
                    raise CadlError("Built-in 'thread_spawn' expects 2 args: (fn_name, arg: i32)", expr.filename, expr.line)
                fn_arg, val_arg = expr.args[0], expr.args[1]
                if not isinstance(fn_arg, Ident) or fn_arg.name not in self.funcs:
                    raise CadlError("First arg of 'thread_spawn' must be a declared function name", expr.filename, expr.line)
                fdecl = self.funcs[fn_arg.name]
                if len(fdecl.params) != 1 or fdecl.params[0].type_name != "i32" or fdecl.ret_type != "void":
                    raise CadlError(f"Thread worker '{fn_arg.name}' must have signature fn {fn_arg.name}(arg: i32)", expr.filename, expr.line)
                vt = self.check_expr(val_arg)
                if not self.compatible("i32", vt):
                    raise CadlError(f"Second arg of 'thread_spawn' expects 'i32', got '{vt}'", expr.filename, expr.line)
                return "i32"
            var_fn_t = self.lookup_var(expr.callee)
            if var_fn_t and _is_fn_type(var_fn_t):
                ep, er = _split_fn_type(var_fn_t)
                if len(expr.args) != len(ep):
                    raise CadlError(f"Function '{expr.callee}' expects {len(ep)} arg(s), got {len(expr.args)}", expr.filename, expr.line)
                prev_exp = self.expected_type
                for idx_a, (a, pt) in enumerate(zip(expr.args, ep), 1):
                    self.expected_type = pt
                    at = self.check_expr(a)
                    if not self.compatible(pt, at):
                        raise CadlError(f"Arg {idx_a} of '{expr.callee}' expects '{pt}', got '{at}'", expr.filename, expr.line)
                self.expected_type = prev_exp
                return er

            if expr.callee in self.funcs:
                fdecl = self.funcs[expr.callee]
                resolved_args = _resolve_call_args(fdecl.params, expr.args, expr.named_args, f"Function '{expr.callee}'", expr.filename, expr.line)
                prev_exp = self.expected_type
                for idx, (p, a) in enumerate(zip(fdecl.params, resolved_args), 1):
                    exp_t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                    self.expected_type = exp_t
                    act_t = self.check_expr(a)
                    if not self.compatible(exp_t, act_t):
                        self.expected_type = prev_exp
                        raise CadlError(f"Arg {idx} ('{p.name}') of '{expr.callee}' expects '{exp_t}', got '{act_t}'", expr.filename, expr.line)
                self.expected_type = prev_exp
                return fdecl.ret_type

            arg_types = [self.check_expr(a) for a in expr.args]
            if expr.callee in BUILTIN_SIGS:
                param_types, ret_t = BUILTIN_SIGS[expr.callee]
                if param_types is not None:
                    if len(arg_types) != len(param_types):
                        raise CadlError(f"Built-in '{expr.callee}' expects {len(param_types)} arg(s), got {len(arg_types)}", expr.filename, expr.line)
                    for idx, (exp_t, act_t) in enumerate(zip(param_types, arg_types), 1):
                        if not self.compatible(exp_t, act_t):
                            raise CadlError(f"Arg {idx} of '{expr.callee}' expects '{exp_t}', got '{act_t}'", expr.filename, expr.line)
                return ret_t

            if expr.callee in self.externs:
                ex = self.externs[expr.callee]
                if len(arg_types) != len(ex.params):
                    raise CadlError(f"Extern fn '{expr.callee}' expects {len(ex.params)} arg(s), got {len(arg_types)}", expr.filename, expr.line)
                for idx, (p, act_t) in enumerate(zip(ex.params, arg_types), 1):
                    exp_t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                    if not self.compatible(exp_t, act_t):
                        raise CadlError(f"Arg {idx} ('{p.name}') of extern '{expr.callee}' expects '{exp_t}', got '{act_t}'", expr.filename, expr.line)
                return ex.ret_type

            if expr.callee in self.closures:
                cl_node, cl_ptypes, cl_ret = self.closures[expr.callee]
                if len(arg_types) != len(cl_ptypes):
                    raise CadlError(f"Closure '{expr.callee}' expects {len(cl_ptypes)} arg(s), got {len(arg_types)}", expr.filename, expr.line)
                for idx, (exp_t, act_t) in enumerate(zip(cl_ptypes, arg_types), 1):
                    if not self.compatible(exp_t, act_t):
                        raise CadlError(f"Arg {idx} of closure '{expr.callee}' expects '{exp_t}', got '{act_t}'", expr.filename, expr.line)
                return cl_ret

            if expr.callee in self.funcs:
                fdecl = self.funcs[expr.callee]
                if len(arg_types) != len(fdecl.params):
                    raise CadlError(f"Function '{expr.callee}' expects {len(fdecl.params)} arg(s), got {len(arg_types)}", expr.filename, expr.line)
                for idx, (p, act_t) in enumerate(zip(fdecl.params, arg_types), 1):
                    exp_t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                    if not self.compatible(exp_t, act_t):
                        raise CadlError(f"Arg {idx} ('{p.name}') of '{expr.callee}' expects '{exp_t}', got '{act_t}'", expr.filename, expr.line)
                return fdecl.ret_type

            all_fns = list(BUILTIN_SIGS.keys()) + list(self.externs.keys()) + list(self.funcs.keys())
            close = difflib.get_close_matches(expr.callee, all_fns, n=1)
            hint = f"Did you mean '{close[0]}'?" if close else "Check spelling, import a module, or declare it in extern \"C\"."
            raise CadlError(f"Undefined function '{expr.callee}'", expr.filename, expr.line, hint)

        return "i32"


# =====================================================================
# C99 Codegen
# =====================================================================

TYPE_MAP = {
    "i32": "int32_t",
    "i64": "int64_t",
    "f32": "float",
    "f64": "double",
    "bool": "bool",
    "str": "const char*",
    "ptr": "void*",
    "void": "void",
}

# Standard C/math symbols already declared by included headers
ALREADY_DECLARED_C = {"sinf", "cosf", "tanf", "sqrtf", "fabsf", "atan2f", "powf", "puts"}


# =====================================================================
# CADL v10.1.0: Zero-Friction Compile-Time Ownership & Memory Safety
# =====================================================================
class OwnershipChecker:
    """
    Flow-sensitive compile-time ownership, move, use-after-free, double-free,
    double-join, and send-after-close checker with zero lifetime annotations.
    """

    def __init__(self, tc: TypeChecker):
        self.tc = tc
        self.structs = tc.structs
        self.funcs = tc.funcs
        self._owned_cache: Dict[str, bool] = {}

    def is_owned_type(self, t: str, _visiting: Optional[Set[str]] = None) -> bool:
        if not t:
            return False
        t = t.strip()
        if t in self._owned_cache:
            return self._owned_cache[t]
        if (
            t.startswith("vec<")
            or t.startswith("map<")
            or t.startswith("pool<")
            or t.startswith("soa<")
            or t.startswith("Task<")
        ):
            self._owned_cache[t] = True
            return True
        if t.startswith("[") and ";" in t and t.endswith("]"):
            inner = t[1:-1].rsplit(";", 1)[0].strip()
            res = self.is_owned_type(inner, _visiting)
            self._owned_cache[t] = res
            return res
        base = t.split("<", 1)[0].strip()
        if base in self.structs:
            vis = set(_visiting) if _visiting else set()
            if base in vis:
                return False
            vis.add(base)
            sdecl = self.structs[base]
            res = any(self.is_owned_type(ft, vis) for _, ft in sdecl.fields)
            self._owned_cache[t] = res
            return res
        self._owned_cache[t] = False
        return False

    def is_chan_type(self, t: str) -> bool:
        return bool(t and t.strip().startswith("chan<"))

    def is_task_type(self, t: str) -> bool:
        return bool(t and t.strip().startswith("Task<"))

    def check_program(self):
        for fn in self.tc.funcs.values():
            if not getattr(fn, "type_params", None):
                self.check_fn(fn)

    def _clone_env(self, env: Dict[str, Tuple[str, str, int, str]]) -> Dict[str, Tuple[str, str, int, str]]:
        return dict(env)

    def _merge_envs(
        self,
        base: Dict[str, Tuple[str, str, int, str]],
        b1: Dict[str, Tuple[str, str, int, str]],
        b2: Dict[str, Tuple[str, str, int, str]],
    ) -> Dict[str, Tuple[str, str, int, str]]:
        out: Dict[str, Tuple[str, str, int, str]] = {}
        for name, (ty, st0, ln0, info0) in base.items():
            e1 = b1.get(name, (ty, st0, ln0, info0))
            e2 = b2.get(name, (ty, st0, ln0, info0))
            s1, s2 = e1[1], e2[1]
            if s1 == s2:
                out[name] = e1
            elif s1 == "ALIVE" and s2 in ("FREED", "MAYBE_FREED"):
                out[name] = (ty, "MAYBE_FREED", e2[2], e2[3])
            elif s2 == "ALIVE" and s1 in ("FREED", "MAYBE_FREED"):
                out[name] = (ty, "MAYBE_FREED", e1[2], e1[3])
            elif s1 == "ALIVE" and s2 in ("MOVED", "MAYBE_MOVED"):
                out[name] = (ty, "MAYBE_MOVED", e2[2], e2[3])
            elif s2 == "ALIVE" and s1 in ("MOVED", "MAYBE_MOVED"):
                out[name] = (ty, "MAYBE_MOVED", e1[2], e1[3])
            elif s1 == "ALIVE" and s2 == "JOINED":
                out[name] = (ty, "JOINED", e2[2], e2[3])
            elif s2 == "ALIVE" and s1 == "JOINED":
                out[name] = (ty, "JOINED", e1[2], e1[3])
            elif s1 == "ALIVE" and s2 == "CLOSED":
                out[name] = (ty, "CLOSED", e2[2], e2[3])
            elif s2 == "ALIVE" and s1 == "CLOSED":
                out[name] = (ty, "CLOSED", e1[2], e1[3])
            else:
                out[name] = e1 if s1 != "ALIVE" else e2
        return out

    def _infer_expr_type(self, expr, env: Dict[str, Tuple[str, str, int, str]]) -> str:
        if expr is None:
            return ""
        if isinstance(expr, Ident):
            return env[expr.name][0] if expr.name in env else ""
        if isinstance(expr, VecAlloc):
            return f"vec<{expr.elem_type}>"
        if isinstance(expr, MapAlloc):
            return f"map<{expr.key_type},{expr.val_type}>"
        if isinstance(expr, PoolAlloc):
            return f"pool<{getattr(expr, 'struct_type', getattr(expr, 'elem_type', ''))}>"
        if isinstance(expr, SoaAlloc):
            return f"soa<{expr.struct_type}>"
        if isinstance(expr, ChanAlloc):
            return f"chan<{expr.elem_type}>"
        if isinstance(expr, SpawnExpr):
            return "Task<any>"
        if isinstance(expr, StructLit):
            return expr.struct_name
        if isinstance(expr, CallExpr):
            if expr.callee in self.funcs:
                return self.funcs[expr.callee].ret_type
            if expr.callee in BUILTIN_SIGS:
                return BUILTIN_SIGS[expr.callee][1]
        if isinstance(expr, FieldAccess):
            bt = self._infer_expr_type(expr.obj, env)
            base = bt.split("<", 1)[0].strip()
            if base in self.structs:
                for fn, ft in self.structs[base].fields:
                    if fn == expr.field:
                        return ft
        return ""

    def _check_alive(
        self,
        name: str,
        env: Dict[str, Tuple[str, str, int, str]],
        filename: str,
        line: int,
        action: str = "use",
    ):
        if name not in env:
            return
        ty, state, st_line, info = env[name]
        if state == "ALIVE":
            return
        if state in ("FREED", "MAYBE_FREED"):
            qualifier = "may have been freed" if state == "MAYBE_FREED" else "was freed"
            if action == "free":
                raise CadlError(
                    f"Double-free of '{name}' (already freed on line {st_line})",
                    filename, line,
                    "Remove the duplicate '.free()' call (CADL also auto-frees local vec/map containers at scope exit).",
                )
            raise CadlError(
                f"Use-after-free of '{name}' ({qualifier} on line {st_line})",
                filename, line,
                f"'{name}' cannot be used after '.free()'. Reassign '{name}' to a new value before using it.",
            )
        if state in ("MOVED", "MAYBE_MOVED"):
            qualifier = "may have been moved" if state == "MAYBE_MOVED" else "was moved"
            dest = f" {info}" if info else ""
            if action == "free":
                raise CadlError(
                    f"Cannot free moved value '{name}' ({qualifier}{dest} on line {st_line})",
                    filename, line,
                    "Ownership was transferred; free the new owner instead.",
                )
            raise CadlError(
                f"Use of moved value '{name}' ({qualifier}{dest} on line {st_line})",
                filename, line,
                f"Ownership of '{name}' (type '{ty}') was moved on line {st_line}. Use the new owner or reassign '{name}' first.",
            )
        if state == "JOINED":
            if action == "join":
                raise CadlError(
                    f"Double-join of Task '{name}' (already joined on line {st_line})",
                    filename, line,
                    "A Task<T> can only be joined once. Save its result in a variable if you need it again.",
                )
            if action == "is_done":
                return
            raise CadlError(
                f"Use of already-joined Task '{name}' (joined on line {st_line})",
                filename, line,
                "Only '.is_done()' may be called on a Task<T> after '.join()'.",
            )
        if state == "CLOSED":
            if action == "send":
                raise CadlError(
                    f"Send on closed channel '{name}' (closed on line {st_line})",
                    filename, line,
                    "Move '.close()' after all '.send(...)' calls.",
                )
            if action == "close":
                raise CadlError(
                    f"Double-close of channel '{name}' (already closed on line {st_line})",
                    filename, line,
                    "Close each channel at most once.",
                )
            return

    def _move_ident(
        self,
        name: str,
        env: Dict[str, Tuple[str, str, int, str]],
        defer_freed: Dict[str, int],
        filename: str,
        line: int,
        dest_info: str,
    ):
        if name not in env:
            return
        ty, state, st_line, info = env[name]
        if not self.is_owned_type(ty):
            return
        self._check_alive(name, env, filename, line, action="use")
        if name in defer_freed:
            raise CadlError(
                f"Use-after-free risk: cannot move '{name}' {dest_info} while 'defer' on line {defer_freed[name]} frees it",
                filename, line,
                "Remove the deferred '.free()' if you intend to transfer ownership out of this scope.",
            )
        env[name] = (ty, "MOVED", line, dest_info)

    def _free_ident(
        self,
        name: str,
        env: Dict[str, Tuple[str, str, int, str]],
        defer_freed: Dict[str, int],
        filename: str,
        line: int,
    ):
        if name not in env:
            return
        ty, _, _, _ = env[name]
        if not self.is_owned_type(ty):
            return
        self._check_alive(name, env, filename, line, action="free")
        if name in defer_freed:
            raise CadlError(
                f"Double-free of '{name}': manually freed on line {line}, and also freed in 'defer' on line {defer_freed[name]}",
                filename, line,
                "Keep either the manual '.free()' or the 'defer' cleanup, not both.",
            )
        env[name] = (ty, "FREED", line, "")

    def _stmt_always_exits(self, stmts: List[object]) -> bool:
        for s in stmts:
            if isinstance(s, (ReturnStmt, BreakStmt)):
                return True
            if isinstance(s, IfStmt) and s.else_body:
                if self._stmt_always_exits(s.then_body) and self._stmt_always_exits(s.else_body):
                    return True
        return False

    def check_fn(self, fn: FnDecl):
        env: Dict[str, Tuple[str, str, int, str]] = {}
        defer_freed: Dict[str, int] = {}
        for p in fn.params:
            t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
            env[p.name] = (t, "ALIVE", fn.line, "")
        self._check_block(fn.body, env, defer_freed)

    def _check_block(
        self,
        stmts: List[object],
        env: Dict[str, Tuple[str, str, int, str]],
        defer_freed: Dict[str, int],
    ):
        for stmt in stmts:
            self._check_stmt(stmt, env, defer_freed)

    def _collect_defer_frees(self, stmts: List[object], out: Dict[str, int], defer_line: int):
        for s in stmts:
            if isinstance(s, ExprStmt) and isinstance(s.expr, MethodCall):
                if s.expr.method == "free" and isinstance(s.expr.obj, Ident):
                    out[s.expr.obj.name] = defer_line
            elif isinstance(s, IfStmt):
                self._collect_defer_frees(s.then_body, out, defer_line)
                if s.else_body:
                    self._collect_defer_frees(s.else_body, out, defer_line)

    def _check_stmt(
        self,
        stmt,
        env: Dict[str, Tuple[str, str, int, str]],
        defer_freed: Dict[str, int],
    ):
        if isinstance(stmt, LetStmt):
            if isinstance(stmt.expr, Ident) and stmt.expr.name in env and self.is_owned_type(env[stmt.expr.name][0]):
                src_ty = env[stmt.expr.name][0]
                self._move_ident(stmt.expr.name, env, defer_freed, stmt.filename, stmt.line, f"to '{stmt.name}'")
                ty = stmt.type_name or src_ty
                env[stmt.name] = (ty, "ALIVE", stmt.line, "")
            else:
                self._check_expr(stmt.expr, env, defer_freed)
                ty = stmt.type_name or self._infer_expr_type(stmt.expr, env)
                env[stmt.name] = (ty, "ALIVE", stmt.line, "")

        elif isinstance(stmt, LetTupleStmt):
            self._check_expr(stmt.expr, env, defer_freed)
            for idx, nm in enumerate(stmt.names):
                t = stmt.type_names[idx] if idx < len(stmt.type_names) and stmt.type_names[idx] else ""
                env[nm] = (t, "ALIVE", stmt.line, "")

        elif isinstance(stmt, AssignStmt):
            if isinstance(stmt.target, Ident) and stmt.op == "=":
                if isinstance(stmt.expr, Ident) and stmt.expr.name in env and self.is_owned_type(env[stmt.expr.name][0]):
                    if stmt.expr.name != stmt.target.name:
                        self._move_ident(stmt.expr.name, env, defer_freed, stmt.filename, stmt.line, f"to '{stmt.target.name}'")
                else:
                    self._check_expr(stmt.expr, env, defer_freed)
                if stmt.target.name in env:
                    old_ty = env[stmt.target.name][0]
                    env[stmt.target.name] = (old_ty, "ALIVE", stmt.line, "")
            else:
                self._check_expr(stmt.target, env, defer_freed)
                self._check_expr(stmt.expr, env, defer_freed)

        elif isinstance(stmt, ExprStmt):
            self._check_expr(stmt.expr, env, defer_freed)

        elif isinstance(stmt, ReturnStmt):
            if stmt.expr is not None:
                if isinstance(stmt.expr, Ident) and stmt.expr.name in env and self.is_owned_type(env[stmt.expr.name][0]):
                    self._move_ident(stmt.expr.name, env, defer_freed, stmt.filename, stmt.line, "out of function (return)")
                else:
                    self._check_expr(stmt.expr, env, defer_freed)

        elif isinstance(stmt, DeferStmt):
            snap = self._clone_env(env)
            self._check_block(stmt.body, snap, {})
            new_defers: Dict[str, int] = {}
            self._collect_defer_frees(stmt.body, new_defers, stmt.line)
            for vname, dline in new_defers.items():
                if vname in env and env[vname][1] in ("FREED", "MAYBE_FREED"):
                    raise CadlError(
                        f"Double-free of '{vname}': already freed on line {env[vname][2]}, and scheduled for free in 'defer' on line {dline}",
                        stmt.filename, dline,
                        "Remove the duplicate '.free()' call.",
                    )
                if vname in defer_freed:
                    raise CadlError(
                        f"Double-free of '{vname}': scheduled for free in 'defer' on both line {defer_freed[vname]} and line {dline}",
                        stmt.filename, dline,
                        "Keep only one deferred '.free()' for this variable.",
                    )
                defer_freed[vname] = dline

        elif isinstance(stmt, IfStmt):
            self._check_expr(stmt.cond, env, defer_freed)
            base = self._clone_env(env)
            e_then = self._clone_env(env)
            d_then = dict(defer_freed)
            self._check_block(stmt.then_body, e_then, d_then)
            then_exits = self._stmt_always_exits(stmt.then_body)

            if stmt.else_body:
                e_else = self._clone_env(env)
                d_else = dict(defer_freed)
                self._check_block(stmt.else_body, e_else, d_else)
                else_exits = self._stmt_always_exits(stmt.else_body)
                if then_exits and not else_exits:
                    env.clear(); env.update(e_else)
                elif else_exits and not then_exits:
                    env.clear(); env.update(e_then)
                else:
                    merged = self._merge_envs(base, e_then, e_else)
                    env.clear(); env.update(merged)
            else:
                if not then_exits:
                    merged = self._merge_envs(base, e_then, base)
                    env.clear(); env.update(merged)

        elif isinstance(stmt, IfLetStmt):
            self._check_expr(stmt.expr, env, defer_freed)
            base = self._clone_env(env)
            e_then = self._clone_env(env)
            if stmt.bind_var:
                e_then[stmt.bind_var] = ("", "ALIVE", stmt.line, "")
            self._check_block(stmt.then_body, e_then, dict(defer_freed))
            e_else = self._clone_env(env)
            if stmt.else_body:
                self._check_block(stmt.else_body, e_else, dict(defer_freed))
            merged = self._merge_envs(base, e_then, e_else)
            env.clear(); env.update(merged)

        elif isinstance(stmt, MatchStmt):
            self._check_expr(stmt.expr, env, defer_freed)
            base = self._clone_env(env)
            arm_envs = []
            for arm in stmt.arms:
                ea = self._clone_env(env)
                if getattr(arm, 'guard', None) is not None:
                    self._check_expr(arm.guard, ea, dict(defer_freed))
                self._check_block(arm.body, ea, dict(defer_freed))
                if not self._stmt_always_exits(arm.body):
                    arm_envs.append(ea)
            if arm_envs:
                acc = arm_envs[0]
                for ea in arm_envs[1:]:
                    acc = self._merge_envs(base, acc, ea)
                env.clear(); env.update(acc)

        elif isinstance(stmt, (WhileStmt, ForRangeStmt, ForInStmt)):
            if isinstance(stmt, WhileStmt):
                self._check_expr(stmt.cond, env, defer_freed)
            elif isinstance(stmt, ForRangeStmt):
                self._check_expr(stmt.start, env, defer_freed)
                self._check_expr(stmt.end, env, defer_freed)
            elif isinstance(stmt, ForInStmt):
                self._check_expr(stmt.iterable, env, defer_freed)

            outer_alive = {k: v for k, v in env.items() if v[1] == "ALIVE" and self.is_owned_type(v[0])}
            e_body = self._clone_env(env)
            if isinstance(stmt, ForRangeStmt):
                e_body[stmt.var] = ("i32", "ALIVE", stmt.line, "")
            elif isinstance(stmt, ForInStmt):
                if getattr(stmt, "index_var", None):
                    e_body[stmt.index_var] = ("i32", "ALIVE", stmt.line, "")
                it_ty = self._infer_expr_type(stmt.iterable, env)
                elem_ty = ""
                if it_ty.startswith("vec<") and it_ty.endswith(">"):
                    elem_ty = it_ty[4:-1]
                elif it_ty.startswith("chan<") and it_ty.endswith(">"):
                    elem_ty = it_ty[5:-1]
                elif it_ty.startswith("[") and ";" in it_ty:
                    elem_ty = it_ty[1:-1].rsplit(";", 1)[0].strip()
                e_body[stmt.var] = (elem_ty, "ALIVE", stmt.line, "")

            self._check_block(stmt.body, e_body, dict(defer_freed))
            body_exits = self._stmt_always_exits(stmt.body)
            if not body_exits:
                for k in outer_alive:
                    st_after = e_body[k][1]
                    if st_after in ("MOVED", "MAYBE_MOVED", "FREED", "MAYBE_FREED", "JOINED"):
                        act = "freed" if "FREED" in st_after else ("joined" if st_after == "JOINED" else "moved")
                        raise CadlError(
                            f"Value '{k}' {act} inside loop on line {e_body[k][2]} (declared outside loop)",
                            stmt.filename, e_body[k][2],
                            f"Moving or freeing outer variable '{k}' inside a loop would cause use-after-move or double-free on the next iteration. Move '{k}' inside the loop, reassign it, or 'break'/'return' immediately.",
                        )
            merged = self._merge_envs(env, env, e_body)
            env.clear(); env.update(merged)

        elif isinstance(stmt, ArenaStmt):
            e_inner = self._clone_env(env)
            e_inner[stmt.name] = ("arena", "ALIVE", stmt.line, "")
            self._check_block(stmt.body, e_inner, dict(defer_freed))

    def _check_expr(
        self,
        expr,
        env: Dict[str, Tuple[str, str, int, str]],
        defer_freed: Dict[str, int],
    ):
        if expr is None:
            return
        if isinstance(expr, Ident):
            self._check_alive(expr.name, env, expr.filename, expr.line, action="use")
            return
        if isinstance(expr, MethodCall):
            if isinstance(expr.obj, Ident) and expr.obj.name in env:
                nm = expr.obj.name
                ty = env[nm][0]
                if expr.method == "free" and self.is_owned_type(ty):
                    self._free_ident(nm, env, defer_freed, expr.filename, expr.line)
                    return
                if expr.method in ("join", "await") and self.is_task_type(ty):
                    self._check_alive(nm, env, expr.filename, expr.line, action="join")
                    env[nm] = (ty, "JOINED", expr.line, "")
                    return
                if expr.method == "is_done" and self.is_task_type(ty):
                    self._check_alive(nm, env, expr.filename, expr.line, action="is_done")
                    return
                if expr.method == "close" and self.is_chan_type(ty):
                    self._check_alive(nm, env, expr.filename, expr.line, action="close")
                    env[nm] = (ty, "CLOSED", expr.line, "")
                    return
                if expr.method == "send" and self.is_chan_type(ty):
                    self._check_alive(nm, env, expr.filename, expr.line, action="send")
                    for a in expr.args:
                        if isinstance(a, Ident) and a.name in env and self.is_owned_type(env[a.name][0]):
                            self._move_ident(a.name, env, defer_freed, expr.filename, expr.line, f"into channel '{nm}'")
                        else:
                            self._check_expr(a, env, defer_freed)
                    return
                if expr.method == "push" and ty.startswith("vec<"):
                    self._check_alive(nm, env, expr.filename, expr.line, action="use")
                    for a in expr.args:
                        if isinstance(a, Ident) and a.name in env and self.is_owned_type(env[a.name][0]):
                            self._move_ident(a.name, env, defer_freed, expr.filename, expr.line, f"into '{nm}'")
                        else:
                            self._check_expr(a, env, defer_freed)
                    return
            self._check_expr(expr.obj, env, defer_freed)
            for a in expr.args:
                self._check_expr(a, env, defer_freed)
            return
        if isinstance(expr, StructLit):
            for fname, fv in expr.fields:
                if isinstance(fv, Ident) and fv.name in env and self.is_owned_type(env[fv.name][0]):
                    self._move_ident(fv.name, env, defer_freed, expr.filename, expr.line, f"into '{expr.struct_name}.{fname}'")
                else:
                    self._check_expr(fv, env, defer_freed)
            return
        if isinstance(expr, CallExpr):
            for a in expr.args:
                self._check_expr(a, env, defer_freed)
            return
        if isinstance(expr, IndirectCall):
            self._check_expr(expr.callee, env, defer_freed)
            for a in expr.args:
                self._check_expr(a, env, defer_freed)
            return
        if isinstance(expr, BinOp):
            self._check_expr(expr.left, env, defer_freed)
            self._check_expr(expr.right, env, defer_freed)
            return
        if isinstance(expr, UnaryOp):
            self._check_expr(expr.expr, env, defer_freed)
            return
        if isinstance(expr, FieldAccess):
            self._check_expr(expr.obj, env, defer_freed)
            return
        if isinstance(expr, IndexAccess):
            self._check_expr(expr.obj, env, defer_freed)
            self._check_expr(expr.index, env, defer_freed)
            return
        if isinstance(expr, TryExpr):
            self._check_expr(expr.expr, env, defer_freed)
            return
        if isinstance(expr, VecLit):
            for e in expr.elems:
                if isinstance(e, Ident) and e.name in env and self.is_owned_type(env[e.name][0]):
                    self._move_ident(e.name, env, defer_freed, expr.filename, expr.line, "into vec literal")
                else:
                    self._check_expr(e, env, defer_freed)
            return
        if isinstance(expr, TupleLit):
            for e in expr.elems:
                self._check_expr(e, env, defer_freed)
            return
        if isinstance(expr, ArrayRepeatLit):
            self._check_expr(expr.value, env, defer_freed)
            return
        if isinstance(expr, FStrExpr):
            for part in expr.parts:
                if not isinstance(part, str):
                    self._check_expr(part[0] if isinstance(part, tuple) else part, env, defer_freed)
            return
        if isinstance(expr, EnumVariantExpr):
            for a in expr.args:
                self._check_expr(a, env, defer_freed)
            return
        if isinstance(expr, SpawnExpr):
            e_sp = self._clone_env(env)
            self._check_block(expr.body, e_sp, {})
            return
        if isinstance(expr, ClosureExpr):
            e_cl = self._clone_env(env)
            for p in expr.params:
                e_cl[p.name] = (p.type_name or "", "ALIVE", expr.line, "")
            if isinstance(expr.body, list):
                self._check_block(expr.body, e_cl, {})
            else:
                self._check_expr(expr.body, e_cl, {})
            return

C_RUNTIME_HEADER = r"""// Generated by cadlc
#ifdef __APPLE__
#ifndef _DARWIN_C_SOURCE
#define _DARWIN_C_SOURCE
#endif
#endif
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <string.h>
#include <math.h>
#include <time.h>
#ifdef _OPENMP
#include <omp.h>
static inline int32_t cpu_cores(void) { return omp_get_max_threads(); }
#else
static inline int32_t cpu_cores(void) { return 1; }
#endif


static void _cadl_rt_lock(void);
static void _cadl_rt_unlock(void);
static void _cadl_atexit_master(void);
static int _cadl_atexit_master_reg = 0;
static inline void _cadl_register_atexit_locked(void) {
    if (!_cadl_atexit_master_reg) {
        _cadl_atexit_master_reg = 1;
        atexit(_cadl_atexit_master);
    }
}

#ifdef CADL_DEBUG
#include <limits.h>
#include <signal.h>
static int32_t _cadl_dbg_live_allocs = 0;
static int32_t _cadl_dbg_total_allocs = 0;
static int32_t _cadl_dbg_total_frees = 0;
static bool _cadl_dbg_panicked = false;

typedef struct {
    const char *func;
    const char *file;
    int line;
} _CadlDbgFrame;

#define CADL_DBG_STACK_MAX 256
#ifdef _WIN32
typedef struct _CadlDbgTls {
    _CadlDbgFrame stack[CADL_DBG_STACK_MAX];
    int sp;
    struct _CadlDbgTls *next;
} _CadlDbgTls;
static _CadlDbgTls *_cadl_dbg_tls_get(void);
static void _cadl_dbg_tls_cleanup(void);

static inline void _cadl_dbg_push(const char *func, const char *file, int line) {
    _CadlDbgTls *t = _cadl_dbg_tls_get();
    if (!t) return;
    if (t->sp < CADL_DBG_STACK_MAX) {
        t->stack[t->sp].func = func;
        t->stack[t->sp].file = file;
        t->stack[t->sp].line = line;
    }
    t->sp++;
}
static inline void _cadl_dbg_pop(void) {
    _CadlDbgTls *t = _cadl_dbg_tls_get();
    if (t && t->sp > 0) t->sp--;
}
static inline void _cadl_dbg_set_line(int line) {
    _CadlDbgTls *t = _cadl_dbg_tls_get();
    if (t && t->sp > 0 && t->sp <= CADL_DBG_STACK_MAX) {
        t->stack[t->sp - 1].line = line;
    }
}
static void _cadl_dbg_print_trace(void) {
    _CadlDbgTls *t = _cadl_dbg_tls_get();
    int depth = t ? t->sp : 0;
    if (depth <= 0) return;
    fprintf(stderr, "Call stack (most recent call first):\n");
    int shown = depth < CADL_DBG_STACK_MAX ? depth : CADL_DBG_STACK_MAX;
    for (int i = shown - 1; i >= 0; i--) {
        fprintf(stderr, "  #%d  %s (%s:%d)\n", shown - 1 - i,
                t->stack[i].func, t->stack[i].file, t->stack[i].line);
    }
    if (depth > CADL_DBG_STACK_MAX) {
        fprintf(stderr, "  ... (%d more frame(s) omitted)\n", depth - CADL_DBG_STACK_MAX);
    }
}
#else
static __thread _CadlDbgFrame _cadl_dbg_stack[CADL_DBG_STACK_MAX];
static __thread int _cadl_dbg_sp = 0;

static inline void _cadl_dbg_push(const char *func, const char *file, int line) {
    if (_cadl_dbg_sp < CADL_DBG_STACK_MAX) {
        _cadl_dbg_stack[_cadl_dbg_sp].func = func;
        _cadl_dbg_stack[_cadl_dbg_sp].file = file;
        _cadl_dbg_stack[_cadl_dbg_sp].line = line;
    }
    _cadl_dbg_sp++;
}
static inline void _cadl_dbg_pop(void) {
    if (_cadl_dbg_sp > 0) _cadl_dbg_sp--;
}
static inline void _cadl_dbg_set_line(int line) {
    if (_cadl_dbg_sp > 0 && _cadl_dbg_sp <= CADL_DBG_STACK_MAX) {
        _cadl_dbg_stack[_cadl_dbg_sp - 1].line = line;
    }
}
static void _cadl_dbg_print_trace(void) {
    int depth = _cadl_dbg_sp;
    if (depth <= 0) return;
    fprintf(stderr, "Call stack (most recent call first):\n");
    int shown = depth < CADL_DBG_STACK_MAX ? depth : CADL_DBG_STACK_MAX;
    for (int i = shown - 1; i >= 0; i--) {
        fprintf(stderr, "  #%d  %s (%s:%d)\n", shown - 1 - i,
                _cadl_dbg_stack[i].func, _cadl_dbg_stack[i].file, _cadl_dbg_stack[i].line);
    }
    if (depth > CADL_DBG_STACK_MAX) {
        fprintf(stderr, "  ... (%d more frame(s) omitted)\n", depth - CADL_DBG_STACK_MAX);
    }
}
#endif
static void _cadl_dbg_abort(void) {
    _cadl_dbg_panicked = true;
    _cadl_dbg_print_trace();
    fflush(stderr);
    exit(1);
}
static void _cadl_dbg_sig_handler(int sig) {
    const char *name = "SIGNAL";
    if (sig == SIGSEGV) name = "SIGSEGV (segmentation fault)";
    else if (sig == SIGFPE) name = "SIGFPE (arithmetic exception)";
    else if (sig == SIGILL) name = "SIGILL (illegal instruction)";
    else if (sig == SIGABRT) name = "SIGABRT (aborted)";
    fprintf(stderr, "\nCADL Debug Crash: received %s\n", name);
    _cadl_dbg_print_trace();
    fflush(stderr);
    _Exit(128 + sig);
}
static inline void _cadl_dbg_install_signals(void) {
    signal(SIGSEGV, _cadl_dbg_sig_handler);
    signal(SIGFPE, _cadl_dbg_sig_handler);
    signal(SIGILL, _cadl_dbg_sig_handler);
    signal(SIGABRT, _cadl_dbg_sig_handler);
}

static void _cadl_dbg_leak_report(void) {
    if (!_cadl_dbg_panicked && _cadl_dbg_live_allocs > 0) {
        fprintf(stderr, "[CADL --debug] Leak Warning: %d heap container(s) (vec/map) still alive at exit (allocs=%d, frees=%d). Add 'defer v.free()' to fix.\n",
                _cadl_dbg_live_allocs, _cadl_dbg_total_allocs, _cadl_dbg_total_frees);
    }
}
static inline void cadl_dbg_track_alloc(void) {
    _cadl_rt_lock();
    _cadl_register_atexit_locked();
    _cadl_dbg_live_allocs++;
    _cadl_dbg_total_allocs++;
    _cadl_rt_unlock();
}
static inline void cadl_dbg_track_free(void) {
    _cadl_rt_lock();
    if (_cadl_dbg_live_allocs > 0) _cadl_dbg_live_allocs--;
    _cadl_dbg_total_frees++;
    _cadl_rt_unlock();
}
static inline int32_t cadl_dbg_add_i32(int32_t a, int32_t b, const char *f, int line) {
    int32_t r;
    if (__builtin_add_overflow(a, b, &r)) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: signed i32 overflow in addition (%d + %d)\n", f, line, a, b);
        _cadl_dbg_abort();
    }
    return r;
}
static inline int32_t cadl_dbg_sub_i32(int32_t a, int32_t b, const char *f, int line) {
    int32_t r;
    if (__builtin_sub_overflow(a, b, &r)) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: signed i32 overflow in subtraction (%d - %d)\n", f, line, a, b);
        _cadl_dbg_abort();
    }
    return r;
}
static inline int32_t cadl_dbg_mul_i32(int32_t a, int32_t b, const char *f, int line) {
    int32_t r;
    if (__builtin_mul_overflow(a, b, &r)) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: signed i32 overflow in multiplication (%d * %d)\n", f, line, a, b);
        _cadl_dbg_abort();
    }
    return r;
}
static inline int32_t cadl_dbg_div_i32(int32_t a, int32_t b, const char *f, int line) {
    if (b == 0) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: integer division by zero (%d / 0)\n", f, line, a);
        _cadl_dbg_abort();
    }
    if (a == INT32_MIN && b == -1) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: signed i32 overflow in division (INT32_MIN / -1)\n", f, line);
        _cadl_dbg_abort();
    }
    return a / b;
}
static inline int32_t cadl_dbg_mod_i32(int32_t a, int32_t b, const char *f, int line) {
    if (b == 0) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: integer modulo by zero (%d %% 0)\n", f, line, a);
        _cadl_dbg_abort();
    }
    if (a == INT32_MIN && b == -1) return 0;
    return a % b;
}
static inline int64_t cadl_dbg_add_i64(int64_t a, int64_t b, const char *f, int line) {
    int64_t r;
    if (__builtin_add_overflow(a, b, &r)) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: signed i64 overflow in addition\n", f, line);
        _cadl_dbg_abort();
    }
    return r;
}
static inline int64_t cadl_dbg_sub_i64(int64_t a, int64_t b, const char *f, int line) {
    int64_t r;
    if (__builtin_sub_overflow(a, b, &r)) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: signed i64 overflow in subtraction\n", f, line);
        _cadl_dbg_abort();
    }
    return r;
}
static inline int64_t cadl_dbg_mul_i64(int64_t a, int64_t b, const char *f, int line) {
    int64_t r;
    if (__builtin_mul_overflow(a, b, &r)) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: signed i64 overflow in multiplication\n", f, line);
        _cadl_dbg_abort();
    }
    return r;
}
static inline int64_t cadl_dbg_div_i64(int64_t a, int64_t b, const char *f, int line) {
    if (b == 0) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: i64 division by zero\n", f, line);
        _cadl_dbg_abort();
    }
    if (a == INT64_MIN && b == -1) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: signed i64 overflow in division\n", f, line);
        _cadl_dbg_abort();
    }
    return a / b;
}
static inline int64_t cadl_dbg_mod_i64(int64_t a, int64_t b, const char *f, int line) {
    if (b == 0) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: i64 modulo by zero\n", f, line);
        _cadl_dbg_abort();
    }
    if (a == INT64_MIN && b == -1) return 0;
    return a % b;
}
static inline int32_t cadl_dbg_bounds_check(int32_t idx, int32_t len, const char *kind, const char *f, int line) {
    if (idx < 0 || idx >= len) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: %s index %d out of bounds (len %d)\n", f, line, kind, idx, len);
        _cadl_dbg_abort();
    }
    return idx;
}
static inline void print_stack_trace(void) { _cadl_dbg_print_trace(); }
#define _CADL_PANIC_EXIT() _cadl_dbg_abort()
#else
static inline void print_stack_trace(void) {}
#define _CADL_PANIC_EXIT() exit(1)
#endif

static inline void _cadl_assert_impl(bool cond, const char *msg, const char *f, int line) {
    if (!cond) {
        fprintf(stderr, "CADL Assertion Failed [%s:%d]: %s\n", f, line, msg ? msg : "");
        _CADL_PANIC_EXIT();
    }
}
static inline void _cadl_panic_impl(const char *msg, const char *f, int line) {
    fprintf(stderr, "CADL Panic [%s:%d]: %s\n", f, line, msg ? msg : "");
    _CADL_PANIC_EXIT();
}

// --- Closure Environment Bump Pool (zero-leak at exit, fast 16-byte aligned alloc) ---
typedef struct _CadlCloChunk {
    struct _CadlCloChunk *next;
    size_t used;
    size_t cap;
    uint8_t data[];
} _CadlCloChunk;
static _CadlCloChunk *_cadl_clo_head = NULL;
static void _cadl_clo_pool_free(void) {
    _CadlCloChunk *c = _cadl_clo_head;
    while (c) {
        _CadlCloChunk *nxt = c->next;
        free(c);
        c = nxt;
    }
    _cadl_clo_head = NULL;
}
static inline void *_cadl_clo_alloc(size_t sz) {
    size_t aligned = (sz + 15u) & ~((size_t)15u);
    if (aligned == 0) aligned = 16u;
    _cadl_rt_lock();
    if (!_cadl_clo_head || _cadl_clo_head->used + aligned > _cadl_clo_head->cap) {
        size_t cap = aligned > 4096u ? aligned : 4096u;
        _CadlCloChunk *nc = (_CadlCloChunk *)malloc(sizeof(_CadlCloChunk) + cap);
        if (!nc) { _cadl_rt_unlock(); fprintf(stderr, "CADL OOM in closure pool\n"); _CADL_PANIC_EXIT(); }
        nc->next = _cadl_clo_head;
        nc->used = 0;
        nc->cap = cap;
        _cadl_clo_head = nc;
        _cadl_register_atexit_locked();
    }
    void *ptr = _cadl_clo_head->data + _cadl_clo_head->used;
    _cadl_clo_head->used += aligned;
    _cadl_rt_unlock();
    return ptr;
}

// --- 32-Byte Aligned Bump-Pointer Arena (AVX2 & zero-GC safe) ---
typedef struct {
    uint8_t *raw;
    uint8_t *base;
    size_t cap;
    size_t offset;
} CadlArena;

static inline CadlArena cadl_arena_create(size_t cap) {
    CadlArena a;
    a.raw = (uint8_t *)malloc(cap + 64u);
    if (!a.raw) {
        fprintf(stderr, "CADL Arena OOM: failed to reserve %zu bytes\n", cap);
        exit(1);
    }
    uintptr_t p = ((uintptr_t)a.raw + 31u) & ~((uintptr_t)31u);
    a.base = (uint8_t *)p;
    a.cap = cap;
    a.offset = 0;
    return a;
}

static inline void *cadl_arena_alloc(CadlArena *a, size_t size) {
    size_t aligned = (a->offset + 31u) & ~((size_t)31u);
    if (aligned + size > a->cap) {
        fprintf(stderr, "CADL Arena overflow: needed %zu / %zu bytes\n", aligned + size, a->cap);
        _CADL_PANIC_EXIT();
    }
    void *ptr = a->base + aligned;
    a->offset = aligned + size;
    return ptr;
}

static inline void cadl_arena_destroy(CadlArena *a) {
    free(a->raw);
    a->raw = NULL;
    a->base = NULL;
    a->cap = 0;
    a->offset = 0;
}

// Generational handle (8 bytes)
typedef struct {
    int32_t idx;
    uint32_t gen;
} CadlHandle;

// Core runtime: CLI args, strings, file I/O, vec<T>
static int _cadl_argc = 0;
static char **_cadl_argv = NULL;

static inline int32_t arg_count(void) { return (int32_t)_cadl_argc; }
static inline const char *arg_get(int32_t idx) {
    return (idx >= 0 && idx < _cadl_argc) ? _cadl_argv[idx] : "";
}

static inline int32_t str_len(const char *s) { return s ? (int32_t)strlen(s) : 0; }
static inline bool str_eq(const char *a, const char *b) {
    if (!a) a = "";
    if (!b) b = "";
    return strcmp(a, b) == 0;
}
static inline bool str_contains(const char *haystack, const char *needle) {
    if (!haystack || !needle) return false;
    return strstr(haystack, needle) != NULL;
}
static char *_cadl_str_alloc(size_t n);
static inline const char *str_concat(const char *a, const char *b) {
    if (!a) a = "";
    if (!b) b = "";
    size_t la = strlen(a), lb = strlen(b);
    char *out = _cadl_str_alloc(la + lb + 1);
    if (!out) { fprintf(stderr, "CADL OOM in str_concat\n"); exit(1); }
    memcpy(out, a, la);
    memcpy(out + la, b, lb + 1);
    return out;
}
static inline const char *str_slice(const char *s, int32_t start, int32_t end) {
    if (!s) return "";
    int32_t n = (int32_t)strlen(s);
    if (start < 0) start = 0;
    if (end > n) end = n;
    if (end <= start) return "";
    size_t len = (size_t)(end - start);
    char *out = _cadl_str_alloc(len + 1);
    if (!out) { fprintf(stderr, "CADL OOM in str_slice\n"); exit(1); }
    memcpy(out, s + start, len);
    out[len] = '\0';
    return out;
}
static inline const char *str_from_i32(int32_t v) {
    char *out = _cadl_str_alloc(32);
    snprintf(out, 32, "%d", v);
    return out;
}
static inline const char *str_from_f32(float v) {
    char *out = _cadl_str_alloc(48);
    snprintf(out, 48, "%.3f", v);
    return out;
}
static inline const char *str_from_i64(int64_t v) {
    char *out = _cadl_str_alloc(32);
    snprintf(out, 32, "%lld", (long long)v);
    return out;
}
static inline const char *str_from_f64(double v) {
    char *out = _cadl_str_alloc(48);
    snprintf(out, 48, "%.6g", v);
    return out;
}
static inline const char *_cadl_fmt_f64(double v, const char *fmt) {
    char *out = _cadl_str_alloc(64);
    snprintf(out, 64, fmt, v);
    return out;
}
static inline const char *_cadl_fmt_i64(int64_t v, const char *fmt) {
    char *out = _cadl_str_alloc(64);
    snprintf(out, 64, fmt, (long long)v);
    return out;
}
static inline const char *_cadl_fmt_u64(uint64_t v, const char *fmt) {
    char *out = _cadl_str_alloc(64);
    snprintf(out, 64, fmt, (unsigned long long)v);
    return out;
}
static inline int32_t str_to_i32(const char *s) { return s ? (int32_t)strtol(s, NULL, 10) : 0; }
static inline float str_to_f32(const char *s) { return s ? strtof(s, NULL) : 0.0f; }

// String pool freed on exit
static char **_cadl_str_pool = NULL;
static size_t _cadl_str_pool_len = 0;
static size_t _cadl_str_pool_cap = 0;
static void _cadl_str_pool_cleanup(void) {
    for (size_t i = 0; i < _cadl_str_pool_len; i++) free(_cadl_str_pool[i]);
    free(_cadl_str_pool);
    _cadl_str_pool = NULL; _cadl_str_pool_len = 0; _cadl_str_pool_cap = 0;
}
static char *_cadl_str_alloc(size_t n) {
    char *buf = (char *)malloc(n);
    if (!buf) { fprintf(stderr, "CADL OOM in string pool\n"); exit(1); }
    _cadl_rt_lock();
    _cadl_register_atexit_locked();
    if (_cadl_str_pool_len >= _cadl_str_pool_cap) {
        _cadl_str_pool_cap = _cadl_str_pool_cap ? _cadl_str_pool_cap * 2 : 64;
        _cadl_str_pool = (char **)realloc(_cadl_str_pool, _cadl_str_pool_cap * sizeof(char *));
    }
    _cadl_str_pool[_cadl_str_pool_len++] = buf;
    _cadl_rt_unlock();
    return buf;
}

static inline const char *str_trim(const char *s) {
    if (!s) return "";
    while (*s == ' ' || *s == '\t' || *s == '\r' || *s == '\n') s++;
    size_t n = strlen(s);
    while (n > 0 && (s[n - 1] == ' ' || s[n - 1] == '\t' || s[n - 1] == '\r' || s[n - 1] == '\n')) n--;
    char *out = _cadl_str_alloc(n + 1);
    memcpy(out, s, n);
    out[n] = '\0';
    return out;
}

static inline bool file_delete(const char *path) {
    return path ? (remove(path) == 0) : false;
}

static inline const char *env_get(const char *name) {
    if (!name) return "";
    const char *v = getenv(name);
    return v ? v : "";
}



// =====================================================================
// JSON parser
// =====================================================================
static const char *_cadl_json_skip_ws(const char *p) {
    while (p && (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')) p++;
    return p;
}

static const char *_cadl_json_skip_val(const char *p) {
    p = _cadl_json_skip_ws(p);
    if (!p || !*p) return p;
    if (*p == '"') {
        p++;
        while (*p && *p != '"') {
            if (*p == '\\' && p[1]) p += 2;
            else p++;
        }
        return *p == '"' ? p + 1 : p;
    }
    if (*p == '{' || *p == '[') {
        char open = *p, close = (open == '{') ? '}' : ']';
        int depth = 0;
        while (*p) {
            if (*p == '"') { p = _cadl_json_skip_val(p); continue; }
            if (*p == open) depth++;
            else if (*p == close) { depth--; p++; if (depth == 0) return p; continue; }
            p++;
        }
        return p;
    }
    while (*p && *p != ',' && *p != '}' && *p != ']' && *p != ' ' && *p != '\t' && *p != '\r' && *p != '\n') p++;
    return p;
}

static char *_cadl_json_unescape(const char *start, const char *end) {
    size_t cap = (size_t)(end - start) + 1;
    char *out = _cadl_str_alloc(cap);
    size_t oi = 0;
    for (const char *p = start; p < end; p++) {
        if (*p == '\\' && p + 1 < end) {
            p++;
            if (*p == 'n') out[oi++] = '\n';
            else if (*p == 'r') out[oi++] = '\r';
            else if (*p == 't') out[oi++] = '\t';
            else out[oi++] = *p;
        } else {
            out[oi++] = *p;
        }
    }
    out[oi] = '\0';
    return out;
}

static int _cadl_json_find_key(const char *json, const char *key, const char **vstart, const char **vend) {
    if (!json || !key) return 0;
    const char *p = _cadl_json_skip_ws(json);
    if (*p != '{') return 0;
    p++;
    size_t klen = strlen(key);
    while (*p) {
        p = _cadl_json_skip_ws(p);
        if (*p == '}' || !*p) return 0;
        if (*p != '"') return 0;
        const char *ks = p + 1;
        const char *ke_end = _cadl_json_skip_val(p);
        const char *ke = (ke_end > ks && ke_end[-1] == '"') ? ke_end - 1 : ke_end;
        p = _cadl_json_skip_ws(ke_end);
        if (*p != ':') return 0;
        p = _cadl_json_skip_ws(p + 1);
        const char *vs = p;
        const char *ve = _cadl_json_skip_val(p);
        if ((size_t)(ke - ks) == klen && memcmp(ks, key, klen) == 0) {
            *vstart = vs;
            *vend = ve;
            return 1;
        }
        p = _cadl_json_skip_ws(ve);
        if (*p == ',') p++;
        else if (*p == '}') return 0;
    }
    return 0;
}

static inline bool json_has(const char *json, const char *key) {
    const char *vs = NULL, *ve = NULL;
    return _cadl_json_find_key(json, key, &vs, &ve) != 0;
}

static inline const char *json_get_str(const char *json, const char *key) {
    const char *vs = NULL, *ve = NULL;
    if (!_cadl_json_find_key(json, key, &vs, &ve)) return "";
    if (*vs == '"' && ve > vs + 1 && ve[-1] == '"') {
        return _cadl_json_unescape(vs + 1, ve - 1);
    }
    size_t n = (size_t)(ve - vs);
    char *out = _cadl_str_alloc(n + 1);
    memcpy(out, vs, n);
    out[n] = '\0';
    return out;
}

static inline int32_t json_get_i32(const char *json, const char *key) {
    const char *vs = NULL, *ve = NULL;
    if (!_cadl_json_find_key(json, key, &vs, &ve)) return 0;
    if (*vs == '"') vs++;
    return (int32_t)strtol(vs, NULL, 10);
}

static inline float json_get_f32(const char *json, const char *key) {
    const char *vs = NULL, *ve = NULL;
    if (!_cadl_json_find_key(json, key, &vs, &ve)) return 0.0f;
    if (*vs == '"') vs++;
    return strtof(vs, NULL);
}

static inline bool json_get_bool(const char *json, const char *key) {
    const char *vs = NULL, *ve = NULL;
    if (!_cadl_json_find_key(json, key, &vs, &ve)) return false;
    return (ve - vs >= 4 && memcmp(vs, "true", 4) == 0);
}

static inline int32_t json_array_len(const char *json) {
    if (!json) return 0;
    const char *p = _cadl_json_skip_ws(json);
    if (*p != '[') return 0;
    p = _cadl_json_skip_ws(p + 1);
    if (*p == ']') return 0;
    int32_t count = 0;
    while (*p && *p != ']') {
        p = _cadl_json_skip_val(p);
        count++;
        p = _cadl_json_skip_ws(p);
        if (*p == ',') p = _cadl_json_skip_ws(p + 1);
        else break;
    }
    return count;
}

static inline const char *json_array_get(const char *json, int32_t idx) {
    if (!json || idx < 0) return "";
    const char *p = _cadl_json_skip_ws(json);
    if (*p != '[') return "";
    p = _cadl_json_skip_ws(p + 1);
    int32_t cur = 0;
    while (*p && *p != ']') {
        const char *vs = p;
        const char *ve = _cadl_json_skip_val(p);
        if (cur == idx) {
            if (*vs == '"' && ve > vs + 1 && ve[-1] == '"') {
                return _cadl_json_unescape(vs + 1, ve - 1);
            }
            size_t n = (size_t)(ve - vs);
            char *out = _cadl_str_alloc(n + 1);
            memcpy(out, vs, n);
            out[n] = '\0';
            return out;
        }
        cur++;
        p = _cadl_json_skip_ws(ve);
        if (*p == ',') p = _cadl_json_skip_ws(p + 1);
        else break;
    }
    return "";
}

static inline const char *json_escape(const char *s) {
    if (!s) return "";
    size_t n = strlen(s);
    char *out = _cadl_str_alloc(n * 2 + 1);
    size_t oi = 0;
    for (size_t i = 0; i < n; i++) {
        char c = s[i];
        if (c == '"' || c == '\\') { out[oi++] = '\\'; out[oi++] = c; }
        else if (c == '\n') { out[oi++] = '\\'; out[oi++] = 'n'; }
        else if (c == '\r') { out[oi++] = '\\'; out[oi++] = 'r'; }
        else if (c == '\t') { out[oi++] = '\\'; out[oi++] = 't'; }
        else out[oi++] = c;
    }
    out[oi] = '\0';
    return out;
}


static inline uint32_t _cadl_hash_str(const char *s) {
    uint32_t h = 2166136261u;
    if (!s) return h;
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        h ^= (uint32_t)(*p);
        h *= 16777619u;
    }
    return h;
}
static inline char *_cadl_strdup(const char *s) {
    if (!s) s = "";
    size_t n = strlen(s) + 1;
    char *out = (char *)malloc(n);
    if (!out) { fprintf(stderr, "CADL OOM in _cadl_strdup\n"); exit(1); }
    memcpy(out, s, n);
    return out;
}

// Built-in Vec<str> (always available for str_split)
typedef struct { int32_t len; int32_t cap; const char **data; } Vec_str_Data;
typedef Vec_str_Data *Vec_str;
static inline Vec_str Vec_str_create(void) {
    Vec_str v = (Vec_str)malloc(sizeof(Vec_str_Data));
    v->len = 0; v->cap = 8;
    v->data = (const char **)malloc((size_t)v->cap * sizeof(const char *));
#ifdef CADL_DEBUG
    cadl_dbg_track_alloc();
#endif
    return v;
}
static inline void Vec_str_push(Vec_str v, const char *val) {
    if (v->len >= v->cap) {
        v->cap = v->cap > 0 ? v->cap * 2 : 8;
        v->data = (const char **)realloc(v->data, (size_t)v->cap * sizeof(const char *));
    }
    v->data[v->len++] = val;
}
static inline const char *Vec_str_pop(Vec_str v) {
    if (v->len <= 0) { fprintf(stderr, "CADL Safety Panic: pop() on empty vec<str>!\n"); _CADL_PANIC_EXIT(); }
    return v->data[--v->len];
}
static inline void Vec_str_clear(Vec_str v) { v->len = 0; }
static inline void Vec_str_free(Vec_str v) { if (v) {
#ifdef CADL_DEBUG
    cadl_dbg_track_free();
#endif
    free(v->data); v->data = NULL; v->len = 0; v->cap = 0; free(v); } }
static inline const char **Vec_str_at(Vec_str v, int32_t i) {
    if (!v || i < 0 || i >= v->len) {
        fprintf(stderr, "CADL Safety Panic: vec<str> index %d out of bounds (len %d)!\n", i, v ? v->len : 0);
        _CADL_PANIC_EXIT();
    }
    return &v->data[i];
}
static inline const char **Vec_str_at_dbg(Vec_str v, int32_t i, const char *f, int line) {
    if (!v || i < 0 || i >= v->len) {
        fprintf(stderr, "CADL Debug Panic [%s:%d]: vec<str> index %d out of bounds (len %d)\n", f, line, i, v ? v->len : 0);
        _CADL_PANIC_EXIT();
    }
    return &v->data[i];
}

static inline Vec_str str_split(const char *s, const char *delim) {
    Vec_str out = Vec_str_create();
    if (!s) return out;
    size_t dlen = (delim && delim[0]) ? strlen(delim) : 0;
    if (dlen == 0) { Vec_str_push(out, s); return out; }
    const char *p = s;
    for (;;) {
        const char *hit = strstr(p, delim);
        if (!hit) {
            size_t rem = strlen(p);
            char *chunk = _cadl_str_alloc(rem + 1);
            memcpy(chunk, p, rem + 1);
            Vec_str_push(out, chunk);
            break;
        }
        size_t len = (size_t)(hit - p);
        char *chunk = _cadl_str_alloc(len + 1);
        memcpy(chunk, p, len);
        chunk[len] = '\0';
        Vec_str_push(out, chunk);
        p = hit + dlen;
    }
    return out;
}

static inline bool file_exists(const char *path) {
    if (!path) return false;
    FILE *f = fopen(path, "rb");
    if (!f) return false;
    fclose(f);
    return true;
}
static inline const char *file_read(const char *path) {
    if (!path) return "";
    FILE *f = fopen(path, "rb");
    if (!f) return "";
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz <= 0) { fclose(f); return ""; }
    char *buf = _cadl_str_alloc((size_t)sz + 1);
    if (!buf) { fclose(f); return ""; }
    size_t n = fread(buf, 1, (size_t)sz, f);
    buf[n] = '\0';
    fclose(f);
    return buf;
}
static inline bool file_write(const char *path, const char *content) {
    if (!path) return false;
    FILE *f = fopen(path, "wb");
    if (!f) return false;
    if (content) fwrite(content, 1, strlen(content), f);
    fclose(f);
    return true;
}
static inline bool file_append(const char *path, const char *content) {
    if (!path) return false;
    FILE *f = fopen(path, "ab");
    if (!f) return false;
    if (content) fwrite(content, 1, strlen(content), f);
    fclose(f);
    return true;
}

// Math, vec2 & collision helpers
static inline float abs_f32(float x) { return fabsf(x); }
static inline float min_f32(float a, float b) { return a < b ? a : b; }
static inline float max_f32(float a, float b) { return a > b ? a : b; }
static inline float clamp(float x, float lo, float hi) { return x < lo ? lo : (x > hi ? hi : x); }
static inline float lerp(float a, float b, float t) { return a + (b - a) * t; }
static inline float dist_sq(float x1, float y1, float x2, float y2) {
    float dx = x2 - x1, dy = y2 - y1;
    return dx * dx + dy * dy;
}
static inline float dist(float x1, float y1, float x2, float y2) {
    return sqrtf(dist_sq(x1, y1, x2, y2));
}
static inline float vec_len(float x, float y) { return sqrtf(x * x + y * y); }
static inline float vec_dot(float x1, float y1, float x2, float y2) { return x1 * x2 + y1 * y2; }
static inline float angle_to(float x1, float y1, float x2, float y2) { return atan2f(y2 - y1, x2 - x1); }
static inline bool circle_overlap(float x1, float y1, float r1, float x2, float y2, float r2) {
    float r = r1 + r2;
    return dist_sq(x1, y1, x2, y2) <= r * r;
}
static inline bool rect_overlap(float x1, float y1, float w1, float h1, float x2, float y2, float w2, float h2) {
    return x1 < x2 + w2 && x1 + w1 > x2 && y1 < y2 + h2 && y1 + h1 > y2;
}
static inline bool point_in_rect(float px, float py, float rx, float ry, float rw, float rh) {
    return px >= rx && px <= rx + rw && py >= ry && py <= ry + rh;
}
static inline bool point_in_circle(float px, float py, float cx, float cy, float r) {
    return dist_sq(px, py, cx, cy) <= r * r;
}

// --- Fast xorshift32 PRNG ---
static uint32_t _cadl_rng_state = 0xCAFEBABEu;
static inline uint32_t _cadl_rng_u32(void) {
    uint32_t x = _cadl_rng_state;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    _cadl_rng_state = x;
    return x;
}
static inline float rand_f32(void) {
    return (float)(_cadl_rng_u32() & 0x00FFFFFFu) / 16777216.0f;
}
static inline void rand_seed(int32_t seed) {
    uint32_t s = (uint32_t)seed;
    _cadl_rng_state = s ? s : 0xCAFEBABEu;
}
static inline int32_t rand_range_i32(int32_t lo, int32_t hi) {
    if (hi <= lo) return lo;
    uint32_t span = (uint32_t)((int64_t)hi - (int64_t)lo + 1);
    return lo + (int32_t)(_cadl_rng_u32() % span);
}
static inline float rand_range_f32(float lo, float hi) {
    return lo + (hi - lo) * rand_f32();
}
static inline float clamp_f32(float v, float lo, float hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}
static inline float smoothstep(float edge0, float edge1, float x) {
    float denom = edge1 - edge0;
    float t = denom != 0.0f ? clamp_f32((x - edge0) / denom, 0.0f, 1.0f) : (x >= edge1 ? 1.0f : 0.0f);
    return t * t * (3.0f - 2.0f * t);
}
static inline float remap(float v, float in_min, float in_max, float out_min, float out_max) {
    float denom = in_max - in_min;
    float t = denom != 0.0f ? (v - in_min) / denom : 0.0f;
    return out_min + (out_max - out_min) * t;
}

// --- High-Resolution Timer ---
#ifdef _WIN32
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0600
#endif
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <process.h>
#include <mmsystem.h>
#include <winhttp.h>
#include <GL/gl.h>
static inline double clock_ms(void) {
    LARGE_INTEGER freq, counter;
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&counter);
    return (double)counter.QuadPart * 1000.0 / (double)freq.QuadPart;
}
#else
#include <unistd.h>
#include <sys/types.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <netdb.h>
#include <pthread.h>
#include <poll.h>
#include <fcntl.h>
#include <dirent.h>
#include <sys/stat.h>
static inline double clock_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec / 1e6;
}
#endif

// --- Extended String, Path & Directory Standard Library ---
static inline bool str_starts_with(const char *s, const char *prefix) {
    if (!s || !prefix) return false;
    size_t lp = strlen(prefix);
    return strncmp(s, prefix, lp) == 0;
}
static inline bool str_ends_with(const char *s, const char *suffix) {
    if (!s || !suffix) return false;
    size_t ls = strlen(s), lsf = strlen(suffix);
    if (lsf > ls) return false;
    return memcmp(s + (ls - lsf), suffix, lsf) == 0;
}
static inline int32_t str_index_of(const char *s, const char *sub) {
    if (!s || !sub) return -1;
    const char *p = strstr(s, sub);
    return p ? (int32_t)(p - s) : -1;
}
static inline const char *str_to_lower(const char *s) {
    if (!s) return "";
    size_t n = strlen(s);
    char *out = _cadl_str_alloc(n + 1);
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        out[i] = (c >= 'A' && c <= 'Z') ? (char)(c + 32) : (char)c;
    }
    out[n] = '\0';
    return out;
}
static inline const char *str_to_upper(const char *s) {
    if (!s) return "";
    size_t n = strlen(s);
    char *out = _cadl_str_alloc(n + 1);
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        out[i] = (c >= 'a' && c <= 'z') ? (char)(c - 32) : (char)c;
    }
    out[n] = '\0';
    return out;
}
static inline const char *str_repeat(const char *s, int32_t count) {
    if (!s || count <= 0) return "";
    size_t ls = strlen(s);
    if (ls == 0) return "";
    size_t total = ls * (size_t)count;
    char *out = _cadl_str_alloc(total + 1);
    for (int32_t i = 0; i < count; i++) memcpy(out + (size_t)i * ls, s, ls);
    out[total] = '\0';
    return out;
}
static inline const char *str_replace(const char *s, const char *old_sub, const char *new_sub) {
    if (!s) return "";
    if (!old_sub || !*old_sub) return s;
    if (!new_sub) new_sub = "";
    size_t lo = strlen(old_sub), ln = strlen(new_sub);
    size_t cnt = 0;
    const char *p = s;
    while ((p = strstr(p, old_sub)) != NULL) { cnt++; p += lo; }
    if (cnt == 0) return s;
    size_t ls = strlen(s);
    size_t out_len = ls + cnt * ln - cnt * lo;
    char *out = _cadl_str_alloc(out_len + 1);
    char *dst = out;
    p = s;
    const char *hit;
    while ((hit = strstr(p, old_sub)) != NULL) {
        size_t seg = (size_t)(hit - p);
        memcpy(dst, p, seg); dst += seg;
        memcpy(dst, new_sub, ln); dst += ln;
        p = hit + lo;
    }
    size_t tail = strlen(p);
    memcpy(dst, p, tail + 1);
    return out;
}
static inline const char *str_join(Vec_str v, const char *sep) {
    if (!v || v->len <= 0) return "";
    if (!sep) sep = "";
    size_t lsep = strlen(sep);
    size_t total = 0;
    for (int32_t i = 0; i < v->len; i++) {
        if (i > 0) total += lsep;
        if (v->data[i]) total += strlen(v->data[i]);
    }
    char *out = _cadl_str_alloc(total + 1);
    char *dst = out;
    for (int32_t i = 0; i < v->len; i++) {
        if (i > 0 && lsep > 0) { memcpy(dst, sep, lsep); dst += lsep; }
        if (v->data[i]) { size_t l = strlen(v->data[i]); memcpy(dst, v->data[i], l); dst += l; }
    }
    *dst = '\0';
    return out;
}
static inline const char *path_join(const char *a, const char *b) {
    if (!a || !*a) return b ? b : "";
    if (!b || !*b) return a;
    size_t la = strlen(a), lb = strlen(b);
    while (la > 0 && (a[la - 1] == '/' || a[la - 1] == '\\')) la--;
    while (*b == '/' || *b == '\\') { b++; lb--; }
    char *out = _cadl_str_alloc(la + 1 + lb + 1);
    memcpy(out, a, la);
    out[la] = '/';
    memcpy(out + la + 1, b, lb);
    out[la + 1 + lb] = '\0';
    return out;
}
static inline const char *path_basename(const char *p) {
    if (!p || !*p) return "";
    size_t n = strlen(p);
    while (n > 1 && (p[n - 1] == '/' || p[n - 1] == '\\')) n--;
    size_t start = n;
    while (start > 0 && p[start - 1] != '/' && p[start - 1] != '\\') start--;
    size_t len = n - start;
    char *out = _cadl_str_alloc(len + 1);
    memcpy(out, p + start, len);
    out[len] = '\0';
    return out;
}
static inline const char *path_dirname(const char *p) {
    if (!p || !*p) return ".";
    size_t n = strlen(p);
    while (n > 1 && (p[n - 1] == '/' || p[n - 1] == '\\')) n--;
    while (n > 0 && p[n - 1] != '/' && p[n - 1] != '\\') n--;
    if (n == 0) return ".";
    while (n > 1 && (p[n - 1] == '/' || p[n - 1] == '\\')) n--;
    char *out = _cadl_str_alloc(n + 1);
    memcpy(out, p, n);
    out[n] = '\0';
    return out;
}
static inline const char *path_ext(const char *p) {
    const char *base = path_basename(p);
    const char *dot = strrchr(base, '.');
    if (!dot || dot == base) return "";
    size_t len = strlen(dot);
    char *out = _cadl_str_alloc(len + 1);
    memcpy(out, dot, len + 1);
    return out;
}
static inline bool dir_exists(const char *p) {
    if (!p || !*p) return false;
#ifdef _WIN32
    DWORD attr = GetFileAttributesA(p);
    return (attr != INVALID_FILE_ATTRIBUTES) && ((attr & FILE_ATTRIBUTE_DIRECTORY) != 0);
#else
    struct stat st;
    return stat(p, &st) == 0 && S_ISDIR(st.st_mode);
#endif
}
static inline bool dir_create(const char *p) {
    if (!p || !*p) return false;
    if (dir_exists(p)) return true;
#ifdef _WIN32
    return CreateDirectoryA(p, NULL) != 0;
#else
    return mkdir(p, 0755) == 0;
#endif
}
static inline Vec_str dir_list(const char *p) {
    Vec_str v = Vec_str_create();
    if (!p || !*p) return v;
#ifdef _WIN32
    const char *pat = path_join(p, "*");
    WIN32_FIND_DATAA fd;
    HANDLE h = FindFirstFileA(pat, &fd);
    if (h != INVALID_HANDLE_VALUE) {
        do {
            if (strcmp(fd.cFileName, ".") != 0 && strcmp(fd.cFileName, "..") != 0) {
                size_t l = strlen(fd.cFileName);
                char *copy = _cadl_str_alloc(l + 1);
                memcpy(copy, fd.cFileName, l + 1);
                Vec_str_push(v, copy);
            }
        } while (FindNextFileA(h, &fd));
        FindClose(h);
    }
#else
    DIR *d = opendir(p);
    if (d) {
        struct dirent *ent;
        while ((ent = readdir(d)) != NULL) {
            if (strcmp(ent->d_name, ".") != 0 && strcmp(ent->d_name, "..") != 0) {
                size_t l = strlen(ent->d_name);
                char *copy = _cadl_str_alloc(l + 1);
                memcpy(copy, ent->d_name, l + 1);
                Vec_str_push(v, copy);
            }
        }
        closedir(d);
    }
#endif
    return v;
}

// =====================================================================
// Standard library runtime (crypto, time, csv, regex)
// Zero external DLLs, pure ISO C99 + Win32/POSIX OS RNG/time.
// =====================================================================

#ifdef _WIN32
#include <wincrypt.h>
#endif
// --- std_crypto: FIPS 180-4 SHA-256, HMAC-SHA256, ct_eq, CSPRNG ---
typedef struct {
    uint32_t state[8];
    uint64_t count;
    uint8_t buf[64];
} _CadlSha256Ctx;

static const uint32_t _cadl_sha256_k[64] = {
    0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
    0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
    0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
    0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
    0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
    0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
    0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
    0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u
};

static inline uint32_t _cadl_rotr32(uint32_t x, uint32_t n) { return (x >> n) | (x << (32u - n)); }

static void _cadl_sha256_block(_CadlSha256Ctx *ctx, const uint8_t blk[64]) {
    uint32_t w[64];
    for (int i = 0; i < 16; i++) {
        w[i] = ((uint32_t)blk[i * 4] << 24) | ((uint32_t)blk[i * 4 + 1] << 16) |
               ((uint32_t)blk[i * 4 + 2] << 8) | (uint32_t)blk[i * 4 + 3];
    }
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = _cadl_rotr32(w[i - 15], 7) ^ _cadl_rotr32(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = _cadl_rotr32(w[i - 2], 17) ^ _cadl_rotr32(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = ctx->state[0], b = ctx->state[1], c = ctx->state[2], d = ctx->state[3];
    uint32_t e = ctx->state[4], f = ctx->state[5], g = ctx->state[6], h = ctx->state[7];
    for (int i = 0; i < 64; i++) {
        uint32_t S1 = _cadl_rotr32(e, 6) ^ _cadl_rotr32(e, 11) ^ _cadl_rotr32(e, 25);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t t1 = h + S1 + ch + _cadl_sha256_k[i] + w[i];
        uint32_t S0 = _cadl_rotr32(a, 2) ^ _cadl_rotr32(a, 13) ^ _cadl_rotr32(a, 22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = S0 + maj;
        h = g; g = f; f = e; e = d + t1;
        d = c; c = b; b = a; a = t1 + t2;
    }
    ctx->state[0] += a; ctx->state[1] += b; ctx->state[2] += c; ctx->state[3] += d;
    ctx->state[4] += e; ctx->state[5] += f; ctx->state[6] += g; ctx->state[7] += h;
}

static void _cadl_sha256_init(_CadlSha256Ctx *ctx) {
    ctx->state[0] = 0x6a09e667u; ctx->state[1] = 0xbb67ae85u;
    ctx->state[2] = 0x3c6ef372u; ctx->state[3] = 0xa54ff53au;
    ctx->state[4] = 0x510e527fu; ctx->state[5] = 0x9b05688cu;
    ctx->state[6] = 0x1f83d9abu; ctx->state[7] = 0x5be0cd19u;
    ctx->count = 0;
}

static void _cadl_sha256_update(_CadlSha256Ctx *ctx, const uint8_t *data, size_t len) {
    size_t idx = (size_t)(ctx->count & 63u);
    ctx->count += (uint64_t)len;
    size_t part = 64u - idx;
    size_t i = 0;
    if (len >= part) {
        memcpy(ctx->buf + idx, data, part);
        _cadl_sha256_block(ctx, ctx->buf);
        for (i = part; i + 63u < len; i += 64u) _cadl_sha256_block(ctx, data + i);
        idx = 0;
    }
    if (i < len) memcpy(ctx->buf + idx, data + i, len - i);
}

static void _cadl_sha256_final(_CadlSha256Ctx *ctx, uint8_t out[32]) {
    uint64_t bits = ctx->count * 8u;
    size_t idx = (size_t)(ctx->count & 63u);
    ctx->buf[idx++] = 0x80u;
    if (idx > 56u) {
        while (idx < 64u) ctx->buf[idx++] = 0;
        _cadl_sha256_block(ctx, ctx->buf);
        idx = 0;
    }
    while (idx < 56u) ctx->buf[idx++] = 0;
    for (int i = 0; i < 8; i++) ctx->buf[56 + i] = (uint8_t)(bits >> (56 - i * 8));
    _cadl_sha256_block(ctx, ctx->buf);
    for (int i = 0; i < 8; i++) {
        out[i * 4]     = (uint8_t)(ctx->state[i] >> 24);
        out[i * 4 + 1] = (uint8_t)(ctx->state[i] >> 16);
        out[i * 4 + 2] = (uint8_t)(ctx->state[i] >> 8);
        out[i * 4 + 3] = (uint8_t)(ctx->state[i]);
    }
}

static inline const char *_cadl_bytes_to_hex(const uint8_t *b, size_t n) {
    static const char hx[] = "0123456789abcdef";
    char *out = _cadl_str_alloc(n * 2u + 1u);
    for (size_t i = 0; i < n; i++) {
        out[i * 2u] = hx[(b[i] >> 4) & 0x0Fu];
        out[i * 2u + 1u] = hx[b[i] & 0x0Fu];
    }
    out[n * 2u] = '\0';
    return out;
}

static inline const char *_cadl_sha256_hex(const char *s) {
    if (!s) s = "";
    _CadlSha256Ctx ctx;
    uint8_t digest[32];
    _cadl_sha256_init(&ctx);
    _cadl_sha256_update(&ctx, (const uint8_t *)s, strlen(s));
    _cadl_sha256_final(&ctx, digest);
    return _cadl_bytes_to_hex(digest, 32u);
}

static inline const char *_cadl_hmac_sha256_hex(const char *key, const char *msg) {
    if (!key) key = "";
    if (!msg) msg = "";
    uint8_t kblk[64];
    memset(kblk, 0, sizeof(kblk));
    size_t klen = strlen(key);
    if (klen > 64u) {
        _CadlSha256Ctx kctx;
        _cadl_sha256_init(&kctx);
        _cadl_sha256_update(&kctx, (const uint8_t *)key, klen);
        _cadl_sha256_final(&kctx, kblk);
    } else {
        memcpy(kblk, key, klen);
    }
    uint8_t ipad[64], opad[64];
    for (int i = 0; i < 64; i++) { ipad[i] = kblk[i] ^ 0x36u; opad[i] = kblk[i] ^ 0x5cu; }
    uint8_t inner[32], outer[32];
    _CadlSha256Ctx ctx;
    _cadl_sha256_init(&ctx);
    _cadl_sha256_update(&ctx, ipad, 64u);
    _cadl_sha256_update(&ctx, (const uint8_t *)msg, strlen(msg));
    _cadl_sha256_final(&ctx, inner);
    _cadl_sha256_init(&ctx);
    _cadl_sha256_update(&ctx, opad, 64u);
    _cadl_sha256_update(&ctx, inner, 32u);
    _cadl_sha256_final(&ctx, outer);
    return _cadl_bytes_to_hex(outer, 32u);
}

static inline bool _cadl_ct_eq(const char *a, const char *b) {
    if (!a) a = "";
    if (!b) b = "";
    size_t la = strlen(a), lb = strlen(b);
    size_t n = la > lb ? la : lb;
    uint8_t diff = (uint8_t)(la != lb ? 1 : 0);
    for (size_t i = 0; i < n; i++) {
        uint8_t ca = i < la ? (uint8_t)a[i] : 0u;
        uint8_t cb = i < lb ? (uint8_t)b[i] : 0u;
        diff |= (uint8_t)(ca ^ cb);
    }
    return diff == 0u;
}

static inline const char *_cadl_rand_hex(int32_t nbytes) {
    if (nbytes < 1) nbytes = 1;
    if (nbytes > 256) nbytes = 256;
    uint8_t buf[256];
    memset(buf, 0, (size_t)nbytes);
#ifdef _WIN32
    HCRYPTPROV hprov = 0;
    if (CryptAcquireContextA(&hprov, NULL, NULL, PROV_RSA_FULL, CRYPT_VERIFYCONTEXT | CRYPT_SILENT)) {
        CryptGenRandom(hprov, (DWORD)nbytes, buf);
        CryptReleaseContext(hprov, 0);
    } else {
        uint64_t seed = (uint64_t)GetTickCount64() ^ (uint64_t)(uintptr_t)&buf;
        for (int32_t i = 0; i < nbytes; i++) { seed = seed * 6364136223846793005ULL + 1442695040888963407ULL; buf[i] = (uint8_t)(seed >> 33); }
    }
#else
    FILE *fp = fopen("/dev/urandom", "rb");
    if (fp) {
        size_t got = fread(buf, 1, (size_t)nbytes, fp);
        (void)got;
        fclose(fp);
    } else {
        uint64_t seed = (uint64_t)time(NULL) ^ (uint64_t)(uintptr_t)&buf;
        for (int32_t i = 0; i < nbytes; i++) { seed = seed * 6364136223846793005ULL + 1442695040888963407ULL; buf[i] = (uint8_t)(seed >> 33); }
    }
#endif
    return _cadl_bytes_to_hex(buf, (size_t)nbytes);
}

// --- std_time: Unix epoch, UTC ISO-8601, sleep ---
static inline int64_t _cadl_unix_secs(void) {
    return (int64_t)time(NULL);
}

static inline int64_t _cadl_unix_ms(void) {
#ifdef _WIN32
    FILETIME ft;
    GetSystemTimeAsFileTime(&ft);
    uint64_t t = (((uint64_t)ft.dwHighDateTime) << 32) | (uint64_t)ft.dwLowDateTime;
    return (int64_t)((t - 116444736000000000ULL) / 10000ULL);
#else
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (int64_t)ts.tv_sec * 1000LL + (int64_t)(ts.tv_nsec / 1000000L);
#endif
}

static inline const char *_cadl_unix_to_iso(int64_t secs) {
    time_t tt = (time_t)secs;
    struct tm tmv;
#ifdef _WIN32
    gmtime_s(&tmv, &tt);
#else
    gmtime_r(&tt, &tmv);
#endif
    char *out = _cadl_str_alloc(32u);
    strftime(out, 32u, "%Y-%m-%dT%H:%M:%SZ", &tmv);
    return out;
}

static inline const char *_cadl_iso_utc_now(void) {
    return _cadl_unix_to_iso(_cadl_unix_secs());
}

static inline void _cadl_sleep_ms(int32_t ms) {
    if (ms <= 0) return;
#ifdef _WIN32
    Sleep((DWORD)ms);
#else
    struct timespec ts;
    ts.tv_sec = ms / 1000;
    ts.tv_nsec = (long)(ms % 1000) * 1000000L;
    nanosleep(&ts, NULL);
#endif
}

// --- std_csv: RFC 4180 CSV parser & escaper ---
static inline int32_t _cadl_csv_count_cols(const char *line) {
    if (!line || !*line) return 0;
    int32_t cols = 1;
    bool in_q = false;
    for (const char *p = line; *p; p++) {
        if (*p == '"') {
            if (in_q && p[1] == '"') { p++; continue; }
            in_q = !in_q;
        } else if (*p == ',' && !in_q) {
            cols++;
        }
    }
    return cols;
}

static inline const char *_cadl_csv_get(const char *line, int32_t target_col) {
    if (!line || target_col < 0) return "";
    int32_t col = 0;
    bool in_q = false;
    const char *p = line;
    while (*p && col < target_col) {
        if (*p == '"') {
            if (in_q && p[1] == '"') { p += 2; continue; }
            in_q = !in_q;
        } else if (*p == ',' && !in_q) {
            col++;
        }
        p++;
    }
    if (col != target_col) return "";
    size_t max_len = strlen(p);
    char *out = _cadl_str_alloc(max_len + 1u);
    size_t oi = 0;
    in_q = false;
    if (*p == '"') { in_q = true; p++; }
    while (*p) {
        if (in_q) {
            if (*p == '"') {
                if (p[1] == '"') { out[oi++] = '"'; p += 2; continue; }
                in_q = false; p++;
                if (*p == ',' || *p == '\r' || *p == '\n' || !*p) break;
                continue;
            }
            out[oi++] = *p++;
        } else {
            if (*p == ',' || *p == '\r' || *p == '\n') break;
            out[oi++] = *p++;
        }
    }
    out[oi] = '\0';
    return out;
}

static inline const char *_cadl_csv_escape(const char *field) {
    if (!field) return "";
    bool needs_q = false;
    size_t extra = 0;
    size_t len = strlen(field);
    for (size_t i = 0; i < len; i++) {
        if (field[i] == '"') { needs_q = true; extra++; }
        else if (field[i] == ',' || field[i] == '\n' || field[i] == '\r') { needs_q = true; }
    }
    if (!needs_q) {
        char *out = _cadl_str_alloc(len + 1u);
        memcpy(out, field, len + 1u);
        return out;
    }
    char *out = _cadl_str_alloc(len + extra + 3u);
    size_t oi = 0;
    out[oi++] = '"';
    for (size_t i = 0; i < len; i++) {
        if (field[i] == '"') { out[oi++] = '"'; out[oi++] = '"'; }
        else out[oi++] = field[i];
    }
    out[oi++] = '"';
    out[oi] = '\0';
    return out;
}

static inline int32_t _cadl_csv_count_rows(const char *text) {
    if (!text || !*text) return 0;
    int32_t rows = 0;
    const char *p = text;
    while (*p) {
        if (*p == '\n' || *p == '\r') { p++; continue; }
        rows++;
        while (*p && *p != '\n' && *p != '\r') p++;
    }
    return rows;
}

static inline const char *_cadl_csv_row(const char *text, int32_t target_row) {
    if (!text || target_row < 0) return "";
    int32_t row = 0;
    const char *p = text;
    while (*p) {
        if (*p == '\n' || *p == '\r') { p++; continue; }
        const char *start = p;
        while (*p && *p != '\n' && *p != '\r') p++;
        if (row == target_row) {
            size_t len = (size_t)(p - start);
            char *out = _cadl_str_alloc(len + 1u);
            memcpy(out, start, len);
            out[len] = '\0';
            return out;
        }
        row++;
    }
    return "";
}

// --- std_regex: lightweight backtracking regex engine (^, $, ., *, +, ?, [...], \d/\w/\s) ---
static int _cadl_re_atom_match(const char *pat, char ch, size_t *atom_len) {
    if (pat[0] == '.') { *atom_len = 1; return ch != '\n' && ch != '\0'; }
    if (pat[0] == '\\' && pat[1] != '\0') {
        *atom_len = 2;
        char c = pat[1];
        if (c == 'd') return ch >= '0' && ch <= '9';
        if (c == 'D') return ch != '\0' && !(ch >= '0' && ch <= '9');
        if (c == 'w') return (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9') || ch == '_';
        if (c == 'W') return ch != '\0' && !((ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9') || ch == '_');
        if (c == 's') return ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r';
        if (c == 'S') return ch != '\0' && !(ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r');
        return ch == c;
    }
    if (pat[0] == '[') {
        bool neg = false;
        const char *q = pat + 1;
        if (*q == '^') { neg = true; q++; }
        bool matched = false;
        while (*q && *q != ']') {
            if (q[1] == '-' && q[2] && q[2] != ']') {
                if (ch >= q[0] && ch <= q[2]) matched = true;
                q += 3;
            } else {
                if (ch == *q) matched = true;
                q++;
            }
        }
        *atom_len = (*q == ']') ? (size_t)((q - pat) + 1) : 1u;
        if (ch == '\0') return 0;
        return neg ? !matched : matched;
    }
    *atom_len = 1;
    return ch == pat[0];
}

static const char *_cadl_re_match_here(const char *pat, const char *text) {
    if (pat[0] == '\0') return text;
    if (pat[0] == '$' && pat[1] == '\0') return (*text == '\0') ? text : NULL;
    size_t alen = 0;
    (void)_cadl_re_atom_match(pat, 'a', &alen);
    char quant = pat[alen];
    if (quant == '*' || quant == '+') {
        const char *rest = pat + alen + 1;
        const char *t = text;
        if (quant == '+') {
            size_t dummy = 0;
            if (!*t || !_cadl_re_atom_match(pat, *t, &dummy)) return NULL;
            t++;
        }
        const char *start_t = t;
        while (*t) {
            size_t dummy = 0;
            if (!_cadl_re_atom_match(pat, *t, &dummy)) break;
            t++;
        }
        for (const char *cur = t; cur >= start_t; cur--) {
            const char *endp = _cadl_re_match_here(rest, cur);
            if (endp) return endp;
        }
        return NULL;
    }
    if (quant == '?') {
        const char *rest = pat + alen + 1;
        size_t dummy = 0;
        if (*text && _cadl_re_atom_match(pat, *text, &dummy)) {
            const char *endp = _cadl_re_match_here(rest, text + 1);
            if (endp) return endp;
        }
        return _cadl_re_match_here(rest, text);
    }
    size_t dummy = 0;
    if (*text && _cadl_re_atom_match(pat, *text, &dummy)) {
        return _cadl_re_match_here(pat + alen, text + 1);
    }
    return NULL;
}

static bool _cadl_re_search(const char *pat, const char *text, int32_t *out_start, int32_t *out_end) {
    if (!pat || !text) return false;
    if (pat[0] == '^') {
        const char *endp = _cadl_re_match_here(pat + 1, text);
        if (endp) {
            if (out_start) *out_start = 0;
            if (out_end) *out_end = (int32_t)(endp - text);
            return true;
        }
        return false;
    }
    const char *p = text;
    for (;;) {
        const char *endp = _cadl_re_match_here(pat, p);
        if (endp) {
            if (out_start) *out_start = (int32_t)(p - text);
            if (out_end) *out_end = (int32_t)(endp - text);
            return true;
        }
        if (*p == '\0') break;
        p++;
    }
    return false;
}

static inline bool _cadl_regex_match(const char *pat, const char *text) {
    return _cadl_re_search(pat, text, NULL, NULL);
}

static inline bool _cadl_regex_full_match(const char *pat, const char *text) {
    if (!pat || !text) return false;
    const char *p = (pat[0] == '^') ? pat + 1 : pat;
    const char *endp = _cadl_re_match_here(p, text);
    return endp && *endp == '\0';
}

static inline int32_t _cadl_regex_find_pos(const char *pat, const char *text) {
    int32_t st = -1;
    if (_cadl_re_search(pat, text, &st, NULL)) return st;
    return -1;
}

static inline const char *_cadl_regex_replace_first(const char *pat, const char *text, const char *repl) {
    if (!text) return "";
    if (!repl) repl = "";
    int32_t st = -1, en = -1;
    if (!_cadl_re_search(pat, text, &st, &en)) {
        size_t len = strlen(text);
        char *out = _cadl_str_alloc(len + 1u);
        memcpy(out, text, len + 1u);
        return out;
    }
    size_t tl = strlen(text), rl = strlen(repl);
    size_t out_len = (size_t)st + rl + (tl - (size_t)en);
    char *out = _cadl_str_alloc(out_len + 1u);
    memcpy(out, text, (size_t)st);
    memcpy(out + st, repl, rl);
    memcpy(out + st + rl, text + en, tl - (size_t)en + 1u);
    return out;
}

static inline int64_t time_ms(void) {
    return (int64_t)clock_ms();
}

static inline void sleep_ms(int32_t ms) {
    if (ms <= 0) return;
#ifdef _WIN32
    Sleep((DWORD)ms);
#else
    struct timespec ts;
    ts.tv_sec = ms / 1000;
    ts.tv_nsec = (long)(ms % 1000) * 1000000L;
    nanosleep(&ts, NULL);
#endif
}

// =====================================================================
// TCP & HTTP/1.1 runtime
// =====================================================================
#ifdef _WIN32
typedef SOCKET _cadl_raw_sock_t;
#define _CADL_INVALID_SOCK INVALID_SOCKET
#define _cadl_close_raw_sock(s) closesocket(s)
static int _cadl_wsa_inited = 0;
static inline void _cadl_net_init(void) {
    if (!_cadl_wsa_inited) {
        WSADATA wsa;
        WSAStartup(MAKEWORD(2, 2), &wsa);
        _cadl_wsa_inited = 1;
    }
}
#else
typedef int _cadl_raw_sock_t;
#define _CADL_INVALID_SOCK (-1)
#define _cadl_close_raw_sock(s) close(s)
static inline void _cadl_net_init(void) {}
#endif

#define _CADL_MAX_SOCKS 1024
static _cadl_raw_sock_t _cadl_sock_tbl[_CADL_MAX_SOCKS];
static uint8_t _cadl_sock_used[_CADL_MAX_SOCKS];

static inline int32_t _cadl_sock_alloc(_cadl_raw_sock_t raw) {
    if (raw == _CADL_INVALID_SOCK) return -1;
    for (int32_t i = 1; i < _CADL_MAX_SOCKS; i++) {
        if (!_cadl_sock_used[i]) {
            _cadl_sock_used[i] = 1;
            _cadl_sock_tbl[i] = raw;
            return i;
        }
    }
    _cadl_close_raw_sock(raw);
    return -1;
}

static inline _cadl_raw_sock_t _cadl_sock_get(int32_t fd) {
    if (fd <= 0 || fd >= _CADL_MAX_SOCKS || !_cadl_sock_used[fd]) return _CADL_INVALID_SOCK;
    return _cadl_sock_tbl[fd];
}

static inline void tcp_close(int32_t fd) {
    if (fd > 0 && fd < _CADL_MAX_SOCKS && _cadl_sock_used[fd]) {
        _cadl_close_raw_sock(_cadl_sock_tbl[fd]);
        _cadl_sock_used[fd] = 0;
        _cadl_sock_tbl[fd] = _CADL_INVALID_SOCK;
    }
}

static inline int32_t tcp_listen(int32_t port) {
    _cadl_net_init();
    _cadl_raw_sock_t s = socket(AF_INET, SOCK_STREAM, 0);
    if (s == _CADL_INVALID_SOCK) return -1;
    int opt = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, (const char *)&opt, sizeof(opt));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons((uint16_t)port);
    if (bind(s, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        _cadl_close_raw_sock(s);
        return -1;
    }
    if (listen(s, 64) != 0) {
        _cadl_close_raw_sock(s);
        return -1;
    }
    return _cadl_sock_alloc(s);
}

static inline int32_t tcp_accept(int32_t server_fd) {
    _cadl_raw_sock_t srv = _cadl_sock_get(server_fd);
    if (srv == _CADL_INVALID_SOCK) return -1;
    struct sockaddr_in caddr;
    socklen_t clen = sizeof(caddr);
    _cadl_raw_sock_t c = accept(srv, (struct sockaddr *)&caddr, &clen);
    return _cadl_sock_alloc(c);
}

static inline int32_t tcp_connect(const char *host, int32_t port) {
    _cadl_net_init();
    if (!host) return -1;
    struct addrinfo hints, *res = NULL;
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    char port_str[16];
    snprintf(port_str, sizeof(port_str), "%d", port);
    if (getaddrinfo(host, port_str, &hints, &res) != 0 || !res) return -1;
    _cadl_raw_sock_t s = socket(res->ai_family, res->ai_socktype, res->ai_protocol);
    if (s == _CADL_INVALID_SOCK) { freeaddrinfo(res); return -1; }
    if (connect(s, res->ai_addr, (int)res->ai_addrlen) != 0) {
        _cadl_close_raw_sock(s);
        freeaddrinfo(res);
        return -1;
    }
    freeaddrinfo(res);
    return _cadl_sock_alloc(s);
}

static inline int32_t tcp_send(int32_t fd, const char *data) {
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    if (s == _CADL_INVALID_SOCK || !data) return -1;
    size_t total = strlen(data), sent = 0;
    while (sent < total) {
        int n = (int)send(s, data + sent, (int)(total - sent), 0);
        if (n <= 0) return -1;
        sent += (size_t)n;
    }
    return (int32_t)sent;
}

static inline const char *tcp_recv(int32_t fd, int32_t max_bytes) {
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    if (s == _CADL_INVALID_SOCK || max_bytes <= 0) return "";
    char *buf = _cadl_str_alloc((size_t)max_bytes + 1);
    int n = (int)recv(s, buf, max_bytes, 0);
    if (n <= 0) { buf[0] = '\0'; return buf; }
    buf[n] = '\0';
    return buf;
}

static inline const char *_cadl_http_status_text(int32_t code) {
    if (code == 200) return "OK";
    if (code == 201) return "Created";
    if (code == 204) return "No Content";
    if (code == 400) return "Bad Request";
    if (code == 401) return "Unauthorized";
    if (code == 403) return "Forbidden";
    if (code == 404) return "Not Found";
    if (code == 500) return "Internal Server Error";
    return "OK";
}

static inline int32_t http_reply(int32_t fd, int32_t status, const char *content_type, const char *body) {
    if (!content_type) content_type = "text/plain";
    if (!body) body = "";
    size_t blen = strlen(body);
    char hdr[512];
    int hlen = snprintf(hdr, sizeof(hdr),
        "HTTP/1.1 %d %s\r\n"
        "Content-Type: %s\r\n"
        "Content-Length: %zu\r\n"
        "Connection: close\r\n"
        "Server: CADL/3.0\r\n\r\n",
        status, _cadl_http_status_text(status), content_type, blen);
    if (hlen < 0) return -1;
    char *full = _cadl_str_alloc((size_t)hlen + blen + 1);
    memcpy(full, hdr, (size_t)hlen);
    memcpy(full + hlen, body, blen + 1);
    return tcp_send(fd, full);
}

static inline const char *http_req_method(const char *raw) {
    if (!raw) return "";
    const char *sp = strchr(raw, ' ');
    if (!sp) return "";
    size_t n = (size_t)(sp - raw);
    char *out = _cadl_str_alloc(n + 1);
    memcpy(out, raw, n);
    out[n] = '\0';
    return out;
}

static inline const char *http_req_path(const char *raw) {
    if (!raw) return "/";
    const char *sp1 = strchr(raw, ' ');
    if (!sp1) return "/";
    sp1++;
    const char *sp2 = strchr(sp1, ' ');
    if (!sp2) return "/";
    size_t n = (size_t)(sp2 - sp1);
    char *out = _cadl_str_alloc(n + 1);
    memcpy(out, sp1, n);
    out[n] = '\0';
    return out;
}

static inline const char *http_req_body(const char *raw) {
    if (!raw) return "";
    const char *sep = strstr(raw, "\r\n\r\n");
    if (sep) return sep + 4;
    sep = strstr(raw, "\n\n");
    if (sep) return sep + 2;
    return "";
}

static inline const char *_cadl_http_request(const char *method, const char *host, int32_t port, const char *path, const char *body) {
    int32_t fd = tcp_connect(host, port);
    if (fd < 0) return "";
    if (!path || !*path) path = "/";
    if (!body) body = "";
    size_t blen = strlen(body);
    char hdr[1024];
    int hlen = snprintf(hdr, sizeof(hdr),
        "%s %s HTTP/1.1\r\n"
        "Host: %s:%d\r\n"
        "User-Agent: CADL/3.0\r\n"
        "Content-Type: application/json\r\n"
        "Content-Length: %zu\r\n"
        "Connection: close\r\n\r\n",
        method, path, host, port, blen);
    char *req = _cadl_str_alloc((size_t)hlen + blen + 1);
    memcpy(req, hdr, (size_t)hlen);
    memcpy(req + hlen, body, blen + 1);
    tcp_send(fd, req);

    size_t cap = 4096, len = 0;
    char *resp = (char *)malloc(cap);
    if (!resp) { tcp_close(fd); return ""; }
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    for (;;) {
        if (len + 2048 >= cap) {
            cap *= 2;
            resp = (char *)realloc(resp, cap);
        }
        int n = (int)recv(s, resp + len, (int)(cap - len - 1), 0);
        if (n <= 0) break;
        len += (size_t)n;
    }
    resp[len] = '\0';
    tcp_close(fd);
    const char *b = http_req_body(resp);
    size_t out_n = strlen(b);
    char *out = _cadl_str_alloc(out_n + 1);
    memcpy(out, b, out_n + 1);
    free(resp);
    return out;
}

static inline const char *http_get(const char *host, int32_t port, const char *path) {
    return _cadl_http_request("GET", host, port, path, "");
}

static inline const char *http_post(const char *host, int32_t port, const char *path, const char *body) {
    return _cadl_http_request("POST", host, port, path, body);
}

// =====================================================================
// OS threads, mutexes, channels & shared slots
// =====================================================================
#ifdef _WIN32
static volatile LONG _cadl_rt_spin = 0;
static void _cadl_rt_lock(void) { while (InterlockedExchange(&_cadl_rt_spin, 1) != 0) { Sleep(0); } }
static void _cadl_rt_unlock(void) { InterlockedExchange(&_cadl_rt_spin, 0); }
#else
static pthread_mutex_t _cadl_rt_mtx = PTHREAD_MUTEX_INITIALIZER;
static void _cadl_rt_lock(void) { pthread_mutex_lock(&_cadl_rt_mtx); }
static void _cadl_rt_unlock(void) { pthread_mutex_unlock(&_cadl_rt_mtx); }
#endif

#if defined(CADL_DEBUG) && defined(_WIN32)
static DWORD _cadl_dbg_tls_idx = TLS_OUT_OF_INDEXES;
static _CadlDbgTls *_cadl_dbg_tls_head = NULL;
static _CadlDbgTls *_cadl_dbg_tls_get(void) {
    DWORD idx = _cadl_dbg_tls_idx;
    if (idx == TLS_OUT_OF_INDEXES) {
        _cadl_rt_lock();
        if (_cadl_dbg_tls_idx == TLS_OUT_OF_INDEXES) {
            _cadl_dbg_tls_idx = TlsAlloc();
            _cadl_register_atexit_locked();
        }
        idx = _cadl_dbg_tls_idx;
        _cadl_rt_unlock();
        if (idx == TLS_OUT_OF_INDEXES) return NULL;
    }
    _CadlDbgTls *t = (_CadlDbgTls *)TlsGetValue(idx);
    if (!t) {
        t = (_CadlDbgTls *)calloc(1, sizeof(_CadlDbgTls));
        if (!t) return NULL;
        TlsSetValue(idx, t);
        _cadl_rt_lock();
        t->next = _cadl_dbg_tls_head;
        _cadl_dbg_tls_head = t;
        _cadl_rt_unlock();
    }
    return t;
}
static void _cadl_dbg_tls_cleanup(void) {
    _cadl_rt_lock();
    _CadlDbgTls *c = _cadl_dbg_tls_head;
    _cadl_dbg_tls_head = NULL;
    DWORD idx = _cadl_dbg_tls_idx;
    _cadl_dbg_tls_idx = TLS_OUT_OF_INDEXES;
    _cadl_rt_unlock();
    while (c) {
        _CadlDbgTls *nxt = c->next;
        free(c);
        c = nxt;
    }
    if (idx != TLS_OUT_OF_INDEXES) TlsFree(idx);
}
#endif

// Thread-safe shared integer slots (0..255) for passing channel/mutex IDs & atomic counters
static int32_t _cadl_shared_slots[256];
static inline void shared_set(int32_t slot, int32_t val) {
    if (slot < 0 || slot >= 256) return;
    _cadl_rt_lock();
    _cadl_shared_slots[slot] = val;
    _cadl_rt_unlock();
}
static inline int32_t shared_get(int32_t slot) {
    if (slot < 0 || slot >= 256) return 0;
    _cadl_rt_lock();
    int32_t v = _cadl_shared_slots[slot];
    _cadl_rt_unlock();
    return v;
}
static inline int32_t shared_add(int32_t slot, int32_t delta) {
    if (slot < 0 || slot >= 256) return 0;
    _cadl_rt_lock();
    _cadl_shared_slots[slot] += delta;
    int32_t v = _cadl_shared_slots[slot];
    _cadl_rt_unlock();
    return v;
}

// --- Native OS Threads ---
typedef struct {
    void (*fn)(int32_t);
    int32_t arg;
} _CadlThreadStart;

#define _CADL_MAX_THREADS 512
#ifdef _WIN32
static HANDLE _cadl_threads[_CADL_MAX_THREADS];
static uint8_t _cadl_thread_used[_CADL_MAX_THREADS];
static unsigned __stdcall _cadl_thread_entry(void *p) {
    _CadlThreadStart *s = (_CadlThreadStart *)p;
    void (*fn)(int32_t) = s->fn;
    int32_t arg = s->arg;
    free(s);
    fn(arg);
    return 0;
}
static inline int32_t _cadl_thread_spawn(void (*fn)(int32_t), int32_t arg) {
    _CadlThreadStart *s = (_CadlThreadStart *)malloc(sizeof(_CadlThreadStart));
    if (!s) return -1;
    s->fn = fn; s->arg = arg;
    _cadl_rt_lock();
    int32_t id = -1;
    for (int32_t i = 1; i < _CADL_MAX_THREADS; i++) {
        if (!_cadl_thread_used[i]) { _cadl_thread_used[i] = 1; id = i; break; }
    }
    _cadl_rt_unlock();
    if (id < 0) { free(s); return -1; }
    HANDLE h = (HANDLE)_beginthreadex(NULL, 0, _cadl_thread_entry, s, 0, NULL);
    if (!h) {
        free(s);
        _cadl_rt_lock(); _cadl_thread_used[id] = 0; _cadl_rt_unlock();
        return -1;
    }
    _cadl_threads[id] = h;
    return id;
}
static inline void thread_join(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_THREADS) return;
    _cadl_rt_lock();
    if (!_cadl_thread_used[id]) { _cadl_rt_unlock(); return; }
    HANDLE h = _cadl_threads[id];
    _cadl_rt_unlock();
    WaitForSingleObject(h, INFINITE);
    CloseHandle(h);
    _cadl_rt_lock();
    _cadl_thread_used[id] = 0;
    _cadl_threads[id] = NULL;
    _cadl_rt_unlock();
}
static inline void thread_detach(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_THREADS) return;
    _cadl_rt_lock();
    if (!_cadl_thread_used[id]) { _cadl_rt_unlock(); return; }
    HANDLE h = _cadl_threads[id];
    _cadl_thread_used[id] = 0;
    _cadl_threads[id] = NULL;
    _cadl_rt_unlock();
    CloseHandle(h);
}
#else
static pthread_t _cadl_threads[_CADL_MAX_THREADS];
static uint8_t _cadl_thread_used[_CADL_MAX_THREADS];
static void *_cadl_thread_entry(void *p) {
    _CadlThreadStart *s = (_CadlThreadStart *)p;
    void (*fn)(int32_t) = s->fn;
    int32_t arg = s->arg;
    free(s);
    fn(arg);
    return NULL;
}
static inline int32_t _cadl_thread_spawn(void (*fn)(int32_t), int32_t arg) {
    _CadlThreadStart *s = (_CadlThreadStart *)malloc(sizeof(_CadlThreadStart));
    if (!s) return -1;
    s->fn = fn; s->arg = arg;
    _cadl_rt_lock();
    int32_t id = -1;
    for (int32_t i = 1; i < _CADL_MAX_THREADS; i++) {
        if (!_cadl_thread_used[i]) { _cadl_thread_used[i] = 1; id = i; break; }
    }
    _cadl_rt_unlock();
    if (id < 0) { free(s); return -1; }
    if (pthread_create(&_cadl_threads[id], NULL, _cadl_thread_entry, s) != 0) {
        free(s);
        _cadl_rt_lock(); _cadl_thread_used[id] = 0; _cadl_rt_unlock();
        return -1;
    }
    return id;
}
static inline void thread_join(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_THREADS) return;
    _cadl_rt_lock();
    if (!_cadl_thread_used[id]) { _cadl_rt_unlock(); return; }
    pthread_t th = _cadl_threads[id];
    _cadl_rt_unlock();
    pthread_join(th, NULL);
    _cadl_rt_lock();
    _cadl_thread_used[id] = 0;
    _cadl_rt_unlock();
}
static inline void thread_detach(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_THREADS) return;
    _cadl_rt_lock();
    if (!_cadl_thread_used[id]) { _cadl_rt_unlock(); return; }
    pthread_t th = _cadl_threads[id];
    _cadl_thread_used[id] = 0;
    _cadl_rt_unlock();
    pthread_detach(th);
}
#endif

// Work-stealing thread pool
typedef void (*_CadlTaskFn)(void *arg);
typedef struct {
    _CadlTaskFn fn;
    void *arg;
    int32_t id;
} _CadlTpTask;

#define _CADL_TP_MAX_WORKERS 64
#define _CADL_TP_QCAP 1024
#define _CADL_TP_ID_SLOTS 4096

typedef struct {
    _CadlTpTask q[_CADL_TP_QCAP];
    int32_t head;
    int32_t tail;
#ifdef _WIN32
    CRITICAL_SECTION lock;
#else
    pthread_mutex_t lock;
#endif
} _CadlTpDeque;

typedef struct {
    int32_t initialized;
    int32_t shutdown;
    int32_t num_workers;
    int32_t next_q;
    int32_t next_id;
    int32_t in_flight;
    int32_t id_active[_CADL_TP_ID_SLOTS];
    _CadlTpDeque deques[_CADL_TP_MAX_WORKERS];
#ifdef _WIN32
    HANDLE threads[_CADL_TP_MAX_WORKERS];
    CRITICAL_SECTION g_lock;
    CONDITION_VARIABLE cv_work;
    CONDITION_VARIABLE cv_done;
#else
    pthread_t threads[_CADL_TP_MAX_WORKERS];
    pthread_mutex_t g_lock;
    pthread_cond_t cv_work;
    pthread_cond_t cv_done;
#endif
} _CadlThreadPool;

static _CadlThreadPool _cadl_tp;

#ifdef _WIN32
static void _cadl_dq_lock(_CadlTpDeque *d) { EnterCriticalSection(&d->lock); }
static void _cadl_dq_unlock(_CadlTpDeque *d) { LeaveCriticalSection(&d->lock); }
static void _cadl_tp_glock(void) { EnterCriticalSection(&_cadl_tp.g_lock); }
static void _cadl_tp_gunlock(void) { LeaveCriticalSection(&_cadl_tp.g_lock); }
static int32_t _cadl_tp_detect_cores(void) {
    SYSTEM_INFO si; GetSystemInfo(&si);
    int32_t c = (int32_t)si.dwNumberOfProcessors;
    if (c < 1) c = 1;
    if (c > _CADL_TP_MAX_WORKERS) c = _CADL_TP_MAX_WORKERS;
    return c;
}
#else
#include <unistd.h>
static void _cadl_dq_lock(_CadlTpDeque *d) { pthread_mutex_lock(&d->lock); }
static void _cadl_dq_unlock(_CadlTpDeque *d) { pthread_mutex_unlock(&d->lock); }
static void _cadl_tp_glock(void) { pthread_mutex_lock(&_cadl_tp.g_lock); }
static void _cadl_tp_gunlock(void) { pthread_mutex_unlock(&_cadl_tp.g_lock); }
static int32_t _cadl_tp_detect_cores(void) {
#ifdef _SC_NPROCESSORS_ONLN
    long c = sysconf(_SC_NPROCESSORS_ONLN);
#else
    long c = 4;
#endif
    if (c < 1) c = 2;
    if (c > _CADL_TP_MAX_WORKERS) c = _CADL_TP_MAX_WORKERS;
    return (int32_t)c;
}
#endif

static int _cadl_tp_try_pop_local(int32_t w, _CadlTpTask *out) {
    _CadlTpDeque *d = &_cadl_tp.deques[w];
    _cadl_dq_lock(d);
    if (d->tail > d->head) {
        d->tail--;
        *out = d->q[d->tail % _CADL_TP_QCAP];
        _cadl_dq_unlock(d);
        return 1;
    }
    _cadl_dq_unlock(d);
    return 0;
}

static int _cadl_tp_try_steal(int32_t self_w, _CadlTpTask *out) {
    int32_t nw = _cadl_tp.num_workers;
    for (int32_t k = 1; k < nw; k++) {
        int32_t victim = (self_w + k) % nw;
        _CadlTpDeque *d = &_cadl_tp.deques[victim];
        _cadl_dq_lock(d);
        if (d->tail > d->head) {
            *out = d->q[d->head % _CADL_TP_QCAP];
            d->head++;
            _cadl_dq_unlock(d);
            return 1;
        }
        _cadl_dq_unlock(d);
    }
    return 0;
}

static void _cadl_tp_finish_task(int32_t tid) {
    _cadl_tp_glock();
    if (tid > 0) {
        int32_t slot = tid % _CADL_TP_ID_SLOTS;
        if (_cadl_tp.id_active[slot] == tid) _cadl_tp.id_active[slot] = 0;
    }
    _cadl_tp.in_flight--;
#ifdef _WIN32
    WakeAllConditionVariable(&_cadl_tp.cv_done);
#else
    pthread_cond_broadcast(&_cadl_tp.cv_done);
#endif
    _cadl_tp_gunlock();
}

#ifdef _WIN32
static unsigned __stdcall _cadl_tp_worker(void *arg) {
    int32_t w = (int32_t)(intptr_t)arg;
    for (;;) {
        _CadlTpTask task;
        if (_cadl_tp_try_pop_local(w, &task) || _cadl_tp_try_steal(w, &task)) {
            task.fn(task.arg);
            _cadl_tp_finish_task(task.id);
            continue;
        }
        _cadl_tp_glock();
        if (_cadl_tp.shutdown) { _cadl_tp_gunlock(); break; }
        SleepConditionVariableCS(&_cadl_tp.cv_work, &_cadl_tp.g_lock, 2);
        _cadl_tp_gunlock();
    }
    return 0;
}
#else
static void *_cadl_tp_worker(void *arg) {
    int32_t w = (int32_t)(intptr_t)arg;
    for (;;) {
        _CadlTpTask task;
        if (_cadl_tp_try_pop_local(w, &task) || _cadl_tp_try_steal(w, &task)) {
            task.fn(task.arg);
            _cadl_tp_finish_task(task.id);
            continue;
        }
        _cadl_tp_glock();
        if (_cadl_tp.shutdown) { _cadl_tp_gunlock(); break; }
        int32_t has_any = 0;
        for (int32_t i = 0; i < _cadl_tp.num_workers; i++) {
            _CadlTpDeque *d = &_cadl_tp.deques[i];
            if (d->tail > d->head) { has_any = 1; break; }
        }
        if (!has_any) {
            pthread_cond_wait(&_cadl_tp.cv_work, &_cadl_tp.g_lock);
        }
        _cadl_tp_gunlock();
    }
    return NULL;
}
#endif

static void _cadl_tp_shutdown(void) {
    if (!_cadl_tp.initialized) return;
    _cadl_tp_glock();
    _cadl_tp.shutdown = 1;
#ifdef _WIN32
    WakeAllConditionVariable(&_cadl_tp.cv_work);
#else
    pthread_cond_broadcast(&_cadl_tp.cv_work);
#endif
    _cadl_tp_gunlock();
    // Phase 1: Join ALL worker threads while every deque lock is still alive
    for (int32_t i = 0; i < _cadl_tp.num_workers; i++) {
#ifdef _WIN32
        if (_cadl_tp.threads[i]) {
            WaitForSingleObject(_cadl_tp.threads[i], INFINITE);
            CloseHandle(_cadl_tp.threads[i]);
            _cadl_tp.threads[i] = NULL;
        }
#else
        pthread_join(_cadl_tp.threads[i], NULL);
#endif
    }
    // Phase 2: Destroy all deque locks only after every worker has exited
    for (int32_t i = 0; i < _cadl_tp.num_workers; i++) {
#ifdef _WIN32
        DeleteCriticalSection(&_cadl_tp.deques[i].lock);
#else
        pthread_mutex_destroy(&_cadl_tp.deques[i].lock);
#endif
    }
#ifdef _WIN32
    DeleteCriticalSection(&_cadl_tp.g_lock);
#else
    pthread_cond_destroy(&_cadl_tp.cv_work);
    pthread_cond_destroy(&_cadl_tp.cv_done);
    pthread_mutex_destroy(&_cadl_tp.g_lock);
#endif
    _cadl_tp.initialized = 0;
}

static void _cadl_tp_ensure_init(void) {
    if (_cadl_tp.initialized) return;
    _cadl_rt_lock();
    if (_cadl_tp.initialized) { _cadl_rt_unlock(); return; }
    int32_t nw = _cadl_tp_detect_cores();
    _cadl_tp.num_workers = nw;
    _cadl_tp.shutdown = 0;
    _cadl_tp.next_q = 0;
    _cadl_tp.next_id = 1;
    _cadl_tp.in_flight = 0;
    memset(_cadl_tp.id_active, 0, sizeof(_cadl_tp.id_active));
#ifdef _WIN32
    InitializeCriticalSection(&_cadl_tp.g_lock);
    InitializeConditionVariable(&_cadl_tp.cv_work);
    InitializeConditionVariable(&_cadl_tp.cv_done);
#else
    pthread_mutex_init(&_cadl_tp.g_lock, NULL);
    pthread_cond_init(&_cadl_tp.cv_work, NULL);
    pthread_cond_init(&_cadl_tp.cv_done, NULL);
#endif
    for (int32_t i = 0; i < nw; i++) {
        _cadl_tp.deques[i].head = 0;
        _cadl_tp.deques[i].tail = 0;
#ifdef _WIN32
        InitializeCriticalSection(&_cadl_tp.deques[i].lock);
#else
        pthread_mutex_init(&_cadl_tp.deques[i].lock, NULL);
#endif
    }
    for (int32_t i = 0; i < nw; i++) {
#ifdef _WIN32
        _cadl_tp.threads[i] = (HANDLE)_beginthreadex(NULL, 0, _cadl_tp_worker, (void *)(intptr_t)i, 0, NULL);
#else
        pthread_create(&_cadl_tp.threads[i], NULL, _cadl_tp_worker, (void *)(intptr_t)i);
#endif
    }
    _cadl_tp.initialized = 1;
    _cadl_register_atexit_locked();
    _cadl_rt_unlock();
}

static inline int32_t _cadl_tp_submit(_CadlTaskFn fn, void *arg) {
    _cadl_tp_ensure_init();
    _cadl_tp_glock();
    int32_t tid = _cadl_tp.next_id++;
    if (_cadl_tp.next_id <= 0) _cadl_tp.next_id = 1;
    int32_t slot = tid % _CADL_TP_ID_SLOTS;
    _cadl_tp.id_active[slot] = tid;
    _cadl_tp.in_flight++;
    int32_t qidx = _cadl_tp.next_q++ % _cadl_tp.num_workers;
    _cadl_tp_gunlock();

    _CadlTpDeque *d = &_cadl_tp.deques[qidx];
    _cadl_dq_lock(d);
    if (d->tail - d->head >= _CADL_TP_QCAP) {
        _cadl_dq_unlock(d);
        // Backpressure fallback: execute inline so we never drop a task
        fn(arg);
        _cadl_tp_finish_task(tid);
        return tid;
    }
    d->q[d->tail % _CADL_TP_QCAP].fn = fn;
    d->q[d->tail % _CADL_TP_QCAP].arg = arg;
    d->q[d->tail % _CADL_TP_QCAP].id = tid;
    d->tail++;
    _cadl_dq_unlock(d);

    _cadl_tp_glock();
#ifdef _WIN32
    WakeConditionVariable(&_cadl_tp.cv_work);
#else
    pthread_cond_signal(&_cadl_tp.cv_work);
#endif
    _cadl_tp_gunlock();
    return tid;
}

static inline int32_t task_workers(void) {
    _cadl_tp_ensure_init();
    return _cadl_tp.num_workers;
}

static inline int32_t task_pending(void) {
    if (!_cadl_tp.initialized) return 0;
    _cadl_tp_glock();
    int32_t n = _cadl_tp.in_flight;
    _cadl_tp_gunlock();
    return n;
}

static inline void join_all(void) {
    if (!_cadl_tp.initialized) return;
    for (;;) {
        _CadlTpTask task;
        if (_cadl_tp_try_steal(0, &task) || _cadl_tp_try_pop_local(0, &task)) {
            task.fn(task.arg);
            _cadl_tp_finish_task(task.id);
            continue;
        }
        _cadl_tp_glock();
        if (_cadl_tp.in_flight <= 0) { _cadl_tp_gunlock(); break; }
#ifdef _WIN32
        SleepConditionVariableCS(&_cadl_tp.cv_done, &_cadl_tp.g_lock, 2);
#else
        pthread_cond_wait(&_cadl_tp.cv_done, &_cadl_tp.g_lock);
#endif
        _cadl_tp_gunlock();
    }
}

static inline void task_wait(int32_t tid) {
    if (!_cadl_tp.initialized || tid <= 0) return;
    int32_t slot = tid % _CADL_TP_ID_SLOTS;
    for (;;) {
        _cadl_tp_glock();
        if (_cadl_tp.id_active[slot] != tid) { _cadl_tp_gunlock(); break; }
        _cadl_tp_gunlock();
        _CadlTpTask task;
        if (_cadl_tp_try_steal(0, &task) || _cadl_tp_try_pop_local(0, &task)) {
            task.fn(task.arg);
            _cadl_tp_finish_task(task.id);
            continue;
        }
        _cadl_tp_glock();
        if (_cadl_tp.id_active[slot] != tid) { _cadl_tp_gunlock(); break; }
#ifdef _WIN32
        SleepConditionVariableCS(&_cadl_tp.cv_done, &_cadl_tp.g_lock, 2);
#else
        pthread_cond_wait(&_cadl_tp.cv_done, &_cadl_tp.g_lock);
#endif
        _cadl_tp_gunlock();
    }
}


// --- Native OS Mutexes ---
#define _CADL_MAX_MUTEXES 256
typedef struct {
    uint8_t used;
#ifdef _WIN32
    CRITICAL_SECTION cs;
#else
    pthread_mutex_t mtx;
#endif
} _CadlMutex;
static _CadlMutex _cadl_mutexes[_CADL_MAX_MUTEXES];

static inline int32_t mutex_new(void) {
    _cadl_rt_lock();
    for (int32_t i = 1; i < _CADL_MAX_MUTEXES; i++) {
        if (!_cadl_mutexes[i].used) {
            _cadl_mutexes[i].used = 1;
#ifdef _WIN32
            InitializeCriticalSection(&_cadl_mutexes[i].cs);
#else
            pthread_mutex_init(&_cadl_mutexes[i].mtx, NULL);
#endif
            _cadl_rt_unlock();
            return i;
        }
    }
    _cadl_rt_unlock();
    return -1;
}
static inline void mutex_lock(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_MUTEXES || !_cadl_mutexes[id].used) return;
#ifdef _WIN32
    EnterCriticalSection(&_cadl_mutexes[id].cs);
#else
    pthread_mutex_lock(&_cadl_mutexes[id].mtx);
#endif
}
static inline void mutex_unlock(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_MUTEXES || !_cadl_mutexes[id].used) return;
#ifdef _WIN32
    LeaveCriticalSection(&_cadl_mutexes[id].cs);
#else
    pthread_mutex_unlock(&_cadl_mutexes[id].mtx);
#endif
}
static inline void mutex_free(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_MUTEXES) return;
    _cadl_rt_lock();
    if (_cadl_mutexes[id].used) {
#ifdef _WIN32
        DeleteCriticalSection(&_cadl_mutexes[id].cs);
#else
        pthread_mutex_destroy(&_cadl_mutexes[id].mtx);
#endif
        _cadl_mutexes[id].used = 0;
    }
    _cadl_rt_unlock();
}

// --- Thread-Safe Bounded Blocking Channels (str messages) ---
#define _CADL_MAX_CHANS 128
typedef struct {
    uint8_t used;
    uint8_t closed;
    int32_t cap;
    int32_t head;
    int32_t tail;
    int32_t count;
    const char **buf;
#ifdef _WIN32
    CRITICAL_SECTION cs;
    CONDITION_VARIABLE not_empty;
    CONDITION_VARIABLE not_full;
#else
    pthread_mutex_t mtx;
    pthread_cond_t not_empty;
    pthread_cond_t not_full;
#endif
} _CadlChan;
static _CadlChan _cadl_chans[_CADL_MAX_CHANS];

static inline int32_t chan_new(int32_t cap) {
    if (cap <= 0) cap = 16;
    _cadl_rt_lock();
    for (int32_t i = 1; i < _CADL_MAX_CHANS; i++) {
        if (!_cadl_chans[i].used) {
            _CadlChan *c = &_cadl_chans[i];
            memset(c, 0, sizeof(*c));
            c->used = 1;
            c->cap = cap;
            c->buf = (const char **)calloc((size_t)cap, sizeof(const char *));
#ifdef _WIN32
            InitializeCriticalSection(&c->cs);
            InitializeConditionVariable(&c->not_empty);
            InitializeConditionVariable(&c->not_full);
#else
            pthread_mutex_init(&c->mtx, NULL);
            pthread_cond_init(&c->not_empty, NULL);
            pthread_cond_init(&c->not_full, NULL);
#endif
            _cadl_rt_unlock();
            return i;
        }
    }
    _cadl_rt_unlock();
    return -1;
}

static inline bool chan_send(int32_t id, const char *msg) {
    if (id <= 0 || id >= _CADL_MAX_CHANS || !_cadl_chans[id].used) return false;
    _CadlChan *c = &_cadl_chans[id];
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    while (c->count == c->cap && !c->closed) {
        SleepConditionVariableCS(&c->not_full, &c->cs, INFINITE);
    }
    if (c->closed) { LeaveCriticalSection(&c->cs); return false; }
    c->buf[c->tail] = msg ? msg : "";
    c->tail = (c->tail + 1) % c->cap;
    c->count++;
    WakeConditionVariable(&c->not_empty);
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    while (c->count == c->cap && !c->closed) {
        pthread_cond_wait(&c->not_full, &c->mtx);
    }
    if (c->closed) { pthread_mutex_unlock(&c->mtx); return false; }
    c->buf[c->tail] = msg ? msg : "";
    c->tail = (c->tail + 1) % c->cap;
    c->count++;
    pthread_cond_signal(&c->not_empty);
    pthread_mutex_unlock(&c->mtx);
#endif
    return true;
}

static inline const char *chan_recv(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_CHANS || !_cadl_chans[id].used) return "";
    _CadlChan *c = &_cadl_chans[id];
    const char *msg = "";
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    while (c->count == 0 && !c->closed) {
        SleepConditionVariableCS(&c->not_empty, &c->cs, INFINITE);
    }
    if (c->count > 0) {
        msg = c->buf[c->head];
        c->head = (c->head + 1) % c->cap;
        c->count--;
        WakeConditionVariable(&c->not_full);
    }
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    while (c->count == 0 && !c->closed) {
        pthread_cond_wait(&c->not_empty, &c->mtx);
    }
    if (c->count > 0) {
        msg = c->buf[c->head];
        c->head = (c->head + 1) % c->cap;
        c->count--;
        pthread_cond_signal(&c->not_full);
    }
    pthread_mutex_unlock(&c->mtx);
#endif
    return msg;
}

static inline const char *chan_try_recv(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_CHANS || !_cadl_chans[id].used) return "";
    _CadlChan *c = &_cadl_chans[id];
    const char *msg = "";
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    if (c->count > 0) {
        msg = c->buf[c->head];
        c->head = (c->head + 1) % c->cap;
        c->count--;
        WakeConditionVariable(&c->not_full);
    }
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    if (c->count > 0) {
        msg = c->buf[c->head];
        c->head = (c->head + 1) % c->cap;
        c->count--;
        pthread_cond_signal(&c->not_full);
    }
    pthread_mutex_unlock(&c->mtx);
#endif
    return msg;
}

static inline int32_t chan_len(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_CHANS || !_cadl_chans[id].used) return 0;
    _CadlChan *c = &_cadl_chans[id];
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    int32_t n = c->count;
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    int32_t n = c->count;
    pthread_mutex_unlock(&c->mtx);
#endif
    return n;
}

static inline void chan_close(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_CHANS || !_cadl_chans[id].used) return;
    _CadlChan *c = &_cadl_chans[id];
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    c->closed = 1;
    WakeAllConditionVariable(&c->not_empty);
    WakeAllConditionVariable(&c->not_full);
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    c->closed = 1;
    pthread_cond_broadcast(&c->not_empty);
    pthread_cond_broadcast(&c->not_full);
    pthread_mutex_unlock(&c->mtx);
#endif
}

static inline void chan_free(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_CHANS) return;
    _cadl_rt_lock();
    if (_cadl_chans[id].used) {
        _CadlChan *c = &_cadl_chans[id];
        free(c->buf);
        c->buf = NULL;
#ifdef _WIN32
        DeleteCriticalSection(&c->cs);
#else
        pthread_mutex_destroy(&c->mtx);
        pthread_cond_destroy(&c->not_empty);
        pthread_cond_destroy(&c->not_full);
#endif
        c->used = 0;
    }
    _cadl_rt_unlock();
}


// --- Typed Bounded Channels (chan<T>) & Typed Task Handles (Task<T>) ---
typedef struct _CadlTypedChan {
    size_t elem_size;
    int32_t cap;
    int32_t head;
    int32_t tail;
    int32_t count;
    int closed;
    int freed;
    uint8_t *buf;
#ifdef _WIN32
    CRITICAL_SECTION cs;
    CONDITION_VARIABLE not_empty;
    CONDITION_VARIABLE not_full;
#else
    pthread_mutex_t mtx;
    pthread_cond_t not_empty;
    pthread_cond_t not_full;
#endif
    struct _CadlTypedChan *_next_alloc;
} _CadlTypedChan;

typedef struct _CadlTaskHandle {
    size_t elem_size;
    void *result;
    int done;
    int freed;
#ifdef _WIN32
    CRITICAL_SECTION cs;
    CONDITION_VARIABLE done_cv;
#else
    pthread_mutex_t mtx;
    pthread_cond_t done_cv;
#endif
    struct _CadlTaskHandle *_next_alloc;
} _CadlTaskHandle;

static _CadlTypedChan *_cadl_tchan_head = NULL;
static _CadlTaskHandle *_cadl_thandle_head = NULL;

static void _cadl_sync_cleanup(void) {
    join_all();
    _cadl_rt_lock();
    _CadlTypedChan *ch = _cadl_tchan_head;
    _cadl_tchan_head = NULL;
    _CadlTaskHandle *th = _cadl_thandle_head;
    _cadl_thandle_head = NULL;
    _cadl_rt_unlock();
    while (ch) {
        _CadlTypedChan *nxt = ch->_next_alloc;
        if (!ch->freed) {
            free(ch->buf);
#ifdef _WIN32
            DeleteCriticalSection(&ch->cs);
#else
            pthread_mutex_destroy(&ch->mtx);
            pthread_cond_destroy(&ch->not_empty);
            pthread_cond_destroy(&ch->not_full);
#endif
            ch->freed = 1;
        }
        free(ch);
        ch = nxt;
    }
    while (th) {
        _CadlTaskHandle *nxt = th->_next_alloc;
        if (!th->freed) {
            free(th->result);
#ifdef _WIN32
            DeleteCriticalSection(&th->cs);
#else
            pthread_mutex_destroy(&th->mtx);
            pthread_cond_destroy(&th->done_cv);
#endif
            th->freed = 1;
        }
        free(th);
        th = nxt;
    }
}

static void _cadl_atexit_master(void) {
    _cadl_tp_shutdown();
#ifdef CADL_DEBUG
    _cadl_dbg_leak_report();
#endif
    _cadl_sync_cleanup();
    _cadl_clo_pool_free();
    _cadl_str_pool_cleanup();
#if defined(CADL_DEBUG) && defined(_WIN32)
    _cadl_dbg_tls_cleanup();
#endif
}

static inline _CadlTypedChan *_cadl_tchan_create(size_t elem_size, int32_t cap) {
    if (cap <= 0) cap = 64;
    if (elem_size == 0) elem_size = 1;
    _CadlTypedChan *c = (_CadlTypedChan *)calloc(1, sizeof(_CadlTypedChan));
    c->elem_size = elem_size;
    c->cap = cap;
    c->buf = (uint8_t *)calloc((size_t)cap, elem_size);
#ifdef _WIN32
    InitializeCriticalSection(&c->cs);
    InitializeConditionVariable(&c->not_empty);
    InitializeConditionVariable(&c->not_full);
#else
    pthread_mutex_init(&c->mtx, NULL);
    pthread_cond_init(&c->not_empty, NULL);
    pthread_cond_init(&c->not_full, NULL);
#endif
    _cadl_rt_lock();
    c->_next_alloc = _cadl_tchan_head;
    _cadl_tchan_head = c;
    _cadl_register_atexit_locked();
    _cadl_rt_unlock();
    return c;
}

static inline bool _cadl_tchan_send(_CadlTypedChan *c, const void *elem) {
    if (!c || c->freed) return false;
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    while (c->count == c->cap && !c->closed) {
        SleepConditionVariableCS(&c->not_full, &c->cs, INFINITE);
    }
    if (c->closed) { LeaveCriticalSection(&c->cs); return false; }
    memcpy(c->buf + (size_t)c->tail * c->elem_size, elem, c->elem_size);
    c->tail = (c->tail + 1) % c->cap;
    c->count++;
    WakeConditionVariable(&c->not_empty);
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    while (c->count == c->cap && !c->closed) {
        pthread_cond_wait(&c->not_full, &c->mtx);
    }
    if (c->closed) { pthread_mutex_unlock(&c->mtx); return false; }
    memcpy(c->buf + (size_t)c->tail * c->elem_size, elem, c->elem_size);
    c->tail = (c->tail + 1) % c->cap;
    c->count++;
    pthread_cond_signal(&c->not_empty);
    pthread_mutex_unlock(&c->mtx);
#endif
    return true;
}

static inline bool _cadl_tchan_recv(_CadlTypedChan *c, void *out) {
    if (!c || c->freed) return false;
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    while (c->count == 0 && !c->closed) {
        SleepConditionVariableCS(&c->not_empty, &c->cs, INFINITE);
    }
    if (c->count == 0) { LeaveCriticalSection(&c->cs); return false; }
    memcpy(out, c->buf + (size_t)c->head * c->elem_size, c->elem_size);
    c->head = (c->head + 1) % c->cap;
    c->count--;
    WakeConditionVariable(&c->not_full);
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    while (c->count == 0 && !c->closed) {
        pthread_cond_wait(&c->not_empty, &c->mtx);
    }
    if (c->count == 0) { pthread_mutex_unlock(&c->mtx); return false; }
    memcpy(out, c->buf + (size_t)c->head * c->elem_size, c->elem_size);
    c->head = (c->head + 1) % c->cap;
    c->count--;
    pthread_cond_signal(&c->not_full);
    pthread_mutex_unlock(&c->mtx);
#endif
    return true;
}

static inline bool _cadl_tchan_try_recv(_CadlTypedChan *c, void *out) {
    if (!c || c->freed) return false;
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    if (c->count == 0) { LeaveCriticalSection(&c->cs); return false; }
    memcpy(out, c->buf + (size_t)c->head * c->elem_size, c->elem_size);
    c->head = (c->head + 1) % c->cap;
    c->count--;
    WakeConditionVariable(&c->not_full);
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    if (c->count == 0) { pthread_mutex_unlock(&c->mtx); return false; }
    memcpy(out, c->buf + (size_t)c->head * c->elem_size, c->elem_size);
    c->head = (c->head + 1) % c->cap;
    c->count--;
    pthread_cond_signal(&c->not_full);
    pthread_mutex_unlock(&c->mtx);
#endif
    return true;
}

static inline void _cadl_tchan_close(_CadlTypedChan *c) {
    if (!c || c->freed) return;
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    c->closed = 1;
    WakeAllConditionVariable(&c->not_empty);
    WakeAllConditionVariable(&c->not_full);
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    c->closed = 1;
    pthread_cond_broadcast(&c->not_empty);
    pthread_cond_broadcast(&c->not_full);
    pthread_mutex_unlock(&c->mtx);
#endif
}

static inline int32_t _cadl_tchan_len(_CadlTypedChan *c) {
    if (!c || c->freed) return 0;
    int32_t n;
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    n = c->count;
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    n = c->count;
    pthread_mutex_unlock(&c->mtx);
#endif
    return n;
}

static inline bool _cadl_tchan_is_closed(_CadlTypedChan *c) {
    if (!c || c->freed) return true;
    bool cl;
#ifdef _WIN32
    EnterCriticalSection(&c->cs);
    cl = c->closed != 0;
    LeaveCriticalSection(&c->cs);
#else
    pthread_mutex_lock(&c->mtx);
    cl = c->closed != 0;
    pthread_mutex_unlock(&c->mtx);
#endif
    return cl;
}

static inline void _cadl_tchan_free(_CadlTypedChan *c) {
    if (!c || c->freed) return;
    _cadl_tchan_close(c);
    free(c->buf);
    c->buf = NULL;
#ifdef _WIN32
    DeleteCriticalSection(&c->cs);
#else
    pthread_mutex_destroy(&c->mtx);
    pthread_cond_destroy(&c->not_empty);
    pthread_cond_destroy(&c->not_full);
#endif
    c->freed = 1;
}

static inline _CadlTaskHandle *_cadl_thandle_create(size_t elem_size) {
    _CadlTaskHandle *h = (_CadlTaskHandle *)calloc(1, sizeof(_CadlTaskHandle));
    h->elem_size = elem_size;
    if (elem_size > 0) h->result = calloc(1, elem_size);
#ifdef _WIN32
    InitializeCriticalSection(&h->cs);
    InitializeConditionVariable(&h->done_cv);
#else
    pthread_mutex_init(&h->mtx, NULL);
    pthread_cond_init(&h->done_cv, NULL);
#endif
    _cadl_rt_lock();
    h->_next_alloc = _cadl_thandle_head;
    _cadl_thandle_head = h;
    _cadl_register_atexit_locked();
    _cadl_rt_unlock();
    return h;
}

static inline void _cadl_thandle_complete(_CadlTaskHandle *h, const void *val) {
    if (!h) return;
#ifdef _WIN32
    EnterCriticalSection(&h->cs);
    if (val && h->result && h->elem_size > 0) memcpy(h->result, val, h->elem_size);
    h->done = 1;
    WakeAllConditionVariable(&h->done_cv);
    LeaveCriticalSection(&h->cs);
#else
    pthread_mutex_lock(&h->mtx);
    if (val && h->result && h->elem_size > 0) memcpy(h->result, val, h->elem_size);
    h->done = 1;
    pthread_cond_broadcast(&h->done_cv);
    pthread_mutex_unlock(&h->mtx);
#endif
}

static inline void _cadl_thandle_join(_CadlTaskHandle *h, void *out) {
    if (!h) return;
#ifdef _WIN32
    EnterCriticalSection(&h->cs);
    while (!h->done) {
        SleepConditionVariableCS(&h->done_cv, &h->cs, INFINITE);
    }
    if (out && h->result && h->elem_size > 0) memcpy(out, h->result, h->elem_size);
    LeaveCriticalSection(&h->cs);
#else
    pthread_mutex_lock(&h->mtx);
    while (!h->done) {
        pthread_cond_wait(&h->done_cv, &h->mtx);
    }
    if (out && h->result && h->elem_size > 0) memcpy(out, h->result, h->elem_size);
    pthread_mutex_unlock(&h->mtx);
#endif
}

static inline bool _cadl_thandle_is_done(_CadlTaskHandle *h) {
    if (!h) return true;
    bool d;
#ifdef _WIN32
    EnterCriticalSection(&h->cs);
    d = h->done != 0;
    LeaveCriticalSection(&h->cs);
#else
    pthread_mutex_lock(&h->mtx);
    d = h->done != 0;
    pthread_mutex_unlock(&h->mtx);
#endif
    return d;
}

// =====================================================================
// RFC 6455 WebSockets
// =====================================================================
static uint32_t _cadl_rol32(uint32_t v, int bits) { return (v << bits) | (v >> (32 - bits)); }

static void _cadl_sha1(const uint8_t *data, size_t len, uint8_t out[20]) {
    uint32_t h0 = 0x67452301u, h1 = 0xEFCDAB89u, h2 = 0x98BADCFEu, h3 = 0x10325476u, h4 = 0xC3D2E1F0u;
    size_t bit_len = len * 8u;
    size_t padded = ((len + 9u + 63u) / 64u) * 64u;
    uint8_t *buf = (uint8_t *)calloc(padded, 1);
    if (!buf) return;
    memcpy(buf, data, len);
    buf[len] = 0x80u;
    for (int i = 0; i < 8; i++) buf[padded - 1 - i] = (uint8_t)((bit_len >> (i * 8)) & 0xFFu);

    for (size_t off = 0; off < padded; off += 64) {
        uint32_t w[80];
        for (int i = 0; i < 16; i++) {
            w[i] = ((uint32_t)buf[off + i * 4] << 24) |
                   ((uint32_t)buf[off + i * 4 + 1] << 16) |
                   ((uint32_t)buf[off + i * 4 + 2] << 8) |
                   ((uint32_t)buf[off + i * 4 + 3]);
        }
        for (int i = 16; i < 80; i++) {
            w[i] = _cadl_rol32(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
        }
        uint32_t a = h0, b = h1, c = h2, d = h3, e = h4;
        for (int i = 0; i < 80; i++) {
            uint32_t f, k;
            if (i < 20)      { f = (b & c) | ((~b) & d); k = 0x5A827999u; }
            else if (i < 40) { f = b ^ c ^ d;            k = 0x6ED9EBA1u; }
            else if (i < 60) { f = (b & c) | (b & d) | (c & d); k = 0x8F1BBCDCu; }
            else             { f = b ^ c ^ d;            k = 0xCA62C1D6u; }
            uint32_t temp = _cadl_rol32(a, 5) + f + e + k + w[i];
            e = d; d = c; c = _cadl_rol32(b, 30); b = a; a = temp;
        }
        h0 += a; h1 += b; h2 += c; h3 += d; h4 += e;
    }
    free(buf);
    uint32_t hs[5] = { h0, h1, h2, h3, h4 };
    for (int i = 0; i < 5; i++) {
        out[i * 4]     = (uint8_t)((hs[i] >> 24) & 0xFFu);
        out[i * 4 + 1] = (uint8_t)((hs[i] >> 16) & 0xFFu);
        out[i * 4 + 2] = (uint8_t)((hs[i] >> 8) & 0xFFu);
        out[i * 4 + 3] = (uint8_t)(hs[i] & 0xFFu);
    }
}

static void _cadl_base64_encode(const uint8_t *in, size_t len, char *out) {
    static const char tbl[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    size_t oi = 0;
    for (size_t i = 0; i < len; i += 3) {
        uint32_t v = ((uint32_t)in[i]) << 16;
        if (i + 1 < len) v |= ((uint32_t)in[i + 1]) << 8;
        if (i + 2 < len) v |= (uint32_t)in[i + 2];
        out[oi++] = tbl[(v >> 18) & 63];
        out[oi++] = tbl[(v >> 12) & 63];
        out[oi++] = (i + 1 < len) ? tbl[(v >> 6) & 63] : '=';
        out[oi++] = (i + 2 < len) ? tbl[v & 63] : '=';
    }
    out[oi] = '\0';
}

static int _cadl_send_all_raw(_cadl_raw_sock_t s, const uint8_t *data, size_t len) {
    size_t sent = 0;
    while (sent < len) {
        int n = (int)send(s, (const char *)(data + sent), (int)(len - sent), 0);
        if (n <= 0) return -1;
        sent += (size_t)n;
    }
    return (int)sent;
}

static int _cadl_recv_exact_raw(_cadl_raw_sock_t s, uint8_t *buf, size_t len) {
    size_t got = 0;
    while (got < len) {
        int n = (int)recv(s, (char *)(buf + got), (int)(len - got), 0);
        if (n <= 0) return -1;
        got += (size_t)n;
    }
    return (int)got;
}

static inline bool ws_is_upgrade(const char *raw_req) {
    if (!raw_req) return false;
    return (strstr(raw_req, "Sec-WebSocket-Key:") != NULL) ||
           (strstr(raw_req, "sec-websocket-key:") != NULL);
}

static inline bool ws_accept(int32_t fd, const char *raw_req) {
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    if (s == _CADL_INVALID_SOCK || !raw_req) return false;
    const char *k = strstr(raw_req, "Sec-WebSocket-Key:");
    if (!k) k = strstr(raw_req, "sec-websocket-key:");
    if (!k) return false;
    k += 18;
    while (*k == ' ' || *k == '\t') k++;
    char key[128];
    size_t ki = 0;
    while (*k && *k != '\r' && *k != '\n' && *k != ' ' && ki + 1 < sizeof(key)) {
        key[ki++] = *k++;
    }
    key[ki] = '\0';
    if (ki == 0) return false;

    char concat[256];
    int clen = snprintf(concat, sizeof(concat), "%s258EAFA5-E914-47DA-95CA-C5AB0DC85B11", key);
    uint8_t digest[20];
    _cadl_sha1((const uint8_t *)concat, (size_t)clen, digest);
    char accept_b64[64];
    _cadl_base64_encode(digest, 20, accept_b64);

    char resp[512];
    int rlen = snprintf(resp, sizeof(resp),
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Accept: %s\r\n\r\n", accept_b64);
    return _cadl_send_all_raw(s, (const uint8_t *)resp, (size_t)rlen) > 0;
}

static inline int32_t ws_send(int32_t fd, const char *msg) {
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    if (s == _CADL_INVALID_SOCK || !msg) return -1;
    size_t len = strlen(msg);
    uint8_t hdr[10];
    size_t hlen = 0;
    hdr[0] = 0x81u; // FIN + text opcode
    if (len < 126u) {
        hdr[1] = (uint8_t)len;
        hlen = 2;
    } else if (len <= 65535u) {
        hdr[1] = 126u;
        hdr[2] = (uint8_t)((len >> 8) & 0xFFu);
        hdr[3] = (uint8_t)(len & 0xFFu);
        hlen = 4;
    } else {
        hdr[1] = 127u;
        for (int i = 0; i < 8; i++) hdr[2 + i] = (uint8_t)((len >> ((7 - i) * 8)) & 0xFFu);
        hlen = 10;
    }
    if (_cadl_send_all_raw(s, hdr, hlen) < 0) return -1;
    if (len > 0 && _cadl_send_all_raw(s, (const uint8_t *)msg, len) < 0) return -1;
    return (int32_t)len;
}

static inline int32_t ws_client_send(int32_t fd, const char *msg) {
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    if (s == _CADL_INVALID_SOCK || !msg) return -1;
    size_t len = strlen(msg);
    uint8_t hdr[14];
    size_t hlen = 0;
    hdr[0] = 0x81u; // FIN + text opcode
    if (len < 126u) {
        hdr[1] = (uint8_t)(0x80u | len);
        hlen = 2;
    } else if (len <= 65535u) {
        hdr[1] = (uint8_t)(0x80u | 126u);
        hdr[2] = (uint8_t)((len >> 8) & 0xFFu);
        hdr[3] = (uint8_t)(len & 0xFFu);
        hlen = 4;
    } else {
        hdr[1] = (uint8_t)(0x80u | 127u);
        for (int i = 0; i < 8; i++) hdr[2 + i] = (uint8_t)((len >> ((7 - i) * 8)) & 0xFFu);
        hlen = 10;
    }
    uint32_t r = (uint32_t)rand() ^ (uint32_t)(clock_ms() * 1000.0);
    uint8_t mask[4] = { (uint8_t)(r & 0xFFu), (uint8_t)((r >> 8) & 0xFFu), (uint8_t)((r >> 16) & 0xFFu), (uint8_t)((r >> 24) & 0xFFu) };
    memcpy(hdr + hlen, mask, 4);
    hlen += 4;
    if (_cadl_send_all_raw(s, hdr, hlen) < 0) return -1;
    if (len > 0) {
        uint8_t *masked = (uint8_t *)malloc(len);
        if (!masked) return -1;
        for (size_t i = 0; i < len; i++) masked[i] = ((uint8_t)msg[i]) ^ mask[i & 3u];
        int rc = _cadl_send_all_raw(s, masked, len);
        free(masked);
        if (rc < 0) return -1;
    }
    return (int32_t)len;
}

static inline const char *ws_recv(int32_t fd) {
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    if (s == _CADL_INVALID_SOCK) return "";
    for (;;) {
        uint8_t h2[2];
        if (_cadl_recv_exact_raw(s, h2, 2) < 0) return "";
        uint8_t opcode = h2[0] & 0x0Fu;
        int masked = (h2[1] & 0x80u) != 0;
        uint64_t plen = (uint64_t)(h2[1] & 0x7Fu);
        if (plen == 126u) {
            uint8_t ext[2];
            if (_cadl_recv_exact_raw(s, ext, 2) < 0) return "";
            plen = ((uint64_t)ext[0] << 8) | (uint64_t)ext[1];
        } else if (plen == 127u) {
            uint8_t ext[8];
            if (_cadl_recv_exact_raw(s, ext, 8) < 0) return "";
            plen = 0;
            for (int i = 0; i < 8; i++) plen = (plen << 8) | (uint64_t)ext[i];
        }
        if (plen > 16u * 1024u * 1024u) return ""; // 16 MB safety cap
        uint8_t mask[4] = {0, 0, 0, 0};
        if (masked && _cadl_recv_exact_raw(s, mask, 4) < 0) return "";
        char *payload = _cadl_str_alloc((size_t)plen + 1);
        if (plen > 0 && _cadl_recv_exact_raw(s, (uint8_t *)payload, (size_t)plen) < 0) {
            payload[0] = '\0';
            return payload;
        }
        if (masked) {
            for (size_t i = 0; i < (size_t)plen; i++) payload[i] = (char)(((uint8_t)payload[i]) ^ mask[i & 3u]);
        }
        payload[plen] = '\0';
        if (opcode == 0x8u) { // Close frame
            uint8_t close_f[2] = { 0x88u, 0x00u };
            _cadl_send_all_raw(s, close_f, 2);
            return "";
        }
        if (opcode == 0x9u) { // Ping -> auto Pong
            uint8_t pong[2] = { 0x8Au, 0x00u };
            _cadl_send_all_raw(s, pong, 2);
            continue;
        }
        if (opcode == 0xAu) continue; // Ignore Pong
        return payload;
    }
}

static inline int32_t ws_connect(const char *host, int32_t port, const char *path) {
    int32_t fd = tcp_connect(host, port);
    if (fd < 0) return -1;
    if (!path || !*path) path = "/";
    char req[512];
    int rlen = snprintf(req, sizeof(req),
        "GET %s HTTP/1.1\r\n"
        "Host: %s:%d\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n",
        path, host, port);
    if (tcp_send(fd, req) <= 0) { tcp_close(fd); return -1; }
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    char resp[1024];
    size_t got = 0;
    while (got + 1 < sizeof(resp)) {
        int n = (int)recv(s, resp + got, 1, 0);
        if (n <= 0) break;
        got++;
        resp[got] = '\0';
        if (got >= 4 && memcmp(resp + got - 4, "\r\n\r\n", 4) == 0) break;
    }
    if (!strstr(resp, "101")) { tcp_close(fd); return -1; }
    return fd;
}

static inline void ws_close(int32_t fd) {
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    if (s != _CADL_INVALID_SOCK) {
        uint8_t close_f[2] = { 0x88u, 0x00u };
        _cadl_send_all_raw(s, close_f, 2);
    }
    tcp_close(fd);
}

// =====================================================================
// Non-blocking poll, TLS & KV store
// =====================================================================
static inline bool tcp_set_nonblock(int32_t fd, bool enabled) {
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    if (s == _CADL_INVALID_SOCK) return false;
#ifdef _WIN32
    u_long mode = enabled ? 1u : 0u;
    return ioctlsocket(s, FIONBIO, &mode) == 0;
#else
    int flags = fcntl(s, F_GETFL, 0);
    if (flags < 0) return false;
    if (enabled) flags |= O_NONBLOCK;
    else flags &= ~O_NONBLOCK;
    return fcntl(s, F_SETFL, flags) == 0;
#endif
}

static inline int32_t tcp_poll(int32_t fd, int32_t timeout_ms) {
    _cadl_raw_sock_t s = _cadl_sock_get(fd);
    if (s == _CADL_INVALID_SOCK) return -1;
#ifdef _WIN32
    WSAPOLLFD pfd;
    pfd.fd = s;
    pfd.events = POLLRDNORM;
    pfd.revents = 0;
    int rc = WSAPoll(&pfd, 1, timeout_ms);
    if (rc < 0) return -1;
    if (rc == 0) return 0;
    if (pfd.revents & (POLLERR | POLLNVAL)) return -1;
    if (pfd.revents & (POLLRDNORM | POLLHUP)) return 1;
    return 0;
#else
    struct pollfd pfd;
    pfd.fd = s;
    pfd.events = POLLIN;
    pfd.revents = 0;
    int rc = poll(&pfd, 1, timeout_ms);
    if (rc < 0) return -1;
    if (rc == 0) return 0;
    if (pfd.revents & (POLLERR | POLLNVAL)) return -1;
    if (pfd.revents & (POLLIN | POLLHUP)) return 1;
    return 0;
#endif
}

// --- Native Zero-Dependency HTTPS/TLS Client (WinHTTP Schannel on Windows, curl on POSIX) ---
#ifdef _WIN32
static const char *_cadl_winhttp_req(const wchar_t *method, const char *url, const char *body) {
    if (!url || !*url) return "";
    int wlen = MultiByteToWideChar(CP_UTF8, 0, url, -1, NULL, 0);
    if (wlen <= 0) return "";
    wchar_t *wurl = (wchar_t *)malloc((size_t)wlen * sizeof(wchar_t));
    if (!wurl) return "";
    MultiByteToWideChar(CP_UTF8, 0, url, -1, wurl, wlen);

    URL_COMPONENTS uc;
    memset(&uc, 0, sizeof(uc));
    uc.dwStructSize = sizeof(uc);
    wchar_t host[256];
    wchar_t path[2048];
    uc.lpszHostName = host; uc.dwHostNameLength = 256;
    uc.lpszUrlPath  = path; uc.dwUrlPathLength  = 2048;
    if (!WinHttpCrackUrl(wurl, 0, 0, &uc)) { free(wurl); return ""; }
    free(wurl);

    HINTERNET hSess = WinHttpOpen(L"CADL/3.4", WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                                  WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0);
    if (!hSess) return "";
    HINTERNET hConn = WinHttpConnect(hSess, host, uc.nPort, 0);
    if (!hConn) { WinHttpCloseHandle(hSess); return ""; }
    DWORD flags = (uc.nScheme == INTERNET_SCHEME_HTTPS) ? WINHTTP_FLAG_SECURE : 0;
    HINTERNET hReq = WinHttpOpenRequest(hConn, method, path[0] ? path : L"/",
                                        NULL, WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, flags);
    if (!hReq) { WinHttpCloseHandle(hConn); WinHttpCloseHandle(hSess); return ""; }

    const wchar_t *hdrs = (body && *body) ? L"Content-Type: application/json\r\n" : WINHTTP_NO_ADDITIONAL_HEADERS;
    DWORD hdr_len = (body && *body) ? (DWORD)-1L : 0;
    DWORD blen = body ? (DWORD)strlen(body) : 0;
    BOOL ok = WinHttpSendRequest(hReq, hdrs, hdr_len, (LPVOID)(body ? body : ""), blen, blen, 0);
    if (ok) ok = WinHttpReceiveResponse(hReq, NULL);

    size_t cap = 4096, len = 0;
    char *resp = (char *)malloc(cap);
    if (ok && resp) {
        for (;;) {
            DWORD avail = 0;
            if (!WinHttpQueryDataAvailable(hReq, &avail) || avail == 0) break;
            if (len + avail + 1 > cap) {
                while (len + avail + 1 > cap) cap *= 2;
                resp = (char *)realloc(resp, cap);
            }
            DWORD got = 0;
            if (!WinHttpReadData(hReq, resp + len, avail, &got) || got == 0) break;
            len += got;
        }
    }
    WinHttpCloseHandle(hReq);
    WinHttpCloseHandle(hConn);
    WinHttpCloseHandle(hSess);
    if (!resp) return "";
    resp[len] = '\0';
    char *out = _cadl_str_alloc(len + 1);
    memcpy(out, resp, len + 1);
    free(resp);
    return out;
}
static inline const char *https_get(const char *url) { return _cadl_winhttp_req(L"GET", url, ""); }
static inline const char *https_post(const char *url, const char *body) { return _cadl_winhttp_req(L"POST", url, body); }
#else
static const char *_cadl_posix_https(const char *method, const char *url, const char *body) {
    if (!url || !*url) return "";
    size_t clen = strlen(url) + (body ? strlen(body) : 0) + 128;
    char *cmd = (char *)malloc(clen);
    if (!cmd) return "";
    if (body && *body) {
        snprintf(cmd, clen, "curl -sS -X %s -H 'Content-Type: application/json' -d '%s' '%s'", method, body, url);
    } else {
        snprintf(cmd, clen, "curl -sS -X %s '%s'", method, url);
    }
    FILE *fp = popen(cmd, "r");
    free(cmd);
    if (!fp) return "";
    size_t cap = 4096, len = 0;
    char *resp = (char *)malloc(cap);
    if (!resp) { pclose(fp); return ""; }
    for (;;) {
        if (len + 2048 >= cap) { cap *= 2; resp = (char *)realloc(resp, cap); }
        size_t n = fread(resp + len, 1, cap - len - 1, fp);
        if (n == 0) break;
        len += n;
    }
    pclose(fp);
    resp[len] = '\0';
    char *out = _cadl_str_alloc(len + 1);
    memcpy(out, resp, len + 1);
    free(resp);
    return out;
}
static inline const char *https_get(const char *url) { return _cadl_posix_https("GET", url, ""); }
static inline const char *https_post(const char *url, const char *body) { return _cadl_posix_https("POST", url, body); }
#endif

// --- Crash-Safe Persistent Embedded Key-Value Database (Append-Only WAL + Compaction) ---
#define _CADL_MAX_KVDBS 32
typedef struct {
    char *key;
    char *val;
    uint8_t state; // 0=empty, 1=occupied, 2=tombstone
} _CadlKvEntry;

typedef struct {
    uint8_t used;
    char *path;
    FILE *fp;
    int32_t len;
    int32_t cap;
    _CadlKvEntry *entries;
} _CadlKvDb;
static _CadlKvDb _cadl_kvdbs[_CADL_MAX_KVDBS];

static void _cadl_kv_rehash(_CadlKvDb *db, int32_t new_cap) {
    _CadlKvEntry *ne = (_CadlKvEntry *)calloc((size_t)new_cap, sizeof(_CadlKvEntry));
    for (int32_t i = 0; i < db->cap; i++) {
        if (db->entries[i].state == 1) {
            uint32_t h = _cadl_hash_str(db->entries[i].key) & (uint32_t)(new_cap - 1);
            while (ne[h].state == 1) h = (h + 1u) & (uint32_t)(new_cap - 1);
            ne[h] = db->entries[i];
        }
    }
    free(db->entries);
    db->entries = ne;
    db->cap = new_cap;
}

static void _cadl_kv_mem_set(_CadlKvDb *db, const char *key, const char *val) {
    if ((db->len + 1) * 10 >= db->cap * 7) _cadl_kv_rehash(db, db->cap * 2);
    uint32_t mask = (uint32_t)(db->cap - 1);
    uint32_t h = _cadl_hash_str(key) & mask;
    int32_t tomb = -1;
    for (;;) {
        if (db->entries[h].state == 0) {
            int32_t idx = (tomb >= 0) ? tomb : (int32_t)h;
            size_t kl = strlen(key), vl = strlen(val);
            db->entries[idx].key = (char *)malloc(kl + 1); memcpy(db->entries[idx].key, key, kl + 1);
            db->entries[idx].val = (char *)malloc(vl + 1); memcpy(db->entries[idx].val, val, vl + 1);
            db->entries[idx].state = 1;
            db->len++;
            return;
        }
        if (db->entries[h].state == 2 && tomb < 0) tomb = (int32_t)h;
        else if (db->entries[h].state == 1 && strcmp(db->entries[h].key, key) == 0) {
            free(db->entries[h].val);
            size_t vl = strlen(val);
            db->entries[h].val = (char *)malloc(vl + 1); memcpy(db->entries[h].val, val, vl + 1);
            return;
        }
        h = (h + 1u) & mask;
    }
}

static bool _cadl_kv_mem_del(_CadlKvDb *db, const char *key) {
    uint32_t mask = (uint32_t)(db->cap - 1);
    uint32_t h = _cadl_hash_str(key) & mask;
    for (;;) {
        if (db->entries[h].state == 0) return false;
        if (db->entries[h].state == 1 && strcmp(db->entries[h].key, key) == 0) {
            free(db->entries[h].key); db->entries[h].key = NULL;
            free(db->entries[h].val); db->entries[h].val = NULL;
            db->entries[h].state = 2;
            db->len--;
            return true;
        }
        h = (h + 1u) & mask;
    }
}

static inline int32_t kv_open(const char *path) {
    if (!path || !*path) return -1;
    _cadl_rt_lock();
    int32_t id = -1;
    for (int32_t i = 1; i < _CADL_MAX_KVDBS; i++) {
        if (!_cadl_kvdbs[i].used) { id = i; _cadl_kvdbs[i].used = 1; break; }
    }
    _cadl_rt_unlock();
    if (id < 0) return -1;

    _CadlKvDb *db = &_cadl_kvdbs[id];
    memset(db, 0, sizeof(*db));
    db->used = 1;
    size_t pl = strlen(path);
    db->path = (char *)malloc(pl + 1);
    memcpy(db->path, path, pl + 1);
    db->cap = 64;
    db->entries = (_CadlKvEntry *)calloc((size_t)db->cap, sizeof(_CadlKvEntry));

    // Replay existing WAL records if file exists
    FILE *rf = fopen(path, "rb");
    if (rf) {
        for (;;) {
            uint8_t op = 0;
            uint32_t kl = 0, vl = 0;
            if (fread(&op, 1, 1, rf) != 1) break;
            if (fread(&kl, 4, 1, rf) != 1) break;
            if (fread(&vl, 4, 1, rf) != 1) break;
            if (kl > 1048576u || vl > 16777216u) break;
            char *kbuf = (char *)malloc(kl + 1);
            char *vbuf = (char *)malloc(vl + 1);
            if ((kl > 0 && fread(kbuf, 1, kl, rf) != kl) || (vl > 0 && fread(vbuf, 1, vl, rf) != vl)) {
                free(kbuf); free(vbuf); break;
            }
            kbuf[kl] = '\0'; vbuf[vl] = '\0';
            if (op == 1) _cadl_kv_mem_set(db, kbuf, vbuf);
            else if (op == 2) _cadl_kv_mem_del(db, kbuf);
            free(kbuf); free(vbuf);
        }
        fclose(rf);
    }
    db->fp = fopen(path, "ab");
    if (!db->fp) {
        free(db->path); free(db->entries); db->used = 0;
        return -1;
    }
    return id;
}

static inline bool kv_set(int32_t id, const char *key, const char *val) {
    if (id <= 0 || id >= _CADL_MAX_KVDBS || !_cadl_kvdbs[id].used || !key) return false;
    if (!val) val = "";
    _cadl_rt_lock();
    _CadlKvDb *db = &_cadl_kvdbs[id];
    uint8_t op = 1;
    uint32_t kl = (uint32_t)strlen(key), vl = (uint32_t)strlen(val);
    fwrite(&op, 1, 1, db->fp);
    fwrite(&kl, 4, 1, db->fp);
    fwrite(&vl, 4, 1, db->fp);
    fwrite(key, 1, kl, db->fp);
    fwrite(val, 1, vl, db->fp);
    fflush(db->fp);
    _cadl_kv_mem_set(db, key, val);
    _cadl_rt_unlock();
    return true;
}

static inline const char *kv_get(int32_t id, const char *key) {
    if (id <= 0 || id >= _CADL_MAX_KVDBS || !_cadl_kvdbs[id].used || !key) return "";
    _cadl_rt_lock();
    _CadlKvDb *db = &_cadl_kvdbs[id];
    uint32_t mask = (uint32_t)(db->cap - 1);
    uint32_t h = _cadl_hash_str(key) & mask;
    const char *found = NULL;
    for (;;) {
        if (db->entries[h].state == 0) break;
        if (db->entries[h].state == 1 && strcmp(db->entries[h].key, key) == 0) {
            found = db->entries[h].val;
            break;
        }
        h = (h + 1u) & mask;
    }
    if (!found) { _cadl_rt_unlock(); return ""; }
    size_t n = strlen(found);
    char *copy = (char *)malloc(n + 1);
    memcpy(copy, found, n + 1);
    _cadl_rt_unlock();
    char *out = _cadl_str_alloc(n + 1);
    memcpy(out, copy, n + 1);
    free(copy);
    return out;
}

static inline bool kv_has(int32_t id, const char *key) {
    if (id <= 0 || id >= _CADL_MAX_KVDBS || !_cadl_kvdbs[id].used || !key) return false;
    _cadl_rt_lock();
    _CadlKvDb *db = &_cadl_kvdbs[id];
    uint32_t mask = (uint32_t)(db->cap - 1);
    uint32_t h = _cadl_hash_str(key) & mask;
    bool ok = false;
    for (;;) {
        if (db->entries[h].state == 0) break;
        if (db->entries[h].state == 1 && strcmp(db->entries[h].key, key) == 0) { ok = true; break; }
        h = (h + 1u) & mask;
    }
    _cadl_rt_unlock();
    return ok;
}

static inline bool kv_del(int32_t id, const char *key) {
    if (id <= 0 || id >= _CADL_MAX_KVDBS || !_cadl_kvdbs[id].used || !key) return false;
    _cadl_rt_lock();
    _CadlKvDb *db = &_cadl_kvdbs[id];
    bool existed = _cadl_kv_mem_del(db, key);
    if (existed) {
        uint8_t op = 2;
        uint32_t kl = (uint32_t)strlen(key), vl = 0;
        fwrite(&op, 1, 1, db->fp);
        fwrite(&kl, 4, 1, db->fp);
        fwrite(&vl, 4, 1, db->fp);
        fwrite(key, 1, kl, db->fp);
        fflush(db->fp);
    }
    _cadl_rt_unlock();
    return existed;
}

static inline int32_t kv_count(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_KVDBS || !_cadl_kvdbs[id].used) return 0;
    _cadl_rt_lock();
    int32_t n = _cadl_kvdbs[id].len;
    _cadl_rt_unlock();
    return n;
}

static inline bool kv_compact(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_KVDBS || !_cadl_kvdbs[id].used) return false;
    _cadl_rt_lock();
    _CadlKvDb *db = &_cadl_kvdbs[id];
    if (db->fp) { fclose(db->fp); db->fp = NULL; }
    FILE *wf = fopen(db->path, "wb");
    if (!wf) { db->fp = fopen(db->path, "ab"); _cadl_rt_unlock(); return false; }
    for (int32_t i = 0; i < db->cap; i++) {
        if (db->entries[i].state == 1) {
            uint8_t op = 1;
            uint32_t kl = (uint32_t)strlen(db->entries[i].key);
            uint32_t vl = (uint32_t)strlen(db->entries[i].val);
            fwrite(&op, 1, 1, wf);
            fwrite(&kl, 4, 1, wf);
            fwrite(&vl, 4, 1, wf);
            fwrite(db->entries[i].key, 1, kl, wf);
            fwrite(db->entries[i].val, 1, vl, wf);
        }
    }
    fflush(wf);
    fclose(wf);
    db->fp = fopen(db->path, "ab");
    _cadl_rt_unlock();
    return db->fp != NULL;
}

static inline void kv_close(int32_t id) {
    if (id <= 0 || id >= _CADL_MAX_KVDBS) return;
    _cadl_rt_lock();
    if (_cadl_kvdbs[id].used) {
        _CadlKvDb *db = &_cadl_kvdbs[id];
        if (db->fp) { fclose(db->fp); db->fp = NULL; }
        for (int32_t i = 0; i < db->cap; i++) {
            if (db->entries[i].state == 1) {
                free(db->entries[i].key);
                free(db->entries[i].val);
            }
        }
        free(db->entries);
        free(db->path);
        db->used = 0;
    }
    _cadl_rt_unlock();
}





// --- CADL Window, Framebuffer, Mouse & Keyboard State ---
static uint32_t *_cadl_fb = NULL;
static int32_t _cadl_w = 0;
static int32_t _cadl_h = 0;
static float _cadl_mx = 0.0f;
static float _cadl_my = 0.0f;
static bool _cadl_mleft = false;
static bool _cadl_mright = false;
static bool _cadl_keys[256];
static bool _cadl_mclicked = false;
static char _cadl_char_buf[64];
static int32_t _cadl_char_len = 0;
static bool _cadl_open = false;
static const char *_cadl_base_title = "CADL";
static double _cadl_fps_t0 = 0.0;
static int32_t _cadl_fps_frames = 0;

static inline float mouse_x(void) { return _cadl_mx; }
static inline float mouse_y(void) { return _cadl_my; }
static inline bool mouse_left(void) { return _cadl_mleft; }
static inline bool mouse_right(void) { return _cadl_mright; }
static inline bool mouse_clicked(void) { return _cadl_mclicked; }

static inline bool key_down(int32_t vk) { return (vk >= 0 && vk < 256) ? _cadl_keys[vk] : false; }
static inline bool key_w(void)          { return _cadl_keys['W']; }
static inline bool key_a(void)          { return _cadl_keys['A']; }
static inline bool key_s(void)          { return _cadl_keys['S']; }
static inline bool key_d(void)          { return _cadl_keys['D']; }
static inline bool key_up(void)         { return _cadl_keys[0x26]; }
static inline bool key_down_arrow(void) { return _cadl_keys[0x28]; }
static inline bool key_left(void)       { return _cadl_keys[0x25]; }
static inline bool key_right(void)      { return _cadl_keys[0x27]; }
static inline bool key_space(void)      { return _cadl_keys[0x20]; }
static inline bool key_shift(void)      { return _cadl_keys[0x10]; }

static inline void win_clear(int32_t rgb) {
    uint32_t c = (uint32_t)rgb;
    int32_t n = _cadl_w * _cadl_h;
    for (int32_t i = 0; i < n; i++) _cadl_fb[i] = c;
}

static inline void win_fade(void) {
    int32_t n = _cadl_w * _cadl_h;
    uint32_t *restrict fb = _cadl_fb;
    for (int32_t i = 0; i < n; i++) {
        uint32_t p = fb[i];
        fb[i] = ((p >> 1) & 0x007F7F7Fu) + ((p >> 2) & 0x003F3F3Fu);
    }
}

static inline void win_plot(int32_t x, int32_t y, int32_t rgb) {
    if ((uint32_t)x < (uint32_t)_cadl_w && (uint32_t)y < (uint32_t)_cadl_h) {
        _cadl_fb[y * _cadl_w + x] = (uint32_t)rgb;
    }
}

static inline void win_plot_add(int32_t x, int32_t y, int32_t r, int32_t g, int32_t b) {
    if ((uint32_t)x < (uint32_t)_cadl_w && (uint32_t)y < (uint32_t)_cadl_h) {
        uint32_t *p = &_cadl_fb[y * _cadl_w + x];
        uint32_t cur = *p;
        uint32_t nr = ((cur >> 16) & 0xFFu) + (uint32_t)r;
        uint32_t ng = ((cur >> 8) & 0xFFu) + (uint32_t)g;
        uint32_t nb = (cur & 0xFFu) + (uint32_t)b;
        if (nr > 255u) nr = 255u;
        if (ng > 255u) ng = 255u;
        if (nb > 255u) nb = 255u;
        *p = (nr << 16) | (ng << 8) | nb;
    }
}

static inline void win_rect(int32_t rx, int32_t ry, int32_t rw, int32_t rh, int32_t rgb) {
    uint32_t c = (uint32_t)rgb;
    int32_t x0 = rx < 0 ? 0 : rx;
    int32_t y0 = ry < 0 ? 0 : ry;
    int32_t x1 = (rx + rw) > _cadl_w ? _cadl_w : (rx + rw);
    int32_t y1 = (ry + rh) > _cadl_h ? _cadl_h : (ry + rh);
    for (int32_t y = y0; y < y1; y++) {
        uint32_t *row = &_cadl_fb[y * _cadl_w];
        for (int32_t x = x0; x < x1; x++) row[x] = c;
    }
}

static inline void win_circle(int32_t cx, int32_t cy, int32_t r, int32_t rgb) {
    uint32_t c = (uint32_t)rgb;
    int32_t r2 = r * r;
    int32_t y0 = (cy - r) < 0 ? 0 : (cy - r);
    int32_t y1 = (cy + r) >= _cadl_h ? (_cadl_h - 1) : (cy + r);
    int32_t x0 = (cx - r) < 0 ? 0 : (cx - r);
    int32_t x1 = (cx + r) >= _cadl_w ? (_cadl_w - 1) : (cx + r);
    for (int32_t y = y0; y <= y1; y++) {
        int32_t dy = y - cy;
        uint32_t *row = &_cadl_fb[y * _cadl_w];
        for (int32_t x = x0; x <= x1; x++) {
            int32_t dx = x - cx;
            if (dx * dx + dy * dy <= r2) row[x] = c;
        }
    }
}

// 5x7 bitmap font renderer
static const uint8_t _cadl_font5x7[64][7] = {
    {0x00,0x00,0x00,0x00,0x00,0x00,0x00}, //  
    {0x04,0x04,0x04,0x04,0x04,0x00,0x04}, // !
    {0x0A,0x0A,0x00,0x00,0x00,0x00,0x00}, // "
    {0x0A,0x1F,0x0A,0x0A,0x1F,0x0A,0x00}, // #
    {0x00,0x00,0x00,0x00,0x00,0x00,0x00}, // $
    {0x19,0x19,0x02,0x04,0x08,0x13,0x13}, // %
    {0x00,0x00,0x00,0x00,0x00,0x00,0x00}, // &
    {0x04,0x04,0x00,0x00,0x00,0x00,0x00}, // '
    {0x02,0x04,0x08,0x08,0x08,0x04,0x02}, // (
    {0x08,0x04,0x02,0x02,0x02,0x04,0x08}, // )
    {0x00,0x0A,0x04,0x1F,0x04,0x0A,0x00}, // *
    {0x00,0x04,0x04,0x1F,0x04,0x04,0x00}, // +
    {0x00,0x00,0x00,0x00,0x00,0x04,0x08}, // ,
    {0x00,0x00,0x00,0x1F,0x00,0x00,0x00}, // -
    {0x00,0x00,0x00,0x00,0x00,0x06,0x06}, // .
    {0x01,0x02,0x02,0x04,0x08,0x08,0x10}, // /
    {0x0E,0x11,0x13,0x15,0x19,0x11,0x0E}, // 0
    {0x04,0x0C,0x04,0x04,0x04,0x04,0x0E}, // 1
    {0x0E,0x11,0x01,0x06,0x08,0x10,0x1F}, // 2
    {0x1E,0x01,0x01,0x0E,0x01,0x01,0x1E}, // 3
    {0x02,0x06,0x0A,0x12,0x1F,0x02,0x02}, // 4
    {0x1F,0x10,0x1E,0x01,0x01,0x11,0x0E}, // 5
    {0x06,0x08,0x10,0x1E,0x11,0x11,0x0E}, // 6
    {0x1F,0x01,0x02,0x04,0x08,0x08,0x08}, // 7
    {0x0E,0x11,0x11,0x0E,0x11,0x11,0x0E}, // 8
    {0x0E,0x11,0x11,0x0F,0x01,0x02,0x0C}, // 9
    {0x00,0x06,0x06,0x00,0x06,0x06,0x00}, // :
    {0x00,0x00,0x00,0x00,0x00,0x00,0x00}, // ;
    {0x02,0x04,0x08,0x10,0x08,0x04,0x02}, // <
    {0x00,0x00,0x1F,0x00,0x1F,0x00,0x00}, // =
    {0x08,0x04,0x02,0x01,0x02,0x04,0x08}, // >
    {0x0E,0x11,0x01,0x02,0x04,0x00,0x04}, // ?
    {0x00,0x00,0x00,0x00,0x00,0x00,0x00}, // @
    {0x0E,0x11,0x11,0x1F,0x11,0x11,0x11}, // A
    {0x1E,0x11,0x11,0x1E,0x11,0x11,0x1E}, // B
    {0x0E,0x11,0x10,0x10,0x10,0x11,0x0E}, // C
    {0x1E,0x11,0x11,0x11,0x11,0x11,0x1E}, // D
    {0x1F,0x10,0x10,0x1E,0x10,0x10,0x1F}, // E
    {0x1F,0x10,0x10,0x1E,0x10,0x10,0x10}, // F
    {0x0E,0x11,0x10,0x17,0x11,0x11,0x0F}, // G
    {0x11,0x11,0x11,0x1F,0x11,0x11,0x11}, // H
    {0x0E,0x04,0x04,0x04,0x04,0x04,0x0E}, // I
    {0x07,0x02,0x02,0x02,0x12,0x12,0x0C}, // J
    {0x11,0x12,0x14,0x18,0x14,0x12,0x11}, // K
    {0x10,0x10,0x10,0x10,0x10,0x10,0x1F}, // L
    {0x11,0x1B,0x15,0x15,0x11,0x11,0x11}, // M
    {0x11,0x19,0x15,0x13,0x11,0x11,0x11}, // N
    {0x0E,0x11,0x11,0x11,0x11,0x11,0x0E}, // O
    {0x1E,0x11,0x11,0x1E,0x10,0x10,0x10}, // P
    {0x0E,0x11,0x11,0x11,0x15,0x12,0x0D}, // Q
    {0x1E,0x11,0x11,0x1E,0x14,0x12,0x11}, // R
    {0x0F,0x10,0x10,0x0E,0x01,0x01,0x1E}, // S
    {0x1F,0x04,0x04,0x04,0x04,0x04,0x04}, // T
    {0x11,0x11,0x11,0x11,0x11,0x11,0x0E}, // U
    {0x11,0x11,0x11,0x11,0x11,0x0A,0x04}, // V
    {0x11,0x11,0x11,0x15,0x15,0x1B,0x11}, // W
    {0x11,0x11,0x0A,0x04,0x0A,0x11,0x11}, // X
    {0x11,0x11,0x0A,0x04,0x04,0x04,0x04}, // Y
    {0x1F,0x01,0x02,0x04,0x08,0x10,0x1F}, // Z
    {0x0E,0x08,0x08,0x08,0x08,0x08,0x0E}, // [
    {0x00,0x00,0x00,0x00,0x00,0x00,0x00}, // bslash
    {0x0E,0x02,0x02,0x02,0x02,0x02,0x0E}, // ]
    {0x00,0x00,0x00,0x00,0x00,0x00,0x00}, // ^
    {0x00,0x00,0x00,0x00,0x00,0x00,0x1F}, // _
};

static inline void win_text(const char *text, int32_t x, int32_t y, int32_t scale, int32_t rgb) {
    if (!text || scale <= 0) return;
    int32_t cx = x;
    for (const char *p = text; *p; p++) {
        unsigned char c = (unsigned char)*p;
        if (c == '\n') { cx = x; y += 9 * scale; continue; }
        if (c >= 'a' && c <= 'z') c = (unsigned char)(c - 32);
        if (c >= 32 && c < 96) {
            const uint8_t *glyph = _cadl_font5x7[c - 32];
            for (int32_t row = 0; row < 7; row++) {
                uint8_t bits = glyph[row];
                if (!bits) continue;
                for (int32_t col = 0; col < 5; col++) {
                    if (bits & (1u << (4 - col))) {
                        win_rect(cx + col * scale, y + row * scale, scale, scale, rgb);
                    }
                }
            }
        }
        cx += 6 * scale;
    }
}

static inline void win_int(int32_t val, int32_t x, int32_t y, int32_t scale, int32_t rgb) {
    char buf[32];
    snprintf(buf, sizeof(buf), "%d", val);
    win_text(buf, x, y, scale, rgb);
}

static inline void win_text_int(const char *prefix, int32_t val, int32_t x, int32_t y, int32_t scale, int32_t rgb) {
    char buf[128];
    snprintf(buf, sizeof(buf), "%s%d", prefix ? prefix : "", val);
    win_text(buf, x, y, scale, rgb);
}

// PNG decoder & sprite blitter
#define _CADL_MAX_SPRITES 256
typedef struct {
    int32_t w;
    int32_t h;
    uint32_t *px; // 0xAARRGGBB
} _CadlSprite;
static _CadlSprite _cadl_sprites[_CADL_MAX_SPRITES];
static int32_t _cadl_sprite_count = 0;

typedef struct {
    const uint8_t *src;
    size_t len;
    size_t pos;
    uint32_t bitbuf;
    int32_t bitcnt;
} _CadlBitReader;

static inline uint32_t _cadl_br_bits(_CadlBitReader *br, int32_t n) {
    while (br->bitcnt < n) {
        if (br->pos < br->len) br->bitbuf |= ((uint32_t)br->src[br->pos++]) << br->bitcnt;
        br->bitcnt += 8;
    }
    uint32_t v = br->bitbuf & ((1u << n) - 1u);
    br->bitbuf >>= n;
    br->bitcnt -= n;
    return v;
}

typedef struct {
    int32_t count[16];
    int32_t sym[288];
} _CadlHuff;

static void _cadl_huff_build(_CadlHuff *h, const uint8_t *lens, int32_t n) {
    int32_t offs[16];
    memset(h->count, 0, sizeof(h->count));
    for (int32_t i = 0; i < n; i++) h->count[lens[i]]++;
    h->count[0] = 0;
    int32_t sum = 0;
    for (int32_t b = 1; b < 16; b++) { offs[b] = sum; sum += h->count[b]; }
    for (int32_t i = 0; i < n; i++) {
        if (lens[i]) h->sym[offs[lens[i]]++] = i;
    }
}

static int32_t _cadl_huff_dec(_CadlBitReader *br, const _CadlHuff *h) {
    int32_t code = 0, first = 0, idx = 0;
    for (int32_t len = 1; len < 16; len++) {
        code |= (int32_t)_cadl_br_bits(br, 1);
        int32_t cnt = h->count[len];
        if (code - cnt < first) return h->sym[idx + (code - first)];
        idx += cnt;
        first = (first + cnt) << 1;
        code <<= 1;
    }
    return -1;
}

static bool _cadl_inflate(const uint8_t *zdata, size_t zlen, uint8_t *out, size_t out_cap, size_t *out_len) {
    if (zlen < 6) return false;
    // Skip 2-byte zlib header
    _CadlBitReader br = { zdata + 2, zlen - 2, 0, 0, 0 };
    static const int32_t lbase[29] = {3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,31,35,43,51,59,67,83,99,115,131,163,195,227,258};
    static const int32_t lextra[29] = {0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,3,3,3,3,4,4,4,4,5,5,5,5,0};
    static const int32_t dbase[30] = {1,2,3,4,5,7,9,13,17,25,33,49,65,97,129,193,257,385,513,769,1025,1537,2049,3073,4097,6145,8193,12289,16385,24577};
    static const int32_t dextra[30] = {0,0,0,0,1,1,2,2,3,3,4,4,5,5,6,6,7,7,8,8,9,9,10,10,11,11,12,12,13,13};
    static const int32_t cl_order[19] = {16,17,18,0,8,7,9,6,10,5,11,4,12,3,13,2,14,1,15};

    size_t op = 0;
    uint32_t bfinal = 0;
    while (!bfinal) {
        bfinal = _cadl_br_bits(&br, 1);
        uint32_t btype = _cadl_br_bits(&br, 2);
        if (btype == 0) {
            br.bitbuf = 0; br.bitcnt = 0;
            if (br.pos + 4 > br.len) return false;
            uint16_t len = (uint16_t)(br.src[br.pos] | (br.src[br.pos + 1] << 8));
            br.pos += 4;
            if (br.pos + len > br.len || op + len > out_cap) return false;
            memcpy(out + op, br.src + br.pos, len);
            br.pos += len; op += len;
        } else if (btype == 1 || btype == 2) {
            _CadlHuff lit_h, dist_h;
            uint8_t lens[320];
            if (btype == 1) {
                for (int32_t i = 0; i <= 143; i++) lens[i] = 8;
                for (int32_t i = 144; i <= 255; i++) lens[i] = 9;
                for (int32_t i = 256; i <= 279; i++) lens[i] = 7;
                for (int32_t i = 280; i <= 287; i++) lens[i] = 8;
                _cadl_huff_build(&lit_h, lens, 288);
                for (int32_t i = 0; i < 32; i++) lens[i] = 5;
                _cadl_huff_build(&dist_h, lens, 32);
            } else {
                int32_t hlit = (int32_t)_cadl_br_bits(&br, 5) + 257;
                int32_t hdist = (int32_t)_cadl_br_bits(&br, 5) + 1;
                int32_t hclen = (int32_t)_cadl_br_bits(&br, 4) + 4;
                uint8_t clens[19];
                memset(clens, 0, sizeof(clens));
                for (int32_t i = 0; i < hclen; i++) clens[cl_order[i]] = (uint8_t)_cadl_br_bits(&br, 3);
                _CadlHuff cl_h;
                _cadl_huff_build(&cl_h, clens, 19);
                int32_t total = hlit + hdist;
                int32_t idx = 0;
                while (idx < total) {
                    int32_t sym = _cadl_huff_dec(&br, &cl_h);
                    if (sym < 0) return false;
                    if (sym < 16) {
                        lens[idx++] = (uint8_t)sym;
                    } else if (sym == 16) {
                        int32_t rep = (int32_t)_cadl_br_bits(&br, 2) + 3;
                        uint8_t prev = idx > 0 ? lens[idx - 1] : 0;
                        while (rep-- > 0 && idx < total) lens[idx++] = prev;
                    } else if (sym == 17) {
                        int32_t rep = (int32_t)_cadl_br_bits(&br, 3) + 3;
                        while (rep-- > 0 && idx < total) lens[idx++] = 0;
                    } else {
                        int32_t rep = (int32_t)_cadl_br_bits(&br, 7) + 11;
                        while (rep-- > 0 && idx < total) lens[idx++] = 0;
                    }
                }
                _cadl_huff_build(&lit_h, lens, hlit);
                _cadl_huff_build(&dist_h, lens + hlit, hdist);
            }
            for (;;) {
                int32_t sym = _cadl_huff_dec(&br, &lit_h);
                if (sym < 0) return false;
                if (sym < 256) {
                    if (op >= out_cap) return false;
                    out[op++] = (uint8_t)sym;
                } else if (sym == 256) {
                    break;
                } else {
                    int32_t li = sym - 257;
                    if (li < 0 || li >= 29) return false;
                    int32_t length = lbase[li] + (int32_t)_cadl_br_bits(&br, lextra[li]);
                    int32_t di = _cadl_huff_dec(&br, &dist_h);
                    if (di < 0 || di >= 30) return false;
                    int32_t dist = dbase[di] + (int32_t)_cadl_br_bits(&br, dextra[di]);
                    if ((size_t)dist > op || op + (size_t)length > out_cap) return false;
                    for (int32_t k = 0; k < length; k++) {
                        out[op] = out[op - (size_t)dist];
                        op++;
                    }
                }
            }
        } else {
            return false;
        }
    }
    *out_len = op;
    return true;
}

static inline uint32_t _cadl_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static inline uint8_t _cadl_paeth(uint8_t a, uint8_t b, uint8_t c) {
    int32_t p = (int32_t)a + (int32_t)b - (int32_t)c;
    int32_t pa = abs(p - (int32_t)a);
    int32_t pb = abs(p - (int32_t)b);
    int32_t pc = abs(p - (int32_t)c);
    if (pa <= pb && pa <= pc) return a;
    return (pb <= pc) ? b : c;
}

static int32_t sprite_load(const char *path) {
    if (_cadl_sprite_count >= _CADL_MAX_SPRITES) {
        fprintf(stderr, "CADL sprite_load: max sprite limit (%d) reached\n", _CADL_MAX_SPRITES);
        return -1;
    }
    FILE *f = fopen(path, "rb");
    if (!f) {
        fprintf(stderr, "CADL sprite_load: cannot open '%s'\n", path);
        return -1;
    }
    fseek(f, 0, SEEK_END);
    long fsize_l = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (fsize_l < 24) { fclose(f); return -1; }
    size_t fsize = (size_t)fsize_l;
    uint8_t *buf = (uint8_t *)malloc(fsize);
    if (!buf) { fclose(f); return -1; }
    if (fread(buf, 1, fsize, f) != fsize) { free(buf); fclose(f); return -1; }
    fclose(f);

    static const uint8_t sig[8] = {137,80,78,71,13,10,26,10};
    if (memcmp(buf, sig, 8) != 0) {
        fprintf(stderr, "CADL sprite_load: '%s' is not a valid PNG file\n", path);
        free(buf); return -1;
    }

    uint32_t w = 0, h = 0;
    uint8_t bit_depth = 0, color_type = 0;
    uint8_t plte[768]; int32_t plte_n = 0;
    uint8_t trns[256]; memset(trns, 255, sizeof(trns));
    uint8_t *idat = NULL; size_t idat_len = 0, idat_cap = 0;

    size_t pos = 8;
    while (pos + 12 <= fsize) {
        uint32_t clen = _cadl_be32(buf + pos);
        const uint8_t *ctype = buf + pos + 4;
        const uint8_t *cdata = buf + pos + 8;
        if (pos + 12 + clen > fsize) break;
        if (memcmp(ctype, "IHDR", 4) == 0 && clen >= 13) {
            w = _cadl_be32(cdata);
            h = _cadl_be32(cdata + 4);
            bit_depth = cdata[8];
            color_type = cdata[9];
        } else if (memcmp(ctype, "PLTE", 4) == 0) {
            plte_n = (int32_t)(clen / 3);
            if (plte_n > 256) plte_n = 256;
            memcpy(plte, cdata, (size_t)plte_n * 3);
        } else if (memcmp(ctype, "tRNS", 4) == 0 && color_type == 3) {
            size_t n = clen > 256 ? 256 : clen;
            memcpy(trns, cdata, n);
        } else if (memcmp(ctype, "IDAT", 4) == 0) {
            if (idat_len + clen > idat_cap) {
                idat_cap = (idat_len + clen) * 2 + 1024;
                idat = (uint8_t *)realloc(idat, idat_cap);
            }
            memcpy(idat + idat_len, cdata, clen);
            idat_len += clen;
        } else if (memcmp(ctype, "IEND", 4) == 0) {
            break;
        }
        pos += 12 + clen;
    }
    free(buf);

    if (w == 0 || h == 0 || bit_depth != 8 || !idat) {
        fprintf(stderr, "CADL sprite_load: unsupported PNG format in '%s' (need 8-bit PNG)\n", path);
        free(idat); return -1;
    }
    int32_t bpp = (color_type == 6) ? 4 : (color_type == 2) ? 3 : (color_type == 4) ? 2 : 1;
    size_t stride = (size_t)w * (size_t)bpp;
    size_t raw_cap = (stride + 1) * (size_t)h;
    uint8_t *raw = (uint8_t *)malloc(raw_cap);
    size_t raw_len = 0;
    bool ok = raw && _cadl_inflate(idat, idat_len, raw, raw_cap, &raw_len);
    free(idat);
    if (!ok || raw_len < raw_cap) {
        fprintf(stderr, "CADL sprite_load: failed to decode PNG stream in '%s'\n", path);
        free(raw); return -1;
    }

    uint8_t *recon = (uint8_t *)calloc((size_t)h * stride, 1);
    uint32_t *px = (uint32_t *)malloc((size_t)w * (size_t)h * sizeof(uint32_t));
    if (!recon || !px) { free(raw); free(recon); free(px); return -1; }

    for (uint32_t y = 0; y < h; y++) {
        uint8_t ftype = raw[y * (stride + 1)];
        const uint8_t *src_row = raw + y * (stride + 1) + 1;
        uint8_t *dst_row = recon + y * stride;
        const uint8_t *prev_row = (y > 0) ? (recon + (y - 1) * stride) : NULL;
        for (size_t i = 0; i < stride; i++) {
            uint8_t a = (i >= (size_t)bpp) ? dst_row[i - (size_t)bpp] : 0;
            uint8_t b = prev_row ? prev_row[i] : 0;
            uint8_t c = (prev_row && i >= (size_t)bpp) ? prev_row[i - (size_t)bpp] : 0;
            uint8_t v = src_row[i];
            if (ftype == 1) v = (uint8_t)(v + a);
            else if (ftype == 2) v = (uint8_t)(v + b);
            else if (ftype == 3) v = (uint8_t)(v + ((a + b) >> 1));
            else if (ftype == 4) v = (uint8_t)(v + _cadl_paeth(a, b, c));
            dst_row[i] = v;
        }
        for (uint32_t x = 0; x < w; x++) {
            uint8_t r = 0, g = 0, b_c = 0, a_c = 255;
            const uint8_t *p_in = dst_row + (size_t)x * (size_t)bpp;
            if (color_type == 6) { r = p_in[0]; g = p_in[1]; b_c = p_in[2]; a_c = p_in[3]; }
            else if (color_type == 2) { r = p_in[0]; g = p_in[1]; b_c = p_in[2]; }
            else if (color_type == 3) {
                uint8_t idx = p_in[0];
                if (idx < plte_n) { r = plte[idx*3]; g = plte[idx*3+1]; b_c = plte[idx*3+2]; a_c = trns[idx]; }
            } else if (color_type == 4) { r = g = b_c = p_in[0]; a_c = p_in[1]; }
            else { r = g = b_c = p_in[0]; }
            px[y * w + x] = ((uint32_t)a_c << 24) | ((uint32_t)r << 16) | ((uint32_t)g << 8) | (uint32_t)b_c;
        }
    }
    free(raw);
    free(recon);

    int32_t id = _cadl_sprite_count++;
    _cadl_sprites[id].w = (int32_t)w;
    _cadl_sprites[id].h = (int32_t)h;
    _cadl_sprites[id].px = px;
    return id;
}

static inline int32_t sprite_w(int32_t id) {
    return (id >= 0 && id < _cadl_sprite_count) ? _cadl_sprites[id].w : 0;
}
static inline int32_t sprite_h(int32_t id) {
    return (id >= 0 && id < _cadl_sprite_count) ? _cadl_sprites[id].h : 0;
}

static inline void _cadl_blend_px(int32_t x, int32_t y, uint32_t argb) {
    if ((uint32_t)x >= (uint32_t)_cadl_w || (uint32_t)y >= (uint32_t)_cadl_h) return;
    uint32_t a = (argb >> 24) & 0xFFu;
    if (a == 0u) return;
    uint32_t *dst = &_cadl_fb[y * _cadl_w + x];
    if (a == 255u) {
        *dst = argb & 0x00FFFFFFu;
        return;
    }
    uint32_t d = *dst;
    uint32_t ia = 255u - a;
    uint32_t r = (((argb >> 16) & 0xFFu) * a + ((d >> 16) & 0xFFu) * ia) >> 8;
    uint32_t g = (((argb >> 8) & 0xFFu) * a + ((d >> 8) & 0xFFu) * ia) >> 8;
    uint32_t b = ((argb & 0xFFu) * a + (d & 0xFFu) * ia) >> 8;
    *dst = (r << 16) | (g << 8) | b;
}

static inline void win_sprite(int32_t id, int32_t cx, int32_t cy, int32_t scale) {
    if (id < 0 || id >= _cadl_sprite_count || scale <= 0) return;
    _CadlSprite *s = &_cadl_sprites[id];
    int32_t x0 = cx - (s->w * scale) / 2;
    int32_t y0 = cy - (s->h * scale) / 2;
    for (int32_t sy = 0; sy < s->h; sy++) {
        for (int32_t sx = 0; sx < s->w; sx++) {
            uint32_t col = s->px[sy * s->w + sx];
            if ((col >> 24) == 0u) continue;
            int32_t bx = x0 + sx * scale;
            int32_t by = y0 + sy * scale;
            for (int32_t dy = 0; dy < scale; dy++) {
                for (int32_t dx = 0; dx < scale; dx++) {
                    _cadl_blend_px(bx + dx, by + dy, col);
                }
            }
        }
    }
}

static inline void win_sprite_rot(int32_t id, int32_t cx, int32_t cy, int32_t scale, float angle) {
    if (id < 0 || id >= _cadl_sprite_count || scale <= 0) return;
    _CadlSprite *s = &_cadl_sprites[id];
    float hw = (float)(s->w * scale) * 0.5f;
    float hh = (float)(s->h * scale) * 0.5f;
    int32_t rad = (int32_t)(sqrtf(hw * hw + hh * hh)) + 2;
    float ca = cos(-angle);
    float sa = sin(-angle);
    float inv_s = 1.0f / (float)scale;
    float scx = (float)s->w * 0.5f;
    float scy = (float)s->h * 0.5f;
    int32_t y0 = (cy - rad) < 0 ? 0 : (cy - rad);
    int32_t y1 = (cy + rad) >= _cadl_h ? (_cadl_h - 1) : (cy + rad);
    int32_t x0 = (cx - rad) < 0 ? 0 : (cx - rad);
    int32_t x1 = (cx + rad) >= _cadl_w ? (_cadl_w - 1) : (cx + rad);
    for (int32_t y = y0; y <= y1; y++) {
        float dy = (float)(y - cy);
        for (int32_t x = x0; x <= x1; x++) {
            float dx = (float)(x - cx);
            float u = (dx * ca - dy * sa) * inv_s + scx;
            float v = (dx * sa + dy * ca) * inv_s + scy;
            int32_t sx = (int32_t)floorf(u);
            int32_t sy = (int32_t)floorf(v);
            if ((uint32_t)sx < (uint32_t)s->w && (uint32_t)sy < (uint32_t)s->h) {
                uint32_t col = s->px[sy * s->w + sx];
                if ((col >> 24) != 0u) _cadl_blend_px(x, y, col);
            }
        }
    }
}

// 16-voice stereo & 3D spatial audio mixer
#define _CADL_MAX_VOICES 16
#define _CADL_AUDIO_SR 44100
#define _CADL_AUDIO_BUFS 4
#define _CADL_AUDIO_FRAMES 512

typedef struct {
    volatile int32_t active;
    float freq_start;
    float freq_end;
    float phase;
    int32_t sample_pos;
    int32_t total_samples;
    int32_t wave; // 0=sine, 1=square, 2=noise, 3=saw
    float gain;
    int32_t is_3d;
    float x, y, z;
    float max_dist;
    float cur_gl, cur_gr;
} _CadlVoice;

static _CadlVoice _cadl_voices[_CADL_MAX_VOICES];
static volatile float _cadl_lis_x = 0.0f, _cadl_lis_y = 0.0f, _cadl_lis_z = 0.0f;
static volatile float _cadl_lis_rx = 1.0f, _cadl_lis_ry = 0.0f, _cadl_lis_rz = 0.0f;
#ifdef _WIN32
static volatile LONG _cadl_lis_seq = 0;
#endif

static void audio_listener(float x, float y, float z, float fx, float fy, float fz) {
    (void)fy;
    // Right vector = normalize(forward x up(0,1,0)) = (-fz, 0, fx)
    float rx = -fz, rz = fx;
    float rl = sqrtf(rx * rx + rz * rz);
    if (rl > 1e-6f) { rx /= rl; rz /= rl; }
    else { rx = 1.0f; rz = 0.0f; }
#ifdef _WIN32
    InterlockedIncrement(&_cadl_lis_seq); // odd = write in progress
#endif
    _cadl_lis_x = x;
    _cadl_lis_y = y;
    _cadl_lis_z = z;
    _cadl_lis_rx = rx;
    _cadl_lis_ry = 0.0f;
    _cadl_lis_rz = rz;
#ifdef _WIN32
    InterlockedIncrement(&_cadl_lis_seq); // even = consistent snapshot
#endif
}

static float audio_pan_at(float x, float y, float z) {
    float dx = x - _cadl_lis_x;
    float dy = y - _cadl_lis_y;
    float dz = z - _cadl_lis_z;
    float dist = sqrtf(dx * dx + dy * dy + dz * dz);
    if (dist < 1e-4f) return 0.0f;
    float pan = (dx * _cadl_lis_rx + dy * _cadl_lis_ry + dz * _cadl_lis_rz) / dist;
    if (pan < -1.0f) pan = -1.0f;
    if (pan > 1.0f) pan = 1.0f;
    return pan;
}

static float audio_atten_at(float x, float y, float z, float max_dist) {
    if (max_dist <= 0.0f) max_dist = 25.0f;
    float dx = x - _cadl_lis_x;
    float dy = y - _cadl_lis_y;
    float dz = z - _cadl_lis_z;
    float dist = sqrtf(dx * dx + dy * dy + dz * dz);
    if (dist >= max_dist) return 0.0f;
    float norm = dist / max_dist;
    return (1.0f - norm) * (1.0f - norm);
}

#ifdef _WIN32
static volatile LONG _cadl_audio_started = 0;

static void _cadl_spatial_gains_snap(
    float lx, float ly, float lz, float lrx, float lrz,
    float sx, float sy, float sz, float max_dist, float base_gain,
    float *out_l, float *out_r)
{
    if (max_dist <= 0.0f) max_dist = 25.0f;
    float dx = sx - lx, dy = sy - ly, dz = sz - lz;
    float dist = sqrtf(dx * dx + dy * dy + dz * dz);
    float atten = 0.0f;
    if (dist < max_dist) {
        float norm = dist / max_dist;
        atten = (1.0f - norm) * (1.0f - norm);
    }
    float pan = 0.0f;
    if (dist > 1e-4f) {
        pan = (dx * lrx + dz * lrz) / dist;
        if (pan < -1.0f) pan = -1.0f;
        if (pan > 1.0f) pan = 1.0f;
    }
    float ang = (pan + 1.0f) * 0.78539816f;
    *out_l = base_gain * atten * cosf(ang) * 1.4142135f;
    *out_r = base_gain * atten * sinf(ang) * 1.4142135f;
}

static void _cadl_mix_block(int16_t *out, int32_t nframes, uint32_t *rng_state) {
    const float two_pi = 6.2831853f;
    const float inv_sr = 1.0f / (float)_CADL_AUDIO_SR;
    const float inv_n = 1.0f / (float)(nframes > 0 ? nframes : 1);

    // Lock-free seqlock snapshot of 3D listener (zero torn reads on fast mouse spins!)
    float lx, ly, lz, lrx, lrz;
    for (int tries = 0; tries < 8; tries++) {
        LONG s1 = InterlockedCompareExchange(&_cadl_lis_seq, 0, 0);
        if (s1 & 1) continue;
        lx = _cadl_lis_x; ly = _cadl_lis_y; lz = _cadl_lis_z;
        lrx = _cadl_lis_rx; lrz = _cadl_lis_rz;
        LONG s2 = InterlockedCompareExchange(&_cadl_lis_seq, 0, 0);
        if (s1 == s2) break;
    }

    // Precompute smooth per-sample stereo gain ramps for each active voice (zero zipper noise!)
    float step_l[_CADL_MAX_VOICES];
    float step_r[_CADL_MAX_VOICES];
    for (int32_t v = 0; v < _CADL_MAX_VOICES; v++) {
        _CadlVoice *vc = &_cadl_voices[v];
        if (!vc->active) { step_l[v] = 0.0f; step_r[v] = 0.0f; continue; }
        float tgt_l = vc->gain, tgt_r = vc->gain;
        if (vc->is_3d) {
            _cadl_spatial_gains_snap(lx, ly, lz, lrx, lrz,
                vc->x, vc->y, vc->z, vc->max_dist, vc->gain, &tgt_l, &tgt_r);
        }
        step_l[v] = (tgt_l - vc->cur_gl) * inv_n;
        step_r[v] = (tgt_r - vc->cur_gr) * inv_n;
    }

    for (int32_t i = 0; i < nframes; i++) {
        float mix_l = 0.0f;
        float mix_r = 0.0f;
        for (int32_t v = 0; v < _CADL_MAX_VOICES; v++) {
            _CadlVoice *vc = &_cadl_voices[v];
            if (!vc->active) continue;
            int32_t pos = vc->sample_pos;
            int32_t tot = vc->total_samples;
            if (pos >= tot) {
                InterlockedExchange((volatile LONG *)&vc->active, 0);
                continue;
            }
            float t = (float)pos / (float)tot;
            float freq = vc->freq_start + (vc->freq_end - vc->freq_start) * t;
            vc->phase += two_pi * freq * inv_sr;
            if (vc->phase >= two_pi) vc->phase -= two_pi;

            float env = (1.0f - t) * (1.0f - t);
            if (pos < 96) env *= ((float)pos / 96.0f);

            float s = 0.0f;
            if (vc->wave == 0) {
                s = sinf(vc->phase);
            } else if (vc->wave == 1) {
                s = (vc->phase < 3.1415926f) ? 0.65f : -0.65f;
            } else if (vc->wave == 2) {
                uint32_t x = *rng_state;
                x ^= x << 13; x ^= x >> 17; x ^= x << 5;
                *rng_state = x;
                float n = ((float)(x & 0xFFFFu) / 32768.0f) - 1.0f;
                s = 0.78f * n + 0.22f * sinf(vc->phase);
            } else {
                s = (vc->phase / 3.1415926f) - 1.0f;
            }

            vc->cur_gl += step_l[v];
            vc->cur_gr += step_r[v];
            mix_l += s * env * vc->cur_gl;
            mix_r += s * env * vc->cur_gr;
            vc->sample_pos = pos + 1;
            if (vc->sample_pos >= tot) {
                InterlockedExchange((volatile LONG *)&vc->active, 0);
            }
        }
        float lim_l = mix_l / (1.0f + fabsf(mix_l));
        float lim_r = mix_r / (1.0f + fabsf(mix_r));
        out[i * 2 + 0] = (int16_t)(lim_l * 24000.0f);
        out[i * 2 + 1] = (int16_t)(lim_r * 24000.0f);
    }
}

static DWORD WINAPI _cadl_audio_thread(LPVOID unused) {
    (void)unused;
    WAVEFORMATEX wfx;
    memset(&wfx, 0, sizeof(wfx));
    wfx.wFormatTag = WAVE_FORMAT_PCM;
    wfx.nChannels = 2;
    wfx.nSamplesPerSec = _CADL_AUDIO_SR;
    wfx.wBitsPerSample = 16;
    wfx.nBlockAlign = 4;
    wfx.nAvgBytesPerSec = _CADL_AUDIO_SR * 4;

    HANDLE evt = CreateEventA(NULL, FALSE, FALSE, NULL);
    HWAVEOUT hwo = NULL;
    if (waveOutOpen(&hwo, WAVE_MAPPER, &wfx, (DWORD_PTR)evt, 0, CALLBACK_EVENT) != MMSYSERR_NOERROR) {
        if (evt) CloseHandle(evt);
        return 0;
    }

    static int16_t pcm[_CADL_AUDIO_BUFS][_CADL_AUDIO_FRAMES * 2];
    WAVEHDR hdr[_CADL_AUDIO_BUFS];
    uint32_t rng = 0x13579BDFu;
    for (int32_t b = 0; b < _CADL_AUDIO_BUFS; b++) {
        memset(pcm[b], 0, sizeof(pcm[b]));
        memset(&hdr[b], 0, sizeof(WAVEHDR));
        hdr[b].lpData = (LPSTR)pcm[b];
        hdr[b].dwBufferLength = _CADL_AUDIO_FRAMES * 2 * sizeof(int16_t);
        waveOutPrepareHeader(hwo, &hdr[b], sizeof(WAVEHDR));
        waveOutWrite(hwo, &hdr[b], sizeof(WAVEHDR));
    }

    for (;;) {
        WaitForSingleObject(evt, 20);
        for (int32_t b = 0; b < _CADL_AUDIO_BUFS; b++) {
            if (hdr[b].dwFlags & WHDR_DONE) {
                _cadl_mix_block(pcm[b], _CADL_AUDIO_FRAMES, &rng);
                waveOutWrite(hwo, &hdr[b], sizeof(WAVEHDR));
            }
        }
    }
    return 0;
}

static void _cadl_audio_ensure_started(void) {
    if (InterlockedCompareExchange(&_cadl_audio_started, 1, 0) == 0) {
        HANDLE th = CreateThread(NULL, 0, _cadl_audio_thread, NULL, 0, NULL);
        if (th) {
            SetThreadPriority(th, THREAD_PRIORITY_ABOVE_NORMAL);
            CloseHandle(th);
        }
    }
}
#endif

static void sfx_play(float freq_start, float freq_end, int32_t ms, int32_t wave, float vol) {
    if (ms < 10) ms = 10;
    if (ms > 2000) ms = 2000;
    if (vol < 0.0f) vol = 0.0f;
    if (vol > 2.0f) vol = 2.0f;
#ifdef _WIN32
    _cadl_audio_ensure_started();
    for (int32_t v = 0; v < _CADL_MAX_VOICES; v++) {
        if (_cadl_voices[v].active == 0) {
            _CadlVoice *vc = &_cadl_voices[v];
            vc->freq_start = freq_start;
            vc->freq_end = freq_end;
            vc->phase = 0.0f;
            vc->sample_pos = 0;
            vc->total_samples = (_CADL_AUDIO_SR * ms) / 1000;
            vc->wave = wave;
            vc->gain = vol * 0.45f;
            vc->cur_gl = vc->gain;
            vc->cur_gr = vc->gain;
            vc->is_3d = 0;
            InterlockedExchange((volatile LONG *)&vc->active, 1);
            return;
        }
    }
#else
    (void)freq_start; (void)freq_end; (void)wave; (void)vol;
#endif
}

static void sfx_play3d(float freq_start, float freq_end, int32_t ms, int32_t wave, float vol, float x, float y, float z, float max_dist) {
    if (ms < 10) ms = 10;
    if (ms > 2000) ms = 2000;
    if (vol < 0.0f) vol = 0.0f;
    if (vol > 2.0f) vol = 2.0f;
    if (max_dist <= 0.0f) max_dist = 25.0f;
#ifdef _WIN32
    _cadl_audio_ensure_started();
    for (int32_t v = 0; v < _CADL_MAX_VOICES; v++) {
        if (_cadl_voices[v].active == 0) {
            _CadlVoice *vc = &_cadl_voices[v];
            vc->freq_start = freq_start;
            vc->freq_end = freq_end;
            vc->phase = 0.0f;
            vc->sample_pos = 0;
            vc->total_samples = (_CADL_AUDIO_SR * ms) / 1000;
            vc->wave = wave;
            vc->gain = vol * 0.50f;
            vc->is_3d = 1;
            vc->x = x; vc->y = y; vc->z = z;
            vc->max_dist = max_dist;
            _cadl_spatial_gains_snap(_cadl_lis_x, _cadl_lis_y, _cadl_lis_z,
                _cadl_lis_rx, _cadl_lis_rz, x, y, z, max_dist, vc->gain, &vc->cur_gl, &vc->cur_gr);
            InterlockedExchange((volatile LONG *)&vc->active, 1);
            return;
        }
    }
#else
    (void)freq_start; (void)freq_end; (void)wave; (void)vol; (void)x; (void)y; (void)z; (void)max_dist;
#endif
}

static void sfx_beep(float freq_start, float freq_end, int32_t ms, int32_t wave) {
    sfx_play(freq_start, freq_end, ms, wave, 1.0f);
}

#ifdef _WIN32
static HWND _cadl_hwnd = NULL;
static HDC _cadl_hdc = NULL;
static BITMAPINFO _cadl_bmi;

static LRESULT CALLBACK _cadl_wndproc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_CLOSE:
        case WM_DESTROY:
            _cadl_open = false;
            PostQuitMessage(0);
            return 0;
        case WM_KEYDOWN:
            if (wp < 256) _cadl_keys[wp] = true;
            if (wp == VK_ESCAPE) { _cadl_open = false; PostQuitMessage(0); }
            return 0;
        case WM_KEYUP:
            if (wp < 256) _cadl_keys[wp] = false;
            return 0;
        case WM_KILLFOCUS:
            memset(_cadl_keys, 0, sizeof(_cadl_keys));
            _cadl_mleft = false; _cadl_mright = false;
            return 0;
        case WM_MOUSEMOVE:
            _cadl_mx = (float)(int16_t)(lp & 0xFFFF);
            _cadl_my = (float)(int16_t)((lp >> 16) & 0xFFFF);
            return 0;
        case WM_LBUTTONDOWN: _cadl_mleft = true; _cadl_mclicked = true; return 0;
        case WM_CHAR:
            if (_cadl_char_len < 63) {
                unsigned int ch = (unsigned int)wp;
                if ((ch >= 32u && ch <= 126u) || ch == 8u || ch == 13u) {
                    _cadl_char_buf[_cadl_char_len++] = (char)ch;
                }
            }
            return 0;
        case WM_LBUTTONUP:   _cadl_mleft = false; return 0;
        case WM_RBUTTONDOWN: _cadl_mright = true; return 0;
        case WM_RBUTTONUP:   _cadl_mright = false; return 0;
    }
    return DefWindowProcA(hwnd, msg, wp, lp);
}

static void win_open(const char *title, int32_t w, int32_t h) {
    memset(_cadl_keys, 0, sizeof(_cadl_keys));
    _cadl_base_title = title;
    _cadl_w = w; _cadl_h = h;
    _cadl_mx = (float)w * 0.5f; _cadl_my = (float)h * 0.5f;
    _cadl_fb = (uint32_t *)calloc((size_t)w * (size_t)h, sizeof(uint32_t));

    HINSTANCE hinst = GetModuleHandleA(NULL);
    WNDCLASSA wc;
    memset(&wc, 0, sizeof(wc));
    wc.lpfnWndProc = _cadl_wndproc;
    wc.hInstance = hinst;
    wc.lpszClassName = "CADLWindowClass";
    wc.hCursor = LoadCursorA(NULL, IDC_ARROW);
    RegisterClassA(&wc);

    RECT rc = { 0, 0, w, h };
    DWORD style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX;
    AdjustWindowRect(&rc, style, FALSE);

    _cadl_hwnd = CreateWindowExA(
        0, "CADLWindowClass", title, style,
        CW_USEDEFAULT, CW_USEDEFAULT,
        rc.right - rc.left, rc.bottom - rc.top,
        NULL, NULL, hinst, NULL
    );
    if (!_cadl_hwnd) { fprintf(stderr, "CADL Error: CreateWindowExA failed\n"); exit(1); }
    ShowWindow(_cadl_hwnd, SW_SHOW);
    _cadl_hdc = GetDC(_cadl_hwnd);

    memset(&_cadl_bmi, 0, sizeof(_cadl_bmi));
    _cadl_bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    _cadl_bmi.bmiHeader.biWidth = w;
    _cadl_bmi.bmiHeader.biHeight = -h;
    _cadl_bmi.bmiHeader.biPlanes = 1;
    _cadl_bmi.bmiHeader.biBitCount = 32;
    _cadl_bmi.bmiHeader.biCompression = BI_RGB;

    _cadl_open = true;
    _cadl_fps_t0 = clock_ms();
    _cadl_fps_frames = 0;
}

static bool win_running(void) {
    _cadl_mclicked = false;
    _cadl_char_len = 0;
    MSG msg;
    while (PeekMessageA(&msg, NULL, 0, 0, PM_REMOVE)) {
        if (msg.message == WM_QUIT) _cadl_open = false;
        TranslateMessage(&msg);
        DispatchMessageA(&msg);
    }
    return _cadl_open;
}

static void win_present(void) {
    if (!_cadl_fb || !_cadl_hdc) return;
    StretchDIBits(
        _cadl_hdc, 0, 0, _cadl_w, _cadl_h,
        0, 0, _cadl_w, _cadl_h,
        _cadl_fb, &_cadl_bmi, DIB_RGB_COLORS, SRCCOPY
    );
    _cadl_fps_frames++;
    double now = clock_ms();
    if (now - _cadl_fps_t0 >= 250.0) {
        double fps = (double)_cadl_fps_frames * 1000.0 / (now - _cadl_fps_t0);
        char buf[256];
        snprintf(buf, sizeof(buf), "%s  |  %.0f FPS", _cadl_base_title, fps);
        SetWindowTextA(_cadl_hwnd, buf);
        _cadl_fps_t0 = now;
        _cadl_fps_frames = 0;
    }
}
#else
static int32_t _cadl_headless_frames = 0;
static void win_open(const char *title, int32_t w, int32_t h) {
    memset(_cadl_keys, 0, sizeof(_cadl_keys));
    _cadl_base_title = title;
    _cadl_w = w; _cadl_h = h;
    _cadl_mx = (float)w * 0.5f; _cadl_my = (float)h * 0.5f;
    _cadl_fb = (uint32_t *)calloc((size_t)w * (size_t)h, sizeof(uint32_t));
    _cadl_open = true;
    _cadl_headless_frames = 0;
    printf("[CADL headless verify] Opened virtual %dx%d window: %s\n", w, h, title);
}
static bool win_running(void) { return _cadl_open && _cadl_headless_frames < 5; }
static void win_present(void) { _cadl_headless_frames++; }
#endif

// =====================================================================
// Immediate-mode desktop UI
// =====================================================================
static inline void _cadl_2d_panel(int32_t x, int32_t y, int32_t w, int32_t h, int32_t bg, int32_t border) {
    win_rect(x, y, w, h, bg);
    if (border >= 0) {
        win_rect(x, y, w, 1, border);
        win_rect(x, y + h - 1, w, 1, border);
        win_rect(x, y, 1, h, border);
        win_rect(x + w - 1, y, 1, h, border);
    }
}

static inline bool _cadl_2d_button(int32_t x, int32_t y, int32_t w, int32_t h, const char *label, int32_t bg, int32_t hover_bg) {
    bool hovered = (_cadl_mx >= (float)x && _cadl_mx <= (float)(x + w) &&
                    _cadl_my >= (float)y && _cadl_my <= (float)(y + h));
    _cadl_2d_panel(x, y, w, h, hovered ? hover_bg : bg, hovered ? 0x99AAB5 : 0x3F4147);
    if (label && *label) {
        int32_t scale = 2;
        int32_t tw = (int32_t)strlen(label) * 6 * scale;
        int32_t tx = x + (w - tw) / 2;
        int32_t ty = y + (h - 7 * scale) / 2;
        if (tx < x + 6) tx = x + 6;
        win_text(label, tx, ty, scale, 0xFFFFFF);
    }
    return hovered && _cadl_mclicked;
}

static inline void ui_badge(int32_t x, int32_t y, const char *text, int32_t bg, int32_t fg) {
    if (!text) text = "";
    int32_t scale = 2;
    int32_t tw = (int32_t)strlen(text) * 6 * scale;
    win_rect(x, y, tw + 16, 26, bg);
    win_text(text, x + 8, y + 6, scale, fg);
}

static inline void ui_progress(int32_t x, int32_t y, int32_t w, int32_t h, float pct, int32_t fill_rgb) {
    if (pct < 0.0f) pct = 0.0f;
    if (pct > 1.0f) pct = 1.0f;
    _cadl_2d_panel(x, y, w, h, 0x1E1F22, 0x3F4147);
    int32_t fw = (int32_t)((float)(w - 2) * pct);
    if (fw > 0) win_rect(x + 1, y + 1, fw, h - 2, fill_rgb);
}

#define _CADL_MAX_INPUTS 16
static char _cadl_inputs[_CADL_MAX_INPUTS][256];
static int32_t _cadl_input_lens[_CADL_MAX_INPUTS];
static bool _cadl_input_sub[_CADL_MAX_INPUTS];
static int32_t _cadl_focused_input = -1;

static inline void ui_input_focus(int32_t id) {
    if (id >= 0 && id < _CADL_MAX_INPUTS) _cadl_focused_input = id;
}

static inline void ui_input_clear(int32_t id) {
    if (id >= 0 && id < _CADL_MAX_INPUTS) {
        _cadl_inputs[id][0] = '\0';
        _cadl_input_lens[id] = 0;
        _cadl_input_sub[id] = false;
    }
}

static inline bool ui_input_submitted(int32_t id) {
    if (id < 0 || id >= _CADL_MAX_INPUTS) return false;
    return _cadl_input_sub[id];
}

static inline const char *ui_input(int32_t id, int32_t x, int32_t y, int32_t w, int32_t h, const char *placeholder) {
    if (id < 0 || id >= _CADL_MAX_INPUTS) return "";
    _cadl_input_sub[id] = false;
    bool hovered = (_cadl_mx >= (float)x && _cadl_mx <= (float)(x + w) &&
                    _cadl_my >= (float)y && _cadl_my <= (float)(y + h));
    if (_cadl_mclicked && hovered) _cadl_focused_input = id;

    bool focused = (_cadl_focused_input == id);
    if (focused && _cadl_char_len > 0) {
        for (int32_t i = 0; i < _cadl_char_len; i++) {
            char c = _cadl_char_buf[i];
            if (c == 8) { // Backspace
                if (_cadl_input_lens[id] > 0) {
                    _cadl_input_lens[id]--;
                    _cadl_inputs[id][_cadl_input_lens[id]] = '\0';
                }
            } else if (c == 13) { // Enter
                _cadl_input_sub[id] = true;
            } else if (c >= 32 && c <= 126 && _cadl_input_lens[id] < 250) {
                _cadl_inputs[id][_cadl_input_lens[id]++] = c;
                _cadl_inputs[id][_cadl_input_lens[id]] = '\0';
            }
        }
    }

    _cadl_2d_panel(x, y, w, h, 0x383A40, focused ? 0x5865F2 : 0x4E5058);
    int32_t scale = 2;
    int32_t ty = y + (h - 7 * scale) / 2;
    if (_cadl_input_lens[id] > 0) {
        win_text(_cadl_inputs[id], x + 10, ty, scale, 0xF2F3F5);
    } else if (placeholder && *placeholder) {
        win_text(placeholder, x + 10, ty, scale, 0x80848E);
    }
    if (focused && (((int32_t)(clock_ms() / 450.0)) % 2 == 0)) {
        int32_t cx = x + 10 + _cadl_input_lens[id] * 6 * scale;
        if (cx < x + w - 8) win_rect(cx, ty - 2, 2, 7 * scale + 4, 0xF2F3F5);
    }
    return _cadl_inputs[id];
}

// =====================================================================
// UDP voice engine (16kHz PCM)
// =====================================================================
#define _CADL_VOICE_RATE 16000
#define _CADL_VOICE_SAMPLES 320      // 20 ms @ 16 kHz
#define _CADL_VOICE_BYTES 640        // 320 * 2 bytes (16-bit mono PCM)
#define _CADL_VOICE_HDR 12           // "CDLV" (4) + room_id (4) + sender_id (4)
#define _CADL_VOICE_PKT (_CADL_VOICE_HDR + _CADL_VOICE_BYTES)

typedef struct {
    struct sockaddr_in addr;
    int32_t room_id;
    uint32_t sender_id;
    double last_seen_ms;
    uint8_t active;
} _CadlVoicePeer;

static volatile int _cadl_vrelay_running = 0;
static int32_t _cadl_vrelay_port = 0;

#ifdef _WIN32
static DWORD WINAPI _cadl_vrelay_thread(LPVOID arg) {
#else
static void *_cadl_vrelay_thread(void *arg) {
#endif
    (void)arg;
    _cadl_net_init();
    _cadl_raw_sock_t s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s == _CADL_INVALID_SOCK) { _cadl_vrelay_running = 0; return 0; }
    int opt = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, (const char *)&opt, sizeof(opt));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons((uint16_t)_cadl_vrelay_port);
    if (bind(s, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        _cadl_close_raw_sock(s);
        _cadl_vrelay_running = 0;
        return 0;
    }

    _CadlVoicePeer peers[64];
    memset(peers, 0, sizeof(peers));
    uint8_t pkt[_CADL_VOICE_PKT + 64];

    while (_cadl_vrelay_running) {
#ifdef _WIN32
        WSAPOLLFD pfd; pfd.fd = s; pfd.events = POLLRDNORM; pfd.revents = 0;
        if (WSAPoll(&pfd, 1, 50) <= 0) continue;
#else
        struct pollfd pfd; pfd.fd = s; pfd.events = POLLIN; pfd.revents = 0;
        if (poll(&pfd, 1, 50) <= 0) continue;
#endif
        struct sockaddr_in from;
        socklen_t flen = sizeof(from);
        int n = (int)recvfrom(s, (char *)pkt, sizeof(pkt), 0, (struct sockaddr *)&from, &flen);
        if (n < _CADL_VOICE_HDR) continue;
        if (memcmp(pkt, "CDLV", 4) != 0) continue;

        int32_t room_id = 0;
        uint32_t sender_id = 0;
        memcpy(&room_id, pkt + 4, 4);
        memcpy(&sender_id, pkt + 8, 4);
        double now = clock_ms();

        // Register or refresh peer
        int found = -1, empty = -1;
        for (int i = 0; i < 64; i++) {
            if (peers[i].active) {
                if (now - peers[i].last_seen_ms > 10000.0) { peers[i].active = 0; continue; }
                if (peers[i].addr.sin_addr.s_addr == from.sin_addr.s_addr &&
                    peers[i].addr.sin_port == from.sin_port) {
                    found = i;
                }
            } else if (empty < 0) {
                empty = i;
            }
        }
        int slot = (found >= 0) ? found : empty;
        if (slot >= 0) {
            peers[slot].addr = from;
            peers[slot].room_id = room_id;
            peers[slot].sender_id = sender_id;
            peers[slot].last_seen_ms = now;
            peers[slot].active = 1;
        }

        // Relay audio frame to all OTHER peers in the same voice room!
        if (n >= _CADL_VOICE_PKT) {
            for (int i = 0; i < 64; i++) {
                if (peers[i].active && i != slot && peers[i].room_id == room_id) {
                    sendto(s, (const char *)pkt, n, 0, (struct sockaddr *)&peers[i].addr, sizeof(peers[i].addr));
                }
            }
        }
    }
    _cadl_close_raw_sock(s);
    return 0;
}

static inline bool voice_relay_start(int32_t port) {
    if (_cadl_vrelay_running) return true;
    _cadl_vrelay_port = port;
    _cadl_vrelay_running = 1;
#ifdef _WIN32
    HANDLE h = CreateThread(NULL, 0, _cadl_vrelay_thread, NULL, 0, NULL);
    if (!h) { _cadl_vrelay_running = 0; return false; }
    CloseHandle(h);
#else
    pthread_t th;
    if (pthread_create(&th, NULL, _cadl_vrelay_thread, NULL) != 0) { _cadl_vrelay_running = 0; return false; }
    pthread_detach(th);
#endif
    return true;
}

// --- Client-Side Live Voice Engine (Win32 waveIn + waveOut over UDP) ---
static volatile int _cadl_voice_on = 0;
static volatile int _cadl_voice_muted = 0;
static volatile float _cadl_voice_level = 0.0f;
static _cadl_raw_sock_t _cadl_voice_sock = _CADL_INVALID_SOCK;
static struct sockaddr_in _cadl_voice_srv;
static int32_t _cadl_voice_room = 1;
static uint32_t _cadl_voice_sid = 0;

#ifdef _WIN32
static HANDLE _cadl_vtx_thread = NULL;
static HANDLE _cadl_vrx_thread = NULL;

static DWORD WINAPI _cadl_voice_tx_fn(LPVOID arg) {
    (void)arg;
    WAVEFORMATEX wf;
    memset(&wf, 0, sizeof(wf));
    wf.wFormatTag = WAVE_FORMAT_PCM;
    wf.nChannels = 1;
    wf.nSamplesPerSec = _CADL_VOICE_RATE;
    wf.wBitsPerSample = 16;
    wf.nBlockAlign = 2;
    wf.nAvgBytesPerSec = _CADL_VOICE_RATE * 2;

    HANDLE ev = CreateEventA(NULL, FALSE, FALSE, NULL);
    HWAVEIN hwi = NULL;
    if (waveInOpen(&hwi, WAVE_MAPPER, &wf, (DWORD_PTR)ev, 0, CALLBACK_EVENT) != MMSYSERR_NOERROR) {
        CloseHandle(ev);
        return 0;
    }

    int16_t bufs[4][_CADL_VOICE_SAMPLES];
    WAVEHDR hdrs[4];
    for (int i = 0; i < 4; i++) {
        memset(&hdrs[i], 0, sizeof(WAVEHDR));
        hdrs[i].lpData = (LPSTR)bufs[i];
        hdrs[i].dwBufferLength = _CADL_VOICE_BYTES;
        waveInPrepareHeader(hwi, &hdrs[i], sizeof(WAVEHDR));
        waveInAddBuffer(hwi, &hdrs[i], sizeof(WAVEHDR));
    }
    waveInStart(hwi);

    uint8_t pkt[_CADL_VOICE_PKT];
    memcpy(pkt, "CDLV", 4);
    memcpy(pkt + 4, &_cadl_voice_room, 4);
    memcpy(pkt + 8, &_cadl_voice_sid, 4);

    // Send initial keepalive header so server registers our UDP peer immediately
    sendto(_cadl_voice_sock, (const char *)pkt, _CADL_VOICE_HDR, 0, (struct sockaddr *)&_cadl_voice_srv, sizeof(_cadl_voice_srv));

    while (_cadl_voice_on) {
        WaitForSingleObject(ev, 50);
        for (int i = 0; i < 4; i++) {
            if (hdrs[i].dwFlags & WHDR_DONE) {
                if (!_cadl_voice_muted && _cadl_voice_on) {
                    // Compute live RMS mic volume (0.0..1.0)
                    double sum = 0.0;
                    for (int k = 0; k < _CADL_VOICE_SAMPLES; k++) {
                        double v = (double)bufs[i][k] / 32768.0;
                        sum += v * v;
                    }
                    float rms = (float)sqrt(sum / (double)_CADL_VOICE_SAMPLES) * 3.5f;
                    if (rms > 1.0f) rms = 1.0f;
                    _cadl_voice_level = rms;

                    memcpy(pkt + _CADL_VOICE_HDR, bufs[i], _CADL_VOICE_BYTES);
                    sendto(_cadl_voice_sock, (const char *)pkt, _CADL_VOICE_PKT, 0,
                           (struct sockaddr *)&_cadl_voice_srv, sizeof(_cadl_voice_srv));
                } else {
                    _cadl_voice_level = 0.0f;
                    // Keepalive every few frames even when muted so we keep receiving audio
                    sendto(_cadl_voice_sock, (const char *)pkt, _CADL_VOICE_HDR, 0,
                           (struct sockaddr *)&_cadl_voice_srv, sizeof(_cadl_voice_srv));
                }
                if (_cadl_voice_on) waveInAddBuffer(hwi, &hdrs[i], sizeof(WAVEHDR));
            }
        }
    }

    _cadl_voice_level = 0.0f;
    waveInStop(hwi);
    waveInReset(hwi);
    for (int i = 0; i < 4; i++) waveInUnprepareHeader(hwi, &hdrs[i], sizeof(WAVEHDR));
    waveInClose(hwi);
    CloseHandle(ev);
    return 0;
}

static DWORD WINAPI _cadl_voice_rx_fn(LPVOID arg) {
    (void)arg;
    WAVEFORMATEX wf;
    memset(&wf, 0, sizeof(wf));
    wf.wFormatTag = WAVE_FORMAT_PCM;
    wf.nChannels = 1;
    wf.nSamplesPerSec = _CADL_VOICE_RATE;
    wf.wBitsPerSample = 16;
    wf.nBlockAlign = 2;
    wf.nAvgBytesPerSec = _CADL_VOICE_RATE * 2;

    HWAVEOUT hwo = NULL;
    if (waveOutOpen(&hwo, WAVE_MAPPER, &wf, 0, 0, CALLBACK_NULL) != MMSYSERR_NOERROR) {
        return 0;
    }

    int16_t bufs[8][_CADL_VOICE_SAMPLES];
    WAVEHDR hdrs[8];
    for (int i = 0; i < 8; i++) {
        memset(&hdrs[i], 0, sizeof(WAVEHDR));
        hdrs[i].lpData = (LPSTR)bufs[i];
        hdrs[i].dwBufferLength = _CADL_VOICE_BYTES;
        waveOutPrepareHeader(hwo, &hdrs[i], sizeof(WAVEHDR));
    }

    int cur = 0;
    uint8_t pkt[_CADL_VOICE_PKT + 64];
    while (_cadl_voice_on) {
        WSAPOLLFD pfd; pfd.fd = _cadl_voice_sock; pfd.events = POLLRDNORM; pfd.revents = 0;
        if (WSAPoll(&pfd, 1, 50) <= 0) continue;
        struct sockaddr_in from;
        socklen_t flen = sizeof(from);
        int n = (int)recvfrom(_cadl_voice_sock, (char *)pkt, sizeof(pkt), 0, (struct sockaddr *)&from, &flen);
        if (n < _CADL_VOICE_PKT || memcmp(pkt, "CDLV", 4) != 0) continue;
        // Wait briefly if ring slot is still playing
        if (!(hdrs[cur].dwFlags & WHDR_INQUEUE)) {
            memcpy(bufs[cur], pkt + _CADL_VOICE_HDR, _CADL_VOICE_BYTES);
            waveOutWrite(hwo, &hdrs[cur], sizeof(WAVEHDR));
            cur = (cur + 1) & 7;
        }
    }

    waveOutReset(hwo);
    for (int i = 0; i < 8; i++) waveOutUnprepareHeader(hwo, &hdrs[i], sizeof(WAVEHDR));
    waveOutClose(hwo);
    return 0;
}
#endif

static inline bool voice_start(const char *host, int32_t port, int32_t room_id) {
    if (_cadl_voice_on) return true;
    _cadl_net_init();
    _cadl_raw_sock_t s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s == _CADL_INVALID_SOCK) return false;
    memset(&_cadl_voice_srv, 0, sizeof(_cadl_voice_srv));
    _cadl_voice_srv.sin_family = AF_INET;
    _cadl_voice_srv.sin_port = htons((uint16_t)port);
    inet_pton(AF_INET, host ? host : "127.0.0.1", &_cadl_voice_srv.sin_addr);

    _cadl_voice_sock = s;
    _cadl_voice_room = room_id;
    _cadl_voice_sid = (uint32_t)(clock_ms() * 1000.0) ^ (uint32_t)rand();
    _cadl_voice_muted = 0;
    _cadl_voice_on = 1;
#ifdef _WIN32
    _cadl_vtx_thread = CreateThread(NULL, 0, _cadl_voice_tx_fn, NULL, 0, NULL);
    _cadl_vrx_thread = CreateThread(NULL, 0, _cadl_voice_rx_fn, NULL, 0, NULL);
#endif
    return true;
}

static inline void voice_stop(void) {
    if (!_cadl_voice_on) return;
    _cadl_voice_on = 0;
#ifdef _WIN32
    if (_cadl_vtx_thread) { WaitForSingleObject(_cadl_vtx_thread, 1000); CloseHandle(_cadl_vtx_thread); _cadl_vtx_thread = NULL; }
    if (_cadl_vrx_thread) { WaitForSingleObject(_cadl_vrx_thread, 1000); CloseHandle(_cadl_vrx_thread); _cadl_vrx_thread = NULL; }
#endif
    if (_cadl_voice_sock != _CADL_INVALID_SOCK) {
        _cadl_close_raw_sock(_cadl_voice_sock);
        _cadl_voice_sock = _CADL_INVALID_SOCK;
    }
    _cadl_voice_level = 0.0f;
}

static inline void voice_set_muted(bool muted) { _cadl_voice_muted = muted ? 1 : 0; }
static inline bool voice_is_active(void) { return _cadl_voice_on != 0; }
static inline float voice_mic_level(void) { return _cadl_voice_level; }

// =====================================================================

// 3D Collision & Raycast Helpers (AABB, Sphere, Plane)
static inline bool aabb_overlap3d(
    float ax, float ay, float az, float ahx, float ahy, float ahz,
    float bx, float by, float bz, float bhx, float bhy, float bhz
) {
    return (fabsf(ax - bx) <= (ahx + bhx)) &&
           (fabsf(ay - by) <= (ahy + bhy)) &&
           (fabsf(az - bz) <= (ahz + bhz));
}

static inline bool sphere_overlap3d(
    float ax, float ay, float az, float ar,
    float bx, float by, float bz, float br
) {
    float dx = ax - bx, dy = ay - by, dz = az - bz;
    float r = ar + br;
    return (dx * dx + dy * dy + dz * dz) <= (r * r);
}

static inline bool sphere_aabb3d(
    float sx, float sy, float sz, float r,
    float bx, float by, float bz, float hx, float hy, float hz
) {
    float cx = sx < (bx - hx) ? (bx - hx) : (sx > (bx + hx) ? (bx + hx) : sx);
    float cy = sy < (by - hy) ? (by - hy) : (sy > (by + hy) ? (by + hy) : sy);
    float cz = sz < (bz - hz) ? (bz - hz) : (sz > (bz + hz) ? (bz + hz) : sz);
    float dx = sx - cx, dy = sy - cy, dz = sz - cz;
    return (dx * dx + dy * dy + dz * dz) <= (r * r);
}

static inline float ray_aabb3d(
    float ox, float oy, float oz, float dx, float dy, float dz,
    float bx, float by, float bz, float hx, float hy, float hz
) {
    float tmin = 0.0f, tmax = 1e30f;
    float o[3] = { ox, oy, oz };
    float d[3] = { dx, dy, dz };
    float bmin[3] = { bx - hx, by - hy, bz - hz };
    float bmax[3] = { bx + hx, by + hy, bz + hz };
    for (int i = 0; i < 3; i++) {
        if (fabsf(d[i]) < 1e-8f) {
            if (o[i] < bmin[i] || o[i] > bmax[i]) return -1.0f;
        } else {
            float inv = 1.0f / d[i];
            float t1 = (bmin[i] - o[i]) * inv;
            float t2 = (bmax[i] - o[i]) * inv;
            if (t1 > t2) { float tmp = t1; t1 = t2; t2 = tmp; }
            if (t1 > tmin) tmin = t1;
            if (t2 < tmax) tmax = t2;
            if (tmin > tmax) return -1.0f;
        }
    }
    return (tmax >= 0.0f) ? tmin : -1.0f;
}

static inline float ray_sphere3d(
    float ox, float oy, float oz, float dx, float dy, float dz,
    float cx, float cy, float cz, float r
) {
    float a = dx * dx + dy * dy + dz * dz;
    if (a < 1e-8f) return -1.0f;
    float fx = ox - cx, fy = oy - cy, fz = oz - cz;
    float b = 2.0f * (fx * dx + fy * dy + fz * dz);
    float c = (fx * fx + fy * fy + fz * fz) - r * r;
    float disc = b * b - 4.0f * a * c;
    if (disc < 0.0f) return -1.0f;
    float sq = sqrtf(disc);
    float t0 = (-b - sq) / (2.0f * a);
    if (t0 >= 0.0f) return t0;
    float t1 = (-b + sq) / (2.0f * a);
    return (t1 >= 0.0f) ? t1 : -1.0f;
}

static inline float ray_plane_y(
    float ox, float oy, float oz, float dx, float dy, float dz, float plane_y
) {
    (void)ox; (void)oz; (void)dx; (void)dz;
    if (fabsf(dy) < 1e-8f) return -1.0f;
    float t = (plane_y - oy) / dy;
    return (t >= 0.0f) ? t : -1.0f;
}

// Dynamic Point Lights (8 slots for PBR shader)
#define _CADL_MAX_POINT_LIGHTS 8
static float _cadl_pl_pos[_CADL_MAX_POINT_LIGHTS * 4];
static float _cadl_pl_col[_CADL_MAX_POINT_LIGHTS * 4];
static int32_t _cadl_pl_active[_CADL_MAX_POINT_LIGHTS];

static inline void gl_point_lights_clear(void) {
    for (int32_t i = 0; i < _CADL_MAX_POINT_LIGHTS; i++) {
        _cadl_pl_active[i] = 0;
        _cadl_pl_pos[i * 4 + 3] = 0.0f;
        _cadl_pl_col[i * 4 + 3] = 0.0f;
    }
}

static inline void gl_point_light(int32_t idx, float x, float y, float z, int32_t rgb, float intensity, float radius) {
    if (idx < 0 || idx >= _CADL_MAX_POINT_LIGHTS) return;
    if (intensity <= 0.0f || radius <= 0.0f) {
        _cadl_pl_active[idx] = 0;
        _cadl_pl_pos[idx * 4 + 3] = 0.0f;
        _cadl_pl_col[idx * 4 + 3] = 0.0f;
        return;
    }
    _cadl_pl_active[idx] = 1;
    _cadl_pl_pos[idx * 4 + 0] = x;
    _cadl_pl_pos[idx * 4 + 1] = y;
    _cadl_pl_pos[idx * 4 + 2] = z;
    _cadl_pl_pos[idx * 4 + 3] = radius;
    _cadl_pl_col[idx * 4 + 0] = (float)((rgb >> 16) & 0xFF) / 255.0f;
    _cadl_pl_col[idx * 4 + 1] = (float)((rgb >> 8) & 0xFF) / 255.0f;
    _cadl_pl_col[idx * 4 + 2] = (float)(rgb & 0xFF) / 255.0f;
    _cadl_pl_col[idx * 4 + 3] = intensity;
}

// 3D Particle System (1024-slot ring buffer, zero heap allocation)
#define _CADL_MAX_PARTICLES 1024
typedef struct {
    float x, y, z;
    float vx, vy, vz;
    float size;
    float life;
    float max_life;
    float r, g, b;
} _CadlParticle;

static _CadlParticle _cadl_particles[_CADL_MAX_PARTICLES];
static int32_t _cadl_particle_cursor = 0;
static uint32_t _cadl_prng_state = 0x9E3779B9u;

static inline float _cadl_prng_f32(void) {
    uint32_t x = _cadl_prng_state;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    _cadl_prng_state = x ? x : 0xA5A5A5A5u;
    return (float)(x & 0x00FFFFFFu) / 16777216.0f;
}

static inline void gl_particles_clear(void) {
    for (int32_t i = 0; i < _CADL_MAX_PARTICLES; i++) _cadl_particles[i].life = 0.0f;
    _cadl_particle_cursor = 0;
}

static inline void gl_particles_emit(
    float x, float y, float z, float vx, float vy, float vz,
    float size, float life, int32_t rgb
) {
    if (life <= 0.0f || size <= 0.0f) return;
    _CadlParticle *p = &_cadl_particles[_cadl_particle_cursor];
    _cadl_particle_cursor = (_cadl_particle_cursor + 1) % _CADL_MAX_PARTICLES;
    p->x = x; p->y = y; p->z = z;
    p->vx = vx; p->vy = vy; p->vz = vz;
    p->size = size;
    p->life = life;
    p->max_life = life;
    p->r = (float)((rgb >> 16) & 0xFF) / 255.0f;
    p->g = (float)((rgb >> 8) & 0xFF) / 255.0f;
    p->b = (float)(rgb & 0xFF) / 255.0f;
}

static inline void gl_particles_burst(
    float x, float y, float z, int32_t count, float speed, float size, float life, int32_t rgb
) {
    if (count < 1) return;
    if (count > 256) count = 256;
    for (int32_t i = 0; i < count; i++) {
        float theta = _cadl_prng_f32() * 6.2831853f;
        float up = _cadl_prng_f32() * 1.4f - 0.25f;
        float spd = speed * (0.45f + _cadl_prng_f32() * 0.85f);
        float horiz = sqrtf(fmaxf(0.05f, 1.0f - up * up * 0.4f));
        float vx = cosf(theta) * horiz * spd;
        float vy = up * spd + speed * 0.35f;
        float vz = sinf(theta) * horiz * spd;
        float plife = life * (0.65f + _cadl_prng_f32() * 0.65f);
        float psize = size * (0.75f + _cadl_prng_f32() * 0.55f);
        gl_particles_emit(x, y, z, vx, vy, vz, psize, plife, rgb);
    }
}

static inline void gl_particles_update(float dt, float gravity) {
    if (dt <= 0.0f) return;
    float drag = 1.0f - fminf(dt * 1.4f, 0.25f);
    for (int32_t i = 0; i < _CADL_MAX_PARTICLES; i++) {
        _CadlParticle *p = &_cadl_particles[i];
        if (p->life <= 0.0f) continue;
        p->life -= dt;
        if (p->life <= 0.0f) { p->life = 0.0f; continue; }
        p->vy -= gravity * dt;
        p->vx *= drag;
        p->vz *= drag;
        p->x += p->vx * dt;
        p->y += p->vy * dt;
        p->z += p->vz * dt;
        if (p->y < 0.05f) {
            p->y = 0.05f;
            if (p->vy < 0.0f) p->vy = -p->vy * 0.35f;
        }
    }
}

static inline int32_t gl_particles_count(void) {
    int32_t n = 0;
    for (int32_t i = 0; i < _CADL_MAX_PARTICLES; i++) {
        if (_cadl_particles[i].life > 0.0f) n++;
    }
    return n;
}

// OpenGL 3D renderer, textures, OBJ meshes & GLSL
// =====================================================================
static int32_t _cadl_gl_w = 1280;
static int32_t _cadl_gl_h = 720;
static const char *_cadl_gl_title = "CADL 3D";
static bool _cadl_gl_open = false;
static bool _cadl_gl_mouse_locked = false;
static float _cadl_gl_mdx = 0.0f;
static float _cadl_gl_mdy = 0.0f;

// Shared Pure C99 Wavefront .obj Parser (v, vn, vt, triangles/quads/n-gons + auto flat normals)
// Produces tightly packed interleaved [px, py, pz, nx, ny, nz, u, v] (8 floats per vertex).
static bool _cadl_obj_parse_file(const char *path, float **out_verts, int32_t *out_vert_count) {
    *out_verts = NULL;
    *out_vert_count = 0;
    if (!path) return false;
    FILE *f = fopen(path, "rb");
    if (!f) {
        fprintf(stderr, "CADL GL Error: Cannot open OBJ file '%s'\n", path);
        return false;
    }
    float *pos = NULL;  int32_t pos_n = 0, pos_cap = 0;
    float *norm = NULL; int32_t norm_n = 0, norm_cap = 0;
    float *uv = NULL;   int32_t uv_n = 0, uv_cap = 0;
    float *out = NULL;  int32_t out_n = 0, out_cap = 0;

    char line[1024];
    while (fgets(line, (int)sizeof(line), f)) {
        char *p = line;
        while (*p == ' ' || *p == '\t') p++;
        if (p[0] == 'v' && (p[1] == ' ' || p[1] == '\t')) {
            float x = 0, y = 0, z = 0;
            if (sscanf(p + 2, "%f %f %f", &x, &y, &z) == 3) {
                if (pos_n >= pos_cap) {
                    pos_cap = pos_cap ? pos_cap * 2 : 256;
                    pos = (float *)realloc(pos, (size_t)pos_cap * 3 * sizeof(float));
                }
                pos[pos_n * 3 + 0] = x; pos[pos_n * 3 + 1] = y; pos[pos_n * 3 + 2] = z;
                pos_n++;
            }
        } else if (p[0] == 'v' && p[1] == 'n' && (p[2] == ' ' || p[2] == '\t')) {
            float nx = 0, ny = 1, nz = 0;
            if (sscanf(p + 3, "%f %f %f", &nx, &ny, &nz) == 3) {
                if (norm_n >= norm_cap) {
                    norm_cap = norm_cap ? norm_cap * 2 : 256;
                    norm = (float *)realloc(norm, (size_t)norm_cap * 3 * sizeof(float));
                }
                norm[norm_n * 3 + 0] = nx; norm[norm_n * 3 + 1] = ny; norm[norm_n * 3 + 2] = nz;
                norm_n++;
            }
        } else if (p[0] == 'v' && p[1] == 't' && (p[2] == ' ' || p[2] == '\t')) {
            float u = 0, v = 0;
            if (sscanf(p + 3, "%f %f", &u, &v) >= 2) {
                if (uv_n >= uv_cap) {
                    uv_cap = uv_cap ? uv_cap * 2 : 256;
                    uv = (float *)realloc(uv, (size_t)uv_cap * 2 * sizeof(float));
                }
                uv[uv_n * 2 + 0] = u; uv[uv_n * 2 + 1] = v;
                uv_n++;
            }
        } else if (p[0] == 'f' && (p[1] == ' ' || p[1] == '\t')) {
            int32_t fvi[32], fti[32], fni[32];
            int32_t fn = 0;
            char *q = p + 2;
            while (*q && fn < 32) {
                while (*q == ' ' || *q == '\t') q++;
                if (*q == '\0' || *q == '\r' || *q == '\n' || *q == '#') break;
                char tok[96];
                int ti = 0;
                while (*q && *q != ' ' && *q != '\t' && *q != '\r' && *q != '\n' && ti < 95) {
                    tok[ti++] = *q++;
                }
                tok[ti] = '\0';
                int32_t vi = 0, uvi = 0, ni = 0;
                char *s1 = strchr(tok, '/');
                if (!s1) {
                    vi = atoi(tok);
                } else {
                    *s1 = '\0';
                    vi = atoi(tok);
                    char *s2 = strchr(s1 + 1, '/');
                    if (!s2) {
                        if (*(s1 + 1)) uvi = atoi(s1 + 1);
                    } else {
                        *s2 = '\0';
                        if (*(s1 + 1)) uvi = atoi(s1 + 1);
                        if (*(s2 + 1)) ni = atoi(s2 + 1);
                    }
                }
                vi  = (vi  < 0) ? (pos_n  + vi)  : (vi  - 1);
                uvi = (uvi < 0) ? (uv_n   + uvi) : (uvi - 1);
                ni  = (ni  < 0) ? (norm_n + ni)  : (ni  - 1);
                if (vi >= 0 && vi < pos_n) {
                    fvi[fn] = vi; fti[fn] = uvi; fni[fn] = ni;
                    fn++;
                }
            }
            for (int32_t k = 1; k + 1 < fn; k++) {
                int32_t idx[3] = { 0, k, k + 1 };
                float p0[3], p1[3], p2[3];
                memcpy(p0, &pos[fvi[idx[0]] * 3], 3 * sizeof(float));
                memcpy(p1, &pos[fvi[idx[1]] * 3], 3 * sizeof(float));
                memcpy(p2, &pos[fvi[idx[2]] * 3], 3 * sizeof(float));
                float e1x = p1[0] - p0[0], e1y = p1[1] - p0[1], e1z = p1[2] - p0[2];
                float e2x = p2[0] - p0[0], e2y = p2[1] - p0[1], e2z = p2[2] - p0[2];
                float fnx = e1y * e2z - e1z * e2y;
                float fny = e1z * e2x - e1x * e2z;
                float fnz = e1x * e2y - e1y * e2x;
                float fl = sqrtf(fnx * fnx + fny * fny + fnz * fnz);
                if (fl > 1e-6f) { fnx /= fl; fny /= fl; fnz /= fl; }
                else { fnx = 0.0f; fny = 1.0f; fnz = 0.0f; }

                if (out_n + 3 > out_cap) {
                    out_cap = out_cap ? out_cap * 2 : 512;
                    while (out_cap < out_n + 3) out_cap *= 2;
                    out = (float *)realloc(out, (size_t)out_cap * 8 * sizeof(float));
                }
                for (int32_t c = 0; c < 3; c++) {
                    int32_t j = idx[c];
                    float *dst = &out[(out_n + c) * 8];
                    dst[0] = pos[fvi[j] * 3 + 0];
                    dst[1] = pos[fvi[j] * 3 + 1];
                    dst[2] = pos[fvi[j] * 3 + 2];
                    if (fni[j] >= 0 && fni[j] < norm_n) {
                        dst[3] = norm[fni[j] * 3 + 0];
                        dst[4] = norm[fni[j] * 3 + 1];
                        dst[5] = norm[fni[j] * 3 + 2];
                    } else {
                        dst[3] = fnx; dst[4] = fny; dst[5] = fnz;
                    }
                    if (fti[j] >= 0 && fti[j] < uv_n) {
                        dst[6] = uv[fti[j] * 2 + 0];
                        dst[7] = uv[fti[j] * 2 + 1];
                    } else {
                        dst[6] = (c == 1) ? 1.0f : 0.0f;
                        dst[7] = (c == 2) ? 1.0f : 0.0f;
                    }
                }
                out_n += 3;
            }
        }
    }
    fclose(f);
    free(pos);
    free(norm);
    free(uv);
    *out_verts = out;
    *out_vert_count = out_n;
    return out_n > 0;
}

#ifdef _WIN32
// OpenGL 1.5 / 2.0 constants (zero GLEW/GLAD/glext.h dependencies)
#ifndef GL_ARRAY_BUFFER
#define GL_ARRAY_BUFFER 0x8892
#endif
#ifndef GL_STATIC_DRAW
#define GL_STATIC_DRAW 0x88E4
#endif
#ifndef GL_FRAGMENT_SHADER
#define GL_FRAGMENT_SHADER 0x8B30
#endif
#ifndef GL_VERTEX_SHADER
#define GL_VERTEX_SHADER 0x8B31
#endif
#ifndef GL_COMPILE_STATUS
#define GL_COMPILE_STATUS 0x8B81
#endif
#ifndef GL_LINK_STATUS
#define GL_LINK_STATUS 0x8B82
#endif
#ifndef GL_CLAMP_TO_EDGE
#define GL_CLAMP_TO_EDGE 0x812F
#endif

typedef void   (APIENTRY *_cadl_pfn_glGenBuffers)(GLsizei, GLuint *);
typedef void   (APIENTRY *_cadl_pfn_glBindBuffer)(GLenum, GLuint);
typedef void   (APIENTRY *_cadl_pfn_glBufferData)(GLenum, ptrdiff_t, const void *, GLenum);
typedef void   (APIENTRY *_cadl_pfn_glDeleteBuffers)(GLsizei, const GLuint *);
typedef GLuint (APIENTRY *_cadl_pfn_glCreateShader)(GLenum);
typedef void   (APIENTRY *_cadl_pfn_glShaderSource)(GLuint, GLsizei, const char * const *, const GLint *);
typedef void   (APIENTRY *_cadl_pfn_glCompileShader)(GLuint);
typedef void   (APIENTRY *_cadl_pfn_glGetShaderiv)(GLuint, GLenum, GLint *);
typedef void   (APIENTRY *_cadl_pfn_glGetShaderInfoLog)(GLuint, GLsizei, GLsizei *, char *);
typedef void   (APIENTRY *_cadl_pfn_glDeleteShader)(GLuint);
typedef GLuint (APIENTRY *_cadl_pfn_glCreateProgram)(void);
typedef void   (APIENTRY *_cadl_pfn_glAttachShader)(GLuint, GLuint);
typedef void   (APIENTRY *_cadl_pfn_glLinkProgram)(GLuint);
typedef void   (APIENTRY *_cadl_pfn_glGetProgramiv)(GLuint, GLenum, GLint *);
typedef void   (APIENTRY *_cadl_pfn_glGetProgramInfoLog)(GLuint, GLsizei, GLsizei *, char *);
typedef void   (APIENTRY *_cadl_pfn_glUseProgram)(GLuint);
typedef GLint  (APIENTRY *_cadl_pfn_glGetUniformLocation)(GLuint, const char *);
typedef void   (APIENTRY *_cadl_pfn_glUniform1f)(GLint, GLfloat);
typedef void   (APIENTRY *_cadl_pfn_glUniform3f)(GLint, GLfloat, GLfloat, GLfloat);
typedef void   (APIENTRY *_cadl_pfn_glUniform1i)(GLint, GLint);

static _cadl_pfn_glGenBuffers         _cadl_glGenBuffers = NULL;
static _cadl_pfn_glBindBuffer         _cadl_glBindBuffer = NULL;
static _cadl_pfn_glBufferData         _cadl_glBufferData = NULL;
static _cadl_pfn_glDeleteBuffers      _cadl_glDeleteBuffers = NULL;
static _cadl_pfn_glCreateShader       _cadl_glCreateShader = NULL;
static _cadl_pfn_glShaderSource       _cadl_glShaderSource = NULL;
static _cadl_pfn_glCompileShader      _cadl_glCompileShader = NULL;
static _cadl_pfn_glGetShaderiv        _cadl_glGetShaderiv = NULL;
static _cadl_pfn_glGetShaderInfoLog   _cadl_glGetShaderInfoLog = NULL;
static _cadl_pfn_glDeleteShader       _cadl_glDeleteShader = NULL;
static _cadl_pfn_glCreateProgram      _cadl_glCreateProgram = NULL;
static _cadl_pfn_glAttachShader       _cadl_glAttachShader = NULL;
static _cadl_pfn_glLinkProgram        _cadl_glLinkProgram = NULL;
static _cadl_pfn_glGetProgramiv       _cadl_glGetProgramiv = NULL;
static _cadl_pfn_glGetProgramInfoLog  _cadl_glGetProgramInfoLog = NULL;
static _cadl_pfn_glUseProgram         _cadl_glUseProgram = NULL;
static _cadl_pfn_glGetUniformLocation _cadl_glGetUniformLocation = NULL;
static _cadl_pfn_glUniform1f          _cadl_glUniform1f = NULL;
static _cadl_pfn_glUniform3f          _cadl_glUniform3f = NULL;
static _cadl_pfn_glUniform1i          _cadl_glUniform1i = NULL;

static void _cadl_gl_load_procs(void) {
    _cadl_glGenBuffers         = (_cadl_pfn_glGenBuffers)(void *)wglGetProcAddress("glGenBuffers");
    _cadl_glBindBuffer         = (_cadl_pfn_glBindBuffer)(void *)wglGetProcAddress("glBindBuffer");
    _cadl_glBufferData         = (_cadl_pfn_glBufferData)(void *)wglGetProcAddress("glBufferData");
    _cadl_glDeleteBuffers      = (_cadl_pfn_glDeleteBuffers)(void *)wglGetProcAddress("glDeleteBuffers");
    _cadl_glCreateShader       = (_cadl_pfn_glCreateShader)(void *)wglGetProcAddress("glCreateShader");
    _cadl_glShaderSource       = (_cadl_pfn_glShaderSource)(void *)wglGetProcAddress("glShaderSource");
    _cadl_glCompileShader      = (_cadl_pfn_glCompileShader)(void *)wglGetProcAddress("glCompileShader");
    _cadl_glGetShaderiv        = (_cadl_pfn_glGetShaderiv)(void *)wglGetProcAddress("glGetShaderiv");
    _cadl_glGetShaderInfoLog   = (_cadl_pfn_glGetShaderInfoLog)(void *)wglGetProcAddress("glGetShaderInfoLog");
    _cadl_glDeleteShader       = (_cadl_pfn_glDeleteShader)(void *)wglGetProcAddress("glDeleteShader");
    _cadl_glCreateProgram      = (_cadl_pfn_glCreateProgram)(void *)wglGetProcAddress("glCreateProgram");
    _cadl_glAttachShader       = (_cadl_pfn_glAttachShader)(void *)wglGetProcAddress("glAttachShader");
    _cadl_glLinkProgram        = (_cadl_pfn_glLinkProgram)(void *)wglGetProcAddress("glLinkProgram");
    _cadl_glGetProgramiv       = (_cadl_pfn_glGetProgramiv)(void *)wglGetProcAddress("glGetProgramiv");
    _cadl_glGetProgramInfoLog  = (_cadl_pfn_glGetProgramInfoLog)(void *)wglGetProcAddress("glGetProgramInfoLog");
    _cadl_glUseProgram         = (_cadl_pfn_glUseProgram)(void *)wglGetProcAddress("glUseProgram");
    _cadl_glGetUniformLocation = (_cadl_pfn_glGetUniformLocation)(void *)wglGetProcAddress("glGetUniformLocation");
    _cadl_glUniform1f          = (_cadl_pfn_glUniform1f)(void *)wglGetProcAddress("glUniform1f");
    _cadl_glUniform3f          = (_cadl_pfn_glUniform3f)(void *)wglGetProcAddress("glUniform3f");
    _cadl_glUniform1i          = (_cadl_pfn_glUniform1i)(void *)wglGetProcAddress("glUniform1i");
}

static HWND _cadl_gl_hwnd = NULL;
static HDC _cadl_gl_hdc = NULL;
static HGLRC _cadl_gl_hrc = NULL;
static double _cadl_gl_fps_t0 = 0.0;
static int32_t _cadl_gl_fps_frames = 0;
static float _cadl_gl_last_fps = 60.0f;
static GLuint _cadl_gl_font_tex = 0;

typedef struct {
    GLuint vbo;
    float *cpu_verts;
    int32_t vert_count;
} _CadlGlMesh;
static _CadlGlMesh _cadl_gl_meshes[256];
static int32_t _cadl_gl_mesh_count = 0;

static void _cadl_gl_center_cursor(void) {
    if (!_cadl_gl_hwnd) return;
    POINT pt;
    pt.x = _cadl_gl_w / 2;
    pt.y = _cadl_gl_h / 2;
    ClientToScreen(_cadl_gl_hwnd, &pt);
    SetCursorPos(pt.x, pt.y);
}

static void gl_mouse_lock(bool locked) {
    if (locked == _cadl_gl_mouse_locked) return;
    _cadl_gl_mouse_locked = locked;
    _cadl_gl_mdx = 0.0f;
    _cadl_gl_mdy = 0.0f;
    if (locked) {
        ShowCursor(FALSE);
        _cadl_gl_center_cursor();
    } else {
        ShowCursor(TRUE);
    }
}

static bool gl_mouse_locked(void) { return _cadl_gl_mouse_locked; }
static float gl_mouse_dx(void) { return _cadl_gl_mdx; }
static float gl_mouse_dy(void) { return _cadl_gl_mdy; }

static LRESULT CALLBACK _cadl_gl_wndproc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_CLOSE:
        case WM_DESTROY:
            gl_mouse_lock(false);
            _cadl_gl_open = false;
            PostQuitMessage(0);
            return 0;
        case WM_KEYDOWN:
            if (wp < 256) _cadl_keys[wp] = true;
            if (wp == VK_TAB) { gl_mouse_lock(!_cadl_gl_mouse_locked); }
            if (wp == VK_ESCAPE) { gl_mouse_lock(false); _cadl_gl_open = false; PostQuitMessage(0); }
            return 0;
        case WM_KEYUP:
            if (wp < 256) _cadl_keys[wp] = false;
            return 0;
        case WM_KILLFOCUS:
            gl_mouse_lock(false);
            memset(_cadl_keys, 0, sizeof(_cadl_keys));
            _cadl_mleft = false; _cadl_mright = false;
            return 0;
        case WM_MOUSEMOVE: {
            int32_t mx = (int32_t)(int16_t)(lp & 0xFFFF);
            int32_t my = (int32_t)(int16_t)((lp >> 16) & 0xFFFF);
            _cadl_mx = (float)mx;
            _cadl_my = (float)my;
            if (_cadl_gl_mouse_locked) {
                int32_t cx = _cadl_gl_w / 2;
                int32_t cy = _cadl_gl_h / 2;
                if (mx != cx || my != cy) {
                    _cadl_gl_mdx += (float)(mx - cx);
                    _cadl_gl_mdy += (float)(my - cy);
                    _cadl_gl_center_cursor();
                }
            }
            return 0;
        }
        case WM_LBUTTONDOWN: _cadl_mleft = true; _cadl_mclicked = true; return 0;
        case WM_LBUTTONUP:   _cadl_mleft = false; return 0;
        case WM_RBUTTONDOWN: _cadl_mright = true; return 0;
        case WM_RBUTTONUP:   _cadl_mright = false; return 0;
    }
    return DefWindowProcA(hwnd, msg, wp, lp);
}

static void gl_open(const char *title, int32_t w, int32_t h) {
    memset(_cadl_keys, 0, sizeof(_cadl_keys));
    _cadl_gl_title = title ? title : "CADL 3D";
    _cadl_gl_w = w; _cadl_gl_h = h;
    _cadl_gl_mouse_locked = false;
    _cadl_gl_mdx = 0.0f; _cadl_gl_mdy = 0.0f;
    HINSTANCE hinst = GetModuleHandleA(NULL);
    WNDCLASSA wc;
    memset(&wc, 0, sizeof(wc));
    wc.style = CS_OWNDC;
    wc.lpfnWndProc = _cadl_gl_wndproc;
    wc.hInstance = hinst;
    wc.lpszClassName = "CADLOpenGLClass";
    wc.hCursor = LoadCursorA(NULL, IDC_ARROW);
    RegisterClassA(&wc);

    RECT rc = { 0, 0, w, h };
    DWORD style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX;
    AdjustWindowRect(&rc, style, FALSE);
    _cadl_gl_hwnd = CreateWindowExA(0, "CADLOpenGLClass", _cadl_gl_title, style,
        CW_USEDEFAULT, CW_USEDEFAULT, rc.right - rc.left, rc.bottom - rc.top, NULL, NULL, hinst, NULL);
    if (!_cadl_gl_hwnd) { fprintf(stderr, "CADL GL Error: CreateWindowExA failed\n"); exit(1); }

    _cadl_gl_hdc = GetDC(_cadl_gl_hwnd);
    PIXELFORMATDESCRIPTOR pfd;
    memset(&pfd, 0, sizeof(pfd));
    pfd.nSize = sizeof(pfd);
    pfd.nVersion = 1;
    pfd.dwFlags = PFD_DRAW_TO_WINDOW | PFD_SUPPORT_OPENGL | PFD_DOUBLEBUFFER;
    pfd.iPixelType = PFD_TYPE_RGBA;
    pfd.cColorBits = 32;
    pfd.cDepthBits = 24;
    pfd.iLayerType = PFD_MAIN_PLANE;
    int pf = ChoosePixelFormat(_cadl_gl_hdc, &pfd);
    SetPixelFormat(_cadl_gl_hdc, pf, &pfd);

    _cadl_gl_hrc = wglCreateContext(_cadl_gl_hdc);
    wglMakeCurrent(_cadl_gl_hdc, _cadl_gl_hrc);
    _cadl_gl_load_procs();
    ShowWindow(_cadl_gl_hwnd, SW_SHOW);

    glViewport(0, 0, w, h);
    glEnable(GL_DEPTH_TEST);
    glDepthFunc(GL_LEQUAL);
    glEnable(GL_CULL_FACE);
    glCullFace(GL_BACK);
    glShadeModel(GL_SMOOTH);
    glEnable(GL_NORMALIZE);
    glEnable(GL_COLOR_MATERIAL);
    glColorMaterial(GL_FRONT_AND_BACK, GL_AMBIENT_AND_DIFFUSE);
    glEnable(GL_LIGHTING);
    glEnable(GL_LIGHT0);
    float amb[4] = { 0.22f, 0.24f, 0.30f, 1.0f };
    float dif[4] = { 0.95f, 0.95f, 1.00f, 1.0f };
    float pos[4] = { 0.5f, 1.0f, 0.6f, 0.0f };
    glLightfv(GL_LIGHT0, GL_AMBIENT, amb);
    glLightfv(GL_LIGHT0, GL_DIFFUSE, dif);
    glLightfv(GL_LIGHT0, GL_POSITION, pos);

    _cadl_gl_open = true;
    _cadl_gl_fps_t0 = clock_ms();
    _cadl_gl_fps_frames = 0;
}

static bool gl_running(void) {
    _cadl_mclicked = false;
    _cadl_gl_mdx = 0.0f;
    _cadl_gl_mdy = 0.0f;
    MSG msg;
    while (PeekMessageA(&msg, NULL, 0, 0, PM_REMOVE)) {
        if (msg.message == WM_QUIT) _cadl_gl_open = false;
        TranslateMessage(&msg);
        DispatchMessageA(&msg);
    }
    return _cadl_gl_open;
}

static void _cadl_pp_begin_pass(void);
static void _cadl_pp_end_pass(void);

static inline void gl_begin(float r, float g, float b) {
    _cadl_pp_begin_pass();
    glClearColor(r, g, b, 1.0f);
    glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT);
}

static inline void gl_end(void) {
    _cadl_pp_end_pass();
    if (_cadl_gl_hdc) SwapBuffers(_cadl_gl_hdc);
    _cadl_gl_fps_frames++;
    double now = clock_ms();
    if (now - _cadl_gl_fps_t0 >= 250.0) {
        double fps = (double)_cadl_gl_fps_frames * 1000.0 / (now - _cadl_gl_fps_t0);
        _cadl_gl_last_fps = (float)fps;
        char buf[256];
        snprintf(buf, sizeof(buf), "%s  |  %.0f FPS (Hardware OpenGL | %s)",
            _cadl_gl_title, fps, _cadl_gl_mouse_locked ? "TAB: Unlock Cursor" : "TAB: Lock Cursor");
        SetWindowTextA(_cadl_gl_hwnd, buf);
        _cadl_gl_fps_t0 = now;
        _cadl_gl_fps_frames = 0;
    }
}

static inline void _cadl_gl_color_rgb(int32_t rgb) {
    float r = (float)((rgb >> 16) & 0xFF) / 255.0f;
    float g = (float)((rgb >> 8) & 0xFF) / 255.0f;
    float b = (float)(rgb & 0xFF) / 255.0f;
    glColor3f(r, g, b);
}

static GLfloat _cadl_cam_inv_view[16] = {
    1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1
};
static int32_t _cadl_active_pbr_prog = 0;

static float _cadl_cam_eye[3] = {0.0f, 0.0f, 0.0f};
static float _cadl_cam_fwd[3] = {0.0f, 0.0f, -1.0f};
static float _cadl_cam_right[3] = {1.0f, 0.0f, 0.0f};
static float _cadl_cam_up[3] = {0.0f, 1.0f, 0.0f};
static float _cadl_cam_tan_half_fov = 0.57735f;
static float _cadl_cam_aspect = 1.77778f;
static int32_t _cadl_fog_enabled = 0;
static float _cadl_fog_r = 0.55f, _cadl_fog_g = 0.65f, _cadl_fog_b = 0.80f;
static float _cadl_fog_start = 25.0f, _cadl_fog_end = 140.0f;

static inline void gl_camera(float fov_deg, float ex, float ey, float ez, float tx, float ty, float tz) {
    if (fov_deg < 1.0f || fov_deg > 175.0f) fov_deg = 70.0f;
    float aspect = (float)_cadl_gl_w / (float)(_cadl_gl_h > 0 ? _cadl_gl_h : 1);
    float znear = 0.1f, zfar = 500.0f;
    float f = 1.0f / tanf(fov_deg * 0.5f * 3.14159265f / 180.0f);
    float proj[16] = {
        f / aspect, 0, 0, 0,
        0, f, 0, 0,
        0, 0, (zfar + znear) / (znear - zfar), -1.0f,
        0, 0, (2.0f * zfar * znear) / (znear - zfar), 0
    };
    glMatrixMode(GL_PROJECTION);
    glLoadMatrixf(proj);

    float fx = tx - ex, fy = ty - ey, fz = tz - ez;
    float fl = sqrtf(fx*fx + fy*fy + fz*fz);
    if (fl < 1e-6f) fl = 1.0f;
    fx /= fl; fy /= fl; fz /= fl;
    float sx = -fz, sy = 0.0f, sz = fx;
    float sl = sqrtf(sx*sx + sz*sz);
    if (sl < 1e-6f) { sx = 1.0f; sz = 0.0f; sl = 1.0f; }
    sx /= sl; sz /= sl;
    float ux = sy*fz - sz*fy;
    float uy = sz*fx - sx*fz;
    float uz = sx*fy - sy*fx;

    float view[16] = {
        sx, ux, -fx, 0,
        sy, uy, -fy, 0,
        sz, uz, -fz, 0,
        -(sx*ex + sy*ey + sz*ez),
        -(ux*ex + uy*ey + uz*ez),
        (fx*ex + fy*ey + fz*ez),
        1.0f
    };
    _cadl_cam_inv_view[0]  = sx;  _cadl_cam_inv_view[1]  = sy;  _cadl_cam_inv_view[2]  = sz;  _cadl_cam_inv_view[3]  = 0.0f;
    _cadl_cam_inv_view[4]  = ux;  _cadl_cam_inv_view[5]  = uy;  _cadl_cam_inv_view[6]  = uz;  _cadl_cam_inv_view[7]  = 0.0f;
    _cadl_cam_inv_view[8]  = -fx; _cadl_cam_inv_view[9]  = -fy; _cadl_cam_inv_view[10] = -fz; _cadl_cam_inv_view[11] = 0.0f;
    _cadl_cam_inv_view[12] = ex;  _cadl_cam_inv_view[13] = ey;  _cadl_cam_inv_view[14] = ez;  _cadl_cam_inv_view[15] = 1.0f;
    _cadl_cam_eye[0] = ex; _cadl_cam_eye[1] = ey; _cadl_cam_eye[2] = ez;
    _cadl_cam_fwd[0] = fx; _cadl_cam_fwd[1] = fy; _cadl_cam_fwd[2] = fz;
    _cadl_cam_right[0] = sx; _cadl_cam_right[1] = sy; _cadl_cam_right[2] = sz;
    _cadl_cam_up[0] = ux; _cadl_cam_up[1] = uy; _cadl_cam_up[2] = uz;
    _cadl_cam_tan_half_fov = tanf(fov_deg * 0.5f * 3.14159265f / 180.0f);
    _cadl_cam_aspect = aspect;
    glMatrixMode(GL_MODELVIEW);
    glLoadMatrixf(view);
}

static inline void gl_light(float dx, float dy, float dz) {
    float pos[4] = { dx, dy, dz, 0.0f };
    glLightfv(GL_LIGHT0, GL_POSITION, pos);
}

static inline void gl_cube(float x, float y, float z, float sx, float sy, float sz, float rx, float ry, float rz, int32_t rgb) {
    glPushMatrix();
    glTranslatef(x, y, z);
    if (ry != 0.0f) glRotatef(ry, 0.0f, 1.0f, 0.0f);
    if (rx != 0.0f) glRotatef(rx, 1.0f, 0.0f, 0.0f);
    if (rz != 0.0f) glRotatef(rz, 0.0f, 0.0f, 1.0f);
    glScalef(sx * 0.5f, sy * 0.5f, sz * 0.5f);
    _cadl_gl_color_rgb(rgb);
    glBegin(GL_QUADS);
      glNormal3f(0, 0, 1);  glVertex3f(-1,-1, 1); glVertex3f( 1,-1, 1); glVertex3f( 1, 1, 1); glVertex3f(-1, 1, 1);
      glNormal3f(0, 0,-1);  glVertex3f( 1,-1,-1); glVertex3f(-1,-1,-1); glVertex3f(-1, 1,-1); glVertex3f( 1, 1,-1);
      glNormal3f(0, 1, 0);  glVertex3f(-1, 1, 1); glVertex3f( 1, 1, 1); glVertex3f( 1, 1,-1); glVertex3f(-1, 1,-1);
      glNormal3f(0,-1, 0);  glVertex3f(-1,-1,-1); glVertex3f( 1,-1,-1); glVertex3f( 1,-1, 1); glVertex3f(-1,-1, 1);
      glNormal3f(1, 0, 0);  glVertex3f( 1,-1, 1); glVertex3f( 1,-1,-1); glVertex3f( 1, 1,-1); glVertex3f( 1, 1, 1);
      glNormal3f(-1,0, 0);  glVertex3f(-1,-1,-1); glVertex3f(-1,-1, 1); glVertex3f(-1, 1, 1); glVertex3f(-1, 1,-1);
    glEnd();
    glPopMatrix();
}

static inline void gl_pyramid(float x, float y, float z, float size, float rot_y, int32_t rgb) {
    glPushMatrix();
    glTranslatef(x, y, z);
    glRotatef(rot_y, 0.0f, 1.0f, 0.0f);
    glScalef(size, size, size);
    _cadl_gl_color_rgb(rgb);
    glBegin(GL_TRIANGLES);
      glNormal3f( 0.0f, 0.5f, 0.86f); glVertex3f(0, 1, 0); glVertex3f(-1,-1, 1); glVertex3f( 1,-1, 1);
      glNormal3f( 0.86f,0.5f, 0.0f);  glVertex3f(0, 1, 0); glVertex3f( 1,-1, 1); glVertex3f( 1,-1,-1);
      glNormal3f( 0.0f, 0.5f,-0.86f); glVertex3f(0, 1, 0); glVertex3f( 1,-1,-1); glVertex3f(-1,-1,-1);
      glNormal3f(-0.86f,0.5f, 0.0f);  glVertex3f(0, 1, 0); glVertex3f(-1,-1,-1); glVertex3f(-1,-1, 1);
    glEnd();
    glPopMatrix();
}

static inline void gl_sphere(float x, float y, float z, float rad, int32_t rgb) {
    glPushMatrix();
    glTranslatef(x, y, z);
    _cadl_gl_color_rgb(rgb);
    int stacks = 12, slices = 18;
    for (int i = 0; i < stacks; i++) {
        float lat0 = 3.14159265f * (-0.5f + (float)i / (float)stacks);
        float lat1 = 3.14159265f * (-0.5f + (float)(i + 1) / (float)stacks);
        float y0 = sinf(lat0), r0 = cosf(lat0);
        float y1 = sinf(lat1), r1 = cosf(lat1);
        glBegin(GL_QUAD_STRIP);
        for (int j = 0; j <= slices; j++) {
            float lng = 2.0f * 3.14159265f * (float)j / (float)slices;
            float cx = cosf(lng), cz = sinf(lng);
            glNormal3f(cx * r1, y1, cz * r1); glVertex3f(cx * r1 * rad, y1 * rad, cz * r1 * rad);
            glNormal3f(cx * r0, y0, cz * r0); glVertex3f(cx * r0 * rad, y0 * rad, cz * r0 * rad);
        }
        glEnd();
    }
    glPopMatrix();
}

static inline void gl_grid(int32_t half_n, float step, float y, int32_t rgb) {
    glDisable(GL_LIGHTING);
    _cadl_gl_color_rgb(rgb);
    float lim = (float)half_n * step;
    glBegin(GL_LINES);
    for (int32_t i = -half_n; i <= half_n; i++) {
        float c = (float)i * step;
        glVertex3f(c, y, -lim); glVertex3f(c, y, lim);
        glVertex3f(-lim, y, c); glVertex3f(lim, y, c);
    }
    glEnd();
    glEnable(GL_LIGHTING);
}

static inline void gl_line3d(float x1, float y1, float z1, float x2, float y2, float z2, int32_t rgb) {
    glDisable(GL_LIGHTING);
    _cadl_gl_color_rgb(rgb);
    glBegin(GL_LINES);
      glVertex3f(x1, y1, z1);
      glVertex3f(x2, y2, z2);
    glEnd();
    glEnable(GL_LIGHTING);
}

// OpenGL textures
static int32_t gl_tex_load(const char *path) {
    int32_t sid = sprite_load(path);
    if (sid <= 0 || sid > _cadl_sprite_count) return 0;
    int32_t w = _cadl_sprites[sid].w;
    int32_t h = _cadl_sprites[sid].h;
    uint32_t *px = _cadl_sprites[sid].px;
    if (w <= 0 || h <= 0 || !px) return 0;
    uint8_t *rgba = (uint8_t *)malloc((size_t)w * (size_t)h * 4);
    if (!rgba) return 0;
    for (int32_t i = 0; i < w * h; i++) {
        uint32_t c = px[i];
        rgba[i * 4 + 0] = (uint8_t)((c >> 16) & 0xFF);
        rgba[i * 4 + 1] = (uint8_t)((c >> 8) & 0xFF);
        rgba[i * 4 + 2] = (uint8_t)(c & 0xFF);
        rgba[i * 4 + 3] = (uint8_t)((c >> 24) & 0xFF);
    }
    GLuint tid = 0;
    glGenTextures(1, &tid);
    glBindTexture(GL_TEXTURE_2D, tid);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_REPEAT);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_REPEAT);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, w, h, 0, GL_RGBA, GL_UNSIGNED_BYTE, rgba);
    glBindTexture(GL_TEXTURE_2D, 0);
    free(rgba);
    return (int32_t)tid;
}

static int32_t gl_tex_checker(int32_t size, int32_t rgb1, int32_t rgb2) {
    if (size < 16) size = 16;
    if (size > 1024) size = 1024;
    uint8_t *rgba = (uint8_t *)malloc((size_t)size * (size_t)size * 4);
    if (!rgba) return 0;
    int32_t tile = size / 8;
    if (tile < 1) tile = 1;
    for (int32_t y = 0; y < size; y++) {
        for (int32_t x = 0; x < size; x++) {
            int32_t c = (((x / tile) + (y / tile)) & 1) ? rgb2 : rgb1;
            size_t idx = ((size_t)y * (size_t)size + (size_t)x) * 4;
            rgba[idx + 0] = (uint8_t)((c >> 16) & 0xFF);
            rgba[idx + 1] = (uint8_t)((c >> 8) & 0xFF);
            rgba[idx + 2] = (uint8_t)(c & 0xFF);
            rgba[idx + 3] = 255;
        }
    }
    if (!_cadl_gl_hdc) {
        static int32_t _cadl_headless_brick_tex = 10000;
        free(rgba);
        return ++_cadl_headless_brick_tex;
    }
    GLuint tid = 0;
    glGenTextures(1, &tid);
    glBindTexture(GL_TEXTURE_2D, tid);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_REPEAT);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_REPEAT);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, size, size, 0, GL_RGBA, GL_UNSIGNED_BYTE, rgba);
    glBindTexture(GL_TEXTURE_2D, 0);
    free(rgba);
    return (int32_t)tid;
}

static inline void gl_tex_bind(int32_t tex_id) {
    if (tex_id > 0) {
        glEnable(GL_TEXTURE_2D);
        glBindTexture(GL_TEXTURE_2D, (GLuint)tex_id);
    } else {
        glBindTexture(GL_TEXTURE_2D, 0);
        glDisable(GL_TEXTURE_2D);
    }
    if (_cadl_active_pbr_prog > 0 && _cadl_glGetUniformLocation && _cadl_glUniform1i) {
        GLint loc = _cadl_glGetUniformLocation((GLuint)_cadl_active_pbr_prog, "u_use_tex");
        if (loc >= 0) _cadl_glUniform1i(loc, (tex_id > 0) ? 1 : 0);
    }
}

static inline void gl_tex_cube(float x, float y, float z, float sx, float sy, float sz, float rx, float ry, float rz, int32_t tex_id) {
    glPushMatrix();
    glTranslatef(x, y, z);
    if (ry != 0.0f) glRotatef(ry, 0.0f, 1.0f, 0.0f);
    if (rx != 0.0f) glRotatef(rx, 1.0f, 0.0f, 0.0f);
    if (rz != 0.0f) glRotatef(rz, 0.0f, 0.0f, 1.0f);
    glScalef(sx * 0.5f, sy * 0.5f, sz * 0.5f);
    glColor3f(1.0f, 1.0f, 1.0f);
    gl_tex_bind(tex_id);
    glBegin(GL_QUADS);
      glNormal3f(0, 0, 1);  glTexCoord2f(0,1); glVertex3f(-1,-1, 1); glTexCoord2f(1,1); glVertex3f( 1,-1, 1); glTexCoord2f(1,0); glVertex3f( 1, 1, 1); glTexCoord2f(0,0); glVertex3f(-1, 1, 1);
      glNormal3f(0, 0,-1);  glTexCoord2f(0,1); glVertex3f( 1,-1,-1); glTexCoord2f(1,1); glVertex3f(-1,-1,-1); glTexCoord2f(1,0); glVertex3f(-1, 1,-1); glTexCoord2f(0,0); glVertex3f( 1, 1,-1);
      glNormal3f(0, 1, 0);  glTexCoord2f(0,1); glVertex3f(-1, 1, 1); glTexCoord2f(1,1); glVertex3f( 1, 1, 1); glTexCoord2f(1,0); glVertex3f( 1, 1,-1); glTexCoord2f(0,0); glVertex3f(-1, 1,-1);
      glNormal3f(0,-1, 0);  glTexCoord2f(0,1); glVertex3f(-1,-1,-1); glTexCoord2f(1,1); glVertex3f( 1,-1,-1); glTexCoord2f(1,0); glVertex3f( 1,-1, 1); glTexCoord2f(0,0); glVertex3f(-1,-1, 1);
      glNormal3f(1, 0, 0);  glTexCoord2f(0,1); glVertex3f( 1,-1, 1); glTexCoord2f(1,1); glVertex3f( 1,-1,-1); glTexCoord2f(1,0); glVertex3f( 1, 1,-1); glTexCoord2f(0,0); glVertex3f( 1, 1, 1);
      glNormal3f(-1,0, 0);  glTexCoord2f(0,1); glVertex3f(-1,-1,-1); glTexCoord2f(1,1); glVertex3f(-1,-1, 1); glTexCoord2f(1,0); glVertex3f(-1, 1, 1); glTexCoord2f(0,0); glVertex3f(-1, 1,-1);
    glEnd();
    gl_tex_bind(0);
    glPopMatrix();
}

// Wavefront OBJ mesh loader & VBO renderer
static int32_t gl_mesh_load_obj(const char *path) {
    if (_cadl_gl_mesh_count >= 255) return 0;
    float *verts = NULL;
    int32_t vcount = 0;
    if (!_cadl_obj_parse_file(path, &verts, &vcount)) return 0;
    int32_t id = ++_cadl_gl_mesh_count;
    _cadl_gl_meshes[id].vert_count = vcount;
    _cadl_gl_meshes[id].vbo = 0;
    _cadl_gl_meshes[id].cpu_verts = NULL;
    if (_cadl_glGenBuffers && _cadl_glBindBuffer && _cadl_glBufferData) {
        GLuint vbo = 0;
        _cadl_glGenBuffers(1, &vbo);
        _cadl_glBindBuffer(GL_ARRAY_BUFFER, vbo);
        _cadl_glBufferData(GL_ARRAY_BUFFER, (ptrdiff_t)((size_t)vcount * 8 * sizeof(float)), verts, GL_STATIC_DRAW);
        _cadl_glBindBuffer(GL_ARRAY_BUFFER, 0);
        _cadl_gl_meshes[id].vbo = vbo;
        free(verts);
    } else {
        _cadl_gl_meshes[id].cpu_verts = verts;
    }
    return id;
}

static int32_t gl_mesh_tris(int32_t id) {
    if (id <= 0 || id > _cadl_gl_mesh_count) return 0;
    return _cadl_gl_meshes[id].vert_count / 3;
}

static void gl_mesh_draw(int32_t id, float x, float y, float z, float scale, float rx, float ry, float rz, int32_t rgb, int32_t tex_id) {
    if (id <= 0 || id > _cadl_gl_mesh_count) return;
    _CadlGlMesh *m = &_cadl_gl_meshes[id];
    if (m->vert_count <= 0) return;
    glPushMatrix();
    glTranslatef(x, y, z);
    if (ry != 0.0f) glRotatef(ry, 0.0f, 1.0f, 0.0f);
    if (rx != 0.0f) glRotatef(rx, 1.0f, 0.0f, 0.0f);
    if (rz != 0.0f) glRotatef(rz, 0.0f, 0.0f, 1.0f);
    glScalef(scale, scale, scale);
    if (tex_id > 0) {
        glColor3f(1.0f, 1.0f, 1.0f);
        gl_tex_bind(tex_id);
    } else {
        _cadl_gl_color_rgb(rgb);
    }
    glEnableClientState(GL_VERTEX_ARRAY);
    glEnableClientState(GL_NORMAL_ARRAY);
    glEnableClientState(GL_TEXTURE_COORD_ARRAY);
    GLsizei stride = (GLsizei)(8 * sizeof(float));
    if (m->vbo && _cadl_glBindBuffer) {
        _cadl_glBindBuffer(GL_ARRAY_BUFFER, m->vbo);
        glVertexPointer(3, GL_FLOAT, stride, (const void *)0);
        glNormalPointer(GL_FLOAT, stride, (const void *)(3 * sizeof(float)));
        glTexCoordPointer(2, GL_FLOAT, stride, (const void *)(6 * sizeof(float)));
        glDrawArrays(GL_TRIANGLES, 0, m->vert_count);
        _cadl_glBindBuffer(GL_ARRAY_BUFFER, 0);
    } else if (m->cpu_verts) {
        glVertexPointer(3, GL_FLOAT, stride, m->cpu_verts);
        glNormalPointer(GL_FLOAT, stride, m->cpu_verts + 3);
        glTexCoordPointer(2, GL_FLOAT, stride, m->cpu_verts + 6);
        glDrawArrays(GL_TRIANGLES, 0, m->vert_count);
    }
    glDisableClientState(GL_TEXTURE_COORD_ARRAY);
    glDisableClientState(GL_NORMAL_ARRAY);
    glDisableClientState(GL_VERTEX_ARRAY);
    if (tex_id > 0) gl_tex_bind(0);
    glPopMatrix();
}

// GLSL shaders
static GLuint _cadl_gl_compile_shader(GLenum type, const char *src) {
    if (!_cadl_glCreateShader || !_cadl_glShaderSource || !_cadl_glCompileShader) return 0;
    GLuint sh = _cadl_glCreateShader(type);
    _cadl_glShaderSource(sh, 1, &src, NULL);
    _cadl_glCompileShader(sh);
    GLint ok = 0;
    if (_cadl_glGetShaderiv) _cadl_glGetShaderiv(sh, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[1024];
        memset(log, 0, sizeof(log));
        if (_cadl_glGetShaderInfoLog) _cadl_glGetShaderInfoLog(sh, (GLsizei)sizeof(log) - 1, NULL, log);
        fprintf(stderr, "CADL GLSL Compile Error (%s):\n%s\n",
            type == GL_VERTEX_SHADER ? "VERTEX" : "FRAGMENT", log);
        if (_cadl_glDeleteShader) _cadl_glDeleteShader(sh);
        return 0;
    }
    return sh;
}

static int32_t gl_shader_new(const char *vert_src, const char *frag_src) {
    if (!_cadl_glCreateProgram || !_cadl_glAttachShader || !_cadl_glLinkProgram) {
        fprintf(stderr, "CADL GLSL Error: OpenGL 2.0+ shader functions unavailable on this GPU driver.\n");
        return 0;
    }
    GLuint vs = _cadl_gl_compile_shader(GL_VERTEX_SHADER, vert_src);
    if (!vs) return 0;
    GLuint fs = _cadl_gl_compile_shader(GL_FRAGMENT_SHADER, frag_src);
    if (!fs) { if (_cadl_glDeleteShader) _cadl_glDeleteShader(vs); return 0; }
    GLuint prog = _cadl_glCreateProgram();
    _cadl_glAttachShader(prog, vs);
    _cadl_glAttachShader(prog, fs);
    _cadl_glLinkProgram(prog);
    GLint ok = 0;
    if (_cadl_glGetProgramiv) _cadl_glGetProgramiv(prog, GL_LINK_STATUS, &ok);
    if (_cadl_glDeleteShader) { _cadl_glDeleteShader(vs); _cadl_glDeleteShader(fs); }
    if (!ok) {
        char log[1024];
        memset(log, 0, sizeof(log));
        if (_cadl_glGetProgramInfoLog) _cadl_glGetProgramInfoLog(prog, (GLsizei)sizeof(log) - 1, NULL, log);
        fprintf(stderr, "CADL GLSL Link Error:\n%s\n", log);
        return 0;
    }
    return (int32_t)prog;
}

static inline void gl_shader_use(int32_t id) {
    _cadl_active_pbr_prog = 0;
    if (_cadl_glUseProgram) _cadl_glUseProgram((GLuint)(id > 0 ? id : 0));
}

static inline void gl_shader_f32(int32_t id, const char *name, float val) {
    if (id <= 0 || !name || !_cadl_glGetUniformLocation || !_cadl_glUniform1f) return;
    GLint loc = _cadl_glGetUniformLocation((GLuint)id, name);
    if (loc >= 0) _cadl_glUniform1f(loc, val);
}

static inline void gl_shader_vec3(int32_t id, const char *name, float x, float y, float z) {
    if (id <= 0 || !name || !_cadl_glGetUniformLocation || !_cadl_glUniform3f) return;
    GLint loc = _cadl_glGetUniformLocation((GLuint)id, name);
    if (loc >= 0) _cadl_glUniform3f(loc, x, y, z);
}

static inline void gl_shader_i32(int32_t id, const char *name, int32_t val) {
    if (id <= 0 || !name || !_cadl_glGetUniformLocation || !_cadl_glUniform1i) return;
    GLint loc = _cadl_glGetUniformLocation((GLuint)id, name);
    if (loc >= 0) _cadl_glUniform1i(loc, (GLint)val);
}

static inline void gl_hud_begin(void) {
    if (_cadl_glUseProgram) _cadl_glUseProgram(0);
    glDisable(GL_TEXTURE_2D);
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_LIGHTING);
    glMatrixMode(GL_PROJECTION);
    glPushMatrix();
    glLoadIdentity();
    glOrtho(0.0, (double)_cadl_gl_w, (double)_cadl_gl_h, 0.0, -1.0, 1.0);
    glMatrixMode(GL_MODELVIEW);
    glPushMatrix();
    glLoadIdentity();
}

static inline void gl_rect2d(float x, float y, float w, float h, int32_t rgb) {
    _cadl_gl_color_rgb(rgb);
    glBegin(GL_QUADS);
      glVertex2f(x, y);
      glVertex2f(x, y + h);
      glVertex2f(x + w, y + h);
      glVertex2f(x + w, y);
    glEnd();
}

static float gl_fps(void) { return _cadl_gl_last_fps; }

// OpenGL font atlas (2D HUD & 3D text)
static void _cadl_gl_ensure_font_atlas(void) {
    if (_cadl_gl_font_tex != 0) return;
    uint8_t *rgba = (uint8_t *)calloc(64 * 64 * 4, 1);
    if (!rgba) return;
    for (int32_t g = 0; g < 64; g++) {
        int32_t gx = (g % 8) * 8;
        int32_t gy = (g / 8) * 8;
        for (int32_t row = 0; row < 7; row++) {
            uint8_t bits = _cadl_font5x7[g][row];
            for (int32_t col = 0; col < 5; col++) {
                if (bits & (1u << (4 - col))) {
                    size_t idx = ((size_t)(gy + row) * 64u + (size_t)(gx + col)) * 4u;
                    rgba[idx + 0] = 255;
                    rgba[idx + 1] = 255;
                    rgba[idx + 2] = 255;
                    rgba[idx + 3] = 255;
                }
            }
        }
    }
    glGenTextures(1, &_cadl_gl_font_tex);
    glBindTexture(GL_TEXTURE_2D, _cadl_gl_font_tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, 64, 64, 0, GL_RGBA, GL_UNSIGNED_BYTE, rgba);
    glBindTexture(GL_TEXTURE_2D, 0);
    free(rgba);
}

static void gl_text(const char *text, float x, float y, float scale, int32_t rgb) {
    if (!text || scale <= 0.0f) return;
    _cadl_gl_ensure_font_atlas();
    if (!_cadl_gl_font_tex) return;
    glEnable(GL_TEXTURE_2D);
    glBindTexture(GL_TEXTURE_2D, _cadl_gl_font_tex);
    glEnable(GL_BLEND);
    glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
    _cadl_gl_color_rgb(rgb);
    float cx = x, cy = y;
    float gw = 5.0f * scale, gh = 7.0f * scale;
    glBegin(GL_QUADS);
    for (const char *p = text; *p; p++) {
        unsigned char c = (unsigned char)*p;
        if (c == '\n') { cx = x; cy += 9.0f * scale; continue; }
        if (c >= 'a' && c <= 'z') c = (unsigned char)(c - 32);
        if (c >= 32 && c < 96) {
            int32_t g = (int32_t)(c - 32);
            float u0 = (float)((g % 8) * 8) / 64.0f;
            float v0 = (float)((g / 8) * 8) / 64.0f;
            float u1 = u0 + 5.0f / 64.0f;
            float v1 = v0 + 7.0f / 64.0f;
            glTexCoord2f(u0, v0); glVertex2f(cx, cy);
            glTexCoord2f(u0, v1); glVertex2f(cx, cy + gh);
            glTexCoord2f(u1, v1); glVertex2f(cx + gw, cy + gh);
            glTexCoord2f(u1, v0); glVertex2f(cx + gw, cy);
        }
        cx += 6.0f * scale;
    }
    glEnd();
    glDisable(GL_BLEND);
    glBindTexture(GL_TEXTURE_2D, 0);
    glDisable(GL_TEXTURE_2D);
}

static void gl_text3d(const char *text, float x, float y, float z, float scale, int32_t rgb) {
    if (!text || scale <= 0.0f) return;
    _cadl_gl_ensure_font_atlas();
    if (!_cadl_gl_font_tex) return;
    float m[16];
    glGetFloatv(GL_MODELVIEW_MATRIX, m);
    float rx = m[0], ry = m[4], rz = m[8];
    float ux = m[1], uy = m[5], uz = m[9];
    size_t len = strlen(text);
    float char_w = 0.50f * scale;
    float char_h = 0.70f * scale;
    float step = 0.60f * scale;
    float total_w = (float)len * step;
    float start_x = x - rx * (total_w * 0.5f);
    float start_y = y - ry * (total_w * 0.5f);
    float start_z = z - rz * (total_w * 0.5f);

    if (_cadl_glUseProgram) _cadl_glUseProgram(0);
    glDisable(GL_LIGHTING);
    glDisable(GL_CULL_FACE);
    glEnable(GL_TEXTURE_2D);
    glBindTexture(GL_TEXTURE_2D, _cadl_gl_font_tex);
    glEnable(GL_BLEND);
    glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
    _cadl_gl_color_rgb(rgb);

    glBegin(GL_QUADS);
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)text[i];
        if (c >= 'a' && c <= 'z') c = (unsigned char)(c - 32);
        if (c >= 32 && c < 96) {
            int32_t g = (int32_t)(c - 32);
            float u0 = (float)((g % 8) * 8) / 64.0f;
            float v0 = (float)((g / 8) * 8) / 64.0f;
            float u1 = u0 + 5.0f / 64.0f;
            float v1 = v0 + 7.0f / 64.0f;
            float bx = start_x + rx * ((float)i * step);
            float by = start_y + ry * ((float)i * step);
            float bz = start_z + rz * ((float)i * step);
            glTexCoord2f(u0, v1); glVertex3f(bx, by, bz);
            glTexCoord2f(u1, v1); glVertex3f(bx + rx * char_w, by + ry * char_w, bz + rz * char_w);
            glTexCoord2f(u1, v0); glVertex3f(bx + rx * char_w + ux * char_h, by + ry * char_w + uy * char_h, bz + rz * char_w + uz * char_h);
            glTexCoord2f(u0, v0); glVertex3f(bx + ux * char_h, by + uy * char_h, bz + uz * char_h);
        }
    }
    glEnd();

    glDisable(GL_BLEND);
    glBindTexture(GL_TEXTURE_2D, 0);
    glDisable(GL_TEXTURE_2D);
    glEnable(GL_CULL_FACE);
    glEnable(GL_LIGHTING);
}


// Shadow mapping FBO, PBR shader & hot-reload
#include <sys/stat.h>

#ifndef GL_FRAMEBUFFER
#define GL_FRAMEBUFFER 0x8D40
#define GL_DEPTH_ATTACHMENT 0x8D00
#define GL_DEPTH_COMPONENT24 0x81A6
#define GL_DEPTH_COMPONENT 0x1902
#define GL_TEXTURE_COMPARE_MODE 0x884C
#define GL_TEXTURE_BORDER_COLOR 0x1004
#define GL_CLAMP_TO_BORDER 0x812D
#ifndef GL_TEXTURE0
#define GL_TEXTURE0 0x84C0
#endif
#define GL_TEXTURE1 0x84C1
#endif
#ifndef GL_TEXTURE2
#define GL_TEXTURE2 0x84C2
#endif
#ifndef GL_TEXTURE3
#define GL_TEXTURE3 0x84C3
#endif
#ifndef GL_COLOR_ATTACHMENT0
#define GL_COLOR_ATTACHMENT0 0x8CE0
#endif

typedef void (APIENTRY *_CADL_PFN_glGenFramebuffers)(GLsizei, GLuint*);
typedef void (APIENTRY *_CADL_PFN_glBindFramebuffer)(GLenum, GLuint);
typedef void (APIENTRY *_CADL_PFN_glFramebufferTexture2D)(GLenum, GLenum, GLenum, GLuint, GLint);
typedef void (APIENTRY *_CADL_PFN_glActiveTexture)(GLenum);
typedef void (APIENTRY *_CADL_PFN_glUniformMatrix4fv)(GLint, GLsizei, GLboolean, const GLfloat*);
typedef void (APIENTRY *_CADL_PFN_glUniform4fv)(GLint, GLsizei, const GLfloat*);
typedef void (APIENTRY *_CADL_PFN_glDeleteProgram)(GLuint);

static _CADL_PFN_glGenFramebuffers _cadl_glGenFramebuffers = NULL;
static _CADL_PFN_glBindFramebuffer _cadl_glBindFramebuffer = NULL;
static _CADL_PFN_glFramebufferTexture2D _cadl_glFramebufferTexture2D = NULL;
static _CADL_PFN_glActiveTexture _cadl_glActiveTexture = NULL;
static _CADL_PFN_glUniformMatrix4fv _cadl_glUniformMatrix4fv = NULL;
static _CADL_PFN_glUniform4fv _cadl_glUniform4fv = NULL;
static _CADL_PFN_glDeleteProgram _cadl_glDeleteProgram = NULL;
static int32_t _cadl_v73_ext_loaded = 0;

static GLuint _cadl_shadow_fbo = 0;
static GLuint _cadl_shadow_tex = 0;
static int32_t _cadl_shadow_res = 0;
static GLfloat _cadl_light_vp[16];

typedef struct {
    int32_t active;
    GLuint orig_prog;
    GLuint cur_prog;
    char vert_path[512];
    char frag_path[512];
    int64_t vert_mtime;
    int64_t frag_mtime;
} _CadlHotShader;

static void _cadl_gl_look_at(float ex, float ey, float ez, float cx, float cy, float cz, float ux, float uy, float uz) {
    float fx = cx - ex, fy = cy - ey, fz = cz - ez;
    float fl = sqrtf(fx * fx + fy * fy + fz * fz);
    if (fl > 1e-6f) { fx /= fl; fy /= fl; fz /= fl; }
    float sx = fy * uz - fz * uy, sy = fz * ux - fx * uz, sz = fx * uy - fy * ux;
    float sl = sqrtf(sx * sx + sy * sy + sz * sz);
    if (sl > 1e-6f) { sx /= sl; sy /= sl; sz /= sl; }
    float vx = sy * fz - sz * fy, vy = sz * fx - sx * fz, vz = sx * fy - sy * fx;
    GLfloat m[16] = {
        sx, vx, -fx, 0.0f,
        sy, vy, -fy, 0.0f,
        sz, vz, -fz, 0.0f,
        0.0f, 0.0f, 0.0f, 1.0f
    };
    glMultMatrixf(m);
    glTranslatef(-ex, -ey, -ez);
}

#define _CADL_MAX_HOT_SHADERS 64
static _CadlHotShader _cadl_hot_shaders[_CADL_MAX_HOT_SHADERS];
static int64_t _cadl_hot_tex_mtime[256];

static void _cadl_v73_load_ext(void) {
    if (_cadl_v73_ext_loaded) return;
    _cadl_glGenFramebuffers = (_CADL_PFN_glGenFramebuffers)wglGetProcAddress("glGenFramebuffers");
    _cadl_glBindFramebuffer = (_CADL_PFN_glBindFramebuffer)wglGetProcAddress("glBindFramebuffer");
    _cadl_glFramebufferTexture2D = (_CADL_PFN_glFramebufferTexture2D)wglGetProcAddress("glFramebufferTexture2D");
    _cadl_glActiveTexture = (_CADL_PFN_glActiveTexture)wglGetProcAddress("glActiveTexture");
    _cadl_glUniformMatrix4fv = (_CADL_PFN_glUniformMatrix4fv)(void *)wglGetProcAddress("glUniformMatrix4fv");
    _cadl_glUniform4fv = (_CADL_PFN_glUniform4fv)(void *)wglGetProcAddress("glUniform4fv");
    _cadl_glDeleteProgram = (_CADL_PFN_glDeleteProgram)(void *)wglGetProcAddress("glDeleteProgram");
    _cadl_v73_ext_loaded = 1;
}

static inline int64_t gl_file_mtime(const char *path) {
    if (!path || !*path) return 0;
    struct stat st;
    if (stat(path, &st) != 0) return 0;
    return (int64_t)st.st_mtime;
}

static char *_cadl_read_text_file(const char *path) {
    if (!path || !*path) return NULL;
    FILE *fp = fopen(path, "rb");
    if (!fp) return NULL;
    fseek(fp, 0, SEEK_END);
    long sz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (sz < 0) { fclose(fp); return NULL; }
    char *buf = (char *)malloc((size_t)sz + 1u);
    if (!buf) { fclose(fp); return NULL; }
    size_t got = fread(buf, 1u, (size_t)sz, fp);
    buf[got] = '\0';
    fclose(fp);
    return buf;
}

static bool gl_shadow_init(int32_t res) {
    _cadl_v73_load_ext();
    if (!_cadl_glGenFramebuffers || !_cadl_glBindFramebuffer || !_cadl_glFramebufferTexture2D) {
        fprintf(stderr, "[CADL GL3D] Shadow FBO extensions unavailable on this GPU driver.\n");
        return false;
    }
    if (res < 256) res = 256;
    if (res > 4096) res = 4096;
    _cadl_shadow_res = res;
    glGenTextures(1, &_cadl_shadow_tex);
    glBindTexture(GL_TEXTURE_2D, _cadl_shadow_tex);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_DEPTH_COMPONENT24, res, res, 0, GL_DEPTH_COMPONENT, GL_FLOAT, NULL);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_BORDER);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_BORDER);
    GLfloat border[4] = { 1.0f, 1.0f, 1.0f, 1.0f };
    glTexParameterfv(GL_TEXTURE_2D, GL_TEXTURE_BORDER_COLOR, border);

    _cadl_glGenFramebuffers(1, &_cadl_shadow_fbo);
    _cadl_glBindFramebuffer(GL_FRAMEBUFFER, _cadl_shadow_fbo);
    _cadl_glFramebufferTexture2D(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_TEXTURE_2D, _cadl_shadow_tex, 0);
    glDrawBuffer(GL_NONE);
    glReadBuffer(GL_NONE);
    _cadl_glBindFramebuffer(GL_FRAMEBUFFER, 0);
    return true;
}

static void gl_shadow_begin(float lx, float ly, float lz, float tx, float ty, float tz, float ortho_size) {
    if (!_cadl_shadow_fbo || !_cadl_glBindFramebuffer) return;
    _cadl_glBindFramebuffer(GL_FRAMEBUFFER, _cadl_shadow_fbo);
    glViewport(0, 0, _cadl_shadow_res, _cadl_shadow_res);
    glClear(GL_DEPTH_BUFFER_BIT);
    glDisable(GL_LIGHTING);
    glCullFace(GL_FRONT);
    glMatrixMode(GL_PROJECTION);
    glPushMatrix();
    glLoadIdentity();
    glOrtho(-ortho_size, ortho_size, -ortho_size, ortho_size, 0.5, 120.0);
    GLfloat proj[16];
    glGetFloatv(GL_PROJECTION_MATRIX, proj);
    glMatrixMode(GL_MODELVIEW);
    glPushMatrix();
    glLoadIdentity();
    _cadl_gl_look_at(lx, ly, lz, tx, ty, tz, 0.0f, 1.0f, 0.0f);
    GLfloat view[16];
    glGetFloatv(GL_MODELVIEW_MATRIX, view);
    // Multiply proj * view into _cadl_light_vp
    for (int col = 0; col < 4; col++) {
        for (int row = 0; row < 4; row++) {
            float sum = 0.0f;
            for (int k = 0; k < 4; k++) sum += proj[k * 4 + row] * view[col * 4 + k];
            _cadl_light_vp[col * 4 + row] = sum;
        }
    }
}

static void gl_shadow_end(void) {
    if (!_cadl_shadow_fbo || !_cadl_glBindFramebuffer) return;
    glMatrixMode(GL_MODELVIEW);
    glPopMatrix();
    glMatrixMode(GL_PROJECTION);
    glPopMatrix();
    glMatrixMode(GL_MODELVIEW);
    glCullFace(GL_BACK);
    glEnable(GL_LIGHTING);
    _cadl_glBindFramebuffer(GL_FRAMEBUFFER, 0);
    glViewport(0, 0, _cadl_gl_w, _cadl_gl_h);
}

static inline int32_t gl_shadow_tex(void) {
    return (int32_t)_cadl_shadow_tex;
}

static const char *_cadl_pbr_vert_src =
    "#version 120\n"
    "uniform mat4 u_light_vp;\n"
    "uniform mat4 u_inv_view;\n"
    "varying vec3 v_world_pos;\n"
    "varying vec3 v_normal;\n"
    "varying vec4 v_light_pos;\n"
    "varying vec4 v_color;\n"
    "void main() {\n"
    "    vec4 view_pos = gl_ModelViewMatrix * gl_Vertex;\n"
    "    vec4 world_pos = u_inv_view * view_pos;\n"
    "    v_world_pos = world_pos.xyz;\n"
    "    v_normal = normalize(mat3(u_inv_view) * (gl_NormalMatrix * gl_Normal));\n"
    "    v_light_pos = u_light_vp * world_pos;\n"
    "    v_color = gl_Color;\n"
    "    gl_TexCoord[0] = gl_MultiTexCoord0;\n"
    "    gl_Position = gl_ProjectionMatrix * view_pos;\n"
    "}\n";

static const char *_cadl_pbr_frag_src =
    "#version 120\n"
    "uniform vec3 u_cam_pos;\n"
    "uniform vec3 u_light_dir;\n"
    "uniform float u_metallic;\n"
    "uniform float u_roughness;\n"
    "uniform float u_ao;\n"
    "uniform float u_shadow_strength;\n"
    "uniform sampler2D u_shadow_map;\n"
    "uniform sampler2D u_albedo_tex;\n"
    "uniform int u_use_tex;\n"
    "uniform sampler2D u_normal_map;\n"
    "uniform int u_use_normal_map;\n"
    "uniform sampler2D u_rough_map;\n"
    "uniform int u_use_rough_map;\n"
    "uniform int u_pl_count;\n"
    "uniform vec4 u_pl_pos[8];\n"
    "uniform vec4 u_pl_col[8];\n"
    "uniform int u_fog_enabled;\n"
    "uniform vec3 u_fog_color;\n"
    "uniform float u_fog_start;\n"
    "uniform float u_fog_end;\n"
    "varying vec3 v_world_pos;\n"
    "varying vec3 v_normal;\n"
    "varying vec4 v_light_pos;\n"
    "varying vec4 v_color;\n"
    "float pcf_shadow(vec4 lp, vec3 N, vec3 L) {\n"
    "    vec3 proj = lp.xyz / max(lp.w, 0.0001);\n"
    "    proj = proj * 0.5 + 0.5;\n"
    "    if (proj.z > 1.0 || proj.x < 0.0 || proj.x > 1.0 || proj.y < 0.0 || proj.y > 1.0) return 0.0;\n"
    "    float bias = max(0.0025 * (1.0 - dot(N, L)), 0.0008);\n"
    "    float shadow = 0.0;\n"
    "    float texel = 1.0 / 2048.0;\n"
    "    for (int x = -1; x <= 1; x++) {\n"
    "        for (int y = -1; y <= 1; y++) {\n"
    "            float d = texture2D(u_shadow_map, proj.xy + vec2(x, y) * texel).r;\n"
    "            shadow += (proj.z - bias > d) ? 1.0 : 0.0;\n"
    "        }\n"
    "    }\n"
    "    return (shadow / 9.0) * u_shadow_strength;\n"
    "}\n"
    "vec3 pbr_brdf(vec3 N, vec3 V, vec3 L, vec3 albedo, vec3 F0, float a2, float k, float met) {\n"
    "    vec3 H = normalize(V + L);\n"
    "    float NdotL = max(dot(N, L), 0.0);\n"
    "    float NdotV = max(dot(N, V), 0.001);\n"
    "    float NdotH = max(dot(N, H), 0.0);\n"
    "    float denom = (NdotH * NdotH * (a2 - 1.0) + 1.0);\n"
    "    float D = a2 / max(3.14159265 * denom * denom, 0.0001);\n"
    "    vec3 F = F0 + (1.0 - F0) * pow(1.0 - max(dot(H, V), 0.0), 5.0);\n"
    "    float G = (NdotV / (NdotV * (1.0 - k) + k)) * (NdotL / (NdotL * (1.0 - k) + k));\n"
    "    vec3 spec = (D * F * G) / max(4.0 * NdotV * NdotL, 0.001);\n"
    "    vec3 kD = (vec3(1.0) - F) * (1.0 - met);\n"
    "    return (kD * albedo / 3.14159265 + spec) * NdotL;\n"
    "}\n"
    "vec3 perturb_normal(vec3 N, vec3 pos, vec2 uv) {\n"
    "    vec3 dp1 = dFdx(pos);\n"
    "    vec3 dp2 = dFdy(pos);\n"
    "    vec2 duv1 = dFdx(uv);\n"
    "    vec2 duv2 = dFdy(uv);\n"
    "    vec3 dp2perp = cross(dp2, N);\n"
    "    vec3 dp1perp = cross(N, dp1);\n"
    "    vec3 T = dp2perp * duv1.x + dp1perp * duv2.x;\n"
    "    vec3 B = dp2perp * duv1.y + dp1perp * duv2.y;\n"
    "    float invmax = inversesqrt(max(dot(T, T), dot(B, B)) + 1e-6);\n"
    "    vec3 mapN = texture2D(u_normal_map, uv).xyz * 2.0 - 1.0;\n"
    "    return normalize(T * (invmax * mapN.x) + B * (invmax * mapN.y) + N * mapN.z);\n"
    "}\n"
    "void main() {\n"
    "    vec3 N = normalize(v_normal);\n"
    "    if (u_use_normal_map > 0) N = perturb_normal(N, v_world_pos, gl_TexCoord[0].st);\n"
    "    vec3 V = normalize(u_cam_pos - v_world_pos);\n"
    "    vec3 L = normalize(u_light_dir);\n"
    "    vec3 albedo = v_color.rgb;\n"
    "    if (u_use_tex > 0) albedo *= texture2D(u_albedo_tex, gl_TexCoord[0].st).rgb;\n"
    "    float rough = u_roughness;\n"
    "    if (u_use_rough_map > 0) rough = texture2D(u_rough_map, gl_TexCoord[0].st).r;\n"
    "    rough = clamp(rough, 0.05, 1.0);\n"
    "    float a2 = rough * rough * rough * rough;\n"
    "    float k = (rough + 1.0) * (rough + 1.0) / 8.0;\n"
    "    vec3 F0 = mix(vec3(0.04), albedo, u_metallic);\n"
    "    float sh = pcf_shadow(v_light_pos, N, L);\n"
    "    vec3 ambient = vec3(0.14) * albedo * u_ao;\n"
    "    vec3 direct = pbr_brdf(N, V, L, albedo, F0, a2, k, u_metallic) * vec3(2.8) * (1.0 - sh);\n"
    "    vec3 pts = vec3(0.0);\n"
    "    for (int i = 0; i < 8; i++) {\n"
    "        if (i >= u_pl_count) break;\n"
    "        vec3 to_l = u_pl_pos[i].xyz - v_world_pos;\n"
    "        float dist = length(to_l);\n"
    "        float rad = max(u_pl_pos[i].w, 0.001);\n"
    "        if (dist < rad) {\n"
    "            float att = clamp(1.0 - dist / rad, 0.0, 1.0);\n"
    "            att = att * att;\n"
    "            vec3 pL = to_l / max(dist, 0.0001);\n"
    "            pts += pbr_brdf(N, V, pL, albedo, F0, a2, k, u_metallic) * u_pl_col[i].rgb * (u_pl_col[i].w * att * 4.2);\n"
    "        }\n"
    "    }\n"
    "    vec3 col = ambient + direct + pts;\n"
    "    col = col / (col + vec3(1.0));\n"
    "    col = pow(col, vec3(1.0 / 2.2));\n"
    "    if (u_fog_enabled > 0) {\n"
    "        float fd = length(u_cam_pos - v_world_pos);\n"
    "        float ff = clamp((fd - u_fog_start) / max(u_fog_end - u_fog_start, 0.001), 0.0, 1.0);\n"
    "        col = mix(col, u_fog_color, ff * ff * (3.0 - 2.0 * ff));\n"
    "    }\n"
    "    gl_FragColor = vec4(col, v_color.a);\n"
    "}\n";

static void gl_pbr_material(int32_t id, float metallic, float roughness, float ao, float shadow_strength);

static int32_t gl_pbr_init(void) {
    _cadl_v73_load_ext();
    int32_t id = gl_shader_new(_cadl_pbr_vert_src, _cadl_pbr_frag_src);
    if (id > 0) gl_pbr_material(id, 0.25f, 0.40f, 1.0f, 0.65f);
    return id;
}

static void gl_pbr_use(int32_t id, float cx, float cy, float cz, float lx, float ly, float lz) {
    _cadl_v73_load_ext();
    gl_shader_use(id);
    if (id <= 0) return;
    _cadl_active_pbr_prog = id;
    gl_shader_vec3(id, "u_cam_pos", cx, cy, cz);
    gl_shader_vec3(id, "u_light_dir", lx, ly, lz);
    gl_shader_i32(id, "u_albedo_tex", 0);
    gl_shader_i32(id, "u_use_tex", 0);
    gl_shader_i32(id, "u_normal_map", 2);
    gl_shader_i32(id, "u_use_normal_map", 0);
    gl_shader_i32(id, "u_rough_map", 3);
    gl_shader_i32(id, "u_use_rough_map", 0);
    if (_cadl_glUniformMatrix4fv && _cadl_glGetUniformLocation) {
        GLint loc = _cadl_glGetUniformLocation((GLuint)id, "u_light_vp");
        if (loc >= 0) _cadl_glUniformMatrix4fv(loc, 1, GL_FALSE, _cadl_light_vp);
        GLint ivloc = _cadl_glGetUniformLocation((GLuint)id, "u_inv_view");
        if (ivloc >= 0) _cadl_glUniformMatrix4fv(ivloc, 1, GL_FALSE, _cadl_cam_inv_view);
    }
    if (_cadl_glUniform4fv && _cadl_glGetUniformLocation) {
        GLfloat p_pos[_CADL_MAX_POINT_LIGHTS * 4];
        GLfloat p_col[_CADL_MAX_POINT_LIGHTS * 4];
        int32_t cnt = 0;
        for (int32_t i = 0; i < _CADL_MAX_POINT_LIGHTS; i++) {
            if (_cadl_pl_active[i]) {
                for (int32_t c = 0; c < 4; c++) {
                    p_pos[cnt * 4 + c] = _cadl_pl_pos[i * 4 + c];
                    p_col[cnt * 4 + c] = _cadl_pl_col[i * 4 + c];
                }
                cnt++;
            }
        }
        gl_shader_i32(id, "u_pl_count", cnt);
        if (cnt > 0) {
            GLint ploc = _cadl_glGetUniformLocation((GLuint)id, "u_pl_pos");
            GLint cloc = _cadl_glGetUniformLocation((GLuint)id, "u_pl_col");
            if (ploc >= 0) _cadl_glUniform4fv(ploc, cnt, p_pos);
            if (cloc >= 0) _cadl_glUniform4fv(cloc, cnt, p_col);
        }
    }
    gl_shader_i32(id, "u_fog_enabled", _cadl_fog_enabled);
    gl_shader_vec3(id, "u_fog_color", _cadl_fog_r, _cadl_fog_g, _cadl_fog_b);
    gl_shader_f32(id, "u_fog_start", _cadl_fog_start);
    gl_shader_f32(id, "u_fog_end", _cadl_fog_end);
    if (_cadl_glActiveTexture && _cadl_shadow_tex) {
        _cadl_glActiveTexture(GL_TEXTURE1);
        glBindTexture(GL_TEXTURE_2D, _cadl_shadow_tex);
        gl_shader_i32(id, "u_shadow_map", 1);
        _cadl_glActiveTexture(GL_TEXTURE0);
    }
}

static void gl_particles_draw(void) {
    gl_shader_use(0);
    glDisable(GL_LIGHTING);
    glDisable(GL_TEXTURE_2D);
    glEnable(GL_BLEND);
    glBlendFunc(GL_SRC_ALPHA, GL_ONE);
    glDepthMask(GL_FALSE);
    float rx = _cadl_cam_inv_view[0], ry = _cadl_cam_inv_view[1], rz = _cadl_cam_inv_view[2];
    float ux = _cadl_cam_inv_view[4], uy = _cadl_cam_inv_view[5], uz = _cadl_cam_inv_view[6];
    glBegin(GL_QUADS);
    for (int32_t i = 0; i < _CADL_MAX_PARTICLES; i++) {
        _CadlParticle *p = &_cadl_particles[i];
        if (p->life <= 0.0f) continue;
        float t = p->life / (p->max_life > 0.001f ? p->max_life : 1.0f);
        float s = p->size * (0.35f + 0.65f * t);
        glColor4f(p->r, p->g, p->b, t * 0.92f);
        float dx1 = ( rx + ux) * s, dy1 = ( ry + uy) * s, dz1 = ( rz + uz) * s;
        float dx2 = (-rx + ux) * s, dy2 = (-ry + uy) * s, dz2 = (-rz + uz) * s;
        glVertex3f(p->x - dx1, p->y - dy1, p->z - dz1);
        glVertex3f(p->x - dx2, p->y - dy2, p->z - dz2);
        glVertex3f(p->x + dx1, p->y + dy1, p->z + dz1);
        glVertex3f(p->x + dx2, p->y + dy2, p->z + dz2);
    }
    glEnd();
    glDepthMask(GL_TRUE);
    glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
    glDisable(GL_BLEND);
    glEnable(GL_LIGHTING);
}

// --- 3D Engine Polish: Fog, Sky Dome, Gizmos, Billboards, Culling, Procedural Terrain ---
static inline float gl_cam_forward_x(void) { return _cadl_cam_fwd[0]; }
static inline float gl_cam_forward_y(void) { return _cadl_cam_fwd[1]; }
static inline float gl_cam_forward_z(void) { return _cadl_cam_fwd[2]; }

static inline bool gl_in_view(float x, float y, float z, float radius) {
    float dx = x - _cadl_cam_eye[0];
    float dy = y - _cadl_cam_eye[1];
    float dz = z - _cadl_cam_eye[2];
    float vz = dx * _cadl_cam_fwd[0] + dy * _cadl_cam_fwd[1] + dz * _cadl_cam_fwd[2];
    if (vz + radius < 0.05f || vz - radius > 500.0f) return false;
    float vx = dx * _cadl_cam_right[0] + dy * _cadl_cam_right[1] + dz * _cadl_cam_right[2];
    float vy = dx * _cadl_cam_up[0] + dy * _cadl_cam_up[1] + dz * _cadl_cam_up[2];
    float half_h = vz * _cadl_cam_tan_half_fov + radius;
    float half_w = half_h * _cadl_cam_aspect;
    return (fabsf(vy) <= half_h) && (fabsf(vx) <= half_w);
}

static inline void gl_fog(bool enabled, int32_t color, float start, float end) {
    _cadl_fog_enabled = enabled ? 1 : 0;
    _cadl_fog_r = (float)((color >> 16) & 255) / 255.0f;
    _cadl_fog_g = (float)((color >> 8) & 255) / 255.0f;
    _cadl_fog_b = (float)(color & 255) / 255.0f;
    _cadl_fog_start = start;
    _cadl_fog_end = end > start + 0.01f ? end : start + 0.01f;
    if (enabled) {
        GLfloat fc[4] = { _cadl_fog_r, _cadl_fog_g, _cadl_fog_b, 1.0f };
        glEnable(GL_FOG);
        glFogi(GL_FOG_MODE, GL_LINEAR);
        glFogfv(GL_FOG_COLOR, fc);
        glFogf(GL_FOG_START, _cadl_fog_start);
        glFogf(GL_FOG_END, _cadl_fog_end);
    } else {
        glDisable(GL_FOG);
    }
}

static void gl_sky_gradient(int32_t top_col, int32_t horiz_col, int32_t bot_col) {
    float tr = (float)((top_col >> 16) & 255) / 255.0f, tg = (float)((top_col >> 8) & 255) / 255.0f, tb = (float)(top_col & 255) / 255.0f;
    float hr = (float)((horiz_col >> 16) & 255) / 255.0f, hg = (float)((horiz_col >> 8) & 255) / 255.0f, hb = (float)(horiz_col & 255) / 255.0f;
    float br = (float)((bot_col >> 16) & 255) / 255.0f, bg = (float)((bot_col >> 8) & 255) / 255.0f, bb = (float)(bot_col & 255) / 255.0f;
    gl_shader_use(0);
    glDisable(GL_LIGHTING);
    glDisable(GL_TEXTURE_2D);
    glDisable(GL_FOG);
    glDepthMask(GL_FALSE);
    glPushMatrix();
    glTranslatef(_cadl_cam_eye[0], _cadl_cam_eye[1], _cadl_cam_eye[2]);
    const float R = 220.0f;
    const int stacks = 8, slices = 24;
    for (int i = 0; i < stacks; i++) {
        float phi0 = -1.5707963f + 3.14159265f * (float)i / (float)stacks;
        float phi1 = -1.5707963f + 3.14159265f * (float)(i + 1) / (float)stacks;
        float y0 = sinf(phi0), c0 = cosf(phi0);
        float y1 = sinf(phi1), c1 = cosf(phi1);
        float r0, g0, b0, r1, g1, b1;
        if (y0 >= 0.0f) { r0 = hr + (tr - hr) * y0; g0 = hg + (tg - hg) * y0; b0 = hb + (tb - hb) * y0; }
        else { float t = -y0; r0 = hr + (br - hr) * t; g0 = hg + (bg - hg) * t; b0 = hb + (bb - hb) * t; }
        if (y1 >= 0.0f) { r1 = hr + (tr - hr) * y1; g1 = hg + (tg - hg) * y1; b1 = hb + (tb - hb) * y1; }
        else { float t = -y1; r1 = hr + (br - hr) * t; g1 = hg + (bg - hg) * t; b1 = hb + (bb - hb) * t; }
        glBegin(GL_QUAD_STRIP);
        for (int j = 0; j <= slices; j++) {
            float th = 6.2831853f * (float)j / (float)slices;
            float ct = cosf(th), st = sinf(th);
            glColor3f(r0, g0, b0); glVertex3f(R * c0 * ct, R * y0, R * c0 * st);
            glColor3f(r1, g1, b1); glVertex3f(R * c1 * ct, R * y1, R * c1 * st);
        }
        glEnd();
    }
    glPopMatrix();
    glDepthMask(GL_TRUE);
    if (_cadl_fog_enabled) glEnable(GL_FOG);
    glEnable(GL_LIGHTING);
}

static void gl_wire_box(float cx, float cy, float cz, float sx, float sy, float sz, int32_t rgb) {
    float hx = sx * 0.5f, hy = sy * 0.5f, hz = sz * 0.5f;
    float x0 = cx - hx, x1 = cx + hx, y0 = cy - hy, y1 = cy + hy, z0 = cz - hz, z1 = cz + hz;
    gl_line3d(x0,y0,z0, x1,y0,z0, rgb); gl_line3d(x1,y0,z0, x1,y0,z1, rgb);
    gl_line3d(x1,y0,z1, x0,y0,z1, rgb); gl_line3d(x0,y0,z1, x0,y0,z0, rgb);
    gl_line3d(x0,y1,z0, x1,y1,z0, rgb); gl_line3d(x1,y1,z0, x1,y1,z1, rgb);
    gl_line3d(x1,y1,z1, x0,y1,z1, rgb); gl_line3d(x0,y1,z1, x0,y1,z0, rgb);
    gl_line3d(x0,y0,z0, x0,y1,z0, rgb); gl_line3d(x1,y0,z0, x1,y1,z0, rgb);
    gl_line3d(x1,y0,z1, x1,y1,z1, rgb); gl_line3d(x0,y0,z1, x0,y1,z1, rgb);
}

static void gl_wire_sphere(float cx, float cy, float cz, float r, int32_t rgb) {
    const int segs = 24;
    for (int i = 0; i < segs; i++) {
        float a0 = 6.2831853f * (float)i / (float)segs;
        float a1 = 6.2831853f * (float)(i + 1) / (float)segs;
        float c0 = cosf(a0) * r, s0 = sinf(a0) * r;
        float c1 = cosf(a1) * r, s1 = sinf(a1) * r;
        gl_line3d(cx + c0, cy, cz + s0, cx + c1, cy, cz + s1, rgb);
        gl_line3d(cx + c0, cy + s0, cz, cx + c1, cy + s1, cz, rgb);
        gl_line3d(cx, cy + c0, cz + s0, cx, cy + c1, cz + s1, rgb);
    }
}

static void gl_axes3d(float x, float y, float z, float size) {
    gl_line3d(x, y, z, x + size, y, z, 0xFF3333);
    gl_line3d(x, y, z, x, y + size, z, 0x33FF55);
    gl_line3d(x, y, z, x, y, z + size, 0x3388FF);
}

static void gl_billboard(float x, float y, float z, float w, float h, int32_t tex_id, int32_t rgb) {
    float rx = _cadl_cam_right[0] * (w * 0.5f), ry = _cadl_cam_right[1] * (w * 0.5f), rz = _cadl_cam_right[2] * (w * 0.5f);
    float ux = _cadl_cam_up[0] * (h * 0.5f),    uy = _cadl_cam_up[1] * (h * 0.5f),    uz = _cadl_cam_up[2] * (h * 0.5f);
    gl_shader_use(0);
    glDisable(GL_LIGHTING);
    if (tex_id > 0) { glEnable(GL_TEXTURE_2D); glBindTexture(GL_TEXTURE_2D, (GLuint)tex_id); }
    else { glDisable(GL_TEXTURE_2D); }
    _cadl_gl_color_rgb(rgb);
    glBegin(GL_QUADS);
    glTexCoord2f(0, 1); glVertex3f(x - rx - ux, y - ry - uy, z - rz - uz);
    glTexCoord2f(1, 1); glVertex3f(x + rx - ux, y + ry - uy, z + rz - uz);
    glTexCoord2f(1, 0); glVertex3f(x + rx + ux, y + ry + uy, z + rz + uz);
    glTexCoord2f(0, 0); glVertex3f(x - rx + ux, y - ry + uy, z - rz + uz);
    glEnd();
    if (tex_id > 0) glDisable(GL_TEXTURE_2D);
    glEnable(GL_LIGHTING);
}

static inline float _cadl_hash2d(int32_t ix, int32_t iz) {
    uint32_t n = (uint32_t)ix * 374761393u + (uint32_t)iz * 668265263u;
    n = (n ^ (n >> 13)) * 1274126177u;
    return (float)((n ^ (n >> 16)) & 0xFFFFu) / 65535.0f;
}
static inline float _cadl_vnoise2d(float x, float z) {
    int32_t ix = (int32_t)floorf(x), iz = (int32_t)floorf(z);
    float fx = x - (float)ix, fz = z - (float)iz;
    float ux = fx * fx * (3.0f - 2.0f * fx);
    float uz = fz * fz * (3.0f - 2.0f * fz);
    float a = _cadl_hash2d(ix, iz), b = _cadl_hash2d(ix + 1, iz);
    float c = _cadl_hash2d(ix, iz + 1), d = _cadl_hash2d(ix + 1, iz + 1);
    return (a + (b - a) * ux) + ((c + (d - c) * ux) - (a + (b - a) * ux)) * uz;
}
static inline float gl_terrain_height(float x, float z, float scale, float amp) {
    float sc = scale > 0.0001f ? scale : 0.05f;
    float h = 0.55f * _cadl_vnoise2d(x * sc, z * sc)
            + 0.30f * _cadl_vnoise2d(x * sc * 2.03f + 17.1f, z * sc * 2.03f + 9.4f)
            + 0.15f * _cadl_vnoise2d(x * sc * 4.11f + 31.7f, z * sc * 4.11f + 23.2f);
    return (h - 0.5f) * 2.0f * amp;
}
static void gl_terrain_draw(float cx, float cz, float size, int32_t segs, float scale, float amp, int32_t col_low, int32_t col_high) {
    if (segs < 2) segs = 2;
    if (segs > 128) segs = 128;
    float step = size / (float)segs;
    float x0 = cx - size * 0.5f, z0 = cz - size * 0.5f;
    float lr = (float)((col_low >> 16) & 255) / 255.0f, lg = (float)((col_low >> 8) & 255) / 255.0f, lb = (float)(col_low & 255) / 255.0f;
    float hr = (float)((col_high >> 16) & 255) / 255.0f, hg = (float)((col_high >> 8) & 255) / 255.0f, hb = (float)(col_high & 255) / 255.0f;
    float eps = step * 0.5f;
    float inv_amp = amp > 0.001f ? 0.5f / amp : 0.0f;
    for (int32_t iz = 0; iz < segs; iz++) {
        float za = z0 + (float)iz * step;
        float zb = za + step;
        glBegin(GL_TRIANGLE_STRIP);
        for (int32_t ix = 0; ix <= segs; ix++) {
            float x = x0 + (float)ix * step;
            float ys[2] = { gl_terrain_height(x, za, scale, amp), gl_terrain_height(x, zb, scale, amp) };
            float zs[2] = { za, zb };
            for (int k = 0; k < 2; k++) {
                float hx = gl_terrain_height(x + eps, zs[k], scale, amp) - gl_terrain_height(x - eps, zs[k], scale, amp);
                float hz = gl_terrain_height(x, zs[k] + eps, scale, amp) - gl_terrain_height(x, zs[k] - eps, scale, amp);
                float nx = -hx, ny = 2.0f * eps, nz = -hz;
                float nl = sqrtf(nx*nx + ny*ny + nz*nz);
                if (nl > 1e-5f) { nx /= nl; ny /= nl; nz /= nl; }
                float t = clamp_f32(ys[k] * inv_amp + 0.5f, 0.0f, 1.0f);
                glColor3f(lr + (hr - lr) * t, lg + (hg - lg) * t, lb + (hb - lb) * t);
                glNormal3f(nx, ny, nz);
                glVertex3f(x, ys[k], zs[k]);
            }
        }
        glEnd();
    }
}


// Phase 3 (v8.8.0): PBR Normal/Roughness map binding, procedural generators, and FBO Bloom/Vignette
static void gl_tex_bind_normal(int32_t tex_id) {
    if (!_cadl_gl_hdc) return;
    _cadl_v73_load_ext();
    if (_cadl_glActiveTexture) {
        _cadl_glActiveTexture(GL_TEXTURE2);
        glBindTexture(GL_TEXTURE_2D, tex_id > 0 ? (GLuint)tex_id : 0);
        _cadl_glActiveTexture(GL_TEXTURE0);
    }
    if (_cadl_active_pbr_prog > 0) {
        gl_shader_i32(_cadl_active_pbr_prog, "u_use_normal_map", tex_id > 0 ? 1 : 0);
    }
}

static void gl_tex_bind_roughness(int32_t tex_id) {
    if (!_cadl_gl_hdc) return;
    _cadl_v73_load_ext();
    if (_cadl_glActiveTexture) {
        _cadl_glActiveTexture(GL_TEXTURE3);
        glBindTexture(GL_TEXTURE_2D, tex_id > 0 ? (GLuint)tex_id : 0);
        _cadl_glActiveTexture(GL_TEXTURE0);
    }
    if (_cadl_active_pbr_prog > 0) {
        gl_shader_i32(_cadl_active_pbr_prog, "u_use_rough_map", tex_id > 0 ? 1 : 0);
    }
}

static int32_t gl_tex_gen_brick_normal(int32_t size) {
    if (size < 16) size = 16;
    if (size > 512) size = 512;
    unsigned char *rgba = (unsigned char *)malloc((size_t)size * (size_t)size * 4);
    if (!rgba) return 0;
    for (int32_t y = 0; y < size; y++) {
        float v = (float)y / (float)size;
        int32_t row = (int32_t)(v * 4.0f);
        float rv = fmodf(v * 4.0f, 1.0f);
        for (int32_t x = 0; x < size; x++) {
            float u = (float)x / (float)size + ((row & 1) ? 0.25f : 0.0f);
            float ru = fmodf(u * 2.0f, 1.0f);
            float nx = 0.0f, ny = 0.0f, nz = 1.0f;
            float bevel = 0.08f;
            if (ru < bevel) nx = -0.65f * (1.0f - ru / bevel);
            else if (ru > 1.0f - bevel) nx = 0.65f * ((ru - (1.0f - bevel)) / bevel);
            if (rv < bevel) ny = -0.65f * (1.0f - rv / bevel);
            else if (rv > 1.0f - bevel) ny = 0.65f * ((rv - (1.0f - bevel)) / bevel);
            float grain = (_cadl_hash2d(x, y) - 0.5f) * 0.14f;
            nx += grain; ny -= grain * 0.7f;
            float inv = 1.0f / sqrtf(nx * nx + ny * ny + nz * nz);
            nx *= inv; ny *= inv; nz *= inv;
            size_t idx = ((size_t)y * (size_t)size + (size_t)x) * 4;
            rgba[idx + 0] = (unsigned char)clamp_f32((nx * 0.5f + 0.5f) * 255.0f, 0.0f, 255.0f);
            rgba[idx + 1] = (unsigned char)clamp_f32((ny * 0.5f + 0.5f) * 255.0f, 0.0f, 255.0f);
            rgba[idx + 2] = (unsigned char)clamp_f32((nz * 0.5f + 0.5f) * 255.0f, 0.0f, 255.0f);
            rgba[idx + 3] = 255;
        }
    }
    if (!_cadl_gl_hdc) {
        static int32_t _cadl_headless_brick_norm = 15000;
        free(rgba);
        return ++_cadl_headless_brick_norm;
    }
    GLuint tid = 0;
    glGenTextures(1, &tid);
    glBindTexture(GL_TEXTURE_2D, tid);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_REPEAT);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_REPEAT);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, size, size, 0, GL_RGBA, GL_UNSIGNED_BYTE, rgba);
    glBindTexture(GL_TEXTURE_2D, 0);
    free(rgba);
    return (int32_t)tid;
}

static int32_t gl_tex_gen_noise_roughness(int32_t size, float min_r, float max_r) {
    if (size < 16) size = 16;
    if (size > 512) size = 512;
    unsigned char *rgba = (unsigned char *)malloc((size_t)size * (size_t)size * 4);
    if (!rgba) return 0;
    for (int32_t y = 0; y < size; y++) {
        for (int32_t x = 0; x < size; x++) {
            float n = 0.6f * _cadl_vnoise2d((float)x * 0.12f, (float)y * 0.12f)
                    + 0.4f * _cadl_vnoise2d((float)x * 0.35f + 11.0f, (float)y * 0.35f + 7.0f);
            float r = clamp_f32(min_r + (max_r - min_r) * n, 0.05f, 1.0f);
            unsigned char b = (unsigned char)(r * 255.0f);
            size_t idx = ((size_t)y * (size_t)size + (size_t)x) * 4;
            rgba[idx + 0] = b; rgba[idx + 1] = b; rgba[idx + 2] = b; rgba[idx + 3] = 255;
        }
    }
    if (!_cadl_gl_hdc) {
        static int32_t _cadl_headless_rough_tex = 20000;
        free(rgba);
        return ++_cadl_headless_rough_tex;
    }
    GLuint tid = 0;
    glGenTextures(1, &tid);
    glBindTexture(GL_TEXTURE_2D, tid);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_REPEAT);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_REPEAT);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, size, size, 0, GL_RGBA, GL_UNSIGNED_BYTE, rgba);
    glBindTexture(GL_TEXTURE_2D, 0);
    free(rgba);
    return (int32_t)tid;
}

static int32_t _cadl_pp_enabled = 0;
static float _cadl_pp_bloom_strength = 0.45f;
static float _cadl_pp_bloom_thresh = 0.78f;
static float _cadl_pp_vignette = 0.30f;
static GLuint _cadl_pp_fbo = 0;
static GLuint _cadl_pp_color_tex = 0;
static GLuint _cadl_pp_depth_tex = 0;
static int32_t _cadl_pp_w = 0;
static int32_t _cadl_pp_h = 0;
static int32_t _cadl_pp_prog = 0;
static int32_t _cadl_pp_fbo_ok = 0;
typedef GLenum (APIENTRY *_CADL_PFN_glCheckFramebufferStatus)(GLenum);
static _CADL_PFN_glCheckFramebufferStatus _cadl_glCheckFramebufferStatus = NULL;

static const char *_cadl_pp_vert_src =
    "#version 120\n"
    "varying vec2 v_uv;\n"
    "void main() {\n"
    "    v_uv = gl_MultiTexCoord0.st;\n"
    "    gl_Position = gl_Vertex;\n"
    "}\n";

static const char *_cadl_pp_frag_src =
    "#version 120\n"
    "uniform sampler2D u_scene;\n"
    "uniform vec3 u_texel;\n"
    "uniform float u_bloom_strength;\n"
    "uniform float u_bloom_thresh;\n"
    "uniform float u_vignette;\n"
    "varying vec2 v_uv;\n"
    "vec3 bright_sample(vec2 uv) {\n"
    "    vec3 c = texture2D(u_scene, clamp(uv, vec2(0.001), vec2(0.999))).rgb;\n"
    "    float lum = dot(c, vec3(0.2126, 0.7152, 0.0722));\n"
    "    float w = smoothstep(u_bloom_thresh, u_bloom_thresh + 0.25, lum);\n"
    "    return c * w;\n"
    "}\n"
    "void main() {\n"
    "    vec3 base = texture2D(u_scene, v_uv).rgb;\n"
    "    vec3 bloom = vec3(0.0);\n"
    "    if (u_bloom_strength > 0.001) {\n"
    "        vec2 t1 = u_texel.xy * 2.2;\n"
    "        vec2 t2 = u_texel.xy * 5.0;\n"
    "        bloom += bright_sample(v_uv) * 0.20;\n"
    "        bloom += bright_sample(v_uv + vec2( t1.x,  0.0)) * 0.10;\n"
    "        bloom += bright_sample(v_uv + vec2(-t1.x,  0.0)) * 0.10;\n"
    "        bloom += bright_sample(v_uv + vec2( 0.0,  t1.y)) * 0.10;\n"
    "        bloom += bright_sample(v_uv + vec2( 0.0, -t1.y)) * 0.10;\n"
    "        bloom += bright_sample(v_uv + vec2( t2.x,  t2.y)) * 0.08;\n"
    "        bloom += bright_sample(v_uv + vec2(-t2.x,  t2.y)) * 0.08;\n"
    "        bloom += bright_sample(v_uv + vec2( t2.x, -t2.y)) * 0.08;\n"
    "        bloom += bright_sample(v_uv + vec2(-t2.x, -t2.y)) * 0.08;\n"
    "        bloom += bright_sample(v_uv + vec2( t2.x * 1.4, 0.0)) * 0.04;\n"
    "        bloom += bright_sample(v_uv + vec2(-t2.x * 1.4, 0.0)) * 0.04;\n"
    "    }\n"
    "    vec3 col = base + bloom * u_bloom_strength;\n"
    "    if (u_vignette > 0.001) {\n"
    "        vec2 d = (v_uv - vec2(0.5)) * 2.0;\n"
    "        float vig = clamp(1.0 - dot(d, d) * u_vignette * 0.55, 0.15, 1.0);\n"
    "        col *= vig;\n"
    "    }\n"
    "    gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);\n"
    "}\n";

static void _cadl_pp_ensure_fbo(int32_t w, int32_t h) {
    _cadl_v73_load_ext();
    if (!_cadl_glGenFramebuffers || !_cadl_glBindFramebuffer || !_cadl_glFramebufferTexture2D) return;
    if (w < 16) w = 16;
    if (h < 16) h = 16;
    if (_cadl_pp_fbo && _cadl_pp_w == w && _cadl_pp_h == h) return;
    if (!_cadl_pp_fbo) _cadl_glGenFramebuffers(1, &_cadl_pp_fbo);
    if (!_cadl_pp_color_tex) glGenTextures(1, &_cadl_pp_color_tex);
    if (!_cadl_pp_depth_tex) glGenTextures(1, &_cadl_pp_depth_tex);

    glBindTexture(GL_TEXTURE_2D, _cadl_pp_color_tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, w, h, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);

    glBindTexture(GL_TEXTURE_2D, _cadl_pp_depth_tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_DEPTH_COMPONENT24, w, h, 0, GL_DEPTH_COMPONENT, GL_FLOAT, NULL);
    glBindTexture(GL_TEXTURE_2D, 0);

    _cadl_glBindFramebuffer(GL_FRAMEBUFFER, _cadl_pp_fbo);
    _cadl_glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, _cadl_pp_color_tex, 0);
    _cadl_glFramebufferTexture2D(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_TEXTURE_2D, _cadl_pp_depth_tex, 0);
    if (!_cadl_glCheckFramebufferStatus) {
        _cadl_glCheckFramebufferStatus = (_CADL_PFN_glCheckFramebufferStatus)(void *)wglGetProcAddress("glCheckFramebufferStatus");
    }
    _cadl_pp_fbo_ok = _cadl_glCheckFramebufferStatus ? (_cadl_glCheckFramebufferStatus(GL_FRAMEBUFFER) == 0x8CD5) : 1;
    _cadl_glBindFramebuffer(GL_FRAMEBUFFER, 0);

    if (_cadl_pp_prog <= 0) {
        _cadl_pp_prog = gl_shader_new(_cadl_pp_vert_src, _cadl_pp_frag_src);
    }
    _cadl_pp_w = w;
    _cadl_pp_h = h;
}

static void gl_post_enable(float bloom_strength, float bloom_threshold, float vignette) {
    _cadl_pp_bloom_strength = bloom_strength;
    _cadl_pp_bloom_thresh = bloom_threshold;
    _cadl_pp_vignette = vignette;
    _cadl_pp_enabled = 1;
}

static void gl_post_disable(void) {
    _cadl_pp_enabled = 0;
}
// Phase 4 (v8.8.0): Anchored HUD Widgets (Health Bars, Crosshair, Minimap, Crisp Scaled Text)
static inline float gl_hud_anchor_x(int32_t anchor, float ox) {
    float w = (float)(_cadl_gl_w > 0 ? _cadl_gl_w : 1280);
    int32_t col = anchor % 3;
    if (col == 1) return w * 0.5f + ox;
    if (col == 2) return w + ox;
    return ox;
}
static inline float gl_hud_anchor_y(int32_t anchor, float oy) {
    float h = (float)(_cadl_gl_h > 0 ? _cadl_gl_h : 720);
    int32_t row = anchor / 3;
    if (row == 1) return h * 0.5f + oy;
    if (row == 2) return h + oy;
    return oy;
}
static void gl_hud_text_anchored(int32_t anchor, float ox, float oy, float scale, int32_t rgb, const char *text) {
    if (!text || scale <= 0.0f) return;
    float x = floorf(gl_hud_anchor_x(anchor, ox));
    float y = floorf(gl_hud_anchor_y(anchor, oy));
    gl_text(text, x + 1.0f, y + 1.0f, scale, 0x0A0E14);
    gl_text(text, x, y, scale, rgb);
}
static void gl_hud_bar(int32_t anchor, float ox, float oy, float w, float h, float value, float max_val, int32_t fill_rgb, int32_t bg_rgb, const char *label) {
    float x = floorf(gl_hud_anchor_x(anchor, ox));
    float y = floorf(gl_hud_anchor_y(anchor, oy));
    float ratio = max_val > 1e-5f ? clamp_f32(value / max_val, 0.0f, 1.0f) : 0.0f;
    glDisable(GL_CULL_FACE);
    gl_rect2d(x - 2.0f, y - 2.0f, w + 4.0f, h + 4.0f, 0x0C1018);
    gl_rect2d(x, y, w, h, bg_rgb);
    float fw = w * ratio;
    if (fw > 0.5f) {
        gl_rect2d(x, y, fw, h, fill_rgb);
        // Subtle top highlight strip
        int32_t r = ((fill_rgb >> 16) & 255) + 45; if (r > 255) r = 255;
        int32_t g = ((fill_rgb >> 8) & 255) + 45; if (g > 255) g = 255;
        int32_t b = (fill_rgb & 255) + 45; if (b > 255) b = 255;
        gl_rect2d(x, y, fw, h > 6.0f ? 3.0f : 1.0f, (r << 16) | (g << 8) | b);
    }
    if (label && label[0]) {
        float sc = h >= 20.0f ? 2.0f : 1.5f;
        float ty = floorf(y + (h - 7.0f * sc) * 0.5f);
        gl_text(label, x + 7.0f, ty + 1.0f, sc, 0x080A0E);
        gl_text(label, x + 6.0f, ty, sc, 0xFFFFFF);
    }
}
static void gl_hud_crosshair(float size, float gap, float thickness, int32_t rgb) {
    float cx = floorf((float)(_cadl_gl_w > 0 ? _cadl_gl_w : 1280) * 0.5f);
    float cy = floorf((float)(_cadl_gl_h > 0 ? _cadl_gl_h : 720) * 0.5f);
    float ht = thickness * 0.5f;
    glDisable(GL_CULL_FACE);
    gl_rect2d(cx - gap - size, cy - ht, size, thickness, rgb);
    gl_rect2d(cx + gap, cy - ht, size, thickness, rgb);
    gl_rect2d(cx - ht, cy - gap - size, thickness, size, rgb);
    gl_rect2d(cx - ht, cy + gap, thickness, size, rgb);
    gl_rect2d(cx - ht, cy - ht, thickness, thickness, rgb);
}
static float _cadl_mm_cx = 0.0f, _cadl_mm_cy = 0.0f, _cadl_mm_half = 60.0f;
static float _cadl_mm_wrad = 30.0f, _cadl_mm_px = 0.0f, _cadl_mm_pz = 0.0f;
static void gl_hud_minimap_begin(int32_t anchor, float ox, float oy, float size, float world_radius, float player_x, float player_z, float player_yaw) {
    float x = floorf(gl_hud_anchor_x(anchor, ox));
    float y = floorf(gl_hud_anchor_y(anchor, oy));
    _cadl_mm_cx = x + size * 0.5f;
    _cadl_mm_cy = y + size * 0.5f;
    _cadl_mm_half = size * 0.5f - 6.0f;
    _cadl_mm_wrad = world_radius > 1.0f ? world_radius : 30.0f;
    _cadl_mm_px = player_x;
    _cadl_mm_pz = player_z;
    glDisable(GL_CULL_FACE);
    gl_rect2d(x - 2.0f, y - 2.0f, size + 4.0f, size + 4.0f, 0x3A4A64);
    gl_rect2d(x, y, size, size, 0x101824);
    // Subtle crosshair grid lines
    gl_rect2d(_cadl_mm_cx - 0.5f, y + 4.0f, 1.0f, size - 8.0f, 0x1E2D42);
    gl_rect2d(x + 4.0f, _cadl_mm_cy - 0.5f, size - 8.0f, 1.0f, 0x1E2D42);
    // Player directional triangle
    float rad = player_yaw * 0.01745329f;
    float fx = sinf(rad), fz = -cosf(rad);
    float rx = cosf(rad), rz = sinf(rad);
    _cadl_gl_color_rgb(0x44FF88);
    glBegin(GL_TRIANGLES);
      glVertex2f(_cadl_mm_cx + fx * 7.0f, _cadl_mm_cy + fz * 7.0f);
      glVertex2f(_cadl_mm_cx - fx * 5.0f - rx * 4.5f, _cadl_mm_cy - fz * 5.0f - rz * 4.5f);
      glVertex2f(_cadl_mm_cx - fx * 5.0f + rx * 4.5f, _cadl_mm_cy - fz * 5.0f + rz * 4.5f);
    glEnd();
}
static void gl_hud_minimap_blip(float world_x, float world_z, int32_t rgb, float blip_size) {
    float dx = (world_x - _cadl_mm_px) / _cadl_mm_wrad;
    float dz = (world_z - _cadl_mm_pz) / _cadl_mm_wrad;
    dx = clamp_f32(dx, -1.0f, 1.0f);
    dz = clamp_f32(dz, -1.0f, 1.0f);
    float bx = _cadl_mm_cx + dx * _cadl_mm_half;
    float by = _cadl_mm_cy + dz * _cadl_mm_half;
    float hs = blip_size * 0.5f;
    gl_rect2d(bx - hs, by - hs, blip_size, blip_size, rgb);
}


static void _cadl_pp_begin_pass(void) {
    if (!_cadl_pp_enabled) return;
    _cadl_pp_ensure_fbo(_cadl_gl_w > 0 ? _cadl_gl_w : 800, _cadl_gl_h > 0 ? _cadl_gl_h : 600);
    if (_cadl_pp_fbo && _cadl_pp_fbo_ok && _cadl_pp_prog > 0 && _cadl_glBindFramebuffer) {
        _cadl_glBindFramebuffer(GL_FRAMEBUFFER, _cadl_pp_fbo);
        glViewport(0, 0, _cadl_pp_w, _cadl_pp_h);
    }
}

static void _cadl_pp_end_pass(void) {
    if (!_cadl_pp_enabled || !_cadl_pp_fbo || !_cadl_pp_fbo_ok || _cadl_pp_prog <= 0 || !_cadl_glBindFramebuffer) {
        if (_cadl_glBindFramebuffer) _cadl_glBindFramebuffer(GL_FRAMEBUFFER, 0);
        return;
    }
    _cadl_glBindFramebuffer(GL_FRAMEBUFFER, 0);
    glViewport(0, 0, _cadl_gl_w > 0 ? _cadl_gl_w : _cadl_pp_w, _cadl_gl_h > 0 ? _cadl_gl_h : _cadl_pp_h);
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_CULL_FACE);
    glDisable(GL_LIGHTING);
    glDisable(GL_BLEND);
    glDepthMask(GL_FALSE);
    glColor4f(1.0f, 1.0f, 1.0f, 1.0f);
    gl_shader_use(_cadl_pp_prog);
    if (_cadl_glActiveTexture) _cadl_glActiveTexture(GL_TEXTURE0);
    glEnable(GL_TEXTURE_2D);
    glBindTexture(GL_TEXTURE_2D, _cadl_pp_color_tex);
    gl_shader_i32(_cadl_pp_prog, "u_scene", 0);
    gl_shader_vec3(_cadl_pp_prog, "u_texel", 1.0f / (float)_cadl_pp_w, 1.0f / (float)_cadl_pp_h, 0.0f);
    gl_shader_f32(_cadl_pp_prog, "u_bloom_strength", _cadl_pp_bloom_strength);
    gl_shader_f32(_cadl_pp_prog, "u_bloom_thresh", _cadl_pp_bloom_thresh);
    gl_shader_f32(_cadl_pp_prog, "u_vignette", _cadl_pp_vignette);
    glBegin(GL_QUADS);
      glTexCoord2f(0.0f, 0.0f); glVertex2f(-1.0f, -1.0f);
      glTexCoord2f(1.0f, 0.0f); glVertex2f( 1.0f, -1.0f);
      glTexCoord2f(1.0f, 1.0f); glVertex2f( 1.0f,  1.0f);
      glTexCoord2f(0.0f, 1.0f); glVertex2f(-1.0f,  1.0f);
    glEnd();
    gl_shader_use(0);
    glBindTexture(GL_TEXTURE_2D, 0);
    glDisable(GL_TEXTURE_2D);
    glDepthMask(GL_TRUE);
    glEnable(GL_CULL_FACE);
    glEnable(GL_DEPTH_TEST);
}

static void gl_pbr_material(int32_t id, float metallic, float roughness, float ao, float shadow_strength) {
    gl_shader_f32(id, "u_metallic", metallic);
    gl_shader_f32(id, "u_roughness", roughness);
    gl_shader_f32(id, "u_ao", ao);
    gl_shader_f32(id, "u_shadow_strength", shadow_strength);
}

static int32_t gl_shader_load_files(const char *vert_path, const char *frag_path) {
    char *vs = _cadl_read_text_file(vert_path);
    char *fs = _cadl_read_text_file(frag_path);
    if (!vs || !fs) {
        fprintf(stderr, "[CADL HotReload] Failed to read shader files: %s / %s\n",
                vert_path ? vert_path : "(null)", frag_path ? frag_path : "(null)");
        free(vs); free(fs);
        return 0;
    }
    int32_t id = gl_shader_new(vs, fs);
    free(vs); free(fs);
    if (id > 0) {
        for (int32_t i = 0; i < _CADL_MAX_HOT_SHADERS; i++) {
            if (!_cadl_hot_shaders[i].active) {
                _cadl_hot_shaders[i].active = 1;
                _cadl_hot_shaders[i].orig_prog = (GLuint)id;
                _cadl_hot_shaders[i].cur_prog = (GLuint)id;
                strncpy(_cadl_hot_shaders[i].vert_path, vert_path, 511);
                strncpy(_cadl_hot_shaders[i].frag_path, frag_path, 511);
                _cadl_hot_shaders[i].vert_mtime = gl_file_mtime(vert_path);
                _cadl_hot_shaders[i].frag_mtime = gl_file_mtime(frag_path);
                break;
            }
        }
    }
    return id;
}

static GLuint _cadl_resolve_hot_prog(int32_t id) {
    if (id <= 0) return 0;
    for (int32_t i = 0; i < _CADL_MAX_HOT_SHADERS; i++) {
        if (_cadl_hot_shaders[i].active && _cadl_hot_shaders[i].orig_prog == (GLuint)id) {
            return _cadl_hot_shaders[i].cur_prog;
        }
    }
    return (GLuint)id;
}

static bool gl_shader_reload(int32_t id) {
    if (id <= 0) return false;
    _CadlHotShader *hs = NULL;
    for (int32_t i = 0; i < _CADL_MAX_HOT_SHADERS; i++) {
        if (_cadl_hot_shaders[i].active && _cadl_hot_shaders[i].orig_prog == (GLuint)id) {
            hs = &_cadl_hot_shaders[i];
            break;
        }
    }
    if (!hs) return false;
    int64_t vm = gl_file_mtime(hs->vert_path);
    int64_t fm = gl_file_mtime(hs->frag_path);
    if (vm == hs->vert_mtime && fm == hs->frag_mtime) return false;
    hs->vert_mtime = vm;
    hs->frag_mtime = fm;
    char *vs = _cadl_read_text_file(hs->vert_path);
    char *fs = _cadl_read_text_file(hs->frag_path);
    if (!vs || !fs) { free(vs); free(fs); return false; }
    int32_t new_id = gl_shader_new(vs, fs);
    free(vs); free(fs);
    if (new_id > 0) {
        if (_cadl_glDeleteProgram && hs->cur_prog) _cadl_glDeleteProgram(hs->cur_prog);
        hs->cur_prog = (GLuint)new_id;
        printf("[CADL HotReload] Reloaded shader #%d (%s, %s)\n", id, hs->vert_path, hs->frag_path);
        return true;
    }
    fprintf(stderr, "[CADL HotReload] Compile failed; keeping previous shader #%d alive.\n", id);
    return false;
}

static bool gl_tex_reload(int32_t tex_id, const char *path) {
    if (tex_id <= 0 || tex_id >= 256 || !path || !*path) return false;
    int64_t m = gl_file_mtime(path);
    if (m == 0 || m == _cadl_hot_tex_mtime[tex_id]) return false;
    _cadl_hot_tex_mtime[tex_id] = m;
    int32_t tmp = gl_tex_load(path);
    if (tmp > 0) {
        printf("[CADL HotReload] Reloaded texture #%d from %s\n", tex_id, path);
        return true;
    }
    return false;
}

static inline void gl_hud_end(void) {
    glPopMatrix();
    glMatrixMode(GL_PROJECTION);
    glPopMatrix();
    glMatrixMode(GL_MODELVIEW);
    glEnable(GL_LIGHTING);
    glEnable(GL_DEPTH_TEST);
}
#else
static int32_t _cadl_gl_headless_frames = 0;
static int32_t _cadl_gl_headless_meshes[256];
static int32_t _cadl_gl_headless_mesh_count = 0;
static int32_t _cadl_gl_headless_tex_count = 0;
static int32_t _cadl_gl_headless_shader_count = 0;
static void gl_open(const char *title, int32_t w, int32_t h) {
    _cadl_gl_title = title ? title : "CADL 3D";
    _cadl_gl_w = w; _cadl_gl_h = h;
    _cadl_gl_open = true; _cadl_gl_headless_frames = 0;
    printf("[CADL GL3D headless verify] Opened virtual %dx%d OpenGL 3D window: %s\n", w, h, _cadl_gl_title);
}
static bool gl_running(void) { return _cadl_gl_open && _cadl_gl_headless_frames < 5; }
static inline void gl_begin(float r, float g, float b) { (void)r; (void)g; (void)b; }
static inline void gl_end(void) { _cadl_gl_headless_frames++; }
static float _cadl_cam_eye[3] = {0.0f, 0.0f, 0.0f};
static float _cadl_cam_fwd[3] = {0.0f, 0.0f, -1.0f};
static float _cadl_cam_right[3] = {1.0f, 0.0f, 0.0f};
static float _cadl_cam_up[3] = {0.0f, 1.0f, 0.0f};
static float _cadl_cam_tan_half_fov = 0.57735f;
static float _cadl_cam_aspect = 1.77778f;
static inline void gl_camera(float fov, float ex, float ey, float ez, float tx, float ty, float tz) {
    float fx = tx - ex, fy = ty - ey, fz = tz - ez;
    float fl = sqrtf(fx*fx + fy*fy + fz*fz);
    if (fl < 1e-6f) fl = 1.0f;
    fx /= fl; fy /= fl; fz /= fl;
    float sx = -fz, sy = 0.0f, sz = fx;
    float sl = sqrtf(sx*sx + sz*sz);
    if (sl < 1e-6f) { sx = 1.0f; sz = 0.0f; sl = 1.0f; }
    sx /= sl; sz /= sl;
    float ux = sy*fz - sz*fy, uy = sz*fx - sx*fz, uz = sx*fy - sy*fx;
    _cadl_cam_eye[0] = ex; _cadl_cam_eye[1] = ey; _cadl_cam_eye[2] = ez;
    _cadl_cam_fwd[0] = fx; _cadl_cam_fwd[1] = fy; _cadl_cam_fwd[2] = fz;
    _cadl_cam_right[0] = sx; _cadl_cam_right[1] = sy; _cadl_cam_right[2] = sz;
    _cadl_cam_up[0] = ux; _cadl_cam_up[1] = uy; _cadl_cam_up[2] = uz;
    _cadl_cam_tan_half_fov = tanf(fov * 0.5f * 3.14159265f / 180.0f);
    _cadl_cam_aspect = 1.77778f;
}
static inline void gl_light(float dx, float dy, float dz) { (void)dx;(void)dy;(void)dz; }
static inline void gl_cube(float x, float y, float z, float sx, float sy, float sz, float rx, float ry, float rz, int32_t rgb) { (void)x;(void)y;(void)z;(void)sx;(void)sy;(void)sz;(void)rx;(void)ry;(void)rz;(void)rgb; }
static inline void gl_pyramid(float x, float y, float z, float size, float rot_y, int32_t rgb) { (void)x;(void)y;(void)z;(void)size;(void)rot_y;(void)rgb; }
static inline void gl_sphere(float x, float y, float z, float rad, int32_t rgb) { (void)x;(void)y;(void)z;(void)rad;(void)rgb; }
static inline void gl_grid(int32_t half_n, float step, float y, int32_t rgb) { (void)half_n;(void)step;(void)y;(void)rgb; }
static inline void gl_line3d(float x1, float y1, float z1, float x2, float y2, float z2, int32_t rgb) { (void)x1;(void)y1;(void)z1;(void)x2;(void)y2;(void)z2;(void)rgb; }
static inline void gl_mouse_lock(bool locked) { _cadl_gl_mouse_locked = locked; }
static inline bool gl_mouse_locked(void) { return _cadl_gl_mouse_locked; }
static inline float gl_mouse_dx(void) { return 0.0f; }
static inline float gl_mouse_dy(void) { return 0.0f; }
static inline int32_t gl_tex_load(const char *path) { (void)path; return ++_cadl_gl_headless_tex_count; }
static inline int32_t gl_tex_checker(int32_t size, int32_t rgb1, int32_t rgb2) { (void)size;(void)rgb1;(void)rgb2; return ++_cadl_gl_headless_tex_count; }
static inline void gl_tex_bind(int32_t tex_id) { (void)tex_id; }
static inline void gl_tex_cube(float x, float y, float z, float sx, float sy, float sz, float rx, float ry, float rz, int32_t tex_id) { (void)x;(void)y;(void)z;(void)sx;(void)sy;(void)sz;(void)rx;(void)ry;(void)rz;(void)tex_id; }
static inline int32_t gl_mesh_load_obj(const char *path) {
    if (_cadl_gl_headless_mesh_count >= 255) return 0;
    float *verts = NULL;
    int32_t vcount = 0;
    if (!_cadl_obj_parse_file(path, &verts, &vcount)) return 0;
    free(verts);
    int32_t id = ++_cadl_gl_headless_mesh_count;
    _cadl_gl_headless_meshes[id] = vcount;
    printf("[CADL GL3D headless verify] Parsed OBJ '%s' -> %d triangles (%d vertices)\n", path, vcount / 3, vcount);
    return id;
}
static inline int32_t gl_mesh_tris(int32_t id) {
    if (id <= 0 || id > _cadl_gl_headless_mesh_count) return 0;
    return _cadl_gl_headless_meshes[id] / 3;
}
static inline void gl_mesh_draw(int32_t id, float x, float y, float z, float scale, float rx, float ry, float rz, int32_t rgb, int32_t tex_id) { (void)id;(void)x;(void)y;(void)z;(void)scale;(void)rx;(void)ry;(void)rz;(void)rgb;(void)tex_id; }
static inline int32_t gl_shader_new(const char *vert_src, const char *frag_src) {
    if (!vert_src || !frag_src) return 0;
    int32_t id = ++_cadl_gl_headless_shader_count;
    printf("[CADL GL3D headless verify] Registered GLSL shader program #%d (%zu + %zu bytes)\n", id, strlen(vert_src), strlen(frag_src));
    return id;
}
static inline void gl_shader_use(int32_t id) { (void)id; }
static inline void gl_shader_f32(int32_t id, const char *name, float val) { (void)id;(void)name;(void)val; }
static inline void gl_shader_vec3(int32_t id, const char *name, float x, float y, float z) { (void)id;(void)name;(void)x;(void)y;(void)z; }
static inline void gl_shader_i32(int32_t id, const char *name, int32_t val) { (void)id;(void)name;(void)val; }
static inline void gl_hud_begin(void) {}
static inline void gl_rect2d(float x, float y, float w, float h, int32_t rgb) { (void)x;(void)y;(void)w;(void)h;(void)rgb; }
static inline void gl_text(const char *text, float x, float y, float scale, int32_t rgb) { (void)text;(void)x;(void)y;(void)scale;(void)rgb; }
static inline void gl_text3d(const char *text, float x, float y, float z, float scale, int32_t rgb) { (void)text;(void)x;(void)y;(void)z;(void)scale;(void)rgb; }
static inline float gl_fps(void) { return 144.0f; }
#include <sys/stat.h>
static int32_t _cadl_hl_shadow_res = 0;
static int64_t _cadl_hl_vert_mt[64];
static int64_t _cadl_hl_frag_mt[64];
static char _cadl_hl_vert_p[64][256];
static char _cadl_hl_frag_p[64][256];
static inline int64_t gl_file_mtime(const char *path) {
    if (!path || !*path) return 0;
    struct stat st;
    if (stat(path, &st) != 0) return 0;
    return (int64_t)st.st_mtime;
}
static inline bool gl_shadow_init(int32_t res) {
    _cadl_hl_shadow_res = res;
    printf("[CADL GL3D headless verify] Initialized %dx%d depth shadow FBO\n", res, res);
    return true;
}
static inline void gl_shadow_begin(float lx, float ly, float lz, float tx, float ty, float tz, float ortho_size) { (void)lx;(void)ly;(void)lz;(void)tx;(void)ty;(void)tz;(void)ortho_size; }
static inline void gl_shadow_end(void) {}
static inline int32_t gl_shadow_tex(void) { return _cadl_hl_shadow_res > 0 ? 1 : 0; }
static inline int32_t gl_pbr_init(void) {
    int32_t id = ++_cadl_gl_headless_shader_count;
    printf("[CADL GL3D headless verify] Compiled built-in PBR-Lite (Cook-Torrance/GGX + 3x3 PCF shadow) shader #%d\n", id);
    return id;
}
static inline void gl_pbr_use(int32_t id, float cx, float cy, float cz, float lx, float ly, float lz) { (void)id;(void)cx;(void)cy;(void)cz;(void)lx;(void)ly;(void)lz; }
static inline void gl_pbr_material(int32_t id, float metallic, float roughness, float ao, float shadow_strength) { (void)id;(void)metallic;(void)roughness;(void)ao;(void)shadow_strength; }
static inline void gl_particles_draw(void) {}
static inline int32_t gl_shader_load_files(const char *vert_path, const char *frag_path) {
    FILE *vf = fopen(vert_path, "rb"), *ff = fopen(frag_path, "rb");
    if (!vf || !ff) { if (vf) fclose(vf); if (ff) fclose(ff); return 0; }
    fclose(vf); fclose(ff);
    int32_t id = ++_cadl_gl_headless_shader_count;
    if (id < 64) {
        strncpy(_cadl_hl_vert_p[id], vert_path, 255);
        strncpy(_cadl_hl_frag_p[id], frag_path, 255);
        _cadl_hl_vert_mt[id] = gl_file_mtime(vert_path);
        _cadl_hl_frag_mt[id] = gl_file_mtime(frag_path);
    }
    printf("[CADL GL3D headless verify] Loaded hot-reload shader #%d (%s, %s)\n", id, vert_path, frag_path);
    return id;
}
static inline bool gl_shader_reload(int32_t id) {
    if (id <= 0 || id >= 64 || !_cadl_hl_vert_p[id][0]) return false;
    int64_t vm = gl_file_mtime(_cadl_hl_vert_p[id]);
    int64_t fm = gl_file_mtime(_cadl_hl_frag_p[id]);
    if (vm == _cadl_hl_vert_mt[id] && fm == _cadl_hl_frag_mt[id]) return false;
    _cadl_hl_vert_mt[id] = vm;
    _cadl_hl_frag_mt[id] = fm;
    printf("[CADL GL3D headless verify] Hot-reloaded shader #%d!\n", id);
    return true;
}
static inline bool gl_tex_reload(int32_t tex_id, const char *path) { (void)tex_id; (void)path; return false; }
static inline void gl_hud_end(void) {}
static inline float gl_cam_forward_x(void) { return _cadl_cam_fwd[0]; }
static inline float gl_cam_forward_y(void) { return _cadl_cam_fwd[1]; }
static inline float gl_cam_forward_z(void) { return _cadl_cam_fwd[2]; }
static inline bool gl_in_view(float x, float y, float z, float radius) {
    float dx = x - _cadl_cam_eye[0], dy = y - _cadl_cam_eye[1], dz = z - _cadl_cam_eye[2];
    float vz = dx * _cadl_cam_fwd[0] + dy * _cadl_cam_fwd[1] + dz * _cadl_cam_fwd[2];
    if (vz + radius < 0.05f || vz - radius > 500.0f) return false;
    float vx = dx * _cadl_cam_right[0] + dy * _cadl_cam_right[1] + dz * _cadl_cam_right[2];
    float vy = dx * _cadl_cam_up[0] + dy * _cadl_cam_up[1] + dz * _cadl_cam_up[2];
    float half_h = vz * _cadl_cam_tan_half_fov + radius;
    float half_w = half_h * _cadl_cam_aspect;
    return (fabsf(vy) <= half_h) && (fabsf(vx) <= half_w);
}
static inline void gl_fog(bool enabled, int32_t color, float start, float end) { (void)enabled;(void)color;(void)start;(void)end; }
static inline void gl_sky_gradient(int32_t top_col, int32_t horiz_col, int32_t bot_col) { (void)top_col;(void)horiz_col;(void)bot_col; }
static inline void gl_wire_box(float cx, float cy, float cz, float sx, float sy, float sz, int32_t rgb) { (void)cx;(void)cy;(void)cz;(void)sx;(void)sy;(void)sz;(void)rgb; }
static inline void gl_wire_sphere(float cx, float cy, float cz, float r, int32_t rgb) { (void)cx;(void)cy;(void)cz;(void)r;(void)rgb; }
static inline void gl_axes3d(float x, float y, float z, float size) { (void)x;(void)y;(void)z;(void)size; }
static inline void gl_billboard(float x, float y, float z, float w, float h, int32_t tex_id, int32_t rgb) { (void)x;(void)y;(void)z;(void)w;(void)h;(void)tex_id;(void)rgb; }
static inline float _cadl_hash2d(int32_t ix, int32_t iz) {
    uint32_t n = (uint32_t)ix * 374761393u + (uint32_t)iz * 668265263u;
    n = (n ^ (n >> 13)) * 1274126177u;
    return (float)((n ^ (n >> 16)) & 0xFFFFu) / 65535.0f;
}
static inline float _cadl_vnoise2d(float x, float z) {
    int32_t ix = (int32_t)floorf(x), iz = (int32_t)floorf(z);
    float fx = x - (float)ix, fz = z - (float)iz;
    float ux = fx * fx * (3.0f - 2.0f * fx);
    float uz = fz * fz * (3.0f - 2.0f * fz);
    float a = _cadl_hash2d(ix, iz), b = _cadl_hash2d(ix + 1, iz);
    float c = _cadl_hash2d(ix, iz + 1), d = _cadl_hash2d(ix + 1, iz + 1);
    return (a + (b - a) * ux) + ((c + (d - c) * ux) - (a + (b - a) * ux)) * uz;
}
static inline float gl_terrain_height(float x, float z, float scale, float amp) {
    float sc = scale > 0.0001f ? scale : 0.05f;
    float h = 0.55f * _cadl_vnoise2d(x * sc, z * sc)
            + 0.30f * _cadl_vnoise2d(x * sc * 2.03f + 17.1f, z * sc * 2.03f + 9.4f)
            + 0.15f * _cadl_vnoise2d(x * sc * 4.11f + 31.7f, z * sc * 4.11f + 23.2f);
    return (h - 0.5f) * 2.0f * amp;
}
static inline void gl_terrain_draw(float cx, float cz, float size, int32_t segs, float scale, float amp, int32_t col_low, int32_t col_high) { (void)cx;(void)cz;(void)size;(void)segs;(void)scale;(void)amp;(void)col_low;(void)col_high; }
static inline void gl_tex_bind_normal(int32_t tex_id) { (void)tex_id; }
static inline void gl_tex_bind_roughness(int32_t tex_id) { (void)tex_id; }
static inline int32_t gl_tex_gen_brick_normal(int32_t size) { (void)size; return 1; }
static inline int32_t gl_tex_gen_noise_roughness(int32_t size, float min_r, float max_r) { (void)size;(void)min_r;(void)max_r; return 2; }
static inline void gl_post_enable(float bloom_strength, float bloom_threshold, float vignette) { (void)bloom_strength;(void)bloom_threshold;(void)vignette; }
static inline void gl_post_disable(void) {}
static inline float gl_hud_anchor_x(int32_t anchor, float ox) {
    int32_t col = anchor % 3;
    return (col == 1 ? 640.0f : (col == 2 ? 1280.0f : 0.0f)) + ox;
}
static inline float gl_hud_anchor_y(int32_t anchor, float oy) {
    int32_t row = anchor / 3;
    return (row == 1 ? 360.0f : (row == 2 ? 720.0f : 0.0f)) + oy;
}
static inline void gl_hud_bar(int32_t a, float ox, float oy, float w, float h, float v, float m, int32_t f, int32_t b, const char *l) { (void)a;(void)ox;(void)oy;(void)w;(void)h;(void)v;(void)m;(void)f;(void)b;(void)l; }
static inline void gl_hud_crosshair(float s, float g, float t, int32_t c) { (void)s;(void)g;(void)t;(void)c; }
static inline void gl_hud_minimap_begin(int32_t a, float ox, float oy, float s, float r, float px, float pz, float py) { (void)a;(void)ox;(void)oy;(void)s;(void)r;(void)px;(void)pz;(void)py; }
static inline void gl_hud_minimap_blip(float wx, float wz, int32_t c, float s) { (void)wx;(void)wz;(void)c;(void)s; }
static inline void gl_hud_text_anchored(int32_t a, float ox, float oy, float s, int32_t c, const char *t) { (void)a;(void)ox;(void)oy;(void)s;(void)c;(void)t; }
#endif

// =====================================================================
// Phase 3 (v8.8.0): 3D Capsule Character Controller (AABB + Terrain Slide)
// =====================================================================
typedef struct {
    bool active;
    float x, y, z;
    float vy;
    float radius;
    float height;
    float gravity;
    bool grounded;
} _CadlCharCtrl;

typedef struct {
    float min_x, min_y, min_z;
    float max_x, max_y, max_z;
} _CadlCharAabb;

#define _CADL_MAX_CHARS 64
#define _CADL_MAX_CHAR_AABBS 256
static _CadlCharCtrl _cadl_chars[_CADL_MAX_CHARS];
static int32_t _cadl_char_count = 0;
static _CadlCharAabb _cadl_char_aabbs[_CADL_MAX_CHAR_AABBS];
static int32_t _cadl_char_aabb_count = 0;
static bool _cadl_char_terrain_en = false;
static float _cadl_char_terrain_scale = 0.05f;
static float _cadl_char_terrain_amp = 2.0f;

static int32_t gl_char_create(float x, float y, float z, float radius, float height) {
    if (_cadl_char_count >= _CADL_MAX_CHARS) return 0;
    int32_t id = ++_cadl_char_count;
    _CadlCharCtrl *c = &_cadl_chars[id - 1];
    c->active = true;
    c->x = x; c->y = y; c->z = z;
    c->vy = 0.0f;
    c->radius = radius > 0.05f ? radius : 0.35f;
    c->height = height > 0.2f ? height : 1.8f;
    c->gravity = -24.0f;
    c->grounded = false;
    return id;
}

static void gl_char_set_pos(int32_t id, float x, float y, float z) {
    if (id <= 0 || id > _cadl_char_count) return;
    _CadlCharCtrl *c = &_cadl_chars[id - 1];
    c->x = x; c->y = y; c->z = z; c->vy = 0.0f;
}

static void gl_char_set_gravity(int32_t id, float gravity) {
    if (id <= 0 || id > _cadl_char_count) return;
    _cadl_chars[id - 1].gravity = gravity;
}

static bool gl_char_jump(int32_t id, float speed) {
    if (id <= 0 || id > _cadl_char_count) return false;
    _CadlCharCtrl *c = &_cadl_chars[id - 1];
    if (!c->grounded) return false;
    c->vy = speed;
    c->grounded = false;
    return true;
}

static void gl_char_clear_colliders(void) {
    _cadl_char_aabb_count = 0;
}

static void gl_char_add_aabb(float min_x, float min_y, float min_z, float max_x, float max_y, float max_z) {
    if (_cadl_char_aabb_count >= _CADL_MAX_CHAR_AABBS) return;
    _CadlCharAabb *b = &_cadl_char_aabbs[_cadl_char_aabb_count++];
    b->min_x = min_x < max_x ? min_x : max_x;
    b->max_x = min_x < max_x ? max_x : min_x;
    b->min_y = min_y < max_y ? min_y : max_y;
    b->max_y = min_y < max_y ? max_y : min_y;
    b->min_z = min_z < max_z ? min_z : max_z;
    b->max_z = min_z < max_z ? max_z : min_z;
}

static void gl_char_set_terrain(bool enabled, float scale, float amp) {
    _cadl_char_terrain_en = enabled;
    _cadl_char_terrain_scale = scale > 0.0001f ? scale : 0.05f;
    _cadl_char_terrain_amp = amp;
}

static void gl_char_move(int32_t id, float wish_vx, float wish_vz, float dt) {
    if (id <= 0 || id > _cadl_char_count) return;
    _CadlCharCtrl *c = &_cadl_chars[id - 1];
    if (dt <= 0.0f) return;
    if (dt > 0.05f) dt = 0.05f;

    float prev_y = c->y;
    c->vy += c->gravity * dt;
    c->y += c->vy * dt;
    c->grounded = false;

    // 1. Vertical AABB floor / ceiling resolution
    for (int32_t i = 0; i < _cadl_char_aabb_count; i++) {
        _CadlCharAabb b = _cadl_char_aabbs[i];
        float cx = clamp_f32(c->x, b.min_x, b.max_x);
        float cz = clamp_f32(c->z, b.min_z, b.max_z);
        float dx = c->x - cx, dz = c->z - cz;
        if (dx * dx + dz * dz < c->radius * c->radius - 1e-5f) {
            if (c->vy <= 0.0f && prev_y >= b.max_y - 0.12f && c->y <= b.max_y) {
                c->y = b.max_y;
                c->vy = 0.0f;
                c->grounded = true;
            } else if (c->vy > 0.0f && (prev_y + c->height) <= b.min_y + 0.12f && (c->y + c->height) >= b.min_y) {
                c->y = b.min_y - c->height;
                c->vy = 0.0f;
            }
        }
    }

    // 2. Horizontal movement + capsule-vs-AABB radial sliding (3 solver iterations)
    c->x += wish_vx * dt;
    c->z += wish_vz * dt;
    for (int32_t iter = 0; iter < 3; iter++) {
        for (int32_t i = 0; i < _cadl_char_aabb_count; i++) {
            _CadlCharAabb b = _cadl_char_aabbs[i];
            if (c->y + 0.02f >= b.max_y || c->y + c->height <= b.min_y) continue;
            float cx = clamp_f32(c->x, b.min_x, b.max_x);
            float cz = clamp_f32(c->z, b.min_z, b.max_z);
            float dx = c->x - cx, dz = c->z - cz;
            float d2 = dx * dx + dz * dz;
            if (d2 < c->radius * c->radius) {
                float step_h = b.max_y - c->y;
                if (c->grounded && step_h > 0.0f && step_h <= 0.45f) {
                    c->y = b.max_y;
                    c->vy = 0.0f;
                    continue;
                }
                if (d2 > 1e-8f) {
                    float d = sqrtf(d2);
                    float push = c->radius - d;
                    c->x += (dx / d) * push;
                    c->z += (dz / d) * push;
                } else {
                    float pen_l = fabsf(c->x - b.min_x);
                    float pen_r = fabsf(b.max_x - c->x);
                    float pen_b = fabsf(c->z - b.min_z);
                    float pen_f = fabsf(b.max_z - c->z);
                    float m = pen_l;
                    if (pen_r < m) m = pen_r;
                    if (pen_b < m) m = pen_b;
                    if (pen_f < m) m = pen_f;
                    if (m == pen_l) c->x = b.min_x - c->radius;
                    else if (m == pen_r) c->x = b.max_x + c->radius;
                    else if (m == pen_b) c->z = b.min_z - c->radius;
                    else c->z = b.max_z + c->radius;
                }
            }
        }
    }

    // 3. Terrain height floor & slope sliding
    if (_cadl_char_terrain_en) {
        float th = gl_terrain_height(c->x, c->z, _cadl_char_terrain_scale, _cadl_char_terrain_amp);
        if (c->y <= th) {
            c->y = th;
            if (c->vy < 0.0f) c->vy = 0.0f;
            c->grounded = true;
        }
    }
}

static inline float gl_char_x(int32_t id) { return (id > 0 && id <= _cadl_char_count) ? _cadl_chars[id - 1].x : 0.0f; }
static inline float gl_char_y(int32_t id) { return (id > 0 && id <= _cadl_char_count) ? _cadl_chars[id - 1].y : 0.0f; }
static inline float gl_char_z(int32_t id) { return (id > 0 && id <= _cadl_char_count) ? _cadl_chars[id - 1].z : 0.0f; }
static inline float gl_char_vy(int32_t id) { return (id > 0 && id <= _cadl_char_count) ? _cadl_chars[id - 1].vy : 0.0f; }
static inline bool gl_char_grounded(int32_t id) { return (id > 0 && id <= _cadl_char_count) ? _cadl_chars[id - 1].grounded : false; }
// =====================================================================
// Phase 4 (v8.8.0): Zero-Dependency glTF 2.0 (.gltf/.glb) Loader & Node Animation
// =====================================================================
typedef enum { _CJ_NULL, _CJ_BOOL, _CJ_NUM, _CJ_STR, _CJ_ARR, _CJ_OBJ } _CadlJType;
typedef struct _CadlJVal {
    _CadlJType type;
    double num;
    char *str;
    struct _CadlJVal **items;
    char **keys;
    int32_t count;
} _CadlJVal;

static void _cadl_jfree(_CadlJVal *v) {
    if (!v) return;
    if (v->type == _CJ_STR) free(v->str);
    else if (v->type == _CJ_ARR) {
        for (int32_t i = 0; i < v->count; i++) _cadl_jfree(v->items[i]);
        free(v->items);
    } else if (v->type == _CJ_OBJ) {
        for (int32_t i = 0; i < v->count; i++) { free(v->keys[i]); _cadl_jfree(v->items[i]); }
        free(v->keys); free(v->items);
    }
    free(v);
}

static void _cadl_jws(const char **p) {
    while (**p == ' ' || **p == '\t' || **p == '\r' || **p == '\n') (*p)++;
}

static char *_cadl_jstr_raw(const char **p) {
    if (**p != '"') return NULL;
    (*p)++;
    size_t cap = 64, len = 0;
    char *buf = (char *)malloc(cap);
    while (**p && **p != '"') {
        char c = **p;
        if (c == '\\' && (*p)[1]) {
            (*p)++;
            char e = **p;
            c = (e == 'n') ? '\n' : (e == 't') ? '\t' : (e == 'r') ? '\r' : e;
        }
        if (len + 2 >= cap) { cap *= 2; buf = (char *)realloc(buf, cap); }
        buf[len++] = c;
        (*p)++;
    }
    if (**p == '"') (*p)++;
    buf[len] = '\0';
    return buf;
}

static _CadlJVal *_cadl_jparse(const char **p) {
    _cadl_jws(p);
    if (!**p) return NULL;
    _CadlJVal *v = (_CadlJVal *)calloc(1, sizeof(_CadlJVal));
    if (**p == '"') {
        v->type = _CJ_STR;
        v->str = _cadl_jstr_raw(p);
        return v;
    }
    if (**p == '[') {
        v->type = _CJ_ARR;
        (*p)++;
        _cadl_jws(p);
        int32_t cap = 0;
        while (**p && **p != ']') {
            _CadlJVal *it = _cadl_jparse(p);
            if (!it) break;
            if (v->count >= cap) { cap = cap ? cap * 2 : 8; v->items = (_CadlJVal **)realloc(v->items, (size_t)cap * sizeof(_CadlJVal *)); }
            v->items[v->count++] = it;
            _cadl_jws(p);
            if (**p == ',') (*p)++;
            _cadl_jws(p);
        }
        if (**p == ']') (*p)++;
        return v;
    }
    if (**p == '{') {
        v->type = _CJ_OBJ;
        (*p)++;
        _cadl_jws(p);
        int32_t cap = 0;
        while (**p && **p != '}') {
            char *k = _cadl_jstr_raw(p);
            if (!k) break;
            _cadl_jws(p);
            if (**p == ':') (*p)++;
            _CadlJVal *val = _cadl_jparse(p);
            if (v->count >= cap) {
                cap = cap ? cap * 2 : 8;
                v->keys = (char **)realloc(v->keys, (size_t)cap * sizeof(char *));
                v->items = (_CadlJVal **)realloc(v->items, (size_t)cap * sizeof(_CadlJVal *));
            }
            v->keys[v->count] = k;
            v->items[v->count] = val;
            v->count++;
            _cadl_jws(p);
            if (**p == ',') (*p)++;
            _cadl_jws(p);
        }
        if (**p == '}') (*p)++;
        return v;
    }
    if (strncmp(*p, "true", 4) == 0) { v->type = _CJ_BOOL; v->num = 1.0; *p += 4; return v; }
    if (strncmp(*p, "false", 5) == 0) { v->type = _CJ_BOOL; v->num = 0.0; *p += 5; return v; }
    if (strncmp(*p, "null", 4) == 0) { v->type = _CJ_NULL; *p += 4; return v; }
    char *endp = NULL;
    v->type = _CJ_NUM;
    v->num = strtod(*p, &endp);
    if (endp == *p) { free(v); return NULL; }
    *p = endp;
    return v;
}

static _CadlJVal *_cadl_jget(_CadlJVal *obj, const char *key) {
    if (!obj || obj->type != _CJ_OBJ) return NULL;
    for (int32_t i = 0; i < obj->count; i++) {
        if (strcmp(obj->keys[i], key) == 0) return obj->items[i];
    }
    return NULL;
}

static int32_t _cadl_jint(_CadlJVal *obj, const char *key, int32_t defv) {
    _CadlJVal *v = _cadl_jget(obj, key);
    return (v && v->type == _CJ_NUM) ? (int32_t)v->num : defv;
}

static uint8_t *_cadl_b64_decode(const char *s, size_t *out_len) {
    static const int8_t T[256] = {
        ['A']=0,['B']=1,['C']=2,['D']=3,['E']=4,['F']=5,['G']=6,['H']=7,['I']=8,['J']=9,['K']=10,['L']=11,['M']=12,
        ['N']=13,['O']=14,['P']=15,['Q']=16,['R']=17,['S']=18,['T']=19,['U']=20,['V']=21,['W']=22,['X']=23,['Y']=24,['Z']=25,
        ['a']=26,['b']=27,['c']=28,['d']=29,['e']=30,['f']=31,['g']=32,['h']=33,['i']=34,['j']=35,['k']=36,['l']=37,['m']=38,
        ['n']=39,['o']=40,['p']=41,['q']=42,['r']=43,['s']=44,['t']=45,['u']=46,['v']=47,['w']=48,['x']=49,['y']=50,['z']=51,
        ['0']=52,['1']=53,['2']=54,['3']=55,['4']=56,['5']=57,['6']=58,['7']=59,['8']=60,['9']=61,['+']=62,['/']=63
    };
    size_t slen = strlen(s);
    uint8_t *out = (uint8_t *)malloc((slen * 3) / 4 + 4);
    size_t o = 0;
    uint32_t acc = 0; int bits = 0;
    for (size_t i = 0; i < slen; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c == '=') break;
        if (c != 'A' && T[c] == 0) continue;
        acc = (acc << 6) | (uint32_t)T[c];
        bits += 6;
        if (bits >= 8) { bits -= 8; out[o++] = (uint8_t)((acc >> bits) & 0xFFu); }
    }
    *out_len = o;
    return out;
}

typedef struct {
    float *verts;          // interleaved 8 floats/vert: px,py,pz, nx,ny,nz, u,v
    int32_t vcount;
    uint16_t *joints;      // 4 joint indices per vertex (JOINTS_0)
    float *weights;        // 4 normalized weights per vertex (WEIGHTS_0)
    float *skinned_verts;  // CPU-skinned scratch buffer (8 floats/vert)
    bool is_skinned;
} _CadlGltfMesh;

typedef struct {
    int32_t mesh_idx;
    int32_t skin_idx;
    int32_t parent_idx;
    float t[3];
    float r[4];       // quaternion x,y,z,w
    float s[3];
} _CadlGltfNode;

typedef struct {
    int32_t *joints;
    int32_t joint_count;
    float *inv_bind_mats;  // 16 floats (column-major 4x4) per joint
} _CadlGltfSkin;

typedef struct {
    int32_t node_idx;
    int32_t path;     // 0=translation, 1=rotation, 2=scale
    int32_t count;
    int32_t comps;    // 3 or 4
    float *times;
    float *values;
} _CadlGltfChan;

typedef struct {
    bool active;
    _CadlGltfMesh *meshes;
    int32_t mesh_count;
    _CadlGltfNode *nodes;
    int32_t node_count;
    _CadlGltfSkin *skins;
    int32_t skin_count;
    _CadlGltfChan *chans;
    int32_t chan_count;
    float duration;
    int32_t total_tris;
} _CadlGltfModel;

#define _CADL_MAX_GLTF 32
static _CadlGltfModel _cadl_gltfs[_CADL_MAX_GLTF];
static int32_t _cadl_gltf_count = 0;
static int32_t _cadl_gltf_atexit_reg = 0;

static void _cadl_gltf_cleanup(void) {
    for (int32_t i = 0; i < _cadl_gltf_count; i++) {
        _CadlGltfModel *m = &_cadl_gltfs[i];
        if (!m->active) continue;
        for (int32_t k = 0; k < m->mesh_count; k++) {
            free(m->meshes[k].verts);
            free(m->meshes[k].joints);
            free(m->meshes[k].weights);
            free(m->meshes[k].skinned_verts);
        }
        free(m->meshes);
        free(m->nodes);
        for (int32_t k = 0; k < m->skin_count; k++) {
            free(m->skins[k].joints);
            free(m->skins[k].inv_bind_mats);
        }
        free(m->skins);
        for (int32_t k = 0; k < m->chan_count; k++) { free(m->chans[k].times); free(m->chans[k].values); }
        free(m->chans);
        memset(m, 0, sizeof(*m));
    }
    _cadl_gltf_count = 0;
}

static bool _cadl_gltf_read_accessor(_CadlJVal *root, const uint8_t *bin, size_t bin_len, int32_t acc_idx, float **out_f, int32_t *out_cnt, int32_t *out_comps) {
    _CadlJVal *accs = _cadl_jget(root, "accessors");
    _CadlJVal *bvs = _cadl_jget(root, "bufferViews");
    if (!accs || !bvs || acc_idx < 0 || acc_idx >= accs->count) return false;
    _CadlJVal *acc = accs->items[acc_idx];
    int32_t bv_idx = _cadl_jint(acc, "bufferView", -1);
    int32_t count = _cadl_jint(acc, "count", 0);
    int32_t comp_t = _cadl_jint(acc, "componentType", 5126);
    int32_t acc_off = _cadl_jint(acc, "byteOffset", 0);
    _CadlJVal *tv = _cadl_jget(acc, "type");
    int32_t comps = 1;
    if (tv && tv->type == _CJ_STR) {
        if (strcmp(tv->str, "VEC2") == 0) comps = 2;
        else if (strcmp(tv->str, "VEC3") == 0) comps = 3;
        else if (strcmp(tv->str, "VEC4") == 0) comps = 4;
        else if (strcmp(tv->str, "MAT4") == 0) comps = 16;
    }
    if (bv_idx < 0 || bv_idx >= bvs->count || count <= 0) return false;
    _CadlJVal *bv = bvs->items[bv_idx];
    int32_t bv_off = _cadl_jint(bv, "byteOffset", 0);
    int32_t elem_sz = (comp_t == 5126 || comp_t == 5125) ? 4 : (comp_t == 5123 ? 2 : 1);
    int32_t stride = _cadl_jint(bv, "byteStride", comps * elem_sz);
    size_t base = (size_t)(bv_off + acc_off);
    if (base + (size_t)(count - 1) * (size_t)stride + (size_t)(comps * elem_sz) > bin_len) return false;
    float *arr = (float *)malloc((size_t)count * (size_t)comps * sizeof(float));
    for (int32_t i = 0; i < count; i++) {
        const uint8_t *ptr = bin + base + (size_t)i * (size_t)stride;
        for (int32_t c = 0; c < comps; c++) {
            float val = 0.0f;
            if (comp_t == 5126) { memcpy(&val, ptr + c * 4, 4); }
            else if (comp_t == 5123) { uint16_t u; memcpy(&u, ptr + c * 2, 2); val = (float)u; }
            else if (comp_t == 5125) { uint32_t u; memcpy(&u, ptr + c * 4, 4); val = (float)u; }
            else if (comp_t == 5121) { val = (float)ptr[c]; }
            arr[i * comps + c] = val;
        }
    }
    *out_f = arr; *out_cnt = count; *out_comps = comps;
    return true;
}

static int32_t gl_gltf_load(const char *path) {
    if (!path || _cadl_gltf_count >= _CADL_MAX_GLTF) return 0;
    FILE *fp = fopen(path, "rb");
    if (!fp) return 0;
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    if (fsz < 12) { fclose(fp); return 0; }
    uint8_t *raw = (uint8_t *)malloc((size_t)fsz + 1);
    if (!raw || fread(raw, 1, (size_t)fsz, fp) != (size_t)fsz) { fclose(fp); free(raw); return 0; }
    fclose(fp);
    raw[fsz] = 0;

    char *json_str = NULL;
    uint8_t *bin_buf = NULL;
    size_t bin_len = 0;
    bool free_bin = false;

    if (memcmp(raw, "glTF", 4) == 0 && fsz >= 20) {
        size_t pos = 12;
        while (pos + 8 <= (size_t)fsz) {
            uint32_t clen = 0, ctype = 0;
            memcpy(&clen, raw + pos, 4);
            memcpy(&ctype, raw + pos + 4, 4);
            pos += 8;
            if (pos + clen > (size_t)fsz) break;
            if (ctype == 0x4E4F534Au && !json_str) {
                json_str = (char *)malloc(clen + 1);
                memcpy(json_str, raw + pos, clen);
                json_str[clen] = '\0';
            } else if (ctype == 0x004E4942u && !bin_buf) {
                bin_buf = raw + pos;
                bin_len = clen;
            }
            pos += clen;
        }
    } else {
        json_str = (char *)malloc((size_t)fsz + 1);
        memcpy(json_str, raw, (size_t)fsz + 1);
    }
    if (!json_str) { free(raw); return 0; }
    const char *jp = json_str;
    _CadlJVal *root = _cadl_jparse(&jp);
    free(json_str);
    if (!root) { free(raw); return 0; }

    // Resolve external or base64 buffer for .gltf
    if (!bin_buf) {
        _CadlJVal *bufs = _cadl_jget(root, "buffers");
        if (bufs && bufs->type == _CJ_ARR && bufs->count > 0) {
            _CadlJVal *uri = _cadl_jget(bufs->items[0], "uri");
            if (uri && uri->type == _CJ_STR) {
                const char *b64 = strstr(uri->str, "base64,");
                if (b64) {
                    bin_buf = _cadl_b64_decode(b64 + 7, &bin_len);
                    free_bin = true;
                } else {
                    char dir[512];
                    strncpy(dir, path, 511); dir[511] = '\0';
                    char *sl = strrchr(dir, '/');
                    char *bsl = strrchr(dir, '\\');
                    char *sep = (bsl && (!sl || bsl > sl)) ? bsl : sl;
                    if (sep) sep[1] = '\0'; else dir[0] = '\0';
                    char bpath[1024];
                    snprintf(bpath, sizeof(bpath), "%s%s", dir, uri->str);
                    FILE *bf = fopen(bpath, "rb");
                    if (bf) {
                        fseek(bf, 0, SEEK_END);
                        long bsz = ftell(bf);
                        fseek(bf, 0, SEEK_SET);
                        if (bsz > 0) {
                            bin_buf = (uint8_t *)malloc((size_t)bsz);
                            bin_len = fread(bin_buf, 1, (size_t)bsz, bf);
                            free_bin = true;
                        }
                        fclose(bf);
                    }
                }
            }
        }
    }
    if (!bin_buf) { _cadl_jfree(root); free(raw); return 0; }

    if (!_cadl_gltf_atexit_reg) { atexit(_cadl_gltf_cleanup); _cadl_gltf_atexit_reg = 1; }
    int32_t id = ++_cadl_gltf_count;
    _CadlGltfModel *m = &_cadl_gltfs[id - 1];
    memset(m, 0, sizeof(*m));
    m->active = true;

    // 1. Parse meshes
    _CadlJVal *jmeshes = _cadl_jget(root, "meshes");
    if (jmeshes && jmeshes->type == _CJ_ARR && jmeshes->count > 0) {
        m->mesh_count = jmeshes->count;
        m->meshes = (_CadlGltfMesh *)calloc((size_t)m->mesh_count, sizeof(_CadlGltfMesh));
        for (int32_t mi = 0; mi < m->mesh_count; mi++) {
            _CadlJVal *prims = _cadl_jget(jmeshes->items[mi], "primitives");
            if (!prims || prims->type != _CJ_ARR || prims->count <= 0) continue;
            _CadlJVal *prim = prims->items[0];
            _CadlJVal *attrs = _cadl_jget(prim, "attributes");
            int32_t pos_i = _cadl_jint(attrs, "POSITION", -1);
            int32_t nrm_i = _cadl_jint(attrs, "NORMAL", -1);
            int32_t uv_i = _cadl_jint(attrs, "TEXCOORD_0", -1);
            int32_t jnt_i = _cadl_jint(attrs, "JOINTS_0", -1);
            int32_t wgt_i = _cadl_jint(attrs, "WEIGHTS_0", -1);
            int32_t idx_i = _cadl_jint(prim, "indices", -1);
            float *pos = NULL, *nrm = NULL, *uv = NULL, *jnts = NULL, *wgts = NULL, *idxs = NULL;
            int32_t pc = 0, pcomp = 0, nc = 0, ncomp = 0, uc = 0, ucomp = 0, jc = 0, jcomp = 0, wc = 0, wcomp = 0, ic = 0, icomp = 0;
            if (!_cadl_gltf_read_accessor(root, bin_buf, bin_len, pos_i, &pos, &pc, &pcomp) || pcomp < 3) { free(pos); continue; }
            if (nrm_i >= 0) _cadl_gltf_read_accessor(root, bin_buf, bin_len, nrm_i, &nrm, &nc, &ncomp);
            if (uv_i >= 0) _cadl_gltf_read_accessor(root, bin_buf, bin_len, uv_i, &uv, &uc, &ucomp);
            if (jnt_i >= 0) _cadl_gltf_read_accessor(root, bin_buf, bin_len, jnt_i, &jnts, &jc, &jcomp);
            if (wgt_i >= 0) _cadl_gltf_read_accessor(root, bin_buf, bin_len, wgt_i, &wgts, &wc, &wcomp);
            if (idx_i >= 0) _cadl_gltf_read_accessor(root, bin_buf, bin_len, idx_i, &idxs, &ic, &icomp);
            int32_t vc = idxs ? ic : pc;
            float *verts = (float *)calloc((size_t)vc * 8, sizeof(float));
            for (int32_t vi = 0; vi < vc; vi++) {
                int32_t si = idxs ? (int32_t)idxs[vi] : vi;
                if (si < 0 || si >= pc) si = 0;
                verts[vi * 8 + 0] = pos[si * pcomp + 0];
                verts[vi * 8 + 1] = pos[si * pcomp + 1];
                verts[vi * 8 + 2] = pos[si * pcomp + 2];
                if (nrm && si < nc && ncomp >= 3) {
                    verts[vi * 8 + 3] = nrm[si * ncomp + 0];
                    verts[vi * 8 + 4] = nrm[si * ncomp + 1];
                    verts[vi * 8 + 5] = nrm[si * ncomp + 2];
                } else {
                    verts[vi * 8 + 4] = 1.0f;
                }
                if (uv && si < uc && ucomp >= 2) {
                    verts[vi * 8 + 6] = uv[si * ucomp + 0];
                    verts[vi * 8 + 7] = uv[si * ucomp + 1];
                }
            }
            // Auto-compute flat face normals if NORMAL attribute was absent
            if (!nrm) {
                for (int32_t vi = 0; vi + 2 < vc; vi += 3) {
                    float *a = &verts[vi * 8], *b = &verts[(vi + 1) * 8], *c = &verts[(vi + 2) * 8];
                    float ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2];
                    float vx = c[0] - a[0], vy = c[1] - a[1], vz = c[2] - a[2];
                    float nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
                    float nl = sqrtf(nx * nx + ny * ny + nz * nz);
                    if (nl > 1e-6f) { nx /= nl; ny /= nl; nz /= nl; } else { nx = 0; ny = 1; nz = 0; }
                    a[3] = b[3] = c[3] = nx; a[4] = b[4] = c[4] = ny; a[5] = b[5] = c[5] = nz;
                }
            }
            if (jnts && wgts && jcomp >= 4 && wcomp >= 4) {
                uint16_t *mj = (uint16_t *)calloc((size_t)vc * 4, sizeof(uint16_t));
                float *mw = (float *)calloc((size_t)vc * 4, sizeof(float));
                for (int32_t vi = 0; vi < vc; vi++) {
                    int32_t si = idxs ? (int32_t)idxs[vi] : vi;
                    if (si < 0 || si >= pc) si = 0;
                    float wsum = 0.0f;
                    for (int k = 0; k < 4; k++) {
                        mj[vi * 4 + k] = (si < jc) ? (uint16_t)jnts[si * jcomp + k] : 0;
                        float wv = (si < wc) ? wgts[si * wcomp + k] : 0.0f;
                        mw[vi * 4 + k] = wv;
                        wsum += wv;
                    }
                    if (wsum > 1e-6f) {
                        for (int k = 0; k < 4; k++) mw[vi * 4 + k] /= wsum;
                    } else {
                        mw[vi * 4 + 0] = 1.0f;
                    }
                }
                m->meshes[mi].joints = mj;
                m->meshes[mi].weights = mw;
                m->meshes[mi].skinned_verts = (float *)calloc((size_t)vc * 8, sizeof(float));
                m->meshes[mi].is_skinned = true;
            }
            m->meshes[mi].verts = verts;
            m->meshes[mi].vcount = vc;
            free(pos); free(nrm); free(uv); free(jnts); free(wgts); free(idxs);
        }
    }

    // 2. Parse nodes
    _CadlJVal *jnodes = _cadl_jget(root, "nodes");
    if (jnodes && jnodes->type == _CJ_ARR && jnodes->count > 0) {
        m->node_count = jnodes->count;
        m->nodes = (_CadlGltfNode *)calloc((size_t)m->node_count, sizeof(_CadlGltfNode));
        for (int32_t ni = 0; ni < m->node_count; ni++) {
            m->nodes[ni].parent_idx = -1;
            m->nodes[ni].skin_idx = -1;
        }
        for (int32_t ni = 0; ni < m->node_count; ni++) {
            _CadlGltfNode *nd = &m->nodes[ni];
            nd->mesh_idx = _cadl_jint(jnodes->items[ni], "mesh", -1);
            nd->skin_idx = _cadl_jint(jnodes->items[ni], "skin", -1);
            nd->r[3] = 1.0f;
            nd->s[0] = nd->s[1] = nd->s[2] = 1.0f;
            _CadlJVal *tv = _cadl_jget(jnodes->items[ni], "translation");
            if (tv && tv->type == _CJ_ARR && tv->count >= 3) {
                for (int k = 0; k < 3; k++) nd->t[k] = (float)tv->items[k]->num;
            }
            _CadlJVal *rv = _cadl_jget(jnodes->items[ni], "rotation");
            if (rv && rv->type == _CJ_ARR && rv->count >= 4) {
                for (int k = 0; k < 4; k++) nd->r[k] = (float)rv->items[k]->num;
            }
            _CadlJVal *sv = _cadl_jget(jnodes->items[ni], "scale");
            if (sv && sv->type == _CJ_ARR && sv->count >= 3) {
                for (int k = 0; k < 3; k++) nd->s[k] = (float)sv->items[k]->num;
            }
            _CadlJVal *jch_arr = _cadl_jget(jnodes->items[ni], "children");
            if (jch_arr && jch_arr->type == _CJ_ARR) {
                for (int32_t ci = 0; ci < jch_arr->count; ci++) {
                    int32_t cidx = (int32_t)jch_arr->items[ci]->num;
                    if (cidx >= 0 && cidx < m->node_count) m->nodes[cidx].parent_idx = ni;
                }
            }
            if (nd->mesh_idx >= 0 && nd->mesh_idx < m->mesh_count) {
                m->total_tris += m->meshes[nd->mesh_idx].vcount / 3;
            }
        }
    } else if (m->mesh_count > 0) {
        m->node_count = m->mesh_count;
        m->nodes = (_CadlGltfNode *)calloc((size_t)m->node_count, sizeof(_CadlGltfNode));
        for (int32_t ni = 0; ni < m->node_count; ni++) {
            m->nodes[ni].mesh_idx = ni;
            m->nodes[ni].skin_idx = -1;
            m->nodes[ni].parent_idx = -1;
            m->nodes[ni].r[3] = 1.0f;
            m->nodes[ni].s[0] = m->nodes[ni].s[1] = m->nodes[ni].s[2] = 1.0f;
            m->total_tris += m->meshes[ni].vcount / 3;
        }
    }


    // 2b. Parse skins (joints + inverseBindMatrices)
    _CadlJVal *jskins = _cadl_jget(root, "skins");
    if (jskins && jskins->type == _CJ_ARR && jskins->count > 0) {
        m->skin_count = jskins->count;
        m->skins = (_CadlGltfSkin *)calloc((size_t)m->skin_count, sizeof(_CadlGltfSkin));
        for (int32_t si = 0; si < m->skin_count; si++) {
            _CadlJVal *sk = jskins->items[si];
            _CadlJVal *jj = _cadl_jget(sk, "joints");
            if (!jj || jj->type != _CJ_ARR || jj->count <= 0) continue;
            int32_t jc = jj->count;
            m->skins[si].joint_count = jc;
            m->skins[si].joints = (int32_t *)calloc((size_t)jc, sizeof(int32_t));
            for (int32_t k = 0; k < jc; k++) m->skins[si].joints[k] = (int32_t)jj->items[k]->num;
            m->skins[si].inv_bind_mats = (float *)calloc((size_t)jc * 16, sizeof(float));
            // Initialize to identity
            for (int32_t k = 0; k < jc; k++) {
                float *im = &m->skins[si].inv_bind_mats[k * 16];
                im[0] = im[5] = im[10] = im[15] = 1.0f;
            }
            int32_t ibm_i = _cadl_jint(sk, "inverseBindMatrices", -1);
            if (ibm_i >= 0) {
                float *ibms = NULL; int32_t icnt = 0, icomp = 0;
                if (_cadl_gltf_read_accessor(root, bin_buf, bin_len, ibm_i, &ibms, &icnt, &icomp) && icomp == 16) {
                    int32_t copy_n = icnt < jc ? icnt : jc;
                    memcpy(m->skins[si].inv_bind_mats, ibms, (size_t)copy_n * 16 * sizeof(float));
                }
                free(ibms);
            }
        }
    }

    // 3. Parse first animation clip (translation / rotation / scale channels)
    _CadlJVal *janims = _cadl_jget(root, "animations");
    if (janims && janims->type == _CJ_ARR && janims->count > 0) {
        _CadlJVal *anim = janims->items[0];
        _CadlJVal *jch = _cadl_jget(anim, "channels");
        _CadlJVal *jsmp = _cadl_jget(anim, "samplers");
        if (jch && jch->type == _CJ_ARR && jsmp && jsmp->type == _CJ_ARR && jch->count > 0) {
            m->chans = (_CadlGltfChan *)calloc((size_t)jch->count, sizeof(_CadlGltfChan));
            for (int32_t ci = 0; ci < jch->count; ci++) {
                _CadlJVal *ch = jch->items[ci];
                int32_t sidx = _cadl_jint(ch, "sampler", -1);
                _CadlJVal *tgt = _cadl_jget(ch, "target");
                int32_t nidx = _cadl_jint(tgt, "node", -1);
                _CadlJVal *pval = _cadl_jget(tgt, "path");
                if (sidx < 0 || sidx >= jsmp->count || nidx < 0 || !pval || pval->type != _CJ_STR) continue;
                int32_t path_id = strcmp(pval->str, "translation") == 0 ? 0 : (strcmp(pval->str, "rotation") == 0 ? 1 : (strcmp(pval->str, "scale") == 0 ? 2 : -1));
                if (path_id < 0) continue;
                int32_t in_acc = _cadl_jint(jsmp->items[sidx], "input", -1);
                int32_t out_acc = _cadl_jint(jsmp->items[sidx], "output", -1);
                float *times = NULL, *vals = NULL;
                int32_t tc = 0, tcomp = 0, vc = 0, vcomp = 0;
                if (_cadl_gltf_read_accessor(root, bin_buf, bin_len, in_acc, &times, &tc, &tcomp) &&
                    _cadl_gltf_read_accessor(root, bin_buf, bin_len, out_acc, &vals, &vc, &vcomp) && tc > 0 && vc >= tc) {
                    _CadlGltfChan *dst = &m->chans[m->chan_count++];
                    dst->node_idx = nidx;
                    dst->path = path_id;
                    dst->count = tc;
                    dst->comps = vcomp;
                    dst->times = times;
                    dst->values = vals;
                    if (times[tc - 1] > m->duration) m->duration = times[tc - 1];
                } else {
                    free(times); free(vals);
                }
            }
        }
    }

    _cadl_jfree(root);
    if (free_bin) free(bin_buf);
    free(raw);
    return id;
}

static void _cadl_gltf_eval_node(_CadlGltfModel *m, int32_t ni, float time_sec, float t[3], float r[4], float s[3]) {
    _CadlGltfNode *nd = &m->nodes[ni];
    for (int k = 0; k < 3; k++) { t[k] = nd->t[k]; s[k] = nd->s[k]; }
    for (int k = 0; k < 4; k++) { r[k] = nd->r[k]; }
    if (m->chan_count <= 0 || m->duration <= 1e-6f) return;
    float lt = fmodf(time_sec, m->duration);
    if (lt < 0.0f) lt += m->duration;
    for (int32_t ci = 0; ci < m->chan_count; ci++) {
        _CadlGltfChan *ch = &m->chans[ci];
        if (ch->node_idx != ni || ch->count <= 0) continue;
        int32_t k0 = 0, k1 = 0;
        float alpha = 0.0f;
        if (lt <= ch->times[0]) { k0 = k1 = 0; }
        else if (lt >= ch->times[ch->count - 1]) { k0 = k1 = ch->count - 1; }
        else {
            for (int32_t k = 0; k < ch->count - 1; k++) {
                if (lt >= ch->times[k] && lt <= ch->times[k + 1]) {
                    k0 = k; k1 = k + 1;
                    float dt = ch->times[k1] - ch->times[k0];
                    alpha = dt > 1e-6f ? (lt - ch->times[k0]) / dt : 0.0f;
                    break;
                }
            }
        }
        const float *v0 = &ch->values[k0 * ch->comps];
        const float *v1 = &ch->values[k1 * ch->comps];
        if (ch->path == 0 && ch->comps >= 3) {
            for (int k = 0; k < 3; k++) t[k] = v0[k] + (v1[k] - v0[k]) * alpha;
        } else if (ch->path == 2 && ch->comps >= 3) {
            for (int k = 0; k < 3; k++) s[k] = v0[k] + (v1[k] - v0[k]) * alpha;
        } else if (ch->path == 1 && ch->comps >= 4) {
            float dot = v0[0]*v1[0] + v0[1]*v1[1] + v0[2]*v1[2] + v0[3]*v1[3];
            float sgn = dot < 0.0f ? -1.0f : 1.0f;
            float q[4];
            for (int k = 0; k < 4; k++) q[k] = v0[k] + (sgn * v1[k] - v0[k]) * alpha;
            float ql = sqrtf(q[0]*q[0] + q[1]*q[1] + q[2]*q[2] + q[3]*q[3]);
            if (ql > 1e-6f) for (int k = 0; k < 4; k++) r[k] = q[k] / ql;
        }
    }
}

static inline int32_t gl_gltf_tris(int32_t id) { return (id > 0 && id <= _cadl_gltf_count) ? _cadl_gltfs[id - 1].total_tris : 0; }
static inline int32_t gl_gltf_nodes(int32_t id) { return (id > 0 && id <= _cadl_gltf_count) ? _cadl_gltfs[id - 1].node_count : 0; }
static inline float gl_gltf_anim_duration(int32_t id) { return (id > 0 && id <= _cadl_gltf_count) ? _cadl_gltfs[id - 1].duration : 0.0f; }
static float gl_gltf_node_y(int32_t id, int32_t node_idx, float time_sec) {
    if (id <= 0 || id > _cadl_gltf_count) return 0.0f;
    _CadlGltfModel *m = &_cadl_gltfs[id - 1];
    if (node_idx < 0 || node_idx >= m->node_count) return 0.0f;
    float t[3], r[4], s[3];
    _cadl_gltf_eval_node(m, node_idx, time_sec, t, r, s);
    return t[1];
}


// =====================================================================
// CADL v10.4.0: Skinned Skeletal glTF Evaluator, 3D Raycast Picking & Immediate-Mode UI
// =====================================================================

static inline void _cadl_m4_ident(float out[16]) {
    memset(out, 0, 16 * sizeof(float));
    out[0] = out[5] = out[10] = out[15] = 1.0f;
}

static inline void _cadl_m4_mul(const float a[16], const float b[16], float out[16]) {
    float r[16];
    for (int col = 0; col < 4; col++) {
        for (int row = 0; row < 4; row++) {
            r[col * 4 + row] =
                a[0 * 4 + row] * b[col * 4 + 0] +
                a[1 * 4 + row] * b[col * 4 + 1] +
                a[2 * 4 + row] * b[col * 4 + 2] +
                a[3 * 4 + row] * b[col * 4 + 3];
        }
    }
    memcpy(out, r, sizeof(r));
}

static inline void _cadl_m4_from_trs(const float t[3], const float r[4], const float s[3], float out[16]) {
    float qx = r[0], qy = r[1], qz = r[2], qw = r[3];
    float xx = qx * qx, yy = qy * qy, zz = qz * qz;
    float xy = qx * qy, xz = qx * qz, yz = qy * qz;
    float wx = qw * qx, wy = qw * qy, wz = qw * qz;
    out[0]  = (1.0f - 2.0f * (yy + zz)) * s[0];
    out[1]  = (2.0f * (xy + wz))        * s[0];
    out[2]  = (2.0f * (xz - wy))        * s[0];
    out[3]  = 0.0f;
    out[4]  = (2.0f * (xy - wz))        * s[1];
    out[5]  = (1.0f - 2.0f * (xx + zz)) * s[1];
    out[6]  = (2.0f * (yz + wx))        * s[1];
    out[7]  = 0.0f;
    out[8]  = (2.0f * (xz + wy))        * s[2];
    out[9]  = (2.0f * (yz - wx))        * s[2];
    out[10] = (1.0f - 2.0f * (xx + yy)) * s[2];
    out[11] = 0.0f;
    out[12] = t[0];
    out[13] = t[1];
    out[14] = t[2];
    out[15] = 1.0f;
}

static void _cadl_gltf_node_world_mat(_CadlGltfModel *m, int32_t ni, float time_sec, float *world_mats, uint8_t *computed) {
    if (ni < 0 || ni >= m->node_count || computed[ni]) return;
    computed[ni] = 1;
    float t[3], r[4], s[3], local_m[16];
    _cadl_gltf_eval_node(m, ni, time_sec, t, r, s);
    _cadl_m4_from_trs(t, r, s, local_m);
    int32_t p = m->nodes[ni].parent_idx;
    if (p >= 0 && p < m->node_count) {
        _cadl_gltf_node_world_mat(m, p, time_sec, world_mats, computed);
        _cadl_m4_mul(&world_mats[p * 16], local_m, &world_mats[ni * 16]);
    } else {
        memcpy(&world_mats[ni * 16], local_m, sizeof(local_m));
    }
}

static bool _cadl_gltf_eval_skin(_CadlGltfModel *m, int32_t skin_idx, int32_t mesh_idx, float time_sec) {
    if (skin_idx < 0 || skin_idx >= m->skin_count) return false;
    if (mesh_idx < 0 || mesh_idx >= m->mesh_count) return false;
    _CadlGltfSkin *sk = &m->skins[skin_idx];
    _CadlGltfMesh *mesh = &m->meshes[mesh_idx];
    if (!mesh->is_skinned || !mesh->skinned_verts || sk->joint_count <= 0) return false;

    float *world_mats = (float *)calloc((size_t)m->node_count * 16, sizeof(float));
    uint8_t *computed = (uint8_t *)calloc((size_t)m->node_count, sizeof(uint8_t));
    float *joint_mats = (float *)calloc((size_t)sk->joint_count * 16, sizeof(float));
    if (!world_mats || !computed || !joint_mats) {
        free(world_mats); free(computed); free(joint_mats);
        return false;
    }

    for (int32_t j = 0; j < sk->joint_count; j++) {
        int32_t jnode = sk->joints[j];
        if (jnode >= 0 && jnode < m->node_count) {
            _cadl_gltf_node_world_mat(m, jnode, time_sec, world_mats, computed);
            _cadl_m4_mul(&world_mats[jnode * 16], &sk->inv_bind_mats[j * 16], &joint_mats[j * 16]);
        } else {
            _cadl_m4_ident(&joint_mats[j * 16]);
        }
    }

    for (int32_t vi = 0; vi < mesh->vcount; vi++) {
        const float *src_v = &mesh->verts[vi * 8];
        float *dst_v = &mesh->skinned_verts[vi * 8];
        float px = src_v[0], py = src_v[1], pz = src_v[2];
        float nx = src_v[3], ny = src_v[4], nz = src_v[5];
        float ox = 0.0f, oy = 0.0f, oz = 0.0f;
        float onx = 0.0f, ony = 0.0f, onz = 0.0f;
        for (int k = 0; k < 4; k++) {
            float w = mesh->weights[vi * 4 + k];
            if (w <= 1e-6f) continue;
            int32_t ji = (int32_t)mesh->joints[vi * 4 + k];
            if (ji < 0 || ji >= sk->joint_count) ji = 0;
            const float *jm = &joint_mats[ji * 16];
            ox  += w * (jm[0]*px + jm[4]*py + jm[8]*pz  + jm[12]);
            oy  += w * (jm[1]*px + jm[5]*py + jm[9]*pz  + jm[13]);
            oz  += w * (jm[2]*px + jm[6]*py + jm[10]*pz + jm[14]);
            onx += w * (jm[0]*nx + jm[4]*ny + jm[8]*nz);
            ony += w * (jm[1]*nx + jm[5]*ny + jm[9]*nz);
            onz += w * (jm[2]*nx + jm[6]*ny + jm[10]*nz);
        }
        float nl = sqrtf(onx*onx + ony*ony + onz*onz);
        if (nl > 1e-6f) { onx /= nl; ony /= nl; onz /= nl; } else { onx = 0.0f; ony = 1.0f; onz = 0.0f; }
        dst_v[0] = ox;  dst_v[1] = oy;  dst_v[2] = oz;
        dst_v[3] = onx; dst_v[4] = ony; dst_v[5] = onz;
        dst_v[6] = src_v[6];
        dst_v[7] = src_v[7];
    }

    free(world_mats);
    free(computed);
    free(joint_mats);
    return true;
}

static inline int32_t gl_gltf_joints(int32_t id) {
    if (id <= 0 || id > _cadl_gltf_count) return 0;
    _CadlGltfModel *m = &_cadl_gltfs[id - 1];
    return (m->skin_count > 0 && m->skins) ? m->skins[0].joint_count : 0;
}

static inline bool gl_gltf_is_skinned(int32_t id) {
    if (id <= 0 || id > _cadl_gltf_count) return false;
    _CadlGltfModel *m = &_cadl_gltfs[id - 1];
    if (m->skin_count <= 0) return false;
    for (int32_t ni = 0; ni < m->node_count; ni++) {
        int32_t mi = m->nodes[ni].mesh_idx;
        if (m->nodes[ni].skin_idx >= 0 && mi >= 0 && mi < m->mesh_count && m->meshes[mi].is_skinned) return true;
    }
    return false;
}

static float _cadl_gltf_skinned_coord(int32_t id, float time_sec, int32_t vert_idx, int axis) {
    if (id <= 0 || id > _cadl_gltf_count) return 0.0f;
    _CadlGltfModel *m = &_cadl_gltfs[id - 1];
    for (int32_t ni = 0; ni < m->node_count; ni++) {
        int32_t si = m->nodes[ni].skin_idx;
        int32_t mi = m->nodes[ni].mesh_idx;
        if (si >= 0 && mi >= 0 && mi < m->mesh_count && m->meshes[mi].is_skinned) {
            if (vert_idx < 0 || vert_idx >= m->meshes[mi].vcount) return 0.0f;
            if (_cadl_gltf_eval_skin(m, si, mi, time_sec)) {
                return m->meshes[mi].skinned_verts[vert_idx * 8 + axis];
            }
        }
    }
    return 0.0f;
}

static inline float gl_gltf_skinned_pos_x(int32_t id, float time_sec, int32_t vert_idx) { return _cadl_gltf_skinned_coord(id, time_sec, vert_idx, 0); }
static inline float gl_gltf_skinned_pos_y(int32_t id, float time_sec, int32_t vert_idx) { return _cadl_gltf_skinned_coord(id, time_sec, vert_idx, 1); }
static inline float gl_gltf_skinned_pos_z(int32_t id, float time_sec, int32_t vert_idx) { return _cadl_gltf_skinned_coord(id, time_sec, vert_idx, 2); }

// --- 3D Raycast Picking (Screen-to-World, Sphere, AABB, Terrain) ---
static float _cadl_ray_o[3] = {0.0f, 0.0f, 0.0f};
static float _cadl_ray_d[3] = {0.0f, 0.0f, -1.0f};
static float _cadl_ray_hit[3] = {0.0f, 0.0f, 0.0f};

static inline void ray_set(float ox, float oy, float oz, float dx, float dy, float dz) {
    _cadl_ray_o[0] = ox; _cadl_ray_o[1] = oy; _cadl_ray_o[2] = oz;
    float l = sqrtf(dx*dx + dy*dy + dz*dz);
    if (l < 1e-6f) { dx = 0.0f; dy = 0.0f; dz = -1.0f; l = 1.0f; }
    _cadl_ray_d[0] = dx / l; _cadl_ray_d[1] = dy / l; _cadl_ray_d[2] = dz / l;
}

static inline void ray_from_screen(float mx, float my) {
    float w = (float)(_cadl_gl_w > 0 ? _cadl_gl_w : 1280);
    float h = (float)(_cadl_gl_h > 0 ? _cadl_gl_h : 720);
    float ndc_x = (2.0f * mx / w) - 1.0f;
    float ndc_y = 1.0f - (2.0f * my / h);
    float px = ndc_x * _cadl_cam_aspect * _cadl_cam_tan_half_fov;
    float py = ndc_y * _cadl_cam_tan_half_fov;
    float dx = _cadl_cam_fwd[0] + _cadl_cam_right[0] * px + _cadl_cam_up[0] * py;
    float dy = _cadl_cam_fwd[1] + _cadl_cam_right[1] * px + _cadl_cam_up[1] * py;
    float dz = _cadl_cam_fwd[2] + _cadl_cam_right[2] * px + _cadl_cam_up[2] * py;
    ray_set(_cadl_cam_eye[0], _cadl_cam_eye[1], _cadl_cam_eye[2], dx, dy, dz);
}

static inline float ray_origin_x(void) { return _cadl_ray_o[0]; }
static inline float ray_origin_y(void) { return _cadl_ray_o[1]; }
static inline float ray_origin_z(void) { return _cadl_ray_o[2]; }
static inline float ray_dir_x(void) { return _cadl_ray_d[0]; }
static inline float ray_dir_y(void) { return _cadl_ray_d[1]; }
static inline float ray_dir_z(void) { return _cadl_ray_d[2]; }
static inline float ray_hit_x(void) { return _cadl_ray_hit[0]; }
static inline float ray_hit_y(void) { return _cadl_ray_hit[1]; }
static inline float ray_hit_z(void) { return _cadl_ray_hit[2]; }

static inline float ray_hit_sphere(float cx, float cy, float cz, float radius) {
    float ocx = _cadl_ray_o[0] - cx;
    float ocy = _cadl_ray_o[1] - cy;
    float ocz = _cadl_ray_o[2] - cz;
    float b = ocx*_cadl_ray_d[0] + ocy*_cadl_ray_d[1] + ocz*_cadl_ray_d[2];
    float c = ocx*ocx + ocy*ocy + ocz*ocz - radius*radius;
    float disc = b*b - c;
    if (disc < 0.0f) return -1.0f;
    float sq = sqrtf(disc);
    float t = -b - sq;
    if (t < 0.0f) t = -b + sq;
    if (t < 0.0f) return -1.0f;
    _cadl_ray_hit[0] = _cadl_ray_o[0] + _cadl_ray_d[0] * t;
    _cadl_ray_hit[1] = _cadl_ray_o[1] + _cadl_ray_d[1] * t;
    _cadl_ray_hit[2] = _cadl_ray_o[2] + _cadl_ray_d[2] * t;
    return t;
}

static inline float ray_hit_aabb(float min_x, float min_y, float min_z, float max_x, float max_y, float max_z) {
    float tmin = 0.0f, tmax = 1e30f;
    float bmin[3] = {min_x, min_y, min_z};
    float bmax[3] = {max_x, max_y, max_z};
    for (int i = 0; i < 3; i++) {
        if (fabsf(_cadl_ray_d[i]) < 1e-8f) {
            if (_cadl_ray_o[i] < bmin[i] || _cadl_ray_o[i] > bmax[i]) return -1.0f;
        } else {
            float inv_d = 1.0f / _cadl_ray_d[i];
            float t1 = (bmin[i] - _cadl_ray_o[i]) * inv_d;
            float t2 = (bmax[i] - _cadl_ray_o[i]) * inv_d;
            if (t1 > t2) { float tmp = t1; t1 = t2; t2 = tmp; }
            if (t1 > tmin) tmin = t1;
            if (t2 < tmax) tmax = t2;
            if (tmin > tmax) return -1.0f;
        }
    }
    if (tmax < 0.0f) return -1.0f;
    float t = tmin >= 0.0f ? tmin : tmax;
    _cadl_ray_hit[0] = _cadl_ray_o[0] + _cadl_ray_d[0] * t;
    _cadl_ray_hit[1] = _cadl_ray_o[1] + _cadl_ray_d[1] * t;
    _cadl_ray_hit[2] = _cadl_ray_o[2] + _cadl_ray_d[2] * t;
    return t;
}

static inline float ray_hit_terrain(float scale, float amp, float max_dist) {
    if (max_dist <= 0.0f) return -1.0f;
    float step = max_dist / 128.0f;
    if (step < 0.15f) step = 0.15f;
    float prev_t = 0.0f;
    float prev_diff = _cadl_ray_o[1] - gl_terrain_height(_cadl_ray_o[0], _cadl_ray_o[2], scale, amp);
    for (float t = step; t <= max_dist; t += step) {
        float px = _cadl_ray_o[0] + _cadl_ray_d[0] * t;
        float py = _cadl_ray_o[1] + _cadl_ray_d[1] * t;
        float pz = _cadl_ray_o[2] + _cadl_ray_d[2] * t;
        float diff = py - gl_terrain_height(px, pz, scale, amp);
        if (diff <= 0.0f && prev_diff >= 0.0f) {
            float lo = prev_t, hi = t;
            for (int it = 0; it < 10; it++) {
                float mid = 0.5f * (lo + hi);
                float mx = _cadl_ray_o[0] + _cadl_ray_d[0] * mid;
                float my = _cadl_ray_o[1] + _cadl_ray_d[1] * mid;
                float mz = _cadl_ray_o[2] + _cadl_ray_d[2] * mid;
                if (my - gl_terrain_height(mx, mz, scale, amp) > 0.0f) lo = mid; else hi = mid;
            }
            float ht = 0.5f * (lo + hi);
            _cadl_ray_hit[0] = _cadl_ray_o[0] + _cadl_ray_d[0] * ht;
            _cadl_ray_hit[1] = gl_terrain_height(_cadl_ray_hit[0], _cadl_ray_o[2] + _cadl_ray_d[2] * ht, scale, amp);
            _cadl_ray_hit[2] = _cadl_ray_o[2] + _cadl_ray_d[2] * ht;
            return ht;
        }
        prev_t = t;
        prev_diff = diff;
    }
    return -1.0f;
}

// --- Immediate-Mode UI Widgets (ui_panel, ui_button, ui_slider, ui_checkbox) ---
static float _cadl_ui_mx = 0.0f;
static float _cadl_ui_my = 0.0f;
static bool _cadl_ui_down = false;
static bool _cadl_ui_prev_down = false;
static bool _cadl_ui_just_pressed = false;
static bool _cadl_ui_wants_mouse = false;
static bool _cadl_ui_sim_active = false;
static float _cadl_ui_sim_mx = 0.0f;
static float _cadl_ui_sim_my = 0.0f;
static bool _cadl_ui_sim_down = false;
static uint32_t _cadl_ui_active_id = 0;

static inline uint32_t _cadl_ui_hash(const char *s, float x, float y) {
    uint32_t h = 2166136261u;
    if (s) {
        for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
            h ^= *p;
            h *= 16777619u;
        }
    }
    h ^= (uint32_t)((int32_t)x * 73856093u) ^ (uint32_t)((int32_t)y * 19349663u);
    return h ? h : 1u;
}

static inline bool _cadl_ui_in_rect(float mx, float my, float x, float y, float w, float h) {
    return mx >= x && mx <= x + w && my >= y && my <= y + h;
}

static inline void ui_set_input(float mx, float my, bool down) {
    _cadl_ui_sim_active = true;
    _cadl_ui_sim_mx = mx;
    _cadl_ui_sim_my = my;
    _cadl_ui_sim_down = down;
}

static inline void ui_clear_input(void) {
    _cadl_ui_sim_active = false;
}

static inline void ui_begin(void) {
    gl_hud_begin();
    if (_cadl_ui_sim_active) {
        _cadl_ui_mx = _cadl_ui_sim_mx;
        _cadl_ui_my = _cadl_ui_sim_my;
        _cadl_ui_down = _cadl_ui_sim_down;
    } else {
        _cadl_ui_mx = mouse_x();
        _cadl_ui_my = mouse_y();
        _cadl_ui_down = mouse_left();
    }
    _cadl_ui_just_pressed = _cadl_ui_down && !_cadl_ui_prev_down;
    _cadl_ui_wants_mouse = false;
    if (!_cadl_ui_down) _cadl_ui_active_id = 0;
}

static inline void ui_end(void) {
    _cadl_ui_prev_down = _cadl_ui_down;
    gl_hud_end();
}

static inline bool ui_wants_mouse(void) {
    return _cadl_ui_wants_mouse || _cadl_ui_active_id != 0;
}

static inline void ui_panel(const char *title, float x, float y, float w, float h) {
    if (_cadl_ui_in_rect(_cadl_ui_mx, _cadl_ui_my, x, y, w, h)) _cadl_ui_wants_mouse = true;
#if defined(_WIN32) && !defined(CADL_HEADLESS)
    gl_rect2d(x - 1.0f, y - 1.0f, w + 2.0f, h + 2.0f, 0x2E3D58);
    gl_rect2d(x, y, w, h, 0x131926);
    gl_rect2d(x, y, w, 28.0f, 0x1D283D);
    gl_rect2d(x, y + 27.0f, w, 1.0f, 0x38BDF8);
    if (title && title[0]) {
        gl_text(title, x + 10.0f, y + 8.0f, 1.6f, 0xE2E8F0);
    }
#else
    (void)title;
#endif
}

static inline void ui_label(const char *text, float x, float y, int32_t rgb) {
#if defined(_WIN32) && !defined(CADL_HEADLESS)
    if (text && text[0]) gl_text(text, x, y, 1.5f, rgb);
#else
    (void)text; (void)x; (void)y; (void)rgb;
#endif
}

static inline bool ui_button(const char *label, float x, float y, float w, float h) {
    bool hov = _cadl_ui_in_rect(_cadl_ui_mx, _cadl_ui_my, x, y, w, h);
    if (hov) _cadl_ui_wants_mouse = true;
    bool clicked = hov && _cadl_ui_just_pressed;
#if defined(_WIN32) && !defined(CADL_HEADLESS)
    int32_t bg = (hov && _cadl_ui_down) ? 0x0284C7 : (hov ? 0x2563EB : 0x1E293B);
    int32_t brd = hov ? 0x38BDF8 : 0x334155;
    gl_rect2d(x - 1.0f, y - 1.0f, w + 2.0f, h + 2.0f, brd);
    gl_rect2d(x, y, w, h, bg);
    if (label && label[0]) {
        float ty = floorf(y + (h - 11.0f) * 0.5f);
        gl_text(label, x + 10.0f, ty, 1.5f, 0xF8FAFC);
    }
#else
    (void)label;
#endif
    return clicked;
}

static inline float ui_slider(const char *label, float x, float y, float w, float val, float min_v, float max_v) {
    float track_y = y + 18.0f;
    float track_h = 12.0f;
    uint32_t wid = _cadl_ui_hash(label, x, y);
    bool hov = _cadl_ui_in_rect(_cadl_ui_mx, _cadl_ui_my, x, track_y - 4.0f, w, track_h + 8.0f);
    if (hov) _cadl_ui_wants_mouse = true;
    if (hov && _cadl_ui_just_pressed) _cadl_ui_active_id = wid;
    float out_v = val;
    if (out_v < min_v) out_v = min_v;
    if (out_v > max_v) out_v = max_v;
    if (_cadl_ui_active_id == wid && _cadl_ui_down && w > 1.0f) {
        float t = (_cadl_ui_mx - x) / w;
        if (t < 0.0f) t = 0.0f;
        if (t > 1.0f) t = 1.0f;
        out_v = min_v + t * (max_v - min_v);
    }
#if defined(_WIN32) && !defined(CADL_HEADLESS)
    char buf[128];
    snprintf(buf, sizeof(buf), "%s: %.2f", label ? label : "", out_v);
    gl_text(buf, x, y, 1.4f, 0xCBD5E1);
    float ratio = (max_v > min_v) ? (out_v - min_v) / (max_v - min_v) : 0.0f;
    if (ratio < 0.0f) ratio = 0.0f;
    if (ratio > 1.0f) ratio = 1.0f;
    gl_rect2d(x, track_y, w, track_h, 0x0F172A);
    gl_rect2d(x, track_y, w * ratio, track_h, 0x38BDF8);
    float kx = x + w * ratio - 5.0f;
    gl_rect2d(kx, track_y - 2.0f, 10.0f, track_h + 4.0f, (_cadl_ui_active_id == wid || hov) ? 0xF8FAFC : 0x94A3B8);
#endif
    return out_v;
}

static inline bool ui_checkbox(const char *label, float x, float y, bool checked) {
    float box = 18.0f;
    float hit_w = box + 140.0f;
    bool hov = _cadl_ui_in_rect(_cadl_ui_mx, _cadl_ui_my, x, y, hit_w, box);
    if (hov) _cadl_ui_wants_mouse = true;
    bool out_c = checked;
    if (hov && _cadl_ui_just_pressed) out_c = !out_c;
#if defined(_WIN32) && !defined(CADL_HEADLESS)
    gl_rect2d(x - 1.0f, y - 1.0f, box + 2.0f, box + 2.0f, hov ? 0x38BDF8 : 0x475569);
    gl_rect2d(x, y, box, box, 0x0F172A);
    if (out_c) {
        gl_rect2d(x + 3.0f, y + 3.0f, box - 6.0f, box - 6.0f, 0x22C55E);
    }
    if (label && label[0]) {
        gl_text(label, x + box + 8.0f, y + 3.0f, 1.5f, 0xE2E8F0);
    }
#else
    (void)label;
#endif
    return out_c;
}

static void gl_gltf_draw_anim(int32_t id, float time_sec, float x, float y, float z, float scale, float rx, float ry, float rz, int32_t rgb, int32_t tex_id) {
#if defined(_WIN32) && !defined(CADL_HEADLESS)
    if (id <= 0 || id > _cadl_gltf_count) return;
    _CadlGltfModel *m = &_cadl_gltfs[id - 1];
    glPushMatrix();
    glTranslatef(x, y, z);
    if (ry != 0.0f) glRotatef(ry, 0.0f, 1.0f, 0.0f);
    if (rx != 0.0f) glRotatef(rx, 1.0f, 0.0f, 0.0f);
    if (rz != 0.0f) glRotatef(rz, 0.0f, 0.0f, 1.0f);
    glScalef(scale, scale, scale);
    if (tex_id > 0) { glColor3f(1.0f, 1.0f, 1.0f); gl_tex_bind(tex_id); }
    else { _cadl_gl_color_rgb(rgb); }
    glEnableClientState(GL_VERTEX_ARRAY);
    glEnableClientState(GL_NORMAL_ARRAY);
    glEnableClientState(GL_TEXTURE_COORD_ARRAY);
    GLsizei stride = (GLsizei)(8 * sizeof(float));
    for (int32_t ni = 0; ni < m->node_count; ni++) {
        int32_t mi = m->nodes[ni].mesh_idx;
        if (mi < 0 || mi >= m->mesh_count || m->meshes[mi].vcount <= 0) continue;
        int32_t si = m->nodes[ni].skin_idx;
        if (si >= 0 && m->meshes[mi].is_skinned && _cadl_gltf_eval_skin(m, si, mi, time_sec)) {
            float *v = m->meshes[mi].skinned_verts;
            glVertexPointer(3, GL_FLOAT, stride, v);
            glNormalPointer(GL_FLOAT, stride, v + 3);
            glTexCoordPointer(2, GL_FLOAT, stride, v + 6);
            glDrawArrays(GL_TRIANGLES, 0, m->meshes[mi].vcount);
            continue;
        }
        float t[3], r[4], s[3];
        _cadl_gltf_eval_node(m, ni, time_sec, t, r, s);
        float qx = r[0], qy = r[1], qz = r[2], qw = r[3];
        GLfloat rm[16] = {
            1.0f - 2.0f*(qy*qy + qz*qz), 2.0f*(qx*qy + qz*qw),        2.0f*(qx*qz - qy*qw),        0.0f,
            2.0f*(qx*qy - qz*qw),        1.0f - 2.0f*(qx*qx + qz*qz), 2.0f*(qy*qz + qx*qw),        0.0f,
            2.0f*(qx*qz + qy*qw),        2.0f*(qy*qz - qx*qw),        1.0f - 2.0f*(qx*qx + qy*qy), 0.0f,
            0.0f, 0.0f, 0.0f, 1.0f
        };
        glPushMatrix();
        glTranslatef(t[0], t[1], t[2]);
        glMultMatrixf(rm);
        glScalef(s[0], s[1], s[2]);
        float *v = m->meshes[mi].verts;
        glVertexPointer(3, GL_FLOAT, stride, v);
        glNormalPointer(GL_FLOAT, stride, v + 3);
        glTexCoordPointer(2, GL_FLOAT, stride, v + 6);
        glDrawArrays(GL_TRIANGLES, 0, m->meshes[mi].vcount);
        glPopMatrix();
    }
    glDisableClientState(GL_VERTEX_ARRAY);
    glDisableClientState(GL_NORMAL_ARRAY);
    glDisableClientState(GL_TEXTURE_COORD_ARRAY);
    if (tex_id > 0) gl_tex_bind(0);
    glPopMatrix();
#else
    (void)id;(void)time_sec;(void)x;(void)y;(void)z;(void)scale;(void)rx;(void)ry;(void)rz;(void)rgb;(void)tex_id;
#endif
}

static inline void gl_gltf_draw(int32_t id, float x, float y, float z, float scale, float rx, float ry, float rz, int32_t rgb, int32_t tex_id) {
    gl_gltf_draw_anim(id, 0.0f, x, y, z, scale, rx, ry, rz, rgb, tex_id);
}

// =====================================================================
// CADL v10.3.0: Live DLL/SO Hot-Reload & Persistent State Block Runtime
// =====================================================================
#ifndef _WIN32
#include <dlfcn.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

typedef struct {
    int32_t cap;
    double *slots;
} _CadlHotState;

static inline void *hot_state_alloc(int32_t slots) {
    if (slots < 1) slots = 1;
    _CadlHotState *st = (_CadlHotState *)calloc(1, sizeof(_CadlHotState));
    if (!st) return NULL;
    st->cap = slots;
    st->slots = (double *)calloc((size_t)slots, sizeof(double));
    return (void *)st;
}

static inline void hot_state_free(void *p) {
    if (!p) return;
    _CadlHotState *st = (_CadlHotState *)p;
    free(st->slots);
    free(st);
}

static inline int32_t hot_state_get_i32(void *p, int32_t idx) {
    if (!p) return 0;
    _CadlHotState *st = (_CadlHotState *)p;
    if (idx < 0 || idx >= st->cap) return 0;
    return (int32_t)st->slots[idx];
}

static inline void hot_state_set_i32(void *p, int32_t idx, int32_t val) {
    if (!p) return;
    _CadlHotState *st = (_CadlHotState *)p;
    if (idx < 0 || idx >= st->cap) return;
    st->slots[idx] = (double)val;
}

static inline float hot_state_get_f32(void *p, int32_t idx) {
    if (!p) return 0.0f;
    _CadlHotState *st = (_CadlHotState *)p;
    if (idx < 0 || idx >= st->cap) return 0.0f;
    return (float)st->slots[idx];
}

static inline void hot_state_set_f32(void *p, int32_t idx, float val) {
    if (!p) return;
    _CadlHotState *st = (_CadlHotState *)p;
    if (idx < 0 || idx >= st->cap) return;
    st->slots[idx] = (double)val;
}

typedef struct {
    char src_path[512];
    char shadow_path[560];
    void *handle;
    int64_t last_mtime;
    int64_t last_size;
    int32_t version;
    int32_t seq;
} _CadlHotLib;

static inline int _cadl_hot_stat(const char *path, int64_t *out_mtime, int64_t *out_size) {
#ifdef _WIN32
    WIN32_FILE_ATTRIBUTE_DATA fad;
    if (!GetFileAttributesExA(path, GetFileExInfoStandard, &fad)) return 0;
    uint64_t mt = ((uint64_t)fad.ftLastWriteTime.dwHighDateTime << 32) | (uint64_t)fad.ftLastWriteTime.dwLowDateTime;
    uint64_t sz = ((uint64_t)fad.nFileSizeHigh << 32) | (uint64_t)fad.nFileSizeLow;
    *out_mtime = (int64_t)mt;
    *out_size = (int64_t)sz;
    return 1;
#else
    struct stat st;
    if (stat(path, &st) != 0) return 0;
    *out_mtime = (int64_t)st.st_mtime;
    *out_size = (int64_t)st.st_size;
    return 1;
#endif
}

static inline int _cadl_hot_copy_file(const char *src, const char *dst) {
#ifdef _WIN32
    return CopyFileA(src, dst, FALSE) ? 1 : 0;
#else
    FILE *in = fopen(src, "rb");
    if (!in) return 0;
    FILE *out = fopen(dst, "wb");
    if (!out) { fclose(in); return 0; }
    char buf[16384];
    size_t n;
    while ((n = fread(buf, 1, sizeof(buf), in)) > 0) {
        if (fwrite(buf, 1, n, out) != n) { fclose(in); fclose(out); return 0; }
    }
    fclose(in);
    fclose(out);
    return 1;
#endif
}

static inline void _cadl_hot_unload_only(_CadlHotLib *lib) {
    if (!lib) return;
    if (lib->handle) {
#ifdef _WIN32
        FreeLibrary((HMODULE)lib->handle);
#else
        dlclose(lib->handle);
#endif
        lib->handle = NULL;
    }
    if (lib->shadow_path[0]) {
#ifdef _WIN32
        DeleteFileA(lib->shadow_path);
#else
        remove(lib->shadow_path);
#endif
        lib->shadow_path[0] = '\0';
    }
}

static inline int _cadl_hot_load_now(_CadlHotLib *lib) {
    int64_t mt = 0, sz = 0;
    if (!_cadl_hot_stat(lib->src_path, &mt, &sz) || sz <= 0) return 0;
    int32_t next_seq = lib->seq + 1;
    char new_shadow[560];
#ifdef _WIN32
    unsigned long pid = (unsigned long)GetCurrentProcessId();
    snprintf(new_shadow, sizeof(new_shadow), "%s.hot_%lu_%d.dll", lib->src_path, pid, next_seq);
#else
    unsigned long pid = (unsigned long)getpid();
    snprintf(new_shadow, sizeof(new_shadow), "%s.hot_%lu_%d.so", lib->src_path, pid, next_seq);
#endif
    if (!_cadl_hot_copy_file(lib->src_path, new_shadow)) return 0;
#ifdef _WIN32
    void *h = (void *)LoadLibraryA(new_shadow);
#else
    chmod(new_shadow, 0755);
    void *h = dlopen(new_shadow, RTLD_LAZY | RTLD_LOCAL);
#endif
    if (!h) {
#ifdef _WIN32
        DeleteFileA(new_shadow);
#else
        const char *derr = dlerror();
        if (derr) fprintf(stderr, "[cadl hot] dlopen(%s) failed: %s\n", new_shadow, derr);
        remove(new_shadow);
#endif
        return 0;
    }
    _cadl_hot_unload_only(lib);
    lib->handle = h;
    snprintf(lib->shadow_path, sizeof(lib->shadow_path), "%s", new_shadow);
    lib->last_mtime = mt;
    lib->last_size = sz;
    lib->seq = next_seq;
    lib->version += 1;
    return 1;
}

static inline void *hot_open(const char *path) {
    if (!path || !path[0]) return NULL;
    _CadlHotLib *lib = (_CadlHotLib *)calloc(1, sizeof(_CadlHotLib));
    if (!lib) return NULL;
    snprintf(lib->src_path, sizeof(lib->src_path), "%s", path);
    if (!_cadl_hot_load_now(lib)) {
        free(lib);
        return NULL;
    }
    return (void *)lib;
}

static inline bool hot_reload(void *p) {
    if (!p) return false;
    _CadlHotLib *lib = (_CadlHotLib *)p;
    int64_t mt = 0, sz = 0;
    if (!_cadl_hot_stat(lib->src_path, &mt, &sz) || sz <= 0) return false;
    if (mt == lib->last_mtime && sz == lib->last_size) return false;
    return _cadl_hot_load_now(lib) ? true : false;
}

static inline bool hot_force_reload(void *p) {
    if (!p) return false;
    _CadlHotLib *lib = (_CadlHotLib *)p;
    return _cadl_hot_load_now(lib) ? true : false;
}

static inline int32_t hot_version(void *p) {
    if (!p) return 0;
    return ((_CadlHotLib *)p)->version;
}

static inline void *_cadl_hot_sym(_CadlHotLib *lib, const char *name) {
    if (!lib || !lib->handle || !name) return NULL;
#ifdef _WIN32
    return (void *)GetProcAddress((HMODULE)lib->handle, name);
#else
    return dlsym(lib->handle, name);
#endif
}

static inline int32_t hot_call_i32(void *p, const char *name, int32_t arg) {
    typedef int32_t (*_fn_t)(int32_t);
    void *sym = _cadl_hot_sym((_CadlHotLib *)p, name);
    if (!sym) return 0;
    return ((_fn_t)sym)(arg);
}

static inline float hot_call_f32(void *p, const char *name, float arg) {
    typedef float (*_fn_t)(float);
    void *sym = _cadl_hot_sym((_CadlHotLib *)p, name);
    if (!sym) return 0.0f;
    return ((_fn_t)sym)(arg);
}

static inline int32_t hot_call_state(void *p, const char *name, void *state, float dt) {
    typedef int32_t (*_fn_t)(void *, float);
    void *sym = _cadl_hot_sym((_CadlHotLib *)p, name);
    if (!sym) return 0;
    return ((_fn_t)sym)(state, dt);
}

static inline void hot_close(void *p) {
    if (!p) return;
    _CadlHotLib *lib = (_CadlHotLib *)p;
    _cadl_hot_unload_only(lib);
    free(lib);
}

"""


class CCodegen:
    def __init__(
        self,
        enums: List[EnumDecl],
        structs: List[StructDecl],
        externs: List[ExternFnDecl],
        funcs: List[FnDecl],
        traits: Optional[List[TraitDecl]] = None,
        impls: Optional[List[ImplDecl]] = None,
        debug: bool = False,
        consts: Optional[List[ConstDecl]] = None,
        shared: bool = False,
    ):
        self.shared: bool = shared
        self.split_header: str = ""
        self.module_units: List[Tuple[str, str]] = []
        self.const_decls: List[ConstDecl] = list(_LAST_LOADED_CONSTS) if consts is None else list(consts)
        self.consts: Dict[str, str] = {c.name: c.type_name for c in self.const_decls}
        self.enums = {e.name: e for e in enums}
        self.structs = {s.name: s for s in structs}
        self.externs = {ex.name: ex for ex in externs}
        self.funcs = {f.name: f for f in funcs}
        self.traits: Dict[str, TraitDecl] = {tr.name: tr for tr in (traits or [])}
        self.trait_impls: Dict[str, List[str]] = {}
        for imp in (impls or []):
            if imp.trait_name:
                lst = self.trait_impls.setdefault(imp.trait_name, [])
                if imp.target_type not in lst:
                    lst.append(imp.target_type)
        self.methods, lowered_fns = lower_impls(traits or [], impls or [])
        for lfn in lowered_fns:
            self.funcs[lfn.name] = lfn
        self.lines: List[str] = []
        self.indent = 0
        self.scopes: List[dict] = []
        self.mut_ref_vars: Set[str] = set()
        self.arena_stack: List[str] = []
        self.defer_stack: List[List[object]] = []
        self.auto_free_stack: List[List[Tuple[str, str]]] = []
        self.loop_scope_depths: List[int] = []
        self.loop_label_map: List[Tuple[Optional[str], int, str, str]] = []
        self.current_fn_ret: str = "void"
        self.match_counter: int = 0
        self.try_counter: int = 0
        self.pipe_counter: int = 0
        self.tup_counter: int = 0
        self.hoisted_fns: List[str] = []
        self.current_spawn_handle: Optional[str] = None
        self.clo_counter: int = 0
        self.fn_wrappers: Dict[str, str] = {}
        self.closures: Dict[str, Tuple[ClosureExpr, List[str], str]] = {}
        self.expected_type: Optional[str] = None
        self.uses_openmp: bool = False
        self.debug: bool = debug

    def emit(self, text: str = ""):
        prefix = "    " * self.indent if text else ""
        self.lines.append(prefix + text)

    def _emit_line_directive(self, filename: str, line: int):
        if self.debug and filename and line and line > 0:
            fn_esc = filename.replace("\\", "/")
            self.lines.append(f'#line {line} "{fn_esc}"')

    def _is_heap_container(self, cadl_type: str) -> bool:
        return (cadl_type.startswith("vec<") and cadl_type.endswith(">")) or (
            cadl_type.startswith("map<") and cadl_type.endswith(">")
        )

    def _free_fn_for(self, cadl_type: str) -> str:
        if cadl_type == "vec<str>":
            return "Vec_str_free"
        if cadl_type.startswith("vec<") and cadl_type.endswith(">"):
            return f"{self.vec_mangle(cadl_type[4:-1])}_free"
        if cadl_type.startswith("map<") and cadl_type.endswith(">"):
            kt, vt = cadl_type[4:-1].split(",", 1)
            return f"{self.map_mangle(kt, vt)}_free"
        return ""

    def _register_owned(self, name: str, cadl_type: str):
        if self._is_heap_container(cadl_type) and self.auto_free_stack:
            self.auto_free_stack[-1].append((name, cadl_type))

    def _mark_escaped(self, name: str):
        for scope_owned in reversed(self.auto_free_stack):
            for idx, (vn, _) in enumerate(scope_owned):
                if vn == name:
                    scope_owned.pop(idx)
                    return

    def _find_idents_in_expr(self, node, out: Set[str]):
        if node is None:
            return
        if isinstance(node, list):
            for x in node:
                self._find_idents_in_expr(x, out)
            return
        if isinstance(node, Ident):
            out.add(node.name)
            return
        if isinstance(node, StructLit):
            for _, fv in node.fields:
                self._find_idents_in_expr(fv, out)
            return
        if isinstance(node, TupleLit):
            for e in node.elems:
                self._find_idents_in_expr(e, out)
            return
        if isinstance(node, CallExpr):
            for a in node.args:
                self._find_idents_in_expr(a, out)
            return
        if isinstance(node, EnumVariantExpr):
            for a in node.args:
                self._find_idents_in_expr(a, out)
            return
        if isinstance(node, MethodCall):
            self._find_idents_in_expr(node.obj, out)
            for a in node.args:
                self._find_idents_in_expr(a, out)
            return

    def _emit_auto_frees(self, owned_list: List[Tuple[str, str]]):
        for vname, vtype in reversed(owned_list):
            ffn = self._free_fn_for(vtype)
            if ffn:
                self.emit(f"if ({vname}) {{ {ffn}({vname}); {vname} = NULL; }}")

    def push_scope(self):
        self.scopes.append({})
        self.defer_stack.append([])
        self.auto_free_stack.append([])

    def pop_scope(self):
        self.scopes.pop()
        self.defer_stack.pop()
        self.auto_free_stack.pop()

    def emit_defers_for_current_scope(self):
        if self.defer_stack and self.defer_stack[-1]:
            for d in reversed(self.defer_stack[-1]):
                for s in d.body:
                    self.emit_stmt(s)
        if self.auto_free_stack and self.auto_free_stack[-1]:
            self._emit_auto_frees(self.auto_free_stack[-1])

    def emit_defers_down_to(self, target_depth: int):
        for idx in range(len(self.defer_stack) - 1, target_depth - 1, -1):
            for d in reversed(self.defer_stack[idx]):
                for s in d.body:
                    self.emit_stmt(s)
            if idx < len(self.auto_free_stack) and self.auto_free_stack[idx]:
                self._emit_auto_frees(self.auto_free_stack[idx])

    def emit_all_defers_for_return(self):
        for idx in range(len(self.defer_stack) - 1, -1, -1):
            for d in reversed(self.defer_stack[idx]):
                for s in d.body:
                    self.emit_stmt(s)
            if idx < len(self.auto_free_stack) and self.auto_free_stack[idx]:
                self._emit_auto_frees(self.auto_free_stack[idx])
        for a in reversed(self.arena_stack):
            self.emit(f"cadl_arena_destroy(&{a});")

    def set_var(self, name: str, typ: str):
        self.scopes[-1][name] = typ

    def get_var(self, name: str) -> str:
        for s in reversed(self.scopes):
            if name in s:
                return s[name]
        if name in self.consts:
            return self.consts[name]
        return "i32"

    def vec_mangle(self, elem_t: str) -> str:
        return "Vec_" + _mangle_type_atom(elem_t)

    def map_mangle(self, kt: str, vt: str) -> str:
        return "Map_" + _mangle_type_atom(kt) + "_" + _mangle_type_atom(vt)

    def c_type(self, cadl_type: str) -> str:
        if _is_array_type(cadl_type):
            return _mangle_type_atom(cadl_type)
        if _is_dyn_type(cadl_type):
            return _mangle_type_atom(cadl_type)
        if _is_fn_type(cadl_type):
            return _mangle_type_atom(cadl_type)
        if _is_tuple_type(cadl_type):
            return _mangle_type_atom(cadl_type)
        if cadl_type.startswith("soa<") and cadl_type.endswith(">"):
            return f"{cadl_type[4:-1]}_SOA"
        if cadl_type.startswith("pool<") and cadl_type.endswith(">"):
            return f"{cadl_type[5:-1]}_POOL"
        if cadl_type.startswith("handle<") and cadl_type.endswith(">"):
            return "CadlHandle"
        if cadl_type.startswith("vec<") and cadl_type.endswith(">"):
            return self.vec_mangle(cadl_type[4:-1])
        if cadl_type.startswith("chan<") and cadl_type.endswith(">"):
            return f"Chan_{_mangle_type_atom(cadl_type[5:-1])}"
        if cadl_type.startswith("Task<") and cadl_type.endswith(">"):
            return f"Task_{_mangle_type_atom(cadl_type[5:-1])}"
        if cadl_type.startswith("map<") and cadl_type.endswith(">"):
            kt, vt = cadl_type[4:-1].split(",", 1)
            return self.map_mangle(kt, vt)
        if cadl_type.startswith("Option<") and cadl_type.endswith(">"):
            return self.opt_mangle(cadl_type[7:-1])
        if cadl_type.startswith("Result<") and cadl_type.endswith(">"):
            ok_t, err_t = _split_top_level_args(cadl_type[7:-1])
            return self.res_mangle(ok_t, err_t)
        return TYPE_MAP.get(cadl_type, cadl_type)

    def opt_mangle(self, inner_t: str) -> str:
        return "Opt_" + _mangle_type_atom(inner_t)

    def res_mangle(self, ok_t: str, err_t: str) -> str:
        return "Res_" + _mangle_type_atom(ok_t) + "__" + _mangle_type_atom(err_t)

    def infer_type(self, expr) -> str:
        if isinstance(expr, IntLit):
            return "i32"
        if isinstance(expr, FloatLit):
            return "f32"
        if isinstance(expr, StrLit):
            return "str"
        if isinstance(expr, BoolLit):
            return "bool"
        if isinstance(expr, NullLit):
            return "ptr"
        if isinstance(expr, StructLit):
            return expr.struct_name
        if isinstance(expr, EnumVariantExpr):
            if expr.enum_name.startswith("Option<") and expr.enum_name.endswith(">"):
                ct = self.c_type(expr.enum_name)
                if expr.variant == "Some":
                    return f"(({ct}){{ .is_some = true, .val = {self.emit_expr(expr.args[0])} }})"
                return f"(({ct}){{ .is_some = false }})"
            if expr.enum_name.startswith("Result<") and expr.enum_name.endswith(">"):
                ct = self.c_type(expr.enum_name)
                if expr.variant == "Ok":
                    return f"(({ct}){{ .is_ok = true, .val = {self.emit_expr(expr.args[0])} }})"
                return f"(({ct}){{ .is_ok = false, .err = {self.emit_expr(expr.args[0])} }})"
            if (expr.enum_name, expr.variant) in self.methods:
                return self.methods[(expr.enum_name, expr.variant)].ret_type
            return expr.enum_name
        if isinstance(expr, SoaAlloc):
            return f"soa<{expr.struct_name}>"
        if isinstance(expr, MapAlloc):
            return f"map<{expr.key_type},{expr.val_type}>"
        if isinstance(expr, VecAlloc):
            return f"vec<{expr.elem_type}>"
        if isinstance(expr, ChanAlloc):
            return f"chan<{expr.elem_type}>"
        if isinstance(expr, ArrayRepeatLit):
            if expr.elem_type:
                return f"[{expr.elem_type}; {expr.count}]"
            return f"[{self.infer_type(expr.value)}; {expr.count}]"
        if isinstance(expr, VecLit):
            if getattr(expr, "_is_fixed_array", False) and getattr(expr, "_inferred_type", None):
                return expr._inferred_type
            if expr.elem_type:
                return f"vec<{expr.elem_type}>"
            if expr.elems:
                return f"vec<{self.infer_type(expr.elems[0])}>"
            return self.expected_type or "vec<i32>"
        if isinstance(expr, ClosureExpr):
            if hasattr(expr, "_fn_type") and expr._fn_type:
                return expr._fn_type
            return self.expected_type or "fn()->void"
        if isinstance(expr, IndirectCall):
            if hasattr(expr, "_ret_type") and expr._ret_type:
                return expr._ret_type
            ct = self.infer_type(expr.callee)
            if _is_fn_type(ct):
                return _split_fn_type(ct)[1]
            return "i32"
        if isinstance(expr, TupleLit):
            if self.expected_type and _is_tuple_type(self.expected_type) and len(_split_tuple_types(self.expected_type)) == len(expr.elems):
                return self.expected_type
            return f"({','.join(self.infer_type(e) for e in expr.elems)})"
        if isinstance(expr, FStrExpr):
            return "str"
        if isinstance(expr, PoolAlloc):
            return f"pool<{expr.struct_name}>"
        if isinstance(expr, MethodCall):
            if hasattr(expr, "_inferred_type") and expr._inferred_type:
                return expr._inferred_type
            ot = self.infer_type(expr.obj)
            if ot.startswith("pool<") and ot.endswith(">"):
                sname = ot[5:-1]
                if expr.method == "spawn":
                    return f"handle<{sname}>"
                if expr.method == "alive":
                    return "bool"
                return "void"
            if ot.startswith("chan<") and ot.endswith(">"):
                et = ot[5:-1]
                if expr.method == "send" or expr.method == "is_closed":
                    return "bool"
                if expr.method in ("recv", "try_recv"):
                    return f"Option<{et}>"
                if expr.method == "len":
                    return "i32"
                return "void"
            if ot.startswith("Task<") and ot.endswith(">"):
                et = ot[5:-1]
                if expr.method in ("join", "await"):
                    return et
                if expr.method == "is_done":
                    return "bool"
                return "void"
            if ot.startswith("vec<") and ot.endswith(">"):
                et = ot[4:-1]
                if expr.method == "pop":
                    return et
                return "void"
            if ot.startswith("map<") and ot.endswith(">"):
                _, vt = ot[4:-1].split(",", 1)
                if expr.method == "get":
                    return vt
                if expr.method in ("has", "del"):
                    return "bool"
                return "void"
            if ot.startswith("Option<") and ot.endswith(">"):
                if expr.method in ("is_some", "is_none"): return "bool"
                return ot[7:-1]
            if ot.startswith("Result<") and ot.endswith(">"):
                ok_t, err_t = _split_top_level_args(ot[7:-1])
                if expr.method in ("is_ok", "is_err"): return "bool"
                if expr.method == "unwrap_err": return err_t
                return ok_t
            if _is_dyn_type(ot):
                tdecl = self.traits.get(_dyn_trait_name(ot))
                if tdecl:
                    for tm in tdecl.methods:
                        if tm.name == expr.method:
                            return tm.ret_type
                return "void"
            if ot in self.structs:
                for fn_f, ft_f in self.structs[ot].fields:
                    if fn_f == expr.method and _is_fn_type(ft_f):
                        return _split_fn_type(ft_f)[1]
            if (ot, expr.method) in self.methods:
                return self.methods[(ot, expr.method)].ret_type
            return "void"
        if isinstance(expr, SpawnExpr):
            tret = getattr(expr, "_task_ret", "void") or "void"
            return f"Task<{tret}>"
        if isinstance(expr, TryExpr):
            it = self.infer_type(expr.expr)
            if it.startswith("Option<") and it.endswith(">"):
                return it[7:-1]
            if it.startswith("Result<") and it.endswith(">"):
                return _split_top_level_args(it[7:-1])[0]
            return it
        if isinstance(expr, Ident):
            if expr.name == "None" and self.expected_type:
                return self.expected_type
            return self.get_var(expr.name)
        if isinstance(expr, UnaryOp):
            if hasattr(expr, "_op_ret") and expr._op_ret:
                return expr._op_ret
            t = self.infer_type(expr.expr)
            if expr.op == "-" and (t, "neg") in self.methods:
                return self.methods[(t, "neg")].ret_type
            return "bool" if expr.op == "!" else t
        if isinstance(expr, BinOp):
            if hasattr(expr, "_op_ret") and expr._op_ret:
                return expr._op_ret
            if expr.op in ("==", "!=", "<", "<=", ">", ">=", "&&", "||"):
                return "bool"
            lt, rt = self.infer_type(expr.left), self.infer_type(expr.right)
            mname = _BINOP_METHOD.get(expr.op)
            if lt not in NUMERIC_TYPES and mname and (lt, mname) in self.methods:
                return self.methods[(lt, mname)].ret_type
            if "f64" in (lt, rt):
                return "f64"
            if "f32" in (lt, rt):
                return "f32"
            return lt
        if isinstance(expr, CallExpr):
            if expr.callee == "Some":
                if self.expected_type and self.expected_type.startswith("Option<"):
                    return self.expected_type
                return f"Option<{self.infer_type(expr.args[0])}>"
            if expr.callee in ("Ok", "Err"):
                if self.expected_type and self.expected_type.startswith("Result<"):
                    return self.expected_type
                return self.current_fn_ret
            if expr.callee == "thread_spawn":
                return "i32"
            if expr.callee in BUILTIN_SIGS:
                return BUILTIN_SIGS[expr.callee][1]
            if expr.callee in self.externs:
                return self.externs[expr.callee].ret_type
            vt = self.get_var(expr.callee)
            if _is_fn_type(vt):
                return _split_fn_type(vt)[1]
            if expr.callee in self.closures:
                return self.closures[expr.callee][2]
            if expr.callee in self.funcs:
                return self.funcs[expr.callee].ret_type
            return "i32"
        if isinstance(expr, FieldAccess):
            obj_t = self.infer_type(expr.obj)
            if _is_tuple_type(obj_t) and expr.field.isdigit():
                elems = _split_tuple_types(obj_t)
                idx_t = int(expr.field)
                if 0 <= idx_t < len(elems):
                    return elems[idx_t]
            if obj_t.startswith("pool<") or obj_t.startswith("handle<") or obj_t.startswith("vec<") or obj_t.startswith("map<"):
                return "i32"
            if obj_t.startswith("soa<"):
                if expr.field == "len":
                    return "i32"
                sname = obj_t[4:-1]
                for fn, ft in self.structs[sname].fields:
                    if fn == expr.field:
                        return f"ptr<{ft}>"
            elif _is_array_type(obj_t) and expr.field == "len":
                return "i32"
            elif obj_t in self.structs:
                for fn, ft in self.structs[obj_t].fields:
                    if fn == expr.field:
                        return ft
            return "f32"
        if isinstance(expr, IndexAccess):
            obj_t = self.infer_type(expr.obj)
            if _is_array_type(obj_t):
                return _split_array_type(obj_t)[0]
            if obj_t.startswith("vec<") and obj_t.endswith(">"):
                return obj_t[4:-1]
            if obj_t.startswith("map<") and obj_t.endswith(">"):
                return obj_t[4:-1].split(",", 1)[1]
            if obj_t.startswith("pool<") and obj_t.endswith(">"):
                return obj_t[5:-1]
            if obj_t.startswith("ptr<") and obj_t.endswith(">"):
                return obj_t[4:-1]
            return "f32"
        return "i32"

    def generate(self) -> str:
        if self.debug:
            self.lines.append("#define CADL_DEBUG 1")
        self.lines.append(C_RUNTIME_HEADER)
        _hdr_start_idx = len(self.lines)
        if self.shared:
            self.emit("#ifdef _WIN32")
            self.emit("#define CADL_EXPORT __declspec(dllexport)")
            self.emit("#else")
            self.emit('#define CADL_EXPORT __attribute__((visibility("default")))')
            self.emit("#endif")
            self.emit()

        # CADL v10.2.0: Emit automatic C header #includes and C enum/struct tag bridges
        if _LAST_C_IMPORTS["headers"]:
            self.emit("// Automatic C header interop includes")
            for h_spec, is_sys in _LAST_C_IMPORTS["headers"]:
                if is_sys:
                    self.emit(f"#include <{h_spec}>")
                else:
                    norm_h = h_spec.replace("\\", "/")
                    self.emit(f'#include "{norm_h}"')
            for s in self.structs.values():
                if getattr(s, "is_c_import", False) and not getattr(s, "c_is_typedef", False):
                    self.emit(f"typedef struct {s.name} {s.name};")
            for e in self.enums.values():
                if getattr(e, "is_c_import", False):
                    if not getattr(e, "c_is_typedef", False):
                        self.emit(f"typedef enum {e.name} {e.name};")
                    for v in e.variants:
                        self.emit(f"#ifndef {e.name}_{v}")
                        self.emit(f"#define {e.name}_{v} {v}")
                        self.emit("#endif")
            self.emit()

        # Emit plain unit enums first (zero-overhead C enum)
        has_unit_enum = False
        for e in self.enums.values():
            if getattr(e, "is_c_import", False):
                continue
            if not e.is_tagged():
                variants_c = ", ".join(f"{e.name}_{v}" for v in e.variants)
                self.emit(f"typedef enum {{ {variants_c} }} {e.name};")
                has_unit_enum = True
        if has_unit_enum:
            self.emit()

        # Forward-declare all user structs so fn(...) types can reference them before struct bodies
        for s in self.structs.values():
            if getattr(s, "is_c_import", False):
                continue
            self.emit(f"typedef struct {s.name} {s.name};")
        for tname in self.traits:
            self.emit(f"typedef struct _CadlVTable_{tname} _CadlVTable_{tname};")
            self.emit(f"typedef struct Dyn_{tname} {{ void *_data; const _CadlVTable_{tname} *_vtable; }} Dyn_{tname};")
        if self.structs or self.traits:
            self.emit()

        # Pre-collect fn(...) types & any composite types referenced inside them or structs
        _early_fns: List[str] = []
        _early_arrs: List[str] = []
        _fwd_vecs: List[str] = []
        _fwd_maps: List[Tuple[str, str]] = []
        _fwd_chans: List[str] = []
        _fwd_tasks: List[str] = []
        _fwd_vals: Set[str] = set()
        def _has_user_type(t_chk: str) -> bool:
            if t_chk in self.structs or t_chk in self.enums:
                return True
            if _is_array_type(t_chk):
                return _has_user_type(_split_array_type(t_chk)[0])
            if _is_tuple_type(t_chk):
                return any(_has_user_type(x) for x in _split_tuple_types(t_chk))
            return False
        def _emit_arr_typedef(arr_t: str):
            et, n = _split_array_type(arr_t)
            an = _mangle_type_atom(arr_t)
            ct = self.c_type(et)
            self.emit(f"// Fixed-size stack array {arr_t}")
            self.emit(f"typedef struct {an} {{ {ct} data[{n}]; }} {an};")
            self.emit(f"static inline {ct} *{an}_at({an} *a, int32_t i) {{ if (i < 0 || i >= {n}) {{ fprintf(stderr, \"[CADL Runtime Error] Array index %d out of bounds (len={n})\\n\", i); exit(1); }} return &a->data[i]; }}")
            self.emit(f"static inline {ct} {an}_get({an} a, int32_t i) {{ if (i < 0 || i >= {n}) {{ fprintf(stderr, \"[CADL Runtime Error] Array index %d out of bounds (len={n})\\n\", i); exit(1); }} return a.data[i]; }}")
            if self.debug:
                self.emit(f"static inline {ct} *{an}_at_dbg({an} *a, int32_t i, const char *f, int l) {{ int32_t idx = cadl_dbg_bounds_check(i, {n}, \"{arr_t}\", f, l); return &a->data[idx]; }}")
                self.emit(f"static inline {ct} {an}_get_dbg({an} a, int32_t i, const char *f, int l) {{ int32_t idx = cadl_dbg_bounds_check(i, {n}, \"{arr_t}\", f, l); return a.data[idx]; }}")
        def _pre_collect(t: str):
            if not t:
                return
            if _is_array_type(t):
                et, _ = _split_array_type(t)
                _pre_collect(et)
                if not _has_user_type(et) and t not in _early_arrs:
                    _early_arrs.append(t)
            elif _is_fn_type(t):
                ps, rt = _split_fn_type(t)
                for p in ps:
                    _pre_collect(p)
                _pre_collect(rt)
                if t not in _early_fns:
                    _early_fns.append(t)
            elif _is_tuple_type(t):
                for e in _split_tuple_types(t):
                    _pre_collect(e)
                _fwd_vals.add(_mangle_type_atom(t))
            elif t.startswith("vec<") and t.endswith(">"):
                et = t[4:-1]
                _pre_collect(et)
                if et != "str" and et not in _fwd_vecs:
                    _fwd_vecs.append(et)
            elif t.startswith("chan<") and t.endswith(">"):
                et = t[5:-1]
                _pre_collect(et)
                _pre_collect(f"Option<{et}>")
                if et not in _fwd_chans:
                    _fwd_chans.append(et)
            elif t.startswith("Task<") and t.endswith(">"):
                et = t[5:-1]
                if et != "void":
                    _pre_collect(et)
                if et not in _fwd_tasks:
                    _fwd_tasks.append(et)
            elif t.startswith("map<") and t.endswith(">"):
                kt, vt = t[4:-1].split(",", 1)
                _pre_collect(vt)
                if (kt, vt) not in _fwd_maps:
                    _fwd_maps.append((kt, vt))
            elif t.startswith("Option<") and t.endswith(">"):
                et = t[7:-1]
                _pre_collect(et)
                _fwd_vals.add(self.opt_mangle(et))
            elif t.startswith("Result<") and t.endswith(">"):
                ok_t, err_t = _split_top_level_args(t[7:-1])
                _pre_collect(ok_t)
                _pre_collect(err_t)
                _fwd_vals.add(self.res_mangle(ok_t, err_t))
        def _pre_walk(node):
            if node is None:
                return
            if isinstance(node, list):
                for x in node:
                    _pre_walk(x)
                return
            if isinstance(node, ClosureExpr) and hasattr(node, "_fn_type") and node._fn_type:
                _pre_collect(node._fn_type)
            if isinstance(node, ArrayRepeatLit) and node.elem_type:
                _pre_collect(f"[{node.elem_type}; {node.count}]")
            if isinstance(node, VecLit) and getattr(node, "_is_fixed_array", False) and getattr(node, "_inferred_type", None):
                _pre_collect(node._inferred_type)
            if isinstance(node, VecAlloc):
                _pre_collect(f"vec<{node.elem_type}>")
            if isinstance(node, ChanAlloc):
                _pre_collect(f"chan<{node.elem_type}>")
            if isinstance(node, SpawnExpr):
                tret = getattr(node, "_task_ret", "void") or "void"
                _pre_collect(f"Task<{tret}>")
            if isinstance(node, MapAlloc):
                _pre_collect(f"map<{node.key_type},{node.val_type}>")
            if isinstance(node, LetStmt) and node.type_name:
                _pre_collect(node.type_name)
            if isinstance(node, LetTupleStmt):
                if node.tuple_type: _pre_collect(node.tuple_type)
                for tn in node.type_names:
                    if tn: _pre_collect(tn)
            if hasattr(node, "__dict__"):
                for v in node.__dict__.values():
                    if isinstance(v, (list, LetStmt, LetTupleStmt, AssignStmt, ArenaStmt, ForRangeStmt, ForInStmt, BreakStmt, ContinueStmt, WhileStmt, IfStmt, IfLetStmt, MatchStmt, MatchArm, ReturnStmt, DeferStmt, ExprStmt, EnumVariantExpr, StructLit, TryExpr, ClosureExpr, SpawnExpr, VecAlloc, ChanAlloc, VecLit, ArrayRepeatLit, TupleLit, FStrExpr, MapAlloc, CallExpr, IndirectCall, MethodCall, BinOp, UnaryOp, FieldAccess, IndexAccess)):
                        _pre_walk(v)
        for s in self.structs.values():
            for _, ft in s.fields:
                _pre_collect(ft)
        for c in self.const_decls:
            _pre_collect(c.type_name)
        for fn in self.funcs.values():
            _pre_collect(fn.ret_type)
            for p_item in fn.params:
                _pre_collect(p_item.type_name)
            _pre_walk(fn.body)

        for et in _fwd_chans:
            cn = f"Chan_{_mangle_type_atom(et)}"
            self.emit(f"typedef _CadlTypedChan *{cn};")
        for et in _fwd_tasks:
            tn_k = f"Task_{_mangle_type_atom(et)}"
            self.emit(f"typedef _CadlTaskHandle *{tn_k};")
        for et in _fwd_vecs:
            vn = self.vec_mangle(et)
            self.emit(f"typedef struct {vn}_Data {vn}_Data;")
            self.emit(f"typedef {vn}_Data *{vn};")
        for kt, vt in _fwd_maps:
            mn = self.map_mangle(kt, vt)
            self.emit(f"typedef struct {mn}_Data {mn}_Data;")
            self.emit(f"typedef {mn}_Data *{mn};")
        for vn_fwd in sorted(_fwd_vals):
            self.emit(f"typedef struct {vn_fwd} {vn_fwd};")
        for arr_t in _early_arrs:
            _emit_arr_typedef(arr_t)
        for ft_str in _early_fns:
            fn_m = _mangle_type_atom(ft_str)
            ps, rt = _split_fn_type(ft_str)
            c_ps = ", ".join(["void *"] + [self.c_type(p) for p in ps])
            self.emit(f"typedef struct {fn_m} {{ {self.c_type(rt)} (*call)({c_ps}); void *_env; }} {fn_m};")
        if _fwd_vecs or _fwd_maps or _fwd_vals or _early_fns or _early_arrs:
            self.emit()

        # Emit structs & SoA twins
        for s in self.structs.values():
            if not getattr(s, "is_c_import", False):
                self.emit(f"struct {s.name} {{")
                self.indent += 1
                for fname, ftype in s.fields:
                    self.emit(f"{self.c_type(ftype)} {fname};")
                self.indent -= 1
                self.emit("};")
                self.emit()

            self.emit("typedef struct {")
            self.indent += 1
            self.emit("int32_t len;")
            for fname, ftype in s.fields:
                self.emit(f"{self.c_type(ftype)} *restrict {fname};")
            self.indent -= 1
            self.emit(f"}} {s.name}_SOA_Data;")
            self.emit(f"typedef {s.name}_SOA_Data *{s.name}_SOA;")
            self.emit()

            self.emit(f"static inline {s.name}_SOA {s.name}_soa_create(CadlArena *a, int32_t len) {{")
            self.indent += 1
            self.emit(f"{s.name}_SOA s = ({s.name}_SOA)cadl_arena_alloc(a, sizeof({s.name}_SOA_Data));")
            self.emit("s->len = len;")
            for fname, ftype in s.fields:
                ct = self.c_type(ftype)
                self.emit(f"s->{fname} = ({ct} *)cadl_arena_alloc(a, (size_t)len * sizeof({ct}));")
            self.emit("return s;")
            self.indent -= 1
            self.emit("}")
            self.emit()

            # Safe Generational Entity Pool for struct (8-byte pointer handle to arena-backed pool)
            sn = s.name
            self.emit(f"typedef struct {{ int32_t cap; int32_t count; {sn} *data; uint32_t *gen; uint8_t *alive; }} {sn}_POOL_Data;")
            self.emit(f"typedef {sn}_POOL_Data *{sn}_POOL;")
            self.emit(f"static inline {sn}_POOL {sn}_pool_create(CadlArena *a, int32_t cap) {{")
            self.indent += 1
            self.emit(f"{sn}_POOL p = ({sn}_POOL)cadl_arena_alloc(a, sizeof({sn}_POOL_Data));")
            self.emit("p->cap = cap;")
            self.emit("p->count = 0;")
            self.emit(f"p->data = ({sn} *)cadl_arena_alloc(a, (size_t)cap * sizeof({sn}));")
            self.emit("p->gen = (uint32_t *)cadl_arena_alloc(a, (size_t)cap * sizeof(uint32_t));")
            self.emit("p->alive = (uint8_t *)cadl_arena_alloc(a, (size_t)cap * sizeof(uint8_t));")
            self.emit(f"memset(p->data, 0, (size_t)cap * sizeof({sn}));")
            self.emit("memset(p->alive, 0, (size_t)cap);")
            self.emit("for (int32_t i = 0; i < cap; i++) p->gen[i] = 1u;")
            self.emit("return p;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline CadlHandle {sn}_pool_spawn({sn}_POOL p) {{")
            self.indent += 1
            self.emit("for (int32_t i = 0; i < p->cap; i++) {")
            self.indent += 1
            self.emit("if (!p->alive[i]) {")
            self.indent += 1
            self.emit(f"p->alive[i] = 1; p->count++; memset(&p->data[i], 0, sizeof({sn}));")
            self.emit("CadlHandle h = { i, p->gen[i] }; return h;")
            self.indent -= 1
            self.emit("}")
            self.indent -= 1
            self.emit("}")
            self.emit("CadlHandle invalid = { -1, 0u }; return invalid;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline bool {sn}_pool_alive({sn}_POOL p, CadlHandle h) {{")
            self.indent += 1
            self.emit("return p != NULL && h.idx >= 0 && h.idx < p->cap && p->alive[h.idx] && p->gen[h.idx] == h.gen;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline void {sn}_pool_despawn({sn}_POOL p, CadlHandle h) {{")
            self.indent += 1
            self.emit(f"if ({sn}_pool_alive(p, h)) {{ p->alive[h.idx] = 0; p->gen[h.idx]++; p->count--; }}")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline {sn} *{sn}_pool_at({sn}_POOL p, CadlHandle h) {{")
            self.indent += 1
            self.emit(f"if (!{sn}_pool_alive(p, h)) {{")
            self.indent += 1
            self.emit(f'fprintf(stderr, "CADL Safety Panic: Use-after-free on handle<{sn}> (slot %d, handle gen %u != live gen %u)!\\n", h.idx, h.gen, (p != NULL && h.idx >= 0 && h.idx < p->cap) ? p->gen[h.idx] : 0u);')
            self.emit("_CADL_PANIC_EXIT();")
            self.indent -= 1
            self.emit("}")
            self.emit("return &p->data[h.idx];")
            self.indent -= 1
            self.emit("}")
            self.emit()

        # Emit tagged-union enums (after structs so payloads can hold structs)
        for e in self.enums.values():
            if e.is_tagged():
                tags_c = ", ".join(f"{e.name}_TAG_{v}" for v in e.variants)
                self.emit(f"// Tagged-union enum {e.name}")
                self.emit(f"typedef enum {{ {tags_c} }} {e.name}_Tag;")
                self.emit("typedef struct {")
                self.indent += 1
                self.emit(f"{e.name}_Tag tag;")
                self.emit("union {")
                self.indent += 1
                for v in e.variants:
                    ptypes = e.payloads.get(v, [])
                    if ptypes:
                        fields_c = " ".join(f"{self.c_type(pt)} _{i};" for i, pt in enumerate(ptypes))
                        self.emit(f"struct {{ {fields_c} }} {v};")
                self.indent -= 1
                self.emit("} data;")
                self.indent -= 1
                self.emit(f"}} {e.name};")
                self.emit()

        # Emit dynamic Vec<T>, Map<K,V>, Option<T>, Result<T,E>, and Tuple types in dependency order
        vec_elems: List[str] = []
        map_pairs: List[Tuple[str, str]] = []
        chan_elems: List[str] = []
        task_elems: List[str] = []
        opt_elems: List[str] = []
        res_pairs: List[Tuple[str, str]] = []
        tuple_types: List[str] = []
        arr_types: List[str] = list(_early_arrs)
        val_order: List[Tuple[str, object]] = []
        def _collect_t(t: str):
            if not t:
                return
            if _is_array_type(t):
                et, _ = _split_array_type(t)
                _collect_t(et)
                if t not in arr_types:
                    arr_types.append(t)
                    val_order.append(("arr", t))
            elif _is_tuple_type(t):
                for e in _split_tuple_types(t):
                    _collect_t(e)
                if t not in tuple_types:
                    tuple_types.append(t)
                    val_order.append(("tuple", t))
            elif t.startswith("vec<") and t.endswith(">"):
                et = t[4:-1]
                _collect_t(et)
                if et != "str" and et not in vec_elems:
                    vec_elems.append(et)
            elif t.startswith("chan<") and t.endswith(">"):
                et = t[5:-1]
                _collect_t(et)
                _collect_t(f"Option<{et}>")
                if et not in chan_elems:
                    chan_elems.append(et)
            elif t.startswith("Task<") and t.endswith(">"):
                et = t[5:-1]
                if et != "void":
                    _collect_t(et)
                if et not in task_elems:
                    task_elems.append(et)
            elif t.startswith("map<") and t.endswith(">"):
                kt, vt = t[4:-1].split(",", 1)
                _collect_t(vt)
                if (kt, vt) not in map_pairs:
                    map_pairs.append((kt, vt))
            elif t.startswith("Option<") and t.endswith(">"):
                et = t[7:-1]
                _collect_t(et)
                if et not in opt_elems:
                    opt_elems.append(et)
                    val_order.append(("opt", et))
            elif t.startswith("Result<") and t.endswith(">"):
                ok_t, err_t = _split_top_level_args(t[7:-1])
                _collect_t(ok_t)
                _collect_t(err_t)
                if (ok_t, err_t) not in res_pairs:
                    res_pairs.append((ok_t, err_t))
                    val_order.append(("res", (ok_t, err_t)))
        def _walk_node(node):
            if node is None:
                return
            if isinstance(node, list):
                for x in node:
                    _walk_node(x)
                return
            if isinstance(node, ArrayRepeatLit) and node.elem_type:
                _collect_t(f"[{node.elem_type}; {node.count}]")
            if isinstance(node, VecLit) and getattr(node, "_is_fixed_array", False) and getattr(node, "_inferred_type", None):
                _collect_t(node._inferred_type)
            if isinstance(node, VecAlloc):
                _collect_t(f"vec<{node.elem_type}>")
            if isinstance(node, ChanAlloc):
                _collect_t(f"chan<{node.elem_type}>")
            if isinstance(node, SpawnExpr):
                tret = getattr(node, "_task_ret", "void") or "void"
                _collect_t(f"Task<{tret}>")
            if isinstance(node, MapAlloc):
                _collect_t(f"map<{node.key_type},{node.val_type}>")
            if isinstance(node, StructLit):
                for _, fv in node.fields:
                    _walk_node(fv)
            if isinstance(node, EnumVariantExpr):
                if node.enum_name.startswith("Option<") or node.enum_name.startswith("Result<"):
                    _collect_t(node.enum_name)
            if isinstance(node, LetStmt) and node.type_name:
                _collect_t(node.type_name)
            if isinstance(node, LetTupleStmt):
                if node.tuple_type:
                    _collect_t(node.tuple_type)
                for tn in node.type_names:
                    if tn:
                        _collect_t(tn)
            if isinstance(node, TupleLit):
                _collect_t(f"({','.join(self.infer_type(e) for e in node.elems)})")
            if hasattr(node, "_inferred_type") and node._inferred_type:
                _collect_t(node._inferred_type)
            if hasattr(node, "__dict__"):
                for v in node.__dict__.values():
                    if isinstance(v, (list, LetStmt, LetTupleStmt, AssignStmt, ArenaStmt, ForRangeStmt, ForInStmt, BreakStmt, ContinueStmt, WhileStmt, IfStmt, IfLetStmt, MatchStmt, MatchArm, ReturnStmt, DeferStmt, ExprStmt, EnumVariantExpr, StructLit, TryExpr, ClosureExpr, SpawnExpr, VecAlloc, ChanAlloc, VecLit, ArrayRepeatLit, TupleLit, FStrExpr, MapAlloc, CallExpr, MethodCall, BinOp, UnaryOp, FieldAccess, IndexAccess)):
                        _walk_node(v)
        for s in self.structs.values():
            for _, ft in s.fields:
                _collect_t(ft)
        for c in self.const_decls:
            _collect_t(c.type_name)
            _walk_node(c.expr)
        for fn in self.funcs.values():
            _collect_t(fn.ret_type)
            for p_item in fn.params:
                _collect_t(p_item.type_name)
            _walk_node(fn.body)

        # Forward-declare any vec/map pointer typedefs not yet declared so tuples/Options/Results can hold them
        for et in vec_elems:
            if et not in _fwd_vecs:
                vn = self.vec_mangle(et)
                self.emit(f"typedef struct {vn}_Data {vn}_Data;")
                self.emit(f"typedef {vn}_Data *{vn};")
                _fwd_vecs.append(et)
        for kt, vt in map_pairs:
            if (kt, vt) not in _fwd_maps:
                mn = self.map_mangle(kt, vt)
                self.emit(f"typedef struct {mn}_Data {mn}_Data;")
                self.emit(f"typedef {mn}_Data *{mn};")
                _fwd_maps.append((kt, vt))

        for kind, payload in val_order:
            if kind == "arr":
                _emit_arr_typedef(payload)
                self.emit()
            elif kind == "tuple":
                t_str = payload
                tn = _mangle_type_atom(t_str)
                elems = _split_tuple_types(t_str)
                fields_c = " ".join(f"{self.c_type(e)} _{i};" for i, e in enumerate(elems))
                self.emit(f"// Tuple {t_str}")
                self.emit(f"struct {tn} {{ {fields_c} }};")
                if tn not in _fwd_vals:
                    self.emit(f"typedef struct {tn} {tn};")
                self.emit()
            elif kind == "opt":
                et = payload
                on = self.opt_mangle(et)
                ct = self.c_type(et)
                self.emit(f"// Built-in Option<{et}>")
                self.emit(f"struct {on} {{ bool is_some; {ct} val; }};")
                if on not in _fwd_vals:
                    self.emit(f"typedef struct {on} {on};")
                self.emit(f"static inline {ct} {on}_unwrap({on} o) {{ if (!o.is_some) {{ fprintf(stderr, \"CADL Panic: called Option<{et}>::unwrap() on None\\n\"); _CADL_PANIC_EXIT(); }} return o.val; }}")
                self.emit(f"static inline {ct} {on}_unwrap_dbg({on} o, const char *f, int line) {{ if (!o.is_some) {{ fprintf(stderr, \"CADL Debug Panic [%s:%d]: called Option<{et}>::unwrap() on None\\n\", f, line); _CADL_PANIC_EXIT(); }} return o.val; }}")
                self.emit(f"static inline {ct} {on}_unwrap_or({on} o, {ct} def) {{ return o.is_some ? o.val : def; }}")
                self.emit()
            elif kind == "res":
                ok_t, err_t = payload
                rn = self.res_mangle(ok_t, err_t)
                ct_ok = self.c_type(ok_t)
                ct_err = self.c_type(err_t)
                self.emit(f"// Built-in Result<{ok_t}, {err_t}>")
                self.emit(f"struct {rn} {{ bool is_ok; {ct_ok} val; {ct_err} err; }};")
                if rn not in _fwd_vals:
                    self.emit(f"typedef struct {rn} {rn};")
                self.emit(f"static inline {ct_ok} {rn}_unwrap({rn} r) {{ if (!r.is_ok) {{ fprintf(stderr, \"CADL Panic: called Result<{ok_t}, {err_t}>::unwrap() on Err\\n\"); _CADL_PANIC_EXIT(); }} return r.val; }}")
                self.emit(f"static inline {ct_ok} {rn}_unwrap_dbg({rn} r, const char *f, int line) {{ if (!r.is_ok) {{ fprintf(stderr, \"CADL Debug Panic [%s:%d]: called Result<{ok_t}, {err_t}>::unwrap() on Err\\n\", f, line); _CADL_PANIC_EXIT(); }} return r.val; }}")
                self.emit(f"static inline {ct_ok} {rn}_unwrap_or({rn} r, {ct_ok} def) {{ return r.is_ok ? r.val : def; }}")
                self.emit(f"static inline {ct_err} {rn}_unwrap_err({rn} r) {{ if (r.is_ok) {{ fprintf(stderr, \"CADL Panic: called Result<{ok_t}, {err_t}>::unwrap_err() on Ok\\n\"); _CADL_PANIC_EXIT(); }} return r.err; }}")
                self.emit(f"static inline {ct_err} {rn}_unwrap_err_dbg({rn} r, const char *f, int line) {{ if (r.is_ok) {{ fprintf(stderr, \"CADL Debug Panic [%s:%d]: called Result<{ok_t}, {err_t}>::unwrap_err() on Ok\\n\", f, line); _CADL_PANIC_EXIT(); }} return r.err; }}")
                self.emit()

        for et in chan_elems:
            cn = f"Chan_{_mangle_type_atom(et)}"
            ct = self.c_type(et)
            on = self.opt_mangle(et)
            if et not in _fwd_chans:
                self.emit(f"typedef _CadlTypedChan *{cn};")
                _fwd_chans.append(et)
            self.emit(f"// Typed channel chan<{et}>")
            self.emit(f"static inline {cn} {cn}_create(int32_t cap) {{ return ({cn})_cadl_tchan_create(sizeof({ct}), cap); }}")
            self.emit(f"static inline bool {cn}_send({cn} c, {ct} val) {{ return _cadl_tchan_send(c, &val); }}")
            self.emit(f"static inline {on} {cn}_recv({cn} c) {{ {ct} _v; if (_cadl_tchan_recv(c, &_v)) return (({on}){{ .is_some = true, .val = _v }}); return (({on}){{ .is_some = false }}); }}")
            self.emit(f"static inline {on} {cn}_try_recv({cn} c) {{ {ct} _v; if (_cadl_tchan_try_recv(c, &_v)) return (({on}){{ .is_some = true, .val = _v }}); return (({on}){{ .is_some = false }}); }}")
            self.emit()
        for et in task_elems:
            tn_k = f"Task_{_mangle_type_atom(et)}"
            if et not in _fwd_tasks:
                self.emit(f"typedef _CadlTaskHandle *{tn_k};")
                _fwd_tasks.append(et)
            self.emit(f"// Typed task handle Task<{et}>")
            if et == "void":
                self.emit(f"static inline void {tn_k}_join({tn_k} h) {{ _cadl_thandle_join(h, NULL); }}")
            else:
                ct = self.c_type(et)
                self.emit(f"static inline {ct} {tn_k}_join({tn_k} h) {{ {ct} _v; _cadl_thandle_join(h, &_v); return _v; }}")
            self.emit()

        for et in vec_elems:
            vn = self.vec_mangle(et)
            ct = self.c_type(et)
            self.emit(f"// Dynamic growable vec<{et}>")
            self.emit(f"struct {vn}_Data {{ int32_t len; int32_t cap; {ct} *data; }};")
            if et not in _fwd_vecs:
                self.emit(f"typedef struct {vn}_Data {vn}_Data;")
                self.emit(f"typedef {vn}_Data *{vn};")
            self.emit(f"static inline {vn} {vn}_create(void) {{")
            self.indent += 1
            self.emit(f"{vn} v = ({vn})malloc(sizeof({vn}_Data));")
            self.emit(f"v->len = 0; v->cap = 8; v->data = ({ct} *)malloc((size_t)v->cap * sizeof({ct}));")
            if self.debug:
                self.emit("cadl_dbg_track_alloc();")
            self.emit("return v;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline void {vn}_push({vn} v, {ct} val) {{")
            self.indent += 1
            self.emit(f"if (v->len >= v->cap) {{ v->cap = v->cap > 0 ? v->cap * 2 : 8; v->data = ({ct} *)realloc(v->data, (size_t)v->cap * sizeof({ct})); }}")
            self.emit("v->data[v->len++] = val;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline {ct} {vn}_pop({vn} v) {{")
            self.indent += 1
            self.emit(f'if (v->len <= 0) {{ fprintf(stderr, "CADL Safety Panic: pop() on empty vec<{et}>!\\n"); _CADL_PANIC_EXIT(); }}')
            self.emit("return v->data[--v->len];")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline void {vn}_clear({vn} v) {{ v->len = 0; }}")
            if self.debug:
                self.emit(f"static inline void {vn}_free({vn} v) {{ if (v) {{ cadl_dbg_track_free(); free(v->data); v->data = NULL; v->len = 0; v->cap = 0; free(v); }} }}")
            else:
                self.emit(f"static inline void {vn}_free({vn} v) {{ if (v) {{ free(v->data); v->data = NULL; v->len = 0; v->cap = 0; free(v); }} }}")
            self.emit(f"static inline {ct} *{vn}_at({vn} v, int32_t i) {{")
            self.indent += 1
            self.emit(f'if (!v || i < 0 || i >= v->len) {{ fprintf(stderr, "CADL Safety Panic: vec<{et}> index %d out of bounds (len %d)!\\n", i, v ? v->len : 0); _CADL_PANIC_EXIT(); }}')
            self.emit("return &v->data[i];")
            self.indent -= 1
            self.emit("}")
            if self.debug:
                self.emit(f"static inline {ct} *{vn}_at_dbg({vn} v, int32_t i, const char *f, int line) {{")
                self.indent += 1
                self.emit(f'if (!v || i < 0 || i >= v->len) {{ fprintf(stderr, "CADL Debug Panic [%s:%d]: vec<{et}> index %d out of bounds (len %d)\\n", f, line, i, v ? v->len : 0); _CADL_PANIC_EXIT(); }}')
                self.emit("return &v->data[i];")
                self.indent -= 1
                self.emit("}")
            self.emit()

        # Emit open-addressing FNV-1a hash maps Map_str_<V>
        for kt, vt in map_pairs:
            mn = self.map_mangle(kt, vt)
            ct = self.c_type(vt)
            self.emit(f"// Hash map map<{kt}, {vt}> (FNV-1a open addressing, auto-resizing)")
            self.emit(f"struct {mn}_Data {{ int32_t len; int32_t cap; uint8_t *state; char **keys; {ct} *vals; }};")
            if (kt, vt) not in _fwd_maps:
                self.emit(f"typedef struct {mn}_Data {mn}_Data;")
                self.emit(f"typedef {mn}_Data *{mn};")
            self.emit(f"static inline {mn} {mn}_create(void) {{")
            self.indent += 1
            self.emit(f"{mn} m = ({mn})malloc(sizeof({mn}_Data));")
            self.emit("m->len = 0; m->cap = 16;")
            self.emit("m->state = (uint8_t *)calloc((size_t)m->cap, 1);")
            self.emit("m->keys = (char **)calloc((size_t)m->cap, sizeof(char *));")
            self.emit(f"m->vals = ({ct} *)calloc((size_t)m->cap, sizeof({ct}));")
            if self.debug:
                self.emit("cadl_dbg_track_alloc();")
            self.emit("return m;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline void {mn}_rehash({mn} m, int32_t new_cap) {{")
            self.indent += 1
            self.emit("uint8_t *ns = (uint8_t *)calloc((size_t)new_cap, 1);")
            self.emit("char **nk = (char **)calloc((size_t)new_cap, sizeof(char *));")
            self.emit(f"{ct} *nv = ({ct} *)calloc((size_t)new_cap, sizeof({ct}));")
            self.emit("uint32_t mask = (uint32_t)(new_cap - 1);")
            self.emit("for (int32_t i = 0; i < m->cap; i++) {")
            self.indent += 1
            self.emit("if (m->state[i] == 1) {")
            self.indent += 1
            self.emit("uint32_t idx = _cadl_hash_str(m->keys[i]) & mask;")
            self.emit("while (ns[idx] == 1) idx = (idx + 1u) & mask;")
            self.emit("ns[idx] = 1; nk[idx] = m->keys[i]; nv[idx] = m->vals[i];")
            self.indent -= 1
            self.emit("}")
            self.indent -= 1
            self.emit("}")
            self.emit("free(m->state); free(m->keys); free(m->vals);")
            self.emit("m->state = ns; m->keys = nk; m->vals = nv; m->cap = new_cap;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline void {mn}_set({mn} m, const char *key, {ct} val) {{")
            self.indent += 1
            self.emit('if (!key) key = "";')
            self.emit(f"if ((m->len + 1) * 10 >= m->cap * 7) {mn}_rehash(m, m->cap * 2);")
            self.emit("uint32_t mask = (uint32_t)(m->cap - 1);")
            self.emit("uint32_t idx = _cadl_hash_str(key) & mask;")
            self.emit("int32_t first_tomb = -1;")
            self.emit("for (;;) {")
            self.indent += 1
            self.emit("if (m->state[idx] == 0) {")
            self.indent += 1
            self.emit("int32_t dst = (first_tomb >= 0) ? first_tomb : (int32_t)idx;")
            self.emit("m->state[dst] = 1; m->keys[dst] = _cadl_strdup(key); m->vals[dst] = val; m->len++; return;")
            self.indent -= 1
            self.emit("} else if (m->state[idx] == 2) {")
            self.indent += 1
            self.emit("if (first_tomb < 0) first_tomb = (int32_t)idx;")
            self.indent -= 1
            self.emit("} else if (strcmp(m->keys[idx], key) == 0) {")
            self.indent += 1
            self.emit("m->vals[idx] = val; return;")
            self.indent -= 1
            self.emit("}")
            self.emit("idx = (idx + 1u) & mask;")
            self.indent -= 1
            self.emit("}")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline int32_t {mn}_find({mn} m, const char *key) {{")
            self.indent += 1
            self.emit("if (!m || !key) return -1;")
            self.emit("uint32_t mask = (uint32_t)(m->cap - 1);")
            self.emit("uint32_t idx = _cadl_hash_str(key) & mask;")
            self.emit("for (int32_t probe = 0; probe < m->cap; probe++) {")
            self.indent += 1
            self.emit("if (m->state[idx] == 0) return -1;")
            self.emit("if (m->state[idx] == 1 && strcmp(m->keys[idx], key) == 0) return (int32_t)idx;")
            self.emit("idx = (idx + 1u) & mask;")
            self.indent -= 1
            self.emit("}")
            self.emit("return -1;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline bool {mn}_has({mn} m, const char *key) {{ return {mn}_find(m, key) >= 0; }}")
            self.emit(f"static inline {ct} *{mn}_at({mn} m, const char *key) {{")
            self.indent += 1
            self.emit(f"int32_t idx = {mn}_find(m, key);")
            self.emit(f'if (idx < 0) {{ fprintf(stderr, "CADL Safety Panic: Key [%s] not found in map<{kt}, {vt}>!\\n", key ? key : ""); _CADL_PANIC_EXIT(); }}')
            self.emit("return &m->vals[idx];")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline {ct} {mn}_get({mn} m, const char *key) {{ return *{mn}_at(m, key); }}")
            self.emit(f"static inline bool {mn}_del({mn} m, const char *key) {{")
            self.indent += 1
            self.emit(f"int32_t idx = {mn}_find(m, key);")
            self.emit("if (idx < 0) return false;")
            self.emit("free(m->keys[idx]); m->keys[idx] = NULL; m->state[idx] = 2; m->len--; return true;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline void {mn}_clear({mn} m) {{")
            self.indent += 1
            self.emit("for (int32_t i = 0; i < m->cap; i++) { if (m->state[i] == 1) { free(m->keys[i]); m->keys[i] = NULL; } m->state[i] = 0; }")
            self.emit("m->len = 0;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline void {mn}_free({mn} m) {{")
            self.indent += 1
            if self.debug:
                self.emit(f"if (m) {{ cadl_dbg_track_free(); {mn}_clear(m); free(m->state); free(m->keys); free(m->vals); free(m); }}")
            else:
                self.emit(f"if (m) {{ {mn}_clear(m); free(m->state); free(m->keys); free(m->vals); free(m); }}")
            self.indent -= 1
            self.emit("}")
            self.emit()

        # Emit extern "C" declarations (skipping symbols already in included standard/C headers)
        for ex in self.externs.values():
            if ex.name in ALREADY_DECLARED_C or getattr(ex, "is_c_import", False):
                continue
            params_c = [
                f"{self.c_type(f'soa<{p.type_name}>' if p.is_soa else p.type_name)} {p.name}"
                for p in ex.params
            ]
            sig = ", ".join(params_c) if params_c else "void"
            self.emit(f"extern {self.c_type(ex.ret_type)} {ex.name}({sig});")
        if self.externs:
            self.emit()

        # Module-level constants
        if self.const_decls:
            saved_dbg = self.debug
            self.debug = False
            self.emit("// Module-level constants")
            for c in self.const_decls:
                prev_exp = self.expected_type
                self.expected_type = c.type_name
                c_val = self.emit_expr(c.expr)
                self.expected_type = prev_exp
                self.emit(f"#define _CADL_CONST_{c.name} (({self.c_type(c.type_name)})({c_val}))")
            self.debug = saved_dbg
            self.emit()

        # Forward-declare CADL functions
        for fn in self.funcs.values():
            if fn.name != "main":
                params_c = []
                for p in fn.params:
                    cadl_t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                    ptr_star = "*" if (p.is_mut and p.name == "self") else ""
                    params_c.append(f"{self.c_type(cadl_t)} {ptr_star}{p.name}")
                sig = ", ".join(params_c) if params_c else "void"
                exp_pfx = "CADL_EXPORT " if (self.shared and getattr(fn, "is_pub", False)) else ""
                self.emit(f"{exp_pfx}{self.c_type(fn.ret_type)} {fn.name}({sig});")
        self.emit()

        # Interface/Trait vtables, dynamic dispatch helpers, thunks, and boxing constructors
        for tname, tdecl in self.traits.items():
            dyn_methods = [tm for tm in tdecl.methods if tm.params and tm.params[0].name == "self"]
            self.emit(f"// Dynamic dispatch vtable for interface/trait {tname}")
            self.emit(f"struct _CadlVTable_{tname} {{")
            self.indent += 1
            if not dyn_methods:
                self.emit("int _dummy;")
            for tm in dyn_methods:
                ret_c = self.c_type(tm.ret_type)
                ps_c = ", ".join(["void *_self"] + [f"{self.c_type(p.type_name)} {p.name}" for p in tm.params[1:]])
                self.emit(f"{ret_c} (*{tm.name})({ps_c});")
            self.indent -= 1
            self.emit("};")
            for tm in dyn_methods:
                ret_c = self.c_type(tm.ret_type)
                ps_decl = ", ".join([f"Dyn_{tname} _d"] + [f"{self.c_type(p.type_name)} {p.name}" for p in tm.params[1:]])
                call_args = ", ".join(["_d._data"] + [p.name for p in tm.params[1:]])
                if tm.ret_type == "void":
                    self.emit(f"static inline void _cadl_dyn_{tname}_{tm.name}({ps_decl}) {{ _d._vtable->{tm.name}({call_args}); }}")
                else:
                    self.emit(f"static inline {ret_c} _cadl_dyn_{tname}_{tm.name}({ps_decl}) {{ return _d._vtable->{tm.name}({call_args}); }}")
            for sname in self.trait_impls.get(tname, []):
                for tm in dyn_methods:
                    impl_fn = self.methods.get((sname, tm.name))
                    if not impl_fn:
                        continue
                    ret_c = self.c_type(tm.ret_type)
                    ps_decl = ", ".join(["void *_self"] + [f"{self.c_type(p.type_name)} {p.name}" for p in tm.params[1:]])
                    self_expr = f"({sname} *)_self" if (impl_fn.params and impl_fn.params[0].is_mut) else f"(*({sname} *)_self)"
                    call_args = ", ".join([self_expr] + [p.name for p in tm.params[1:]])
                    if tm.ret_type == "void":
                        self.emit(f"static void _cadl_vthunk_{tname}_{sname}_{tm.name}({ps_decl}) {{ {impl_fn.name}({call_args}); }}")
                    else:
                        self.emit(f"static {ret_c} _cadl_vthunk_{tname}_{sname}_{tm.name}({ps_decl}) {{ return {impl_fn.name}({call_args}); }}")
                vt_inits = ", ".join(f".{tm.name} = _cadl_vthunk_{tname}_{sname}_{tm.name}" for tm in dyn_methods) if dyn_methods else "._dummy = 0"
                self.emit(f"static const _CadlVTable_{tname} _cadl_vtable_{tname}_{sname} = {{ {vt_inits} }};")
                self.emit(f"static inline Dyn_{tname} _cadl_box_{tname}_{sname}({sname} _val) {{ {sname} *_p = ({sname} *)_cadl_clo_alloc(sizeof({sname})); *_p = _val; return (Dyn_{tname}){{ ._data = _p, ._vtable = &_cadl_vtable_{tname}_{sname} }}; }}")
            self.emit()

        _fn_insert_idx = len(self.lines)
        self.split_header = "\n".join(self.lines[_hdr_start_idx:_fn_insert_idx]) + "\n"

        # Emit functions while partitioning into per-module translation units for incremental .o caching
        _STATEFUL_RT_RE = re.compile(
            r"\b(?:_cadl_gl_|_cadl_win_|_cadl_audio_|_cadl_keys|_cadl_mouse|_cadl_argc|_cadl_argv|_cadl_dbg_|cadl_dbg_|win_|gl_|audio_|key_|mouse_|net_|http_|ray_|ui_)"
        )
        _mod_chunks: Dict[str, List[str]] = {}
        _main_chunks: List[str] = []
        for fn in self.funcs.values():
            if self.shared and fn.name == "main":
                continue
            _before_len = len(self.lines)
            _before_hoist = len(self.hoisted_fns)
            self.emit_fn(fn)
            fn_code = "\n".join(self.lines[_before_len:]) + "\n"
            has_new_hoist = len(self.hoisted_fns) > _before_hoist
            fn_mod = getattr(fn, "filename", "") or "main"
            if fn.name == "main" or has_new_hoist or self.debug or _STATEFUL_RT_RE.search(fn_code):
                _main_chunks.append(fn_code)
            else:
                _mod_chunks.setdefault(fn_mod, []).append(fn_code)

        if self.hoisted_fns:
            self.lines[_fn_insert_idx:_fn_insert_idx] = self.hoisted_fns + [""]
            self.emit()
            _main_chunks.insert(0, "\n".join(self.hoisted_fns) + "\n")

        self.module_units = []
        for mfile, chunks in _mod_chunks.items():
            mstem = re.sub(r"[^A-Za-z0-9_]+", "_", os.path.splitext(os.path.basename(mfile))[0] or "mod")
            self.module_units.append((f"mod_{mstem}", "\n".join(chunks)))
        if _main_chunks or not self.module_units:
            self.module_units.append(("mod_entry", "\n".join(_main_chunks)))

        return "\n".join(self.lines) + "\n"

    def emit_fn(self, fn: FnDecl):
        self.push_scope()
        self._emit_line_directive(fn.filename, fn.line)
        if fn.name == "main":
            self.emit("int main(int argc, char **argv) {")
            self.indent += 1
            self.emit("_cadl_argc = argc; _cadl_argv = argv;")
            if self.debug:
                self.emit("_cadl_dbg_install_signals();")
            self.indent -= 1
        else:
            self.mut_ref_vars = set()
            params_c = []
            for p in fn.params:
                cadl_t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                self.set_var(p.name, cadl_t)
                if p.is_mut and p.name == "self":
                    self.mut_ref_vars.add(p.name)
                    params_c.append(f"{self.c_type(cadl_t)} *{p.name}")
                else:
                    params_c.append(f"{self.c_type(cadl_t)} {p.name}")
            sig = ", ".join(params_c) if params_c else "void"
            exp_pfx = "CADL_EXPORT " if (self.shared and getattr(fn, "is_pub", False)) else ""
            self.emit(f"{exp_pfx}{self.c_type(fn.ret_type)} {fn.name}({sig}) {{")

        self.current_fn_ret = "i32" if fn.name == "main" else fn.ret_type
        self.indent += 1
        if self.debug:
            fn_file_esc = fn.filename.replace("\\", "/")
            self.emit(f'_cadl_dbg_push("{fn.name}", "{fn_file_esc}", {fn.line});')
        for stmt in fn.body:
            self.emit_stmt(stmt)
        self.emit_defers_for_current_scope()
        if self.debug:
            self.emit("_cadl_dbg_pop();")
        if fn.name == "main":
            self.emit("return 0;")
        self.indent -= 1
        self.emit("}")
        self.mut_ref_vars = set()
        self.pop_scope()

    def emit_stmt(self, stmt):
        if self.debug and not isinstance(stmt, DeferStmt) and getattr(stmt, "line", 0):
            self._emit_line_directive(getattr(stmt, "filename", ""), stmt.line)
            self.emit(f"_cadl_dbg_set_line({stmt.line});")
        if isinstance(stmt, LetTupleStmt):
            exp_tup = stmt.tuple_type
            if not exp_tup and all(t is not None for t in stmt.type_names):
                exp_tup = f"({','.join(t for t in stmt.type_names if t)})"
            prev_exp = self.expected_type
            self.expected_type = exp_tup
            tup_t = exp_tup or self.infer_type(stmt.expr)
            self.expected_type = tup_t
            rhs_c = self.emit_expr(stmt.expr)
            self.expected_type = prev_exp
            self.tup_counter += 1
            tvar = f"_cadl_tup_{self.tup_counter}"
            self.emit(f"{self.c_type(tup_t)} {tvar} = {rhs_c};")
            elem_types = _split_tuple_types(tup_t)
            owns_from_rhs = not isinstance(stmt.expr, (Ident, FieldAccess, IndexAccess))
            for idx_t, (nm, ann_t, et) in enumerate(zip(stmt.names, stmt.type_names, elem_types)):
                if nm == "_":
                    continue
                bt = ann_t or et
                self.set_var(nm, bt)
                self.emit(f"{self.c_type(bt)} {nm} = {tvar}._{idx_t};")
                if owns_from_rhs:
                    self._register_owned(nm, bt)
        elif isinstance(stmt, LetStmt):
            prev_exp = self.expected_type
            self.expected_type = stmt.type_name
            inferred = stmt.type_name or self.infer_type(stmt.expr)
            self.expected_type = prev_exp
            rhs_c = self._emit_coerced(stmt.expr, inferred)
            self.set_var(stmt.name, inferred)
            self.emit(f"{self.c_type(inferred)} {stmt.name} = {rhs_c};")
            if isinstance(stmt.expr, Ident) and self._is_heap_container(inferred):
                was_owned = any(vn == stmt.expr.name for sc in self.auto_free_stack for vn, _ in sc)
                if was_owned:
                    self._mark_escaped(stmt.expr.name)
                    self._register_owned(stmt.name, inferred)
            elif not isinstance(stmt.expr, (Ident, FieldAccess, IndexAccess)):
                self._register_owned(stmt.name, inferred)

        elif isinstance(stmt, ArenaStmt):
            c_arena = f"_arena_{stmt.name}"
            self.emit("{")
            self.indent += 1
            self.emit(f"CadlArena {c_arena} = cadl_arena_create((size_t)({self.emit_expr(stmt.size_expr)}));")
            self.arena_stack.append(c_arena)
            self.push_scope()
            for s in stmt.body:
                self.emit_stmt(s)
            self.emit_defers_for_current_scope()
            self.pop_scope()
            self.arena_stack.pop()
            self.emit(f"cadl_arena_destroy(&{c_arena});")
            self.indent -= 1
            self.emit("}")

        elif isinstance(stmt, AssignStmt):
            if stmt.op == "=" and isinstance(stmt.expr, Ident):
                self._mark_escaped(stmt.expr.name)
            lt = self.infer_type(stmt.target)
            if stmt.op == "=" and isinstance(stmt.target, Ident) and self._is_heap_container(lt):
                already_reg = any(vn == stmt.target.name for sc in self.auto_free_stack for vn, _ in sc)
                if not already_reg:
                    self._register_owned(stmt.target.name, lt)
            if stmt.op in ("+=", "-=", "*=", "/=", "%=") and lt not in NUMERIC_TYPES:
                mname = _BINOP_METHOD.get(stmt.op[0])
                if mname and (lt, mname) in self.methods:
                    mfn = self.methods[(lt, mname)]
                    tgt_c = self.emit_expr(stmt.target)
                    rhs_c = self._emit_coerced(stmt.expr, mfn.params[1].type_name)
                    self.emit(f"{tgt_c} = {mfn.name}({tgt_c}, {rhs_c});")
                else:
                    self.emit(f"{self.emit_expr(stmt.target)} {stmt.op} {self.emit_expr(stmt.expr)};")
            else:
                tgt_t = lt if stmt.op == "=" else None
                self.emit(f"{self.emit_expr(stmt.target)} {stmt.op} {self._emit_coerced(stmt.expr, tgt_t)};")

        elif isinstance(stmt, BreakStmt):
            if stmt.label:
                for lbl, d_depth, _cont_l, brk_l in reversed(self.loop_label_map):
                    if lbl == stmt.label:
                        self.emit_defers_down_to(d_depth)
                        self.emit(f"goto {brk_l};")
                        break
            else:
                if self.loop_scope_depths:
                    self.emit_defers_down_to(self.loop_scope_depths[-1])
                self.emit("break;")

        elif isinstance(stmt, ContinueStmt):
            if stmt.label:
                for lbl, d_depth, cont_l, _brk_l in reversed(self.loop_label_map):
                    if lbl == stmt.label:
                        self.emit_defers_down_to(d_depth)
                        self.emit(f"goto {cont_l};")
                        break
            else:
                if self.loop_scope_depths:
                    self.emit_defers_down_to(self.loop_scope_depths[-1])
                self.emit("continue;")

        elif isinstance(stmt, ForInStmt):
            self.pipe_counter += 1
            fid = self.pipe_counter
            it_t = self.infer_type(stmt.iterable)
            is_chan = it_t.startswith("chan<") and it_t.endswith(">")
            is_arr = _is_array_type(it_t)
            arr_n = _split_array_type(it_t)[1] if is_arr else 0
            elem_t = getattr(stmt, "_elem_type", None) or (
                it_t[5:-1] if is_chan else (
                    _split_array_type(it_t)[0] if is_arr else (
                        it_t[4:-1] if it_t.startswith("vec<") and it_t.endswith(">") else "i32"
                    )
                )
            )
            it_c = self.emit_expr(stmt.iterable)
            cont_lbl = f"_cadl_cont_{fid}"
            brk_lbl = f"_cadl_brk_{fid}"
            self.emit("{")
            self.indent += 1
            self.emit(f"{self.c_type(it_t)} _cadl_it_{fid} = {it_c};")
            if is_chan:
                cn = f"Chan_{_mangle_type_atom(elem_t)}"
                on = self.opt_mangle(elem_t)
                if stmt.index_var:
                    self.emit(f"int32_t _cadl_chidx_{fid} = 0;")
                    self.emit(f"for ({on} _cadl_chv_{fid} = {cn}_recv(_cadl_it_{fid}); _cadl_chv_{fid}.is_some; _cadl_chidx_{fid}++, _cadl_chv_{fid} = {cn}_recv(_cadl_it_{fid})) {{")
                else:
                    self.emit(f"for ({on} _cadl_chv_{fid} = {cn}_recv(_cadl_it_{fid}); _cadl_chv_{fid}.is_some; _cadl_chv_{fid} = {cn}_recv(_cadl_it_{fid})) {{")
            elif is_arr:
                self.emit(f"for (int32_t _cadl_idx_{fid} = 0; _cadl_idx_{fid} < {arr_n}; _cadl_idx_{fid}++) {{")
            else:
                self.emit(f"for (int32_t _cadl_idx_{fid} = 0; _cadl_idx_{fid} < _cadl_it_{fid}->len; _cadl_idx_{fid}++) {{")
            self.indent += 1
            self.push_scope()
            cur_d = len(self.defer_stack) - 1
            self.loop_scope_depths.append(cur_d)
            self.loop_label_map.append((stmt.label, cur_d, cont_lbl, brk_lbl))
            if stmt.index_var:
                self.set_var(stmt.index_var, "i32")
                if is_chan:
                    self.emit(f"int32_t {stmt.index_var} = _cadl_chidx_{fid};")
                else:
                    self.emit(f"int32_t {stmt.index_var} = _cadl_idx_{fid};")
            self.set_var(stmt.var, elem_t)
            if is_chan:
                self.emit(f"{self.c_type(elem_t)} {stmt.var} = _cadl_chv_{fid}.val;")
            elif is_arr:
                self.emit(f"{self.c_type(elem_t)} {stmt.var} = _cadl_it_{fid}.data[_cadl_idx_{fid}];")
            else:
                self.emit(f"{self.c_type(elem_t)} {stmt.var} = _cadl_it_{fid}->data[_cadl_idx_{fid}];")
            for s in stmt.body:
                self.emit_stmt(s)
            self.emit_defers_for_current_scope()
            if stmt.label:
                self.emit(f"{cont_lbl}: ;")
            self.loop_label_map.pop()
            self.loop_scope_depths.pop()
            self.pop_scope()
            self.indent -= 1
            self.emit("}")
            self.indent -= 1
            self.emit("}")
            if stmt.label:
                self.emit(f"{brk_lbl}: ;")

        elif isinstance(stmt, ForRangeStmt):
            self.pipe_counter += 1
            lid = self.pipe_counter
            cont_lbl = f"_cadl_cont_{lid}"
            brk_lbl = f"_cadl_brk_{lid}"
            self.push_scope()
            cur_d = len(self.defer_stack) - 1
            self.loop_scope_depths.append(cur_d)
            self.loop_label_map.append((stmt.label, cur_d, cont_lbl, brk_lbl))
            self.set_var(stmt.var, "i32")
            s_code = self.emit_expr(stmt.start)
            e_code = self.emit_expr(stmt.end)
            cmp_op = "<=" if stmt.inclusive else "<"
            if stmt.parallel:
                self.uses_openmp = True
                self.emit("#pragma omp parallel for schedule(static)")
            self.emit(f"for (int32_t {stmt.var} = {s_code}; {stmt.var} {cmp_op} {e_code}; {stmt.var}++) {{")
            self.indent += 1
            for s in stmt.body:
                self.emit_stmt(s)
            self.emit_defers_for_current_scope()
            if stmt.label:
                self.emit(f"{cont_lbl}: ;")
            self.indent -= 1
            self.emit("}")
            if stmt.label:
                self.emit(f"{brk_lbl}: ;")
            self.loop_label_map.pop()
            self.loop_scope_depths.pop()
            self.pop_scope()

        elif isinstance(stmt, WhileStmt):
            self.pipe_counter += 1
            lid = self.pipe_counter
            cont_lbl = f"_cadl_cont_{lid}"
            brk_lbl = f"_cadl_brk_{lid}"
            self.emit(f"while ({self.emit_expr(stmt.cond)}) {{")
            self.indent += 1
            self.push_scope()
            cur_d = len(self.defer_stack) - 1
            self.loop_scope_depths.append(cur_d)
            self.loop_label_map.append((stmt.label, cur_d, cont_lbl, brk_lbl))
            for s in stmt.body:
                self.emit_stmt(s)
            self.emit_defers_for_current_scope()
            if stmt.label:
                self.emit(f"{cont_lbl}: ;")
            self.loop_label_map.pop()
            self.loop_scope_depths.pop()
            self.pop_scope()
            self.indent -= 1
            self.emit("}")
            if stmt.label:
                self.emit(f"{brk_lbl}: ;")

        elif isinstance(stmt, IfStmt):
            self.emit(f"if ({self.emit_expr(stmt.cond)}) {{")
            self.indent += 1
            self.push_scope()
            for s in stmt.then_body:
                self.emit_stmt(s)
            self.emit_defers_for_current_scope()
            self.pop_scope()
            self.indent -= 1
            if stmt.else_body:
                self.emit("} else {")
                self.indent += 1
                self.push_scope()
                for s in stmt.else_body:
                    self.emit_stmt(s)
                self.emit_defers_for_current_scope()
                self.pop_scope()
                self.indent -= 1
            self.emit("}")

        elif isinstance(stmt, IfLetStmt):
            target_t = self.infer_type(stmt.expr)
            self.match_counter += 1
            mvar = f"_cadl_iflet_{self.match_counter}"
            expr_c = self.emit_expr(stmt.expr)
            self.emit("{")
            self.indent += 1
            self.emit(f"{self.c_type(target_t)} {mvar} = {expr_c};")
            cond_c, bind_stmts = self._compile_match_pattern(stmt.pattern, target_t, mvar)
            self.emit(f"if ({cond_c}) {{")
            self.indent += 1
            self.push_scope()
            for bname, bt, brhs in bind_stmts:
                self.scopes[-1][bname] = bt
                self.emit(f"{self.c_type(bt)} {bname} = {brhs};")
            for s in stmt.then_body:
                self.emit_stmt(s)
            self.emit_defers_for_current_scope()
            self.pop_scope()
            self.indent -= 1
            if stmt.else_body:
                self.emit("} else {")
                self.indent += 1
                self.push_scope()
                for s in stmt.else_body:
                    self.emit_stmt(s)
                self.emit_defers_for_current_scope()
                self.pop_scope()
                self.indent -= 1
            self.emit("}")
            self.indent -= 1
            self.emit("}")

        elif isinstance(stmt, MatchStmt):
            target_t = self.infer_type(stmt.expr)
            is_opt = target_t.startswith("Option<") and target_t.endswith(">")
            is_res = target_t.startswith("Result<") and target_t.endswith(">")
            is_tagged = target_t in self.enums and self.enums[target_t].is_tagged()
            needs_chain = (
                any(a.guard is not None or a.alt_patterns for a in stmt.arms)
                or _is_tuple_type(target_t)
                or target_t in ("str", "bool")
                or any(
                    isinstance(a.pattern, Ident) and a.pattern.name not in self.consts and a.pattern.name != "None"
                    for a in stmt.arms
                )
                or any(
                    isinstance(a.pattern, CallExpr) and a.pattern.args and isinstance(a.pattern.args[0], TupleLit)
                    for a in stmt.arms
                )
            )
            if needs_chain:
                self.match_counter += 1
                mid = self.match_counter
                mvar = f"_cadl_match_{mid}"
                matched_var = f"_cadl_matched_{mid}"
                expr_c = self.emit_expr(stmt.expr)
                self.emit("{")
                self.indent += 1
                self.emit(f"{self.c_type(target_t)} {mvar} = {expr_c};")
                self.emit(f"bool {matched_var} = false;")
                for arm in stmt.arms:
                    self.emit(f"if (!{matched_var}) {{")
                    self.indent += 1
                    if arm.alt_patterns:
                        all_pats = [arm.pattern] + list(arm.alt_patterns)
                        conds = []
                        for ap in all_pats:
                            cc, _ = self._compile_match_pattern(ap, target_t, mvar)
                            conds.append(f"({cc})")
                        cond_c = " || ".join(conds)
                        bind_stmts = []
                    else:
                        cond_c, bind_stmts = self._compile_match_pattern(arm.pattern, target_t, mvar)
                    self.emit(f"if ({cond_c}) {{")
                    self.indent += 1
                    self.push_scope()
                    for bname, bt, brhs in bind_stmts:
                        self.scopes[-1][bname] = bt
                        self.emit(f"{self.c_type(bt)} {bname} = {brhs};")
                    if arm.guard is not None:
                        guard_c = self.emit_expr(arm.guard)
                        self.emit(f"if ({guard_c}) {{")
                        self.indent += 1
                        self.emit(f"{matched_var} = true;")
                        for s in arm.body:
                            self.emit_stmt(s)
                        self.emit_defers_for_current_scope()
                        self.indent -= 1
                        self.emit("}")
                    else:
                        self.emit(f"{matched_var} = true;")
                        for s in arm.body:
                            self.emit_stmt(s)
                        self.emit_defers_for_current_scope()
                    self.pop_scope()
                    self.indent -= 1
                    self.emit("}")
                    self.indent -= 1
                    self.emit("}")
                self.indent -= 1
                self.emit("}")
            elif is_opt or is_res:
                self.match_counter += 1
                mvar = f"_cadl_match_{self.match_counter}"
                expr_c = self.emit_expr(stmt.expr)
                self.emit("{")
                self.indent += 1
                self.emit(f"{self.c_type(target_t)} {mvar} = {expr_c};")
                flag = "is_some" if is_opt else "is_ok"
                first_branch = True
                for arm in stmt.arms:
                    kw = "if" if first_branch else "else if"
                    first_branch = False
                    if arm.pattern is None:
                        self.emit("else {")
                        self.indent += 1
                        self.push_scope()
                    elif is_opt and isinstance(arm.pattern, CallExpr) and arm.pattern.callee == "Some":
                        self.emit(f"{kw} ({mvar}.{flag}) {{")
                        self.indent += 1
                        self.push_scope()
                        bname = arm.pattern.args[0].name
                        inner_t = target_t[7:-1]
                        if bname != "_":
                            self.scopes[-1][bname] = inner_t
                            self.emit(f"{self.c_type(inner_t)} {bname} = {mvar}.val;")
                    elif is_opt and isinstance(arm.pattern, Ident) and arm.pattern.name == "None":
                        self.emit(f"{kw} (!{mvar}.{flag}) {{")
                        self.indent += 1
                        self.push_scope()
                    elif is_res and isinstance(arm.pattern, CallExpr) and arm.pattern.callee == "Ok":
                        self.emit(f"{kw} ({mvar}.{flag}) {{")
                        self.indent += 1
                        self.push_scope()
                        bname = arm.pattern.args[0].name
                        ok_t, _ = _split_top_level_args(target_t[7:-1])
                        if bname != "_":
                            self.scopes[-1][bname] = ok_t
                            self.emit(f"{self.c_type(ok_t)} {bname} = {mvar}.val;")
                    elif is_res and isinstance(arm.pattern, CallExpr) and arm.pattern.callee == "Err":
                        self.emit(f"{kw} (!{mvar}.{flag}) {{")
                        self.indent += 1
                        self.push_scope()
                        bname = arm.pattern.args[0].name
                        _, err_t = _split_top_level_args(target_t[7:-1])
                        if bname != "_":
                            self.scopes[-1][bname] = err_t
                            self.emit(f"{self.c_type(err_t)} {bname} = {mvar}.err;")
                    for s in arm.body:
                        self.emit_stmt(s)
                    self.emit_defers_for_current_scope()
                    self.pop_scope()
                    self.indent -= 1
                    self.emit("}")
                self.indent -= 1
                self.emit("}")
            elif is_tagged:
                edecl = self.enums[target_t]
                self.match_counter += 1
                mvar = f"_cadl_match_{self.match_counter}"
                self.emit("{")
                self.indent += 1
                self.emit(f"{target_t} {mvar} = {self.emit_expr(stmt.expr)};")
                self.emit(f"switch ({mvar}.tag) {{")
                self.indent += 1
                for arm in stmt.arms:
                    if arm.pattern is None:
                        self.emit("default: {")
                        self.indent += 1
                        self.push_scope()
                    else:
                        vname = arm.pattern.variant
                        self.emit(f"case {target_t}_TAG_{vname}: {{")
                        self.indent += 1
                        self.push_scope()
                        ptypes = edecl.payloads.get(vname, [])
                        for i, (bind_e, pt) in enumerate(zip(arm.pattern.args, ptypes)):
                            if isinstance(bind_e, Ident) and bind_e.name != "_":
                                self.scopes[-1][bind_e.name] = pt
                                self.emit(f"{self.c_type(pt)} {bind_e.name} = {mvar}.data.{vname}._{i};")
                    for s in arm.body:
                        self.emit_stmt(s)
                    self.emit_defers_for_current_scope()
                    self.pop_scope()
                    self.indent -= 1
                    self.emit("} break;")
                self.indent -= 1
                self.emit("}")
                self.indent -= 1
                self.emit("}")
            else:
                self.emit(f"switch ({self.emit_expr(stmt.expr)}) {{")
                self.indent += 1
                for arm in stmt.arms:
                    if arm.pattern is None:
                        self.emit("default: {")
                    else:
                        self.emit(f"case {self.emit_expr(arm.pattern)}: {{")
                    self.indent += 1
                    self.push_scope()
                    for s in arm.body:
                        self.emit_stmt(s)
                    self.emit_defers_for_current_scope()
                    self.pop_scope()
                    self.indent -= 1
                    self.emit("} break;")
                self.indent -= 1
                self.emit("}")

        elif isinstance(stmt, DeferStmt):
            self.defer_stack[-1].append(stmt)

        elif isinstance(stmt, ReturnStmt):
            if self.current_spawn_handle:
                has_cleanup = any(self.defer_stack) or any(self.auto_free_stack) or bool(self.arena_stack) or self.debug
                if stmt.expr is None or self.current_fn_ret == "void":
                    self.emit(f"_cadl_thandle_complete({self.current_spawn_handle}, NULL);")
                    if has_cleanup:
                        self.emit_all_defers_for_return()
                        if self.debug:
                            self.emit("_cadl_dbg_pop();")
                    self.emit("return;")
                else:
                    self.emit("{")
                    self.indent += 1
                    ret_c = self._emit_coerced(stmt.expr, self.current_fn_ret)
                    self.emit(f"{self.c_type(self.current_fn_ret)} _cadl_tret = {ret_c};")
                    moved_ids: Set[str] = set()
                    self._find_idents_in_expr(stmt.expr, moved_ids)
                    if moved_ids:
                        for scope_owned in self.auto_free_stack:
                            for vname, _ in scope_owned:
                                if vname in moved_ids:
                                    self.emit(f"{vname} = NULL;")
                    self.emit(f"_cadl_thandle_complete({self.current_spawn_handle}, &_cadl_tret);")
                    if has_cleanup:
                        self.emit_all_defers_for_return()
                        if self.debug:
                            self.emit("_cadl_dbg_pop();")
                    self.emit("return;")
                    self.indent -= 1
                    self.emit("}")
                return
            has_cleanup = any(self.defer_stack) or any(self.auto_free_stack) or bool(self.arena_stack) or self.debug
            if stmt.expr is None:
                if has_cleanup:
                    self.emit_all_defers_for_return()
                    if self.debug:
                        self.emit("_cadl_dbg_pop();")
                self.emit("return 0;" if self.current_fn_ret == "i32" else "return;")
            else:
                prev_exp = self.expected_type
                self.expected_type = self.current_fn_ret
                if has_cleanup:
                    self.emit("{")
                    self.indent += 1
                    ret_c = self._emit_coerced(stmt.expr, self.current_fn_ret)
                    self.emit(f"{self.c_type(self.current_fn_ret)} _cadl_ret = {ret_c};")
                    moved_ids: Set[str] = set()
                    self._find_idents_in_expr(stmt.expr, moved_ids)
                    if moved_ids:
                        for scope_owned in self.auto_free_stack:
                            for vname, _ in scope_owned:
                                if vname in moved_ids:
                                    self.emit(f"{vname} = NULL;")
                    self.emit_all_defers_for_return()
                    if self.debug:
                        self.emit("_cadl_dbg_pop();")
                    self.emit("return _cadl_ret;")
                    self.indent -= 1
                    self.emit("}")
                else:
                    ret_c = self._emit_coerced(stmt.expr, self.current_fn_ret)
                    self.emit(f"return {ret_c};")
                self.expected_type = prev_exp

        elif isinstance(stmt, ExprStmt):
            if isinstance(stmt.expr, CallExpr) and stmt.expr.callee in ("print", "println"):
                self.emit_print(stmt.expr)
            else:
                self.emit(f"{self.emit_expr(stmt.expr)};")

    def _compile_match_pattern(self, pat, target_t: str, mvar: str):
        """Return (c_condition_str, [(bind_name, cadl_type, c_rhs_expr), ...]) for a match/if-let pattern."""
        if pat is None:
            return "true", []
        is_opt = target_t.startswith("Option<") and target_t.endswith(">")
        is_res = target_t.startswith("Result<") and target_t.endswith(">")
        is_tup = _is_tuple_type(target_t)
        if is_opt:
            inner_t = target_t[7:-1]
            if isinstance(pat, CallExpr) and pat.callee == "Some":
                inner_p = pat.args[0]
                if isinstance(inner_p, Ident):
                    binds = [] if inner_p.name == "_" else [(inner_p.name, inner_t, f"{mvar}.val")]
                    return f"{mvar}.is_some", binds
                sub_cond, sub_binds = self._compile_match_pattern(inner_p, inner_t, f"{mvar}.val")
                cond = f"({mvar}.is_some && ({sub_cond}))" if sub_cond != "true" else f"{mvar}.is_some"
                return cond, sub_binds
            return f"!{mvar}.is_some", []
        if is_res:
            ok_t, err_t = _split_top_level_args(target_t[7:-1])
            if isinstance(pat, CallExpr) and pat.callee == "Ok":
                inner_p = pat.args[0]
                if isinstance(inner_p, Ident):
                    binds = [] if inner_p.name == "_" else [(inner_p.name, ok_t, f"{mvar}.val")]
                    return f"{mvar}.is_ok", binds
                sub_cond, sub_binds = self._compile_match_pattern(inner_p, ok_t, f"{mvar}.val")
                cond = f"({mvar}.is_ok && ({sub_cond}))" if sub_cond != "true" else f"{mvar}.is_ok"
                return cond, sub_binds
            if isinstance(pat, CallExpr) and pat.callee == "Err":
                bname = pat.args[0].name
                binds = [] if bname == "_" else [(bname, err_t, f"{mvar}.err")]
                return f"!{mvar}.is_ok", binds
            return "false", []
        if is_tup:
            elems_t = _split_tuple_types(target_t)
            if isinstance(pat, Ident):
                binds = [] if pat.name == "_" else [(pat.name, target_t, mvar)]
                return "true", binds
            conds: List[str] = []
            binds: List[Tuple[str, str, str]] = []
            for idx_t, (pe, et) in enumerate(zip(pat.elems, elems_t)):
                sc, sb = self._compile_match_pattern(pe, et, f"({mvar}._{idx_t})")
                if sc != "true":
                    conds.append(f"({sc})")
                binds.extend(sb)
            return (" && ".join(conds) if conds else "true"), binds
        if isinstance(pat, EnumVariantExpr) and target_t in self.enums:
            edecl = self.enums[target_t]
            if edecl.is_tagged():
                vname = pat.variant
                ptypes = edecl.payloads.get(vname, [])
                binds = []
                for idx_t, (be, pt) in enumerate(zip(pat.args, ptypes)):
                    if isinstance(be, Ident) and be.name != "_":
                        binds.append((be.name, pt, f"{mvar}.data.{vname}._{idx_t}"))
                return f"({mvar}.tag == {target_t}_TAG_{vname})", binds
            return f"({mvar} == {target_t}_{pat.variant})", []
        if isinstance(pat, Ident) and pat.name not in self.consts and pat.name != "None":
            binds = [] if pat.name == "_" else [(pat.name, target_t, mvar)]
            return "true", binds
        pat_c = self.emit_expr(pat)
        if target_t == "str":
            return f'(strcmp({mvar} ? {mvar} : "", {pat_c} ? {pat_c} : "") == 0)', []
        return f"({mvar} == ({pat_c}))", []

    def emit_print(self, call: CallExpr):
        newline = "\\n" if call.callee == "println" else ""
        if not call.args:
            self.emit(f'printf("{newline}");')
            return
        fmt_parts, val_parts = [], []
        for arg in call.args:
            t = self.infer_type(arg)
            if t == "str":
                fmt_parts.append("%s")
            elif t in ("f32", "f64"):
                fmt_parts.append("%.3f")
            elif t == "i64":
                fmt_parts.append("%lld")
            else:
                fmt_parts.append("%d")
            val_parts.append(self.emit_expr(arg))
        self.emit(f'printf("{" ".join(fmt_parts)}{newline}", {", ".join(val_parts)});')


    def _emit_coerced(self, expr, target_type: Optional[str]) -> str:
        prev_exp = self.expected_type
        if target_type:
            self.expected_type = target_type
        c_val = self.emit_expr(expr)
        src_t = self.infer_type(expr)
        self.expected_type = prev_exp
        if target_type and _is_dyn_type(target_type) and src_t != target_type:
            tname = _dyn_trait_name(target_type)
            if src_t in self.trait_impls.get(tname, []):
                return f"_cadl_box_{tname}_{src_t}({c_val})"
        return c_val

    def _collect_free_vars(self, node, bound: Set[str], found: List[Tuple[str, str]]):
        if node is None:
            return
        if isinstance(node, list):
            for x in node:
                self._collect_free_vars(x, bound, found)
            return
        if isinstance(node, Ident):
            name = node.name
            if name in bound or name in ("None", "true", "false", "null") or name in self.consts:
                return
            for sc in reversed(self.scopes):
                if name in sc:
                    if not any(n == name for n, _ in found):
                        found.append((name, sc[name]))
                    return
            return
        if isinstance(node, CallExpr):
            cname = node.callee
            if cname not in bound:
                for sc in reversed(self.scopes):
                    if cname in sc and _is_fn_type(sc[cname]):
                        if not any(n == cname for n, _ in found):
                            found.append((cname, sc[cname]))
                        break
            for a in node.args:
                self._collect_free_vars(a, bound, found)
            return
        if isinstance(node, LetStmt):
            self._collect_free_vars(node.expr, bound, found)
            bound.add(node.name)
            return
        if isinstance(node, LetTupleStmt):
            self._collect_free_vars(node.expr, bound, found)
            for nm in node.names:
                if nm != "_":
                    bound.add(nm)
            return
        if isinstance(node, ForRangeStmt):
            self._collect_free_vars(node.start, bound, found)
            self._collect_free_vars(node.end, bound, found)
            sub_b = set(bound)
            sub_b.add(node.var)
            self._collect_free_vars(node.body, sub_b, found)
            return
        if isinstance(node, ForInStmt):
            self._collect_free_vars(node.iterable, bound, found)
            sub_b = set(bound)
            sub_b.add(node.var)
            self._collect_free_vars(node.body, sub_b, found)
            return
        if isinstance(node, ClosureExpr):
            sub_b = set(bound)
            for pn, _ in node.params:
                sub_b.add(pn)
            self._collect_free_vars(node.body, sub_b, found)
            return
        if isinstance(node, MethodCall):
            self._collect_free_vars(node.obj, bound, found)
            for a in node.args:
                self._collect_free_vars(a, bound, found)
            return
        if isinstance(node, CallExpr):
            for a in node.args:
                self._collect_free_vars(a, bound, found)
            return
        if isinstance(node, FieldAccess):
            self._collect_free_vars(node.obj, bound, found)
            return
        if isinstance(node, StructLit):
            for _, fv in node.fields:
                self._collect_free_vars(fv, bound, found)
            return
        if hasattr(node, "__dict__"):
            for k, v in node.__dict__.items():
                if k in ("filename", "line", "name", "field", "variant", "enum_name", "struct_name", "type_name", "op", "callee", "method"):
                    continue
                if isinstance(v, (list, Ident, LetStmt, LetTupleStmt, AssignStmt, ArenaStmt, ForRangeStmt, ForInStmt, BreakStmt, ContinueStmt, WhileStmt, IfStmt, IfLetStmt, MatchStmt, MatchArm, ReturnStmt, DeferStmt, ExprStmt, EnumVariantExpr, StructLit, TryExpr, ClosureExpr, SpawnExpr, VecAlloc, ChanAlloc, VecLit, TupleLit, FStrExpr, MapAlloc, CallExpr, MethodCall, BinOp, UnaryOp, FieldAccess, IndexAccess)):
                    self._collect_free_vars(v, bound, found)

    def emit_expr(self, expr) -> str:
        if isinstance(expr, IntLit):
            return expr.value
        if isinstance(expr, FloatLit):
            return f"{expr.value}f"
        if isinstance(expr, StrLit):
            return expr.value
        if isinstance(expr, BoolLit):
            return expr.value
        if isinstance(expr, NullLit):
            return "NULL"
        if isinstance(expr, ChanAlloc):
            cn = f"Chan_{_mangle_type_atom(expr.elem_type)}"
            cap_c = self.emit_expr(expr.cap_expr) if expr.cap_expr is not None else "64"
            return f"{cn}_create({cap_c})"
        if isinstance(expr, SpawnExpr):
            self.pipe_counter += 1
            sid = self.pipe_counter
            task_ret = getattr(expr, "_task_ret", "void") or "void"
            caps: List[Tuple[str, str]] = []
            self._collect_free_vars(expr.body, set(), caps)
            env_name = f"_cadl_task_{sid}_env"
            fn_name = f"_cadl_task_{sid}_fn"
            saved_lines = self.lines
            saved_indent = self.indent
            saved_scopes = self.scopes
            for cn, _ in caps:
                self._mark_escaped(cn)
            saved_defers = self.defer_stack
            saved_auto_free = self.auto_free_stack
            saved_loop_depths = self.loop_scope_depths
            saved_arenas = self.arena_stack
            saved_ret = self.current_fn_ret
            saved_mut = self.mut_ref_vars
            saved_sp_h = self.current_spawn_handle
            self.lines = []
            self.indent = 0
            self.scopes = [{}]
            self.defer_stack = [[]]
            self.auto_free_stack = [[]]
            self.loop_scope_depths = []
            self.arena_stack = []
            self.current_fn_ret = task_ret
            self.current_spawn_handle = "_cadl_th"
            self.mut_ref_vars = set()
            self.emit("typedef struct {")
            self.indent += 1
            self.emit("_CadlTaskHandle *_th;")
            for cn, ct in caps:
                self.emit(f"{self.c_type(ct)} {cn};")
            self.indent -= 1
            self.emit(f"}} {env_name};")
            self.emit(f"static void {fn_name}(void *_cadl_arg) {{")
            self.indent += 1
            self.emit(f"{env_name} *_cadl_e = ({env_name} *)_cadl_arg;")
            self.emit("_CadlTaskHandle *_cadl_th = _cadl_e->_th;")
            for cn, ct in caps:
                self.set_var(cn, ct)
                self.emit(f"{self.c_type(ct)} {cn} = _cadl_e->{cn};")
            self.emit("free(_cadl_e);")
            if self.debug:
                sp_file_esc = expr.filename.replace("\\", "/")
                self.emit(f'_cadl_dbg_push("spawn", "{sp_file_esc}", {expr.line});')
            for s in expr.body:
                self.emit_stmt(s)
            if task_ret == "void":
                self.emit("_cadl_thandle_complete(_cadl_th, NULL);")
            self.emit_defers_for_current_scope()
            if self.debug:
                self.emit("_cadl_dbg_pop();")
            self.indent -= 1
            self.emit("}")
            self.hoisted_fns.extend(self.lines)
            self.lines = saved_lines
            self.indent = saved_indent
            self.scopes = saved_scopes
            self.defer_stack = saved_defers
            self.auto_free_stack = saved_auto_free
            self.loop_scope_depths = saved_loop_depths
            self.arena_stack = saved_arenas
            self.current_fn_ret = saved_ret
            self.mut_ref_vars = saved_mut
            self.current_spawn_handle = saved_sp_h
            thvar = f"_cadl_th_{sid}"
            evar = f"_cadl_env_{sid}"
            sz_expr = "0" if task_ret == "void" else f"sizeof({self.c_type(task_ret)})"
            self.emit(f"_CadlTaskHandle *{thvar} = _cadl_thandle_create({sz_expr});")
            self.emit(f"{env_name} *{evar} = ({env_name} *)malloc(sizeof({env_name}));")
            self.emit(f"{evar}->_th = {thvar};")
            for cn, _ in caps:
                self.emit(f"{evar}->{cn} = {cn};")
            self.emit(f"_cadl_tp_submit({fn_name}, {evar});")
            return f"((Task_{_mangle_type_atom(task_ret)}){thvar})"
        if isinstance(expr, TryExpr):
            inner_t = self.infer_type(expr.expr)
            inner_c = self.emit_expr(expr.expr)
            self.try_counter += 1
            tvar = f"_cadl_try_{self.try_counter}"
            self.emit(f"{self.c_type(inner_t)} {tvar} = {inner_c};")
            if inner_t.startswith("Option<") and inner_t.endswith(">"):
                self.emit(f"if (!{tvar}.is_some) {{")
                self.indent += 1
                self.emit_all_defers_for_return()
                if self.debug:
                    self.emit("_cadl_dbg_pop();")
                self.emit(f"return (({self.c_type(self.current_fn_ret)}){{ .is_some = false }});")
                self.indent -= 1
                self.emit("}")
                return f"{tvar}.val"
            else:
                self.emit(f"if (!{tvar}.is_ok) {{")
                self.indent += 1
                self.emit_all_defers_for_return()
                if self.debug:
                    self.emit("_cadl_dbg_pop();")
                self.emit(f"return (({self.c_type(self.current_fn_ret)}){{ .is_ok = false, .err = {tvar}.err }});")
                self.indent -= 1
                self.emit("}")
                return f"{tvar}.val"
        if isinstance(expr, ClosureExpr):
            fn_t = getattr(expr, "_fn_type", None) or self.expected_type or "fn()->void"
            fn_m = _mangle_type_atom(fn_t)
            ps, rt = _split_fn_type(fn_t)
            bound = {pn for pn, _ in expr.params}
            caps: List[Tuple[str, str]] = []
            self._collect_free_vars(expr.body, bound, caps)
            for cn, _ in caps:
                self._mark_escaped(cn)
            self.clo_counter += 1
            cid = self.clo_counter
            fn_name = f"_cadl_clo_{cid}"
            env_name = f"_CadlCloEnv_{cid}"
            saved_lines = self.lines
            saved_indent = self.indent
            saved_scopes = self.scopes
            saved_defers = self.defer_stack
            saved_auto_free = self.auto_free_stack
            saved_loop_depths = self.loop_scope_depths
            saved_arenas = self.arena_stack
            saved_ret = self.current_fn_ret
            saved_mut = self.mut_ref_vars
            self.lines = []
            self.indent = 0
            self.scopes = [{}]
            self.defer_stack = [[]]
            self.auto_free_stack = [[]]
            self.loop_scope_depths = []
            self.arena_stack = []
            self.current_fn_ret = rt
            self.mut_ref_vars = set()
            if caps:
                self.emit("typedef struct {")
                self.indent += 1
                for cn, ct in caps:
                    self.emit(f"{self.c_type(ct)} {cn};")
                self.indent -= 1
                self.emit(f"}} {env_name};")
            c_params = ["void *_cadl_raw_env"] + [f"{self.c_type(pt)} {pn}" for (pn, _), pt in zip(expr.params, ps)]
            self.emit(f"static {self.c_type(rt)} {fn_name}({', '.join(c_params)}) {{")
            self.indent += 1
            if caps:
                self.emit(f"{env_name} *_cadl_e = ({env_name} *)_cadl_raw_env;")
                for cn, ct in caps:
                    self.set_var(cn, ct)
                    self.emit(f"{self.c_type(ct)} {cn} = _cadl_e->{cn};")
            else:
                self.emit("(void)_cadl_raw_env;")
            for (pn, _), pt in zip(expr.params, ps):
                self.set_var(pn, pt)
            if self.debug:
                cl_file_esc = expr.filename.replace("\\", "/")
                self.emit(f'_cadl_dbg_push("closure", "{cl_file_esc}", {expr.line});')
            if expr.is_block:
                for s in expr.body:
                    self.emit_stmt(s)
                self.emit_defers_for_current_scope()
                if self.debug:
                    self.emit("_cadl_dbg_pop();")
            else:
                bc = self._emit_coerced(expr.body, rt)
                if rt != "void":
                    self.emit(f"{self.c_type(rt)} _cadl_cret = {bc};")
                    self.emit_defers_for_current_scope()
                    if self.debug:
                        self.emit("_cadl_dbg_pop();")
                    self.emit("return _cadl_cret;")
                else:
                    self.emit(f"(void)({bc});")
                    self.emit_defers_for_current_scope()
                    if self.debug:
                        self.emit("_cadl_dbg_pop();")
            self.indent -= 1
            self.emit("}")
            self.hoisted_fns.extend(self.lines)
            self.lines = saved_lines
            self.indent = saved_indent
            self.scopes = saved_scopes
            self.defer_stack = saved_defers
            self.auto_free_stack = saved_auto_free
            self.loop_scope_depths = saved_loop_depths
            self.arena_stack = saved_arenas
            self.current_fn_ret = saved_ret
            self.mut_ref_vars = saved_mut
            if caps:
                evar = f"_cadl_cenv_{cid}"
                self.emit(f"{env_name} *{evar} = ({env_name} *)_cadl_clo_alloc(sizeof({env_name}));")
                for cn, _ in caps:
                    self.emit(f"{evar}->{cn} = {cn};")
                return f"(({fn_m}){{ .call = {fn_name}, ._env = {evar} }})"
            return f"(({fn_m}){{ .call = {fn_name}, ._env = NULL }})"

        if isinstance(expr, IndirectCall):
            ct = self.infer_type(expr.callee)
            ep, _ = _split_fn_type(ct)
            callee_c = self.emit_expr(expr.callee)
            self.clo_counter += 1
            fvar = f"_cadl_fn_{self.clo_counter}"
            self.emit(f"{self.c_type(ct)} {fvar} = {callee_c};")
            args_c = [f"{fvar}._env"]
            for a, pt in zip(expr.args, ep):
                args_c.append(self._emit_coerced(a, pt))
            return f"{fvar}.call({', '.join(args_c)})"

        if isinstance(expr, StructLit):
            sdecl = self.structs.get(expr.struct_name)
            fmap = {fn_f: ft_f for fn_f, ft_f in sdecl.fields} if sdecl else {}
            for _, fv in expr.fields:
                if isinstance(fv, Ident):
                    self._mark_escaped(fv.name)
            init_parts = []
            for fn_f, fv in expr.fields:
                init_parts.append(f".{fn_f} = {self._emit_coerced(fv, fmap.get(fn_f))}")
            return f"(({expr.struct_name}){{ {', '.join(init_parts)} }})"
        if isinstance(expr, EnumVariantExpr):
            if (expr.enum_name, expr.variant) in self.methods:
                mfn = self.methods[(expr.enum_name, expr.variant)]
                args_c = ", ".join(self.emit_expr(a) for a in expr.args)
                return f"{mfn.name}({args_c})"
            edecl = self.enums.get(expr.enum_name)
            if edecl and edecl.is_tagged():
                if expr.args:
                    init_fields = ", ".join(f"._{i} = {self.emit_expr(a)}" for i, a in enumerate(expr.args))
                    return f"(({expr.enum_name}){{ .tag = {expr.enum_name}_TAG_{expr.variant}, .data = {{ .{expr.variant} = {{ {init_fields} }} }} }})"
                return f"(({expr.enum_name}){{ .tag = {expr.enum_name}_TAG_{expr.variant} }})"
            return f"{expr.enum_name}_{expr.variant}"
        if isinstance(expr, Ident):
            if expr.name in self.consts and not any(expr.name in s for s in self.scopes):
                return f"_CADL_CONST_{expr.name}"
            if expr.name == "None":
                ct = self.c_type(self.expected_type or self.current_fn_ret)
                return f"(({ct}){{ .is_some = false }})"
            if expr.name in self.mut_ref_vars:
                return f"(*{expr.name})"
            if not any(expr.name in s for s in self.scopes) and expr.name in self.funcs:
                fdecl = self.funcs[expr.name]
                pts = [f"soa<{p.type_name}>" if p.is_soa else p.type_name for p in fdecl.params]
                fn_t = f"fn({','.join(pts)})->{fdecl.ret_type}"
                fn_m = _mangle_type_atom(fn_t)
                if expr.name not in self.fn_wrappers:
                    wname = f"_cadl_fnwrap_{expr.name}"
                    self.fn_wrappers[expr.name] = wname
                    c_ps = ["void *_u"] + [f"{self.c_type(pt)} _a{i}" for i, pt in enumerate(pts)]
                    c_args = ", ".join(f"_a{i}" for i in range(len(pts)))
                    ret_kw = "" if fdecl.ret_type == "void" else "return "
                    self.hoisted_fns.append(
                        f"static {self.c_type(fdecl.ret_type)} {wname}({', '.join(c_ps)}) {{ (void)_u; {ret_kw}{expr.name}({c_args}); }}"
                    )
                wname = self.fn_wrappers[expr.name]
                return f"(({fn_m}){{ .call = {wname}, ._env = NULL }})"
            return expr.name
        if isinstance(expr, SoaAlloc):
            arena_var = self.arena_stack[-1]
            return f"{expr.struct_name}_soa_create(&{arena_var}, {self.emit_expr(expr.count_expr)})"
        if isinstance(expr, MapAlloc):
            return f"{self.map_mangle(expr.key_type, expr.val_type)}_create()"
        if isinstance(expr, VecAlloc):
            return f"{self.vec_mangle(expr.elem_type)}_create()"
        if isinstance(expr, TupleLit):
            exp_elems = _split_tuple_types(self.expected_type) if (self.expected_type and _is_tuple_type(self.expected_type)) else None
            if exp_elems and len(exp_elems) != len(expr.elems):
                exp_elems = None
            prev_exp = self.expected_type
            elem_cs: List[str] = []
            elem_ts: List[str] = []
            for idx_t, e in enumerate(expr.elems):
                tgt_e = exp_elems[idx_t] if exp_elems else None
                elem_ts.append(tgt_e if tgt_e else self.infer_type(e))
                elem_cs.append(self._emit_coerced(e, tgt_e))
            self.expected_type = prev_exp
            tup_t = f"({','.join(elem_ts)})"
            inits = ", ".join(f"._{i} = {ec}" for i, ec in enumerate(elem_cs))
            return f"(({self.c_type(tup_t)}){{ {inits} }})"
        if isinstance(expr, ArrayRepeatLit):
            et = expr.elem_type or self.infer_type(expr.value)
            arr_t = f"[{et}; {expr.count}]"
            an = _mangle_type_atom(arr_t)
            ct = self.c_type(et)
            self.pipe_counter += 1
            aid = f"_cadl_ar_{self.pipe_counter}"
            val_c = self._emit_coerced(expr.value, et)
            self.emit(f"{an} {aid};")
            self.emit(f"{{ {ct} _cadl_av_{self.pipe_counter} = {val_c}; for (int32_t _cadl_ai_{self.pipe_counter} = 0; _cadl_ai_{self.pipe_counter} < {expr.count}; _cadl_ai_{self.pipe_counter}++) {aid}.data[_cadl_ai_{self.pipe_counter}] = _cadl_av_{self.pipe_counter}; }}")
            return aid
        if isinstance(expr, VecLit):
            if getattr(expr, "_is_fixed_array", False) or (self.expected_type and _is_array_type(self.expected_type)):
                arr_t = getattr(expr, "_inferred_type", None) or self.expected_type
                et, _n = _split_array_type(arr_t)
                an = _mangle_type_atom(arr_t)
                el_cs = [self._emit_coerced(el, et) for el in expr.elems]
                return f"(({an}){{ .data = {{ {', '.join(el_cs)} }} }})"
            exp_el = self.expected_type[4:-1] if (self.expected_type and self.expected_type.startswith("vec<") and self.expected_type.endswith(">")) else None
            et = expr.elem_type or exp_el or (self.infer_type(expr.elems[0]) if expr.elems else "i32")
            vt = self.vec_mangle(et)
            self.pipe_counter += 1
            vid = f"_cadl_vl_{self.pipe_counter}"
            self.emit(f"{vt} {vid} = {vt}_create();")
            for el in expr.elems:
                self.emit(f"{vt}_push({vid}, {self._emit_coerced(el, et)});")
            return vid
        if isinstance(expr, FStrExpr):
            chunks: List[str] = []
            for idx_p, p in enumerate(expr.parts):
                if isinstance(p, StrLit):
                    chunks.append(p.value)
                else:
                    pt = self.infer_type(p)
                    pc = self.emit_expr(p)
                    fspec = expr.fmts[idx_p] if idx_p < len(expr.fmts) else None
                    if fspec:
                        kind_ch = fspec[-1]
                        if kind_ch in ("f", "F"):
                            chunks.append(f'_cadl_fmt_f64((double)({pc}), "%{fspec}")')
                        elif kind_ch == "d":
                            c_fmt = "%" + fspec[:-1] + "lld"
                            chunks.append(f'_cadl_fmt_i64((int64_t)({pc}), "{c_fmt}")')
                        elif kind_ch in ("x", "X"):
                            c_fmt = "%" + fspec[:-1] + "ll" + kind_ch
                            cast_u = f"(uint64_t)(uint32_t)({pc})" if pt == "i32" else f"(uint64_t)({pc})"
                            chunks.append(f'_cadl_fmt_u64({cast_u}, "{c_fmt}")')
                    elif pt == "str":
                        chunks.append(pc)
                    elif pt == "i32":
                        chunks.append(f"str_from_i32({pc})")
                    elif pt == "i64":
                        chunks.append(f"str_from_i64({pc})")
                    elif pt == "f32":
                        chunks.append(f"str_from_f32({pc})")
                    elif pt == "f64":
                        chunks.append(f"str_from_f64({pc})")
                    elif pt == "bool":
                        chunks.append(f"(({pc}) ? \"true\" : \"false\")")
                    else:
                        chunks.append(f"str_from_i32((int32_t)({pc}))")
            if not chunks:
                return '""'
            acc = chunks[0]
            for ch in chunks[1:]:
                acc = f"str_concat({acc}, {ch})"
            return acc
        if isinstance(expr, PoolAlloc):
            arena_var = self.arena_stack[-1]
            return f"{expr.struct_name}_pool_create(&{arena_var}, {self.emit_expr(expr.cap_expr)})"
        if isinstance(expr, MethodCall):
            obj_t = self.infer_type(expr.obj)
            if obj_t.startswith("pool<") and obj_t.endswith(">"):
                sname = obj_t[5:-1]
                obj_c = self.emit_expr(expr.obj)
                if expr.method == "spawn":
                    return f"{sname}_pool_spawn({obj_c})"
                if expr.method == "despawn":
                    return f"{sname}_pool_despawn({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "alive":
                    return f"{sname}_pool_alive({obj_c}, {self.emit_expr(expr.args[0])})"
            if obj_t.startswith("chan<") and obj_t.endswith(">"):
                et = obj_t[5:-1]
                cn = f"Chan_{_mangle_type_atom(et)}"
                obj_c = self.emit_expr(expr.obj)
                if expr.method == "send":
                    if expr.args and isinstance(expr.args[0], Ident):
                        self._mark_escaped(expr.args[0].name)
                    return f"{cn}_send({obj_c}, {self._emit_coerced(expr.args[0], et)})"
                if expr.method == "recv":
                    return f"{cn}_recv({obj_c})"
                if expr.method == "try_recv":
                    return f"{cn}_try_recv({obj_c})"
                if expr.method == "close":
                    return f"_cadl_tchan_close({obj_c})"
                if expr.method == "len":
                    return f"_cadl_tchan_len({obj_c})"
                if expr.method == "is_closed":
                    return f"_cadl_tchan_is_closed({obj_c})"
                if expr.method == "free":
                    return f"_cadl_tchan_free({obj_c})"
            if obj_t.startswith("Task<") and obj_t.endswith(">"):
                et = obj_t[5:-1]
                tn_k = f"Task_{_mangle_type_atom(et)}"
                obj_c = self.emit_expr(expr.obj)
                if expr.method in ("join", "await"):
                    return f"{tn_k}_join({obj_c})"
                if expr.method == "is_done":
                    return f"_cadl_thandle_is_done({obj_c})"
            if obj_t.startswith("vec<") and obj_t.endswith(">"):
                et = obj_t[4:-1]
                vn = self.vec_mangle(et)
                obj_c = self.emit_expr(expr.obj)
                if expr.method == "push":
                    if expr.args and isinstance(expr.args[0], Ident):
                        self._mark_escaped(expr.args[0].name)
                    val_c = self._emit_coerced(expr.args[0], et)
                    return f"{vn}_push({obj_c}, {val_c})"
                if expr.method == "pop":
                    return f"{vn}_pop({obj_c})"
                if expr.method == "clear":
                    return f"{vn}_clear({obj_c})"
                if expr.method == "free":
                    if isinstance(expr.obj, Ident):
                        return f"({vn}_free({obj_c}), ({obj_c} = NULL))"
                    return f"{vn}_free({obj_c})"

                # Functional vec<T> pipelines lowered to inline C99 loops
                if expr.method in ("filter", "map", "par_map", "any", "all", "find", "count", "fold", "for_each", "sort_by"):
                    self.pipe_counter += 1
                    pid = self.pipe_counter
                    src_var = f"_cadl_src_{pid}"
                    idx_var = f"_cadl_i_{pid}"
                    is_temp_chain = isinstance(expr.obj, MethodCall) and expr.obj.method in ("filter", "map")
                    self.emit(f"{vn} {src_var} = {obj_c};")

                    def _get_cl(arg_node) -> ClosureExpr:
                        if isinstance(arg_node, Ident) and arg_node.name in self.closures:
                            return self.closures[arg_node.name][0]
                        return arg_node

                    if expr.method == "filter":
                        cl = _get_cl(expr.args[0])
                        pname = cl.params[0][0]
                        out_var = f"_cadl_flt_{pid}"
                        self.emit(f"{vn} {out_var} = {vn}_create();")
                        self.emit(f"for (int32_t {idx_var} = 0; {idx_var} < {src_var}->len; {idx_var}++) {{")
                        self.indent += 1
                        self.push_scope()
                        self.set_var(pname, et)
                        self.emit(f"{self.c_type(et)} {pname} = {src_var}->data[{idx_var}];")
                        pred_c = self.emit_expr(cl.body)
                        self.emit(f"if ({pred_c}) {{ {vn}_push({out_var}, {pname}); }}")
                        self.pop_scope()
                        self.indent -= 1
                        self.emit("}")
                        if is_temp_chain:
                            self.emit(f"{vn}_free({src_var});")
                        return out_var

                    if expr.method == "par_map":
                        cl = _get_cl(expr.args[0])
                        pname = cl.params[0][0]
                        out_t = getattr(expr, "_inferred_type", f"vec<{et}>")
                        out_et = out_t[4:-1]
                        out_vn = self.vec_mangle(out_et)
                        out_var = f"_cadl_pmap_{pid}"
                        caps: List[Tuple[str, str]] = []
                        self._collect_free_vars(cl.body, {pname}, caps)
                        env_name = f"_cadl_pmap_{pid}_env"
                        fn_name = f"_cadl_pmap_{pid}_fn"
                        # Hoist parallel chunk worker function
                        saved_lines = self.lines
                        saved_indent = self.indent
                        saved_scopes = self.scopes
                        saved_defers = self.defer_stack
                        saved_auto_free = self.auto_free_stack
                        saved_loop_depths = self.loop_scope_depths
                        saved_arenas = self.arena_stack
                        saved_ret = self.current_fn_ret
                        saved_mut = self.mut_ref_vars
                        self.lines = []
                        self.indent = 0
                        self.scopes = [{}]
                        self.defer_stack = [[]]
                        self.auto_free_stack = [[]]
                        self.loop_scope_depths = []
                        self.arena_stack = []
                        self.current_fn_ret = "void"
                        self.mut_ref_vars = set()
                        self.emit("typedef struct {")
                        self.indent += 1
                        self.emit(f"{vn} _src;")
                        self.emit(f"{out_vn} _out;")
                        self.emit("int32_t _start;")
                        self.emit("int32_t _end;")
                        for cn, ct in caps:
                            self.emit(f"{self.c_type(ct)} {cn};")
                        self.indent -= 1
                        self.emit(f"}} {env_name};")
                        self.emit(f"static void {fn_name}(void *_cadl_arg) {{")
                        self.indent += 1
                        self.emit(f"{env_name} *_cadl_e = ({env_name} *)_cadl_arg;")
                        self.emit(f"{vn} _s = _cadl_e->_src; {out_vn} _o = _cadl_e->_out;")
                        self.emit("int32_t _st = _cadl_e->_start; int32_t _en = _cadl_e->_end;")
                        for cn, ct in caps:
                            self.set_var(cn, ct)
                            self.emit(f"{self.c_type(ct)} {cn} = _cadl_e->{cn};")
                        self.emit("free(_cadl_e);")
                        self.emit("for (int32_t _i = _st; _i < _en; _i++) {")
                        self.indent += 1
                        self.set_var(pname, et)
                        self.emit(f"{self.c_type(et)} {pname} = _s->data[_i];")
                        val_c = self.emit_expr(cl.body)
                        self.emit(f"_o->data[_i] = {val_c};")
                        self.indent -= 1
                        self.emit("}")
                        self.indent -= 1
                        self.emit("}")
                        self.hoisted_fns.extend(self.lines)
                        self.lines = saved_lines
                        self.indent = saved_indent
                        self.scopes = saved_scopes
                        self.defer_stack = saved_defers
                        self.auto_free_stack = saved_auto_free
                        self.loop_scope_depths = saved_loop_depths
                        self.arena_stack = saved_arenas
                        self.current_fn_ret = saved_ret
                        self.mut_ref_vars = saved_mut

                        # Pre-allocate output vec to exact length (lock-free disjoint writes!)
                        self.emit(f"{out_vn} {out_var} = {out_vn}_create();")
                        self.emit(f"if ({src_var}->len > {out_var}->cap) {{ {out_var}->cap = {src_var}->len; {out_var}->data = ({self.c_type(out_et)} *)realloc({out_var}->data, (size_t){out_var}->cap * sizeof({self.c_type(out_et)})); }}")
                        self.emit(f"{out_var}->len = {src_var}->len;")
                        self.emit(f"if ({src_var}->len < 64 || task_workers() <= 1) {{")
                        self.indent += 1
                        self.emit(f"for (int32_t {idx_var} = 0; {idx_var} < {src_var}->len; {idx_var}++) {{")
                        self.indent += 1
                        self.push_scope()
                        self.set_var(pname, et)
                        self.emit(f"{self.c_type(et)} {pname} = {src_var}->data[{idx_var}];")
                        self.emit(f"{out_var}->data[{idx_var}] = {self.emit_expr(cl.body)};")
                        self.pop_scope()
                        self.indent -= 1
                        self.emit("}")
                        self.indent -= 1
                        self.emit("} else {")
                        self.indent += 1
                        self.emit(f"int32_t _nw_{pid} = task_workers() * 2;")
                        self.emit(f"if (_nw_{pid} > {src_var}->len) _nw_{pid} = {src_var}->len;")
                        self.emit(f"int32_t _chunk_{pid} = ({src_var}->len + _nw_{pid} - 1) / _nw_{pid};")
                        self.emit(f"for (int32_t _st_{pid} = 0; _st_{pid} < {src_var}->len; _st_{pid} += _chunk_{pid}) {{")
                        self.indent += 1
                        self.emit(f"int32_t _en_{pid} = _st_{pid} + _chunk_{pid}; if (_en_{pid} > {src_var}->len) _en_{pid} = {src_var}->len;")
                        self.emit(f"{env_name} *_pe = ({env_name} *)malloc(sizeof({env_name}));")
                        self.emit(f"_pe->_src = {src_var}; _pe->_out = {out_var}; _pe->_start = _st_{pid}; _pe->_end = _en_{pid};")
                        for cn, _ in caps:
                            self.emit(f"_pe->{cn} = {cn};")
                        self.emit(f"_cadl_tp_submit({fn_name}, _pe);")
                        self.indent -= 1
                        self.emit("}")
                        self.emit("join_all();")
                        self.indent -= 1
                        self.emit("}")
                        if is_temp_chain:
                            self.emit(f"{vn}_free({src_var});")
                        return out_var

                    if expr.method == "map":
                        cl = _get_cl(expr.args[0])
                        pname = cl.params[0][0]
                        out_t = getattr(expr, "_inferred_type", f"vec<{et}>")
                        out_et = out_t[4:-1]
                        out_vn = self.vec_mangle(out_et)
                        out_var = f"_cadl_map_{pid}"
                        self.emit(f"{out_vn} {out_var} = {out_vn}_create();")
                        self.emit(f"for (int32_t {idx_var} = 0; {idx_var} < {src_var}->len; {idx_var}++) {{")
                        self.indent += 1
                        self.push_scope()
                        self.set_var(pname, et)
                        self.emit(f"{self.c_type(et)} {pname} = {src_var}->data[{idx_var}];")
                        val_c = self.emit_expr(cl.body)
                        self.emit(f"{out_vn}_push({out_var}, {val_c});")
                        self.pop_scope()
                        self.indent -= 1
                        self.emit("}")
                        if is_temp_chain:
                            self.emit(f"{vn}_free({src_var});")
                        return out_var

                    if expr.method in ("any", "all"):
                        cl = _get_cl(expr.args[0])
                        pname = cl.params[0][0]
                        out_var = f"_cadl_{expr.method}_{pid}"
                        init_val = "false" if expr.method == "any" else "true"
                        self.emit(f"bool {out_var} = {init_val};")
                        self.emit(f"for (int32_t {idx_var} = 0; {idx_var} < {src_var}->len; {idx_var}++) {{")
                        self.indent += 1
                        self.push_scope()
                        self.set_var(pname, et)
                        self.emit(f"{self.c_type(et)} {pname} = {src_var}->data[{idx_var}];")
                        pred_c = self.emit_expr(cl.body)
                        if expr.method == "any":
                            self.emit(f"if ({pred_c}) {{ {out_var} = true; break; }}")
                        else:
                            self.emit(f"if (!({pred_c})) {{ {out_var} = false; break; }}")
                        self.pop_scope()
                        self.indent -= 1
                        self.emit("}")
                        if is_temp_chain:
                            self.emit(f"{vn}_free({src_var});")
                        return out_var

                    if expr.method == "find":
                        cl = _get_cl(expr.args[0])
                        pname = cl.params[0][0]
                        on = self.opt_mangle(et)
                        out_var = f"_cadl_fnd_{pid}"
                        self.emit(f"{on} {out_var} = (({on}){{ .is_some = false }});")
                        self.emit(f"for (int32_t {idx_var} = 0; {idx_var} < {src_var}->len; {idx_var}++) {{")
                        self.indent += 1
                        self.push_scope()
                        self.set_var(pname, et)
                        self.emit(f"{self.c_type(et)} {pname} = {src_var}->data[{idx_var}];")
                        pred_c = self.emit_expr(cl.body)
                        self.emit(f"if ({pred_c}) {{ {out_var} = (({on}){{ .is_some = true, .val = {pname} }}); break; }}")
                        self.pop_scope()
                        self.indent -= 1
                        self.emit("}")
                        if is_temp_chain:
                            self.emit(f"{vn}_free({src_var});")
                        return out_var

                    if expr.method == "count":
                        cl = _get_cl(expr.args[0])
                        pname = cl.params[0][0]
                        out_var = f"_cadl_cnt_{pid}"
                        self.emit(f"int32_t {out_var} = 0;")
                        self.emit(f"for (int32_t {idx_var} = 0; {idx_var} < {src_var}->len; {idx_var}++) {{")
                        self.indent += 1
                        self.push_scope()
                        self.set_var(pname, et)
                        self.emit(f"{self.c_type(et)} {pname} = {src_var}->data[{idx_var}];")
                        pred_c = self.emit_expr(cl.body)
                        self.emit(f"if ({pred_c}) {{ {out_var}++; }}")
                        self.pop_scope()
                        self.indent -= 1
                        self.emit("}")
                        if is_temp_chain:
                            self.emit(f"{vn}_free({src_var});")
                        return out_var

                    if expr.method == "fold":
                        init_t = getattr(expr, "_inferred_type", self.infer_type(expr.args[0]))
                        init_c = self.emit_expr(expr.args[0])
                        cl = _get_cl(expr.args[1])
                        acc_name = cl.params[0][0]
                        elem_name = cl.params[1][0]
                        out_var = f"_cadl_fld_{pid}"
                        self.emit(f"{self.c_type(init_t)} {out_var} = {init_c};")
                        self.emit(f"for (int32_t {idx_var} = 0; {idx_var} < {src_var}->len; {idx_var}++) {{")
                        self.indent += 1
                        self.push_scope()
                        self.set_var(acc_name, init_t)
                        self.set_var(elem_name, et)
                        self.emit(f"{self.c_type(init_t)} {acc_name} = {out_var};")
                        self.emit(f"{self.c_type(et)} {elem_name} = {src_var}->data[{idx_var}];")
                        nxt_c = self.emit_expr(cl.body)
                        self.emit(f"{out_var} = {nxt_c};")
                        self.pop_scope()
                        self.indent -= 1
                        self.emit("}")
                        if is_temp_chain:
                            self.emit(f"{vn}_free({src_var});")
                        return out_var

                    if expr.method == "for_each":
                        cl = _get_cl(expr.args[0])
                        pname = cl.params[0][0]
                        self.emit(f"for (int32_t {idx_var} = 0; {idx_var} < {src_var}->len; {idx_var}++) {{")
                        self.indent += 1
                        self.push_scope()
                        self.set_var(pname, et)
                        self.emit(f"{self.c_type(et)} {pname} = {src_var}->data[{idx_var}];")
                        if cl.is_block:
                            for s in cl.body:
                                self.emit_stmt(s)
                            self.emit_defers_for_current_scope()
                        else:
                            self.emit(f"(void)({self.emit_expr(cl.body)});")
                        self.pop_scope()
                        self.indent -= 1
                        self.emit("}")
                        if is_temp_chain:
                            self.emit(f"{vn}_free({src_var});")
                        return "0"

                    if expr.method == "sort_by":
                        # In-place O(n log n) heapsort supporting arbitrary captured variables!
                        cl = _get_cl(expr.args[0])
                        pa = cl.params[0][0]
                        pb = cl.params[1][0]
                        cmp_rt = getattr(expr, "_cmp_ret_type", "bool")
                        ct_e = self.c_type(et)
                        n_var = f"_cadl_n_{pid}"
                        self.emit(f"{{ int32_t {n_var} = {src_var}->len;")
                        self.indent += 1
                        self.push_scope()
                        self.set_var(pa, et)
                        self.set_var(pb, et)
                        # Build max-heap then extract; a < b means a comes before b, so max-heap puts largest at root
                        self.emit(f"for (int32_t _st = {n_var} / 2 - 1; _st >= 0; _st--) {{")
                        self.indent += 1
                        self.emit(f"int32_t _root = _st;")
                        self.emit(f"while (_root * 2 + 1 < {n_var}) {{")
                        self.indent += 1
                        self.emit(f"int32_t _ch = _root * 2 + 1;")
                        self.emit(f"if (_ch + 1 < {n_var}) {{")
                        self.indent += 1
                        self.emit(f"{ct_e} {pa} = {src_var}->data[_ch]; {ct_e} {pb} = {src_var}->data[_ch + 1];")
                        c1 = self.emit_expr(cl.body)
                        cond1 = f"({c1})" if cmp_rt == "bool" else f"(({c1}) < 0)"
                        self.emit(f"if ({cond1}) _ch++;")
                        self.indent -= 1
                        self.emit("}")
                        self.emit(f"{ct_e} {pa} = {src_var}->data[_root]; {ct_e} {pb} = {src_var}->data[_ch];")
                        c2 = self.emit_expr(cl.body)
                        cond2 = f"({c2})" if cmp_rt == "bool" else f"(({c2}) < 0)"
                        self.emit(f"if ({cond2}) {{ {ct_e} _sw = {src_var}->data[_root]; {src_var}->data[_root] = {src_var}->data[_ch]; {src_var}->data[_ch] = _sw; _root = _ch; }} else break;")
                        self.indent -= 1
                        self.emit("}")
                        self.indent -= 1
                        self.emit("}")
                        self.emit(f"for (int32_t _end = {n_var} - 1; _end > 0; _end--) {{")
                        self.indent += 1
                        self.emit(f"{ct_e} _sw = {src_var}->data[_end]; {src_var}->data[_end] = {src_var}->data[0]; {src_var}->data[0] = _sw;")
                        self.emit("int32_t _root = 0;")
                        self.emit("while (_root * 2 + 1 < _end) {")
                        self.indent += 1
                        self.emit("int32_t _ch = _root * 2 + 1;")
                        self.emit("if (_ch + 1 < _end) {")
                        self.indent += 1
                        self.emit(f"{ct_e} {pa} = {src_var}->data[_ch]; {ct_e} {pb} = {src_var}->data[_ch + 1];")
                        c3 = self.emit_expr(cl.body)
                        cond3 = f"({c3})" if cmp_rt == "bool" else f"(({c3}) < 0)"
                        self.emit(f"if ({cond3}) _ch++;")
                        self.indent -= 1
                        self.emit("}")
                        self.emit(f"{ct_e} {pa} = {src_var}->data[_root]; {ct_e} {pb} = {src_var}->data[_ch];")
                        c4 = self.emit_expr(cl.body)
                        cond4 = f"({c4})" if cmp_rt == "bool" else f"(({c4}) < 0)"
                        self.emit(f"if ({cond4}) {{ {ct_e} _sw2 = {src_var}->data[_root]; {src_var}->data[_root] = {src_var}->data[_ch]; {src_var}->data[_ch] = _sw2; _root = _ch; }} else break;")
                        self.indent -= 1
                        self.emit("}")
                        self.indent -= 1
                        self.emit("}")
                        self.pop_scope()
                        self.indent -= 1
                        self.emit("}")
                        return "0"
            if obj_t.startswith("map<") and obj_t.endswith(">"):
                kt, vt = obj_t[4:-1].split(",", 1)
                mn = self.map_mangle(kt, vt)
                obj_c = self.emit_expr(expr.obj)
                if expr.method == "set":
                    if len(expr.args) >= 2 and isinstance(expr.args[1], Ident):
                        self._mark_escaped(expr.args[1].name)
                    return f"{mn}_set({obj_c}, {self.emit_expr(expr.args[0])}, {self._emit_coerced(expr.args[1], vt)})"
                if expr.method == "get":
                    return f"{mn}_get({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "has":
                    return f"{mn}_has({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "del":
                    return f"{mn}_del({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "clear":
                    return f"{mn}_clear({obj_c})"
                if expr.method == "free":
                    if isinstance(expr.obj, Ident):
                        return f"({mn}_free({obj_c}), ({obj_c} = NULL))"
                    return f"{mn}_free({obj_c})"
            if obj_t.startswith("Option<") and obj_t.endswith(">"):
                on = self.opt_mangle(obj_t[7:-1])
                obj_c = self.emit_expr(expr.obj)
                if expr.method == "is_some": return f"(({obj_c}).is_some)"
                if expr.method == "is_none": return f"(!({obj_c}).is_some)"
                if expr.method == "unwrap":
                    if self.debug:
                        fn_esc = expr.filename.replace("\\", "/")
                        return f'{on}_unwrap_dbg({obj_c}, "{fn_esc}", {expr.line})'
                    return f"{on}_unwrap({obj_c})"
                if expr.method == "unwrap_or": return f"{on}_unwrap_or({obj_c}, {self.emit_expr(expr.args[0])})"
            if obj_t.startswith("Result<") and obj_t.endswith(">"):
                ok_t, err_t = _split_top_level_args(obj_t[7:-1])
                rn = self.res_mangle(ok_t, err_t)
                obj_c = self.emit_expr(expr.obj)
                if expr.method == "is_ok": return f"(({obj_c}).is_ok)"
                if expr.method == "is_err": return f"(!({obj_c}).is_ok)"
                if expr.method == "unwrap":
                    if self.debug:
                        fn_esc = expr.filename.replace("\\", "/")
                        return f'{rn}_unwrap_dbg({obj_c}, "{fn_esc}", {expr.line})'
                    return f"{rn}_unwrap({obj_c})"
                if expr.method == "unwrap_or": return f"{rn}_unwrap_or({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "unwrap_err":
                    if self.debug:
                        fn_esc = expr.filename.replace("\\", "/")
                        return f'{rn}_unwrap_err_dbg({obj_c}, "{fn_esc}", {expr.line})'
                    return f"{rn}_unwrap_err({obj_c})"
            if _is_dyn_type(obj_t):
                tname = _dyn_trait_name(obj_t)
                tdecl = self.traits.get(tname)
                tm_match = None
                if tdecl:
                    for tm in tdecl.methods:
                        if tm.name == expr.method:
                            tm_match = tm
                            break
                obj_c = self.emit_expr(expr.obj)
                c_args = [obj_c]
                if tm_match:
                    r_args = _resolve_call_args(tm_match.params[1:], expr.args, expr.named_args, f"Method 'dyn {tname}.{expr.method}()'", expr.filename, expr.line)
                    for a, p in zip(r_args, tm_match.params[1:]):
                        c_args.append(self._emit_coerced(a, p.type_name))
                else:
                    for a in expr.args:
                        c_args.append(self.emit_expr(a))
                return f"_cadl_dyn_{tname}_{expr.method}({', '.join(c_args)})"
            if obj_t in self.structs:
                for fn_f, ft_f in self.structs[obj_t].fields:
                    if fn_f == expr.method and _is_fn_type(ft_f):
                        ep, _ = _split_fn_type(ft_f)
                        obj_c = self.emit_expr(expr.obj)
                        self.clo_counter += 1
                        fvar = f"_cadl_fn_{self.clo_counter}"
                        self.emit(f"{self.c_type(ft_f)} {fvar} = ({obj_c}).{expr.method};")
                        prev_exp = self.expected_type
                        args_c = [f"{fvar}._env"]
                        for a, pt in zip(expr.args, ep):
                            self.expected_type = pt
                            args_c.append(self.emit_expr(a))
                        self.expected_type = prev_exp
                        return f"{fvar}.call({', '.join(args_c)})"
            if (obj_t, expr.method) in self.methods:
                mfn = self.methods[(obj_t, expr.method)]
                obj_c = self.emit_expr(expr.obj)
                if mfn.params and mfn.params[0].is_mut:
                    recv_c = f"&({obj_c})"
                else:
                    recv_c = obj_c
                r_args = _resolve_call_args(mfn.params[1:], expr.args, expr.named_args, f"Method '{obj_t}.{expr.method}()'", expr.filename, expr.line)
                all_args = [recv_c] + [self._emit_coerced(a, p.type_name) for a, p in zip(r_args, mfn.params[1:])]
                return f"{mfn.name}({', '.join(all_args)})"
            raise RuntimeError(f"Unsupported method call: {expr}")
        if isinstance(expr, UnaryOp):
            ut = self.infer_type(expr.expr)
            if expr.op == "-" and (ut, "neg") in self.methods:
                mfn = self.methods[(ut, "neg")]
                return f"{mfn.name}({self.emit_expr(expr.expr)})"
            return f"({expr.op}{self.emit_expr(expr.expr)})"
        if isinstance(expr, BinOp):
            lt = self.infer_type(expr.left)
            rt = self.infer_type(expr.right)
            if lt == "str" and rt == "str":
                if expr.op == "+":
                    return f"str_concat({self.emit_expr(expr.left)}, {self.emit_expr(expr.right)})"
                if expr.op == "==":
                    return f"str_eq({self.emit_expr(expr.left)}, {self.emit_expr(expr.right)})"
                if expr.op == "!=":
                    return f"(!str_eq({self.emit_expr(expr.left)}, {self.emit_expr(expr.right)}))"
            if lt not in NUMERIC_TYPES:
                mname = _BINOP_METHOD.get(expr.op)
                if mname and (lt, mname) in self.methods:
                    mfn = self.methods[(lt, mname)]
                    lc = self.emit_expr(expr.left)
                    rc = self._emit_coerced(expr.right, mfn.params[1].type_name)
                    if expr.op == "==":
                        return f"{mfn.name}({lc}, {rc})"
                    if expr.op == "!=":
                        return f"(!{mfn.name}({lc}, {rc}))"
                    if expr.op in ("<", "<=", ">", ">="):
                        return f"({mfn.name}({lc}, {rc}) {expr.op} 0)"
                    return f"{mfn.name}({lc}, {rc})"
            if self.debug and lt in ("i32", "i64") and rt in ("i32", "i64") and expr.op in ("+", "-", "*", "/", "%"):
                op_map = {"+": "add", "-": "sub", "*": "mul", "/": "div", "%": "mod"}
                it = "i64" if "i64" in (lt, rt) else "i32"
                fn_esc = expr.filename.replace("\\", "/")
                return f'cadl_dbg_{op_map[expr.op]}_{it}({self.emit_expr(expr.left)}, {self.emit_expr(expr.right)}, "{fn_esc}", {expr.line})'
            return f"({self.emit_expr(expr.left)} {expr.op} {self.emit_expr(expr.right)})"
        if isinstance(expr, FieldAccess):
            obj_t = self.infer_type(expr.obj)
            if _is_array_type(obj_t) and expr.field == "len":
                return str(_split_array_type(obj_t)[1])
            if _is_tuple_type(obj_t):
                return f"({self.emit_expr(expr.obj)})._{expr.field}"
            if obj_t.startswith("pool<") or obj_t.startswith("soa<") or obj_t.startswith("vec<") or obj_t.startswith("map<"):
                return f"({self.emit_expr(expr.obj)})->{expr.field}"
            return f"{self.emit_expr(expr.obj)}.{expr.field}"
        if isinstance(expr, IndexAccess):
            obj_t = self.infer_type(expr.obj)
            if _is_array_type(obj_t):
                an = _mangle_type_atom(obj_t)
                is_lval = isinstance(expr.obj, (Ident, FieldAccess, IndexAccess))
                if self.debug:
                    fn_esc = expr.filename.replace("\\", "/")
                    if is_lval:
                        return f'(*{an}_at_dbg(&({self.emit_expr(expr.obj)}), {self.emit_expr(expr.index)}, "{fn_esc}", {expr.line}))'
                    return f'{an}_get_dbg({self.emit_expr(expr.obj)}, {self.emit_expr(expr.index)}, "{fn_esc}", {expr.line})'
                if is_lval:
                    return f"(*{an}_at(&({self.emit_expr(expr.obj)}), {self.emit_expr(expr.index)}))"
                return f"{an}_get({self.emit_expr(expr.obj)}, {self.emit_expr(expr.index)})"
            if obj_t.startswith("vec<") and obj_t.endswith(">"):
                vn = self.vec_mangle(obj_t[4:-1])
                if self.debug:
                    fn_esc = expr.filename.replace("\\", "/")
                    return f'(*{vn}_at_dbg({self.emit_expr(expr.obj)}, {self.emit_expr(expr.index)}, "{fn_esc}", {expr.line}))'
                return f"(*{vn}_at({self.emit_expr(expr.obj)}, {self.emit_expr(expr.index)}))"
            if obj_t.startswith("map<") and obj_t.endswith(">"):
                kt, vt = obj_t[4:-1].split(",", 1)
                mn = self.map_mangle(kt, vt)
                return f"(*{mn}_at({self.emit_expr(expr.obj)}, {self.emit_expr(expr.index)}))"
            if obj_t.startswith("pool<") and obj_t.endswith(">"):
                sname = obj_t[5:-1]
                return f"(*{sname}_pool_at({self.emit_expr(expr.obj)}, {self.emit_expr(expr.index)}))"
            if self.debug and isinstance(expr.obj, FieldAccess) and self.infer_type(expr.obj.obj).startswith("soa<"):
                soa_c = self.emit_expr(expr.obj.obj)
                fn_esc = expr.filename.replace("\\", "/")
                return f'{self.emit_expr(expr.obj)}[cadl_dbg_bounds_check({self.emit_expr(expr.index)}, ({soa_c})->len, "{self.infer_type(expr.obj.obj)}.{expr.obj.field}", "{fn_esc}", {expr.line})]'
            return f"{self.emit_expr(expr.obj)}[{self.emit_expr(expr.index)}]"
        if isinstance(expr, CallExpr):
            if expr.callee == "Some":
                exp_opt = self.expected_type if (self.expected_type and self.expected_type.startswith("Option<") and self.expected_type.endswith(">")) else None
                inner_t = exp_opt[7:-1] if exp_opt else None
                val_c = self._emit_coerced(expr.args[0], inner_t)
                vt = inner_t or self.infer_type(expr.args[0])
                opt_t = exp_opt or f"Option<{vt}>"
                return f"(({self.c_type(opt_t)}){{ .is_some = true, .val = {val_c} }})"
            if expr.callee == "Ok":
                res_t = self.expected_type if (self.expected_type and self.expected_type.startswith("Result<") and self.expected_type.endswith(">")) else self.current_fn_ret
                inner_t = _split_top_level_args(res_t[7:-1])[0] if (res_t.startswith("Result<") and res_t.endswith(">")) else None
                val_c = self._emit_coerced(expr.args[0], inner_t)
                return f"(({self.c_type(res_t)}){{ .is_ok = true, .val = {val_c} }})"
            if expr.callee == "Err":
                res_t = self.expected_type if (self.expected_type and self.expected_type.startswith("Result<") and self.expected_type.endswith(">")) else self.current_fn_ret
                inner_t = _split_top_level_args(res_t[7:-1])[1] if (res_t.startswith("Result<") and res_t.endswith(">")) else None
                err_c = self._emit_coerced(expr.args[0], inner_t)
                return f"(({self.c_type(res_t)}){{ .is_ok = false, .err = {err_c} }})"
            if expr.callee == "thread_spawn":
                return f"_cadl_thread_spawn({expr.args[0].name}, {self.emit_expr(expr.args[1])})"
            if expr.callee == "cpu_cores":
                self.uses_openmp = True
            if expr.callee == "assert":
                fn_esc = expr.filename.replace("\\", "/")
                return f'_cadl_assert_impl({self.emit_expr(expr.args[0])}, {self.emit_expr(expr.args[1])}, "{fn_esc}", {expr.line})'
            if expr.callee == "panic":
                fn_esc = expr.filename.replace("\\", "/")
                return f'_cadl_panic_impl({self.emit_expr(expr.args[0])}, "{fn_esc}", {expr.line})'
            if expr.callee == "to_f32":
                return f"((float)({self.emit_expr(expr.args[0])}))"
            if expr.callee == "to_i32":
                return f"((int32_t)({self.emit_expr(expr.args[0])}))"
            if expr.callee in ("sqrt", "sin", "cos", "atan2"):
                args_c = ", ".join(self.emit_expr(a) for a in expr.args)
                return f"{expr.callee}f({args_c})"
            if expr.callee in self.closures:
                cl_node, cl_ptypes, cl_ret = self.closures[expr.callee]
                self.pipe_counter += 1
                cid = self.pipe_counter
                arg_vals = [self.emit_expr(a) for a in expr.args]
                if cl_ret != "void":
                    res_var = f"_cadl_cl_{cid}"
                    self.emit(f"{self.c_type(cl_ret)} {res_var};")
                self.emit("{")
                self.indent += 1
                self.push_scope()
                for (pn, _), pt, av in zip(cl_node.params, cl_ptypes, arg_vals):
                    self.set_var(pn, pt)
                    self.emit(f"{self.c_type(pt)} {pn} = {av};")
                if cl_node.is_block:
                    for s in cl_node.body:
                        self.emit_stmt(s)
                    self.emit_defers_for_current_scope()
                else:
                    body_c = self.emit_expr(cl_node.body)
                    if cl_ret != "void":
                        self.emit(f"{res_var} = {body_c};")
                    else:
                        self.emit(f"(void)({body_c});")
                self.pop_scope()
                self.indent -= 1
                self.emit("}")
                return res_var if cl_ret != "void" else "0"
            var_fn_t = self.get_var(expr.callee)
            if _is_fn_type(var_fn_t) and any(expr.callee in s for s in self.scopes):
                ep, _ = _split_fn_type(var_fn_t)
                args_c = [f"{expr.callee}._env"]
                for a, pt in zip(expr.args, ep):
                    args_c.append(self._emit_coerced(a, pt))
                return f"{expr.callee}.call({', '.join(args_c)})"
            if expr.callee in self.funcs:
                fdecl = self.funcs[expr.callee]
                r_args = _resolve_call_args(fdecl.params, expr.args, expr.named_args, f"Function '{expr.callee}'", expr.filename, expr.line)
                parts_c = []
                for p, a in zip(fdecl.params, r_args):
                    tgt_p = f"soa<{p.type_name}>" if p.is_soa else p.type_name
                    parts_c.append(self._emit_coerced(a, tgt_p))
                return f"{expr.callee}({', '.join(parts_c)})"
            args_c = ", ".join(self.emit_expr(a) for a in expr.args)
            return f"{expr.callee}({args_c})"
        raise RuntimeError(f"Unsupported expression: {expr}")


# =====================================================================
# Native Compilation & CLI
# =====================================================================

def compile_native(
    c_code: str,
    out_bin: str,
    no_console: bool = False,
    use_openmp: bool = False,
    extra_libs: Optional[List[str]] = None,
    debug: bool = False,
    sanitize: bool = False,
) -> float:
    cc = shutil.which("gcc") or shutil.which("clang")
    if not cc:
        print("Error: gcc or clang is required to build native binaries.", file=sys.stderr)
        sys.exit(1)

    with tempfile.TemporaryDirectory(prefix="cadl_") as tmp:
        c_path = os.path.join(tmp, "out.c")
        with open(c_path, "w", encoding="utf-8") as f:
            f.write(c_code)

        if debug:
            flags = [cc, "-O0", "-g", "-std=c99", "-DCADL_DEBUG=1"]
        else:
            flags = [cc, "-O3", "-march=native", "-std=c99"]
        if sanitize:
            flags.append("-fsanitize=address,undefined")
        if use_openmp:
            flags.append("-fopenmp")
        for inc_dir in _LAST_C_IMPORTS["include_dirs"]:
            flags.extend(["-I", inc_dir])
        flags.append(c_path)
        for c_src_file in _LAST_C_IMPORTS["c_sources"]:
            flags.append(c_src_file)
        flags += ["-o", out_bin]
        if os.name == "nt":
            flags += ["-mstackrealign", "-lgdi32", "-luser32", "-lwinmm", "-lws2_32", "-lwinhttp", "-lopengl32", "-ladvapi32", "-lm"]
            if no_console:
                flags.append("-mwindows")
        else:
            flags += ["-lm", "-pthread", "-ldl"]
        if extra_libs:
            flags.extend(extra_libs)
        for c_lib in _LAST_C_IMPORTS["link_libs"]:
            if c_lib not in flags:
                flags.append(c_lib)

        t0 = time.perf_counter()
        res = subprocess.run(flags, capture_output=True, text=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if res.returncode != 0:
            print("Internal C compiler error:\n", res.stderr, file=sys.stderr)
            sys.exit(1)
        return elapsed_ms


# =============================================================================
# Incremental Build Cache, Benchmark Runner & WebAssembly Backend
# =============================================================================

_CADL_CACHE_VERSION = "10.0.0"


def _get_cache_dir(entry_path: Optional[str] = None) -> str:
    mf = _find_manifest()
    if mf:
        base = os.path.dirname(os.path.abspath(mf))
    elif entry_path:
        base = os.path.dirname(os.path.abspath(entry_path))
    else:
        base = os.getcwd()
    return os.path.join(base, "target", "cache")


def _compute_build_hash(
    c_code: str,
    cc: str,
    no_console: bool,
    use_openmp: bool,
    extra_libs: Optional[List[str]],
    debug: bool,
    sanitize: bool,
    extra_tag: str = "",
) -> str:
    h = hashlib.sha256()
    h.update(_CADL_CACHE_VERSION.encode("utf-8"))
    h.update(b"\x00")
    h.update((cc or "").encode("utf-8"))
    h.update(b"\x00")
    h.update(os.name.encode("utf-8"))
    h.update(b"\x00")
    flags_sig = f"nc={int(no_console)}|omp={int(use_openmp)}|dbg={int(debug)}|san={int(sanitize)}|libs={','.join(extra_libs or [])}|tag={extra_tag}"
    h.update(flags_sig.encode("utf-8"))
    h.update(b"\x00")
    h.update(c_code.encode("utf-8"))
    for c_lib in _LAST_C_IMPORTS["link_libs"]:
        h.update(b"\x00lib:")
        h.update(c_lib.encode("utf-8"))
    for dep_f in list(_LAST_C_IMPORTS["header_files"]) + list(_LAST_C_IMPORTS["c_sources"]):
        h.update(b"\x00cdep:")
        h.update(dep_f.encode("utf-8"))
        if os.path.isfile(dep_f):
            with open(dep_f, "rb") as df:
                h.update(df.read())
    return h.hexdigest()



def _get_obj_cache_dir(entry_path: Optional[str] = None) -> str:
    d = os.path.join(_get_cache_dir(entry_path), "obj")
    os.makedirs(d, exist_ok=True)
    return d


def _ensure_runtime_pch(
    cc: str,
    obj_dir: str,
    compile_flags: List[str],
    debug: bool,
) -> Optional[Tuple[str, str]]:
    """Build or reuse a precompiled header (cadl_rt_<hash>.h.gch) for C_RUNTIME_HEADER.
    Returns (pch_dir, header_basename) or None if PCH generation fails.
    """
    h = hashlib.sha256()
    h.update(_CADL_CACHE_VERSION.encode("utf-8"))
    h.update(b"\x00")
    h.update(cc.encode("utf-8"))
    h.update(b"\x00")
    h.update("|".join(compile_flags).encode("utf-8"))
    h.update(b"\x00")
    h.update(b"dbg=1" if debug else b"dbg=0")
    h.update(b"\x00")
    h.update(C_RUNTIME_HEADER.encode("utf-8"))
    key = h.hexdigest()[:16]

    h_name = f"cadl_rt_{key}.h"
    h_path = os.path.join(obj_dir, h_name)
    gch_path = h_path + ".gch"
    if os.path.isfile(h_path) and os.path.isfile(gch_path) and os.path.getsize(gch_path) > 0:
        return (obj_dir, h_name)

    rt_src = ("#define CADL_DEBUG 1\n" if debug else "") + C_RUNTIME_HEADER + "\n"
    tmp_h = h_path + f".tmp.{os.getpid()}"
    with open(tmp_h, "w", encoding="utf-8") as f:
        f.write(rt_src)
    os.replace(tmp_h, h_path)

    tmp_gch = gch_path + f".tmp.{os.getpid()}"
    cmd = [cc] + compile_flags + ["-x", "c-header", h_path, "-o", tmp_gch]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        try:
            os.remove(tmp_gch)
        except OSError:
            pass
        return None
    os.replace(tmp_gch, gch_path)
    return (obj_dir, h_name)


def compile_incremental_cached(
    codegen: "CCodegen",
    c_code: str,
    stem: str,
    out_bin: Optional[str] = None,
    no_console: bool = False,
    use_openmp: bool = False,
    extra_libs: Optional[List[str]] = None,
    debug: bool = False,
    sanitize: bool = False,
    use_cache: bool = True,
    entry_path: Optional[str] = None,
    extra_tag: str = "",
    shared: bool = False,
) -> Tuple[str, float, bool, str, int, int]:
    """Compile C99 via per-module .o incremental object caching + precompiled runtime header.
    Returns (out_path, compile_ms, full_cache_hit, short_hash, obj_reused, obj_total).
    """
    cc = shutil.which("gcc") or shutil.which("clang")
    if not cc:
        print("Error: gcc or clang is required to build native binaries.", file=sys.stderr)
        sys.exit(1)

    tag_full = (extra_tag + "|shared=1") if shared else extra_tag
    digest = _compute_build_hash(
        c_code, cc, no_console, use_openmp, extra_libs, debug, sanitize, extra_tag=tag_full
    )
    short_hash = digest[:8]
    if shared:
        ext = ".dll" if os.name == "nt" else ".so"
    else:
        ext = ".exe" if os.name == "nt" else ""
    safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem or "cadl_app")

    cache_dir = _get_cache_dir(entry_path)
    os.makedirs(cache_dir, exist_ok=True)
    cached_bin = os.path.join(cache_dir, f"{safe_stem}_{digest[:16]}{ext}")

    if use_cache and os.path.isfile(cached_bin) and os.path.getsize(cached_bin) > 0:
        if out_bin and os.path.abspath(out_bin) != os.path.abspath(cached_bin):
            os.makedirs(os.path.dirname(os.path.abspath(out_bin)), exist_ok=True)
            tmp_out = out_bin + f".tmp.{os.getpid()}"
            shutil.copy2(cached_bin, tmp_out)
            os.replace(tmp_out, out_bin)
            return out_bin, 0.0, True, short_hash, 0, 0
        return cached_bin, 0.0, True, short_hash, 0, 0

    t0 = time.perf_counter()

    # Build base compiler flags (shared by PCH, module .o, and C source .o)
    if debug:
        c_flags = ["-O0", "-g", "-std=c99", "-DCADL_DEBUG=1"]
    else:
        c_flags = ["-O3", "-march=native", "-std=c99"]
    if sanitize:
        c_flags.append("-fsanitize=address,undefined")
    if use_openmp:
        c_flags.append("-fopenmp")
    if shared and os.name != "nt":
        c_flags.append("-fPIC")

    obj_dir = _get_obj_cache_dir(entry_path)
    pch_info = _ensure_runtime_pch(cc, obj_dir, c_flags, debug) if use_cache else None

    inc_flags: List[str] = []
    if pch_info:
        inc_flags.extend(["-I", pch_info[0]])
    for inc_dir in _LAST_C_IMPORTS["include_dirs"]:
        inc_flags.extend(["-I", inc_dir])

    # Hash C header dependencies once for imported .c source cache keys
    c_hdr_hasher = hashlib.sha256()
    for hf in _LAST_C_IMPORTS["header_files"]:
        c_hdr_hasher.update(hf.encode("utf-8"))
        if os.path.isfile(hf):
            with open(hf, "rb") as f_h:
                c_hdr_hasher.update(f_h.read())
    c_hdr_sig = c_hdr_hasher.hexdigest()[:16]

    # Prepare translation unit jobs: (obj_path, c_src_content_or_None, existing_c_path_or_None)
    flags_sig = "|".join(c_flags) + f"|cc={cc}|v={_CADL_CACHE_VERSION}"
    jobs: List[Tuple[str, Optional[str], Optional[str]]] = []

    if pch_info and getattr(codegen, "module_units", None):
        pch_inc = f'#include "{pch_info[1]}"\n'
        split_hdr = codegen.split_header
        for unit_name, unit_body in codegen.module_units:
            tu_src = pch_inc + split_hdr + "\n" + unit_body
            uh = hashlib.sha256((flags_sig + "\x00" + tu_src).encode("utf-8")).hexdigest()[:16]
            obj_p = os.path.join(obj_dir, f"{unit_name}_{uh}.o")
            jobs.append((obj_p, tu_src, None))
    else:
        uh = hashlib.sha256((flags_sig + "\x00" + c_code).encode("utf-8")).hexdigest()[:16]
        obj_p = os.path.join(obj_dir, f"mono_{uh}.o")
        jobs.append((obj_p, c_code, None))

    # Add imported C source files as individually cached .o units
    for c_src_f in _LAST_C_IMPORTS["c_sources"]:
        with open(c_src_f, "rb") as cf:
            c_bytes = cf.read()
        ch = hashlib.sha256((flags_sig + "\x00" + c_hdr_sig + "\x00" + c_src_f).encode("utf-8") + c_bytes).hexdigest()[:16]
        c_stem = re.sub(r"[^A-Za-z0-9_]+", "_", os.path.splitext(os.path.basename(c_src_f))[0])
        obj_p = os.path.join(obj_dir, f"csrc_{c_stem}_{ch}.o")
        jobs.append((obj_p, None, c_src_f))

    obj_total = len(jobs)
    obj_reused = 0
    to_compile: List[Tuple[str, Optional[str], Optional[str]]] = []
    obj_paths: List[str] = []

    for obj_p, tu_src, exist_c in jobs:
        obj_paths.append(obj_p)
        if use_cache and os.path.isfile(obj_p) and os.path.getsize(obj_p) > 0:
            obj_reused += 1
        else:
            to_compile.append((obj_p, tu_src, exist_c))

    # Compile only missing/changed .o units (in parallel when >1)
    if to_compile:
        with tempfile.TemporaryDirectory(prefix="cadl_obj_") as tmp_src_dir:
            def _compile_one(idx_item: Tuple[int, Tuple[str, Optional[str], Optional[str]]]) -> Optional[str]:
                idx, (obj_p, tu_src, exist_c) = idx_item
                if exist_c is not None:
                    src_file = exist_c
                else:
                    src_file = os.path.join(tmp_src_dir, f"u_{idx}.c")
                    with open(src_file, "w", encoding="utf-8") as sf:
                        sf.write(tu_src or "")
                tmp_o = obj_p + f".tmp.{os.getpid()}.{idx}"
                cmd = [cc] + c_flags + inc_flags + ["-c", src_file, "-o", tmp_o]
                res = subprocess.run(cmd, capture_output=True, text=True)
                if res.returncode != 0:
                    try:
                        os.remove(tmp_o)
                    except OSError:
                        pass
                    return res.stderr
                os.replace(tmp_o, obj_p)
                return None

            if len(to_compile) == 1:
                err = _compile_one((0, to_compile[0]))
                if err is not None:
                    print("Internal C compiler error:\n", err, file=sys.stderr)
                    sys.exit(1)
            else:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=min(len(to_compile), os.cpu_count() or 4)) as ex:
                    for err in ex.map(_compile_one, enumerate(to_compile)):
                        if err is not None:
                            print("Internal C compiler error:\n", err, file=sys.stderr)
                            sys.exit(1)

    # Link all .o units into target binary or shared library atomically
    target_bin = cached_bin if use_cache else (out_bin or cached_bin)
    os.makedirs(os.path.dirname(os.path.abspath(target_bin)), exist_ok=True)
    tmp_link = target_bin + f".tmp.{os.getpid()}"
    link_cmd = [cc]
    if shared:
        link_cmd.append("-shared")
    if sanitize:
        link_cmd.append("-fsanitize=address,undefined")
    if use_openmp:
        link_cmd.append("-fopenmp")
    link_cmd.extend(obj_paths)
    link_cmd.extend(["-o", tmp_link])
    if os.name == "nt":
        link_cmd += ["-mstackrealign", "-lgdi32", "-luser32", "-lwinmm", "-lws2_32", "-lwinhttp", "-lopengl32", "-ladvapi32", "-lm"]
        if no_console and not shared:
            link_cmd.append("-mwindows")
    else:
        link_cmd += ["-lm", "-pthread", "-ldl"]
    if extra_libs:
        link_cmd.extend(extra_libs)
    for c_lib in _LAST_C_IMPORTS["link_libs"]:
        if c_lib not in link_cmd:
            link_cmd.append(c_lib)

    res_l = subprocess.run(link_cmd, capture_output=True, text=True)
    if res_l.returncode != 0:
        try:
            os.remove(tmp_link)
        except OSError:
            pass
        print("Internal C linker error:\n", res_l.stderr, file=sys.stderr)
        sys.exit(1)
    os.replace(tmp_link, target_bin)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    if out_bin and os.path.abspath(out_bin) != os.path.abspath(target_bin):
        os.makedirs(os.path.dirname(os.path.abspath(out_bin)), exist_ok=True)
        tmp_cp = out_bin + f".tmp.{os.getpid()}"
        shutil.copy2(target_bin, tmp_cp)
        os.replace(tmp_cp, out_bin)
        return out_bin, elapsed_ms, False, short_hash, obj_reused, obj_total

    return target_bin, elapsed_ms, False, short_hash, obj_reused, obj_total


def compile_native_cached(
    c_code: str,
    stem: str,
    out_bin: Optional[str] = None,
    no_console: bool = False,
    use_openmp: bool = False,
    extra_libs: Optional[List[str]] = None,
    debug: bool = False,
    sanitize: bool = False,
    use_cache: bool = True,
    entry_path: Optional[str] = None,
    extra_tag: str = "",
) -> Tuple[str, float, bool, str]:
    """Compile C99 to native binary using target/cache/ content-addressed caching.
    Returns (bin_path, compile_ms, cache_hit, short_hash).
    """
    cc = shutil.which("gcc") or shutil.which("clang")
    if not cc:
        print("Error: gcc or clang is required to build native binaries.", file=sys.stderr)
        sys.exit(1)

    digest = _compute_build_hash(
        c_code, cc, no_console, use_openmp, extra_libs, debug, sanitize, extra_tag=extra_tag
    )
    short_hash = digest[:8]
    ext = ".exe" if os.name == "nt" else ""
    safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem or "cadl_app")

    if not use_cache:
        if not out_bin:
            raise RuntimeError("out_bin required when use_cache=False")
        ms = compile_native(
            c_code, out_bin, no_console=no_console, use_openmp=use_openmp,
            extra_libs=extra_libs, debug=debug, sanitize=sanitize,
        )
        return out_bin, ms, False, short_hash

    cache_dir = _get_cache_dir(entry_path)
    os.makedirs(cache_dir, exist_ok=True)
    cached_bin = os.path.join(cache_dir, f"{safe_stem}_{digest[:16]}{ext}")

    if os.path.isfile(cached_bin) and os.path.getsize(cached_bin) > 0:
        if out_bin and os.path.abspath(out_bin) != os.path.abspath(cached_bin):
            os.makedirs(os.path.dirname(os.path.abspath(out_bin)), exist_ok=True)
            shutil.copy2(cached_bin, out_bin)
            return out_bin, 0.0, True, short_hash
        return cached_bin, 0.0, True, short_hash

    ms = compile_native(
        c_code, cached_bin, no_console=no_console, use_openmp=use_openmp,
        extra_libs=extra_libs, debug=debug, sanitize=sanitize,
    )

    # Update lightweight cache metadata index
    idx_path = os.path.join(cache_dir, "cache_index.json")
    try:
        idx = {}
        if os.path.isfile(idx_path):
            with open(idx_path, "r", encoding="utf-8") as jf:
                idx = json.load(jf)
        idx[digest[:16]] = {
            "stem": safe_stem,
            "entry": entry_path or "",
            "debug": debug,
            "sanitize": sanitize,
            "size_bytes": os.path.getsize(cached_bin),
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        with open(idx_path, "w", encoding="utf-8") as jf:
            json.dump(idx, jf, indent=2)
    except Exception:
        pass

    if out_bin and os.path.abspath(out_bin) != os.path.abspath(cached_bin):
        os.makedirs(os.path.dirname(os.path.abspath(out_bin)), exist_ok=True)
        shutil.copy2(cached_bin, out_bin)
        return out_bin, ms, False, short_hash

    return cached_bin, ms, False, short_hash


def cmd_clean():
    cache_dir = _get_cache_dir()
    if not os.path.isdir(cache_dir):
        print(f"[cadlc] Cache already clean ({cache_dir} does not exist).")
        return
    file_count = 0
    total_bytes = 0
    for root, _, files in os.walk(cache_dir):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                total_bytes += os.path.getsize(fp)
                file_count += 1
            except OSError:
                pass
    shutil.rmtree(cache_dir, ignore_errors=True)
    if total_bytes >= 1024 * 1024:
        size_str = f"{total_bytes / (1024.0 * 1024.0):.2f} MB"
    else:
        size_str = f"{total_bytes / 1024.0:.1f} KB"
    print(f"[cadlc] Cleaned {file_count} cached file(s) ({size_str}) from {cache_dir}")


# Micro-Benchmark Runner

_CADL_BENCH_HARNESS_C = r'''
#include <math.h>
#ifdef _WIN32
#include <windows.h>
static double _cadl_bench_now_ns(void) {
    static LARGE_INTEGER freq = {0};
    if (freq.QuadPart == 0) QueryPerformanceFrequency(&freq);
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    return ((double)now.QuadPart * 1e9) / (double)freq.QuadPart;
}
#else
#include <time.h>
static double _cadl_bench_now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e9 + (double)ts.tv_nsec;
}
#endif

static volatile int64_t _cadl_bench_sink = 0;

typedef void (*_cadl_bench_fn)(void);
typedef struct {
    const char *name;
    _cadl_bench_fn fn;
} _CadlBenchEntry;

static int _cadl_cmp_dbl(const void *a, const void *b) {
    double da = *(const double *)a, db = *(const double *)b;
    return (da < db) ? -1 : (da > db ? 1 : 0);
}

static void _cadl_fmt_ns(double ns, char *buf, size_t sz) {
    if (ns < 1000.0) snprintf(buf, sz, "%7.1f ns", ns);
    else if (ns < 1e6) snprintf(buf, sz, "%7.2f us", ns / 1e3);
    else if (ns < 1e9) snprintf(buf, sz, "%7.2f ms", ns / 1e6);
    else snprintf(buf, sz, "%7.3f s ", ns / 1e9);
}

static void _cadl_fmt_ops(double ops, char *buf, size_t sz) {
    if (ops >= 1e9) snprintf(buf, sz, "%7.2f Gops/s", ops / 1e9);
    else if (ops >= 1e6) snprintf(buf, sz, "%7.2f Mops/s", ops / 1e6);
    else if (ops >= 1e3) snprintf(buf, sz, "%7.2f Kops/s", ops / 1e3);
    else snprintf(buf, sz, "%7.1f ops/s ", ops);
}
'''


def _discover_bench_files(target: Optional[str]) -> List[str]:
    if target:
        if os.path.isfile(target):
            return [target]
        if os.path.isdir(target):
            found = []
            for root, dirs, files in os.walk(target):
                dirs[:] = [d for d in dirs if d not in ("target", ".git", "cadl_packages")]
                for fn in sorted(files):
                    if fn.endswith(".cadl") and ("bench" in fn.lower()):
                        found.append(os.path.join(root, fn))
            return found
        print(f"Error: benchmark path not found: {target}", file=sys.stderr)
        sys.exit(1)

    found = []
    if os.path.isdir("benches"):
        for fn in sorted(os.listdir("benches")):
            if fn.endswith(".cadl"):
                found.append(os.path.join("benches", fn))
    if not found:
        for fn in sorted(os.listdir(".")):
            if fn.endswith(".cadl") and fn.startswith("bench_"):
                found.append(fn)
    if not found:
        mf = _find_manifest()
        if mf:
            cfg = _parse_cadl_toml(mf)
            entry = cfg.get("package", {}).get("entry", "src/main.cadl")
            if os.path.isfile(entry):
                found.append(entry)
    return found


def cmd_bench(args: List[str]):
    target: Optional[str] = None
    flt: Optional[str] = None
    samples = 5
    target_ms = 120
    fixed_iters = 0
    json_out: Optional[str] = None
    debug_mode = False
    use_cache = True

    i = 0
    while i < len(args):
        a = args[i]
        if a == "--filter" and i + 1 < len(args):
            flt = args[i + 1]
            i += 2
        elif a == "--samples" and i + 1 < len(args):
            samples = max(1, int(args[i + 1]))
            i += 2
        elif a == "--time" and i + 1 < len(args):
            target_ms = max(10, int(args[i + 1]))
            i += 2
        elif a == "--iters" and i + 1 < len(args):
            fixed_iters = max(1, int(args[i + 1]))
            i += 2
        elif a == "--json" and i + 1 < len(args):
            json_out = args[i + 1]
            i += 2
        elif a == "--debug":
            debug_mode = True
            i += 1
        elif a == "--no-cache":
            use_cache = False
            i += 1
        elif not a.startswith("-") and target is None:
            target = a
            i += 1
        else:
            print(f"Unknown bench option: {a}", file=sys.stderr)
            sys.exit(1)

    files = _discover_bench_files(target)
    if not files:
        print("Error: no benchmark .cadl files found (pass a file, or create bench_*.cadl / benches/*.cadl).", file=sys.stderr)
        sys.exit(1)

    all_json_records = []
    total_benches = 0

    for fp in files:
        source_map: Dict[str, List[str]] = {}
        t0 = time.perf_counter()
        try:
            enums, structs, externs, funcs, traits, impls, source_map = load_program(fp)
            TypeChecker(enums, structs, externs, funcs, traits, impls).check_program()
            bench_fns = [
                fn for fn in funcs
                if fn.name.startswith("bench_") and len(fn.params) == 0 and not fn.type_params
                and (flt is None or flt in fn.name)
            ]
            if not bench_fns:
                continue

            codegen = CCodegen(enums, structs, externs, funcs, traits, impls, debug=debug_mode)
            c_code = codegen.generate()
            uses_openmp = codegen.uses_openmp
        except CadlError as err:
            print(format_error(err, source_map), file=sys.stderr)
            sys.exit(1)
        fe_ms = (time.perf_counter() - t0) * 1000.0

        # Rename original main() if present so our benchmark harness owns main()
        c_code = re.sub(r"\bint\s+main\s*\(", "static int _cadl_user_orig_main(", c_code, count=1)

        # Build wrapper thunks (handling both void and non-void bench_* returns safely)
        thunk_lines = []
        entry_lines = []
        for bfn in bench_fns:
            if bfn.ret_type == "void":
                thunk_lines.append(
                    f"static void _cadl_bthunk_{bfn.name}(void) {{ {bfn.name}(); __asm__ __volatile__(\"\" ::: \"memory\"); }}"
                )
            elif bfn.ret_type in ("i32", "i64", "bool", "u8", "u32", "u64"):
                thunk_lines.append(
                    f"static void _cadl_bthunk_{bfn.name}(void) {{ _cadl_bench_sink ^= (int64_t){bfn.name}(); }}"
                )
            elif bfn.ret_type in ("f32", "f64"):
                thunk_lines.append(
                    f"static void _cadl_bthunk_{bfn.name}(void) {{ double _r = (double){bfn.name}(); _cadl_bench_sink ^= (int64_t)(_r * 1000.0); }}"
                )
            else:
                thunk_lines.append(
                    f"static void _cadl_bthunk_{bfn.name}(void) {{ (void){bfn.name}(); __asm__ __volatile__(\"\" ::: \"memory\"); }}"
                )
            entry_lines.append(f'    {{"{bfn.name}", _cadl_bthunk_{bfn.name}}},')

        harness_main = (
            _CADL_BENCH_HARNESS_C
            + "\n".join(thunk_lines)
            + "\n\nint main(void) {\n"
            + f"    const int SAMPLES = {samples};\n"
            + f"    const double TARGET_NS = {(target_ms * 1e6):.1f};\n"
            + f"    const int64_t FIXED_ITERS = {fixed_iters};\n"
            + "    _CadlBenchEntry entries[] = {\n"
            + "\n".join(entry_lines)
            + "\n    };\n"
            + "    int n_entries = (int)(sizeof(entries) / sizeof(entries[0]));\n"
            + "    printf(\"%-28s %10s %10s %10s %10s %14s %10s\\n\", \"Benchmark\", \"Median\", \"Min\", \"Mean\", \"StdDev\", \"Throughput\", \"Iters\");\n"
            + "    printf(\"--------------------------------------------------------------------------------------------------\\n\");\n"
            + "    for (int i = 0; i < n_entries; i++) {\n"
            + "        _cadl_bench_fn fn = entries[i].fn;\n"
            + "        /* Warmup (~10 ms or at least 2 calls) */\n"
            + "        double w0 = _cadl_bench_now_ns();\n"
            + "        int64_t w_cnt = 0;\n"
            + "        do { fn(); w_cnt++; } while ((_cadl_bench_now_ns() - w0) < 1e7 && w_cnt < 100000);\n"
            + "        double w_el = _cadl_bench_now_ns() - w0;\n"
            + "        double est_ns = (w_el > 1.0) ? (w_el / (double)w_cnt) : 1.0;\n"
            + "        int64_t iters = FIXED_ITERS;\n"
            + "        if (iters <= 0) {\n"
            + "            iters = (int64_t)(TARGET_NS / est_ns);\n"
            + "            if (iters < 1) iters = 1;\n"
            + "            if (iters > 50000000) iters = 50000000;\n"
            + "        }\n"
            + "        double vals[64];\n"
            + "        int sc = (SAMPLES > 64) ? 64 : SAMPLES;\n"
            + "        for (int s = 0; s < sc; s++) {\n"
            + "            double t0 = _cadl_bench_now_ns();\n"
            + "            for (int64_t k = 0; k < iters; k++) fn();\n"
            + "            double dt = _cadl_bench_now_ns() - t0;\n"
            + "            vals[s] = dt / (double)iters;\n"
            + "        }\n"
            + "        double sum = 0.0;\n"
            + "        for (int s = 0; s < sc; s++) sum += vals[s];\n"
            + "        double mean = sum / (double)sc;\n"
            + "        double var = 0.0;\n"
            + "        for (int s = 0; s < sc; s++) { double d = vals[s] - mean; var += d * d; }\n"
            + "        double stddev = sqrt(var / (double)sc);\n"
            + "        qsort(vals, (size_t)sc, sizeof(double), _cadl_cmp_dbl);\n"
            + "        double median = vals[sc / 2];\n"
            + "        double vmin = vals[0];\n"
            + "        double ops = (median > 1e-9) ? (1e9 / median) : 0.0;\n"
            + "        char b_med[32], b_min[32], b_mean[32], b_sd[32], b_ops[32];\n"
            + "        _cadl_fmt_ns(median, b_med, sizeof(b_med));\n"
            + "        _cadl_fmt_ns(vmin, b_min, sizeof(b_min));\n"
            + "        _cadl_fmt_ns(mean, b_mean, sizeof(b_mean));\n"
            + "        _cadl_fmt_ns(stddev, b_sd, sizeof(b_sd));\n"
            + "        _cadl_fmt_ops(ops, b_ops, sizeof(b_ops));\n"
            + "        printf(\"%-28s %10s %10s %10s %10s %14s %10lld\\n\", entries[i].name, b_med, b_min, b_mean, b_sd, b_ops, (long long)iters);\n"
            + "        fprintf(stderr, \"__CADL_BENCH_JSON__ %s %.4f %.4f %.4f %.4f %.2f %lld\\n\", entries[i].name, median, vmin, mean, stddev, ops, (long long)iters);\n"
            + "    }\n"
            + "    return 0;\n"
            + "}\n"
        )

        full_c = c_code + "\n" + harness_main
        stem = f"bench_{os.path.splitext(os.path.basename(fp))[0]}"

        if use_cache:
            bin_path, cc_ms, hit, shash = compile_native_cached(
                full_c, stem, use_openmp=uses_openmp, debug=debug_mode,
                use_cache=True, entry_path=fp, extra_tag=f"bench_s{samples}_t{target_ms}_i{fixed_iters}",
            )
            cache_note = f"cache hit ({shash}) 0.0 ms" if hit else f"native build in {cc_ms:.1f} ms (cached {shash})"
            print(f"[cadlc bench] {fp} ({len(bench_fns)} benchmark(s)) | check {fe_ms:.2f} ms | {cache_note}", flush=True)
            proc = subprocess.run([bin_path], capture_output=True, text=True)
        else:
            with tempfile.TemporaryDirectory(prefix="cadl_bench_") as tmp:
                bin_path = os.path.join(tmp, "bench_bin.exe" if os.name == "nt" else "bench_bin")
                cc_ms = compile_native(full_c, bin_path, use_openmp=uses_openmp, debug=debug_mode)
                print(f"[cadlc bench] {fp} ({len(bench_fns)} benchmark(s)) | check {fe_ms:.2f} ms | native build in {cc_ms:.1f} ms", flush=True)
                proc = subprocess.run([bin_path], capture_output=True, text=True)

        if proc.stdout:
            print(proc.stdout, end="")
        if proc.returncode != 0:
            if proc.stderr:
                print(proc.stderr, file=sys.stderr)
            sys.exit(proc.returncode)

        for line in (proc.stderr or "").splitlines():
            if line.startswith("__CADL_BENCH_JSON__ "):
                parts = line.split()
                if len(parts) == 8:
                    all_json_records.append({
                        "file": fp,
                        "name": parts[1],
                        "median_ns": float(parts[2]),
                        "min_ns": float(parts[3]),
                        "mean_ns": float(parts[4]),
                        "stddev_ns": float(parts[5]),
                        "ops_per_sec": float(parts[6]),
                        "iters": int(parts[7]),
                    })
                    total_benches += 1

    if total_benches == 0:
        print("[cadlc bench] No matching `fn bench_*()` functions found.")
        return

    if json_out:
        payload = {
            "cadl_version": _CADL_CACHE_VERSION,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "samples": samples,
            "target_ms": target_ms,
            "benchmarks": all_json_records,
        }
        with open(json_out, "w", encoding="utf-8") as jf:
            json.dump(payload, jf, indent=2)
        print(f"[cadlc bench] Wrote JSON report to {json_out}")


# WebAssembly 1.0 Backend

class _WasmFallbackNeeded(Exception):
    """Raised when a CADL program uses full-runtime C features outside the pure-WASM subset."""
    pass


def _uleb128(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val != 0:
            b |= 0x80
        out.append(b)
        if val == 0:
            break
    return bytes(out)


def _sleb128(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if (val == 0 and (b & 0x40) == 0) or (val == -1 and (b & 0x40) != 0):
            out.append(b)
            break
        out.append(b | 0x80)
    return bytes(out)


def _wasm_vec(items: List[bytes]) -> bytes:
    return _uleb128(len(items)) + b"".join(items)


def _wasm_section(sec_id: int, payload: bytes) -> bytes:
    return bytes([sec_id]) + _uleb128(len(payload)) + payload


def _wasm_str(s: str) -> bytes:
    raw = s.encode("utf-8")
    return _uleb128(len(raw)) + raw


class WasmEmitter:
    """WebAssembly 1.0 binary emitter for CADL functions."""

    TYPE_MAP = {
        "i32": 0x7F,
        "bool": 0x7F,
        "i64": 0x7E,
        "f32": 0x7D,
        "f64": 0x7C,
    }

    def __init__(self, funcs: List[FnDecl]):
        self.funcs = [f for f in funcs if not f.type_params]
        self.func_sigs: Dict[str, Tuple[List[str], str]] = {}
        self.func_idx: Dict[str, int] = {}
        self.type_list: List[Tuple[Tuple[int, ...], Tuple[int, ...]]] = []
        self.type_map: Dict[Tuple[Tuple[int, ...], Tuple[int, ...]], int] = {}
        self.data_segments: List[Tuple[int, bytes]] = []
        self.str_pool: Dict[str, Tuple[int, int]] = {}
        self.next_data_addr = 1024

        # Built-in JS host imports (indices 0..5)
        self.imports = [
            ("env", "print_i32", (0x7F,), ()),
            ("env", "print_i64", (0x7E,), ()),
            ("env", "print_f32", (0x7D,), ()),
            ("env", "print_f64", (0x7C,), ()),
            ("env", "print_str", (0x7F, 0x7F), ()),
            ("env", "print_nl", (), ()),
        ]
        self.import_idx = {name: idx for idx, (_, name, _, _) in enumerate(self.imports)}

    def _intern_type(self, params: Tuple[int, ...], results: Tuple[int, ...]) -> int:
        key = (params, results)
        if key not in self.type_map:
            self.type_map[key] = len(self.type_list)
            self.type_list.append(key)
        return self.type_map[key]

    def _intern_str(self, text: str) -> Tuple[int, int]:
        if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
            text = text[1:-1].replace('\\"', '"').replace('\\n', '\n').replace('\\t', '\t').replace('\\\\', '\\')
        if text in self.str_pool:
            return self.str_pool[text]
        raw = text.encode("utf-8")
        addr = self.next_data_addr
        self.next_data_addr += len(raw) + 1
        self.data_segments.append((addr, raw))
        self.str_pool[text] = (addr, len(raw))
        return addr, len(raw)

    def _wtype(self, cadl_ty: str) -> int:
        if cadl_ty not in self.TYPE_MAP:
            raise _WasmFallbackNeeded(f"Type '{cadl_ty}' requires full C/Emscripten WASM runtime")
        return self.TYPE_MAP[cadl_ty]

    def emit(self) -> Tuple[bytes, List[Dict[str, object]]]:
        import struct as _struct

        # 1. Register import types
        import_entries = []
        for mod, name, p_tys, r_tys in self.imports:
            tidx = self._intern_type(p_tys, r_tys)
            import_entries.append(_wasm_str(mod) + _wasm_str(name) + b"\x00" + _uleb128(tidx))

        # 2. Register CADL function signatures
        base_idx = len(self.imports)
        fn_type_indices = []
        exported_meta = []
        for idx, fn in enumerate(self.funcs):
            p_cadl = [p.type_name for p in fn.params]
            p_wasm = tuple(self._wtype(t) for t in p_cadl)
            r_wasm = () if fn.ret_type == "void" else (self._wtype(fn.ret_type),)
            tidx = self._intern_type(p_wasm, r_wasm)
            fn_type_indices.append(_uleb128(tidx))
            self.func_sigs[fn.name] = (p_cadl, fn.ret_type)
            self.func_idx[fn.name] = base_idx + idx
            exported_meta.append({
                "name": fn.name,
                "params": [{"name": p.name, "type": p.type_name} for p in fn.params],
                "ret": fn.ret_type,
            })

        # 3. Compile each CADL function body
        code_bodies = []
        for fn in self.funcs:
            code_bodies.append(self._emit_func(fn, _struct))

        # 4. Assemble sections
        type_entries = []
        for p_tys, r_tys in self.type_list:
            type_entries.append(
                b"\x60" + _uleb128(len(p_tys)) + bytes(p_tys)
                + _uleb128(len(r_tys)) + bytes(r_tys)
            )
        sec_type = _wasm_section(1, _wasm_vec(type_entries))
        sec_import = _wasm_section(2, _wasm_vec(import_entries))
        sec_func = _wasm_section(3, _wasm_vec(fn_type_indices))
        # Memory: 1 page (64 KB) initial
        sec_mem = _wasm_section(5, _wasm_vec([b"\x00" + _uleb128(1)]))

        export_entries = [_wasm_str("memory") + b"\x02" + _uleb128(0)]
        for fn in self.funcs:
            export_entries.append(_wasm_str(fn.name) + b"\x00" + _uleb128(self.func_idx[fn.name]))
        sec_export = _wasm_section(7, _wasm_vec(export_entries))
        sec_code = _wasm_section(10, _wasm_vec(code_bodies))

        sections = [sec_type, sec_import, sec_func, sec_mem, sec_export, sec_code]
        if self.data_segments:
            data_entries = []
            for addr, raw in self.data_segments:
                # Active data segment for memory 0: 0x00, i32.const addr, end, len, bytes
                expr = b"\x41" + _sleb128(addr) + b"\x0b"
                data_entries.append(b"\x00" + expr + _uleb128(len(raw)) + raw)
            sections.append(_wasm_section(11, _wasm_vec(data_entries)))

        wasm_bytes = b"\x00asm\x01\x00\x00\x00" + b"".join(sections)
        return wasm_bytes, exported_meta

    def _emit_func(self, fn: FnDecl, _struct) -> bytes:
        locals_map: Dict[str, Tuple[int, str]] = {}
        extra_locals: List[int] = []
        for idx, p in enumerate(fn.params):
            locals_map[p.name] = (idx, p.type_name)

        def alloc_local(name: str, ty: str) -> int:
            idx = len(fn.params) + len(extra_locals)
            extra_locals.append(self._wtype(ty))
            locals_map[name] = (idx, ty)
            return idx

        def alloc_temp(ty: str) -> int:
            idx = len(fn.params) + len(extra_locals)
            extra_locals.append(self._wtype(ty))
            return idx

        code = bytearray()
        ctrl_stack: List[str] = []  # tracks 'if' vs 'loop' nesting for break/continue depths

        def infer_expr_type(expr) -> str:
            if isinstance(expr, IntLit):
                return "i32"
            if isinstance(expr, FloatLit):
                return "f32"
            if isinstance(expr, BoolLit):
                return "bool"
            if isinstance(expr, StrLit):
                return "str"
            if isinstance(expr, Ident):
                if expr.name in locals_map:
                    return locals_map[expr.name][1]
                raise _WasmFallbackNeeded(f"Unknown identifier '{expr.name}' in WASM emitter")
            if isinstance(expr, UnaryOp):
                if expr.op == "!":
                    return "bool"
                return infer_expr_type(expr.expr)
            if isinstance(expr, BinOp):
                if expr.op in ("==", "!=", "<", "<=", ">", ">=", "&&", "||"):
                    return "bool"
                lt = infer_expr_type(expr.left)
                rt = infer_expr_type(expr.right)
                for pref in ("f64", "f32", "i64", "i32"):
                    if lt == pref or rt == pref:
                        return pref
                return lt
            if isinstance(expr, CallExpr):
                cast_map = {"i32": "i32", "i64": "i64", "f32": "f32", "f64": "f64", "bool": "bool",
                            "to_i32": "i32", "to_i64": "i64", "to_f32": "f32", "to_f64": "f64"}
                if expr.callee in cast_map:
                    return cast_map[expr.callee]
                if expr.callee in ("sqrt", "abs", "abs_f32", "floor", "ceil"):
                    return "f32" if expr.callee == "abs_f32" else (infer_expr_type(expr.args[0]) if expr.args else "f32")
                if expr.callee in ("min", "max", "min_f32", "max_f32"):
                    return "f32" if expr.callee.endswith("_f32") else (infer_expr_type(expr.args[0]) if expr.args else "f32")
                if expr.callee in self.func_sigs:
                    return self.func_sigs[expr.callee][1]
                if expr.callee in ("print", "println"):
                    return "void"
                raise _WasmFallbackNeeded(f"Function '{expr.callee}' is not in the pure-WASM subset")
            raise _WasmFallbackNeeded(f"Expression '{type(expr).__name__}' requires Emscripten WASM runtime")

        def emit_convert(from_ty: str, to_ty: str):
            if from_ty == to_ty or (from_ty in ("i32", "bool") and to_ty in ("i32", "bool")):
                return
            conv = {
                ("i32", "i64"): b"\xac",  # i64.extend_i32_s
                ("i64", "i32"): b"\xa7",  # i32.wrap_i64
                ("i32", "f32"): b"\xb2",  # f32.convert_i32_s
                ("i32", "f64"): b"\xb7",  # f64.convert_i32_s
                ("i64", "f32"): b"\xb4",  # f32.convert_i64_s
                ("i64", "f64"): b"\xb9",  # f64.convert_i64_s
                ("f32", "i32"): b"\xa8",  # i32.trunc_f32_s
                ("f32", "i64"): b"\xae",  # i64.trunc_f32_s
                ("f64", "i32"): b"\xaa",  # i32.trunc_f64_s
                ("f64", "i64"): b"\xb0",  # i64.trunc_f64_s
                ("f32", "f64"): b"\xbb",  # f64.promote_f32
                ("f64", "f32"): b"\xb6",  # f32.demote_f64
            }
            op = conv.get((from_ty, to_ty))
            if op is None:
                raise _WasmFallbackNeeded(f"Unsupported WASM cast {from_ty} -> {to_ty}")
            code.extend(op)

        def emit_expr(expr, target_ty: Optional[str] = None) -> str:
            if isinstance(expr, IntLit):
                v = int(expr.value, 0)
                if target_ty == "i64":
                    code.append(0x42)
                    code.extend(_sleb128(v))
                    return "i64"
                if target_ty == "f32":
                    code.append(0x43)
                    code.extend(_struct.pack("<f", float(v)))
                    return "f32"
                if target_ty == "f64":
                    code.append(0x44)
                    code.extend(_struct.pack("<d", float(v)))
                    return "f64"
                code.append(0x41)
                code.extend(_sleb128(v))
                return "i32"

            if isinstance(expr, FloatLit):
                fv = float(expr.value)
                if target_ty == "f64":
                    code.append(0x44)
                    code.extend(_struct.pack("<d", fv))
                    return "f64"
                code.append(0x43)
                code.extend(_struct.pack("<f", fv))
                return "f32"

            if isinstance(expr, BoolLit):
                code.append(0x41)
                code.extend(_sleb128(1 if expr.value == "true" else 0))
                return "bool"

            if isinstance(expr, Ident):
                if expr.name not in locals_map:
                    raise _WasmFallbackNeeded(f"Unknown identifier '{expr.name}'")
                lidx, lty = locals_map[expr.name]
                code.append(0x20)
                code.extend(_uleb128(lidx))
                if target_ty and target_ty != lty:
                    emit_convert(lty, target_ty)
                    return target_ty
                return lty

            if isinstance(expr, UnaryOp):
                if expr.op == "!":
                    emit_expr(expr.expr, "i32")
                    code.append(0x45)  # i32.eqz
                    return "bool"
                if expr.op == "-":
                    et = target_ty or infer_expr_type(expr.expr)
                    if et == "f32":
                        emit_expr(expr.expr, "f32")
                        code.append(0x8C)  # f32.neg
                        return "f32"
                    if et == "f64":
                        emit_expr(expr.expr, "f64")
                        code.append(0x9A)  # f64.neg
                        return "f64"
                    if et == "i64":
                        code.append(0x42); code.extend(_sleb128(0))
                        emit_expr(expr.expr, "i64")
                        code.append(0x7D)  # i64.sub
                        return "i64"
                    code.append(0x41); code.extend(_sleb128(0))
                    emit_expr(expr.expr, "i32")
                    code.append(0x6B)  # i32.sub
                    return "i32"
                if expr.op == "~":
                    et = target_ty or infer_expr_type(expr.expr)
                    if et == "i64":
                        emit_expr(expr.expr, "i64")
                        code.append(0x42); code.extend(_sleb128(-1))
                        code.append(0x85)  # i64.xor
                        return "i64"
                    emit_expr(expr.expr, "i32")
                    code.append(0x41); code.extend(_sleb128(-1))
                    code.append(0x73)  # i32.xor
                    return "i32"
                raise _WasmFallbackNeeded(f"Unsupported unary op '{expr.op}'")

            if isinstance(expr, BinOp):
                if expr.op in ("&&", "||"):
                    emit_expr(expr.left, "i32")
                    emit_expr(expr.right, "i32")
                    code.append(0x71 if expr.op == "&&" else 0x72)
                    return "bool"

                lt = infer_expr_type(expr.left)
                rt = infer_expr_type(expr.right)
                common = lt
                for pref in ("f64", "f32", "i64", "i32"):
                    if lt == pref or rt == pref:
                        common = pref
                        break
                if target_ty in ("f64", "f32", "i64") and expr.op not in ("==", "!=", "<", "<=", ">", ">="):
                    if common == "i32":
                        common = target_ty

                emit_expr(expr.left, common)
                emit_expr(expr.right, common)

                if expr.op in ("==", "!=", "<", "<=", ">", ">="):
                    cmp_ops = {
                        "i32": {"==": 0x46, "!=": 0x47, "<": 0x48, ">": 0x4A, "<=": 0x4C, ">=": 0x4E},
                        "bool": {"==": 0x46, "!=": 0x47, "<": 0x48, ">": 0x4A, "<=": 0x4C, ">=": 0x4E},
                        "i64": {"==": 0x51, "!=": 0x52, "<": 0x53, ">": 0x55, "<=": 0x57, ">=": 0x59},
                        "f32": {"==": 0x5B, "!=": 0x5C, "<": 0x5D, ">": 0x5E, "<=": 0x5F, ">=": 0x60},
                        "f64": {"==": 0x61, "!=": 0x62, "<": 0x63, ">": 0x64, "<=": 0x65, ">=": 0x66},
                    }
                    code.append(cmp_ops[common][expr.op])
                    return "bool"

                arith_ops = {
                    "i32": {"+": 0x6A, "-": 0x6B, "*": 0x6C, "/": 0x6D, "%": 0x6F, "&": 0x71, "|": 0x72, "^": 0x73, "<<": 0x74, ">>": 0x75},
                    "i64": {"+": 0x7C, "-": 0x7D, "*": 0x7E, "/": 0x7F, "%": 0x81, "&": 0x83, "|": 0x84, "^": 0x85, "<<": 0x86, ">>": 0x87},
                    "f32": {"+": 0x92, "-": 0x93, "*": 0x94, "/": 0x95},
                    "f64": {"+": 0xA0, "-": 0xA1, "*": 0xA2, "/": 0xA3},
                }
                if expr.op not in arith_ops.get(common, {}):
                    raise _WasmFallbackNeeded(f"Unsupported WASM op '{expr.op}' on '{common}'")
                code.append(arith_ops[common][expr.op])
                if target_ty and target_ty != common:
                    emit_convert(common, target_ty)
                    return target_ty
                return common

            if isinstance(expr, CallExpr):
                cast_map = {"i32": "i32", "i64": "i64", "f32": "f32", "f64": "f64", "bool": "bool",
                            "to_i32": "i32", "to_i64": "i64", "to_f32": "f32", "to_f64": "f64"}
                if expr.callee in cast_map and len(expr.args) == 1:
                    dst = cast_map[expr.callee]
                    src_ty = emit_expr(expr.args[0])
                    emit_convert(src_ty, dst)
                    if target_ty and target_ty != dst:
                        emit_convert(dst, target_ty)
                        return target_ty
                    return dst

                if expr.callee in ("sqrt", "abs", "abs_f32", "floor", "ceil") and len(expr.args) == 1:
                    op_name = "abs" if expr.callee == "abs_f32" else expr.callee
                    at = target_ty if target_ty in ("f32", "f64") else infer_expr_type(expr.args[0])
                    if at not in ("f32", "f64"):
                        at = "f32"
                    emit_expr(expr.args[0], at)
                    mops = {
                        "f32": {"abs": 0x8B, "ceil": 0x8D, "floor": 0x8E, "sqrt": 0x91},
                        "f64": {"abs": 0x99, "ceil": 0x9B, "floor": 0x9C, "sqrt": 0x9F},
                    }
                    code.append(mops[at][op_name])
                    return at

                if expr.callee in ("min", "max", "min_f32", "max_f32") and len(expr.args) == 2:
                    op_name = expr.callee.replace("_f32", "")
                    at = target_ty if target_ty in ("f32", "f64") else infer_expr_type(expr.args[0])
                    if at not in ("f32", "f64"):
                        at = "f32"
                    emit_expr(expr.args[0], at)
                    emit_expr(expr.args[1], at)
                    mops = {
                        "f32": {"min": 0x96, "max": 0x97},
                        "f64": {"min": 0xA4, "max": 0xA5},
                    }
                    code.append(mops[at][op_name])
                    return at

                if expr.callee in ("print", "println"):
                    for arg in expr.args:
                        if isinstance(arg, StrLit):
                            addr, slen = self._intern_str(arg.value)
                            code.append(0x41); code.extend(_sleb128(addr))
                            code.append(0x41); code.extend(_sleb128(slen))
                            code.append(0x10); code.extend(_uleb128(self.import_idx["print_str"]))
                        else:
                            at = emit_expr(arg)
                            imp = {
                                "i32": "print_i32",
                                "bool": "print_i32",
                                "i64": "print_i64",
                                "f32": "print_f32",
                                "f64": "print_f64",
                            }.get(at)
                            if not imp:
                                raise _WasmFallbackNeeded(f"print() arg type '{at}' not supported in pure-WASM")
                            code.append(0x10); code.extend(_uleb128(self.import_idx[imp]))
                    code.append(0x10); code.extend(_uleb128(self.import_idx["print_nl"]))
                    return "void"

                if expr.callee in self.func_idx:
                    p_tys, ret_ty = self.func_sigs[expr.callee]
                    for arg, pty in zip(expr.args, p_tys):
                        emit_expr(arg, pty)
                    code.append(0x10)
                    code.extend(_uleb128(self.func_idx[expr.callee]))
                    if target_ty and ret_ty != "void" and target_ty != ret_ty:
                        emit_convert(ret_ty, target_ty)
                        return target_ty
                    return ret_ty

                raise _WasmFallbackNeeded(f"Function '{expr.callee}' requires Emscripten WASM runtime")

            raise _WasmFallbackNeeded(f"Expression '{type(expr).__name__}' requires Emscripten WASM runtime")

        def emit_stmts(stmts: list):
            for st in stmts:
                if isinstance(st, LetStmt):
                    lty = st.type_name or infer_expr_type(st.expr)
                    lidx = alloc_local(st.name, lty)
                    emit_expr(st.expr, lty)
                    code.append(0x21)  # local.set
                    code.extend(_uleb128(lidx))

                elif isinstance(st, AssignStmt):
                    if not isinstance(st.target, Ident) or st.target.name not in locals_map:
                        raise _WasmFallbackNeeded("Complex assignment targets require Emscripten WASM runtime")
                    lidx, lty = locals_map[st.target.name]
                    if st.op == "=":
                        emit_expr(st.expr, lty)
                    else:
                        base_op = st.op[:-1]
                        code.append(0x20); code.extend(_uleb128(lidx))
                        emit_expr(st.expr, lty)
                        op_map = {
                            "i32": {"+": 0x6A, "-": 0x6B, "*": 0x6C, "/": 0x6D, "%": 0x6F, "&": 0x71, "|": 0x72, "^": 0x73, "<<": 0x74, ">>": 0x75},
                            "i64": {"+": 0x7C, "-": 0x7D, "*": 0x7E, "/": 0x7F, "%": 0x81, "&": 0x83, "|": 0x84, "^": 0x85, "<<": 0x86, ">>": 0x87},
                            "f32": {"+": 0x92, "-": 0x93, "*": 0x94, "/": 0x95},
                            "f64": {"+": 0xA0, "-": 0xA1, "*": 0xA2, "/": 0xA3},
                        }
                        if base_op not in op_map.get(lty, {}):
                            raise _WasmFallbackNeeded(f"Compound op '{st.op}' on '{lty}' not supported")
                        code.append(op_map[lty][base_op])
                    code.append(0x21)
                    code.extend(_uleb128(lidx))

                elif isinstance(st, BreakStmt):
                    depth = 0
                    for k in reversed(ctrl_stack):
                        if k == "loop":
                            depth += 1  # target outer block enclosing the loop
                            break
                        depth += 1
                    code.append(0x0C); code.extend(_uleb128(depth))

                elif isinstance(st, ContinueStmt):
                    depth = 0
                    for k in reversed(ctrl_stack):
                        if k == "loop":
                            break
                        depth += 1
                    code.append(0x0C); code.extend(_uleb128(depth))

                elif isinstance(st, IfStmt):
                    emit_expr(st.cond, "i32")
                    code.extend(b"\x04\x40")  # if (void)
                    ctrl_stack.append("if")
                    emit_stmts(st.then_body)
                    if st.else_body:
                        code.append(0x05)  # else
                        emit_stmts(st.else_body)
                    ctrl_stack.pop()
                    code.append(0x0B)  # end

                elif isinstance(st, WhileStmt):
                    # block { loop { if (!cond) br 1; body; br 0; } }
                    code.extend(b"\x02\x40")  # block
                    code.extend(b"\x03\x40")  # loop
                    emit_expr(st.cond, "i32")
                    code.append(0x45)         # i32.eqz
                    code.extend(b"\x0d\x01")  # br_if 1 (exit block)
                    ctrl_stack.append("loop")
                    emit_stmts(st.body)
                    ctrl_stack.pop()
                    code.extend(b"\x0c\x00")  # br 0 (continue loop)
                    code.append(0x0B)         # end loop
                    code.append(0x0B)         # end block

                elif isinstance(st, ForRangeStmt):
                    lvar = alloc_local(st.var, "i32")
                    lend = alloc_temp("i32")
                    emit_expr(st.start, "i32")
                    code.append(0x21); code.extend(_uleb128(lvar))
                    emit_expr(st.end, "i32")
                    code.append(0x21); code.extend(_uleb128(lend))
                    code.extend(b"\x02\x40")  # block
                    code.extend(b"\x03\x40")  # loop
                    code.append(0x20); code.extend(_uleb128(lvar))
                    code.append(0x20); code.extend(_uleb128(lend))
                    code.append(0x4E)         # i32.ge_s
                    code.extend(b"\x0d\x01")  # br_if 1
                    emit_stmts(st.body)
                    # var += 1
                    code.append(0x20); code.extend(_uleb128(lvar))
                    code.append(0x41); code.extend(_sleb128(1))
                    code.append(0x6A)         # i32.add
                    code.append(0x21); code.extend(_uleb128(lvar))
                    code.extend(b"\x0c\x00")  # br 0
                    code.append(0x0B)         # end loop
                    code.append(0x0B)         # end block

                elif isinstance(st, ReturnStmt):
                    if st.expr is not None:
                        emit_expr(st.expr, fn.ret_type)
                    code.append(0x0F)  # return

                elif isinstance(st, ExprStmt):
                    rt = emit_expr(st.expr)
                    if rt != "void":
                        code.append(0x1A)  # drop

                else:
                    raise _WasmFallbackNeeded(f"Statement '{type(st).__name__}' requires Emscripten WASM runtime")

        emit_stmts(fn.body)
        # Ensure implicit default return value for non-void functions if control reaches end
        if fn.ret_type != "void":
            if fn.ret_type == "i64":
                code.append(0x42); code.extend(_sleb128(0))
            elif fn.ret_type == "f32":
                code.append(0x43); code.extend(_struct.pack("<f", 0.0))
            elif fn.ret_type == "f64":
                code.append(0x44); code.extend(_struct.pack("<d", 0.0))
            else:
                code.append(0x41); code.extend(_sleb128(0))
        code.append(0x0B)  # end function

        # Compress local declarations into (count, valtype) groups
        local_groups = []
        for wt in extra_locals:
            if local_groups and local_groups[-1][1] == wt:
                local_groups[-1][0] += 1
            else:
                local_groups.append([1, wt])
        locals_bytes = _uleb128(len(local_groups)) + b"".join(
            _uleb128(cnt) + bytes([wt]) for cnt, wt in local_groups
        )
        body = locals_bytes + bytes(code)
        return _uleb128(len(body)) + body


def _generate_wasm_wrappers(wasm_path: str, exported_meta: List[Dict[str, object]]) -> Tuple[str, str]:
    base = os.path.splitext(wasm_path)[0]
    wasm_name = os.path.basename(wasm_path)
    mjs_path = base + ".wasm.mjs"
    html_path = base + ".wasm.html"

    mjs_code = f'''// Generated by cadlc --target wasm
// Run with Node.js: node {os.path.basename(mjs_path)}
import {{ readFile }} from "node:fs/promises";
import {{ fileURLToPath }} from "node:url";
import {{ dirname, join }} from "node:path";

export async function loadCadlWasm(wasmUrlOrPath = "{wasm_name}") {{
  let mem = null;
  let lineBuf = [];
  const flushLine = () => {{
    console.log(lineBuf.join(" "));
    lineBuf = [];
  }};
  const imports = {{
    env: {{
      print_i32: (v) => lineBuf.push(String(v)),
      print_i64: (v) => lineBuf.push(String(v)),
      print_f32: (v) => lineBuf.push(Number(v).toPrecision(6).replace(/\\.?0+$/, "")),
      print_f64: (v) => lineBuf.push(String(v)),
      print_str: (ptr, len) => {{
        const bytes = new Uint8Array(mem.buffer, ptr, len);
        lineBuf.push(new TextDecoder("utf-8").decode(bytes));
      }},
      print_nl: flushLine,
    }},
  }};

  let bytes;
  if (typeof window === "undefined") {{
    const here = dirname(fileURLToPath(import.meta.url));
    bytes = await readFile(join(here, wasmUrlOrPath));
  }} else {{
    const resp = await fetch(wasmUrlOrPath);
    bytes = await resp.arrayBuffer();
  }}
  const {{ instance }} = await WebAssembly.instantiate(bytes, imports);
  mem = instance.exports.memory;
  return instance.exports;
}}

if (typeof process !== "undefined" && process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {{
  const exports = await loadCadlWasm();
  if (typeof exports.main === "function") {{
    exports.main();
  }}
}}
'''
    with open(mjs_path, "w", encoding="utf-8") as f:
        f.write(mjs_code)

    meta_json = json.dumps(exported_meta)
    html_code = f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>{wasm_name} - CADL WebAssembly</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 2rem; }}
  h1 {{ color: #38bdf8; margin-bottom: .25rem; }}
  .sub {{ color: #94a3b8; margin-bottom: 1.5rem; font-size: .9rem; }}
  pre {{ background: #1e293b; padding: 1rem; border-radius: 8px; border: 1px solid #334155; min-height: 80px; }}
  .fn-card {{ background: #1e293b; padding: 1rem; border-radius: 8px; margin-bottom: .75rem; border: 1px solid #334155; }}
  input {{ background: #0f172a; color: #f8fafc; border: 1px solid #475569; border-radius: 4px; padding: .3rem .5rem; width: 90px; margin-right: .5rem; }}
  button {{ background: #0284c7; color: #fff; border: none; border-radius: 4px; padding: .35rem .8rem; cursor: pointer; font-weight: 600; }}
  button:hover {{ background: #0369a1; }}
  .res {{ margin-left: .75rem; color: #4ade80; font-family: monospace; }}
</style>
</head>
<body>
  <h1>{wasm_name}</h1>
  <div class="sub">Module: <code>{wasm_name}</code> (serve via <code>python -m http.server</code> to run in browser)</div>
  <h3>stdout (main)</h3>
  <pre id="out">Loading {wasm_name}...</pre>
  <h3>Exported CADL Functions</h3>
  <div id="fns"></div>
<script type="module">
const META = {meta_json};
const outEl = document.getElementById("out");
let mem = null, lineBuf = [], lines = [];
const imports = {{
  env: {{
    print_i32: v => lineBuf.push(String(v)),
    print_i64: v => lineBuf.push(String(v)),
    print_f32: v => lineBuf.push(Number(v).toPrecision(6)),
    print_f64: v => lineBuf.push(String(v)),
    print_str: (ptr, len) => lineBuf.push(new TextDecoder("utf-8").decode(new Uint8Array(mem.buffer, ptr, len))),
    print_nl: () => {{ lines.push(lineBuf.join(" ")); lineBuf = []; outEl.textContent = lines.join("\\n"); }},
  }},
}};
const resp = await fetch("{wasm_name}");
const {{ instance }} = await WebAssembly.instantiate(await resp.arrayBuffer(), imports);
mem = instance.exports.memory;
outEl.textContent = "";
if (typeof instance.exports.main === "function") instance.exports.main();
if (!lines.length) outEl.textContent = "(no stdout)";

const fnsEl = document.getElementById("fns");
for (const fn of META) {{
  const card = document.createElement("div");
  card.className = "fn-card";
  const sig = `${{fn.name}}(${{fn.params.map(p => p.name + ": " + p.type).join(", ")}}) -> ${{fn.ret}}`;
  card.innerHTML = `<div style="margin-bottom:.5rem;font-family:monospace;color:#7dd3fc">${{sig}}</div>`;
  const inputs = fn.params.map(p => {{
    const inp = document.createElement("input");
    inp.placeholder = p.name;
    inp.value = p.type.startsWith("f") ? "1.0" : "10";
    card.appendChild(inp);
    return {{ inp, type: p.type }};
  }});
  const btn = document.createElement("button");
  btn.textContent = "Call";
  const resSpan = document.createElement("span");
  resSpan.className = "res";
  btn.onclick = () => {{
    const args = inputs.map(({{ inp, type }}) => type === "i64" ? BigInt(inp.value) : Number(inp.value));
    const t0 = performance.now();
    const r = instance.exports[fn.name](...args);
    const dt = (performance.now() - t0).toFixed(3);
    resSpan.textContent = `=> ${{r === undefined ? "void" : r}} (${{dt}} ms)`;
  }};
  card.appendChild(btn);
  card.appendChild(resSpan);
  fnsEl.appendChild(card);
}}
</script>
</body>
</html>
'''
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_code)
    return mjs_path, html_path


def compile_wasm(
    funcs: List[FnDecl],
    c_code: str,
    out_path: str,
    frontend_ms: float,
    num_files: int,
    run_after: bool = False,
):
    if not out_path.endswith(".wasm"):
        out_path = os.path.splitext(out_path)[0] + ".wasm"
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    t0 = time.perf_counter()
    try:
        wasm_bytes, exported_meta = WasmEmitter(funcs).emit()
        with open(out_path, "wb") as f:
            f.write(wasm_bytes)
        mjs_path, html_path = _generate_wasm_wrappers(out_path, exported_meta)
        wasm_ms = (time.perf_counter() - t0) * 1000.0
        print(f"[cadlc] built {out_path} ({len(wasm_bytes)} bytes, {len(exported_meta)} exports)")
        print(f"             checked {num_files} file(s) in {frontend_ms:.2f} ms | wasm emit in {wasm_ms:.2f} ms")
        print(f"             wrappers: {os.path.basename(mjs_path)} (Node.js/ESM), {os.path.basename(html_path)} (Browser)")
        if run_after:
            node = shutil.which("node")
            if not node:
                print("Note: install Node.js to execute `.wasm` directly from `cadlc run --target wasm`.", file=sys.stderr)
                return
            print("-" * 62, flush=True)
            res = subprocess.run([node, mjs_path])
            if res.returncode != 0:
                sys.exit(res.returncode)
        return
    except _WasmFallbackNeeded as fb:
        emcc = shutil.which("emcc")
        if emcc:
            js_out = os.path.splitext(out_path)[0] + ".js"
            with tempfile.TemporaryDirectory(prefix="cadl_wasm_") as tmp:
                c_path = os.path.join(tmp, "out.c")
                with open(c_path, "w", encoding="utf-8") as f:
                    f.write(c_code)
                res = subprocess.run([emcc, "-O3", c_path, "-o", js_out], capture_output=True, text=True)
                if res.returncode != 0:
                    print("Emscripten compiler error:\n", res.stderr, file=sys.stderr)
                    sys.exit(1)
            wasm_ms = (time.perf_counter() - t0) * 1000.0
            print(f"[cadlc] Built WASM via emcc: {js_out} + {out_path} in {wasm_ms:.1f} ms")
            if run_after and shutil.which("node"):
                print("-" * 62, flush=True)
                subprocess.run([shutil.which("node"), js_out])
            return
        print(
            f"[cadlc] --target wasm fallback notice: {fb}\n"
            f"  The built-in zero-dependency WASM emitter compiles pure compute CADL\n"
            f"  (i32/i64/f32/f64/bool, loops, recursion, math, print).\n"
            f"  For full C runtime features (vec/map/fs/net), install Emscripten (`emcc`) in PATH.",
            file=sys.stderr,
        )
        sys.exit(1)



_STARTER_PLAYER_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAArUlEQVR4nK2TvQ3DIBSEj8hVatbAs6TBQ3gM16mdHcwOGcIeIz3tSwEOL8BTEMpJiD/d8fEH/F3rTlh36je/KJTGkEGcsQZADJlH9TOJFk0FBacRiAZupkVTdSlrYqMkClu4acDcw8gj+bZrak++HiSewWm2sd7OkIzoIgW0SiSYfKBwPvU/ckeo51EpgN0AAKWfDDETMxZzvdf4rdzcYJRfojvaXmCVovszdegN9xl1OsV7hysAAAAASUVORK5CYII="

_STARTER_MAIN_CADL = """// main.cadl - __PROJECT_NAME__ (generated by cadlc new)
// Controls: WASD / Arrows = Move | Mouse = Aim | Left Click = Boost & Ping | SPACE = Start

enum GameState {
    Title,
    Playing,
}

struct Spark {
    x: f32,
    y: f32,
    vx: f32,
    vy: f32,
    life: f32,
    r: i32,
    g: i32,
    b: i32,
}

fn emit_sparks(sparks: mut soa<Spark>, cursor: i32, cx: f32, cy: f32, count: i32, speed: f32, r: i32, g: i32, b: i32) -> i32 {
    let mut idx: i32 = cursor
    let cap: i32 = sparks.len
    for k in 0..count {
        if idx >= cap { idx = 0 }
        let ang: f32 = rand_f32() * 6.28318
        let spd: f32 = speed * (0.3 + rand_f32() * 0.9)
        sparks.x[idx] = cx
        sparks.y[idx] = cy
        sparks.vx[idx] = cos(ang) * spd
        sparks.vy[idx] = sin(ang) * spd
        sparks.life[idx] = 0.25 + rand_f32() * 0.35
        sparks.r[idx] = r
        sparks.g[idx] = g
        sparks.b[idx] = b
        idx += 1
    }
    return idx
}

fn main() {
    let w: i32 = 1280
    let h: i32 = 720
    let wf: f32 = 1280.0
    let hf: f32 = 720.0

    arena game_mem(4000000) {
        let sparks = soa<Spark>(1024)
        for i in 0..sparks.len { sparks.life[i] = 0.0 }

        let player_spr: i32 = sprite_load("sprites/player.png")
        let mut state: GameState = GameState::Title
        let mut px: f32 = wf * 0.5
        let mut py: f32 = hf * 0.5
        let mut pvx: f32 = 0.0
        let mut pvy: f32 = 0.0
        let mut score: i32 = 0
        let mut spark_cur: i32 = 0
        let mut click_cd: f32 = 0.0
        let mut elapsed: f32 = 0.0

        win_open("__PROJECT_NAME__", w, h)
        let mut last_ms: f64 = clock_ms()

        while win_running() {
            let frame_start: f64 = clock_ms()
            let mut dt: f32 = to_f32(frame_start - last_ms) * 0.001
            last_ms = frame_start
            if dt > 0.05 { dt = 0.05 }
            if dt < 0.0001 { dt = 0.0001 }
            elapsed += dt
            if click_cd > 0.0 { click_cd -= dt }

            win_fade()

            match state {
                GameState::Title => {
                    win_sprite_rot(player_spr, to_i32(wf * 0.5), to_i32(hf * 0.5), 4, elapsed * 1.5)
                    win_text("__PROJECT_UPPER__", 420, 140, 5, 0x00E5FF)
                    win_text("PRESS SPACE OR CLICK TO START", 385, 500, 3, 0x00FFAA)
                    if key_space() || mouse_left() {
                        sfx_play(330.0, 880.0, 120, 0, 0.9)
                        click_cd = 0.20
                        state = GameState::Playing
                    }
                }

                GameState::Playing => {
                    let mut ax: f32 = 0.0
                    let mut ay: f32 = 0.0
                    if key_w() || key_up() { ay -= 1.0 }
                    if key_s() || key_down_arrow() { ay += 1.0 }
                    if key_a() || key_left() { ax -= 1.0 }
                    if key_d() || key_right() { ax += 1.0 }
                    let alen: f32 = vec_len(ax, ay)
                    if alen > 0.01 {
                        ax = ax / alen
                        ay = ay / alen
                        pvx += ax * 1500.0 * dt
                        pvy += ay * 1500.0 * dt
                        spark_cur = emit_sparks(sparks, spark_cur, px - ax * 16.0, py - ay * 16.0, 2, 110.0, 0, 190, 255)
                    }
                    let drag: f32 = 1.0 - 5.0 * dt
                    pvx = pvx * drag
                    pvy = pvy * drag
                    px += pvx * dt
                    py += pvy * dt
                    px = clamp(px, 28.0, wf - 28.0)
                    py = clamp(py, 48.0, hf - 28.0)

                    let aim_ang: f32 = angle_to(px, py, mouse_x(), mouse_y())
                    if mouse_left() && click_cd <= 0.0 {
                        score += 10
                        spark_cur = emit_sparks(sparks, spark_cur, px + cos(aim_ang) * 24.0, py + sin(aim_ang) * 24.0, 16, 260.0, 255, 200, 60)
                        sfx_play(780.0, 260.0, 70, 1, 0.8)
                        click_cd = 0.14
                    }

                    win_sprite_rot(player_spr, to_i32(px), to_i32(py), 3, aim_ang)
                    win_text_int("SCORE: ", score, 20, 14, 3, 0xFFFFFF)
                    win_text("WASD: MOVE | CLICK: SPARK", w - 340, 16, 2, 0x88AABB)
                }
            }

            for i in 0..sparks.len {
                if sparks.life[i] > 0.0 {
                    sparks.life[i] -= dt
                    sparks.x[i] += sparks.vx[i] * dt
                    sparks.y[i] += sparks.vy[i] * dt
                    sparks.vx[i] *= 0.95
                    sparks.vy[i] *= 0.95
                    let sx: i32 = to_i32(sparks.x[i])
                    let sy: i32 = to_i32(sparks.y[i])
                    win_plot_add(sx, sy, sparks.r[i], sparks.g[i], sparks.b[i])
                    win_plot_add(sx + 1, sy, sparks.r[i], sparks.g[i], sparks.b[i])
                }
            }

            win_present()
            while clock_ms() - frame_start < 16.667 {}
        }
    }
}
"""


def cmd_new(project_name: str, force: bool = False):
    target = os.path.abspath(project_name)
    if os.path.exists(target) and os.listdir(target) and not force:
        print(f"error: directory '{project_name}' already exists and is not empty (use --force to overwrite)", file=sys.stderr)
        sys.exit(1)

    sprites_dir = os.path.join(target, "sprites")
    os.makedirs(sprites_dir, exist_ok=True)

    clean_name = os.path.basename(target)
    main_src = (
        _STARTER_MAIN_CADL
        .replace("__PROJECT_NAME__", clean_name)
        .replace("__PROJECT_UPPER__", clean_name.upper().replace("_", " ").replace("-", " "))
    )
    with open(os.path.join(target, "main.cadl"), "w", encoding="utf-8") as f:
        f.write(main_src)
    with open(os.path.join(sprites_dir, "player.png"), "wb") as f:
        f.write(base64.b64decode(_STARTER_PLAYER_PNG_B64))
    readme = (
        f"# {clean_name}\n\n"
        "A CADL project.\n\n"
        "## Quick Commands\n"
        "```powershell\n"
        "cadlc run main.cadl\n"
        "cadlc check main.cadl\n"
        f"cadlc build main.cadl -o {clean_name}.exe --no-console\n"
        "```\n"
    )
    with open(os.path.join(target, "README.md"), "w", encoding="utf-8") as f:
        f.write(readme)

    print(f"[cadlc] Created new CADL game project: {clean_name}/")
    print(f"  - {clean_name}/main.cadl")
    print(f"  - {clean_name}/sprites/player.png")
    print(f"  - {clean_name}/README.md")
    print()
    print("Next steps:")
    print(f"  cd {project_name}")
    print("  cadlc run main.cadl")


def _parse_cadl_toml(path: str) -> Dict[str, object]:
    """Read cadl.toml using Python 3.11+ tomllib (or lightweight fallback)."""
    try:
        import tomllib
        with open(path, "rb") as f:
            return tomllib.load(f)
    except Exception:
        data: Dict[str, object] = {"package": {}, "build": {}}
        sec = "package"
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.split("#", 1)[0].strip()
                if not line:
                    continue
                if line.startswith("[") and line.endswith("]"):
                    sec = line[1:-1].strip()
                    data.setdefault(sec, {})
                elif "=" in line:
                    k, v = [x.strip() for x in line.split("=", 1)]
                    if v.startswith('"') and v.endswith('"'):
                        val: object = v[1:-1]
                    elif v in ("true", "false"):
                        val = (v == "true")
                    elif v.startswith("[") and v.endswith("]"):
                        inner = v[1:-1].strip()
                        val = [x.strip().strip('"').strip("'") for x in inner.split(",") if x.strip()] if inner else []
                    else:
                        val = v
                    data.setdefault(sec, {})[k] = val
        return data


def _find_manifest(start_dir: str = ".") -> Optional[str]:
    cand = os.path.join(os.path.abspath(start_dir), "cadl.toml")
    return cand if os.path.isfile(cand) else None



# =====================================================================
# Package Manager
# =====================================================================

BUILTIN_PACKAGES: Dict[str, Dict[str, str]] = {
    "std_math": {
        "version": "1.0.0",
        "description": "Game & scientific interpolation, angle conversion, and epsilon math",
        "source": """// std_math v1.0.0 - CADL Standard Package
fn lerp(a: f32, b: f32, t: f32) -> f32 {
    return a + (b - a) * t
}

fn clamp_f32(v: f32, lo: f32, hi: f32) -> f32 {
    if v < lo { return lo }
    if v > hi { return hi }
    return v
}

fn smoothstep(edge0: f32, edge1: f32, x: f32) -> f32 {
    let t: f32 = clamp_f32((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)
}

fn remap(v: f32, in_min: f32, in_max: f32, out_min: f32, out_max: f32) -> f32 {
    let t: f32 = (v - in_min) / (in_max - in_min)
    return out_min + (out_max - out_min) * t
}

fn deg_to_rad(deg: f32) -> f32 {
    return deg * 0.0174532925
}

fn rad_to_deg(rad: f32) -> f32 {
    return rad * 57.2957795
}

fn approx_eq(a: f32, b: f32, eps: f32) -> bool {
    let mut d: f32 = a - b
    if d < 0.0 { d = -d }
    return d <= eps
}
""",
    },
    "std_stats": {
        "version": "1.0.0",
        "description": "Descriptive statistics over vec<f32> (sum, mean, min, max, variance, std_dev)",
        "source": """// std_stats v1.0.0 - CADL Standard Package
fn sum_f32(v: vec<f32>) -> f32 {
    let mut total: f32 = 0.0
    for i in 0..v.len {
        total += v[i]
    }
    return total
}

fn mean_f32(v: vec<f32>) -> f32 {
    if v.len == 0 { return 0.0 }
    return sum_f32(v) / to_f32(v.len)
}

fn min_f32(v: vec<f32>) -> f32 {
    if v.len == 0 { return 0.0 }
    let mut m: f32 = v[0]
    for i in 1..v.len {
        if v[i] < m { m = v[i] }
    }
    return m
}

fn max_f32(v: vec<f32>) -> f32 {
    if v.len == 0 { return 0.0 }
    let mut m: f32 = v[0]
    for i in 1..v.len {
        if v[i] > m { m = v[i] }
    }
    return m
}

fn variance_f32(v: vec<f32>) -> f32 {
    if v.len == 0 { return 0.0 }
    let avg: f32 = mean_f32(v)
    let mut acc: f32 = 0.0
    for i in 0..v.len {
        let d: f32 = v[i] - avg
        acc += d * d
    }
    return acc / to_f32(v.len)
}

fn std_dev_f32(v: vec<f32>) -> f32 {
    return sqrt(variance_f32(v))
}
""",
    },
    "std_color": {
        "version": "1.0.0",
        "description": "Packed 24-bit RGB color packing, channel extraction, and linear blending",
        "source": """// std_color v1.0.0 - CADL Standard Package
fn rgb_pack(r: i32, g: i32, b: i32) -> i32 {
    return r * 65536 + g * 256 + b
}

fn rgb_r(c: i32) -> i32 {
    return (c / 65536) % 256
}

fn rgb_g(c: i32) -> i32 {
    return (c / 256) % 256
}

fn rgb_b(c: i32) -> i32 {
    return c % 256
}

fn rgb_lerp(c1: i32, c2: i32, t: f32) -> i32 {
    let r: i32 = to_i32(to_f32(rgb_r(c1)) + (to_f32(rgb_r(c2)) - to_f32(rgb_r(c1))) * t)
    let g: i32 = to_i32(to_f32(rgb_g(c1)) + (to_f32(rgb_g(c2)) - to_f32(rgb_g(c1))) * t)
    let b: i32 = to_i32(to_f32(rgb_b(c1)) + (to_f32(rgb_b(c2)) - to_f32(rgb_b(c1))) * t)
    return rgb_pack(r, g, b)
}
""",
    },
    "std_crypto": {
        "version": "1.0.0",
        "description": "FIPS 180-4 SHA-256, HMAC-SHA256, constant-time compare & OS CSPRNG",
        "source": """// std_crypto v1.0.0 - CADL Standard Package (zero external DLLs)
fn sha256_hex(text: str) -> str {
    return _cadl_sha256_hex(text)
}

fn hmac_sha256_hex(key: str, msg: str) -> str {
    return _cadl_hmac_sha256_hex(key, msg)
}

fn ct_eq(a: str, b: str) -> bool {
    return _cadl_ct_eq(a, b)
}

fn rand_hex(num_bytes: i32) -> str {
    return _cadl_rand_hex(num_bytes)
}
""",
    },
    "std_time": {
        "version": "1.0.0",
        "description": "Unix epoch (s/ms), UTC ISO-8601 timestamps, sleep_ms & timers",
        "source": """// std_time v1.0.0 - CADL Standard Package (zero external DLLs)
fn unix_secs() -> i64 {
    return _cadl_unix_secs()
}

fn unix_ms() -> i64 {
    return _cadl_unix_ms()
}

fn iso_utc_now() -> str {
    return _cadl_iso_utc_now()
}

fn unix_to_iso(secs: i64) -> str {
    return _cadl_unix_to_iso(secs)
}

fn sleep_ms(ms: i32) {
    _cadl_sleep_ms(ms)
}

fn timer_ms() -> f64 {
    return clock_ms()
}
""",
    },
    "std_csv": {
        "version": "1.0.0",
        "description": "RFC 4180 CSV parser (quoted fields, escaped quotes) & escaper",
        "source": """// std_csv v1.0.0 - CADL Standard Package (zero external DLLs)
fn count_cols(line: str) -> i32 {
    return _cadl_csv_count_cols(line)
}

fn get(line: str, col: i32) -> str {
    return _cadl_csv_get(line, col)
}

fn escape(field: str) -> str {
    return _cadl_csv_escape(field)
}

fn count_rows(text: str) -> i32 {
    return _cadl_csv_count_rows(text)
}

fn row(text: str, index: i32) -> str {
    return _cadl_csv_row(text, index)
}
""",
    },
    "std_regex": {
        "version": "1.0.0",
        "description": "Lightweight zero-DLL regex engine (^, $, ., *, +, ?, [...], \\d/\\w/\\s)",
        "source": """// std_regex v1.0.0 - CADL Standard Package (zero external DLLs)
fn match_any(pattern: str, text: str) -> bool {
    return _cadl_regex_match(pattern, text)
}

fn full_match(pattern: str, text: str) -> bool {
    return _cadl_regex_full_match(pattern, text)
}

fn find_pos(pattern: str, text: str) -> i32 {
    return _cadl_regex_find_pos(pattern, text)
}

fn replace_first(pattern: str, text: str, replacement: str) -> str {
    return _cadl_regex_replace_first(pattern, text, replacement)
}
""",
    },
    "std_bench": {
        "version": "1.0.0",
        "description": "Lightweight micro-benchmark throughput helpers",
        "source": """// std_bench v1.0.0 - CADL Standard Package
fn bench_ops_per_sec(iters: i32, elapsed_ms: f64) -> f64 {
    if elapsed_ms <= 0.0 { return 0.0 }
    return (to_f32(iters) * 1000.0) / elapsed_ms
}

fn bench_report(label: str, iters: i32, elapsed_ms: f64) {
    let ops: f64 = bench_ops_per_sec(iters, elapsed_ms)
    println("[bench]", label, "->", iters, "iters in", elapsed_ms, "ms (", ops, "ops/s)")
}
""",
    },
}


def _hash_package_dir(pkg_dir: str) -> str:
    h = hashlib.sha256()
    files: List[str] = []
    for root, _, fnames in os.walk(pkg_dir):
        for fn in sorted(fnames):
            if fn.endswith(".cadl") or fn == "cadl.toml":
                files.append(os.path.join(root, fn))
    for fp in sorted(files):
        rel = _safe_relpath(fp, pkg_dir).replace("\\", "/")
        h.update(rel.encode("utf-8"))
        with open(fp, "rb") as f:
            h.update(f.read())
    return h.hexdigest()


def _write_cadl_toml_dep(toml_path: str, pkg_name: str, dep_spec: str):
    if not os.path.isfile(toml_path):
        proj = re.sub(r"[^A-Za-z0-9_-]", "_", os.path.basename(os.path.dirname(toml_path))) or "cadl_app"
        content = (
            f'[package]\nname = "{proj}"\nversion = "0.1.0"\nentry = "src/main.cadl"\n\n'
            f'[build]\nno_console = false\nlibs = []\n\n'
            f'[dependencies]\n{pkg_name} = {dep_spec}\n'
        )
        with open(toml_path, "w", encoding="utf-8") as f:
            f.write(content)
        return
    with open(toml_path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    out: List[str] = []
    in_deps = False
    found_deps = False
    replaced = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_deps and not replaced:
                out.append(f"{pkg_name} = {dep_spec}\n")
                replaced = True
            in_deps = (stripped == "[dependencies]")
            if in_deps:
                found_deps = True
            out.append(line)
            continue
        if in_deps and re.match(rf"^{re.escape(pkg_name)}\s*=", stripped):
            out.append(f"{pkg_name} = {dep_spec}\n")
            replaced = True
            continue
        out.append(line)
    if not found_deps:
        if out and not out[-1].endswith("\n"):
            out.append("\n")
        out.append("\n[dependencies]\n")
        out.append(f"{pkg_name} = {dep_spec}\n")
    elif not replaced:
        out.append(f"{pkg_name} = {dep_spec}\n")
    with open(toml_path, "w", encoding="utf-8") as f:
        f.writelines(out)


def _remove_cadl_toml_dep(toml_path: str, pkg_name: str) -> bool:
    if not os.path.isfile(toml_path):
        return False
    with open(toml_path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    out: List[str] = []
    in_deps = False
    removed = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_deps = (stripped == "[dependencies]")
            out.append(line)
            continue
        if in_deps and re.match(rf"^{re.escape(pkg_name)}\s*=", stripped):
            removed = True
            continue
        out.append(line)
    with open(toml_path, "w", encoding="utf-8") as f:
        f.writelines(out)
    return removed


def _update_cadl_lock(project_root: str, lock_entries: Dict[str, Dict[str, str]]):
    lock_path = os.path.join(project_root, "cadl.lock")
    existing: Dict[str, Dict[str, str]] = {}
    if os.path.isfile(lock_path):
        try:
            cur_pkg = None
            with open(lock_path, "r", encoding="utf-8") as f:
                for raw in f:
                    s = raw.strip()
                    if s.startswith("[package.") and s.endswith("]"):
                        cur_pkg = s[9:-1].strip().strip('"')
                        existing[cur_pkg] = {}
                    elif cur_pkg and "=" in s:
                        k, v = [x.strip() for x in s.split("=", 1)]
                        existing[cur_pkg][k] = v.strip('"')
        except Exception:
            existing = {}
    for k, v in lock_entries.items():
        if v is None:
            existing.pop(k, None)
        else:
            existing[k] = v
    lines = [
        "# This file is automatically generated by cadlc v10.0.0. Do not edit manually.\n",
        "lock_version = 1\n\n",
    ]
    for pkg in sorted(existing.keys()):
        meta = existing[pkg]
        lines.append(f"[package.{pkg}]\n")
        for mk in ("version", "source", "sha256"):
            if mk in meta:
                lines.append(f'{mk} = "{meta[mk]}"\n')
        lines.append("\n")
    with open(lock_path, "w", encoding="utf-8") as f:
        f.writelines(lines)


def cmd_add(args: List[str]):
    if not args or args[0] in ("-h", "--help", "--list"):
        print("Standard packages:")
        for pname, pinfo in BUILTIN_PACKAGES.items():
            print(f"  {pname:<12} v{pinfo['version']}  - {pinfo['description']}")
        print("\nUsage:")
        print("  cadlc add <std_pkg>                        Install built-in standard package")
        print("  cadlc add <name> --path <dir>              Add local path package")
        print("  cadlc add <name> --git <url> [--rev <ref>] Add git repository package")
        return

    pkg_name = args[0]
    local_path = None
    git_url = None
    git_rev = None
    i = 1
    while i < len(args):
        if args[i] == "--path" and i + 1 < len(args):
            local_path = args[i + 1]
            i += 2
        elif args[i] == "--git" and i + 1 < len(args):
            git_url = args[i + 1]
            i += 2
        elif args[i] == "--rev" and i + 1 < len(args):
            git_rev = args[i + 1]
            i += 2
        else:
            print(f"Unknown option for 'cadlc add': {args[i]}", file=sys.stderr)
            sys.exit(1)

    project_root = _find_project_root(".") or os.path.abspath(".")
    toml_path = os.path.join(project_root, "cadl.toml")
    pkgs_root = os.path.join(project_root, ".cadl", "packages")
    dest_dir = os.path.join(pkgs_root, pkg_name)
    os.makedirs(pkgs_root, exist_ok=True)

    if local_path:
        src_abs = os.path.abspath(local_path)
        if not os.path.exists(src_abs):
            print(f"Error: local package path '{local_path}' does not exist.", file=sys.stderr)
            sys.exit(1)
        if os.path.exists(dest_dir):
            shutil.rmtree(dest_dir)
        if os.path.isdir(src_abs):
            shutil.copytree(src_abs, dest_dir)
        else:
            os.makedirs(os.path.join(dest_dir, "src"), exist_ok=True)
            shutil.copy2(src_abs, os.path.join(dest_dir, "src", "lib.cadl"))
        rel_path = _safe_relpath(src_abs, project_root).replace("\\", "/")
        sha = _hash_package_dir(dest_dir)
        _write_cadl_toml_dep(toml_path, pkg_name, f'{{ path = "{rel_path}" }}')
        _update_cadl_lock(project_root, {pkg_name: {"version": "0.1.0", "source": f"path+{rel_path}", "sha256": sha}})
        print(f"[cadlc] Added local package '{pkg_name}' ({rel_path})")
        print(f"             sha256: {sha[:16]}... | updated cadl.toml & cadl.lock")
        return

    if git_url:
        git_bin = shutil.which("git")
        if not git_bin:
            print("Error: 'git' is required for --git packages.", file=sys.stderr)
            sys.exit(1)
        if os.path.exists(dest_dir):
            shutil.rmtree(dest_dir)
        clone_cmd = [git_bin, "clone", "--depth", "1"]
        if git_rev:
            clone_cmd += ["--branch", git_rev]
        clone_cmd += [git_url, dest_dir]
        r = subprocess.run(clone_cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"Error cloning '{git_url}':\n{r.stderr}", file=sys.stderr)
            sys.exit(1)
        sha = _hash_package_dir(dest_dir)
        spec = f'{{ git = "{git_url}"' + (f', rev = "{git_rev}"' if git_rev else '') + ' }'
        _write_cadl_toml_dep(toml_path, pkg_name, spec)
        _update_cadl_lock(project_root, {pkg_name: {"version": git_rev or "HEAD", "source": f"git+{git_url}", "sha256": sha}})
        print(f"[cadlc] Added git package '{pkg_name}' ({git_url})")
        print(f"             sha256: {sha[:16]}... | updated cadl.toml & cadl.lock")
        return

    if pkg_name in BUILTIN_PACKAGES:
        pinfo = BUILTIN_PACKAGES[pkg_name]
        if os.path.exists(dest_dir):
            shutil.rmtree(dest_dir)
        os.makedirs(os.path.join(dest_dir, "src"), exist_ok=True)
        with open(os.path.join(dest_dir, "cadl.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "{pkg_name}"\nversion = "{pinfo["version"]}"\nentry = "src/lib.cadl"\n')
        with open(os.path.join(dest_dir, "src", "lib.cadl"), "w", encoding="utf-8") as f:
            f.write(pinfo["source"])
        sha = _hash_package_dir(dest_dir)
        _write_cadl_toml_dep(toml_path, pkg_name, f'"{pinfo["version"]}"')
        _update_cadl_lock(project_root, {pkg_name: {"version": pinfo["version"], "source": "builtin-registry", "sha256": sha}})
        print(f"[cadlc] Added '{pkg_name}' v{pinfo['version']} (builtin-registry)")
        print(f"             sha256: {sha[:16]}... | updated cadl.toml & cadl.lock")
        return

    avail = ", ".join(sorted(BUILTIN_PACKAGES.keys()))
    print(f"Error: package '{pkg_name}' not found in built-in registry.", file=sys.stderr)
    print(f"  Built-in packages: {avail}", file=sys.stderr)
    print(f"  Or add a local/git package: cadlc add {pkg_name} --path <dir>  |  cadlc add {pkg_name} --git <url>", file=sys.stderr)
    sys.exit(1)


def cmd_remove(args: List[str]):
    if not args:
        print("Usage: cadlc remove <pkg_name>", file=sys.stderr)
        sys.exit(1)
    pkg_name = args[0]
    project_root = _find_project_root(".") or os.path.abspath(".")
    toml_path = os.path.join(project_root, "cadl.toml")
    dest_dir = os.path.join(project_root, ".cadl", "packages", pkg_name)
    removed_toml = _remove_cadl_toml_dep(toml_path, pkg_name)
    if os.path.exists(dest_dir):
        shutil.rmtree(dest_dir)
    _update_cadl_lock(project_root, {pkg_name: None})
    if removed_toml:
        print(f"[cadlc] Removed package '{pkg_name}' from cadl.toml, cadl.lock & .cadl/packages/")
    else:
        print(f"[cadlc] Package '{pkg_name}' was not listed in cadl.toml (cleaned up lock/cache).")


def cmd_install():
    project_root = _find_project_root(".")
    if not project_root:
        print("Error: no cadl.toml found in current directory.", file=sys.stderr)
        sys.exit(1)
    cfg = _parse_cadl_toml(os.path.join(project_root, "cadl.toml"))
    deps = cfg.get("dependencies", {}) or {}
    if not deps:
        print("[cadlc] No dependencies listed in cadl.toml.")
        return
    for pkg_name, spec in deps.items():
        if isinstance(spec, dict) and "path" in spec:
            cmd_add([pkg_name, "--path", os.path.join(project_root, str(spec["path"]))])
        elif isinstance(spec, dict) and "git" in spec:
            a = [pkg_name, "--git", str(spec["git"])]
            if "rev" in spec:
                a += ["--rev", str(spec["rev"])]
            cmd_add(a)
        elif pkg_name in BUILTIN_PACKAGES:
            cmd_add([pkg_name])
        else:
            print(f"[cadlc] Warning: unknown dependency '{pkg_name}' = {spec}", file=sys.stderr)
    print(f"[cadlc] Synced {len(deps)} dependency(ies) from cadl.toml.")


def cmd_init(project_name: Optional[str] = None, force: bool = False):
    if project_name:
        target = os.path.abspath(project_name)
        clean_name = re.sub(r"[^A-Za-z0-9_-]", "_", os.path.basename(target)) or "cadl_app"
    else:
        target = os.path.abspath(".")
        clean_name = re.sub(r"[^A-Za-z0-9_-]", "_", os.path.basename(target)) or "cadl_app"

    os.makedirs(os.path.join(target, "src"), exist_ok=True)
    os.makedirs(os.path.join(target, "tests"), exist_ok=True)

    toml_path = os.path.join(target, "cadl.toml")
    if os.path.exists(toml_path) and not force:
        print(f"Error: {toml_path} already exists (use --force to overwrite).", file=sys.stderr)
        sys.exit(1)

    manifest = (
        "[package]\n"
        f'name = "{clean_name}"\n'
        'version = "0.1.0"\n'
        'entry = "src/main.cadl"\n'
        "\n"
        "[build]\n"
        "no_console = false\n"
        "libs = []\n"
        "\n"
        "[tests]\n"
        'dir = "tests"\n'
    )
    with open(toml_path, "w", encoding="utf-8") as f:
        f.write(manifest)

    main_cadl = os.path.join(target, "src", "main.cadl")
    if not os.path.exists(main_cadl) or force:
        with open(main_cadl, "w", encoding="utf-8") as f:
            f.write(
                f'// {clean_name}\n\n'
                'fn greet(name: str) -> str {\n'
                '    return "Hello from " + name\n'
                '}\n\n'
                'fn main() {\n'
                f'    println(greet("{clean_name}"))\n'
                '}\n'
            )

    test_cadl = os.path.join(target, "tests", "test_basic.cadl")
    if not os.path.exists(test_cadl) or force:
        with open(test_cadl, "w", encoding="utf-8") as f:
            f.write(
                '// tests/test_basic.cadl - Run with: cadlc test\n\n'
                'fn main() {\n'
                '    let v: vec<i32> = vec<i32>()\n'
                '    defer v.free()\n'
                '    v.push(10)\n'
                '    v.push(32)\n'
                '    let total: i32 = v[0] + v[1]\n'
                '    if total != 42 {\n'
                '        println("FAIL: expected 42, got", total)\n'
                '        return\n'
                '    }\n'
                '    println("OK: vec + defer sum == 42")\n'
                '}\n'
            )

    print(f"[cadlc] Initialized CADL project '{clean_name}' with cadl.toml!")
    print(f"  - cadl.toml")
    print(f"  - src/main.cadl")
    print(f"  - tests/test_basic.cadl")
    print()
    print("Next steps:")
    if project_name:
        print(f"  cd {project_name}")
    print("  cadlc run")
    print("  cadlc test")
    print("  cadlc build")


def format_cadl_source(text: str) -> str:
    """Deterministic 4-space CADL formatter (preserves strings & comments)."""
    out_lines: List[str] = []
    indent = 0
    prev_blank = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            if not prev_blank and out_lines:
                out_lines.append("")
                prev_blank = True
            continue
        prev_blank = False

        # Count leading closing braces before indenting this line
        lead_close = 0
        for ch in stripped:
            if ch == "}":
                lead_close += 1
            else:
                break
        line_indent = max(0, indent - lead_close)
        out_lines.append(("    " * line_indent) + stripped)

        # Update brace depth ignoring string literals and // comments
        in_str = False
        esc = False
        opens = 0
        closes = 0
        idx = 0
        n = len(stripped)
        while idx < n:
            ch = stripped[idx]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "/" and idx + 1 < n and stripped[idx + 1] == "/":
                    break
                elif ch == "{":
                    opens += 1
                elif ch == "}":
                    closes += 1
            idx += 1
        indent = max(0, indent + opens - closes)

    while out_lines and out_lines[-1] == "":
        out_lines.pop()
    return "\n".join(out_lines) + "\n"


def cmd_fmt(targets: List[str], check_only: bool = False):
    files: List[str] = []
    if not targets:
        for d in ("src", "tests"):
            if os.path.isdir(d):
                for root, _, fnames in os.walk(d):
                    for fn in sorted(fnames):
                        if fn.endswith(".cadl"):
                            files.append(os.path.join(root, fn))
        if not files:
            for fn in sorted(os.listdir(".")):
                if fn.endswith(".cadl"):
                    files.append(fn)
    else:
        for t in targets:
            if os.path.isdir(t):
                for root, _, fnames in os.walk(t):
                    for fn in sorted(fnames):
                        if fn.endswith(".cadl"):
                            files.append(os.path.join(root, fn))
            elif os.path.isfile(t):
                files.append(t)
            else:
                print(f"Error: path not found: {t}", file=sys.stderr)
                sys.exit(1)

    if not files:
        print("[cadlc] No .cadl files found to format.")
        return

    changed = 0
    for fp in files:
        with open(fp, "r", encoding="utf-8") as f:
            orig = f.read()
        formatted = format_cadl_source(orig)
        if formatted != orig:
            changed += 1
            if check_only:
                print(f"  [needs fmt] {fp}")
            else:
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(formatted)
                print(f"  [formatted] {fp}")

    if check_only:
        if changed > 0:
            print(f"[cadlc] {changed} file(s) need formatting. Run 'cadlc fmt' to fix.", file=sys.stderr)
            sys.exit(1)
        print(f"[cadlc] OK! {len(files)} file(s) properly formatted.")
    else:
        print(f"[cadlc] Formatted {changed} of {len(files)} file(s).")


def cmd_test(target: Optional[str] = None):
    test_files: List[str] = []
    if target:
        if os.path.isfile(target):
            test_files.append(target)
        elif os.path.isdir(target):
            for root, _, fnames in os.walk(target):
                for fn in sorted(fnames):
                    if fn.endswith(".cadl") and (fn.startswith("test_") or fn.endswith("_test.cadl")):
                        test_files.append(os.path.join(root, fn))
        else:
            print(f"Error: test path not found: {target}", file=sys.stderr)
            sys.exit(1)
    else:
        tdir = "tests"
        mf = _find_manifest()
        if mf:
            cfg = _parse_cadl_toml(mf)
            tdir = cfg.get("tests", {}).get("dir", "tests")
        if os.path.isdir(tdir):
            for root, _, fnames in os.walk(tdir):
                for fn in sorted(fnames):
                    if fn.endswith(".cadl") and (fn.startswith("test_") or fn.endswith("_test.cadl")):
                        test_files.append(os.path.join(root, fn))

    if not test_files:
        print("[cadlc] No test_*.cadl files found.")
        return

    print(f"[cadlc] Running {len(test_files)} test file(s)...")
    passed = 0
    failed = 0
    t_all = time.perf_counter()
    for tf in test_files:
        t0 = time.perf_counter()
        source_map: Dict[str, List[str]] = {}
        try:
            enums, structs, externs, funcs, traits, impls, source_map = load_program(tf)
            TypeChecker(enums, structs, externs, funcs, traits, impls).check_program()
            cg = CCodegen(enums, structs, externs, funcs, traits, impls)
            c_code = cg.generate()
            with tempfile.TemporaryDirectory(prefix="cadl_test_") as tmp:
                bin_path = os.path.join(tmp, "t.exe" if os.name == "nt" else "t")
                compile_native(c_code, bin_path, use_openmp=cg.uses_openmp)
                res = subprocess.run([bin_path], capture_output=True, text=True)
                ms = (time.perf_counter() - t0) * 1000.0
                if res.returncode == 0 and "FAIL" not in res.stdout:
                    passed += 1
                    print(f"  [PASS] {tf} ({ms:.0f} ms)")
                else:
                    failed += 1
                    print(f"  [FAIL] {tf} (exit {res.returncode}, {ms:.0f} ms)")
                    if res.stdout.strip():
                        print("    " + res.stdout.strip().replace("\n", "\n    "))
                    if res.stderr.strip():
                        print("    " + res.stderr.strip().replace("\n", "\n    "))
        except CadlError as err:
            failed += 1
            print(f"  [FAIL] {tf} (compile error)")
            print(format_error(err, source_map), file=sys.stderr)

    total_ms = (time.perf_counter() - t_all) * 1000.0
    print(f"\n[cadlc] Test results: {passed} passed, {failed} failed in {total_ms:.0f} ms")
    if failed > 0:
        sys.exit(1)


def cmd_doctor():
    print("cadlc 10.0.0 doctor")
    print(f"  OS:       {os.name} ({sys.platform})")
    if getattr(sys, "frozen", False):
        print("  Runtime:  standalone native binary (zero Python dependency)")
    else:
        print(f"  Python:   {sys.version.split()[0]}")
    print(f"  CPU:      {os.cpu_count() or 1} logical thread(s)")
    cc = shutil.which("gcc") or shutil.which("clang")
    if cc:
        ver = subprocess.run([cc, "--version"], capture_output=True, text=True)
        first = ver.stdout.splitlines()[0] if ver.stdout else "unknown"
        print(f"  Compiler: {cc} ({first})")
    else:
        print("  Compiler: MISSING! Install MinGW-w64 gcc or clang.")
        sys.exit(1)

    mf = _find_manifest()
    if mf:
        cfg = _parse_cadl_toml(mf)
        pkg = cfg.get("package", {})
        print(f"  Manifest: {mf} ({pkg.get('name', '?')} v{pkg.get('version', '0.1.0')})")
    else:
        print("  Manifest: none in current directory (run 'cadlc init' to create cadl.toml)")

    # Quick end-to-end native compile smoke test
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="cadl_doc_") as tmp:
        smoke_src = os.path.join(tmp, "smoke.cadl")
        smoke_bin = os.path.join(tmp, "smoke.exe" if os.name == "nt" else "smoke")
        with open(smoke_src, "w", encoding="utf-8") as f:
            f.write('fn main() { println("CADL_OK") }\n')
        enums, structs, externs, funcs, traits, impls, _ = load_program(smoke_src)
        TypeChecker(enums, structs, externs, funcs, traits, impls).check_program()
        c_code = CCodegen(enums, structs, externs, funcs, traits, impls).generate()
        compile_native(c_code, smoke_bin)
        res = subprocess.run([smoke_bin], capture_output=True, text=True)
        ms = (time.perf_counter() - t0) * 1000.0
        ok = (res.returncode == 0 and "CADL_OK" in res.stdout)
        print(f"  Smoke:    {'PASS' if ok else 'FAIL'} (compile + run in {ms:.0f} ms)")
        if not ok:
            sys.exit(1)
    print("Toolchain ready.")



# =====================================================================
# Language Server (LSP)
# =====================================================================

def _uri_to_path(uri: str) -> str:
    import urllib.parse
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme != "file":
        return uri
    path = urllib.parse.unquote(parsed.path)
    # Handle Windows file:///C:/... URIs
    if os.name == "nt" and len(path) >= 3 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return os.path.abspath(path)


def _path_to_uri(path: str) -> str:
    import urllib.parse
    abs_p = os.path.abspath(path).replace("\\", "/")
    if not abs_p.startswith("/"):
        abs_p = "/" + abs_p
    return "file://" + urllib.parse.quote(abs_p, safe="/:")


def _word_at(text: str, line_idx: int, col_idx: int) -> Tuple[str, str]:
    """Return (word_under_cursor, line_prefix_up_to_cursor)."""
    lines = text.splitlines()
    if line_idx < 0 or line_idx >= len(lines):
        return "", ""
    line = lines[line_idx]
    col_idx = max(0, min(col_idx, len(line)))
    start = col_idx
    while start > 0 and (line[start - 1].isalnum() or line[start - 1] == "_"):
        start -= 1
    end = col_idx
    while end < len(line) and (line[end].isalnum() or line[end] == "_"):
        end += 1
    return line[start:end], line[:col_idx]


def _lsp_send(msg: Dict[str, object]):
    import json as _json
    raw = _json.dumps(msg, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
    sys.stdout.buffer.write(header + raw)
    sys.stdout.buffer.flush()


def _lsp_read() -> Optional[Dict[str, object]]:
    import json as _json
    headers: Dict[str, str] = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        s = line.decode("ascii", errors="replace").strip()
        if not s:
            break
        if ":" in s:
            k, v = s.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    cl = int(headers.get("content-length", "0"))
    if cl <= 0:
        return None
    body = sys.stdin.buffer.read(cl)
    if not body:
        return None
    return _json.loads(body.decode("utf-8"))


_LSP_BUILTIN_DOCS: Dict[str, Tuple[str, str]] = {
    "print": ("print(args...)", "Print values to stdout without a trailing newline."),
    "println": ("println(args...)", "Print values to stdout followed by a newline."),
    "assert": ("assert(cond: bool, msg?: str)", "Abort with a diagnostic message if `cond` is false."),
    "chan": ("chan<T>(capacity: i32) -> chan<T>", "Create a thread-safe bounded typed channel. Methods: `.send(v)`, `.recv()`, `.try_recv()`, `.close()`."),
    "spawn": ("spawn(|| -> T { ... }) -> Task<T>", "Spawn a background worker thread returning a typed `Task<T>` handle. Call `.join()` to await its result."),
    "gl_open": ("gl_open(title: str, width: i32, height: i32) -> bool", "Open a hardware-accelerated OpenGL 3D window."),
    "gl_begin": ("gl_begin(r: f32, g: f32, b: f32) -> void", "Begin a 3D frame and clear the framebuffer (automatically binds the post-processing FBO when bloom/vignette is enabled)."),
    "gl_end": ("gl_end() -> void", "Finish the frame, resolve post-processing if enabled, and swap buffers."),
    "gl_camera": ("gl_camera(fov_deg: f32, ex: f32, ey: f32, ez: f32, tx: f32, ty: f32, tz: f32) -> void", "Set the 3D perspective camera: `fov_deg` first, followed by eye position `(ex, ey, ez)` and look-at target `(tx, ty, tz)`."),
    "gl_cube": ("gl_cube(x, y, z, sx, sy, sz, rx, ry, rz: f32, rgb: i32) -> void", "Draw a 3D box at `(x,y,z)` with scale `(sx,sy,sz)`, Euler rotation `(rx,ry,rz)`, and hex color `rgb`."),
    "gl_sphere": ("gl_sphere(x, y, z, radius: f32, rgb: i32) -> void", "Draw a 3D UV sphere at `(x,y,z)` with `radius` and hex color `rgb`."),
    "gl_pbr_init": ("gl_pbr_init() -> i32", "Compile and initialize the built-in Cook-Torrance PBR shader with shadow mapping, normal maps, and roughness maps."),
    "gl_pbr_use": ("gl_pbr_use(id: i32, cx, cy, cz, lx, ly, lz: f32) -> void", "Activate the PBR shader with camera position `(cx,cy,cz)` and directional light direction `(lx,ly,lz)`."),
    "gl_pbr_material": ("gl_pbr_material(id: i32, metallic, roughness, ao, shadow_strength: f32) -> void", "Set PBR surface material parameters."),
    "gl_point_light": ("gl_point_light(slot: i32, x, y, z: f32, rgb: i32, intensity: f32, radius: f32) -> void", "Configure a dynamic PBR point light in slot `0..3`."),
    "gl_tex_bind_normal": ("gl_tex_bind_normal(tex_id: i32, strength: f32) -> void", "Bind a tangent-space normal map to `GL_TEXTURE2` for cotangent TBN PBR shading (`0` to disable)."),
    "gl_tex_bind_roughness": ("gl_tex_bind_roughness(tex_id: i32) -> void", "Bind a roughness map to `GL_TEXTURE3` for PBR shading (`0` to disable)."),
    "gl_tex_gen_brick_normal": ("gl_tex_gen_brick_normal(size: i32) -> i32", "Procedurally generate a tiling brick normal map texture."),
    "gl_tex_gen_noise_roughness": ("gl_tex_gen_noise_roughness(size: i32, base: f32, variance: f32) -> i32", "Procedurally generate a tiling noise roughness map texture."),
    "gl_post_enable": ("gl_post_enable(bloom_threshold: f32, bloom_intensity: f32, vignette: f32) -> void", "Enable the offscreen FBO bloom + vignette post-processing pass."),
    "gl_post_disable": ("gl_post_disable() -> void", "Disable FBO post-processing and render directly to the backbuffer."),
    "gl_char_create": ("gl_char_create(x, y, z, radius, height: f32) -> i32", "Create a 3D capsule character controller with AABB wall sliding, 0.45m step-up, and terrain collision."),
    "gl_char_move": ("gl_char_move(id: i32, vx, vz, dt: f32) -> void", "Advance the capsule controller by `dt` seconds with horizontal velocity `(vx, vz)` and gravity."),
    "gl_char_jump": ("gl_char_jump(id: i32, impulse: f32) -> bool", "Apply an upward jump impulse if the capsule is grounded. Returns `true` if the jump fired."),
    "gl_char_add_aabb": ("gl_char_add_aabb(id: i32, min_x, min_y, min_z, max_x, max_y, max_z: f32) -> void", "Register an axis-aligned solid collider box for capsule sliding and step-up."),
    "gl_char_set_terrain": ("gl_char_set_terrain(id: i32, amp, freq, base_y: f32) -> void", "Attach a procedural heightfield terrain collider to the capsule controller."),
    "gl_gltf_load": ("gl_gltf_load(path: str) -> i32", "Load a `.gltf` (JSON + `.bin`/base64) or `.glb` binary 3D model with multi-node transforms and keyframe animations. Returns a handle `> 0` or `-1` on error."),
    "gl_gltf_draw": ("gl_gltf_draw(id: i32, x, y, z, sx, sy, sz, rx, ry, rz: f32, tint_rgb: i32) -> void", "Render a loaded glTF/GLB model at its rest pose."),
    "gl_gltf_draw_anim": ("gl_gltf_draw_anim(id: i32, time_sec: f32, x, y, z, sx, sy, sz, rx, ry, rz: f32, tint_rgb: i32) -> void", "Render a loaded glTF/GLB model evaluating looping keyframe `translation`/`rotation`/`scale` node animations at `time_sec`."),
    "gl_gltf_tris": ("gl_gltf_tris(id: i32) -> i32", "Return total triangle count across all primitives in a loaded glTF/GLB model."),
    "gl_gltf_nodes": ("gl_gltf_nodes(id: i32) -> i32", "Return the number of scene nodes in a loaded glTF/GLB model."),
    "gl_gltf_anim_duration": ("gl_gltf_anim_duration(id: i32) -> f32", "Return the animation clip duration in seconds for a loaded glTF/GLB model."),
    "gl_hud_begin": ("gl_hud_begin() -> void", "Enter 2D orthographic screen-space HUD rendering mode (top-left origin in pixels)."),
    "gl_hud_end": ("gl_hud_end() -> void", "Exit 2D HUD mode and restore 3D depth/projection state."),
    "gl_hud_anchor_x": ("gl_hud_anchor_x(anchor: i32, offset_x: f32) -> f32", "Compute screen X for a 9-point anchor (`0..8`: TL, TC, TR, ML, MC, MR, BL, BC, BR) plus pixel offset."),
    "gl_hud_anchor_y": ("gl_hud_anchor_y(anchor: i32, offset_y: f32) -> f32", "Compute screen Y for a 9-point anchor (`0..8`: TL, TC, TR, ML, MC, MR, BL, BC, BR) plus pixel offset."),
    "gl_hud_bar": ("gl_hud_bar(anchor: i32, ox, oy, w, h, ratio: f32, fill_rgb, bg_rgb, border_rgb: i32) -> void", "Draw an anchored progress/health bar clamped to `ratio` in `[0.0, 1.0]`."),
    "gl_hud_crosshair": ("gl_hud_crosshair(size, gap, thickness: f32, rgb: i32) -> void", "Draw a centered 4-prong reticle crosshair with center dot."),
    "gl_hud_minimap_begin": ("gl_hud_minimap_begin(anchor: i32, ox, oy, size: f32, px, pz, world_radius: f32, bg_rgb, border_rgb: i32) -> void", "Draw an anchored radar minimap centered on player `(px, pz)` covering `world_radius`."),
    "gl_hud_minimap_blip": ("gl_hud_minimap_blip(wx, wz, blip_size: f32, rgb: i32) -> void", "Plot a world-space `(wx, wz)` marker clamped inside the active minimap."),
    "gl_hud_text_anchored": ("gl_hud_text_anchored(anchor: i32, ox, oy: f32, text: str, scale: f32, rgb: i32) -> void", "Draw crisp scaled bitmap HUD text aligned automatically to the chosen 9-point anchor."),
    "read_file": ("read_file(path: str) -> str", "Read an entire UTF-8 text file into a string."),
    "write_file": ("write_file(path: str, content: str) -> bool", "Write a string to a file, creating or overwriting it."),
    "time_ms": ("time_ms() -> i64", "Return high-resolution monotonic timestamp in milliseconds."),
}


def _extract_doc_comments_by_line(text: str) -> Dict[int, str]:
    """Map 1-based declaration line numbers to their preceding `///` doc comment block."""
    docs: Dict[int, str] = {}
    buf: List[str] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if s.startswith("///"):
            buf.append(s[3:].strip())
        elif s == "" or s.startswith("@"):
            continue
        else:
            if buf:
                docs[lineno] = "\n".join(buf)
                buf = []
    return docs


def _resolve_local_module_path(target: str, base_dir: str) -> Optional[str]:
    """Best-effort resolution of a local module name (`math_mod`, `foo/bar`, `file.cadl`)."""
    raw = target.strip().strip('"')
    cands = [raw]
    if not raw.endswith(".cadl"):
        cands.append(raw + ".cadl")
    for base in (base_dir, os.path.join(base_dir, "src")):
        for c in cands:
            p = os.path.abspath(os.path.join(base, c))
            if os.path.isfile(p):
                return p
    return None


class CadlLspServer:
    def __init__(self):
        self.docs: Dict[str, str] = {}
        self.symbols: Dict[str, Dict[str, object]] = {}  # abs_path -> index dict
        self.running = True

    def _parse_symbol_table(self, abs_path: str, text: str) -> Dict[str, object]:
        doc_map = _extract_doc_comments_by_line(text)
        sym_idx: Dict[str, object] = {
            "funcs": {},        # name -> (sig, line, file, is_pub, doc)
            "structs": {},      # name -> (StructDecl, line, file, is_pub, doc)
            "enums": {},        # name -> (EnumDecl, line, file, is_pub, doc)
            "traits": {},       # name -> (TraitDecl, line, file, is_pub, doc)
            "consts": {},       # name -> (sig, line, file, is_pub, doc)
            "type_aliases": {}, # name -> (sig, line, file, is_pub, doc)
            "impl_methods": {}, # type_name -> [(method_name, sig, line, file, is_pub, doc)]
            "externs": {},      # name -> (sig, line, file, is_pub, doc)
            "vars": {},         # var_name -> type_str
            "mod_aliases": {},  # alias -> abs_mod_path
            "from_imports": {}, # local_name -> (orig_name, abs_mod_path)
            "raw_imports": [],  # [abs_mod_path]
        }
        base_dir = os.path.dirname(os.path.abspath(abs_path)) if abs_path else os.getcwd()
        try:
            tokens = lex(text, abs_path)
            parser = Parser(tokens, abs_path)
            imports, enums, structs, externs, funcs, traits, impls = parser.parse_file()
            for imp in imports:
                if isinstance(imp, FromImportDecl):
                    mp = _resolve_local_module_path(imp.target, base_dir)
                    if mp:
                        for orig_name, local_alias in imp.items:
                            sym_idx["from_imports"][local_alias or orig_name] = (orig_name, mp)
                elif isinstance(imp, ImportDecl):
                    mp = _resolve_local_module_path(imp.target, base_dir)
                    if mp:
                        if getattr(imp, "namespaced", False):
                            alias = imp.alias or os.path.splitext(os.path.basename(imp.target))[0]
                            sym_idx["mod_aliases"][alias] = mp
                        else:
                            sym_idx["raw_imports"].append(mp)
            for c in getattr(parser, "consts", []):
                pub = getattr(c, "is_pub", False)
                pref = "pub " if pub else ""
                sym_idx["consts"][c.name] = (f"{pref}const {c.name}: {c.type_name}", c.line, abs_path, pub, doc_map.get(c.line, ""))
            for ta in getattr(parser, "type_aliases", []):
                pub = getattr(ta, "is_pub", False)
                pref = "pub " if pub else ""
                sym_idx["type_aliases"][ta.name] = (f"{pref}type {ta.name} = {ta.target_type}", ta.line, abs_path, pub, doc_map.get(ta.line, ""))
            for s in structs:
                pub = getattr(s, "is_pub", False)
                sym_idx["structs"][s.name] = (s, s.line, abs_path, pub, doc_map.get(s.line, ""))
            for e in enums:
                pub = getattr(e, "is_pub", False)
                sym_idx["enums"][e.name] = (e, e.line, abs_path, pub, doc_map.get(e.line, ""))
            for t in traits:
                pub = getattr(t, "is_pub", False)
                sym_idx["traits"][t.name] = (t, t.line, abs_path, pub, doc_map.get(t.line, ""))
            for ex in externs:
                ps = ", ".join(f"{p.name}: {p.type_name}" for p in ex.params)
                sym_idx["externs"][ex.name] = (f"extern fn {ex.name}({ps}) -> {ex.ret_type}", ex.line, abs_path, True, doc_map.get(ex.line, ""))
            for fn in funcs:
                pub = getattr(fn, "is_pub", False)
                pref = "pub " if pub else ""
                tp = f"<{', '.join(fn.type_params)}>" if getattr(fn, "type_params", None) else ""
                ps = ", ".join(f"{p.name}: {'mut ' if p.is_mut else ''}{'soa<' + p.type_name + '>' if p.is_soa else p.type_name}" for p in fn.params)
                sym_idx["funcs"][fn.name] = (f"{pref}fn {fn.name}{tp}({ps}) -> {fn.ret_type}", fn.line, abs_path, pub, doc_map.get(fn.line, ""))
            for im in impls:
                mlist = sym_idx["impl_methods"].setdefault(im.target_type, [])
                for m in im.methods:
                    pub = getattr(m, "is_pub", False)
                    pref = "pub " if pub else ""
                    ps = ", ".join(f"{p.name}: {p.type_name}" for p in m.params)
                    mlist.append((m.name, f"{pref}fn {im.target_type}::{m.name}({ps}) -> {m.ret_type}", m.line, abs_path, pub, doc_map.get(m.line, "")))
        except CadlError:
            pass

        # Best-effort local variable type scan (for dot-completion)
        for m in re.finditer(r"\blet\s+(?:mut\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z0-9_<>,\s\[\];\.]+?)\s*=", text):
            sym_idx["vars"][m.group(1)] = m.group(2).strip()
        for m in re.finditer(r"\blet\s+(?:mut\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(vec<[^>]+>|map<[^>]+>|pool<[^>]+>|soa<[^>]+>|chan<[^>]+>)", text):
            sym_idx["vars"][m.group(1)] = m.group(2).strip()
        for m in re.finditer(r"\blet\s+(?:mut\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*spawn\s*\(", text):
            sym_idx["vars"][m.group(1)] = "Task<T>"
        return sym_idx

    def _get_or_load_module_symbols(self, mod_path: str) -> Dict[str, object]:
        abs_mp = os.path.abspath(mod_path)
        uri = _path_to_uri(abs_mp)
        if uri in self.docs:
            return self._parse_symbol_table(abs_mp, self.docs[uri])
        if abs_mp in self.symbols:
            return self.symbols[abs_mp]
        if os.path.isfile(abs_mp):
            try:
                with open(abs_mp, "r", encoding="utf-8") as f:
                    mtext = f.read()
                msym = self._parse_symbol_table(abs_mp, mtext)
                self.symbols[abs_mp] = msym
                return msym
            except OSError:
                pass
        return {}

    def _index_document(self, abs_path: str, text: str) -> List[Dict[str, object]]:
        diags: List[Dict[str, object]] = []
        sym_idx = self._parse_symbol_table(abs_path, text)
        self.symbols[abs_path] = sym_idx

        # Pre-index imported local modules so hover/definition/completion are instant
        seen_mods = set()
        for mp in list(sym_idx["mod_aliases"].values()) + [p for _, p in sym_idx["from_imports"].values()] + list(sym_idx["raw_imports"]):
            if mp not in seen_mods and mp != abs_path:
                seen_mods.add(mp)
                self._get_or_load_module_symbols(mp)

        # Build source overrides from all currently open LSP documents
        overrides: Dict[str, str] = {}
        for d_uri, d_text in self.docs.items():
            overrides[_uri_to_path(d_uri)] = d_text
        overrides[abs_path] = text

        # Full semantic check for real-time diagnostics
        try:
            enums, structs, externs, funcs, traits, impls, _ = load_program(
                abs_path, source_overrides=overrides
            )
            TypeChecker(enums, structs, externs, funcs, traits, impls).check_program()
        except CadlError as err:
            err_file = os.path.abspath(err.filename) if err.filename else abs_path
            same_file = os.path.normcase(err_file) == os.path.normcase(os.path.abspath(abs_path))
            ln = max(0, (err.line or 1) - 1) if same_file else 0
            msg = err.message
            if not same_file and err.filename:
                msg = f"[{os.path.basename(err.filename)}:{err.line or 1}] {msg}"
            if err.hint:
                msg += f"\nhelp: {err.hint}"
            lines = text.splitlines()
            start_col = 0
            end_col = 1
            if ln < len(lines):
                line_s = lines[ln]
                start_col = len(line_s) - len(line_s.lstrip())
                end_col = max(start_col + 1, len(line_s))
            diags.append({
                "range": {
                    "start": {"line": ln, "character": start_col},
                    "end": {"line": ln, "character": end_col},
                },
                "severity": 1,
                "source": "cadlc",
                "message": msg,
            })
        return diags

    def _publish_diags(self, uri: str, text: str):
        abs_path = _uri_to_path(uri)
        diags = self._index_document(abs_path, text)
        _lsp_send({
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": {"uri": uri, "diagnostics": diags},
        })

    def _format_symbol_hover(self, sym: Dict[str, object], name: str, only_pub: bool = False) -> Optional[str]:
        if name in sym.get("funcs", {}):
            sig, _, _, pub, doc = sym["funcs"][name]
            if only_pub and not pub:
                return None
            return f"```cadl\n{sig}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("structs", {}):
            sdecl, _, _, pub, doc = sym["structs"][name]
            if only_pub and not pub:
                return None
            pref = "pub " if pub else ""
            fs = "\n".join(f"    {fn}: {ft}," for fn, ft in sdecl.fields)
            return f"```cadl\n{pref}struct {sdecl.name} {{\n{fs}\n}}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("enums", {}):
            edecl, _, _, pub, doc = sym["enums"][name]
            if only_pub and not pub:
                return None
            pref = "pub " if pub else ""
            vs = ", ".join(edecl.variants)
            return f"```cadl\n{pref}enum {edecl.name} {{ {vs} }}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("traits", {}):
            tdecl, _, _, pub, doc = sym["traits"][name]
            if only_pub and not pub:
                return None
            pref = "pub " if pub else ""
            return f"```cadl\n{pref}trait {tdecl.name}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("consts", {}):
            sig, _, _, pub, doc = sym["consts"][name]
            if only_pub and not pub:
                return None
            return f"```cadl\n{sig}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("type_aliases", {}):
            sig, _, _, pub, doc = sym["type_aliases"][name]
            if only_pub and not pub:
                return None
            return f"```cadl\n{sig}\n```" + (f"\n\n{doc}" if doc else "")
        if name in sym.get("externs", {}):
            sig, _, _, _, doc = sym["externs"][name]
            return f"```cadl\n{sig}\n```" + (f"\n\n{doc}" if doc else "")
        return None

    def _find_symbol_location(self, sym: Dict[str, object], name: str, only_pub: bool = False) -> Optional[Dict[str, object]]:
        for bucket in ("funcs", "structs", "enums", "traits", "consts", "type_aliases", "externs"):
            if name in sym.get(bucket, {}):
                entry = sym[bucket][name]
                ln, fp, pub = entry[1], entry[2], entry[3]
                if only_pub and not pub:
                    continue
                ln0 = max(0, (ln or 1) - 1)
                return {
                    "uri": _path_to_uri(fp),
                    "range": {"start": {"line": ln0, "character": 0}, "end": {"line": ln0, "character": len(name)}},
                }
        return None

    def _completions(self, uri: str, line_idx: int, col_idx: int) -> List[Dict[str, object]]:
        abs_path = _uri_to_path(uri)
        text = self.docs.get(uri, "")
        _, prefix = _word_at(text, line_idx, col_idx)
        sym = self.symbols.get(abs_path, {})
        items: List[Dict[str, object]] = []

        # Dot completion: module alias, struct fields, impl methods, vec/map/Option/Result/pool/chan/Task/array methods
        m_dot = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.[A-Za-z0-9_]*$", prefix)
        if m_dot:
            obj_name = m_dot.group(1)
            # 1. Namespaced module dot-completion (`mod.`)
            if obj_name in sym.get("mod_aliases", {}):
                msym = self._get_or_load_module_symbols(sym["mod_aliases"][obj_name])
                for fn_name, (sig, _, _, pub, doc) in msym.get("funcs", {}).items():
                    if pub:
                        items.append({"label": fn_name, "kind": 3, "detail": sig, "documentation": doc})
                for s_name, (_, _, _, pub, doc) in msym.get("structs", {}).items():
                    if pub:
                        items.append({"label": s_name, "kind": 22, "detail": f"pub struct {s_name}", "documentation": doc})
                for e_name, (_, _, _, pub, doc) in msym.get("enums", {}).items():
                    if pub:
                        items.append({"label": e_name, "kind": 13, "detail": f"pub enum {e_name}", "documentation": doc})
                for c_name, (sig, _, _, pub, doc) in msym.get("consts", {}).items():
                    if pub:
                        items.append({"label": c_name, "kind": 21, "detail": sig, "documentation": doc})
                for t_name, (sig, _, _, pub, doc) in msym.get("type_aliases", {}).items():
                    if pub:
                        items.append({"label": t_name, "kind": 25, "detail": sig, "documentation": doc})
                return items

            vt = sym.get("vars", {}).get(obj_name, "")
            if vt.startswith("chan<"):
                for mn, detail in (
                    ("send", "send(val: T) -> bool"),
                    ("recv", "recv() -> Option<T>"),
                    ("try_recv", "try_recv() -> Option<T>"),
                    ("close", "close() -> void"),
                ):
                    items.append({"label": mn, "kind": 2, "detail": detail})
                return items
            if vt.startswith("Task<"):
                items.append({"label": "join", "kind": 2, "detail": "join() -> T"})
                return items
            if vt.startswith("["):
                items.append({"label": "len", "kind": 5, "detail": "len: i32 (fixed array length)"})
                return items
            if vt.startswith("vec<") or not vt:
                for mn, detail in (
                    ("push", "push(val: T) -> void"),
                    ("pop", "pop() -> T"),
                    ("len", "len: i32"),
                    ("cap", "cap: i32"),
                    ("clear", "clear() -> void"),
                    ("free", "free() -> void"),
                    ("filter", "filter(|x| bool) -> vec<T>"),
                    ("map", "map(|x| U) -> vec<U>"),
                    ("par_map", "par_map(|x| U) -> vec<U> (parallel work-stealing)"),
                    ("any", "any(|x| bool) -> bool"),
                    ("all", "all(|x| bool) -> bool"),
                    ("find", "find(|x| bool) -> Option<T>"),
                    ("count", "count(|x| bool) -> i32"),
                    ("fold", "fold(init, |acc, x| acc) -> A"),
                    ("for_each", "for_each(|x| { ... }) -> void"),
                    ("sort_by", "sort_by(|a, b| bool) -> void"),
                ):
                    items.append({"label": mn, "kind": 2 if "(" in detail else 5, "detail": detail})
            if vt.startswith("Option<") or vt.startswith("Result<") or not vt:
                for mn, detail in (
                    ("is_some", "is_some() -> bool"),
                    ("is_none", "is_none() -> bool"),
                    ("is_ok", "is_ok() -> bool"),
                    ("is_err", "is_err() -> bool"),
                    ("unwrap", "unwrap() -> T"),
                    ("unwrap_or", "unwrap_or(default: T) -> T"),
                    ("unwrap_err", "unwrap_err() -> E"),
                ):
                    items.append({"label": mn, "kind": 2, "detail": detail})
            if vt.startswith("map<"):
                for mn, detail in (
                    ("set", "set(k, v) -> void"),
                    ("get", "get(k) -> V"),
                    ("has", "has(k) -> bool"),
                    ("del", "del(k) -> bool"),
                    ("len", "len: i32"),
                    ("clear", "clear() -> void"),
                    ("free", "free() -> void"),
                ):
                    items.append({"label": mn, "kind": 2 if "(" in detail else 5, "detail": detail})
            if vt.startswith("pool<"):
                for mn, detail in (
                    ("spawn", "spawn() -> handle<T>"),
                    ("despawn", "despawn(h: handle<T>) -> void"),
                    ("alive", "alive(h: handle<T>) -> bool"),
                ):
                    items.append({"label": mn, "kind": 2, "detail": detail})
            if vt in sym.get("structs", {}):
                sdecl = sym["structs"][vt][0]
                for fn_name, ft in sdecl.fields:
                    items.append({"label": fn_name, "kind": 5, "detail": f"{fn_name}: {ft}"})
            for mn, sig, _, _, _, doc in sym.get("impl_methods", {}).get(vt, []):
                items.append({"label": mn, "kind": 2, "detail": sig, "documentation": doc})
            return items

        # Namespace / Enum / Associated fn completion after `::`
        m_ns = re.search(r"([A-Za-z_][A-Za-z0-9_]*)::[A-Za-z0-9_]*$", prefix)
        if m_ns:
            ns = m_ns.group(1)
            if ns in sym.get("enums", {}):
                edecl = sym["enums"][ns][0]
                for v in edecl.variants:
                    items.append({"label": v, "kind": 20, "detail": f"{ns}::{v}"})
            for mn, sig, _, _, _, doc in sym.get("impl_methods", {}).get(ns, []):
                items.append({"label": mn, "kind": 3, "detail": sig, "documentation": doc})
            if ns in BUILTIN_PACKAGES:
                src_p = BUILTIN_PACKAGES[ns]["source"]
                for fm in re.finditer(r"^\s*(?:pub\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*\s*\([^)]*\)(?:\s*->\s*[^\s{]+)?)", src_p, re.M):
                    fname = fm.group(1).split("(")[0].strip()
                    items.append({"label": fname, "kind": 3, "detail": f"fn {ns}::{fm.group(1).strip()}"})
            if ns == "Option":
                items.append({"label": "Some", "kind": 20, "detail": "Option<T>::Some(val)"})
                items.append({"label": "None", "kind": 20, "detail": "Option<T>::None"})
            if ns == "Result":
                items.append({"label": "Ok", "kind": 20, "detail": "Result<T, E>::Ok(val)"})
                items.append({"label": "Err", "kind": 20, "detail": "Result<T, E>::Err(err)"})
            return items

        # General scope completion
        for kw in sorted(KEYWORDS | {"from", "spawn", "chan"}):
            items.append({"label": kw, "kind": 14, "detail": "keyword"})
        for ty in ("i32", "i64", "f32", "f64", "bool", "str", "ptr", "void", "Self", "Option", "Result", "Task"):
            items.append({"label": ty, "kind": 25, "detail": "type"})
        for ctor in ("Some", "None", "Ok", "Err"):
            items.append({"label": ctor, "kind": 20, "detail": "Option/Result constructor"})
        for alias, mp in sym.get("mod_aliases", {}).items():
            items.append({"label": alias, "kind": 9, "detail": f"module ({os.path.basename(mp)})"})
        for local_name, (orig_name, mp) in sym.get("from_imports", {}).items():
            items.append({"label": local_name, "kind": 3, "detail": f"imported from {os.path.basename(mp)} ({orig_name})"})
        for fn_name, (sig, _, _, _, doc) in sym.get("funcs", {}).items():
            items.append({"label": fn_name, "kind": 3, "detail": sig, "documentation": doc})
        for s_name, (_, _, _, _, doc) in sym.get("structs", {}).items():
            items.append({"label": s_name, "kind": 22, "detail": f"struct {s_name}", "documentation": doc})
        for e_name, (_, _, _, _, doc) in sym.get("enums", {}).items():
            items.append({"label": e_name, "kind": 13, "detail": f"enum {e_name}", "documentation": doc})
        for t_name, (_, _, _, _, doc) in sym.get("traits", {}).items():
            items.append({"label": t_name, "kind": 8, "detail": f"trait {t_name}", "documentation": doc})
        for c_name, (sig, _, _, _, doc) in sym.get("consts", {}).items():
            items.append({"label": c_name, "kind": 21, "detail": sig, "documentation": doc})
        for ta_name, (sig, _, _, _, doc) in sym.get("type_aliases", {}).items():
            items.append({"label": ta_name, "kind": 25, "detail": sig, "documentation": doc})
        for ex_name, (sig, _, _, _, doc) in sym.get("externs", {}).items():
            items.append({"label": ex_name, "kind": 3, "detail": sig, "documentation": doc})
        for bname, (ptypes, rt) in BUILTIN_SIGS.items():
            if bname in _LSP_BUILTIN_DOCS:
                bsig, bdoc = _LSP_BUILTIN_DOCS[bname]
                items.append({"label": bname, "kind": 3, "detail": bsig, "documentation": bdoc})
            else:
                ps = "..." if ptypes is None else ", ".join(ptypes)
                items.append({"label": bname, "kind": 3, "detail": f"builtin fn {bname}({ps}) -> {rt}"})
        for pname, pinfo in BUILTIN_PACKAGES.items():
            items.append({"label": pname, "kind": 9, "detail": f"std package v{pinfo['version']}"})
        return items

    def _hover(self, uri: str, line_idx: int, col_idx: int) -> Optional[Dict[str, object]]:
        abs_path = _uri_to_path(uri)
        text = self.docs.get(uri, "")
        word, prefix = _word_at(text, line_idx, col_idx)
        if not word:
            return None
        sym = self.symbols.get(abs_path, {})
        doc: Optional[str] = None

        # 1. Qualified module member `mod.item`
        m_mod = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.[A-Za-z0-9_]*$", prefix)
        if m_mod and m_mod.group(1) in sym.get("mod_aliases", {}):
            msym = self._get_or_load_module_symbols(sym["mod_aliases"][m_mod.group(1)])
            doc = self._format_symbol_hover(msym, word, only_pub=True)

        # 2. Associated method `Type::method`
        if not doc:
            m_assoc = re.search(r"([A-Za-z_][A-Za-z0-9_]*)::[A-Za-z0-9_]*$", prefix)
            if m_assoc:
                tname = m_assoc.group(1)
                for mn, sig, _, _, _, mdoc in sym.get("impl_methods", {}).get(tname, []):
                    if mn == word:
                        doc = f"```cadl\n{sig}\n```" + (f"\n\n{mdoc}" if mdoc else "")
                        break

        # 3. Same-file declarations (with `///` docs)
        if not doc:
            doc = self._format_symbol_hover(sym, word, only_pub=False)

        # 4. Imported module alias or `from mod import item`
        if not doc and word in sym.get("mod_aliases", {}):
            mp = sym["mod_aliases"][word]
            doc = f"```cadl\nimport {word}\n```\nLocal module `{os.path.basename(mp)}`"
        if not doc and word in sym.get("from_imports", {}):
            orig_name, mp = sym["from_imports"][word]
            msym = self._get_or_load_module_symbols(mp)
            doc = self._format_symbol_hover(msym, orig_name, only_pub=True)
            if doc:
                doc += f"\n\n*Imported from `{os.path.basename(mp)}`*"

        # 5. Local variables
        if not doc and word in sym.get("vars", {}):
            doc = f"```cadl\nlet {word}: {sym['vars'][word]}\n```"

        # 6. Rich builtin docs
        if not doc and word in _LSP_BUILTIN_DOCS:
            bsig, bdoc = _LSP_BUILTIN_DOCS[word]
            doc = f"```cadl\nbuiltin fn {bsig}\n```\n\n{bdoc}"
        elif not doc and word in BUILTIN_SIGS:
            ptypes, rt = BUILTIN_SIGS[word]
            ps = "..." if ptypes is None else ", ".join(ptypes)
            doc = f"```cadl\nbuiltin fn {word}({ps}) -> {rt}\n```"
        elif not doc and word in ("Option", "Some", "None"):
            doc = "```cadl\nenum Option<T> { Some(T), None }\n```\nBuilt-in optional type supporting `.is_some()`, `.is_none()`, `.unwrap()`, `.unwrap_or(def)`, `match`, and `?`."
        elif not doc and word in ("Result", "Ok", "Err"):
            doc = "```cadl\nenum Result<T, E> { Ok(T), Err(E) }\n```\nBuilt-in error type supporting `.is_ok()`, `.is_err()`, `.unwrap()`, `.unwrap_or(def)`, `.unwrap_err()`, `match`, and `defer`-safe `?`."
        elif not doc and word == "Task":
            doc = "```cadl\nTask<T>\n```\nTyped handle returned by `spawn(...)`. Call `.join()` to block until the worker finishes and retrieve `T`."

        if not doc:
            return None
        return {"contents": {"kind": "markdown", "value": doc}}

    def _definition(self, uri: str, line_idx: int, col_idx: int) -> Optional[Dict[str, object]]:
        abs_path = _uri_to_path(uri)
        text = self.docs.get(uri, "")
        word, prefix = _word_at(text, line_idx, col_idx)
        if not word:
            return None
        sym = self.symbols.get(abs_path, {})

        # 1. Qualified `mod.item` -> jump directly to definition in `mod.cadl`
        m_mod = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.[A-Za-z0-9_]*$", prefix)
        if m_mod and m_mod.group(1) in sym.get("mod_aliases", {}):
            msym = self._get_or_load_module_symbols(sym["mod_aliases"][m_mod.group(1)])
            loc = self._find_symbol_location(msym, word, only_pub=True)
            if loc:
                return loc

        # 2. Associated method `Type::method`
        m_assoc = re.search(r"([A-Za-z_][A-Za-z0-9_]*)::[A-Za-z0-9_]*$", prefix)
        if m_assoc:
            for mn, _, ln, fp, _, _ in sym.get("impl_methods", {}).get(m_assoc.group(1), []):
                if mn == word:
                    ln0 = max(0, (ln or 1) - 1)
                    return {
                        "uri": _path_to_uri(fp),
                        "range": {"start": {"line": ln0, "character": 0}, "end": {"line": ln0, "character": len(word)}},
                    }

        # 3. Module alias itself -> jump to top of `mod.cadl`
        if word in sym.get("mod_aliases", {}):
            mp = sym["mod_aliases"][word]
            return {
                "uri": _path_to_uri(mp),
                "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 0}},
            }

        # 4. Same-file symbol
        loc = self._find_symbol_location(sym, word, only_pub=False)
        if loc:
            return loc

        # 5. Selective `from mod import a, b as c` -> jump to `orig_name` in `mod.cadl`
        if word in sym.get("from_imports", {}):
            orig_name, mp = sym["from_imports"][word]
            msym = self._get_or_load_module_symbols(mp)
            loc = self._find_symbol_location(msym, orig_name, only_pub=True)
            if loc:
                return loc

        # 6. Raw legacy `import "file.cadl"` fallback
        for mp in sym.get("raw_imports", []):
            msym = self._get_or_load_module_symbols(mp)
            loc = self._find_symbol_location(msym, word, only_pub=False)
            if loc:
                return loc

        # 7. Any impl method with matching name in current file
        for tname, mlist in sym.get("impl_methods", {}).items():
            for mn, _, ln, fp, _, _ in mlist:
                if mn == word:
                    ln0 = max(0, (ln or 1) - 1)
                    return {
                        "uri": _path_to_uri(fp),
                        "range": {"start": {"line": ln0, "character": 0}, "end": {"line": ln0, "character": len(word)}},
                    }
        return None

    def _document_symbols(self, uri: str) -> List[Dict[str, object]]:
        abs_path = _uri_to_path(uri)
        sym = self.symbols.get(abs_path, {})
        out: List[Dict[str, object]] = []
        def _mk(name: str, kind: int, ln: int, detail: str = "", children: Optional[List[Dict[str, object]]] = None):
            ln0 = max(0, (ln or 1) - 1)
            rng = {"start": {"line": ln0, "character": 0}, "end": {"line": ln0, "character": max(1, len(name))}}
            item: Dict[str, object] = {"name": name, "detail": detail, "kind": kind, "range": rng, "selectionRange": rng}
            if children:
                item["children"] = children
            return item
        for name, (sig, ln, _, _, _) in sym.get("consts", {}).items():
            out.append(_mk(name, 14, ln, sig))
        for name, (sig, ln, _, _, _) in sym.get("type_aliases", {}).items():
            out.append(_mk(name, 26, ln, sig))
        for name, (_, ln, _, _, _) in sym.get("structs", {}).items():
            kids = []
            for mn, sig, mln, _, _, _ in sym.get("impl_methods", {}).get(name, []):
                kids.append(_mk(mn, 6, mln, sig))
            out.append(_mk(name, 23, ln, f"struct {name}", kids or None))
        for name, (_, ln, _, _, _) in sym.get("enums", {}).items():
            out.append(_mk(name, 10, ln, f"enum {name}"))
        for name, (_, ln, _, _, _) in sym.get("traits", {}).items():
            out.append(_mk(name, 11, ln, f"trait {name}"))
        for name, (sig, ln, _, _, _) in sym.get("funcs", {}).items():
            out.append(_mk(name, 12, ln, sig))
        out.sort(key=lambda x: x["range"]["start"]["line"])
        return out

    def serve(self):
        # Ensure binary stdio on Windows so Content-Length framing is never corrupted by CRLF translation
        if os.name == "nt":
            try:
                import msvcrt
                msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
                msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
            except Exception:
                pass
        while self.running:
            msg = _lsp_read()
            if msg is None:
                break
            method = msg.get("method")
            msg_id = msg.get("id")
            params = msg.get("params") or {}

            if method == "initialize":
                _lsp_send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "capabilities": {
                            "textDocumentSync": 1,
                            "hoverProvider": True,
                            "definitionProvider": True,
                            "documentSymbolProvider": True,
                            "documentFormattingProvider": True,
                            "completionProvider": {"triggerCharacters": [".", ":"]},
                        },
                        "serverInfo": {"name": "cadlc-lsp", "version": "10.0.0"},
                    },
                })
            elif method == "initialized":
                pass
            elif method == "textDocument/didOpen":
                td = params.get("textDocument", {})
                uri = td.get("uri", "")
                text = td.get("text", "")
                self.docs[uri] = text
                self._publish_diags(uri, text)
            elif method == "textDocument/didChange":
                td = params.get("textDocument", {})
                uri = td.get("uri", "")
                changes = params.get("contentChanges", [])
                if changes:
                    text = changes[-1].get("text", "")
                    self.docs[uri] = text
                    self._publish_diags(uri, text)
            elif method == "textDocument/didSave":
                td = params.get("textDocument", {})
                uri = td.get("uri", "")
                text = params.get("text")
                if text is None:
                    text = self.docs.get(uri, "")
                else:
                    self.docs[uri] = text
                self._publish_diags(uri, text)
            elif method == "textDocument/didClose":
                td = params.get("textDocument", {})
                uri = td.get("uri", "")
                self.docs.pop(uri, None)
                _lsp_send({
                    "jsonrpc": "2.0",
                    "method": "textDocument/publishDiagnostics",
                    "params": {"uri": uri, "diagnostics": []},
                })
            elif method == "textDocument/completion":
                td = params.get("textDocument", {})
                pos = params.get("position", {})
                items = self._completions(td.get("uri", ""), pos.get("line", 0), pos.get("character", 0))
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": {"isIncomplete": False, "items": items}})
            elif method == "textDocument/hover":
                td = params.get("textDocument", {})
                pos = params.get("position", {})
                res = self._hover(td.get("uri", ""), pos.get("line", 0), pos.get("character", 0))
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": res})
            elif method == "textDocument/definition":
                td = params.get("textDocument", {})
                pos = params.get("position", {})
                res = self._definition(td.get("uri", ""), pos.get("line", 0), pos.get("character", 0))
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": res})
            elif method == "textDocument/documentSymbol":
                td = params.get("textDocument", {})
                res = self._document_symbols(td.get("uri", ""))
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": res})
            elif method == "textDocument/formatting":
                td = params.get("textDocument", {})
                uri = td.get("uri", "")
                text = self.docs.get(uri, "")
                formatted = format_cadl_source(text)
                nlines = len(text.splitlines())
                _lsp_send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": [{
                        "range": {"start": {"line": 0, "character": 0}, "end": {"line": nlines + 1, "character": 0}},
                        "newText": formatted,
                    }],
                })
            elif method == "shutdown":
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": None})
            elif method == "exit":
                self.running = False
                break
            elif msg_id is not None:
                _lsp_send({"jsonrpc": "2.0", "id": msg_id, "result": None})


def cmd_lsp():
    CadlLspServer().serve()


def print_usage():
    print("cadlc 10.0.0 - CADL compiler")
    print("Usage:")
    print("  cadlc init    [project] [--force]                  Create cadl.toml project")
    print("  cadlc new     <project> [--force]                  Create 2D arcade game project")
    print("  cadlc add     <pkg> [--path <dir> | --git <url>]   Add package to cadl.toml & cadl.lock")
    print("  cadlc remove  <pkg>                                Remove package from project")
    print("  cadlc install                                      Install/sync all cadl.toml dependencies")
    print("  cadlc run     [file.cadl] [--debug] [--no-cache] [--target wasm] [-- args...]")
    print("  cadlc build   [file.cadl] [-o out] [--shared] [--target wasm] [--debug] [--sanitize] [--no-cache] [--no-console] [-l<lib>...]")
    print("  cadlc bench   [file_or_dir] [--filter <name>] [--samples <n>] [--time <ms>] [--json <out>]")
    print("  cadlc clean                                        Remove incremental target/cache/ artifacts")
    print("  cadlc check   [file.cadl]                          Fast static type-check")
    print("  cadlc test    [dir_or_file]                        Run native test_*.cadl suite")
    print("  cadlc fmt     [file_or_dir...] [--check]           Auto-format .cadl files")
    print("  cadlc doc     [file_or_dir] [-o out.md|out.html]   Generate API docs from /// comments")
    print("  cadlc watch   [file_or_dir] [--hot [--host h.cadl]] [--debug] [--test]  Auto-rebuild or live hot-reload")
    print("  cadlc doctor                                       Check compiler & toolchain health")
    print("  cadlc lsp                                          Start LSP language server (stdio)")
    print("  cadlc emit    <file.cadl> [--debug]                Print generated C99 code")


def _extract_doc_items(file_path: str) -> List[Dict[str, str]]:
    with open(file_path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()
    items: List[Dict[str, str]] = []
    doc_buf: List[str] = []
    decl_re = re.compile(r'^\s*(?:pub\s+)?(fn|struct|enum|interface|trait|type|const|impl)\s+(.+?)(?:\s*\{|$)')
    for lineno, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if stripped.startswith("///"):
            doc_buf.append(stripped[3:].strip())
            continue
        if stripped == "" or stripped.startswith("@"):
            continue
        m = decl_re.match(raw)
        if m:
            kind = m.group(1)
            sig = m.group(2).strip().rstrip("{").strip()
            items.append({
                "kind": kind,
                "sig": sig,
                "doc": "\n".join(doc_buf),
                "line": str(lineno),
            })
        doc_buf = []
    return items


def cmd_doc(args: List[str]):
    out_path: Optional[str] = None
    targets: List[str] = []
    i = 0
    while i < len(args):
        if args[i] in ("-o", "--out") and i + 1 < len(args):
            out_path = args[i + 1]
            i += 2
        else:
            targets.append(args[i])
            i += 1
    root = targets[0] if targets else "."
    files: List[str] = []
    if os.path.isfile(root):
        files = [root]
    elif os.path.isdir(root):
        for dp, _, fns in os.walk(root):
            if "target" in dp.split(os.sep):
                continue
            for fn in sorted(fns):
                if fn.endswith(".cadl"):
                    files.append(os.path.join(dp, fn))
    else:
        print(f"cadlc doc error: path not found: {root}", file=sys.stderr)
        sys.exit(1)

    if not files:
        print(f"cadlc doc: no .cadl files found in {root}")
        return

    is_html = bool(out_path and out_path.lower().endswith(".html"))
    if is_html:
        import html as _html
        parts = [
            "<!doctype html><html><head><meta charset='utf-8'><title>CADL API Docs</title>",
            "<style>body{font-family:system-ui,-apple-system,sans-serif;max-width:920px;margin:2rem auto;padding:0 1.25rem;background:#0f172a;color:#e2e8f0;line-height:1.6}h1,h2{color:#38bdf8}code,pre{font-family:ui-monospace,Consolas,monospace;background:#1e293b;padding:.15rem .4rem;border-radius:4px}.card{background:#1e293b;border:1px solid #334155;border-radius:8px;padding:.9rem 1.1rem;margin:.8rem 0}.badge{display:inline-block;font-size:.75rem;font-weight:700;text-transform:uppercase;padding:.1rem .45rem;border-radius:4px;background:#0284c7;color:#fff;margin-right:.5rem}.doc{color:#cbd5e1;margin-top:.45rem;white-space:pre-wrap}</style>",
            "</head><body><h1>CADL API Documentation</h1>",
        ]
        for fp in files:
            items = _extract_doc_items(fp)
            if not items:
                continue
            parts.append(f"<h2>{_html.escape(fp)}</h2>")
            for it in items:
                parts.append(
                    f"<div class='card'><span class='badge'>{_html.escape(it['kind'])}</span>"
                    f"<code>{_html.escape(it['sig'])}</code>"
                    + (f"<div class='doc'>{_html.escape(it['doc'])}</div>" if it["doc"] else "")
                    + "</div>"
                )
        parts.append("</body></html>")
        output = "\n".join(parts)
    else:
        parts = ["# CADL API Documentation", ""]
        for fp in files:
            items = _extract_doc_items(fp)
            if not items:
                continue
            parts.append(f"## `{fp}`")
            parts.append("")
            for it in items:
                parts.append(f"- **`{it['kind']} {it['sig']}`** *(line {it['line']})*")
                if it["doc"]:
                    for dl in it["doc"].splitlines():
                        parts.append(f"  {dl}")
            parts.append("")
        output = "\n".join(parts)

    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(output)
        print(f"[cadlc doc] Wrote {out_path} ({len(files)} file(s) scanned)")
    else:
        print(output)


def _cadlc_self_cmd() -> List[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, os.path.abspath(__file__)]


def cmd_watch(args: List[str]):
    hot_mode = "--hot" in args
    run_tests = "--test" in args
    debug_flag = "--debug" in args
    host_file: Optional[str] = None
    hot_out: Optional[str] = None
    targets: List[str] = []
    ai = 0
    while ai < len(args):
        if args[ai] in ("--hot", "--test", "--debug"):
            ai += 1
        elif args[ai] == "--host" and ai + 1 < len(args):
            host_file = args[ai + 1]
            ai += 2
        elif args[ai] in ("--out", "-o") and ai + 1 < len(args):
            hot_out = args[ai + 1]
            ai += 2
        elif not args[ai].startswith("-"):
            targets.append(args[ai])
            ai += 1
        else:
            ai += 1
    target = targets[0] if targets else "."

    if hot_mode:
        if not os.path.isfile(target):
            print(f"Error: 'cadlc watch --hot' requires a .cadl module file, got '{target}'", file=sys.stderr)
            sys.exit(1)
        abs_target = os.path.abspath(target)
        base_dir = os.path.dirname(abs_target) or "."
        stem = os.path.splitext(os.path.basename(abs_target))[0]
        if hot_out:
            lib_out = os.path.abspath(hot_out)
        else:
            lib_name = f"{stem}.dll" if os.name == "nt" else f"lib{stem}.so"
            lib_out = os.path.join(base_dir, lib_name)

        def collect_hot_files() -> Dict[str, float]:
            snap: Dict[str, float] = {}
            if os.path.isfile(abs_target):
                snap[abs_target] = os.path.getmtime(abs_target)
            for fn in os.listdir(base_dir):
                if fn.endswith((".cadl", ".h", ".c")):
                    p = os.path.join(base_dir, fn)
                    if os.path.isfile(p) and (host_file is None or os.path.abspath(p) != os.path.abspath(host_file)):
                        snap[p] = os.path.getmtime(p)
            return snap

        rev = [0]
        def rebuild_hot() -> bool:
            ts = time.strftime("%H:%M:%S")
            t0_h = time.perf_counter()
            sub = _cadlc_self_cmd() + ["build", abs_target, "--shared", "-o", lib_out]
            if debug_flag:
                sub.append("--debug")
            res = subprocess.run(sub, capture_output=True, text=True)
            dt_ms = (time.perf_counter() - t0_h) * 1000.0
            if res.returncode != 0:
                print(f"\n[cadlc hot {ts}] Build error:\n{res.stderr}", file=sys.stderr)
                return False
            rev[0] += 1
            print(f"[cadlc hot {ts}] Hot-built {os.path.basename(lib_out)} (v{rev[0]}) in {dt_ms:.1f} ms", flush=True)
            return True

        print(f"[cadlc hot] Watching {target} -> {os.path.basename(lib_out)} (Ctrl+C to stop)...", flush=True)
        prev = collect_hot_files()
        if not rebuild_hot():
            sys.exit(1)

        host_proc = None
        if host_file:
            print(f"[cadlc hot] Launching live host: {host_file}...", flush=True)
            host_cmd = _cadlc_self_cmd() + ["run", os.path.abspath(host_file)]
            if debug_flag:
                host_cmd.append("--debug")
            host_proc = subprocess.Popen(host_cmd, cwd=base_dir)

        try:
            while True:
                time.sleep(0.25)
                if host_proc is not None and host_proc.poll() is not None:
                    print(f"[cadlc hot] Host exited (code {host_proc.returncode}).")
                    break
                cur = collect_hot_files()
                if cur != prev:
                    prev = cur
                    rebuild_hot()
        except KeyboardInterrupt:
            print("\n[cadlc hot] Stopped.")
        finally:
            if host_proc is not None and host_proc.poll() is None:
                host_proc.terminate()
        return

    def collect_files() -> Dict[str, float]:
        snap: Dict[str, float] = {}
        if os.path.isfile(target):
            base_dir = os.path.dirname(os.path.abspath(target)) or "."
            snap[os.path.abspath(target)] = os.path.getmtime(target)
            for fn in os.listdir(base_dir):
                if fn.endswith(".cadl"):
                    p = os.path.join(base_dir, fn)
                    if os.path.isfile(p):
                        snap[p] = os.path.getmtime(p)
        elif os.path.isdir(target):
            for dp, _, fns in os.walk(target):
                if "target" in dp.split(os.sep):
                    continue
                for fn in fns:
                    if fn.endswith(".cadl"):
                        p = os.path.join(dp, fn)
                        snap[p] = os.path.getmtime(p)
        return snap

    def trigger():
        ts = time.strftime("%H:%M:%S")
        mode = "test" if run_tests else ("run --debug" if debug_flag else "run")
        print(f"\n[cadlc watch {ts}] Running `cadlc {mode} {target}`...")
        sub = _cadlc_self_cmd()
        if run_tests:
            sub += ["test", target]
        else:
            sub += ["run", target]
            if debug_flag:
                sub.append("--debug")
        subprocess.run(sub)

    print(f"[cadlc watch] Watching {target} (Ctrl+C to stop)...")
    prev = collect_files()
    trigger()
    try:
        while True:
            time.sleep(0.35)
            cur = collect_files()
            if cur != prev:
                prev = cur
                trigger()
    except KeyboardInterrupt:
        print("\n[cadlc watch] Stopped.")


def main():
    valid_cmds = ("init", "new", "add", "remove", "install", "run", "build", "bench", "clean", "check", "test", "fmt", "doc", "watch", "doctor", "lsp", "emit")
    if len(sys.argv) < 2 or sys.argv[1] not in valid_cmds:
        print_usage()
        sys.exit(1)

    cmd = sys.argv[1]
    rest = sys.argv[2:]

    if cmd == "doctor":
        cmd_doctor()
        return

    if cmd == "clean":
        cmd_clean()
        return

    if cmd == "bench":
        cmd_bench(rest)
        return

    if cmd == "lsp":
        cmd_lsp()
        return

    if cmd == "init":
        force = "--force" in rest
        names = [a for a in rest if a != "--force"]
        cmd_init(names[0] if names else None, force=force)
        return

    if cmd == "new":
        if not rest:
            print_usage()
            sys.exit(1)
        cmd_new(rest[0], force=("--force" in rest[1:]))
        return

    if cmd == "fmt":
        check_only = "--check" in rest
        targets = [a for a in rest if a != "--check"]
        cmd_fmt(targets, check_only=check_only)
        return

    if cmd == "doc":
        cmd_doc(rest)
        return

    if cmd == "watch":
        cmd_watch(rest)
        return

    if cmd == "add":
        cmd_add(rest)
        return

    if cmd == "remove":
        cmd_remove(rest)
        return

    if cmd == "install":
        cmd_install()
        return

    if cmd == "test":
        cmd_test(rest[0] if rest else None)
        return

    # Split optional `-- <prog args>` for `cadlc run`
    prog_args: List[str] = []
    if "--" in rest:
        dd = rest.index("--")
        prog_args = rest[dd + 1:]
        rest = rest[:dd]

    # Resolve entry file & defaults from cadl.toml when omitted
    entry: Optional[str] = None
    manifest_cfg: Dict[str, object] = {}
    if rest and not rest[0].startswith("-"):
        entry = rest[0]
        extra = rest[1:]
    else:
        extra = rest
        mf = _find_manifest()
        if mf:
            manifest_cfg = _parse_cadl_toml(mf)
            pkg = manifest_cfg.get("package", {})
            entry = pkg.get("entry", "src/main.cadl")
        else:
            print(f"Error: no .cadl file specified and no cadl.toml found in current directory.", file=sys.stderr)
            print_usage()
            sys.exit(1)

    build_cfg = manifest_cfg.get("build", {}) if isinstance(manifest_cfg, dict) else {}
    pkg_cfg = manifest_cfg.get("package", {}) if isinstance(manifest_cfg, dict) else {}
    out_flag = None
    no_console = bool(build_cfg.get("no_console", False))
    debug_mode = bool(build_cfg.get("debug", False))
    sanitize_mode = False
    use_cache = True
    shared_mode = False
    target_arch = "native"
    extra_libs: List[str] = list(build_cfg.get("libs", []))
    i = 0
    while i < len(extra):
        if extra[i] == "-o" and i + 1 < len(extra):
            out_flag = extra[i + 1]
            i += 2
        elif extra[i] == "--target" and i + 1 < len(extra):
            target_arch = extra[i + 1].lower()
            if target_arch not in ("native", "wasm", "wasm32"):
                print(f"Unknown target '{target_arch}' (supported: native, wasm)", file=sys.stderr)
                sys.exit(1)
            i += 2
        elif extra[i] == "--no-cache":
            use_cache = False
            i += 1
        elif extra[i] == "--no-console":
            no_console = True
            i += 1
        elif extra[i] == "--shared":
            shared_mode = True
            i += 1
        elif extra[i] == "--debug":
            debug_mode = True
            i += 1
        elif extra[i] == "--sanitize":
            debug_mode = True
            sanitize_mode = True
            i += 1
        elif extra[i].startswith("-l") or extra[i].startswith("-L"):
            extra_libs.append(extra[i])
            i += 1
        else:
            print(f"Unknown option: {extra[i]}", file=sys.stderr)
            sys.exit(1)

    source_map: Dict[str, List[str]] = {}
    t0 = time.perf_counter()
    try:
        enums, structs, externs, funcs, traits, impls, source_map = load_program(entry)
        TypeChecker(enums, structs, externs, funcs, traits, impls).check_program(require_main=not shared_mode)
        codegen = CCodegen(enums, structs, externs, funcs, traits, impls, debug=debug_mode, shared=shared_mode)
        c_code = codegen.generate()
        uses_openmp = codegen.uses_openmp
    except CadlError as err:
        print(format_error(err, source_map), file=sys.stderr)
        sys.exit(1)
    frontend_ms = (time.perf_counter() - t0) * 1000.0

    if cmd == "check":
        print(
            f"[cadlc] ok: {len(source_map)} file(s), "
            f"{len(enums)} enum(s), {len(structs)} struct(s), "
            f"{len(externs)} extern(s), {len(funcs)} fn(s) in {frontend_ms:.2f} ms"
        )
        return

    if cmd == "emit":
        print(c_code)
        return

    if target_arch in ("wasm", "wasm32"):
        stem = os.path.splitext(os.path.basename(entry))[0]
        if out_flag:
            wasm_out = os.path.abspath(out_flag)
        elif manifest_cfg:
            os.makedirs("target", exist_ok=True)
            pname = pkg_cfg.get("name", stem)
            wasm_out = os.path.abspath(os.path.join("target", f"{pname}.wasm"))
        else:
            wasm_out = os.path.abspath(f"{stem}.wasm")
        compile_wasm(funcs, c_code, wasm_out, frontend_ms, len(source_map), run_after=(cmd == "run"))
        return

    stem = pkg_cfg.get("name", os.path.splitext(os.path.basename(entry))[0]) if manifest_cfg else os.path.splitext(os.path.basename(entry))[0]

    if cmd == "build":
        if out_flag:
            out_path = os.path.abspath(out_flag)
        elif shared_mode:
            default_out = f"{stem}.dll" if os.name == "nt" else f"lib{stem}.so"
            out_path = os.path.abspath(os.path.join("target", default_out) if manifest_cfg else default_out)
            if manifest_cfg:
                os.makedirs("target", exist_ok=True)
        elif manifest_cfg:
            os.makedirs("target", exist_ok=True)
            default_out = f"{stem}.exe" if os.name == "nt" else stem
            out_path = os.path.abspath(os.path.join("target", default_out))
        else:
            default_out = f"{stem}.exe" if os.name == "nt" else stem
            out_path = os.path.abspath(out_flag or default_out)
        _, cc_ms, cache_hit, shash, obj_reused, obj_total = compile_incremental_cached(
            codegen, c_code, stem, out_bin=out_path, no_console=no_console, use_openmp=uses_openmp,
            extra_libs=extra_libs, debug=debug_mode, sanitize=sanitize_mode,
            use_cache=use_cache, entry_path=entry, shared=shared_mode,
        )
        size_kb = os.path.getsize(out_path) / 1024.0
        mode_tag = (" [shared]" if shared_mode else "") + (" [debug]" if debug_mode else "")
        obj_note = f", obj {obj_reused}/{obj_total} reused" if (use_cache and obj_total > 0 and not cache_hit) else ""
        build_note = f"cache hit ({shash}) 0.0 ms" if cache_hit else (f"native build in {cc_ms:.1f} ms (cached {shash}{obj_note})" if use_cache else f"native build in {cc_ms:.1f} ms")
        print(f"[cadlc] Built {out_path} ({size_kb:.1f} KB){mode_tag}")
        print(f"             checked {len(source_map)} file(s) in {frontend_ms:.2f} ms | {build_note}")
        return

    mode_tag = " [debug]" if debug_mode else ""
    if use_cache:
        bin_path, cc_ms, cache_hit, shash, obj_reused, obj_total = compile_incremental_cached(
            codegen, c_code, stem, out_bin=None, use_openmp=uses_openmp, extra_libs=extra_libs,
            debug=debug_mode, sanitize=sanitize_mode, use_cache=True, entry_path=entry,
        )
        obj_note = f", obj {obj_reused}/{obj_total} reused" if (obj_total > 0 and not cache_hit) else ""
        build_note = f"cache hit ({shash}) 0.0 ms" if cache_hit else f"native build in {cc_ms:.1f} ms (cached {shash}{obj_note})"
        print(f"[cadlc]{mode_tag} checked {len(source_map)} file(s) in {frontend_ms:.2f} ms | {build_note}", flush=True)
        print("-" * 62, flush=True)
        try:
            res = subprocess.run([bin_path] + prog_args)
        except KeyboardInterrupt:
            print("\n[cadlc] Stopped by user.")
            return
        if res.returncode != 0:
            if res.returncode != 1:
                print(f"[cadlc] Program exited with code {res.returncode} (0x{res.returncode & 0xFFFFFFFF:08X})", file=sys.stderr)
            sys.exit(res.returncode)
    else:
        with tempfile.TemporaryDirectory(prefix="cadl_run_") as tmp:
            bin_path = os.path.join(tmp, "out_bin.exe" if os.name == "nt" else "out_bin")
            cc_ms = compile_native(c_code, bin_path, use_openmp=uses_openmp, extra_libs=extra_libs, debug=debug_mode, sanitize=sanitize_mode)
            print(f"[cadlc]{mode_tag} checked {len(source_map)} file(s) in {frontend_ms:.2f} ms | native build in {cc_ms:.1f} ms", flush=True)
            print("-" * 62, flush=True)
            try:
                res = subprocess.run([bin_path] + prog_args)
            except KeyboardInterrupt:
                print("\n[cadlc] Stopped by user.")
                return
            if res.returncode != 0:
                if res.returncode != 1:
                    print(f"[cadlc] Program exited with code {res.returncode} (0x{res.returncode & 0xFFFFFFFF:08X})", file=sys.stderr)
                sys.exit(res.returncode)


if __name__ == "__main__":
    main()