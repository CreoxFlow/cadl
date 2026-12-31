"""CADL AST node definitions."""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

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
    col: int = 0
    end_col: int = 0

@dataclass
class FromImportDecl:
    target: str
    items: List[Tuple[str, Optional[str]]]  # [(orig_name, alias_or_none), ...]
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class UseDecl:
    pkg: str
    items: List[Tuple[str, Optional[str]]]  # [(orig_name, alias_or_none), ...]
    is_glob: bool
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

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
    col: int = 0
    end_col: int = 0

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
    col: int = 0
    end_col: int = 0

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
    col: int = 0
    end_col: int = 0

@dataclass
class TraitDecl:
    name: str
    methods: List[TraitMethodSig]
    filename: str
    line: int
    is_pub: bool = False
    col: int = 0
    end_col: int = 0

@dataclass
class ImplDecl:
    target_type: str
    trait_name: Optional[str]
    methods: List["FnDecl"]
    filename: str
    line: int
    type_params: List[str] = field(default_factory=list)
    type_bounds: Dict[str, List[str]] = field(default_factory=dict)
    col: int = 0
    end_col: int = 0

@dataclass
class ExternFnDecl:
    name: str
    params: List[Param]
    ret_type: str
    abi: str
    filename: str
    line: int
    is_c_import: bool = False
    col: int = 0
    end_col: int = 0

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
    col: int = 0
    end_col: int = 0

@dataclass
class LetStmt:
    name: str
    type_name: Optional[str]
    expr: object
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class LetTupleStmt:
    names: List[str]
    type_names: List[Optional[str]]
    expr: object
    filename: str
    line: int
    tuple_type: Optional[str] = None
    col: int = 0
    end_col: int = 0

@dataclass
class ArenaStmt:
    name: str
    size_expr: object
    body: list
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class AssignStmt:
    target: object
    op: str
    expr: object
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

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
    col: int = 0
    end_col: int = 0

@dataclass
class WhileStmt:
    cond: object
    body: list
    filename: str
    line: int
    label: Optional[str] = None
    col: int = 0
    end_col: int = 0

@dataclass
class ConstDecl:
    name: str
    type_name: str
    expr: object
    filename: str
    line: int
    is_pub: bool = False
    col: int = 0
    end_col: int = 0

@dataclass
class TypeAliasDecl:
    name: str
    target_type: str
    filename: str
    line: int
    is_pub: bool = False
    col: int = 0
    end_col: int = 0

@dataclass
class IfStmt:
    cond: object
    then_body: list
    else_body: Optional[list]
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class IfLetStmt:
    pattern: object
    expr: object
    then_body: list
    else_body: Optional[list]
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class MatchArm:
    pattern: Optional[object]  # None means wildcard '_'
    body: list
    filename: str
    line: int
    guard: Optional[object] = None
    alt_patterns: List[object] = field(default_factory=list)
    col: int = 0
    end_col: int = 0

@dataclass
class MatchStmt:
    expr: object
    arms: List[MatchArm]
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class ReturnStmt:
    expr: Optional[object]
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class BreakStmt:
    filename: str
    line: int
    label: Optional[str] = None
    col: int = 0
    end_col: int = 0

@dataclass
class ContinueStmt:
    filename: str
    line: int
    label: Optional[str] = None
    col: int = 0
    end_col: int = 0

@dataclass
class ForInStmt:
    var: str
    iterable: object
    body: list
    filename: str
    line: int
    index_var: Optional[str] = None
    label: Optional[str] = None
    col: int = 0
    end_col: int = 0


@dataclass
class DeferStmt:
    body: List[object]
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class ExprStmt:
    expr: object
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class IntLit:
    value: str
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class FloatLit:
    value: str
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class StrLit:
    value: str
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class BoolLit:
    value: str
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class NullLit:
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class Ident:
    name: str
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class EnumVariantExpr:
    enum_name: str
    variant: str
    filename: str
    line: int
    args: List[object] = field(default_factory=list)
    col: int = 0
    end_col: int = 0

@dataclass
class SoaAlloc:
    struct_name: str
    count_expr: object
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class PoolAlloc:
    struct_name: str
    cap_expr: object
    filename: str
    line: int
    col: int = 0
    end_col: int = 0


@dataclass
class VecAlloc:
    elem_type: str
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class ChanAlloc:
    elem_type: str
    cap_expr: Optional[object]
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class VecLit:
    elems: List[object]
    filename: str
    line: int
    elem_type: Optional[str] = None
    col: int = 0
    end_col: int = 0

@dataclass
class ArrayRepeatLit:
    value: object
    count: int
    filename: str
    line: int
    elem_type: Optional[str] = None
    col: int = 0
    end_col: int = 0

@dataclass
class TupleLit:
    elems: List[object]
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class FStrExpr:
    parts: List[object]
    filename: str
    line: int
    fmts: List[Optional[str]] = field(default_factory=list)
    col: int = 0
    end_col: int = 0


@dataclass
class MapAlloc:
    key_type: str
    val_type: str
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class MethodCall:
    obj: object
    method: str
    args: list
    filename: str
    line: int
    named_args: List[Tuple[str, object]] = field(default_factory=list)
    col: int = 0
    end_col: int = 0

@dataclass
class TryExpr:
    expr: object
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class SpawnExpr:
    body: List[object]
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class ClosureExpr:
    params: List[Tuple[str, Optional[str]]]  # [(name, optional_type), ...]
    body: object  # Expr or List[stmt] when is_block=True
    is_block: bool
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class UnaryOp:
    op: str
    expr: object
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class BinOp:
    op: str
    left: object
    right: object
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class StructLit:
    struct_name: str
    fields: List[Tuple[str, object]]
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class CallExpr:
    callee: str
    args: list
    filename: str
    line: int
    type_args: List[str] = field(default_factory=list)
    named_args: List[Tuple[str, object]] = field(default_factory=list)
    col: int = 0
    end_col: int = 0

@dataclass
class IndirectCall:
    callee: object
    args: list
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class FieldAccess:
    obj: object
    field: str
    filename: str
    line: int
    col: int = 0
    end_col: int = 0

@dataclass
class IndexAccess:
    obj: object
    index: object
    filename: str
    line: int
    col: int = 0
    end_col: int = 0
