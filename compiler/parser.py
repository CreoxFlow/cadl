"""CADL Recursive-Descent Parser."""
import re
from typing import List, Optional, Tuple

from .ast import *
from .errors import CadlError
from .lexer import Token, lex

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

    _TOKEN_NAMES = {
        "SEMI": "';'", "COLON": "':'", "COMMA": "','", "DOT": "'.'",
        "LPAREN": "'('", "RPAREN": "')'", "LBRACE": "'{'", "RBRACE": "'}'",
        "LBRACK": "'['", "RBRACK": "']'", "EQ": "'='", "ARROW": "'->'",
        "FATARROW": "'=>'", "COLON2": "'::'", "IDENT": "identifier",
        "INT": "integer literal", "FLOAT": "float literal", "STRING": "string literal",
        "EOF": "end of file",
    }

    def _prev(self) -> Optional[Token]:
        return self.tokens[self.pos - 1] if self.pos > 0 else None

    def _span(self, node, start_tok: Token, end_tok: Optional[Token] = None):
        node.col = start_tok.col
        if end_tok is not None and end_tok.line == start_tok.line:
            node.end_col = max(start_tok.end_col, end_tok.end_col)
        else:
            node.end_col = start_tok.end_col
        return node

    def expect(self, kind: str, hint: str = "") -> Token:
        tok = self.peek()
        if tok.kind != kind:
            exp_name = self._TOKEN_NAMES.get(kind, f"'{kind.lower()}'")
            got_name = "end of file" if tok.kind == "EOF" else f"{tok.value!r}"
            err_line = tok.line
            err_col = tok.col
            err_end = tok.end_col
            lbl = f"expected {exp_name} here"
            auto_hint = hint
            if kind == "SEMI":
                prev = self._prev()
                if prev is not None and prev.line < tok.line:
                    err_line = prev.line
                    err_col = prev.end_col
                    err_end = prev.end_col + 1
                if not auto_hint:
                    auto_hint = "Add ';' to terminate the previous statement."
                lbl = "expected ';' here"
            elif kind == "RBRACE" and not auto_hint:
                auto_hint = "Check for a missing closing '}' or an extra '{' earlier in this block."
            elif kind == "RPAREN" and not auto_hint:
                auto_hint = "Check for a missing closing ')' or missing ',' between arguments."
            elif kind == "RBRACK" and not auto_hint:
                auto_hint = "Check for a missing closing ']' in this array or index expression."
            elif kind == "COLON" and tok.kind == "EQ" and not auto_hint:
                auto_hint = "Use ':' for type annotations and struct fields (e.g. 'x: i32'), not '='."
            elif kind == "EQ" and tok.kind == "COLON" and not auto_hint:
                auto_hint = "Use '=' to assign or initialize a value (e.g. 'let x = 1;')."
            elif kind == "IDENT" and tok.kind != "EOF" and not auto_hint:
                auto_hint = f"{tok.value!r} is a reserved keyword and cannot be used as an identifier here."
            raise CadlError(
                f"Expected {exp_name}, found {got_name}",
                tok.filename, err_line, auto_hint,
                code="E0011", col=err_col, end_col=err_end, label=lbl,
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
                    ntok = self.peek()
                    raise CadlError(
                        f"'pub' can only precede fn, struct, enum, const, type, or trait/interface, found {ntok.value!r}",
                        pub_tok.filename, pub_tok.line,
                        "Remove 'pub' here or place it before a valid top-level declaration.",
                        code="E0012", col=pub_tok.col, end_col=ntok.end_col if ntok.line == pub_tok.line else pub_tok.end_col,
                        label="invalid 'pub' placement",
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
                top_hints = {
                    "def": "Use 'fn' to declare functions in CADL, e.g. 'fn foo() -> i32 { ... }'.",
                    "function": "Use 'fn' to declare functions in CADL, e.g. 'fn foo() -> i32 { ... }'.",
                    "class": "Use 'struct' + 'impl' blocks instead of 'class' in CADL.",
                    "public": "Use 'pub' instead of 'public' in CADL.",
                    "var": "Top-level constants use 'const NAME: Type = value;'; local variables use 'let' inside a function.",
                    "let": "Statements like 'let' must be inside a function body (e.g. 'fn main() -> i32 { ... }').",
                    "int": "Use 'fn main() -> i32 { ... }' — CADL uses 'fn' and 'i32' instead of C's 'int'.",
                    "void": "Use 'fn foo() { ... }' — CADL functions default to void without a leading 'void'.",
                }
                hint = top_hints.get(tok.value, "Top-level items must start with 'fn', 'struct', 'enum', 'trait', 'impl', 'const', 'type', 'extern', 'import', 'use', or 'pub'.")
                raise CadlError(
                    f"Unexpected token {tok.value!r} at top level",
                    tok.filename, tok.line, hint,
                    code="E0010", col=tok.col, end_col=tok.end_col,
                    label="expected a top-level declaration here",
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
            raise CadlError(f"Expected module name after 'import', found {t.value!r}", t.filename, t.line, "Write e.g. 'import math;' or 'import \"utils.cadl\";'.", code="E0011", col=t.col, end_col=t.end_col, label="expected module name")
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
            raise CadlError(f"Expected module name after 'from', found {t.value!r}", t.filename, t.line, "Write e.g. 'from math import clamp;'.", code="E0011", col=t.col, end_col=t.end_col, label="expected module name")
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
            raise CadlError("Expected at least one item in 'from ... import ...'", tok.filename, tok.line, "List one or more exported names, e.g. 'from math import clamp, lerp;'.", code="E0011", col=tok.col, end_col=tok.end_col, label="empty import list")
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
                raise CadlError(f"Fixed-size array length must be > 0, got {arr_n}", n_tok.filename, n_tok.line, "Use a positive integer length (e.g. '[i32; 4]') or 'vec<T>' for a dynamic array.", code="E0003", col=n_tok.col, end_col=n_tok.end_col, label="must be > 0")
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
        if self.match("POOL") or (self.peek().kind == "IDENT" and self.peek().value == "Pool" and self.peek(1).kind == "LT"):
            if self.peek().kind == "IDENT" and self.peek().value == "Pool":
                self.advance()
            self.expect("LT")
            inner, _ = self.parse_type()
            self._expect_gt()
            return f"pool<{inner}>", False
        if self.match("HANDLE") or (self.peek().kind == "IDENT" and self.peek().value == "Handle" and self.peek(1).kind == "LT"):
            if self.peek().kind == "IDENT" and self.peek().value == "Handle":
                self.advance()
            self.expect("LT")
            inner, _ = self.parse_type()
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
                    f"Move '{pname}' before parameters with defaults, or give '{pname}' a default value.",
                    code="E0012", col=tok_err.col, end_col=tok_err.end_col, label="required parameter after default",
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
                    raise CadlError("Positional argument cannot follow a named argument", tok_err.filename, tok_err.line, "Place all positional arguments before named 'param: value' arguments.", code="E0012", col=tok_err.col, end_col=tok_err.end_col, label="positional argument after named argument")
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
                f"Place '{lbl_tok.value}:' directly before a 'for' or 'while' loop.",
                code="E0012", col=lbl_tok.col, end_col=lbl_tok.end_col, label="label not attached to a loop",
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
            return BreakStmt(tok.filename, tok.line, label=lbl, col=tok.col, end_col=tok.end_col)
        if kind == "CONTINUE":
            self.advance()
            lbl = self.advance().value[1:] if self.peek().kind == "LABEL" else None
            return ContinueStmt(tok.filename, tok.line, label=lbl, col=tok.col, end_col=tok.end_col)

        expr = self.parse_expr()
        if self.peek().kind in ("EQ", "PLUSEQ", "MINUSEQ", "STAREQ", "SLASHEQ", "AMPEQ", "PIPEEQ", "CARETEQ", "SHLEQ", "SHREQ"):
            op_tok = self.advance()
            rhs = self.parse_expr()
            return AssignStmt(expr, op_tok.value, rhs, op_tok.filename, op_tok.line, col=op_tok.col, end_col=op_tok.end_col)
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
                raise CadlError("Tuple destructuring requires at least 2 bindings, e.g. 'let (a, b) = ...'", tok.filename, tok.line, "Use 'let a = ...;' for a single binding or add a second name.", code="E0012", col=tok.col, end_col=tok.end_col, label="expected at least 2 bindings")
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
        return LetStmt(name, type_name, expr, tok.filename, tok.line, col=tok.col, end_col=tok.end_col)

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
                raise CadlError("Indexed 'for i, v in ...' is for collections, not integer ranges", tok.filename, tok.line, "Use 'for i in 0..n' for integer ranges, or iterate over a vec/array with 'for i, v in items'.", code="E0012", col=tok.col, end_col=tok.end_col, label="indexed loop on range")
            end = self.parse_expr()
            body = self.parse_block()
            return ForRangeStmt(var, start, end, body, tok.filename, tok.line, parallel=is_parallel, inclusive=True)
        if self.match("DOTDOT"):
            if idx_var is not None:
                raise CadlError("Indexed 'for i, v in ...' is for collections, not integer ranges", tok.filename, tok.line, "Use 'for i in 0..n' for integer ranges, or iterate over a vec/array with 'for i, v in items'.", code="E0012", col=tok.col, end_col=tok.end_col, label="indexed loop on range")
            end = self.parse_expr()
            body = self.parse_block()
            return ForRangeStmt(var, start, end, body, tok.filename, tok.line, parallel=is_parallel, inclusive=False)
        if is_parallel:
            raise CadlError("'parallel_for' requires a range 'start..end' or 'start..=end'", tok.filename, tok.line, "Write e.g. 'parallel_for i in 0..n { ... }'.", code="E0012", col=tok.col, end_col=tok.end_col, label="expected integer range")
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
            return UnaryOp("-", lit, tok.filename, tok.line, col=tok.col, end_col=tok.end_col)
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
            expr = BinOp(op.value, expr, self.parse_and(), op.filename, op.line, col=op.col, end_col=op.end_col)
        return expr

    def parse_and(self):
        expr = self.parse_bitor()
        while self.peek().kind == "ANDAND":
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_bitor(), op.filename, op.line, col=op.col, end_col=op.end_col)
        return expr

    def parse_bitor(self):
        expr = self.parse_bitxor()
        while self.peek().kind == "PIPE":
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_bitxor(), op.filename, op.line, col=op.col, end_col=op.end_col)
        return expr

    def parse_bitxor(self):
        expr = self.parse_bitand()
        while self.peek().kind == "CARET":
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_bitand(), op.filename, op.line, col=op.col, end_col=op.end_col)
        return expr

    def parse_bitand(self):
        expr = self.parse_comparison()
        while self.peek().kind == "AMP":
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_comparison(), op.filename, op.line, col=op.col, end_col=op.end_col)
        return expr

    def parse_comparison(self):
        expr = self.parse_shift()
        while self.peek().kind in ("EQEQ", "NEQ", "LT", "LTE", "GT", "GTE"):
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_shift(), op.filename, op.line, col=op.col, end_col=op.end_col)
        return expr

    def parse_shift(self):
        expr = self.parse_term()
        while self.peek().kind in ("SHL", "SHR"):
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_term(), op.filename, op.line, col=op.col, end_col=op.end_col)
        return expr

    def parse_term(self):
        expr = self.parse_factor()
        while self.peek().kind in ("PLUS", "MINUS"):
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_factor(), op.filename, op.line, col=op.col, end_col=op.end_col)
        return expr

    def parse_factor(self):
        expr = self.parse_unary()
        while self.peek().kind in ("STAR", "SLASH", "PERCENT"):
            op = self.advance()
            expr = BinOp(op.value, expr, self.parse_unary(), op.filename, op.line, col=op.col, end_col=op.end_col)
        return expr

    def parse_unary(self):
        if self.peek().kind in ("MINUS", "BANG", "TILDE", "AMP"):
            op = self.advance()
            return UnaryOp(op.value, self.parse_unary(), op.filename, op.line, col=op.col, end_col=op.end_col)
        return self.parse_postfix()

    def parse_postfix(self):
        expr = self.parse_primary()
        while True:
            if self.peek().kind == "DOT":
                dot = self.advance()
                if self.peek().kind == "INT":
                    idx_tok = self.advance()
                    expr = FieldAccess(expr, idx_tok.value, dot.filename, dot.line, col=idx_tok.col, end_col=idx_tok.end_col)
                    continue
                if self.peek().kind == "FLOAT" and all(p.isdigit() for p in self.peek().value.split(".")):
                    ftok = self.advance()
                    for part in ftok.value.split("."):
                        expr = FieldAccess(expr, part, dot.filename, dot.line, col=dot.col, end_col=dot.end_col + len(part))
                    continue
                if self.peek().kind in ("IDENT", "MAP", "VEC", "POOL", "HANDLE", "SOA", "MATCH", "IN", "TYPE", "CONST"):
                    field_name = self.advance().value
                else:
                    field_name = self.expect("IDENT").value
                if self.match("LPAREN"):
                    args, named_args = self._parse_call_args()
                    expr = MethodCall(expr, field_name, args, dot.filename, dot.line, named_args, col=dot.col + 1, end_col=dot.col + 1 + len(field_name))
                else:
                    expr = FieldAccess(expr, field_name, dot.filename, dot.line, col=dot.col + 1, end_col=dot.col + 1 + len(field_name))
            elif self.peek().kind == "LBRACK":
                lb = self.advance()
                idx = self.parse_expr()
                self.expect("RBRACK")
                expr = IndexAccess(expr, idx, lb.filename, lb.line, col=lb.col, end_col=lb.end_col)
            elif self.peek().kind == "QUESTION":
                q = self.advance()
                expr = TryExpr(expr, q.filename, q.line, col=q.col, end_col=q.end_col)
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
                    raise CadlError("Unclosed '{' in interpolated string", tok.filename, tok.line, "Add a matching '}' inside the f-string, or double '{{' for a literal brace.", code="E0002", col=tok.col, end_col=tok.end_col, label="unclosed interpolation")
                expr_src = raw[idx + 1:j].strip()
                if not expr_src:
                    raise CadlError("Empty '{}' in interpolated string", tok.filename, tok.line, 'Put an expression inside "{...}", e.g. f"value = {x}".', code="E0002", col=tok.col, end_col=tok.end_col, label="empty interpolation")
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
                            code="E0309", col=tok.col, end_col=tok.end_col, label=f"invalid specifier ':{fmt_spec}'",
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
            return IntLit(tok.value, tok.filename, tok.line, col=tok.col, end_col=tok.end_col)
        if tok.kind == "FLOAT":
            self.advance()
            return FloatLit(tok.value, tok.filename, tok.line, col=tok.col, end_col=tok.end_col)
        if tok.kind == "FSTRING":
            self.advance()
            return self._parse_fstring(tok)
        if tok.kind == "STRING":
            self.advance()
            return StrLit(tok.value, tok.filename, tok.line, col=tok.col, end_col=tok.end_col)
        if tok.kind == "LBRACK":
            self.advance()
            elems: List[object] = []
            if self.peek().kind != "RBRACK":
                first_el = self.parse_expr()
                if self.match("SEMI"):
                    cnt_tok = self.expect("INT", "Repeat array length must be a positive integer literal")
                    cnt_val = int(cnt_tok.value)
                    if cnt_val <= 0:
                        raise CadlError(f"Repeat array length must be > 0, got {cnt_val}", cnt_tok.filename, cnt_tok.line, "Use a positive repeat count, e.g. '[0; 16]'.", code="E0003", col=cnt_tok.col, end_col=cnt_tok.end_col, label="must be > 0")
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
            return BoolLit(tok.value, tok.filename, tok.line, col=tok.col, end_col=tok.end_col)
        if tok.kind == "NULL":
            self.advance()
            return NullLit(tok.filename, tok.line, col=tok.col, end_col=tok.end_col)
        if tok.kind == "SOA":
            self.advance()
            self.expect("LT")
            sname = self.expect("IDENT").value
            self.expect("GT")
            self.expect("LPAREN")
            count = self.parse_expr()
            self.expect("RPAREN")
            return SoaAlloc(sname, count, tok.filename, tok.line)
        if tok.kind == "POOL" or (tok.kind == "IDENT" and tok.value == "Pool" and self.peek(1).kind == "LT"):
            self.advance()
            self.expect("LT")
            sname, _ = self.parse_type()
            self._expect_gt()
            self.expect("LPAREN")
            cap = None if self.peek().kind == "RPAREN" else self.parse_expr()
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
                        return EnumVariantExpr(full_name, variant, tok.filename, tok.line, args, col=tok.col, end_col=tok.end_col)
                    elif nxt == "LPAREN":
                        self.advance()
                        args, named_args = self._parse_call_args()
                        return CallExpr(tok.value, args, tok.filename, tok.line, targs, named_args, col=tok.col, end_col=tok.end_col)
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
                        return StructLit(full_name, fields_init, tok.filename, tok.line, col=tok.col, end_col=tok.end_col)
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
                return EnumVariantExpr(f"{tok.value}.{sub_name}", variant, tok.filename, tok.line, args, col=tok.col, end_col=tok.end_col)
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
                return StructLit(f"{tok.value}.{sub_name}", fields_init, tok.filename, tok.line, col=tok.col, end_col=tok.end_col)
            if self.match("COLON2"):
                variant = self.expect("IDENT").value
                args = []
                if self.match("LPAREN"):
                    while self.peek().kind != "RPAREN":
                        args.append(self.parse_expr())
                        if not self.match("COMMA"):
                            break
                    self.expect("RPAREN")
                return EnumVariantExpr(tok.value, variant, tok.filename, tok.line, args, col=tok.col, end_col=tok.end_col)
            if self.match("LPAREN"):
                args, named_args = self._parse_call_args()
                return CallExpr(tok.value, args, tok.filename, tok.line, [], named_args, col=tok.col, end_col=tok.end_col)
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
                return StructLit(tok.value, fields_init, tok.filename, tok.line, col=tok.col, end_col=tok.end_col)
            return Ident(tok.value, tok.filename, tok.line, col=tok.col, end_col=tok.end_col)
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
        raise CadlError(f"Unexpected token {tok.value!r} in expression", tok.filename, tok.line, "Expected a value, identifier, literal, or parenthesized expression here.", code="E0010", col=tok.col, end_col=tok.end_col, label="unexpected token")
