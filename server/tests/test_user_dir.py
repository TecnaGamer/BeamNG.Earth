"""The game's own user folder (hello.userPath) against the server's (GitHub #770: the game used another BeamNG user
folder, never found the world's files: the car on a flat plane, "loading terrain" for good)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import apppaths  # noqa: E402
import earthd  # noqa: E402


class Conn:
    def __init__(self):
        self.sent = []

    def send(self, m):
        self.sent.append(m)


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ours = os.path.join(self.tmp.name, "ours", "current")
        self.theirs = os.path.join(self.tmp.name, "Mikołaj", "Documents", "BeamNG.drive", "current")
        for d in (self.ours, self.theirs):
            os.makedirs(os.path.join(d, "mods"))
        self.dd = os.path.join(self.tmp.name, "data")
        patch = mock.patch.object(apppaths, "data_dir", return_value=self.dd)
        patch.start()
        self.addCleanup(patch.stop)

    def check(self, game):
        srv = mock.Mock(user_dir=self.ours)
        conn = Conn()
        earthd.Server.check_user_dir(srv, conn, game)
        return conn.sent

    def test_the_same_folder_says_nothing(self):
        self.assertEqual(self.check(self.ours + os.sep), [])
        self.assertEqual(self.check(None), [])
        self.assertIsNone(apppaths.saved_user_dir())

    def test_another_folder_is_told_and_saved(self):
        sent = self.check(self.theirs.replace(os.sep, "/") + "/")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["type"], "user_dir_mismatch")
        self.assertEqual(os.path.normpath(sent[0]["game"]), os.path.normpath(self.theirs))
        self.assertEqual(os.path.normpath(apppaths.saved_user_dir()), os.path.normpath(self.theirs))

    def test_a_folder_we_cannot_see_is_not_judged(self):
        """Proton's C:/users/steamuser/..., a Flatpak sandbox's home: not the host's paths."""
        self.assertEqual(self.check("C:/users/steamuser/AppData/Local/BeamNG/BeamNG.drive/current/"), [])
        self.assertEqual(self.check(os.path.join(self.tmp.name, "nowhere")), [])
        self.assertIsNone(apppaths.saved_user_dir())

    def test_the_launcher_starts_with_the_game_s_folder(self):
        import launcher
        apppaths.set_user_dir(self.theirs)
        with mock.patch.object(launcher.apppaths, "data_dir", return_value=self.dd):
            self.assertEqual(os.path.normpath(launcher.user_folder()), os.path.normpath(self.theirs))


class SteamUserPathTest(unittest.TestCase):
    def test_the_launch_options_user_folder(self):
        """A -userpath in Steam's launch options wins in the game (Discord 2026-11-05: "the fix was removing the custom
        launch option from steam"): the launcher uses it too."""
        import launcher
        with tempfile.TemporaryDirectory() as d:
            base = os.path.join(d, "My Games", "BeamNG.drive")
            os.makedirs(os.path.join(base, "current"))
            self.assertEqual(launcher.steam_user_path(f'-userpath "{base}" -gfx dx11'), os.path.join(base, "current"))
            plain = os.path.join(d, "plain")
            os.makedirs(plain)
            self.assertEqual(launcher.steam_user_path(f"-gfx dx11 -userpath {plain}"), plain)
        for line in (None, "", "-gfx dx11", "-userpath /no/such/folder"):
            self.assertIsNone(launcher.steam_user_path(line))


class NoNewUserpathInferenceTest(unittest.TestCase):
    """tq262 own pass (Codex r262 P2 'effective -userpath still unresolved': CARRIED, dev behaviour). The skypatch
    branch must not make it worse: no new place reads, guesses or passes a -userpath, and the one rule that reads it
    from Steam's launch options is dev's. The effective profile stays unresolved exactly as on dev (relative paths,
    BNGE_GAME_ARGS, -nouserpath, a later -userpath in Steam's options beside ours). Which Steam line is read is dev's
    rule too (tq262 r12, ProfileRuleTest): the r262 cut's "configs that disagree adopt no -userpath" is gone, the
    first non-empty line wins again as on dev."""
    ROOT = os.path.join(HERE, "..", "..")
    # (module, enclosing function): what each -userpath site does (the same set as dev at bb9014a92)
    DEV_SITES = {("launcher.py", "run"): "adopts steam_user_path(Steam's line) as the profile (GitHub #770)",
                 ("launcher.py", "start_game"): "passes -userpath <the launcher's profile> to the native game",
                 ("launcher.py", "steam_user_path"): "the one regex reading -userpath from Steam's line",
                 ("gameinstall.py", "direct_args"): "passes -userpath to a direct start"}

    def sites(self):
        import ast
        out = set()
        for fn in ("launcher.py", "install.py", "gameinstall.py", "bmplaunch.py", "apppaths.py", "skypatch.py"):
            with open(os.path.join(self.ROOT, fn), encoding="utf-8") as f:
                tree = ast.parse(f.read())

            def walk(node, stack):
                for ch in ast.iter_child_nodes(node):
                    st = stack + [ch.name] if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                               ast.ClassDef)) else stack
                    doc = isinstance(node, ast.Expr)            # (a docstring or a bare string: not code)
                    if (isinstance(ch, ast.Constant) and isinstance(ch.value, str) and not doc and
                            "userpath" in ch.value.lower()) or \
                            (isinstance(ch, ast.Name) and ch.id == "steam_user_path") or \
                            (isinstance(ch, ast.Attribute) and ch.attr == "steam_user_path"):
                        out.add((fn, ".".join(stack) or "<module>"))
                    walk(ch, st)
            walk(tree, [])
        return out

    def test_the_userpath_sites_are_dev_s(self):
        self.assertEqual(sorted(self.sites()), sorted(self.DEV_SITES), "a new -userpath site: is it a new inference?")

    def test_the_rule_is_dev_s(self):
        # (an independent copy of dev's steam_user_path, bb9014a92; the branch's must answer the same)
        import re
        import launcher

        def dev(line):
            m = re.search(r'(?:^|\s)-userpath\s+(?:"([^"]+)"|(\S+))', line or "")
            if not m:
                return None
            p = apppaths.clean(m.group(1) or m.group(2))
            if not p or not os.path.isdir(p):
                return None
            cur = os.path.join(p, "current")
            return cur if os.path.isdir(cur) else p
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a b"), os.path.join(d, "c")
            os.makedirs(os.path.join(a, "current"))
            os.makedirs(b)
            words = ["-userpath", f'"{a}"', b, a, "-gfx", "dx11", "-USERPATH", "%command%", "-noLoadShaderCache",
                     '"', "-userpath=" + b, "x-userpath", ""]
            import itertools
            for n in range(1, 4):
                for combo in itertools.product(words, repeat=n):
                    for sep in (" ", "\t"):
                        line = sep.join(combo)
                        self.assertEqual(launcher.steam_user_path(line), dev(line), repr(line))


def dev_launch_options(roots, appid):
    """An independent copy of dev's (bb9014a92) Steam launch options lookup, the oracle of ProfileRuleTest: the first
    non-empty LaunchOptions of appid over roots in order, config/config.vdf before registry.vdf, each file parsed by
    dev's lenient reader; "" when a file was read and none had a line; None when no file was read."""
    import re

    def vdf(text):
        text = re.sub(r"(^|\s)//[^\n]*", r"\1", text)
        out, stack, key = {}, [], None
        cur = out
        for quoted, brace in re.findall(r'"((?:\\.|[^"\\])*)"|([{}])', text):
            if brace == "{":
                stack.append((cur, key))
                cur, key = {}, None
            elif brace == "}":
                done, (cur, key) = cur, stack.pop()
                cur[key] = done
                key = None
            elif key is None:
                key = re.sub(r"\\(.)", r"\1", quoted)
            else:
                cur[key] = re.sub(r"\\(.)", r"\1", quoted)
                key = None
        return out

    def first(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == appid and isinstance(v, dict) and "LaunchOptions" in v:
                    return str(v["LaunchOptions"] or "")
                got = first(v)
                if got is not None:
                    return got
        return None

    seen = False
    for root in roots:
        for name in (os.path.join("config", "config.vdf"), "registry.vdf"):
            try:
                with open(os.path.join(root, name), encoding="utf-8", errors="replace") as f:
                    tree = vdf(f.read())
            except OSError:
                continue
            seen = True
            line = first(tree) or ""
            if line:
                return line
    return "" if seen else None


class ProfileRuleTest(unittest.TestCase):
    """tq262 r12 (Codex r262b P2 #1, INTRODUCED by the r262 cut: two configs that agree on -userpath but differ in
    another option adopted no profile, so the mod and the server used the default folder while Steam used the
    player's). The lookup is dev's again: EVERY combination of two Steam roots x {config.vdf, registry.vdf} x each
    file state gives the line and the profile of an independent copy of dev's rule (dev_launch_options). The
    PRE-EXISTING gaps of that rule (no client identity, an explicit empty line loses to a stale one) are kept: they
    are the documented cost of the cut, not fixed here."""
    STATES = ("missing", "folder", "no app", "empty", "-console", "-userpath {A}", "-userpath {A} -console",
              "-userpath {B}")

    def test_every_combination_is_dev_s(self):
        import itertools
        import launcher
        from server.tests.test_launcher_linux import SteamLaunchOptionsTest
        with tempfile.TemporaryDirectory() as d:
            prof = {"A": os.path.join(d, "profA"), "B": os.path.join(d, "profB")}
            os.makedirs(os.path.join(prof["A"], "current"))
            os.makedirs(prof["B"])
            roots = {}
            for cs, rs in itertools.product(self.STATES, repeat=2):
                root = os.path.join(d, f"r{len(roots)}")
                os.makedirs(os.path.join(root, "config"))
                for name, state, text in ((os.path.join("config", "config.vdf"), cs, SteamLaunchOptionsTest.CONFIG),
                                          ("registry.vdf", rs, SteamLaunchOptionsTest.REGISTRY)):
                    path = os.path.join(root, name)
                    if state == "missing":
                        continue
                    if state == "folder":
                        os.makedirs(path)
                        continue
                    if state == "no app":
                        text = text.replace(f'"{launcher.APP_ID}"', '"1"')
                    line = "" if state in ("empty", "no app") else state.format(**prof)
                    with open(path, "w") as f:
                        f.write(text.replace("DRI_PRIME=1 gamemoderun %command% -gfx dx11", line))
                roots[(cs, rs)] = root
            n = 0
            for a, b in itertools.product(sorted(roots), repeat=2):
                pair = [roots[a], roots[b]]
                want = dev_launch_options(pair, launcher.APP_ID)
                got = launcher.steam_launch_options(pair)
                self.assertEqual(got, want, (a, b))
                self.assertEqual(launcher.steam_user_path(got), launcher.steam_user_path(want), (a, b))
                n += 1
            self.assertEqual(n, len(self.STATES) ** 4)
            # (the cases r262b named: two configs agreeing on the profile adopt it; the first non-empty line wins)
            agree = [roots[("-userpath {A} -console", "missing")], roots[("-userpath {A}", "missing")]]
            self.assertEqual(launcher.steam_user_path(launcher.steam_launch_options(agree)),
                             os.path.join(prof["A"], "current"))
            # (CARRIED, dev: an explicit empty line in the first root loses to a stale line in the second)
            self.assertEqual(launcher.steam_launch_options([roots[("empty", "missing")],
                                                            roots[("-userpath {B}", "missing")]]),
                             "-userpath " + prof["B"])


if __name__ == "__main__":
    unittest.main()
