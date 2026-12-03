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
    BNGE_GAME_ARGS, -nouserpath, a later -userpath in Steam's options beside ours)."""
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

    def test_disagreeing_steam_configs_adopt_no_profile(self):
        # (r262 cut 2: several Steam configs with different lines are unknown; dev adopted the first root's line.
        # Fewer adoptions, never another folder: the profile is then the launcher's own, as with no -userpath)
        import launcher
        from server.tests.test_launcher_linux import SteamLaunchOptionsTest
        reg = SteamLaunchOptionsTest.REGISTRY
        with tempfile.TemporaryDirectory() as d:
            mine = os.path.join(d, "mine")
            os.makedirs(os.path.join(mine, "current"))
            one, two = os.path.join(d, "one"), os.path.join(d, "two")
            for root, line in ((one, f"-userpath {mine}"), (two, "-gfx dx11")):
                os.makedirs(root)
                with open(os.path.join(root, "registry.vdf"), "w") as f:
                    f.write(reg.replace("DRI_PRIME=1 gamemoderun %command% -gfx dx11", line))
            self.assertEqual(launcher.steam_user_path(launcher.steam_launch_options([one])),
                             os.path.join(mine, "current"), "one config: adopted, as on dev")
            self.assertIsNone(launcher.steam_launch_options([one, two]))
            self.assertIsNone(launcher.steam_user_path(launcher.steam_launch_options([one, two])),
                              "two that disagree: none adopted (dev: the first)")


if __name__ == "__main__":
    unittest.main()
