"""Every module app/launcher.py imports (directly or through another launcher-side module, at the top or inside a
function) is in the source ZIP (tools/package.py FILES). The launcher imports gameinstall unconditionally: a ZIP without
it failed at once with ModuleNotFoundError (Codex review of 904ac751). The .exe and the AppImage (tools/build_app.py)
are PyInstaller builds of app/launcher.py: its analysis follows the same imports, so they need no list."""
import ast
import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def package():
    spec = importlib.util.spec_from_file_location("bne_package", os.path.join(ROOT, "tools", "package.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def imported_names(path):
    """(module, from-name) pairs of every import in the file, wherever it is."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), path)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(a.name, None) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out += [(node.module, a.name) for a in node.names]
    return out


def module_file(top):
    """'app/x.py' or 'x.py': where a top-level module the launcher imports lives (app/ since the tidy-up)."""
    for rel in (f"app/{top}.py", f"{top}.py"):
        if os.path.isfile(os.path.join(ROOT, *rel.split("/"))):
            return rel
    return None


def root_closure(start="app/launcher.py"):
    """The repo files a launcher-side entry point needs: its own modules (app/, followed further), the ones left at
    the root (install.py's own) and the tools/ modules they name."""
    need, todo = set(), [start]
    while todo:
        rel = todo.pop()
        if rel in need:
            continue
        need.add(rel)
        if not rel.endswith(".py"):
            continue
        for mod, name in imported_names(os.path.join(ROOT, *rel.split("/"))):
            top = mod.split(".")[0]
            if top == "tools" and name and os.path.isfile(os.path.join(ROOT, "tools", name + ".py")):
                need.add(f"tools/{name}.py")
            else:
                found = module_file(top)
                if found:
                    todo.append(found)
    return need


class SourceZipTest(unittest.TestCase):
    def test_every_root_module_of_the_launcher_is_packed(self):
        pkg = package()
        packed = set(pkg.FILES) | set(pkg.TOOLS)
        need = root_closure()
        self.assertIn("app/gameinstall.py", need)
        self.assertEqual(sorted(need - packed), [])

    def test_every_root_module_of_the_other_entry_points_is_packed(self):
        """start.py and install.py too (PR #1412: cliffstock imports clifftextures inside a function; the ZIP without
        it crashed the launcher with BNE_CLIFFS=1)."""
        pkg = package()
        packed = set(pkg.FILES) | set(pkg.TOOLS)
        for start in ("start.py", "install.py"):
            with self.subTest(start):
                self.assertEqual(sorted(root_closure(start) - packed), [])
        self.assertIn("app/clifftextures.py", root_closure())


if __name__ == "__main__":
    unittest.main()
