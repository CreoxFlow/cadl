"""CADL Module Loader, Impl Lowering, Generics Monomorphizer & C99 Header Interop."""
import copy
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from .ast import *
from .errors import CadlError, _safe_relpath
from .lexer import lex
from .builtins_spec import BUILTIN_SIGS, PRIMITIVE_TYPES
from .parser import Parser
from .project import _find_manifest, _parse_cadl_toml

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

def _unify_type(pattern: str, concrete: str, tparam_set: Set[str], bindings: Dict[str, str], mangled_to_canon: Optional[Dict[str, str]] = None):
    if pattern in tparam_set:
        if pattern not in bindings:
            bindings[pattern] = concrete
        return
    if mangled_to_canon and concrete in mangled_to_canon:
        concrete = mangled_to_canon[concrete]
    if _is_fn_type(pattern) and _is_fn_type(concrete):
        pp, pr = _split_fn_type(pattern)
        cp, cr = _split_fn_type(concrete)
        if len(pp) == len(cp):
            for pa, ca in zip(pp, cp):
                _unify_type(pa, ca, tparam_set, bindings, mangled_to_canon)
            _unify_type(pr, cr, tparam_set, bindings, mangled_to_canon)
        return
    if _is_tuple_type(pattern) and _is_tuple_type(concrete):
        pe = _split_tuple_types(pattern)
        ce = _split_tuple_types(concrete)
        if len(pe) == len(ce):
            for pa, ca in zip(pe, ce):
                _unify_type(pa, ca, tparam_set, bindings, mangled_to_canon)
        return
    pbase, pargs = _parse_generic_type_str(pattern)
    cbase, cargs = _parse_generic_type_str(concrete)
    if pbase == cbase and len(pargs) == len(cargs):
        for pa, ca in zip(pargs, cargs):
            _unify_type(pa, ca, tparam_set, bindings, mangled_to_canon)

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
            if ot.startswith("pool<") and ot.endswith(">"):
                sn = ot[5:-1]
                if expr.method in ("insert", "spawn"): return f"handle<{sn}>"
                if expr.method in ("get", "remove"): return f"Option<{sn}>"
                if expr.method in ("set", "alive"): return "bool"
                if expr.method in ("len", "cap"): return "i32"
                return "void"
            if ot.startswith("map<") and ot.endswith(">") and expr.method == "get": return ot[4:-1].split(",", 1)[1]
            if ot.startswith("Option<") and ot.endswith(">"):
                inner = ot[7:-1]
                if expr.method in ("is_some", "is_none"): return "bool"
                if expr.method in ("unwrap", "unwrap_or", "expect"): return inner
                if expr.method == "ok_or" and expr.args: return f"Result<{inner},{_infer_light(expr.args[0], env)}>"
            if ot.startswith("Result<") and ot.endswith(">"):
                r_args = _split_top_level_args(ot[7:-1])
                if len(r_args) == 2:
                    if expr.method in ("is_ok", "is_err"): return "bool"
                    if expr.method in ("unwrap", "unwrap_or", "expect"): return r_args[0]
                    if expr.method == "unwrap_err": return r_args[1]
                    if expr.method == "ok": return f"Option<{r_args[0]}>"
                    if expr.method == "err": return f"Option<{r_args[1]}>"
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
            if expr.cap_expr is not None:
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
                        _unify_type(p.type_name, arg_t, tparam_set, bindings, {v: k for k, v in instantiated_structs.items()})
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
                it_t = _infer_light(st.expr, local_env)
                then_env = dict(local_env)
                if isinstance(st.pattern, CallExpr) and len(st.pattern.args) == 1 and isinstance(st.pattern.args[0], Ident):
                    b_base, b_args = _parse_generic_type_str(it_t)
                    bname = st.pattern.args[0].name
                    if st.pattern.callee == "Some" and b_base == "Option" and b_args:
                        then_env[bname] = b_args[0]
                    elif st.pattern.callee == "Ok" and b_base == "Result" and len(b_args) == 2:
                        then_env[bname] = b_args[0]
                    elif st.pattern.callee == "Err" and b_base == "Result" and len(b_args) == 2:
                        then_env[bname] = b_args[1]
                _process_stmts(st.then_body, then_env)
                if st.else_body:
                    _process_stmts(st.else_body, local_env)
            elif isinstance(st, MatchStmt):
                _process_expr(st.expr, local_env)
                mt_t = _infer_light(st.expr, local_env)
                m_base, m_args = _parse_generic_type_str(mt_t)
                for arm in st.arms:
                    arm_env = dict(local_env)
                    pat = arm.pattern
                    if isinstance(pat, CallExpr) and len(pat.args) == 1 and isinstance(pat.args[0], Ident):
                        bname = pat.args[0].name
                        if pat.callee == "Some" and m_base == "Option" and m_args:
                            arm_env[bname] = m_args[0]
                        elif pat.callee == "Ok" and m_base == "Result" and len(m_args) == 2:
                            arm_env[bname] = m_args[0]
                        elif pat.callee == "Err" and m_base == "Result" and len(m_args) == 2:
                            arm_env[bname] = m_args[1]
                    if arm.guard:
                        _process_expr(arm.guard, arm_env)
                    _process_stmts(arm.body, arm_env)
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
            node.cap_expr = rw_expr(node.cap_expr, local_vars) if node.cap_expr is not None else None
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
            node.expr = rw_expr(node.expr, local_vars)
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
    _LAST_LOADED_CONSTS.clear()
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
        pkg_variants: List[str] = []
        for v in (pkg, pkg.replace("_", "-"), pkg.replace("-", "_")):
            if v not in pkg_variants:
                pkg_variants.append(v)

        cadl_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        search_pkg_roots: List[str] = [
            os.path.join(project_root, ".cadl", "packages"),
            os.path.join(project_root, "packages"),
            os.path.join(cadl_root, "packages"),
        ]
        env_home = os.environ.get("CADL_HOME", "").strip()
        if env_home:
            search_pkg_roots.append(os.path.join(env_home, "packages"))

        # 1. Explicit [dependencies] entry in cadl.toml (supports `cadl-gfx = "1.0"` or `{ path = "..." }`)
        for v in pkg_variants:
            if v in deps_cfg:
                spec = deps_cfg[v]
                if isinstance(spec, dict) and "path" in spec:
                    p = os.path.join(project_root, str(spec["path"]))
                    ent = _resolve_pkg_entry_from_dir(p, v)
                    if ent:
                        pkg_file_cache[pkg] = ent
                        return ent
                for pkg_root in search_pkg_roots:
                    for pv in pkg_variants:
                        ent = _resolve_pkg_entry_from_dir(os.path.join(pkg_root, pv), pv)
                        if ent:
                            pkg_file_cache[pkg] = ent
                            return ent

        # 2. Installed or first-party packages folder (even without explicit cadl.toml entry)
        for pkg_root in search_pkg_roots + [os.path.join(base_dir, ".cadl", "packages"), os.path.join(base_dir, "packages")]:
            for pv in pkg_variants:
                ent = _resolve_pkg_entry_from_dir(os.path.join(pkg_root, pv), pv)
                if ent:
                    pkg_file_cache[pkg] = ent
                    return ent

        # 3. Local module file or folder
        for root_cand in (project_root, base_dir):
            for pv in pkg_variants:
                for rel in (f"{pv}.cadl", os.path.join(pv, "src", "lib.cadl"), os.path.join(pv, "lib.cadl")):
                    c = os.path.join(root_cand, rel)
                    if os.path.isfile(c):
                        pkg_file_cache[pkg] = c
                        return c
        raise CadlError(
            f"Cannot find package or module '{pkg}'",
            req_from[0], req_from[1],
            f'Add {pkg} = "1.0" under [dependencies] in cadl.toml, install with cadlc add {pkg}, or place {pkg}.cadl in your project.',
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
    _LAST_LOADED_CONSTS[:] = all_consts
    all_enums, all_structs, all_externs, all_funcs, all_traits, all_impls = monomorphize_program(
        all_enums, all_structs, all_externs, all_funcs, all_traits, all_impls
    )
    return all_enums, all_structs, all_externs, all_funcs, all_traits, all_impls, source_map
