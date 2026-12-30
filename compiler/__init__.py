"""CADL v11 Modular Compiler Package."""
from .errors import CadlError, format_error
from .lexer import Token, lex
from .parser import Parser
from .loader import load_program
from .typecheck import TypeChecker
from .ownership import OwnershipChecker
from .codegen_c import CCodegen
from .cli import main

__all__ = [
    "CadlError",
    "format_error",
    "Token",
    "lex",
    "Parser",
    "load_program",
    "TypeChecker",
    "OwnershipChecker",
    "CCodegen",
    "main",
]
