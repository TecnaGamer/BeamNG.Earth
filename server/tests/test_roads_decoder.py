"""The code a kept roads layer was decoded with, in its key (roadlayercache.decoder_id): the modules and native sources a
decode runs through, found again here from the sources and from a traced decode, so that one that starts to use another
module fails until it is listed. No network."""
import ast
import os
import re
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fast  # noqa: E402
import mapdata  # noqa: E402
import roadlayercache as rc  # noqa: E402
import test_osmtagsjoin as oj  # noqa: E402

CELL = oj.CELL_A
# mapdata's methods a decode calls that read the layer's file or its versions: what they give is in the key
DECODE_STOPS = ("layer_arrays", "versions", "cell", "path")

SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NATIVE = os.path.join(SERVER, "..", "native", "earthfast", "src")

# Server modules a roads decode reaches that change nothing in what it gives, each with its reason. A module missing here
# and from roadlayercache.DECODER fails DecoderSetTest: decide which it is.
NOT_DECODER = {
    "jobtrace": "times and counts",
    "pacer": "when a thread runs",
    "gradesep": "hooks put on the layer after it is kept (_bnge_gradesep, _bnge_neighbours); run at a later read",
    "joinwit": "the archive builder's witness; no decode is kept while it is on (_dec_key)",
    "revisit": "faults and expiry (a decode with one is not kept) and the switches' key, in the key as its value",
    "decisions": "the archive's counters",
    "xproc": "which process does it", "pools": "which thread does it", "v2host": "which thread does it",
    "staging": "how a file is put in place",
    "netfetch": "fetches; what is fetched is named by the tag builds in the key",
    "pagesdata": "fetches, as netfetch", "rangeread": "reads ranges of files named by their builds",
    "cip": "reads the layer's file; its build is the key's stamp",
    "signshards": "railtags' reader of the direction signs' shards; the roads join none of them",
    "maprasters": "the land cover and canopy layers' releases, named beside the roads' in mapdata's shared code",
    "revisitpack": "how kept files are packed",
    "overture": "the layer file's source, before the stamp",
}


# Kernels a decode calls whose sources change nothing in what it gives.
NOT_KERNELS = {"zstd_pack", "zstd_unpack"}      # (packz.rs: the kept file's frame; the bytes come back as they went in)


def _python(name):
    with open(os.path.join(SERVER, name + ".py"), encoding="utf-8") as fh:
        return ast.parse(fh.read())


def imported(node):
    """The server modules imported anywhere under node."""
    out = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Import):
            out |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            out.add(n.module.split(".")[0])
    return {m for m in out if os.path.isfile(os.path.join(SERVER, m + ".py"))}


def reached(tree, entries, stop=()):
    """The server modules that the functions named entries of a big module use by name: followed through the module's own
    functions, classes, methods (self.name) and module level values, not into stop."""
    defs, top = {}, {}
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
            defs.setdefault(n.name, []).append(n)
    for n in tree.body:
        if isinstance(n, (ast.Assign, ast.AnnAssign)):
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                if isinstance(t, ast.Name):
                    defs.setdefault(t.id, []).append(n)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                top[(a.asname or a.name).split(".")[0]] = (a.name if isinstance(n, ast.Import) else n.module).split(".")[0]
    seen, todo, mods = set(stop), list(entries), set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for d in defs.get(name, ()):
            for n in ast.walk(d):
                if isinstance(n, ast.Name):
                    mods.add(top.get(n.id))
                    todo.append(n.id)
                elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self":
                    todo.append(n.attr)
            mods |= imported(d)
    return {m for m in mods if m and os.path.isfile(os.path.join(SERVER, m + ".py"))}


class DecoderSetTest(unittest.TestCase):
    """The layer's code identity covers the code a decode runs (rc.DECODER, the native sources of decodesrc.rs)."""

    def test_every_module_named(self):
        for m in rc.DECODER + tuple(NOT_DECODER):
            self.assertTrue(os.path.isfile(os.path.join(SERVER, m + ".py")), m)
        self.assertFalse(set(rc.DECODER) & set(NOT_DECODER))
        self.assertEqual(rc.DECODER, tuple(sorted(rc.DECODER)))

    def test_imports_are_listed(self):
        """Static: every server module a decoder module imports, and every one the decode's own functions in mapdata and
        what the others use of roads name, is listed."""
        known = set(rc.DECODER) | set(NOT_DECODER)
        big = {"mapdata", "roads"}
        used = set()                            # (what the decoder modules take from roads)
        for m in set(rc.DECODER) - big:
            tree = _python(m)
            self.assertEqual(imported(tree) - known, set(), f"{m} imports a module neither in roadlayercache.DECODER "
                                                            "nor in NOT_DECODER")
            used |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                     and n.value.id == "roads"}
        self.assertIn("LANE_W", used)
        self.assertEqual(reached(_python("roads"), used) - known, set(), "through roads")
        got = reached(_python("mapdata"), ("_osm_join", "_rails", "_lanes", "_lane_sections", "_dec_key", "_dec_store",
                                           "_dec_load", "_dec_stamp"), DECODE_STOPS)
        self.assertEqual(got - known, set(), "through mapdata")

    def test_a_decode_runs_only_what_is_listed(self):
        """A decode of a small layer with rails, lanes, a merged highway and tags, traced: every server file whose code
        ran, and every kernel called, is listed."""
        ran, kernels = decode_traced()
        self.assertIn("mapgeom", ran)
        self.assertIn("roadsmooth", ran)
        self.assertEqual(ran - set(rc.DECODER) - set(NOT_DECODER), set(),
                         "a decode ran a module neither in roadlayercache.DECODER nor in NOT_DECODER")
        self.assert_kernels_listed(kernels)

    def test_kernels_named_are_listed(self):
        """Static: every kernel the small decoder modules name is listed too (a branch the traced decode does not take)."""
        every = set()
        for d, _dirs, names in os.walk(NATIVE):
            for n in names:
                if n.endswith(".rs"):
                    with open(os.path.join(d, n), encoding="utf-8") as fh:
                        every |= {x.split("::")[-1] for x in re.findall(r"wrap_pyfunction!\(\s*([\w:]+)", fh.read())}
        self.assertGreater(len(every), 500)
        for m in set(rc.DECODER) - {"mapdata", "roads", "fast"}:
            tree = _python(m)
            self.assert_kernels_listed(every & ({n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} |
                                                {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                                                 and isinstance(n.value, str)}))

    def assert_kernels_listed(self, kernels):
        whole, items = native_lists()
        texts = {n: native_text(n) for n in whole}
        for k in sorted(kernels - NOT_KERNELS):
            at = [n for n, t in texts.items() if re.search(rf"\bfn {k}\b|wrap_pyfunction!\({k}\b", t)] + \
                 [n for n, names in items.items() if k in names]
            self.assertTrue(at, f"kernel {k} is not in decodesrc.rs")

    def test_an_unrelated_edit_keeps_the_id(self):
        with tempfile.TemporaryDirectory() as d:
            for m in rc.DECODER:
                shutil.copy(os.path.join(SERVER, m + ".py"), d)
            want = rc.source_digest(SERVER)
            self.assertEqual(rc.source_digest(d), want)
            with open(os.path.join(d, "buildings.py"), "w") as fh:
                fh.write("x = 1\n")
            self.assertEqual(rc.source_digest(d), want, "a module no decode uses")
            p = os.path.join(d, "fast.py")
            with open(p, "rb") as fh:
                src = fh.read()
            self.assertEqual(len(re.findall(rb"(?m)^MIN_VERSION = ", src)), 1)
            with open(p, "wb") as fh:
                fh.write(re.sub(rb"(?m)^MIN_VERSION = \d+", b"MIN_VERSION = 99999", src))
            self.assertEqual(rc.source_digest(d), want, "the module's version alone")
            with open(p, "wb") as fh:
                fh.write(src.replace(b"\r\n", b"\n"))
            self.assertEqual(rc.source_digest(d), want, "line ends")
            for m in rc.DECODER:
                p = os.path.join(d, m + ".py")
                with open(p, "ab") as fh:
                    fh.write(b"# edited\n")
                self.assertNotEqual(rc.source_digest(d), want, m)
                shutil.copy(os.path.join(SERVER, m + ".py"), d)
            os.remove(os.path.join(d, "mapgeom.py"))
            self.assertIsNone(rc.source_digest(d))

    def test_the_id_falls_back(self):
        """No native digest, or a package without its id file: None (the whole server's code is the key then); a package
        with one: that."""
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(fast, "_ef", types.SimpleNamespace(ROADS_DECODE_SRC="n" * 32)):
            self.assertIsNone(rc._decoder_id(d))
            with open(os.path.join(d, rc.ID_FILE), "w") as fh:
                fh.write("a" * 64)
            self.assertEqual(rc._decoder_id(d), "a" * 32 + "-" + "n" * 32)
            self.assertEqual(rc._decoder_id(SERVER), rc.source_digest(SERVER)[:32] + "-" + "n" * 32)
            with mock.patch.object(fast, "_ef", types.SimpleNamespace()):
                self.assertIsNone(rc._decoder_id(SERVER))

    def test_native_lists_are_closed(self):
        """decodesrc.rs: each file it names uses no other source of the crate than those it names (its submodules too), each
        item exists and
        calls no other function of its file than those named."""
        whole, items = native_lists()
        self.assertGreater(len(whole), 20)
        for name in whole:
            text = strip_tests(native_text(name))
            if not name.endswith(".rs"):
                continue
            self.assertEqual(submodules(name, text) - whole, set(), f"{name} is made with these too")
            for used in crate_uses(name, text):
                f, what = used
                if f in whole:
                    continue
                self.assertIn(f, items, f"{name} uses {f}")
                self.assertIn(what, items[f], f"{name} uses {f}:{what}")
        for f, names in items.items():
            text = native_text(f)
            fns = set(re.findall(r"(?m)^(?:pub(?:\([a-z]+\))? )?(?:const )?fn (\w+)", text))
            consts = set(re.findall(r"(?m)^(?:pub(?:\([a-z]+\))? )?const (\w+):", text))
            for n in names:
                body = item(text, n)
                self.assertIsNotNone(body, f"{f}:{n}")
                code = re.sub(r"//.*", "", body)
                called = {c for c in re.findall(r"(?<![\w.:])(\w+)\s*(?:::<[^>]*>)?\(", code) if c in fns}
                called |= {c for c in re.findall(r"\b[A-Z][A-Z_0-9]+\b", code)
                           if c in consts and not re.search(rf"const {c}:", code)}
                self.assertEqual(called - set(names), set(), f"{f}:{n} uses these too")

    @unittest.skipUnless(getattr(fast._ef, "ROADS_DECODE_SRC", None), "a native module built before decodesrc.rs")
    def test_native_digest_there(self):
        self.assertRegex(fast._ef.ROADS_DECODE_SRC, r"^[0-9a-f]{32}$")
        self.assertIsNotNone(rc.decoder_id())


def native_text(name):
    with open(os.path.join(NATIVE, name), encoding="utf-8") as fh:
        return fh.read()


def native_lists():
    """decodesrc.rs's (WHOLE names, {file: ITEMS names})."""
    src = native_text("decodesrc.rs")
    w, i = src[src.index("const WHOLE"):src.index("const ITEMS")], src[src.index("const ITEMS"):src.index("fn item<")]
    whole = set(re.findall(r'\("([^"]+)", include_str!\("\1"\)\)', w))
    items = {f: set(re.findall(r'"(\w+)"', names))
             for f, names in re.findall(r'\("([^"]+)", include_str!\("\1"\), &\[([^\]]*)\]', i)}
    return whole, items


def item(src, name):
    m = re.search(rf"(?m)^(?:pub(?:\(crate\))? )?(?:fn {name}[(<]|const {name}:)", src)
    if m is None:
        return None
    end = ";" if "const " in m.group() else "\n}\n"
    return src[m.start():src.index(end, m.start()) + len(end)]


def strip_tests(text):
    at = text.find("#[cfg(test)]\nmod ")
    text = text if at < 0 else text[:at]
    return "\n".join(re.sub(r"//.*", "", line) for line in text.split("\n"))


def crate_uses(name, text):
    """(file, item) of each `crate::` / `super::` path in a source of src/ (one level of modules: roadnet/)."""
    out = set()
    folder = os.path.dirname(name)
    for root, path in re.findall(r"\b(crate|super)::([\w:]+(?:\{[^}]*\})?)", text):
        base, _, group = path.partition("{")
        parts = [p for p in base.split("::") if p]
        whats = [g.strip().split("::")[0].split(" ")[0] for g in group.rstrip("}").split(",") if g.strip()] or [None]
        pre = folder if root == "super" else ""
        f = None
        while parts:
            q = "/".join(x for x in (pre, parts[0]) if x)
            if os.path.isfile(os.path.join(NATIVE, q + ".rs")):
                f, parts = q + ".rs", parts[1:]
                break
            if not os.path.isdir(os.path.join(NATIVE, q)):
                break
            pre, parts = q, parts[1:]
        for w in whats:
            out.add((f or "lib.rs", parts[0] if parts else w))
    return {(f, w) for f, w in out if f != name and w not in ("Dm",)}


def submodules(name, text):
    """The files of the `mod name;` lines of a source of src/, by the compiler's places for them: its #[path], the
    folder named after the source, the source's own folder (a file reached by #[path])."""
    folder, out = os.path.dirname(name), set()
    for path, mod in re.findall(r'(?m)^(?:#\[path = "([^"]+)"\]\s*)?(?:pub(?:\([a-z]+\))? )?mod (\w+);', text):
        places = [f"{folder}/{path}"] if path else [f"{name[:-3]}/{mod}.rs", f"{folder}/{mod}.rs"]
        places = [p.lstrip("/") for p in places]
        out.add(next((p for p in places if os.path.isfile(os.path.join(NATIVE, p))), places[0]))
    return out


class Fixture(oj.JoinAtDecodeTest):
    """test_osmtagsjoin's cells (Overture's roads, a weekly build of the OSM tags), their decodes kept."""
    __test__ = False

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(mapdata, "MIRROR_MB", 64))

    def md(self):
        md = self.run_on(self.w1)
        p = md.path(CELL, "roads")
        if not os.path.exists(p):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            md._store(p, self.files_by_cell[CELL])
        return md

    def decode(self, md):
        return md._decoded_layer(CELL, "roads", "demand", md_frame(CELL), remember=False)[0][0]


def md_frame(key):
    import geodesy
    return geodesy.EnuFrame(*key.center())


def decode_traced():
    """({module names whose code ran}, {kernels called}) of one cell's decode, its write and its load."""
    case = Fixture("decode")
    Fixture.setUpClass()
    ran, kernels, depth = set(), set(), [0]
    here = os.path.normcase(os.path.realpath(SERVER))

    def note(frame, event, arg):
        # (the versions put on the layer and the drive tags joined to it come after it is kept; the file's read before)
        if frame.f_code.co_name in ("versions", "_drive", "layer_arrays"):
            depth[0] += {"call": 1, "return": -1}.get(event, 0)
        if depth[0]:
            return
        if event == "call" and frame.f_code.co_filename.endswith(".py"):
            d, name = os.path.split(os.path.normcase(os.path.realpath(frame.f_code.co_filename)))
            if d == here:
                ran.add(name[:-3])
        elif event == "c_call" and (getattr(arg, "__module__", None) or "").split(".")[-1] == "earthfast":
            kernels.add(arg.__name__)
    try:
        case.setUp()
        md = case.md()
        case.decode(md)                 # (what a process does once: imports, the tag shard's index)
        rc.flush(10)
        shutil.rmtree(md._dec_dir(CELL, "roads"))
        with mock.patch.object(rc, "ASYNC", False):
            sys.setprofile(note)
            try:
                case.decode(md)
                case.decode(md)
            finally:
                sys.setprofile(None)
        return ran, kernels
    finally:
        case.doCleanups()
        Fixture.tearDownClass()


class KeyTest(Fixture):
    """mapdata._dec_key: which code a kept layer is keyed by."""
    __test__ = True
    for _n in dir(oj.JoinAtDecodeTest):         # (the fixture's own tests run in their own file)
        if _n.startswith("test_"):
            locals()[_n] = None
    del _n

    def test_the_key(self):
        """A weekly build of the tags: the decoder's own id and the switches; the Layercake file (its version is not in
        the key) or no native digest: the whole server's code, as before."""
        import revisit
        md = self.md()
        with mock.patch.object(rc, "decoder_id", lambda: "D1"), mock.patch.object(revisit, "code_key", lambda: "ALL"):
            k, _ = md._dec_key(CELL, "roads", self.files_by_cell[CELL])
            self.assertIn('"D1"', k)
            self.assertIn(revisit.switches_key(), k)
            self.assertNotIn("ALL", k)
            with mock.patch.object(md, "osm_tags_build", lambda: "layercake"):
                self.assertIn('"ALL"', md._dec_key(CELL, "roads", self.files_by_cell[CELL])[0])
            with mock.patch.object(rc, "decoder_id", lambda: None):
                self.assertIn('"ALL"', md._dec_key(CELL, "roads", self.files_by_cell[CELL])[0])

    def split_decode(self, ctx=(), build=None):
        """(the decoded layer, was it kept) of a decode whose lane sections were split: a new layer without the OSM
        tags' mark (lanesections._new_layer), its neighbours read as ctx says. build: the build in use from the split
        on, if another."""
        md = self.md()
        real = md.osm_tags_build

        def split(key, layer, kind, frame, f, got=None, stand_in=None):
            f.__dict__.pop("_osm_built")
            got.extend(ctx)
            if build is not None:
                md.osm_tags_build = lambda network=True: build
            return f
        dec, _ = md._dec_key(CELL, "roads", self.files_by_cell[CELL])
        with mock.patch.object(rc, "ASYNC", False), mock.patch.object(md, "_lane_sections", split), \
                mock.patch.object(md, "versions", lambda: {"osmtags": "W"}), \
                mock.patch.object(md, "_dec_stamp", lambda layer, cell, was=md._dec_stamp:
                                  "1 2" if cell == "14/1/1" else was(layer, cell)):
            f = self.decode(md)
            rc.flush(10)
            kept = rc.has(md._dec_dir(CELL, "roads"), dec)
            md.osm_tags_build = real
            if kept:
                g = self.decode(md)
                self.assertEqual(list(g.attrs), list(f.attrs))
                for k, v in f.attrs.items():        # (repr: a column holds NaN where a road has no value)
                    self.assertEqual(repr(g.attrs[k].tolist()), repr(v.tolist()), k)
                self.assertEqual(g.lonlat.tobytes(), f.lonlat.tobytes())
                self.assertEqual({k: g.__dict__.get(k) for k in rc.STATE}, {k: f.__dict__.get(k) for k in rc.STATE})
        return f, kept

    def test_a_split_layer_is_kept(self):
        f, kept = self.split_decode()
        self.assertNotIn("_osm_built", f.__dict__, "the published layer's state is as before")
        self.assertTrue(kept)
        self.assertTrue(self.split_decode([("14/1/1", True)])[1])

    def test_a_split_layer_with_a_neighbour_missing_is_not_kept(self):
        self.assertFalse(self.split_decode([("14/1/1", False)])[1])

    def test_a_split_layer_of_another_build_is_not_kept(self):
        self.assertFalse(self.split_decode(build="W-next")[1])


if __name__ == "__main__":
    unittest.main()
