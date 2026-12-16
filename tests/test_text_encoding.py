"""Every text file the app reads or writes names its encoding.

Without one, Python uses the machine's default: UTF-8 on a Mac, but a Windows code page (cp1252)
on the customer's machine. There, a TML snapshot holding a character the code page lacks fails to save,
and the clean-up stops before deleting anything; one it can hold is saved in the code page, not
UTF-8. This test reads the source, so it fails on any OS, not only on the Windows CI runner.
"""
import ast
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
APP_FILES = [REPO / "app.py", REPO / "ui_feedback.py", *sorted((REPO / "services").glob("*.py"))]


def _mode(call):
    """The mode string given to open(), or None when it is left to the default ('r')."""
    for kw in call.keywords:
        if kw.arg == "mode":
            return kw.value.value if isinstance(kw.value, ast.Constant) else "?"
    if len(call.args) > 1:
        a = call.args[1]
        return a.value if isinstance(a, ast.Constant) else "?"
    return None


def _unencoded(path):
    out = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call) or any(k.arg == "encoding" for k in node.keywords):
            continue
        f = node.func
        if isinstance(f, ast.Name) and f.id == "open":
            if "b" not in (_mode(node) or "r"):
                out.append(f"{path.name}:{node.lineno} open()")
        elif isinstance(f, ast.Attribute) and f.attr in ("read_text", "write_text"):
            out.append(f"{path.name}:{node.lineno} .{f.attr}()")
    return out


def test_every_text_file_the_app_opens_names_its_encoding():
    found = [hit for p in APP_FILES for hit in _unencoded(p)]
    assert found == [], "add encoding=\"utf-8\" to: " + ", ".join(found)


def test_the_check_catches_what_it_is_meant_to(tmp_path):
    f = tmp_path / "sample.py"
    f.write_text("open('a')\nopen('a', 'w')\nopen('a', 'rb')\nopen('a', 'w', encoding='utf-8')\n"
                 "p.write_text(t)\np.read_text(encoding='utf-8')\nopen('a', mode='a')\n",
                 encoding="utf-8")
    assert _unencoded(f) == ["sample.py:1 open()", "sample.py:2 open()",
                             "sample.py:5 .write_text()", "sample.py:7 open()"]
