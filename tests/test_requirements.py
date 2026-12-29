"""Every third-party package the code imports must be in requirements.txt, or the live site lacks it."""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = {"PIL": "pillow"}        # import name -> package name, where they differ


def _imports() -> dict[str, str]:
    found = {}
    for f in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):      # includes imports inside functions
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            for n in names:
                found.setdefault(n.split(".")[0], f.name)
    return found


def test_every_import_is_declared():
    norm = lambda s: re.sub(r"[-_.]+", "-", s).lower()
    lines = (ROOT / "requirements.txt").read_text().splitlines()
    declared = {norm(re.split(r"[=<>~!\[; ]", x.strip())[0]) for x in lines if x.strip() and not x.startswith("#")}
    missing = {m: f for m, f in _imports().items()
               if m != "src" and m not in sys.stdlib_module_names and norm(PACKAGE.get(m, m)) not in declared}
    assert not missing, f"add to requirements.txt: {missing}"
