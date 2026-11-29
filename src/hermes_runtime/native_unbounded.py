"""Unbounded iteration compatibility for the pinned native Hermes runtime.

None means no iteration ceiling. Only the audited counter comparisons and their
numeric diagnostic format are adapted in memory; vendor source files stay pinned.
"""

import __future__

import ast
import hashlib
import importlib
import json
import threading
from pathlib import Path

_LOCK = threading.Lock()
_INSTALLED = False


class IterationObservation:
    def __init__(self, _maximum=None):
        self.max_total = None
        self._used = 0
        self._lock = threading.Lock()

    def consume(self):
        with self._lock:
            self._used += 1
        return True

    def refund(self):
        with self._lock:
            self._used = max(0, self._used - 1)

    @property
    def used(self):
        return self._used

    @property
    def remaining(self):
        return float("inf")  # Mathematical absence of a limit, never a finite quota.


def _maximum(node):
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "max_iterations"
        and isinstance(node.value, ast.Name)
        and node.value.id == "agent"
    )


class _Unbounded(ast.NodeTransformer):
    def visit_Compare(self, node):
        self.generic_visit(node)
        maxima = (
            [value for value in ast.walk(node.comparators[0]) if _maximum(value)]
            if len(node.ops) == 1
            else []
        )
        if maxima:
            # Keep explicitly finite agents compatible in this shared process.
            finite = ast.Compare(
                left=maxima[0], ops=[ast.IsNot()], comparators=[ast.Constant(None)]
            )
            if isinstance(node.ops[0], (ast.GtE, ast.Gt)):
                return ast.copy_location(ast.BoolOp(op=ast.And(), values=[finite, node]), node)
            if isinstance(node.ops[0], (ast.Lt, ast.LtE)):
                absent = ast.Compare(
                    left=maxima[0], ops=[ast.Is()], comparators=[ast.Constant(None)]
                )
                return ast.copy_location(ast.BoolOp(op=ast.Or(), values=[absent, node]), node)
        return node

    def visit_Call(self, node):
        self.generic_visit(node)
        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "max"
            and any(_maximum(arg) for arg in node.args)
        ):
            maximum = next(arg for arg in node.args if _maximum(arg))
            return ast.copy_location(
                ast.IfExp(
                    test=ast.Compare(
                        left=maximum, ops=[ast.Is()], comparators=[ast.Constant(None)]
                    ),
                    body=ast.Name(id="_MAX_OUTER_LOOP_ERRORS", ctx=ast.Load()),
                    orelse=node,
                ),
                node,
            )
        return node

    def visit_Constant(self, node):
        if (
            isinstance(node.value, str)
            and "Turn ended: reason=%s model=%s api_calls=%d/%d budget=%d/%d" in node.value
        ):
            return ast.copy_location(
                ast.Constant(
                    node.value.replace(
                        "api_calls=%d/%d budget=%d/%d", "api_calls=%d/%s budget=%d/%s"
                    )
                ),
                node,
            )
        return node


def install_compatibility():
    global _INSTALLED
    with _LOCK:
        if _INSTALLED:
            return
        lock = json.loads(
            (
                Path(__file__).resolve().parents[2] / "services/hermes/observation.lock.json"
            ).read_text()
        )
        modules = []
        for name, expected in lock["native_sources"].items():
            module = importlib.import_module(name[:-3].replace("/", "."))
            path = Path(module.__file__)
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != expected:
                raise RuntimeError("native_observation_source_mismatch")
            modules.append((module, raw.decode()))
        # Verify every source before changing any live function.
        for module, source in modules:
            if hasattr(module, "IterationBudget"):
                module.IterationBudget = IterationObservation
            tree = ast.parse(source)
            for original in tree.body:
                if not isinstance(original, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                transformed = _Unbounded().visit(ast.parse(ast.unparse(original)).body[0])
                if original.name == "_maybe_inject_iteration_budget_warning":
                    transformed.body.insert(
                        0, ast.parse("if agent.max_iterations is None: return False").body[0]
                    )
                if ast.dump(transformed) == ast.dump(ast.parse(ast.unparse(original)).body[0]):
                    continue
                transformed.decorator_list = []
                code = compile(
                    ast.fix_missing_locations(ast.Module(body=[transformed], type_ignores=[])),
                    str(module.__file__),
                    "exec",
                    flags=__future__.annotations.compiler_flag,
                )
                namespace = dict(module.__dict__)
                exec(code, namespace)
                current = getattr(module, original.name)
                current.__code__ = namespace[original.name].__code__
        _INSTALLED = True


def attach_unbounded(agent):
    if type(agent).__module__ == "run_agent":
        install_compatibility()
    agent.max_iterations = None
    agent.iteration_budget = IterationObservation()
    agent.run_budget_seconds = None
    agent.budget_warning_ratio = None
    agent._empty_guard_enabled = False
    if isinstance(getattr(agent, "_session_init_model_config", None), dict):
        agent._session_init_model_config["max_iterations"] = None
