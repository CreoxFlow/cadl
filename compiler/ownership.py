"""CADL Compile-Time Ownership & Move Safety Checker."""
from typing import Dict, List, Optional, Set, Tuple

from .ast import *
from .errors import CadlError
from .builtins_spec import BUILTIN_SIGS
from .typecheck import TypeChecker
from .loader import _is_array_type, _is_tuple_type, _split_tuple_types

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
            if isinstance(stmt.pattern, CallExpr):
                for _pa in stmt.pattern.args:
                    if isinstance(_pa, Ident) and _pa.name != "_":
                        e_then[_pa.name] = ("", "ALIVE", stmt.line, "")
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
