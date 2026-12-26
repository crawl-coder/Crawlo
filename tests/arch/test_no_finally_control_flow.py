"""架构守护：finally 块中不得出现 return / break / continue（PEP 765）。

Python 3.14 对此发 SyntaxWarning（``-W error`` 下编译失败），且会静默吞掉正在传播的异常。
用 ast 扫描，在任何 Python 版本上都能拦住。
"""

import ast
import os

CRAWLO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "crawlo")
)


class _FinallyVisitor(ast.NodeVisitor):
    def __init__(self):
        self.hits = []

    def visit_Try(self, node):
        for stmt in node.finalbody:
            self._scan(stmt, in_loop=False)
        self.generic_visit(node)

    visit_TryStar = visit_Try

    def _scan(self, node, in_loop):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return  # 嵌套函数里的 return 不属于 finally
        if isinstance(node, ast.ClassDef):
            return
        if isinstance(node, ast.Return):
            self.hits.append((node.lineno, "return"))
        elif isinstance(node, (ast.Break, ast.Continue)) and not in_loop:
            self.hits.append((node.lineno, type(node).__name__.lower()))
        loop = isinstance(node, (ast.For, ast.AsyncFor, ast.While))
        for child in ast.iter_child_nodes(node):
            self._scan(child, in_loop or loop)


def test_no_return_break_continue_in_finally():
    offenders = []
    for dirpath, _dirs, files in os.walk(CRAWLO_ROOT):
        for fname in files:
            if not fname.endswith(".py"):
                continue
            path = os.path.join(dirpath, fname)
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=path)
            visitor = _FinallyVisitor()
            visitor.visit(tree)
            rel = os.path.relpath(path, CRAWLO_ROOT)
            offenders += [f"crawlo/{rel}:{line} {kind}" for line, kind in visitor.hits]
    assert not offenders, "finally 块中的控制流语句（PEP 765）:\n" + "\n".join(
        offenders
    )
