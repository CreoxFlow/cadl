"""CADL Static Type Checker."""
import difflib
from typing import Dict, List, Optional, Set, Tuple

from .builtins_spec import BUILTIN_SIGS, NUMERIC_TYPES, PRIMITIVE_TYPES

from .ast import *
from .errors import CadlError
from .loader import (
    _BINOP_METHOD,
    _LAST_LOADED_CONSTS,
    _OP_INTERFACES,
    _dyn_trait_name,
    _is_array_type,
    _is_dyn_type,
    _is_fn_type,
    _is_tuple_type,
    _mangle_type_atom,
    _parse_generic_type_str,
    _split_array_type,
    _split_fn_type,
    _resolve_call_args,
    _resolve_self_type_str,
    _split_top_level_args,
    _split_tuple_types,
    lower_impls,
)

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
                prev = self.enums[e.name]
                raise CadlError(
                    f"Duplicate enum '{e.name}'", e.filename, e.line,
                    f"Rename one of the '{e.name}' enum declarations.",
                    code="E0104", focus=e.name, label="redefined here",
                    notes=[(prev.filename, prev.line, 0, 0, f"note: previous definition of enum '{e.name}' here")],
                )
            self.enums[e.name] = e
        for s in structs:
            if s.name in self.structs:
                prev = self.structs[s.name]
                raise CadlError(
                    f"Duplicate struct '{s.name}'", s.filename, s.line,
                    f"Rename one of the '{s.name}' struct declarations.",
                    code="E0104", focus=s.name, label="redefined here",
                    notes=[(prev.filename, prev.line, 0, 0, f"note: previous definition of struct '{s.name}' here")],
                )
            self.structs[s.name] = s
        for ex in externs:
            self.externs[ex.name] = ex
        for fn in funcs:
            if fn.name in self.funcs:
                prev = self.funcs[fn.name]
                raise CadlError(
                    f"Duplicate function '{fn.name}'", fn.filename, fn.line,
                    f"Rename or remove the duplicate 'fn {fn.name}' definition.",
                    code="E0104", focus=fn.name, label="redefined here",
                    notes=[(prev.filename, prev.line, 0, 0, f"note: previous definition of function '{fn.name}' here")],
                )
            self.funcs[fn.name] = fn
        for tr in (traits or []):
            if tr.name in self.traits:
                prev = self.traits[tr.name]
                raise CadlError(
                    f"Duplicate trait '{tr.name}'", tr.filename, tr.line,
                    f"Rename one of the '{tr.name}' trait declarations.",
                    code="E0104", focus=tr.name, label="redefined here",
                    notes=[(prev.filename, prev.line, 0, 0, f"note: previous definition of trait '{tr.name}' here")],
                )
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
            return self.is_valid_type(t[5:-1])
        if t.startswith("handle<") and t.endswith(">"):
            return self.is_valid_type(t[7:-1])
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
                return kt in ("str", "i32", "i64", "u32", "u64") and self.is_valid_type(vt)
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

    def _suggest_type_name(self, bad: str) -> str:
        aliases = {
            "int": "i32", "int32": "i32", "int64": "i64", "long": "i64",
            "float": "f32", "float32": "f32", "double": "f64", "float64": "f64",
            "string": "str", "String": "str", "boolean": "bool", "char": "u8",
        }
        if bad in aliases:
            return f"Did you mean '{aliases[bad]}'? CADL uses '{aliases[bad]}' instead of '{bad}'."
        all_types = list(PRIMITIVE_TYPES) + list(self.structs.keys()) + list(self.enums.keys()) + list(self.traits.keys())
        close = difflib.get_close_matches(bad, all_types, n=1)
        if close:
            return f"Did you mean '{close[0]}'?"
        return "Check the spelling or define this struct/enum/type alias before using it."

    def _suggest_type_conversion(self, expected: str, actual: str) -> str:
        if expected == "f32" and actual in ("i32", "i64"):
            return "Convert explicitly with 'to_f32(...)' or use a decimal literal like '1.0'."
        if expected == "f64" and actual in ("i32", "i64"):
            return "Convert explicitly with 'to_f64(...)' or use a decimal literal."
        if expected == "i32" and actual in ("f32", "f64"):
            return "Convert explicitly with 'to_i32(...)'."
        if expected == "i64" and actual in ("f32", "f64"):
            return "Convert explicitly with 'to_i64(...)'."
        if expected == "str" and actual in ("i32", "i64", "f32", "f64", "bool"):
            return 'Convert explicitly with to_str(...) or use an interpolated string f"{...}".'
        if expected == "i32" and actual == "str":
            return "Parse the string with 'parse_i32(...)' or 'to_i32(...)'."
        if expected == "i64" and actual == "str":
            return "Parse the string with 'parse_i64(...)' or 'to_i64(...)'."
        if expected in ("f32", "f64") and actual == "str":
            return f"Parse the string with 'parse_{expected}(...)' or 'to_{expected}(...)'."
        return ""

    def _check_recursive_structs(self):
        # Detect direct or mutual value recursion in structs (which would fail in C99 with incomplete type)
        def direct_struct_deps(t: str) -> List[str]:
            if t in self.structs:
                return [t]
            if _is_array_type(t):
                et, _ = _split_array_type(t)
                return direct_struct_deps(et)
            if _is_tuple_type(t):
                deps = []
                for p in _split_tuple_types(t):
                    deps.extend(direct_struct_deps(p))
                return deps
            if t.startswith("Option<") and t.endswith(">"):
                return direct_struct_deps(t[7:-1])
            if t.startswith("Result<") and t.endswith(">"):
                deps = []
                for p in _split_top_level_args(t[7:-1]):
                    deps.extend(direct_struct_deps(p))
                return deps
            return []

        visited: Set[str] = set()
        visiting: List[str] = []

        def dfs(sname: str):
            if sname in visiting:
                cycle = " -> ".join(visiting[visiting.index(sname):] + [sname])
                sdecl = self.structs[sname]
                raise CadlError(
                    f"Recursive struct '{sname}' has infinite size ({cycle})",
                    sdecl.filename, sdecl.line,
                    f"Break the cycle using a 'Pool<{sname}>' + 'Handle<{sname}>', 'vec<{sname}>', or pointer 'ptr<{sname}>'.",
                    code="E0314", focus=sname, label="recursive value type has infinite size",
                )
            if sname in visited:
                return
            visiting.append(sname)
            sdecl = self.structs[sname]
            for _, ft in sdecl.fields:
                for dep in direct_struct_deps(ft):
                    if dep in self.structs:
                        dfs(dep)
            visiting.pop()
            visited.add(sname)

        for sname in self.structs:
            dfs(sname)

    def check_program(self, require_main: bool = True):
        if require_main and "main" not in self.funcs:
            raise CadlError(
                "Missing entry point 'fn main()'",
                hint="Add 'fn main() -> i32 { return 0; }' (or compile with '--shared' for a hot-reload library).",
                code="E0312",
            )

        for e in self.enums.values():
            seen_v: Set[str] = set()
            for v in e.variants:
                if v in seen_v:
                    raise CadlError(
                        f"Duplicate variant '{v}' in enum '{e.name}'",
                        e.filename, e.line,
                        f"Remove or rename the duplicate variant '{v}'.",
                        code="E0104", focus=v, label="duplicate enum variant",
                    )
                seen_v.add(v)

        for s in self.structs.values():
            seen_f: Set[str] = set()
            for fname, ftype in s.fields:
                if fname in seen_f:
                    raise CadlError(
                        f"Duplicate field '{fname}' in struct '{s.name}'",
                        s.filename, s.line,
                        f"Remove or rename the duplicate field '{fname}'.",
                        code="E0104", focus=fname, label="duplicate struct field",
                    )
                seen_f.add(fname)
                if not self.is_valid_type(ftype):
                    raise CadlError(
                        f"Unknown type '{ftype}' for field '{fname}' in struct '{s.name}'",
                        s.filename, s.line,
                        self._suggest_type_name(ftype),
                        code="E0203", focus=ftype, label="unknown type",
                    )
        self._check_recursive_structs()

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
        __import__('compiler.ownership', fromlist=['OwnershipChecker']).OwnershipChecker(self).check_program()

    def check_fn(self, fn: FnDecl):
        self.current_fn = fn
        if not self.is_valid_type(fn.ret_type):
            raise CadlError(
                f"Unknown return type '{fn.ret_type}' in function '{fn.name}'",
                fn.filename, fn.line, self._suggest_type_name(fn.ret_type),
                code="E0203", focus=fn.ret_type, label="unknown return type",
            )

        self.scopes.append({})
        for p in fn.params:
            t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
            if p.name in self.scopes[-1]:
                raise CadlError(
                    f"Duplicate parameter '{p.name}' in function '{fn.name}'",
                    fn.filename, fn.line,
                    f"Rename one of the '{p.name}' parameters.",
                    code="E0104", focus=p.name, label="duplicate parameter",
                )
            if not self.is_valid_type(t):
                raise CadlError(
                    f"Unknown parameter type '{t}' for '{p.name}'",
                    fn.filename, fn.line, self._suggest_type_name(t),
                    code="E0203", focus=t, label="unknown parameter type",
                )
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
                    raise CadlError(
                        f"Unknown type '{stmt.type_name}'",
                        stmt.filename, stmt.line, self._suggest_type_name(stmt.type_name),
                        code="E0203", focus=stmt.type_name, label="unknown type",
                    )
                if not self.compatible(stmt.type_name, actual):
                    hint = self._suggest_type_conversion(stmt.type_name, actual)
                    raise CadlError(
                        f"Type mismatch in 'let {stmt.name}': expected '{stmt.type_name}', found '{actual}'",
                        stmt.filename, stmt.line, hint,
                        code="E0301",
                        col=getattr(stmt.expr, "col", 0), end_col=getattr(stmt.expr, "end_col", 0),
                        label=f"expected '{stmt.type_name}', found '{actual}'",
                    )
                self.scopes[-1][stmt.name] = stmt.type_name
            else:
                if actual == "void":
                    raise CadlError(
                        f"Cannot bind 'void' expression to variable '{stmt.name}'",
                        stmt.filename, stmt.line,
                        "This function returns nothing ('void'); call it as a standalone statement instead.",
                        code="E0301",
                        col=getattr(stmt.expr, "col", 0), end_col=getattr(stmt.expr, "end_col", 0),
                        label="expression has type 'void'",
                    )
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
            is_lval = isinstance(stmt.target, (Ident, FieldAccess, IndexAccess)) or (
                isinstance(stmt.target, UnaryOp) and stmt.target.op == "*"
            )
            if not is_lval:
                raise CadlError(
                    "Invalid assignment target (left-hand side is not assignable)",
                    stmt.filename, stmt.line,
                    "Assign to a variable, struct field, or indexed element (e.g. 'x = ...;').",
                    code="E0315", col=getattr(stmt.target, "col", stmt.col), end_col=getattr(stmt.target, "end_col", stmt.end_col),
                    label="cannot assign to this expression",
                )
            if isinstance(stmt.target, Ident) and stmt.target.name in self.consts:
                if not any(stmt.target.name in s for s in self.scopes):
                    raise CadlError(
                        f"Cannot assign to constant '{stmt.target.name}'",
                        stmt.filename, stmt.line,
                        "Module-level 'const' values are immutable. Use a local 'let mut' variable if you need to modify it.",
                        code="E0315", col=getattr(stmt.target, "col", 0), end_col=getattr(stmt.target, "end_col", 0),
                        focus=stmt.target.name, label="immutable constant",
                    )
            lt = self.check_expr(stmt.target)
            rt = self.check_expr(stmt.expr)
            if stmt.op in ("&=", "|=", "^=", "<<=", ">>="):
                if lt not in ("i32", "i64") or rt not in ("i32", "i64"):
                    raise CadlError(
                        f"Bitwise assignment '{stmt.op}' requires integers, found '{lt}' and '{rt}'",
                        stmt.filename, stmt.line,
                        "Bitwise operators only work on 'i32' or 'i64' values.",
                        code="E0303", col=stmt.col, end_col=stmt.end_col, label="requires integer operands",
                    )
            elif stmt.op == "%=" and (lt in ("f32", "f64") or rt in ("f32", "f64")):
                raise CadlError(
                    f"Operator '%=' is not supported for floating-point types ('{lt}' and '{rt}')",
                    stmt.filename, stmt.line,
                    "Use 'x = fmod(x, y);' for floating-point remainder.",
                    code="E0303", col=stmt.col, end_col=stmt.end_col, label="'%=' requires integers",
                )
            elif stmt.op in ("+=", "-=", "*=", "/=", "%=") and lt not in NUMERIC_TYPES:
                base_op = stmt.op[0]
                mname = _BINOP_METHOD.get(base_op)
                if mname and (lt, mname) in self.methods:
                    mfn = self.methods[(lt, mname)]
                    if len(mfn.params) != 2 or not self.compatible(mfn.params[1].type_name, rt):
                        raise CadlError(f"Operator '{stmt.op}' on '{lt}' expects '{mfn.params[1].type_name if len(mfn.params) == 2 else '?'}', got '{rt}'", stmt.filename, stmt.line, code="E0301", col=stmt.col, end_col=stmt.end_col)
                    if not self.compatible(lt, mfn.ret_type):
                        raise CadlError(f"Compound assignment '{stmt.op}' on '{lt}' requires '{mname}()' to return '{lt}', got '{mfn.ret_type}'", stmt.filename, stmt.line, code="E0301", col=stmt.col, end_col=stmt.end_col)
                else:
                    raise CadlError(f"Cannot apply '{stmt.op}' to '{lt}' and '{rt}' (implement 'impl { { '+':'Add','-':'Sub','*':'Mul','/':'Div','%':'Rem' }[base_op] } for {lt}')", stmt.filename, stmt.line, code="E0303", col=stmt.col, end_col=stmt.end_col)
            elif not self.compatible(lt, rt):
                hint = self._suggest_type_conversion(lt, rt)
                raise CadlError(
                    f"Cannot assign '{rt}' to target of type '{lt}'",
                    stmt.filename, stmt.line, hint,
                    code="E0301", col=getattr(stmt.expr, "col", 0), end_col=getattr(stmt.expr, "end_col", 0),
                    label=f"expected '{lt}', found '{rt}'",
                )

        elif isinstance(stmt, BreakStmt):
            if self.loop_depth <= 0:
                raise CadlError(
                    "'break' can only be used inside a loop",
                    stmt.filename, stmt.line,
                    "Move 'break' inside a 'for' or 'while' loop, or use 'return' to exit the function.",
                    code="E0310", col=stmt.col, end_col=stmt.end_col, label="cannot 'break' outside of a loop",
                )
            if stmt.label and stmt.label not in self.loop_labels:
                avail = [l for l in self.loop_labels if l]
                hint = f"Active loop labels: {', '.join(repr(l) for l in avail)}." if avail else "Add a label like ''outer: for ...' to an enclosing loop."
                raise CadlError(
                    f"Unknown loop label '{stmt.label}' in 'break'",
                    stmt.filename, stmt.line, hint,
                    code="E0207", col=stmt.col, end_col=stmt.end_col, label="undeclared loop label",
                )

        elif isinstance(stmt, ContinueStmt):
            if self.loop_depth <= 0:
                raise CadlError(
                    "'continue' can only be used inside a loop",
                    stmt.filename, stmt.line,
                    "Move 'continue' inside a 'for' or 'while' loop.",
                    code="E0310", col=stmt.col, end_col=stmt.end_col, label="cannot 'continue' outside of a loop",
                )
            if stmt.label and stmt.label not in self.loop_labels:
                avail = [l for l in self.loop_labels if l]
                hint = f"Active loop labels: {', '.join(repr(l) for l in avail)}." if avail else "Add a label like ''outer: for ...' to an enclosing loop."
                raise CadlError(
                    f"Unknown loop label '{stmt.label}' in 'continue'",
                    stmt.filename, stmt.line, hint,
                    code="E0207", col=stmt.col, end_col=stmt.end_col, label="undeclared loop label",
                )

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
                close = difflib.get_close_matches(expr.name, self.all_visible_vars() + list(self.consts.keys()), n=1)
                hint = f"Did you mean '{close[0]}'?" if close else f"Declare '{expr.name}' first with 'let {expr.name} = ...;'."
                raise CadlError(
                    f"Undefined variable '{expr.name}'",
                    expr.filename, expr.line, hint,
                    code="E0201", col=expr.col, end_col=expr.end_col, focus=expr.name,
                    label="not found in this scope",
                )
            return t

        if isinstance(expr, MapAlloc):
            if expr.key_type not in ("str", "i32", "i64", "u32", "u64"):
                raise CadlError(
                    f"Unsupported map key type '{expr.key_type}'",
                    expr.filename, expr.line,
                    "Supported map key types: str, i32, i64, u32, u64 (e.g. map<str, i32> or map<i32, str>).",
                    code="E0306",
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
            if not self.is_valid_type(expr.struct_name):
                close = difflib.get_close_matches(expr.struct_name, list(self.structs.keys()), n=1)
                hint = f"Did you mean '{close[0]}'?" if close else "Define it with 'struct Name { ... }'."
                raise CadlError(f"Unknown type '{expr.struct_name}' in Pool allocation", expr.filename, expr.line, hint)
            if expr.cap_expr is not None:
                ct = self.check_expr(expr.cap_expr)
                if ct not in ("i32", "i64"):
                    raise CadlError(f"Pool capacity must be an integer, got '{ct}'", expr.filename, expr.line)
            expr._in_arena = (self.arena_depth > 0)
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
                if expr.method == "insert":
                    if len(arg_types) != 1 or not self.compatible(sname, arg_types[0]):
                        raise CadlError(
                            f"Pool<{sname}>.insert() expects 1 argument of type '{sname}'",
                            expr.filename, expr.line,
                        )
                    return ht
                if expr.method == "spawn":
                    if len(arg_types) != 0:
                        raise CadlError(f"Pool<{sname}>.spawn() takes 0 arguments", expr.filename, expr.line)
                    return ht
                if expr.method == "get":
                    if len(arg_types) != 1 or arg_types[0] != ht:
                        raise CadlError(
                            f"Pool<{sname}>.get() expects 1 argument of type '{ht}'",
                            expr.filename, expr.line,
                        )
                    opt_t = f"Option<{sname}>"
                    expr._inferred_type = opt_t
                    return opt_t
                if expr.method == "set":
                    if len(arg_types) != 2 or arg_types[0] != ht or not self.compatible(sname, arg_types[1]):
                        raise CadlError(
                            f"Pool<{sname}>.set() expects ({ht}, {sname})",
                            expr.filename, expr.line,
                        )
                    return "bool"
                if expr.method == "remove":
                    if len(arg_types) != 1 or arg_types[0] != ht:
                        raise CadlError(
                            f"Pool<{sname}>.remove() expects 1 argument of type '{ht}'",
                            expr.filename, expr.line,
                        )
                    opt_t = f"Option<{sname}>"
                    expr._inferred_type = opt_t
                    return opt_t
                if expr.method == "despawn":
                    if len(arg_types) != 1 or arg_types[0] != ht:
                        raise CadlError(
                            f"Pool<{sname}>.despawn() expects 1 argument of type '{ht}'",
                            expr.filename, expr.line,
                        )
                    return "void"
                if expr.method == "alive":
                    if len(arg_types) != 1 or arg_types[0] != ht:
                        raise CadlError(
                            f"Pool<{sname}>.alive() expects 1 argument of type '{ht}'",
                            expr.filename, expr.line,
                        )
                    return "bool"
                if expr.method in ("len", "cap"):
                    if len(arg_types) != 0:
                        raise CadlError(f"Pool<{sname}>.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    return "i32"
                if expr.method in ("clear", "free"):
                    if len(arg_types) != 0:
                        raise CadlError(f"Pool<{sname}>.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    return "void"
                raise CadlError(
                    f"Pool<{sname}> has no method '{expr.method}'",
                    expr.filename, expr.line,
                    "Available Pool methods: insert(val), spawn(), get(h), set(h, val), remove(h), despawn(h), alive(h), len(), cap(), clear(), free().",
                )
            if ot.startswith("vec<") and ot.endswith(">"):
                et = ot[4:-1]
                if expr.method == "push":
                    if len(arg_types) != 1 or not self.compatible(et, arg_types[0]):
                        raise CadlError(f"vec<{et}>.push() expects 1 argument of type '{et}'", expr.filename, expr.line)
                    return "void"
                if expr.method in ("pop", "first", "last"):
                    if len(arg_types) != 0:
                        raise CadlError(f"vec<{et}>.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    return et
                if expr.method == "is_empty":
                    if len(arg_types) != 0:
                        raise CadlError(f"vec<{et}>.is_empty() takes 0 arguments", expr.filename, expr.line)
                    return "bool"
                if expr.method == "reserve":
                    if len(arg_types) != 1 or arg_types[0] not in ("i32", "i64"):
                        raise CadlError(f"vec<{et}>.reserve() expects 1 integer capacity argument", expr.filename, expr.line)
                    return "void"
                if expr.method == "extend":
                    if len(arg_types) != 1 or arg_types[0] != ot:
                        raise CadlError(f"vec<{et}>.extend() expects 1 argument of type '{ot}'", expr.filename, expr.line)
                    return "void"
                if expr.method in ("remove", "swap_remove"):
                    if len(arg_types) != 1 or arg_types[0] not in ("i32", "i64"):
                        raise CadlError(f"vec<{et}>.{expr.method}() expects 1 integer index argument", expr.filename, expr.line)
                    return et
                if expr.method in ("clear", "free", "reverse"):
                    if len(arg_types) != 0:
                        raise CadlError(f"vec<{et}>.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    return "void"
                raise CadlError(
                    f"vec<{et}> has no method '{expr.method}'",
                    expr.filename, expr.line,
                    "Available vec methods: push(val), pop(), first(), last(), is_empty(), reserve(n), extend(other), reverse(), remove(i), swap_remove(i), clear(), free(), filter, map, any, all, find, count, fold, for_each, sort_by.",
                )
            if ot.startswith("map<") and ot.endswith(">"):
                kt, vt = ot[4:-1].split(",", 1)
                if expr.method == "set":
                    if len(arg_types) != 2 or not self.compatible(kt, arg_types[0]) or not self.compatible(vt, arg_types[1]):
                        raise CadlError(f"map<{kt}, {vt}>.set() expects ({kt}, {vt})", expr.filename, expr.line)
                    return "void"
                if expr.method == "get":
                    if len(arg_types) != 1 or not self.compatible(kt, arg_types[0]):
                        raise CadlError(f"map<{kt}, {vt}>.get() expects 1 argument of type '{kt}'", expr.filename, expr.line)
                    return vt
                if expr.method == "get_or":
                    if len(arg_types) != 2 or not self.compatible(kt, arg_types[0]) or not self.compatible(vt, arg_types[1]):
                        raise CadlError(f"map<{kt}, {vt}>.get_or() expects ({kt}, {vt})", expr.filename, expr.line)
                    return vt
                if expr.method in ("has", "del"):
                    if len(arg_types) != 1 or not self.compatible(kt, arg_types[0]):
                        raise CadlError(f"map<{kt}, {vt}>.{expr.method}() expects 1 argument of type '{kt}'", expr.filename, expr.line)
                    return "bool"
                if expr.method == "is_empty":
                    if len(arg_types) != 0:
                        raise CadlError(f"map<{kt}, {vt}>.is_empty() takes 0 arguments", expr.filename, expr.line)
                    return "bool"
                if expr.method == "keys":
                    if len(arg_types) != 0:
                        raise CadlError(f"map<{kt}, {vt}>.keys() takes 0 arguments", expr.filename, expr.line)
                    return f"vec<{kt}>"
                if expr.method == "values":
                    if len(arg_types) != 0:
                        raise CadlError(f"map<{kt}, {vt}>.values() takes 0 arguments", expr.filename, expr.line)
                    return f"vec<{vt}>"
                if expr.method in ("clear", "free"):
                    if len(arg_types) != 0:
                        raise CadlError(f"map<{kt}, {vt}>.{expr.method}() takes 0 arguments", expr.filename, expr.line)
                    return "void"
                raise CadlError(
                    f"map<{kt}, {vt}> has no method '{expr.method}'",
                    expr.filename, expr.line,
                    "Available map methods: set(k, v), get(k), get_or(k, default), has(k), del(k), keys(), values(), is_empty(), clear(), free().",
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
                if expr.method == "expect":
                    if len(arg_types) != 1 or arg_types[0] != "str":
                        raise CadlError(f"{ot}.expect() expects 1 argument of type 'str'", expr.filename, expr.line)
                    return inner_t
                if expr.method == "ok_or":
                    if len(arg_types) != 1:
                        raise CadlError(f"{ot}.ok_or() expects 1 error argument", expr.filename, expr.line)
                    res_t = f"Result<{inner_t},{arg_types[0]}>"
                    expr._inferred_type = res_t
                    return res_t
                raise CadlError(
                    f"{ot} has no method '.{expr.method}()'",
                    expr.filename, expr.line,
                    "Available Option methods: is_some(), is_none(), unwrap(), unwrap_or(default), expect(msg), ok_or(err).",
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
                if expr.method == "expect":
                    if len(arg_types) != 1 or arg_types[0] != "str":
                        raise CadlError(f"{ot}.expect() expects 1 argument of type 'str'", expr.filename, expr.line)
                    return ok_t
                if expr.method == "unwrap_err":
                    if len(arg_types) != 0:
                        raise CadlError(f"{ot}.unwrap_err() takes 0 arguments", expr.filename, expr.line)
                    return err_t
                if expr.method == "ok":
                    if len(arg_types) != 0:
                        raise CadlError(f"{ot}.ok() takes 0 arguments", expr.filename, expr.line)
                    opt_t = f"Option<{ok_t}>"
                    expr._inferred_type = opt_t
                    return opt_t
                if expr.method == "err":
                    if len(arg_types) != 0:
                        raise CadlError(f"{ot}.err() takes 0 arguments", expr.filename, expr.line)
                    opt_t = f"Option<{err_t}>"
                    expr._inferred_type = opt_t
                    return opt_t
                raise CadlError(
                    f"{ot} has no method '.{expr.method}()'",
                    expr.filename, expr.line,
                    "Available Result methods: is_ok(), is_err(), unwrap(), unwrap_or(default), expect(msg), unwrap_err(), ok(), err().",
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
            if expr.op == "&":
                if not isinstance(expr.expr, (Ident, FieldAccess, IndexAccess)):
                    raise CadlError("Operator '&' requires an addressable variable, field, or index", expr.filename, expr.line)
                return "ptr"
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
                    raise CadlError(
                        f"Cannot compare '{lt}' with '{rt}'",
                        expr.filename, expr.line,
                        "Ensure both sides have compatible types before comparing.",
                        code="E0301", col=expr.col, end_col=expr.end_col,
                        label=f"incompatible types '{lt}' and '{rt}'",
                    )
                # Guard against comparing C struct-backed types without impl Eq/Ord
                is_tagged_enum = (lt in self.enums and self.enums[lt].is_tagged())
                is_non_scalar = (
                    lt in self.structs
                    or is_tagged_enum
                    or lt.startswith(("Option<", "Result<", "handle<"))
                    or _is_tuple_type(lt)
                    or _is_array_type(lt)
                )
                if is_non_scalar:
                    iface = "Eq" if expr.op in ("==", "!=") else "Ord"
                    hint = (
                        f"Use 'match' to inspect '{lt}' values."
                        if (is_tagged_enum or lt.startswith(("Option<", "Result<")))
                        else f"Implement 'impl {iface} for {lt}' (or compare individual fields)."
                    )
                    raise CadlError(
                        f"Operator '{expr.op}' cannot be applied to '{lt}'",
                        expr.filename, expr.line, hint,
                        code="E0303", col=expr.col, end_col=expr.end_col,
                        label=f"'{lt}' does not implement '{iface}'",
                    )
                if expr.op in ("<", "<=", ">", ">=") and lt == "str":
                    raise CadlError(
                        f"Ordering operator '{expr.op}' is not supported directly on 'str'",
                        expr.filename, expr.line,
                        "Use '==' or '!=' for string equality.",
                        code="E0303", col=expr.col, end_col=expr.end_col,
                        label="cannot order 'str' with '<'/'>'",
                    )
                return "bool"
            if expr.op == "+" and lt == "str" and rt == "str":
                return "str"
            if lt not in NUMERIC_TYPES or rt not in NUMERIC_TYPES:
                hint = ""
                if expr.op == "+" and ("str" in (lt, rt)):
                    hint = 'Convert the non-string operand with to_str(...) or use an f-string f"{...}".'
                raise CadlError(
                    f"Operator '{expr.op}' requires numbers or an operator interface impl, found '{lt}' and '{rt}'",
                    expr.filename, expr.line, hint,
                    code="E0303", col=expr.col, end_col=expr.end_col,
                    label=f"unsupported operands '{lt}' and '{rt}'",
                )
            if expr.op == "%" and ("f32" in (lt, rt) or "f64" in (lt, rt)):
                raise CadlError(
                    f"Operator '%' is not supported for floating-point types ('{lt}' and '{rt}')",
                    expr.filename, expr.line,
                    "Use 'fmod(a, b)' for floating-point remainder, or convert operands with 'to_i32(...)'.",
                    code="E0303", col=expr.col, end_col=expr.end_col,
                    label="'%' requires integer operands",
                )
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
                field_names = [fn for fn, _ in sdecl.fields]
                close = difflib.get_close_matches(expr.field, field_names, n=1)
                avail = ", ".join(field_names)
                hint = f"Did you mean '.{close[0]}'? Available fields: {avail}" if close else f"Available fields: {avail}"
                raise CadlError(
                    f"Struct '{ot}' has no field '{expr.field}'",
                    expr.filename, expr.line, hint,
                    code="E0204", col=expr.col, end_col=expr.end_col, focus=expr.field,
                    label="unknown field",
                )
            raise CadlError(f"Cannot access '.{expr.field}' on type '{ot}'", expr.filename, expr.line)

        if isinstance(expr, IndexAccess):
            ot = self.check_expr(expr.obj)
            it = self.check_expr(expr.index)
            if ot.startswith("map<") and ot.endswith(">"):
                kt, vt = ot[4:-1].split(",", 1)
                if not self.compatible(kt, it):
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
            if expr.callee in ("input", "read_line", "read_int", "read_i64", "read_float", "read_f32", "read_f64", "read_bool", "pause"):
                ret_map = {
                    "input": "str", "read_line": "str",
                    "read_int": "i32", "read_i64": "i64",
                    "read_float": "f32", "read_f32": "f32", "read_f64": "f64",
                    "read_bool": "bool", "pause": "void",
                }
                if len(expr.args) > 1:
                    raise CadlError(f"Built-in '{expr.callee}' expects 0 or 1 prompt string argument, got {len(expr.args)}", expr.filename, expr.line)
                if len(expr.args) == 1:
                    pt = self.check_expr(expr.args[0])
                    if pt != "str":
                        hint = None
                        if expr.callee in ("input", "read_line") and pt in NUMERIC_TYPES:
                            hint = 'Pass an optional prompt string and assign the result, e.g.: let x = read_int("Enter a number: ");'
                        elif expr.callee in ("input", "read_line") and pt == "bool":
                            hint = 'Pass an optional prompt string and assign the result, e.g.: let ok = read_bool("Continue? (y/n): ");'
                        raise CadlError(f"Built-in '{expr.callee}' prompt must be 'str', got '{pt}'", expr.filename, expr.line, hint)
                return ret_map[expr.callee]
            if expr.callee in ("to_str", "to_i32", "to_i64", "to_f32", "to_f64", "to_bool"):
                if len(expr.args) != 1:
                    raise CadlError(f"Built-in '{expr.callee}' expects 1 arg, got {len(expr.args)}", expr.filename, expr.line)
                at = self.check_expr(expr.args[0])
                allowed = NUMERIC_TYPES | {"bool", "str"}
                if at not in allowed:
                    raise CadlError(f"Built-in '{expr.callee}' cannot convert '{at}'", expr.filename, expr.line)
                return expr.callee[3:]
            if expr.callee == "abs":
                if len(expr.args) != 1:
                    raise CadlError(f"Built-in 'abs' expects 1 numeric arg, got {len(expr.args)}", expr.filename, expr.line)
                at = self.check_expr(expr.args[0])
                if at not in NUMERIC_TYPES:
                    raise CadlError(f"Built-in 'abs' expects a number, got '{at}'", expr.filename, expr.line)
                return at
            if expr.callee in ("min", "max"):
                if len(expr.args) != 2:
                    raise CadlError(f"Built-in '{expr.callee}' expects 2 numeric args, got {len(expr.args)}", expr.filename, expr.line)
                t1 = self.check_expr(expr.args[0])
                t2 = self.check_expr(expr.args[1])
                if t1 not in NUMERIC_TYPES or t2 not in NUMERIC_TYPES:
                    raise CadlError(f"Built-in '{expr.callee}' expects numeric args, got '{t1}' and '{t2}'", expr.filename, expr.line)
                if "f64" in (t1, t2): return "f64"
                if "f32" in (t1, t2): return "f32"
                if "i64" in (t1, t2): return "i64"
                return "i32"
            if expr.callee == "len":
                if len(expr.args) != 1:
                    raise CadlError(f"Built-in 'len' expects 1 arg, got {len(expr.args)}", expr.filename, expr.line)
                at = self.check_expr(expr.args[0])
                if at == "str" or at.startswith("vec<") or at.startswith("map<") or at.startswith("Pool<") or _is_array_type(at):
                    return "i32"
                raise CadlError(f"Built-in 'len' expects str, vec, map, array, or Pool, got '{at}'", expr.filename, expr.line)
            if expr.callee == "hot_state_sync_in":
                if len(expr.args) != 3:
                    raise CadlError("hot_state_sync_in(state, version, struct_var) expects 3 arguments", expr.filename, expr.line)
                st_t = self.check_expr(expr.args[0])
                ver_t = self.check_expr(expr.args[1])
                if st_t != "ptr":
                    raise CadlError(f"hot_state_sync_in arg 1 must be 'ptr', got '{st_t}'", expr.filename, expr.line)
                if not self.compatible("i32", ver_t):
                    raise CadlError(f"hot_state_sync_in arg 2 (version) must be 'i32', got '{ver_t}'", expr.filename, expr.line)
                if not isinstance(expr.args[2], Ident):
                    raise CadlError("hot_state_sync_in arg 3 must be a struct variable name", expr.filename, expr.line)
                s_t = self.check_expr(expr.args[2])
                if s_t not in self.structs:
                    raise CadlError(f"hot_state_sync_in arg 3 must be a struct type, got '{s_t}'", expr.filename, expr.line)
                return "i32"
            if expr.callee == "hot_state_sync_out":
                if len(expr.args) != 2:
                    raise CadlError("hot_state_sync_out(state, struct_var) expects 2 arguments", expr.filename, expr.line)
                st_t = self.check_expr(expr.args[0])
                if st_t != "ptr":
                    raise CadlError(f"hot_state_sync_out arg 1 must be 'ptr', got '{st_t}'", expr.filename, expr.line)
                if not isinstance(expr.args[1], Ident):
                    raise CadlError("hot_state_sync_out arg 2 must be a struct variable name", expr.filename, expr.line)
                s_t = self.check_expr(expr.args[1])
                if s_t not in self.structs:
                    raise CadlError(f"hot_state_sync_out arg 2 must be a struct type, got '{s_t}'", expr.filename, expr.line)
                return "void"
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
