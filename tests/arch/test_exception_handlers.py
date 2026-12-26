"""架构守护：宽泛异常不得被静默吞掉。"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / 'crawlo'


def _silent_broad_handlers():
    violations = []
    for path in ROOT.rglob('*.py'):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            is_broad = node.type is None or (
                isinstance(node.type, ast.Name) and node.type.id == 'Exception'
            )
            if is_broad and all(isinstance(stmt, ast.Pass) for stmt in node.body):
                violations.append(f'{path.relative_to(ROOT)}:{node.lineno}')
    return violations


def test_no_silent_broad_exception_handlers():
    violations = _silent_broad_handlers()
    assert not violations, (
        'except Exception 不得只写 pass，至少记录 debug 日志：\n'
        + '\n'.join(violations)
    )
