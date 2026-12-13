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

def test_skill_validate_uses_fixed_validator_executable():
    source = Path(__file__).parents[1] / "unlimited_labs_mcp" / "server.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "skill_validate")
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "run_probe"]
    assert len(calls) == 1
    command = calls[0].args[0]
    assert isinstance(command, ast.List)
    assert isinstance(command.elts[0], ast.Constant)
    assert command.elts[0].value == "python3"
    assert isinstance(command.elts[1], ast.Call)
    assert isinstance(command.elts[1].func, ast.Name)
    assert command.elts[1].func.id == "str"
    assert isinstance(command.elts[2], ast.Constant)
    assert command.elts[2].value == "--path"
    assert isinstance(command.elts[3], ast.Call)
    assert isinstance(command.elts[3].func, ast.Name)
    assert command.elts[3].func.id == "str"

def test_no_public_tool_accepts_client_supplied_command_list():
    source = Path(__file__).parents[1] / "unlimited_labs_mcp" / "server.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any(
            isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Attribute)
            and isinstance(dec.func.value, ast.Name)
            and dec.func.value.id == "mcp"
            and dec.func.attr == "tool"
            for dec in node.decorator_list
        ):
            continue
        assert not any(arg.arg in {"command", "cwd"} for arg in node.args.args)
