"""CADL Compile-Time Ownership & Move Safety Checker."""
import dataclasses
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
        self._non_send_cache: Dict[str, bool] = {}
        self._arena_depth: int = 0
        self._arena_locals: Dict[str, int] = {}
        self._local_vars: Set[str] = set()
        self._stack_ref_locals: Dict[str, Tuple[str, int]] = {}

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
            return f"pool<{getattr(expr, 'struct_name', getattr(expr, 'struct_type', ''))}>"
        if isinstance(expr, SoaAlloc):
            return f"soa<{getattr(expr, 'struct_name', getattr(expr, 'struct_type', ''))}>"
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
                    code="E0403", focus=name, label="freed a second time here",
                    notes=[(filename, st_line, 0, 0, f"note: '{name}' was first freed here")],
                )
            raise CadlError(
                f"Use-after-free of '{name}' ({qualifier} on line {st_line})",
                filename, line,
                f"'{name}' cannot be used after '.free()'. Reassign '{name}' to a new value before using it.",
                code="E0402", focus=name, label="value used here after free",
                notes=[(filename, st_line, 0, 0, f"note: '{name}' {qualifier} here")],
            )
        if state in ("MOVED", "MAYBE_MOVED"):
            qualifier = "may have been moved" if state == "MAYBE_MOVED" else "was moved"
            dest = f" {info}" if info else ""
            if action == "free":
                raise CadlError(
                    f"Cannot free moved value '{name}' ({qualifier}{dest} on line {st_line})",
                    filename, line,
                    "Ownership was transferred; free the new owner instead.",
                    code="E0401", focus=name, label="cannot free moved value",
                    notes=[(filename, st_line, 0, 0, f"note: value {qualifier}{dest} here")],
                )
            raise CadlError(
                f"Use of moved value '{name}' ({qualifier}{dest} on line {st_line})",
                filename, line,
                f"Ownership of '{name}' (type '{ty}') was moved on line {st_line}. Use the new owner or reassign '{name}' first.",
                code="E0401", focus=name, label="value used here after move",
                notes=[(filename, st_line, 0, 0, f"note: value {qualifier}{dest} here")],
            )
        if state == "JOINED":
            if action == "join":
                raise CadlError(
                    f"Double-join of Task '{name}' (already joined on line {st_line})",
                    filename, line,
                    "A Task<T> can only be joined once. Save its result in a variable if you need it again.",
                    code="E0403", focus=name, label="task joined a second time here",
                    notes=[(filename, st_line, 0, 0, f"note: task '{name}' was first joined here")],
                )
            if action == "is_done":
                return
            raise CadlError(
                f"Use of already-joined Task '{name}' (joined on line {st_line})",
                filename, line,
                "Only '.is_done()' may be called on a Task<T> after '.join()'.",
                code="E0409", focus=name, label="task already joined",
                notes=[(filename, st_line, 0, 0, f"note: task '{name}' was joined here")],
            )
        if state == "CLOSED":
            if action == "send":
                raise CadlError(
                    f"Send on closed channel '{name}' (closed on line {st_line})",
                    filename, line,
                    "Move '.close()' after all '.send(...)' calls.",
                    code="E0409", focus=name, label="send on closed channel",
                    notes=[(filename, st_line, 0, 0, f"note: channel '{name}' was closed here")],
                )
            if action == "close":
                raise CadlError(
                    f"Double-close of channel '{name}' (already closed on line {st_line})",
                    filename, line,
                    "Close each channel at most once.",
                    code="E0403", focus=name, label="channel closed a second time here",
                    notes=[(filename, st_line, 0, 0, f"note: channel '{name}' was first closed here")],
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
                code="E0405", focus=name, label="move conflicts with deferred free",
                notes=[(filename, defer_freed[name], 0, 0, f"note: '{name}' is scheduled to be freed in 'defer' here")],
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
                code="E0403", focus=name, label="manual free conflicts with 'defer'",
                notes=[(filename, defer_freed[name], 0, 0, f"note: '{name}' is also freed in 'defer' here")],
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
        self._arena_depth = 0
        self._arena_locals = {}
        self._local_vars = set()
        self._stack_ref_locals = {}
        for p in fn.params:
            t = f"soa<{p.type_name}>" if p.is_soa else p.type_name
            env[p.name] = (t, "ALIVE", fn.line, "")
            self._local_vars.add(p.name)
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
            self._local_vars.add(stmt.name)
            if isinstance(stmt.expr, Ident) and stmt.expr.name in env and self.is_owned_type(env[stmt.expr.name][0]):
                src_ty = env[stmt.expr.name][0]
                self._move_ident(stmt.expr.name, env, defer_freed, stmt.filename, stmt.line, f"to '{stmt.name}'")
                ty = stmt.type_name or src_ty
                env[stmt.name] = (ty, "ALIVE", stmt.line, "")
                if stmt.expr.name in self._arena_locals:
                    self._arena_locals[stmt.name] = self._arena_locals[stmt.expr.name]
                else:
                    self._arena_locals.pop(stmt.name, None)
            else:
                self._check_expr(stmt.expr, env, defer_freed)
                ty = stmt.type_name or self._infer_expr_type(stmt.expr, env)
                env[stmt.name] = (ty, "ALIVE", stmt.line, "")
                if self._arena_depth > 0 and isinstance(stmt.expr, (SoaAlloc, PoolAlloc)):
                    self._arena_locals[stmt.name] = stmt.line
                elif isinstance(stmt.expr, Ident) and stmt.expr.name in self._arena_locals:
                    self._arena_locals[stmt.name] = self._arena_locals[stmt.expr.name]
                else:
                    self._arena_locals.pop(stmt.name, None)
            esc_ref = self._find_stack_addr_escape(stmt.expr)
            if esc_ref:
                self._stack_ref_locals[stmt.name] = (esc_ref, stmt.line)
            elif isinstance(stmt.expr, Ident) and stmt.expr.name in self._stack_ref_locals:
                self._stack_ref_locals[stmt.name] = self._stack_ref_locals[stmt.expr.name]
            else:
                self._stack_ref_locals.pop(stmt.name, None)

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
                self._check_return_escape(stmt.expr, stmt.filename, stmt.line)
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
                        code="E0403", focus=vname, label="deferred free on already-freed value",
                        notes=[(stmt.filename, env[vname][2], 0, 0, f"note: '{vname}' was already freed here")],
                    )
                if vname in defer_freed:
                    raise CadlError(
                        f"Double-free of '{vname}': scheduled for free in 'defer' on both line {defer_freed[vname]} and line {dline}",
                        stmt.filename, dline,
                        "Keep only one deferred '.free()' for this variable.",
                        code="E0403", focus=vname, label="duplicate deferred free",
                        notes=[(stmt.filename, defer_freed[vname], 0, 0, f"note: first deferred free of '{vname}' here")],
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
                            code="E0404", focus=k, label=f"value {act} inside loop iteration",
                            notes=[(stmt.filename, stmt.line, 0, 0, "note: loop begins here")],
                        )
            merged = self._merge_envs(env, env, e_body)
            env.clear(); env.update(merged)

        elif isinstance(stmt, ArenaStmt):
            e_inner = self._clone_env(env)
            e_inner[stmt.name] = ("arena", "ALIVE", stmt.line, "")
            prev_arena_locals = dict(self._arena_locals)
            self._arena_depth += 1
            try:
                self._check_block(stmt.body, e_inner, dict(defer_freed))
            finally:
                self._arena_depth -= 1
                self._arena_locals = prev_arena_locals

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
            self._check_spawn_captures(expr.body, env, expr.filename, expr.line)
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

    def _root_ident_name(self, expr) -> Optional[str]:
        cur = expr
        while cur is not None:
            if isinstance(cur, Ident):
                return cur.name
            if isinstance(cur, (FieldAccess, IndexAccess)):
                cur = cur.obj
                continue
            return None
        return None

    def _find_stack_addr_escape(self, expr) -> Optional[str]:
        if expr is None:
            return None
        if isinstance(expr, UnaryOp) and expr.op == "&":
            root = self._root_ident_name(expr.expr)
            if root and root in self._local_vars:
                return root
            return None
        if isinstance(expr, StructLit):
            for _, fv in expr.fields:
                esc = self._find_stack_addr_escape(fv)
                if esc:
                    return esc
            return None
        if isinstance(expr, TupleLit):
            for el in expr.elems:
                esc = self._find_stack_addr_escape(el)
                if esc:
                    return esc
            return None
        if isinstance(expr, CallExpr):
            for a in expr.args:
                esc = self._find_stack_addr_escape(a)
                if esc:
                    return esc
            return None
        if isinstance(expr, TryExpr):
            return self._find_stack_addr_escape(expr.expr)
        return None

    def _check_return_escape(self, expr, filename: str, line: int):
        esc_local = self._find_stack_addr_escape(expr)
        if esc_local:
            raise CadlError(
                f"Escape error: cannot return reference '&{esc_local}' to stack-allocated local variable",
                filename,
                line,
                "Return the value by move/copy, or allocate it in a Pool<T> and return a Handle<T> instead.",
                code="E0406", focus=esc_local, label="returns reference to local variable",
            )
        if isinstance(expr, Ident) and expr.name in self._stack_ref_locals:
            target_local, ref_line = self._stack_ref_locals[expr.name]
            raise CadlError(
                f"Escape error: '{expr.name}' holds stack reference '&{target_local}' (line {ref_line}) and cannot escape this function",
                filename,
                line,
                "Return the value by move/copy, or allocate it in a Pool<T> and return a Handle<T> instead.",
                code="E0406", focus=expr.name, label="dangling stack reference escapes here",
                notes=[(filename, ref_line, 0, 0, f"note: stack reference '&{target_local}' captured here")],
            )
        if isinstance(expr, Ident) and expr.name in self._arena_locals:
            arena_line = self._arena_locals[expr.name]
            raise CadlError(
                f"Escape error: arena-allocated '{expr.name}' (line {arena_line}) cannot escape its 'arena' scope",
                filename,
                line,
                "Allocate a heap-backed Pool<T>() outside the arena block if it must outlive the arena.",
                code="E0407", focus=expr.name, label="arena resource escapes scope here",
                notes=[(filename, arena_line, 0, 0, f"note: '{expr.name}' was allocated inside the arena here")],
            )
        if self._arena_depth > 0 and isinstance(expr, (SoaAlloc, PoolAlloc)):
            raise CadlError(
                "Escape error: arena-allocated container cannot escape its 'arena' scope",
                filename,
                line,
                "Allocate a heap-backed Pool<T>() outside the arena block if it must outlive the arena.",
                code="E0407", label="arena container escapes here",
            )

    def _is_non_send_type(self, t: str, _visiting: Optional[Set[str]] = None) -> bool:
        if not t:
            return False
        t = t.strip()
        if t in self._non_send_cache:
            return self._non_send_cache[t]
        if t.startswith("chan<") or t.startswith("handle<") or t.startswith("Handle<"):
            self._non_send_cache[t] = False
            return False
        if (
            t.startswith("*")
            or t.startswith("vec<")
            or t.startswith("map<")
            or t.startswith("pool<")
            or t.startswith("Pool<")
            or t.startswith("soa<")
            or t.startswith("Task<")
        ):
            self._non_send_cache[t] = True
            return True
        if t.startswith("[") and ";" in t and t.endswith("]"):
            inner = t[1:-1].rsplit(";", 1)[0].strip()
            res = self._is_non_send_type(inner, _visiting)
            self._non_send_cache[t] = res
            return res
        base = t.split("<", 1)[0].strip()
        if base in self.structs:
            vis = set(_visiting) if _visiting else set()
            if base in vis:
                return False
            vis.add(base)
            for _, ft in self.structs[base].fields:
                if self._is_non_send_type(ft, vis):
                    self._non_send_cache[t] = True
                    return True
            self._non_send_cache[t] = False
            return False
        return False

    def _check_spawn_captures(
        self,
        stmts: List[object],
        outer_env: Dict[str, Tuple[str, str, int, str]],
        filename: str,
        spawn_line: int,
    ):
        spawn_locals: Set[str] = set()

        def walk_expr(e):
            if e is None:
                return
            if isinstance(e, Ident):
                nm = e.name
                if nm not in spawn_locals and nm in outer_env:
                    ty = outer_env[nm][0]
                    if self._is_non_send_type(ty):
                        raise CadlError(
                            f"Concurrency safety error: cannot capture non-Send mutable value '{nm}' (type '{ty}') inside 'spawn'",
                            getattr(e, "filename", filename),
                            getattr(e, "line", spawn_line),
                            "Communicate between tasks via 'chan<T>', or share only value types and Handle<T>.",
                            code="E0408", col=getattr(e, "col", 0), end_col=getattr(e, "end_col", 0),
                            focus=nm, label=f"non-Send value '{nm}' captured here",
                            notes=[(filename, spawn_line, 0, 0, "note: task spawned here")],
                        )
                return
            if isinstance(e, UnaryOp):
                if e.op == "&":
                    root = self._root_ident_name(e.expr)
                    if root and root not in spawn_locals and root in outer_env:
                        raise CadlError(
                            f"Concurrency safety error: cannot take stack reference '&{root}' to outer variable inside 'spawn'",
                            getattr(e, "filename", filename),
                            getattr(e, "line", spawn_line),
                            "Pass a copy of the value or communicate via 'chan<T>'.",
                            code="E0408", col=getattr(e, "col", 0), end_col=getattr(e, "end_col", 0),
                            focus=root, label="stack reference captured across thread boundary",
                            notes=[(filename, spawn_line, 0, 0, "note: task spawned here")],
                        )
                walk_expr(e.expr)
                return
            if isinstance(e, ClosureExpr):
                saved = set(spawn_locals)
                for p in e.params:
                    spawn_locals.add(p.name)
                if isinstance(e.body, list):
                    walk_stmts(e.body)
                else:
                    walk_expr(e.body)
                spawn_locals.clear()
                spawn_locals.update(saved)
                return
            if isinstance(e, SpawnExpr):
                walk_stmts(e.body)
                return
            if dataclasses.is_dataclass(e):
                for fld in dataclasses.fields(e):
                    if fld.name in ("filename", "line", "op", "field", "method", "struct_name", "type_name", "callee"):
                        continue
                    val = getattr(e, fld.name)
                    if isinstance(val, list):
                        for item in val:
                            if isinstance(item, tuple):
                                for sub in item:
                                    if dataclasses.is_dataclass(sub):
                                        walk_expr(sub)
                            elif dataclasses.is_dataclass(item):
                                walk_expr(item)
                    elif dataclasses.is_dataclass(val):
                        walk_expr(val)

        def walk_stmts(block: List[object]):
            for st in block:
                if isinstance(st, LetStmt):
                    walk_expr(st.expr)
                    spawn_locals.add(st.name)
                elif isinstance(st, LetTupleStmt):
                    walk_expr(st.expr)
                    for nm in st.names:
                        spawn_locals.add(nm)
                elif isinstance(st, AssignStmt):
                    root = self._root_ident_name(st.target)
                    if root and root not in spawn_locals and root in outer_env:
                        raise CadlError(
                            f"Concurrency safety error: cannot mutate outer variable '{root}' inside 'spawn'",
                            getattr(st, "filename", filename),
                            getattr(st, "line", spawn_line),
                            "Send updates back to the parent task via 'chan<T>' or return a value from 'spawn'.",
                            code="E0408", col=getattr(st, "col", 0), end_col=getattr(st, "end_col", 0),
                            focus=root, label="outer variable mutated inside 'spawn'",
                            notes=[(filename, spawn_line, 0, 0, "note: task spawned here")],
                        )
                    walk_expr(st.target)
                    walk_expr(st.expr)
                elif isinstance(st, ExprStmt):
                    walk_expr(st.expr)
                elif isinstance(st, ReturnStmt):
                    walk_expr(st.expr)
                elif isinstance(st, IfStmt):
                    walk_expr(st.cond)
                    saved = set(spawn_locals)
                    walk_stmts(st.then_body)
                    spawn_locals.clear(); spawn_locals.update(saved)
                    if st.else_body:
                        walk_stmts(st.else_body)
                        spawn_locals.clear(); spawn_locals.update(saved)
                elif isinstance(st, IfLetStmt):
                    walk_expr(st.expr)
                    saved = set(spawn_locals)
                    if getattr(st.pattern, "bindings", None):
                        for b in st.pattern.bindings:
                            if b != "_":
                                spawn_locals.add(b)
                    elif getattr(st.pattern, "var_name", None):
                        spawn_locals.add(st.pattern.var_name)
                    walk_stmts(st.then_body)
                    spawn_locals.clear(); spawn_locals.update(saved)
                    if st.else_body:
                        walk_stmts(st.else_body)
                        spawn_locals.clear(); spawn_locals.update(saved)
                elif isinstance(st, MatchStmt):
                    walk_expr(st.expr)
                    saved = set(spawn_locals)
                    for arm in st.arms:
                        pat = getattr(arm, "pattern", None)
                        if pat is not None:
                            for b in (getattr(pat, "bindings", None) or []):
                                if b != "_":
                                    spawn_locals.add(b)
                            if getattr(pat, "var_name", None) and pat.var_name != "_":
                                spawn_locals.add(pat.var_name)
                        if getattr(arm, "guard", None):
                            walk_expr(arm.guard)
                        body = getattr(arm, "body", None)
                        if isinstance(body, list):
                            walk_stmts(body)
                        elif body is not None:
                            walk_expr(body)
                        spawn_locals.clear(); spawn_locals.update(saved)
                elif isinstance(st, WhileStmt):
                    walk_expr(st.cond)
                    saved = set(spawn_locals)
                    walk_stmts(st.body)
                    spawn_locals.clear(); spawn_locals.update(saved)
                elif isinstance(st, ForInStmt):
                    walk_expr(st.iterable)
                    saved = set(spawn_locals)
                    spawn_locals.add(st.var)
                    if st.index_var:
                        spawn_locals.add(st.index_var)
                    walk_stmts(st.body)
                    spawn_locals.clear(); spawn_locals.update(saved)
                elif isinstance(st, ArenaStmt):
                    walk_expr(st.size_expr)
                    saved = set(spawn_locals)
                    spawn_locals.add(st.name)
                    walk_stmts(st.body)
                    spawn_locals.clear(); spawn_locals.update(saved)
                elif isinstance(st, DeferStmt):
                    walk_stmts(st.body)

        walk_stmts(stmts)
