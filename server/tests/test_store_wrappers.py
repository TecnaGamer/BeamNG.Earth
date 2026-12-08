"""The tools that wrap plancache.PlanCache.store to note what it kept (tools/bake_area.py, tools/build_decisions.py,
tools/portcheck/build.py): every argument the real one takes reaches it (tq401: stage= raised TypeError in all
three)."""
import ast
import importlib.util
import inspect
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

import plancache  # noqa: E402

TOOLS = ("tools/bake_area.py", "tools/build_decisions.py", "tools/portcheck/build.py")


def load(rel):
    path = list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location("wrapped_" + Path(rel).stem, ROOT / rel)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = path


def wrapper(rel, orig):
    mod = load(rel)
    if rel == "tools/bake_area.py":
        return mod._recording_store(orig, io.StringIO())
    if rel == "tools/build_decisions.py":
        roadz = SimpleNamespace(hk_cell=lambda key: False, tlm_tags=lambda key: False)
        return mod._recording_store(orig, io.StringIO(), roadz)
    return mod._recording_store(orig, {})


class StoreWrappers(unittest.TestCase):
    def test_every_argument_reaches_the_real_store(self):
        params = list(inspect.signature(plancache.PlanCache.store).parameters.values())[1:]
        args = [(12, 1, 2) if p.name == "key" else object() for p in params if p.default is p.empty]
        kwargs = {p.name: object() for p in params if p.default is not p.empty}
        kwargs["persist"] = True
        kwargs["a_later_keyword"] = object()        # (one added after this test needs no change in the tools)
        cache = SimpleNamespace(signature="s", persist=None, _path=lambda key: "p")
        want = dict(zip((p.name for p in params), args), **kwargs)
        for rel in TOOLS:
            with self.subTest(tool=rel):
                got = []

                def orig(self, key, plans, keeps, covers, opens, decks=None, **kw):
                    got.append(dict(key=key, plans=plans, keeps=keeps, covers=covers, opens=opens, decks=decks, **kw))
                    return True
                self.assertIs(wrapper(rel, orig)(cache, *args, **kwargs), True)
                self.assertEqual(got, [want])

    def test_no_untested_replacement(self):
        """Each assignment to PlanCache.store is one of the wrappers above, made by its _recording_store."""
        found = []
        for path in sorted((ROOT / "tools").rglob("*.py")) + sorted((ROOT / "server").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Assign) and any(ast.unparse(t).endswith("PlanCache.store")
                                                        for t in node.targets):
                    value = node.value
                    made = isinstance(value, ast.Call) and ast.unparse(value.func) == "_recording_store"
                    found.append((path.relative_to(ROOT).as_posix(), made))
        self.assertEqual(sorted(found), [(rel, True) for rel in TOOLS])


if __name__ == "__main__":
    unittest.main()
