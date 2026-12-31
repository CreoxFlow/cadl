"""CADL C99 Backend Code Generator."""
import os
import re
from typing import Dict, List, Optional, Set, Tuple

from .builtins_spec import BUILTIN_SIGS, NUMERIC_TYPES

from .ast import *
from .errors import CadlError
from .typecheck import TypeChecker
from .loader import (
    _LAST_C_IMPORTS,
    _LAST_LOADED_CONSTS,
    _dyn_trait_name,
    _is_array_type,
    _is_dyn_type,
    _is_fn_type,
    _is_tuple_type,
    _mangle_type_atom,
    _parse_generic_type_str,
    _split_array_type,
    _split_fn_type,
    _BINOP_METHOD,
    _resolve_call_args,
    _split_top_level_args,
    _split_tuple_types,
    lower_impls,
)
from .runtime_c import C_RUNTIME_HEADER, C_LEGACY_3D_RUNTIME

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
        return (
            (cadl_type.startswith("vec<") and cadl_type.endswith(">"))
            or (cadl_type.startswith("map<") and cadl_type.endswith(">"))
            or (cadl_type.startswith("pool<") and cadl_type.endswith(">"))
        )

    def _free_fn_for(self, cadl_type: str) -> str:
        if cadl_type == "vec<str>":
            return "Vec_str_free"
        if cadl_type.startswith("vec<") and cadl_type.endswith(">"):
            return f"{self.vec_mangle(cadl_type[4:-1])}_free"
        if cadl_type.startswith("map<") and cadl_type.endswith(">"):
            kt, vt = cadl_type[4:-1].split(",", 1)
            return f"{self.map_mangle(kt, vt)}_free"
        if cadl_type.startswith("pool<") and cadl_type.endswith(">"):
            return f"{cadl_type[5:-1]}_pool_free"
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
                if expr.method in ("spawn", "insert"):
                    return f"handle<{sname}>"
                if expr.method in ("get", "remove"):
                    return f"Option<{sname}>"
                if expr.method in ("alive", "set"):
                    return "bool"
                if expr.method in ("len", "cap"):
                    return "i32"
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
                if expr.method in ("pop", "first", "last", "remove", "swap_remove"):
                    return et
                if expr.method == "is_empty":
                    return "bool"
                return "void"
            if ot.startswith("map<") and ot.endswith(">"):
                kt, vt = ot[4:-1].split(",", 1)
                if expr.method in ("get", "get_or"):
                    return vt
                if expr.method in ("has", "del", "is_empty"):
                    return "bool"
                if expr.method == "keys":
                    return f"vec<{kt}>"
                if expr.method == "values":
                    return f"vec<{vt}>"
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
            if expr.op == "&":
                return "ptr"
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
            if expr.callee == "hot_state_sync_in":
                return "i32"
            if expr.callee == "hot_state_sync_out":
                return "void"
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
            if expr.callee in ("input", "read_line"):
                return "str"
            if expr.callee == "read_int":
                return "i32"
            if expr.callee == "read_i64":
                return "i64"
            if expr.callee in ("read_float", "read_f32"):
                return "f32"
            if expr.callee == "read_f64":
                return "f64"
            if expr.callee == "read_bool":
                return "bool"
            if expr.callee == "pause":
                return "void"
            if expr.callee in ("to_str", "to_i32", "to_i64", "to_f32", "to_f64", "to_bool"):
                return expr.callee[3:]
            if expr.callee == "abs" and expr.args:
                return self.infer_type(expr.args[0])
            if expr.callee in ("min", "max") and len(expr.args) == 2:
                t1, t2 = self.infer_type(expr.args[0]), self.infer_type(expr.args[1])
                if "f64" in (t1, t2): return "f64"
                if "f32" in (t1, t2): return "f32"
                if "i64" in (t1, t2): return "i64"
                return "i32"
            if expr.callee == "len":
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
        if self._uses_legacy_3d():
            self.lines.append(C_LEGACY_3D_RUNTIME)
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

        # Emit structs, SoA twins & Phase 2B struct-safe hot_state sync helpers
        _hot_prim = {"i32", "i64", "f32", "f64", "bool", "str"}
        for s in self.structs.values():
            if not getattr(s, "is_c_import", False):
                self.emit(f"struct {s.name} {{")
                self.indent += 1
                for fname, ftype in s.fields:
                    self.emit(f"{self.c_type(ftype)} {fname};")
                self.indent -= 1
                self.emit("};")
                hot_fields = [(fn, ft) for fn, ft in s.fields if ft in _hot_prim]
                if hot_fields:
                    schema_str = ",".join(f"{fn}:{ft}" for fn, ft in hot_fields)
                    self.emit(f"static inline int32_t _cadl_hot_sync_in_{s.name}(void *st, int32_t ver, {s.name} *s) {{")
                    self.indent += 1
                    self.emit("if (!st || !s) return 0;")
                    for idx_hf, (fn, _) in enumerate(hot_fields):
                        self.emit(f'bool _ex_{idx_hf} = hot_state_has(st, "{fn}");')
                    self.emit(f'int32_t _mig = hot_state_migrate(st, ver, "{schema_str}");')
                    for idx_hf, (fn, ft) in enumerate(hot_fields):
                        self.emit(f'if (_ex_{idx_hf}) s->{fn} = hot_state_get_field_{ft}(st, "{fn}");')
                        self.emit(f'else hot_state_set_field_{ft}(st, "{fn}", s->{fn});')
                    self.emit("return _mig;")
                    self.indent -= 1
                    self.emit("}")
                    self.emit(f"static inline void _cadl_hot_sync_out_{s.name}(void *st, const {s.name} *s) {{")
                    self.indent += 1
                    self.emit("if (!st || !s) return;")
                    for fn, ft in hot_fields:
                        self.emit(f'hot_state_set_field_{ft}(st, "{fn}", s->{fn});')
                    self.indent -= 1
                    self.emit("}")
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

            # Safe O(1) Free-List Generational Entity Pool (supports both arena-backed and auto-growing heap-backed)
            self._emit_pool_helpers(s.name, s.name)

        # Emit primitive generational Pool<T> helpers
        for _ptag, _pct in (("i32", "int32_t"), ("i64", "int64_t"), ("f32", "float"), ("f64", "double"), ("bool", "bool"), ("str", "const char *")):
            self._emit_pool_helpers(_ptag, _pct)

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
        for kt, vt in map_pairs:
            if kt != "str" and kt not in vec_elems:
                vec_elems.append(kt)
            if vt != "str" and vt not in vec_elems:
                vec_elems.append(vt)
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
                self.emit(f"static inline {ct} {on}_expect({on} o, const char *msg) {{ if (!o.is_some) {{ fprintf(stderr, \"CADL Panic: %s\\n\", msg); _CADL_PANIC_EXIT(); }} return o.val; }}")
                self.emit(f"static inline {ct} {on}_expect_dbg({on} o, const char *msg, const char *f, int line) {{ if (!o.is_some) {{ fprintf(stderr, \"CADL Debug Panic [%s:%d]: %s\\n\", f, line, msg); _CADL_PANIC_EXIT(); }} return o.val; }}")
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
                self.emit(f"static inline {ct_ok} {rn}_expect({rn} r, const char *msg) {{ if (!r.is_ok) {{ fprintf(stderr, \"CADL Panic: %s\\n\", msg); _CADL_PANIC_EXIT(); }} return r.val; }}")
                self.emit(f"static inline {ct_ok} {rn}_expect_dbg({rn} r, const char *msg, const char *f, int line) {{ if (!r.is_ok) {{ fprintf(stderr, \"CADL Debug Panic [%s:%d]: %s\\n\", f, line, msg); _CADL_PANIC_EXIT(); }} return r.val; }}")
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
            self.emit(f"static inline bool {vn}_is_empty({vn} v) {{ return !v || v->len == 0; }}")
            self.emit(f"static inline {ct} {vn}_first({vn} v) {{ return *{vn}_at(v, 0); }}")
            self.emit(f"static inline {ct} {vn}_last({vn} v) {{ return *{vn}_at(v, v ? v->len - 1 : 0); }}")
            self.emit(f"static inline void {vn}_reserve({vn} v, int32_t n) {{ if (!v || n <= v->cap) return; v->cap = n; v->data = ({ct} *)realloc(v->data, (size_t)v->cap * sizeof({ct})); }}")
            self.emit(f"static inline void {vn}_extend({vn} v, {vn} o) {{ if (!v || !o || o->len <= 0) return; if (v->len + o->len > v->cap) {{ int32_t nc = v->cap > 0 ? v->cap : 8; while (nc < v->len + o->len) nc *= 2; {vn}_reserve(v, nc); }} memcpy(v->data + v->len, o->data, (size_t)o->len * sizeof({ct})); v->len += o->len; }}")
            self.emit(f"static inline void {vn}_reverse({vn} v) {{ if (!v || v->len <= 1) return; for (int32_t i = 0, j = v->len - 1; i < j; i++, j--) {{ {ct} t = v->data[i]; v->data[i] = v->data[j]; v->data[j] = t; }} }}")
            self.emit(f"static inline {ct} {vn}_remove({vn} v, int32_t i) {{ {ct} val = *{vn}_at(v, i); if (i < v->len - 1) memmove(&v->data[i], &v->data[i + 1], (size_t)(v->len - 1 - i) * sizeof({ct})); v->len--; return val; }}")
            self.emit(f"static inline {ct} {vn}_swap_remove({vn} v, int32_t i) {{ {ct} val = *{vn}_at(v, i); v->data[i] = v->data[--v->len]; return val; }}")
            if self.debug:
                self.emit(f"static inline {ct} *{vn}_at_dbg({vn} v, int32_t i, const char *f, int line) {{")
                self.indent += 1
                self.emit(f'if (!v || i < 0 || i >= v->len) {{ fprintf(stderr, "CADL Debug Panic [%s:%d]: vec<{et}> index %d out of bounds (len %d)\\n", f, line, i, v ? v->len : 0); _CADL_PANIC_EXIT(); }}')
                self.emit("return &v->data[i];")
                self.indent -= 1
                self.emit("}")
            self.emit()

        # Emit open-addressing hash maps Map_<K>_<V> (str and integer keys)
        for kt, vt in map_pairs:
            mn = self.map_mangle(kt, vt)
            ct = self.c_type(vt)
            is_str_key = (kt == "str")
            k_field_t = "char *" if is_str_key else self.c_type(kt)
            k_param_t = "const char *" if is_str_key else self.c_type(kt)
            k_vec = "Vec_str" if is_str_key else self.vec_mangle(kt)
            v_vec = "Vec_str" if vt == "str" else self.vec_mangle(vt)
            self.emit(f"// Hash map map<{kt}, {vt}> (open addressing, auto-resizing)")
            self.emit(f"struct {mn}_Data {{ int32_t len; int32_t cap; uint8_t *state; {k_field_t} *keys; {ct} *vals; }};")
            if (kt, vt) not in _fwd_maps:
                self.emit(f"typedef struct {mn}_Data {mn}_Data;")
                self.emit(f"typedef {mn}_Data *{mn};")
            self.emit(f"static inline {mn} {mn}_create(void) {{")
            self.indent += 1
            self.emit(f"{mn} m = ({mn})malloc(sizeof({mn}_Data));")
            self.emit("m->len = 0; m->cap = 16;")
            self.emit("m->state = (uint8_t *)calloc((size_t)m->cap, 1);")
            self.emit(f"m->keys = ({k_field_t} *)calloc((size_t)m->cap, sizeof({k_field_t}));")
            self.emit(f"m->vals = ({ct} *)calloc((size_t)m->cap, sizeof({ct}));")
            if self.debug:
                self.emit("cadl_dbg_track_alloc();")
            self.emit("return m;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline void {mn}_rehash({mn} m, int32_t new_cap) {{")
            self.indent += 1
            self.emit("uint8_t *ns = (uint8_t *)calloc((size_t)new_cap, 1);")
            self.emit(f"{k_field_t} *nk = ({k_field_t} *)calloc((size_t)new_cap, sizeof({k_field_t}));")
            self.emit(f"{ct} *nv = ({ct} *)calloc((size_t)new_cap, sizeof({ct}));")
            self.emit("uint32_t mask = (uint32_t)(new_cap - 1);")
            self.emit("for (int32_t i = 0; i < m->cap; i++) {")
            self.indent += 1
            self.emit("if (m->state[i] == 1) {")
            self.indent += 1
            if is_str_key:
                self.emit("uint32_t idx = _cadl_hash_str(m->keys[i]) & mask;")
            else:
                self.emit("uint32_t idx = _cadl_hash_u64((uint64_t)m->keys[i]) & mask;")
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
            self.emit(f"static inline void {mn}_set({mn} m, {k_param_t} key, {ct} val) {{")
            self.indent += 1
            if is_str_key:
                self.emit('if (!key) key = "";')
            self.emit(f"if ((m->len + 1) * 10 >= m->cap * 7) {mn}_rehash(m, m->cap * 2);")
            self.emit("uint32_t mask = (uint32_t)(m->cap - 1);")
            if is_str_key:
                self.emit("uint32_t idx = _cadl_hash_str(key) & mask;")
            else:
                self.emit("uint32_t idx = _cadl_hash_u64((uint64_t)key) & mask;")
            self.emit("int32_t first_tomb = -1;")
            self.emit("for (;;) {")
            self.indent += 1
            self.emit("if (m->state[idx] == 0) {")
            self.indent += 1
            self.emit("int32_t dst = (first_tomb >= 0) ? first_tomb : (int32_t)idx;")
            if is_str_key:
                self.emit("m->state[dst] = 1; m->keys[dst] = _cadl_strdup(key); m->vals[dst] = val; m->len++; return;")
            else:
                self.emit("m->state[dst] = 1; m->keys[dst] = key; m->vals[dst] = val; m->len++; return;")
            self.indent -= 1
            self.emit("} else if (m->state[idx] == 2) {")
            self.indent += 1
            self.emit("if (first_tomb < 0) first_tomb = (int32_t)idx;")
            self.indent -= 1
            if is_str_key:
                self.emit("} else if (strcmp(m->keys[idx], key) == 0) {")
            else:
                self.emit("} else if (m->keys[idx] == key) {")
            self.indent += 1
            self.emit("m->vals[idx] = val; return;")
            self.indent -= 1
            self.emit("}")
            self.emit("idx = (idx + 1u) & mask;")
            self.indent -= 1
            self.emit("}")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline int32_t {mn}_find({mn} m, {k_param_t} key) {{")
            self.indent += 1
            if is_str_key:
                self.emit("if (!m || !key) return -1;")
            else:
                self.emit("if (!m) return -1;")
            self.emit("uint32_t mask = (uint32_t)(m->cap - 1);")
            if is_str_key:
                self.emit("uint32_t idx = _cadl_hash_str(key) & mask;")
            else:
                self.emit("uint32_t idx = _cadl_hash_u64((uint64_t)key) & mask;")
            self.emit("for (int32_t probe = 0; probe < m->cap; probe++) {")
            self.indent += 1
            self.emit("if (m->state[idx] == 0) return -1;")
            if is_str_key:
                self.emit("if (m->state[idx] == 1 && strcmp(m->keys[idx], key) == 0) return (int32_t)idx;")
            else:
                self.emit("if (m->state[idx] == 1 && m->keys[idx] == key) return (int32_t)idx;")
            self.emit("idx = (idx + 1u) & mask;")
            self.indent -= 1
            self.emit("}")
            self.emit("return -1;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline bool {mn}_has({mn} m, {k_param_t} key) {{ return {mn}_find(m, key) >= 0; }}")
            self.emit(f"static inline bool {mn}_is_empty({mn} m) {{ return !m || m->len == 0; }}")
            self.emit(f"static inline {ct} *{mn}_at({mn} m, {k_param_t} key) {{")
            self.indent += 1
            self.emit(f"int32_t idx = {mn}_find(m, key);")
            if is_str_key:
                self.emit(f'if (idx < 0) {{ fprintf(stderr, "CADL Safety Panic: Key [%s] not found in map<{kt}, {vt}>!\\n", key ? key : ""); _CADL_PANIC_EXIT(); }}')
            else:
                self.emit(f'if (idx < 0) {{ fprintf(stderr, "CADL Safety Panic: Key [%lld] not found in map<{kt}, {vt}>!\\n", (long long)key); _CADL_PANIC_EXIT(); }}')
            self.emit("return &m->vals[idx];")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline {ct} {mn}_get({mn} m, {k_param_t} key) {{ return *{mn}_at(m, key); }}")
            self.emit(f"static inline {ct} {mn}_get_or({mn} m, {k_param_t} key, {ct} def) {{ int32_t idx = {mn}_find(m, key); return idx >= 0 ? m->vals[idx] : def; }}")
            self.emit(f"static inline bool {mn}_del({mn} m, {k_param_t} key) {{")
            self.indent += 1
            self.emit(f"int32_t idx = {mn}_find(m, key);")
            self.emit("if (idx < 0) return false;")
            if is_str_key:
                self.emit("free(m->keys[idx]); m->keys[idx] = NULL; m->state[idx] = 2; m->len--; return true;")
            else:
                self.emit("m->state[idx] = 2; m->len--; return true;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline {k_vec} {mn}_keys({mn} m) {{")
            self.indent += 1
            self.emit(f"{k_vec} out = {k_vec}_create();")
            self.emit("if (!m) return out;")
            self.emit("for (int32_t i = 0; i < m->cap; i++) {")
            self.indent += 1
            if is_str_key:
                self.emit(f"if (m->state[i] == 1) {{ size_t l = strlen(m->keys[i]); char *cp = _cadl_str_alloc(l + 1); memcpy(cp, m->keys[i], l + 1); {k_vec}_push(out, cp); }}")
            else:
                self.emit(f"if (m->state[i] == 1) {k_vec}_push(out, m->keys[i]);")
            self.indent -= 1
            self.emit("}")
            self.emit("return out;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline {v_vec} {mn}_values({mn} m) {{")
            self.indent += 1
            self.emit(f"{v_vec} out = {v_vec}_create();")
            self.emit("if (!m) return out;")
            self.emit("for (int32_t i = 0; i < m->cap; i++) {")
            self.indent += 1
            self.emit(f"if (m->state[i] == 1) {v_vec}_push(out, m->vals[i]);")
            self.indent -= 1
            self.emit("}")
            self.emit("return out;")
            self.indent -= 1
            self.emit("}")
            self.emit(f"static inline void {mn}_clear({mn} m) {{")
            self.indent += 1
            if is_str_key:
                self.emit("for (int32_t i = 0; i < m->cap; i++) { if (m->state[i] == 1) { free(m->keys[i]); m->keys[i] = NULL; } m->state[i] = 0; }")
            else:
                self.emit("for (int32_t i = 0; i < m->cap; i++) { m->state[i] = 0; }")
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
            cap_c = self.emit_expr(expr.cap_expr) if expr.cap_expr is not None else "64"
            if self.arena_stack:
                arena_var = self.arena_stack[-1]
                return f"{expr.struct_name}_pool_create(&{arena_var}, {cap_c})"
            return f"{expr.struct_name}_pool_create_heap({cap_c})"
        if isinstance(expr, MethodCall):
            obj_t = self.infer_type(expr.obj)
            if obj_t.startswith("pool<") and obj_t.endswith(">"):
                sname = obj_t[5:-1]
                obj_c = self.emit_expr(expr.obj)
                if expr.method == "insert":
                    return f"{sname}_pool_insert({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "spawn":
                    return f"{sname}_pool_spawn({obj_c})"
                if expr.method == "get":
                    on = self.opt_mangle(sname)
                    h_c = self.emit_expr(expr.args[0])
                    self.try_counter += 1
                    tp = f"_cadl_pg_p_{self.try_counter}"
                    th = f"_cadl_pg_h_{self.try_counter}"
                    self.emit(f"{sname}_POOL {tp} = {obj_c}; CadlHandle {th} = {h_c};")
                    return f"({sname}_pool_alive({tp}, {th}) ? (({on}){{ .is_some = true, .val = {tp}->data[{th}.idx] }}) : (({on}){{ .is_some = false }}))"
                if expr.method == "set":
                    return f"{sname}_pool_set({obj_c}, {self.emit_expr(expr.args[0])}, {self.emit_expr(expr.args[1])})"
                if expr.method == "remove":
                    on = self.opt_mangle(sname)
                    h_c = self.emit_expr(expr.args[0])
                    self.try_counter += 1
                    tp = f"_cadl_pr_p_{self.try_counter}"
                    th = f"_cadl_pr_h_{self.try_counter}"
                    tr = f"_cadl_pr_r_{self.try_counter}"
                    self.emit(f"{sname}_POOL {tp} = {obj_c}; CadlHandle {th} = {h_c}; {on} {tr} = {{ .is_some = false }};")
                    self.emit(f"if ({sname}_pool_alive({tp}, {th})) {{ {tr}.is_some = true; {tr}.val = {tp}->data[{th}.idx]; {sname}_pool_despawn({tp}, {th}); }}")
                    return tr
                if expr.method == "despawn":
                    return f"{sname}_pool_despawn({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "alive":
                    return f"{sname}_pool_alive({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "len":
                    return f"(({obj_c}) ? ({obj_c})->count : 0)"
                if expr.method == "cap":
                    return f"(({obj_c}) ? ({obj_c})->cap : 0)"
                if expr.method == "clear":
                    return f"{sname}_pool_clear({obj_c})"
                if expr.method == "free":
                    if isinstance(expr.obj, Ident):
                        return f"({sname}_pool_free({obj_c}), ({obj_c} = NULL))"
                    return f"{sname}_pool_free({obj_c})"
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
                if expr.method == "first":
                    return f"{vn}_first({obj_c})"
                if expr.method == "last":
                    return f"{vn}_last({obj_c})"
                if expr.method == "is_empty":
                    return f"{vn}_is_empty({obj_c})"
                if expr.method == "reserve":
                    return f"{vn}_reserve({obj_c}, (int32_t)({self.emit_expr(expr.args[0])}))"
                if expr.method == "extend":
                    return f"{vn}_extend({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "reverse":
                    return f"{vn}_reverse({obj_c})"
                if expr.method == "remove":
                    return f"{vn}_remove({obj_c}, (int32_t)({self.emit_expr(expr.args[0])}))"
                if expr.method == "swap_remove":
                    return f"{vn}_swap_remove({obj_c}, (int32_t)({self.emit_expr(expr.args[0])}))"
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
                if expr.method == "get_or":
                    return f"{mn}_get_or({obj_c}, {self.emit_expr(expr.args[0])}, {self._emit_coerced(expr.args[1], vt)})"
                if expr.method == "has":
                    return f"{mn}_has({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "del":
                    return f"{mn}_del({obj_c}, {self.emit_expr(expr.args[0])})"
                if expr.method == "is_empty":
                    return f"{mn}_is_empty({obj_c})"
                if expr.method == "keys":
                    return f"{mn}_keys({obj_c})"
                if expr.method == "values":
                    return f"{mn}_values({obj_c})"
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
                if expr.method == "expect":
                    msg_c = self.emit_expr(expr.args[0])
                    if self.debug:
                        fn_esc = expr.filename.replace("\\", "/")
                        return f'{on}_expect_dbg({obj_c}, {msg_c}, "{fn_esc}", {expr.line})'
                    return f"{on}_expect({obj_c}, {msg_c})"
                if expr.method == "ok_or":
                    err_t = self.infer_type(expr.args[0])
                    rn = self.res_mangle(obj_t[7:-1], err_t)
                    err_c = self.emit_expr(expr.args[0])
                    self.try_counter += 1
                    tv = f"_cadl_okor_{self.try_counter}"
                    self.emit(f"{on} {tv} = {obj_c};")
                    return f"({tv}.is_some ? (({rn}){{ .is_ok = true, .val = {tv}.val }}) : (({rn}){{ .is_ok = false, .err = {err_c} }}))"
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
                if expr.method == "expect":
                    msg_c = self.emit_expr(expr.args[0])
                    if self.debug:
                        fn_esc = expr.filename.replace("\\", "/")
                        return f'{rn}_expect_dbg({obj_c}, {msg_c}, "{fn_esc}", {expr.line})'
                    return f"{rn}_expect({obj_c}, {msg_c})"
                if expr.method == "unwrap_err":
                    if self.debug:
                        fn_esc = expr.filename.replace("\\", "/")
                        return f'{rn}_unwrap_err_dbg({obj_c}, "{fn_esc}", {expr.line})'
                    return f"{rn}_unwrap_err({obj_c})"
                if expr.method == "ok":
                    on = self.opt_mangle(ok_t)
                    self.try_counter += 1
                    tv = f"_cadl_rok_{self.try_counter}"
                    self.emit(f"{rn} {tv} = {obj_c};")
                    return f"({tv}.is_ok ? (({on}){{ .is_some = true, .val = {tv}.val }}) : (({on}){{ .is_some = false }}))"
                if expr.method == "err":
                    on = self.opt_mangle(err_t)
                    self.try_counter += 1
                    tv = f"_cadl_rerr_{self.try_counter}"
                    self.emit(f"{rn} {tv} = {obj_c};")
                    return f"(!{tv}.is_ok ? (({on}){{ .is_some = true, .val = {tv}.err }}) : (({on}){{ .is_some = false }}))"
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
            if expr.op == "&":
                return f"((void *)&({self.emit_expr(expr.expr)}))"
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
            if expr.callee == "hot_state_sync_in":
                st_c = self.emit_expr(expr.args[0])
                ver_c = self.emit_expr(expr.args[1])
                s_c = self.emit_expr(expr.args[2])
                s_t = self.infer_type(expr.args[2])
                return f"_cadl_hot_sync_in_{s_t}({st_c}, {ver_c}, &({s_c}))"
            if expr.callee == "hot_state_sync_out":
                st_c = self.emit_expr(expr.args[0])
                s_c = self.emit_expr(expr.args[1])
                s_t = self.infer_type(expr.args[1])
                return f"_cadl_hot_sync_out_{s_t}({st_c}, &({s_c}))"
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
            if expr.callee in ("input", "read_line", "read_int", "read_i64", "read_float", "read_f32", "read_f64", "read_bool", "pause"):
                fn_map = {
                    "input": "_cadl_input", "read_line": "_cadl_input",
                    "read_int": "_cadl_read_int", "read_i64": "_cadl_read_i64",
                    "read_float": "_cadl_read_float", "read_f32": "_cadl_read_float",
                    "read_f64": "_cadl_read_f64", "read_bool": "_cadl_read_bool",
                    "pause": "_cadl_pause",
                }
                prompt_c = self.emit_expr(expr.args[0]) if expr.args else '""'
                return f"{fn_map[expr.callee]}({prompt_c})"
            if expr.callee == "rand":
                return f"_cadl_rand_int({self.emit_expr(expr.args[0])}, {self.emit_expr(expr.args[1])})"
            if expr.callee == "exit":
                return f"_cadl_exit({self.emit_expr(expr.args[0])})"
            if expr.callee == "to_str":
                at = self.infer_type(expr.args[0])
                ac = self.emit_expr(expr.args[0])
                return f"_cadl_to_str_{at}({ac})"
            if expr.callee == "to_i32":
                at = self.infer_type(expr.args[0])
                ac = self.emit_expr(expr.args[0])
                return f"parse_int({ac})" if at == "str" else f"((int32_t)({ac}))"
            if expr.callee == "to_i64":
                at = self.infer_type(expr.args[0])
                ac = self.emit_expr(expr.args[0])
                return f"parse_i64({ac})" if at == "str" else f"((int64_t)({ac}))"
            if expr.callee == "to_f32":
                at = self.infer_type(expr.args[0])
                ac = self.emit_expr(expr.args[0])
                return f"parse_float({ac})" if at == "str" else f"((float)({ac}))"
            if expr.callee == "to_f64":
                at = self.infer_type(expr.args[0])
                ac = self.emit_expr(expr.args[0])
                return f"parse_f64({ac})" if at == "str" else f"((double)({ac}))"
            if expr.callee == "to_bool":
                at = self.infer_type(expr.args[0])
                ac = self.emit_expr(expr.args[0])
                if at == "str":
                    return f"parse_bool({ac})"
                return f"(({ac}) != 0)"
            if expr.callee == "abs":
                at = self.infer_type(expr.args[0])
                return f"_cadl_abs_{at}({self.emit_expr(expr.args[0])})"
            if expr.callee in ("min", "max"):
                t1, t2 = self.infer_type(expr.args[0]), self.infer_type(expr.args[1])
                ct = "f64" if "f64" in (t1, t2) else ("f32" if "f32" in (t1, t2) else ("i64" if "i64" in (t1, t2) else "i32"))
                return f"_cadl_{expr.callee}_{ct}({self.emit_expr(expr.args[0])}, {self.emit_expr(expr.args[1])})"
            if expr.callee == "len":
                at = self.infer_type(expr.args[0])
                ac = self.emit_expr(expr.args[0])
                if at == "str":
                    return f"str_len({ac})"
                if _is_array_type(at):
                    _, arr_n = _split_array_type(at)
                    return str(arr_n)
                if at.startswith("Pool<"):
                    return f"(({ac})->count)"
                return f"(({ac})->len)"
            if expr.callee in ("sqrt", "sin", "cos", "tan", "atan2", "pow", "floor", "ceil", "round"):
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

    def _emit_pool_helpers(self, sn: str, c_elem: str):
        self.emit(f"typedef struct {{ int32_t cap; int32_t count; int32_t next_slot; int32_t free_top; bool heap_owned; {c_elem} *data; uint32_t *gen; uint8_t *alive; int32_t *free_list; }} {sn}_POOL_Data;")
        self.emit(f"typedef {sn}_POOL_Data *{sn}_POOL;")
        self.emit(f"static inline {sn}_POOL {sn}_pool_create(CadlArena *a, int32_t cap) {{")
        self.indent += 1
        self.emit("if (cap < 1) cap = 16;")
        self.emit(f"{sn}_POOL p = ({sn}_POOL)cadl_arena_alloc(a, sizeof({sn}_POOL_Data));")
        self.emit("p->cap = cap; p->count = 0; p->next_slot = 0; p->free_top = 0; p->heap_owned = false;")
        self.emit(f"p->data = ({c_elem} *)cadl_arena_alloc(a, (size_t)cap * sizeof({c_elem}));")
        self.emit("p->gen = (uint32_t *)cadl_arena_alloc(a, (size_t)cap * sizeof(uint32_t));")
        self.emit("p->alive = (uint8_t *)cadl_arena_alloc(a, (size_t)cap * sizeof(uint8_t));")
        self.emit("p->free_list = (int32_t *)cadl_arena_alloc(a, (size_t)cap * sizeof(int32_t));")
        self.emit(f"memset(p->data, 0, (size_t)cap * sizeof({c_elem}));")
        self.emit("memset(p->alive, 0, (size_t)cap);")
        self.emit("for (int32_t i = 0; i < cap; i++) p->gen[i] = 1u;")
        self.emit("return p;")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline {sn}_POOL {sn}_pool_create_heap(int32_t cap) {{")
        self.indent += 1
        self.emit("if (cap < 1) cap = 64;")
        self.emit(f"{sn}_POOL p = ({sn}_POOL)calloc(1, sizeof({sn}_POOL_Data));")
        self.emit("p->cap = cap; p->count = 0; p->next_slot = 0; p->free_top = 0; p->heap_owned = true;")
        self.emit(f"p->data = ({c_elem} *)calloc((size_t)cap, sizeof({c_elem}));")
        self.emit("p->gen = (uint32_t *)malloc((size_t)cap * sizeof(uint32_t));")
        self.emit("p->alive = (uint8_t *)calloc((size_t)cap, sizeof(uint8_t));")
        self.emit("p->free_list = (int32_t *)malloc((size_t)cap * sizeof(int32_t));")
        self.emit("for (int32_t i = 0; i < cap; i++) p->gen[i] = 1u;")
        self.emit("return p;")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline bool {sn}_pool_grow({sn}_POOL p) {{")
        self.indent += 1
        self.emit("if (!p || !p->heap_owned) return false;")
        self.emit("int32_t old_cap = p->cap; int32_t new_cap = old_cap < 16 ? 32 : old_cap * 2;")
        self.emit(f"p->data = ({c_elem} *)realloc(p->data, (size_t)new_cap * sizeof({c_elem}));")
        self.emit("p->gen = (uint32_t *)realloc(p->gen, (size_t)new_cap * sizeof(uint32_t));")
        self.emit("p->alive = (uint8_t *)realloc(p->alive, (size_t)new_cap * sizeof(uint8_t));")
        self.emit("p->free_list = (int32_t *)realloc(p->free_list, (size_t)new_cap * sizeof(int32_t));")
        self.emit(f"memset(p->data + old_cap, 0, (size_t)(new_cap - old_cap) * sizeof({c_elem}));")
        self.emit("memset(p->alive + old_cap, 0, (size_t)(new_cap - old_cap));")
        self.emit("for (int32_t i = old_cap; i < new_cap; i++) p->gen[i] = 1u;")
        self.emit("p->cap = new_cap; return true;")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline int32_t {sn}_pool_alloc_slot({sn}_POOL p) {{")
        self.indent += 1
        self.emit("if (!p) return -1;")
        self.emit("if (p->free_top > 0) return p->free_list[--p->free_top];")
        self.emit(f"if (p->next_slot >= p->cap && !{sn}_pool_grow(p)) return -1;")
        self.emit("return p->next_slot++;")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline CadlHandle {sn}_pool_spawn({sn}_POOL p) {{")
        self.indent += 1
        self.emit(f"int32_t idx = {sn}_pool_alloc_slot(p);")
        self.emit("if (idx < 0) { CadlHandle invalid = { -1, 0u }; return invalid; }")
        self.emit(f"p->alive[idx] = 1; p->count++; memset(&p->data[idx], 0, sizeof({c_elem}));")
        self.emit("CadlHandle h = { idx, p->gen[idx] }; return h;")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline CadlHandle {sn}_pool_insert({sn}_POOL p, {c_elem} val) {{")
        self.indent += 1
        self.emit(f"int32_t idx = {sn}_pool_alloc_slot(p);")
        self.emit("if (idx < 0) { CadlHandle invalid = { -1, 0u }; return invalid; }")
        self.emit("p->alive[idx] = 1; p->count++; p->data[idx] = val;")
        self.emit("CadlHandle h = { idx, p->gen[idx] }; return h;")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline bool {sn}_pool_alive({sn}_POOL p, CadlHandle h) {{")
        self.indent += 1
        self.emit("return p != NULL && h.idx >= 0 && h.idx < p->cap && p->alive[h.idx] && p->gen[h.idx] == h.gen;")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline bool {sn}_pool_set({sn}_POOL p, CadlHandle h, {c_elem} val) {{")
        self.indent += 1
        self.emit(f"if (!{sn}_pool_alive(p, h)) return false;")
        self.emit("p->data[h.idx] = val; return true;")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline void {sn}_pool_despawn({sn}_POOL p, CadlHandle h) {{")
        self.indent += 1
        self.emit(f"if ({sn}_pool_alive(p, h)) {{ p->alive[h.idx] = 0; p->gen[h.idx]++; p->count--; p->free_list[p->free_top++] = h.idx; }}")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline void {sn}_pool_clear({sn}_POOL p) {{")
        self.indent += 1
        self.emit("if (!p) return;")
        self.emit("for (int32_t i = 0; i < p->next_slot; i++) { if (p->alive[i]) { p->alive[i] = 0; p->gen[i]++; } }")
        self.emit("p->count = 0; p->free_top = 0; p->next_slot = 0;")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline void {sn}_pool_free({sn}_POOL p) {{")
        self.indent += 1
        self.emit("if (p && p->heap_owned) { free(p->data); free(p->gen); free(p->alive); free(p->free_list); free(p); }")
        self.indent -= 1
        self.emit("}")
        self.emit(f"static inline {c_elem} *{sn}_pool_at({sn}_POOL p, CadlHandle h) {{")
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

    def _uses_legacy_3d(self) -> bool:
        """Return True only if the program calls legacy built-in gl_*/gltf_*/ui_*/raycast_* functions."""
        prefixes = ("gl_", "gltf_", "ui_", "raycast_", "char_")
        found = False
        import dataclasses as _dc

        def walk(node):
            nonlocal found
            if found or node is None:
                return
            if isinstance(node, CallExpr):
                if node.callee.startswith(prefixes):
                    found = True
                    return
                for a in node.args:
                    walk(a)
                return
            if isinstance(node, list):
                for item in node:
                    walk(item)
                return
            if _dc.is_dataclass(node):
                for f in _dc.fields(node):
                    if f.name in ("filename", "line", "op", "type_name", "struct_name"):
                        continue
                    v = getattr(node, f.name)
                    if isinstance(v, list):
                        for item in v:
                            if isinstance(item, tuple):
                                for sub in item:
                                    if _dc.is_dataclass(sub):
                                        walk(sub)
                            elif _dc.is_dataclass(item):
                                walk(item)
                    elif _dc.is_dataclass(v):
                        walk(v)

        for fn in self.funcs.values():
            walk(fn.body)
            if found:
                return True
        return False
