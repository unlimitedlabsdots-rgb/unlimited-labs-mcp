import ast
from pathlib import Path

def test_public_mcp_surface_does_not_expose_generic_qa_probe():
    source = Path(__file__).parents[1] / "unlimited_labs_mcp" / "server.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    exposed = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            decorated = any(
                isinstance(dec, ast.Call)
                and isinstance(dec.func, ast.Attribute)
                and isinstance(dec.func.value, ast.Name)
                and dec.func.value.id == "mcp"
                and dec.func.attr == "tool"
                for dec in node.decorator_list
            )
            if decorated:
                exposed.append(node.name)
    assert "qa_probe" not in exposed
    assert "skill_validate" in exposed

def test_skill_validate_uses_fixed_validator_command_not_client_command():
    source = Path(__file__).parents[1] / "unlimited_labs_mcp" / "server.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "skill_validate")
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "run_probe"]
    assert len(calls) == 1
    call = calls[0]
    assert isinstance(call.args[0], ast.List)
    assert all(isinstance(x, ast.Constant) for x in call.args[0].elts)
