"""The Rust side of test_plan_neutral's static guard: the server's native sources (native/earthfast and the crates it
is built from) as units, what each names, and what a kernel called from Python can reach in them.

A unit is a function, constant, macro or type (struct, enum, trait, alias), its nested items included, tests left out.
Reach over-approximates Rust's calls, as test_plan_neutral.Code does Python's:
  a path a::b::name: name in the module or on the type b (through `use ... as`); when b is this source's but name is
    not in it (a re-export): every unit of that name;
  a bare name: this file's, else, when the file imports it (by name or a glob), every free unit of that name;
  a method .name(...): the same-named methods of every type reached; a type is reached by its name in a reached unit;
  what runs unnamed (trait impls: Drop, From, an iterator's next; a Python class's __methods__): with its type.
Strings are kept apart from code: a Python attribute (getattr, call_method, intern!) or an environment variable is
read by its name in a string."""
import bisect
import re
from collections import defaultdict
from pathlib import Path

# native/earthfast/Cargo.toml's own crates (test_plan_neutral checks this against it)
CRATES = {"earthfast": "crate", "launcher": "earth_launcher", "roadsys": "roadsys", "radio": "radio",
          "wxsky_frames": "wxsky_frames"}
_TOKEN = re.compile(r'//[^\n]*|/\*(?:[^*]|\*(?!/))*\*/|\b(?:b|c)?r(#*)"(?:.|\n)*?"\1|"(?:[^"\\]|\\(?:.|\n))*"|'
                    r"'(?:[^'\\\n]|\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]+\}|.))'")
_ITEM = re.compile(r"\b(?:(fn|struct|enum|trait|type|union)\s+(\w+)|(const|static)\s+(?:mut\s+)?(\w+)\s*:|"
                   r"(macro_rules)!\s*(\w+)|(impl)\b)")
_REF = re.compile(r"(\.\s*)?((?:\b[A-Za-z_]\w*\s*::\s*(?:<[^<>;]*>\s*::\s*)?)*)\b([A-Za-z_]\w*)")
_BR = re.compile(r"[{}()\[\];]")
_TYPES = ("struct", "enum", "trait", "type", "union")


def masked(text):
    """(text with its comments and the insides of its strings blanked, at the same offsets; [(start, string)])."""
    out, strs, at = [], [], 0
    for t in _TOKEN.finditer(text):
        s = t.group()
        out.append(text[at:t.start()])
        blank = re.sub(r"[^\n]", " ", s)
        if '"' in s and not s.startswith(("//", "/*", "'")):
            strs.append((t.start(), s[s.index('"') + 1:s.rindex('"')]))
            blank = '"' + blank[1:-1] + '"'
        out.append(blank)
        at = t.end()
    out.append(text[at:])
    return "".join(out), strs


def _close(m, i):
    """The offset after the bracket that closes the one at i."""
    d = 0
    for t in _BR.finditer(m, i):
        if t.group() != ";":
            d += 1 if t.group() in "{([" else -1
            if d == 0:
                return t.end()
    return len(m)


def _end(m, i, braces=True):
    """(an item's end from i on, its opening brace or None): its body's end, or its semicolon."""
    d = 0
    for t in _BR.finditer(m, i):
        c = t.group()
        if d == 0 and c == ";":
            return t.end(), None
        if d == 0 and c == "{" and braces:
            return _close(m, t.start()), t.start()
        if c != ";":
            d += 1 if c in "{([" else -1
            if d < 0:
                return t.start(), None
    return len(m), None


class Unit:
    __slots__ = ("body", "key", "kind", "name", "file", "self_types", "trait", "refs", "lits", "py", "attrs")


class Rust:
    def __init__(self, native, extra=()):
        """The sources under native; extra: [(file, text)] put in place of, or beside, the files on disk."""
        self.units, self.byname, self.infile = {}, defaultdict(set), defaultdict(set)
        self.uses, self.globs, self.modfiles = {}, {}, defaultdict(set)
        self.registering, self.macrocalls, texts = {}, {}, {}
        for crate in CRATES:
            src = Path(native) / crate / "src"
            for p in sorted(src.rglob("*.rs")):
                rel = p.relative_to(src).as_posix()
                if not (rel.endswith("tests.rs") or "tests/" in rel or rel.startswith("bin/") or rel == "main.rs"):
                    texts[f"{crate}/{rel}"] = p.read_text(encoding="utf-8")
        texts.update(extra)
        for rel, text in texts.items():
            self._add(rel, text)
        self._link()

    def _add(self, rel, text):
        m, strs = masked(text)
        for t in re.finditer(r"#\[cfg\((?:all\()?test\b[^\]]*\]", m):       # (test code)
            i = t.end()
            while (q := re.compile(r"\s*#\[").match(m, i)):
                i = _close(m, q.end() - 1)
            e = _end(m, i)[0]
            m = m[:t.start()] + re.sub(r"[^\n]", " ", m[t.start():e]) + m[e:]
        parts = rel[:-3].split("/")
        name = parts[-1] if parts[-1] not in ("mod", "lib") else parts[-2]
        self.modfiles[CRATES[parts[0]] if len(parts) == 2 and parts[-1] == "lib" else name].add(rel)
        for t in re.finditer(r"\bmod\s+(\w+)\s*\{", m):        # (a module written in this file)
            self.modfiles[t.group(1)].add(rel)
        uses, globs = {}, []
        for t in re.finditer(r"\buse\s+([^;]+);", m):
            for path, alias in _use_paths(re.sub(r"\s+", " ", t.group(1))):
                if path[-1] == "*":
                    globs.append(path[:-1])
                else:
                    uses.setdefault(alias, []).append(path)
        self.uses[rel], self.globs[rel] = uses, globs
        strs = [s for s in strs if m[s[0]] == '"']
        starts = [s[0] for s in strs]
        lines = [t.start() for t in re.finditer("\n", m)]
        self.registering[rel] = m
        self.macrocalls[rel] = [(t.group(1), set(re.findall(r"\w+", m[t.end():_close(m, t.end() - 1)])))
                                for t in re.finditer(r"^(\w+)!\s*[({]", m, re.M)]
        impls, items = [], []
        for t in _ITEM.finditer(m):
            kind = next(k for k in (t.group(1), t.group(3), t.group(5), t.group(7)) if k)
            nm = t.group(2) or t.group(4) or t.group(6)
            e, brace = _end(m, t.end(), braces=kind not in ("const", "static", "type"))
            if kind == "impl":
                before = m[max(0, t.start() - 2):t.start()].strip()
                if brace is None or before[-1:] in ("(", ">", ":", "&", "<", ",", "="):     # (an argument's impl Trait)
                    continue
                head = m[t.end():brace]
            else:
                items.append((t.start(), e, kind, nm))
                if kind != "trait" or brace is None:
                    continue
                head = nm
            trait, _, own = head.rpartition(" for ") if " for " in head else ("", "", head)
            impls.append((t.start(), e, set(re.findall(r"[A-Za-z_]\w*", own.split(" where ")[0])), bool(trait)))
        for a, e, kind, nm in items:
            u = Unit()
            u.key = (rel, nm, bisect.bisect_left(lines, a) + 1)
            u.kind, u.name, u.file = kind, nm, rel
            around = [i for i in impls if i[0] < a < i[1]] if kind == "fn" else []
            u.self_types, u.trait = (around[-1][2], around[-1][3]) if around else (None, False)
            i = max(m.rfind(c, 0, a) for c in "};{") + 1
            u.attrs = text[i:a] if "#[" in m[i:a] else ""
            u.lits = {s for _a, s in strs[bisect.bisect_left(starts, a):bisect.bisect_left(starts, e)]}
            u.refs = set()
            body = u.body = m[a:e]
            for r in _REF.finditer(body):
                path = tuple(x for x in re.sub(r"<[^<>]*>|\s", "", r.group(2)).split("::") if x)
                u.refs.add(("." if r.group(1) and not path else "", path, r.group(3)))
            u.refs.discard(("", (), nm))
            q = re.search(r"\bname\s*=\s*\"([^\"]+)\"", u.attrs)
            u.py = q.group(1) if q else nm
            if "#[getter" in u.attrs or "#[setter" in u.attrs:
                q = re.search(r"#\[[gs]etter\((\w+)\)", u.attrs)
                u.py = q.group(1) if q else re.sub(r"^[gs]et_", "", nm)
            self.units[u.key] = u
            self.byname[nm].add(u.key)
            self.infile[rel, nm].add(u.key)

    def _link(self):
        self.types = {k for k, u in self.units.items() if u.kind in _TYPES}
        self.typenames = {k[1] for k in self.types}
        self._names = {}
        self.methods = defaultdict(set)         # type -> its methods
        self.anymethods = defaultdict(set)      # name -> the methods on a type this source does not define
        for k, u in self.units.items():
            if u.self_types is None:
                continue
            own = {t for n in u.self_types & self.typenames for t in self._bare(u.file, n) if t in self.types}
            for t in own:
                self.methods[t].add(k)
            if not own:
                self.anymethods[u.name].add(k)
        self.edges = {}
        self.registered = {k[1] for k, u in self.units.items() if "pyfunction" in u.attrs or "pyclass" in u.attrs}
        self.kernels = defaultdict(set)         # a Python name -> the functions and classes registered as it
        for k, u in self.units.items():
            if "pyfunction" in u.attrs or "pyclass" in u.attrs:
                self.kernels[u.py].add(k)
        # (a kernel a macro writes, dm_sin: the macros its file calls with its name)
        self.unfound = set()
        for rel, m in self.registering.items():
            for t in re.finditer(r"wrap_pyfunction!\(\s*([\w:]+)|add_class::<\s*([\w:]+)", m):
                n = (t.group(1) or t.group(2)).split("::")[-1]
                if any(k[1] == n for k in self.kernels.get(n, ())) or n in self.registered:
                    continue
                made = {k for f, calls in self.macrocalls.items() for mac, names in calls if n in names
                        for k in self.byname.get(mac, ()) if self.units[k].kind == "macro_rules"}
                self.kernels[n] |= made
                if not made:
                    self.unfound.add((rel, n))

    def _free(self, name):
        return {k for k in self.byname.get(name, ()) if self.units[k].self_types is None}

    def _files(self, rel, path):
        """The files a module path in file rel may name (none: not this source's module)."""
        q = path[-1]
        if q == "self" and len(path) == 1:
            return {rel}
        if q == "super":
            here = _files_up(rel)
            for _ in path[1:]:
                here = {y for x in here for y in _files_up(x)}
            return {f for f in here if f in self.uses}
        if q == "crate":
            return {rel.split("/")[0] + "/lib.rs"}
        got = set(self.modfiles.get(q, ()))
        for full in self.uses[rel].get(q, ()):          # (use a::b as q)
            if full != path and full[-1] != q:
                got |= self._files(rel, full)
        return got

    def _bare(self, rel, name, seen=()):
        """The free units a bare name in file rel stands for."""
        if (rel, name) in seen:
            return set()
        if not seen and (rel, name) in self._names:
            return self._names[rel, name]
        seen = (*seen, (rel, name))
        got = {k for k in self.infile.get((rel, name), ()) if self.units[k].self_types is None}
        if not got:
            for path in self.uses[rel].get(name, ()):
                got |= self._path(rel, path[:-1], path[-1], seen) if len(path) > 1 else set()
        if not got:
            for path in self.globs[rel]:
                for f in self._files(rel, path):
                    got |= self._bare(f, name, seen)
        if not got:                             # (macros are seen without an import)
            got = {k for k in self.byname.get(name, ()) if self.units[k].kind == "macro_rules"}
        if len(seen) == 1:
            self._names[rel, name] = got
        return got

    def _path(self, rel, path, name, seen=()):
        """The units a path's last name stands for."""
        got, files = set(), self._files(rel, path)
        for f in files:
            got |= self._bare(f, name, seen)
        q = path[-1]
        owners = {t for t in self._bare(rel, q, seen) if t in self.types} if q not in ("self", "super", "crate") else set()
        if not owners and len(path) > 1 and q in self.typenames:
            owners = {t for t in self._path(rel, path[:-1], q, seen) if t in self.types}
        for t in owners:
            got |= {k for k in self.methods[t] if self.units[k].name == name}
        # (a module of ours without the name: a macro made it, or a re-export this does not follow)
        return got if got or not files else self._free(name)

    def links(self, key):
        """(the units key names, the method names it calls)."""
        if key not in self.edges:
            u, out, meth = self.units[key], set(), set()
            for dot, path, name in u.refs:
                if dot:
                    meth.add(name)
                elif path and path[-1] == "Self":
                    meth.add(name)
                elif path:
                    out |= self._path(u.file, path, name)
                    for p in path:
                        if p in self.typenames:
                            out |= {t for t in self._bare(u.file, p) if t in self.types}
                else:
                    out |= self._bare(u.file, name)
            if u.self_types:
                out |= {t for n in u.self_types & self.typenames for t in self._bare(u.file, n) if t in self.types}
            self.edges[key] = out, meth
        return self.edges[key]

    def reach(self, names, attrs=()):
        """The units the kernels of the Python names can run; attrs: the attributes Python may ask of their objects."""
        seen, types, meth = set(), set(), set(attrs)
        stack = [k for n in names for k in self.kernels.get(n, ())]
        while True:
            while stack:
                k = stack.pop()
                if k in seen:
                    continue
                seen.add(k)
                out, me = self.links(k)
                meth |= me
                if k in self.types:
                    types.add(k)
                stack.extend(x for x in out if x not in seen)
            stack = [k for t in types for k in self.methods[t] if k not in seen and (
                self.units[k].name in meth or self.units[k].py in meth or self.units[k].trait
                or self.units[k].name.startswith("__") or "#[new]" in self.units[k].attrs)]
            stack += [k for n in meth for k in self.anymethods.get(n, ()) if k not in seen]
            if not stack:
                return seen


def _files_up(rel):
    """The files that may be the parent module of file rel (a mod in the file itself: the file)."""
    d, _, f = rel.rpartition("/")
    if f in ("mod.rs", "lib.rs"):
        d = d.rpartition("/")[0] or d
    return {rel, f"{d}/mod.rs", f"{d}/lib.rs", f"{d}.rs"}


def _use_paths(s, head=()):
    """[(path, the name it gets)] of a use tree."""
    s = s.strip()
    if s.startswith("{"):
        out, d, a = [], 0, 1
        for i, c in enumerate(s):
            d += (c == "{") - (c == "}")
            if (c == "," and d == 1) or (c == "}" and d == 0):
                if s[a:i].strip():
                    out += _use_paths(s[a:i], head)
                a = i + 1
        return out
    first, sep, rest = s.partition("::")
    if sep and "{" not in first:
        return _use_paths(rest, head + ((first.strip(),) if first.strip() else ()))
    name, _, alias = s.partition(" as ")
    path = head + (name.strip(),)
    if path[-1] == "self" and len(path) > 1:
        path = path[:-1]
    return [(path, alias.strip() or path[-1])]
