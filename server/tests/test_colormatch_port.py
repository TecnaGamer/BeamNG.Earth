"""The regional colour match's filters after PR #2424 (Rust steps, paced between the calls) against the code they
replaced, bit for bit: dt_blur, smooth_ratio, _components and _drop_small of server/colormatch.py, and how often each
gives its worker's time back (pacer.pace).

GOLDEN holds the answers of the old code: server/colormatch.py at 1967ddd51 with the native module committed there (739:
earthfast.colour_blur, colour_ratio and seam_components, which called pacer.pace from Rust). To make it again, unpack
that commit's server folder somewhere and give it to this file:
    python3 -B server/tests/test_colormatch_port.py --golden OLD/server
It imports only that folder's modules and prints GOLDEN's lines.
The inputs are integers over powers of two (no random generator, no libm), so they are the same on every machine; a
NaN's sign and payload are the CPU's choice, so every NaN is hashed as the same one."""
import hashlib
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

OLD = sys.argv[2] if sys.argv[1:2] == ["--golden"] else None      # (the old code's server folder)
sys.path.insert(0, OLD or str(Path(__file__).resolve().parents[1]))
import colormatch as cm  # noqa: E402
import fast  # noqa: E402

LINES = 64                                          # rows (columns) a blur filters between two pacing points
CELLS = 4096                                        # mask cells joined between two pacing points


def noise(h, w, salt):
    """(h, w) integers 0 .. 255 without a pattern: an integer hash of the cell."""
    y, x = np.mgrid[0:h, 0:w].astype(np.uint64)
    v = (x * np.uint64(374761393) + y * np.uint64(668265263) + np.uint64(salt * 1274126177)) & np.uint64(0xffffffff)
    v = ((v ^ (v >> np.uint64(13))) * np.uint64(1103515245)) & np.uint64(0xffffffff)
    return ((v ^ (v >> np.uint64(16))) & np.uint64(255)).astype(np.int64)


def image(h, w, channels, salt=1):
    """Linear light, 256ths."""
    return np.stack([noise(h, w, salt + k) for k in range(channels)], -1).astype(np.float32) / np.float32(256)


def with_values(a, *cells):
    a = a.copy()
    for at, v in cells:
        a[at] = v
    return a


def cuts(h, w):
    """A slanted line of cut cells, and one in sixteen of the others."""
    y, x = np.mgrid[0:h, 0:w]
    return (x == w // 2 + y // 4) | (noise(h, w, 9) < 16)


# name: (image, sigma, cut, passes). 3, 6 and 7 channels have their own code in the port, the other counts one for all
BLURS = {
    "one cell": (image(1, 1, 3), 2.5, None, 3),
    "one row": (image(1, 70, 3), 2.5, None, 3),
    "one column": (image(70, 1, 3), 2.5, None, 3),
    "one block each way": (image(64, 64, 3), 6.0, cuts(64, 64), 3),
    "one line past a block": (image(65, 129, 3), 6.0, cuts(65, 129), 3),
    "1 channel": (image(40, 70, 1), 9.0, cuts(40, 70), 3),
    "2 channels": (image(40, 70, 2), 9.0, cuts(40, 70), 3),
    "6 channels": (image(40, 70, 6), 9.0, cuts(40, 70), 3),
    "7 channels": (image(40, 70, 7), 9.0, cuts(40, 70), 3),
    "no cut": (image(40, 70, 3), 40.0, None, 3),
    "all cut": (image(40, 70, 3), 9.0, np.ones((40, 70), bool), 3),
    "narrow": (image(40, 70, 3), 0.125, None, 3),
    "5 passes": (image(40, 70, 3), 9.0, cuts(40, 70), 5),
    "no pass": (image(40, 70, 3), 0.0, None, 0),
    "transposed views": (image(70, 40, 3).transpose(1, 0, 2), 9.0, cuts(70, 40).T, 3),
    "reversed views": (image(40, 70, 3)[::-1, ::-1, ::-1], 9.0, cuts(40, 70)[::-1], 3),
    "NaN and infinity": (with_values(image(40, 70, 3), ((7, 9, 0), np.nan), ((20, 30, 1), np.inf)), 9.0,
                         cuts(40, 70), 3),      # (they fill their channels: a cut is a factor of 0)
    "no rows": (np.zeros((0, 5, 3), np.float32), 9.0, None, 3),
    "no columns": (np.zeros((5, 0, 3), np.float32), 9.0, None, 3),
}


def ratio_inputs(h, w):
    """USGS, S2 and the weights: a gain step in the middle, texture, some cells without weight."""
    u, s = image(h, w, 3, 20), image(h, w, 3, 20)
    s[:, w // 2:] *= np.float32(0.75)
    s[h // 3:h // 2, 5:9] = np.float32(0.9375)      # (a patch that only S2 has: the outlier rejection's work)
    w0 = np.where(noise(h, w, 30) < 32, 0, 1 + noise(h, w, 31)).astype(np.float32) / np.float32(256)
    return u, s, w0


_U, _S, _W = ratio_inputs(40, 70)
_WIDE = ratio_inputs(65, 129)
# name: (U, S, w0, sigma, the other arguments)
RATIOS = {
    "cut": (_U, _S, _W, 9.0, dict(cut=cuts(40, 70))),
    "cut, usgs": (_U, _S, _W, 9.0, dict(cut=cuts(40, 70), usgs=True)),
    "no cut, usgs": (_U, _S, _W, 9.0, dict(usgs=True)),
    "not robust": (_U, _S, _W, 9.0, dict(robust=0)),
    "not robust, usgs": (_U, _S, _W, 9.0, dict(robust=0, usgs=True)),
    "one round": (_U, _S, _W, 9.0, dict(robust=1, tau=0.0625)),
    "more blocks": (*_WIDE, 24.0, dict(cut=cuts(65, 129), usgs=True)),
    "no weight": (_U, _S, np.zeros_like(_W), 9.0, dict(usgs=True)),
    "transposed views": (_U.transpose(1, 0, 2), _S.transpose(1, 0, 2), _W.T, 9.0, dict(cut=cuts(40, 70).T, usgs=True)),
    "black": (with_values(_U, ((3, 4), 0.0), ((8, 8, 1), 0.0)), with_values(_S, ((3, 5), 0.0), ((8, 60, 2), 0.0)), _W,
              9.0, dict(cut=cuts(40, 70), usgs=True)),
    "NaN": (with_values(_U, ((8, 8, 1), np.nan)), _S, _W, 9.0, dict(cut=cuts(40, 70), usgs=True)),  # (it fills all)
    "NaN, not robust": (with_values(_U, ((8, 8, 1), np.nan)), _S, _W, 9.0, dict(robust=0, usgs=True)),
}


def comb(h, w):
    """Teeth joined by the last row alone: their roots meet late."""
    m = np.zeros((h, w), bool)
    m[:, ::3] = m[-1] = True
    return m


def lines(h, w):
    """Slanted and straight lines apart from each other, of many lengths."""
    y, x = np.mgrid[0:h, 0:w]
    return ((x + y) % 11 == 0) & (noise(h, w, 40) >= 24) | ((y % 16 == 0) & (x > y))


MASKS = {
    "empty": np.zeros((9, 7), bool),
    "no rows": np.zeros((0, 7), bool),
    "no columns": np.zeros((7, 0), bool),
    "full, one block": np.ones((64, 64), bool),
    "full, a cell more": np.ones((17, 241), bool),
    "one column": noise(200, 1, 41) < 160,
    "one row": noise(1, 200, 42) < 160,
    "both edges": np.array([[1, 0, 0, 1], [0, 0, 0, 0], [0, 1, 0, 1], [1, 0, 1, 0]], bool),
    "sparse": noise(90, 110, 43) < 64,
    "dense": noise(90, 110, 44) < 128,
    "comb": comb(70, 100),
    "lines": lines(90, 110),
    "transposed view": lines(110, 90).T,
}
FILTERS = {                                         # min_cells, min_score, max_incons
    "all": (1, 0.0, 1e9),
    "long": (6, 0.0, 1e9),
    "scored": (3, 0.5, 1e9),
    "consistent": (3, 0.25, 0.5),
}


def digest(*arrays):
    h = hashlib.sha256()
    for a in arrays:
        a = np.array(a)
        a = a.astype(a.dtype.newbyteorder("<"))
        if a.dtype.kind == "f":
            a[np.isnan(a)] = np.nan
        h.update(f"{a.dtype.str}{a.shape}".encode())
        h.update(a.tobytes())
    return h.hexdigest()[:32]


def paced(f):
    """(f(), the calls of pacer.pace during it)"""
    with mock.patch.object(cm.pacer, "pace") as pace:
        out = f()
    return out, pace.call_count


def blur(case):
    a, sigma, cut, passes = BLURS[case]
    out, calls = paced(lambda: cm.dt_blur(a, sigma, cut, passes))
    return digest(out), calls


def ratio(case):
    u, s, w0, sigma, kw = RATIOS[case]
    out, calls = paced(lambda: cm.smooth_ratio(u, s, w0, sigma, **kw))
    return digest(*out), calls


def components(case):
    out, calls = paced(lambda: cm._components(MASKS[case]))
    return digest(*out), calls


def kept(case, which):
    """_drop_small's mask and what it says of each part kept: a score and a step (256ths) with some spread."""
    mask = MASKS[case]
    h, w = mask.shape
    score = noise(h, w, 50).astype(np.float32) / np.float32(256)
    step = np.stack([128 + noise(h, w, 51 + k) // (1 + 7 * (np.mgrid[0:h, 0:w][1] % 32 < 16)) for k in range(3)], -1)
    (mask, stats), calls = paced(lambda: cm._drop_small(mask, FILTERS[which][0], score, FILTERS[which][1],
                                                        step.astype(np.float32) / np.float32(256), FILTERS[which][2]))
    said = hashlib.sha256(repr([sorted(s.items()) for s in stats]).encode()).hexdigest()[:16]
    return digest(mask), len(stats), said, calls


def answers():
    out = {("blur", case): blur(case) for case in BLURS}
    out.update({("ratio", case): ratio(case) for case in RATIOS})
    out.update({("components", case): components(case) for case in MASKS})
    out.update({("kept, " + which, case): kept(case, which) for case in MASKS for which in FILTERS
                if case in ("empty", "both edges", "sparse", "comb", "lines", "transposed view")})
    return out


# (function, case): (digest, calls of pacer.pace); kept: (digest of the mask, parts, digest of their numbers, calls)
GOLDEN = {
    ("blur", "one cell"): ("35a6efaab79e8460f21fcf72de2f5cc9", 12),
    ("blur", "one row"): ("461d091edbdab853e73b8d0ddafdc60e", 15),
    ("blur", "one column"): ("94c0873c01d6b7d4f835bcc5f35bfd44", 15),
    ("blur", "one block each way"): ("a7d15863bfaffb554534c66765a78803", 12),
    ("blur", "one line past a block"): ("34c49e0604a73491a69a85a2e53f3b27", 21),
    ("blur", "1 channel"): ("ce34a0193863f41e6ae3f6cb1fef5926", 15),
    ("blur", "2 channels"): ("ff08e03de88ce2b218e4035bec3e079c", 15),
    ("blur", "6 channels"): ("45ef8b3891f7c8172518745fe9246b0e", 15),
    ("blur", "7 channels"): ("63915e01c97af5eec5ec0b67bb5ca6d7", 15),
    ("blur", "no cut"): ("b453ef650efbb77bfe2b8816750ef439", 15),
    ("blur", "all cut"): ("f0596ede48ab584293def45a7d4fec7b", 15),
    ("blur", "narrow"): ("f4acd64a78ee47cee80c0b7ad4f2102b", 15),
    ("blur", "5 passes"): ("b435f47ef7260131add35db0d03b45a4", 25),
    ("blur", "no pass"): ("f0596ede48ab584293def45a7d4fec7b", 0),
    ("blur", "transposed views"): ("8e753142447d145001744307e79543c3", 15),
    ("blur", "reversed views"): ("184bc5465b27b0a257132bf1ea731d74", 15),
    ("blur", "NaN and infinity"): ("29d091d1bb2cb54ca2a416beadaec704", 15),
    ("blur", "no rows"): ("b0def82f784224f357cba88ff523085c", 9),
    ("blur", "no columns"): ("df662e27cbbee8ce4d2fc7ea71c5dfca", 9),
    ("ratio", "cut"): ("9ea7a9728667567428597d48cf5f7e7b", 48),
    ("ratio", "cut, usgs"): ("1065391d86bed55e8743a2c86a21e475", 48),
    ("ratio", "no cut, usgs"): ("10b3c00848f775cf195748f47bfece9a", 48),
    ("ratio", "not robust"): ("d225039d8e0493bd864f34dc6c7e4137", 16),
    ("ratio", "not robust, usgs"): ("92bcb7e6b604575367b9ea0baa4b91be", 16),
    ("ratio", "one round"): ("e9ebcba419e83ca993b912cf15dd0d65", 32),
    ("ratio", "more blocks"): ("e1f3a4b4a5deebc3697062b0053cf450", 66),
    ("ratio", "no weight"): ("debfc4fa1795a4e41429bbbc57d9ba70", 48),
    ("ratio", "transposed views"): ("181840da723079c4007ad398b27f7f7f", 48),
    ("ratio", "black"): ("eee334be5abd35790bf22a3ba4f69e84", 48),
    ("ratio", "NaN"): ("9347957d2d21915c436c94e244e4aace", 48),
    ("ratio", "NaN, not robust"): ("844e4ab76743e679c2e51012e5040e10", 16),
    ("components", "empty"): ("41610f6b236f285151d5d904eff8342a", 0),
    ("components", "no rows"): ("41610f6b236f285151d5d904eff8342a", 0),
    ("components", "no columns"): ("41610f6b236f285151d5d904eff8342a", 0),
    ("components", "full, one block"): ("8d072abf8b228d407a7ea3121c414a1e", 1),
    ("components", "full, a cell more"): ("f29fac99d353d8396b678219e3d55438", 2),
    ("components", "one column"): ("5135aa3245ca0c50ba1e92f4e48b5aaf", 1),
    ("components", "one row"): ("29ee1b11d3a2e0e1ca566cdcd426f16c", 1),
    ("components", "both edges"): ("e9132fe3b1833f82b7fb61903053e250", 1),
    ("components", "sparse"): ("e062fe45c9d1240cec0f34070b9b643f", 1),
    ("components", "dense"): ("87aad40ddb93229608b01a965904c6a5", 2),
    ("components", "comb"): ("153236b1b5ae8e16f1e4fe61e30ba9e3", 1),
    ("components", "lines"): ("6604adbb9fd53e1f8c799a0720d4f04b", 1),
    ("components", "transposed view"): ("7552240ca944e588d32c330d5956c751", 1),
    ("kept, all", "empty"): ("3f1eef20e1a6d9744b2cf53e2b7f8402", 0, "4f53cda18c2baa0c", 0),
    ("kept, long", "empty"): ("3f1eef20e1a6d9744b2cf53e2b7f8402", 0, "4f53cda18c2baa0c", 0),
    ("kept, scored", "empty"): ("3f1eef20e1a6d9744b2cf53e2b7f8402", 0, "4f53cda18c2baa0c", 0),
    ("kept, consistent", "empty"): ("3f1eef20e1a6d9744b2cf53e2b7f8402", 0, "4f53cda18c2baa0c", 0),
    ("kept, all", "both edges"): ("470537176e487e6e6787b9d620588174", 3, "4073f4a04249d785", 4),
    ("kept, long", "both edges"): ("f2a504e49406d6de95c96de188837d4b", 0, "4f53cda18c2baa0c", 4),
    ("kept, scored", "both edges"): ("f2a504e49406d6de95c96de188837d4b", 0, "4f53cda18c2baa0c", 4),
    ("kept, consistent", "both edges"): ("f2a504e49406d6de95c96de188837d4b", 0, "4f53cda18c2baa0c", 4),
    ("kept, all", "sparse"): ("09406b2d4062f0263ed815f3d37a058a", 641, "3a57963826db54ed", 642),
    ("kept, long", "sparse"): ("d41be9e83968776a7e0fa20be0743aed", 70, "3a7a2384bec370a1", 642),
    ("kept, scored", "sparse"): ("e62c4a095868487d618fa9d1aa893975", 117, "91ca9a0d4cd34fe5", 642),
    ("kept, consistent", "sparse"): ("a11536af230bb6775cc066996a7f2a3c", 247, "21d4abc782aa85dd", 642),
    ("kept, all", "comb"): ("0578b059daea9894d6319cfa1e26f130", 1, "38a630f6c1a5ee4d", 2),
    ("kept, long", "comb"): ("0578b059daea9894d6319cfa1e26f130", 1, "38a630f6c1a5ee4d", 2),
    ("kept, scored", "comb"): ("03050715661647e9e1dcc08de9fe776e", 0, "4f53cda18c2baa0c", 2),
    ("kept, consistent", "comb"): ("0578b059daea9894d6319cfa1e26f130", 1, "38a630f6c1a5ee4d", 2),
    ("kept, all", "lines"): ("f580a486267364117dac83a3de198fac", 47, "7fcd4c9bee9e581b", 48),
    ("kept, long", "lines"): ("096112f51b4552114a6ee122f3ea5c75", 20, "022971f7f78da31f", 48),
    ("kept, scored", "lines"): ("5a90c6959b9f16b7db53ad16fa1aa340", 17, "7e304a236b652e35", 48),
    ("kept, consistent", "lines"): ("e07c906a2ce90c9e09539648e5b0056c", 35, "101a06af0bd45d4a", 48),
    ("kept, all", "transposed view"): ("26a71e55ed4eb39c503bf8d36df961db", 54, "021312bc3fd7b476", 55),
    ("kept, long", "transposed view"): ("88c6919b380d5f77b9bce3d86318c1b8", 28, "d96f8d1d2c31ccdb", 55),
    ("kept, scored", "transposed view"): ("e49cc5b5fed3c5e9dc713a3f35ed441f", 19, "8eab56a94b9acf23", 55),
    ("kept, consistent", "transposed view"): ("d51dcd4d34f7dc144c33e163ea037918", 42, "1a1d2135614c33b7", 55),
}


def blur_calls(h, w, passes=3):
    """One before each axis of a pass and one after each block of its lines."""
    return passes * (2 + -(-h // LINES) + -(-w // LINES))


def native_threads():
    """How many threads have native frames under them, asked from a thread of its own (which does not count itself)."""
    got = []
    t = threading.Thread(target=lambda: got.append(fast._ef.exit_guard_counts()))
    t.start()
    t.join()
    return got[0][0] - 1


class ColormatchPortTest(unittest.TestCase):
    maxDiff = None

    def test_the_old_results_bit_for_bit(self):
        got = answers()
        self.assertEqual(sorted(got), sorted(GOLDEN))
        for key, want in GOLDEN.items():
            with self.subTest(key=key):
                self.assertEqual(got[key], want)

    def test_a_blur_paces_round_each_block(self):
        for case, (a, _sigma, _cut, passes) in BLURS.items():
            with self.subTest(case=case):
                self.assertEqual(blur(case)[1], blur_calls(*a.shape[:2], passes))
        for case, (u, _s, _w, _sigma, kw) in RATIOS.items():
            with self.subTest(case=case):
                self.assertEqual(ratio(case)[1], (kw.get("robust", 2) + 1) * (1 + blur_calls(*u.shape[:2])))

    def test_the_parts_pace_once_per_block_and_part(self):
        for case, mask in MASKS.items():
            with self.subTest(case=case):
                blocks = -(-int(mask.sum()) // CELLS)
                self.assertEqual(components(case)[1], blocks)
                parts = len(np.unique(cm._components(mask)[2]))
                self.assertEqual(kept(case, "all")[3], blocks + parts)
        self.assertEqual([components(c)[1] for c in ("empty", "full, one block", "full, a cell more")], [0, 1, 2])

    def test_inputs_stay_as_they_were(self):
        """A caller's arrays are read, never written (read-only ones work too)."""
        u, s, w0 = (a.copy() for a in (_U, _S, _W))
        cut = cuts(40, 70)
        for a in (u, s, w0, cut):
            a.flags.writeable = False
        cm.dt_blur(u, 9.0, cut)
        cm.smooth_ratio(u, s, w0, 9.0, cut, usgs=True)
        for a, b in ((u, _U), (s, _S), (w0, _W), (cut, cuts(40, 70))):
            self.assertEqual(a.tobytes(), b.tobytes())

    def test_refusals(self):
        """The errors of the old kernels, by their types."""
        with self.assertRaises(ZeroDivisionError):
            cm.dt_blur(_U, 0.0)
        with self.assertRaises(ZeroDivisionError):
            cm.smooth_ratio(_U, _S, _W, 0.0)
        with self.assertRaises(ValueError):
            cm.dt_blur(_U, 9.0, cuts(40, 71))
        with self.assertRaises(ValueError):
            cm.smooth_ratio(_U, _S, _W, 9.0, cuts(40, 71))
        with self.assertRaises(ValueError):
            cm.smooth_ratio(_U, _S[:-1], _W, 9.0)
        with self.assertRaises(ValueError):
            cm.smooth_ratio(_U, _S, _W[:, :-1], 9.0)
        with self.assertRaises(ValueError):
            cm.smooth_ratio(_U[..., :2], _S[..., :2], _W, 9.0)

    def test_an_error_while_pacing_reaches_the_caller(self):
        for f in (lambda: cm.dt_blur(_U, 9.0), lambda: cm.smooth_ratio(_U, _S, _W, 9.0),
                  lambda: cm._components(MASKS["sparse"])):
            with mock.patch.object(cm.pacer, "pace", side_effect=[None, KeyError("stop")]), self.assertRaises(KeyError):
                f()
                cm.dt_blur(_U, 9.0)                 # (the parts of the small mask pace once)

    @unittest.skipUnless(getattr(fast._ef, "COLOUR_BATCH_ABI", None) == 1, "needs COLOUR_BATCH_ABI 1 (earthfast 742)")
    def test_no_native_frame_under_a_pace(self):
        """What the port is for: a worker asleep in pacer.pace has no Rust frame under it."""
        inside, base = [], native_threads()
        with mock.patch.object(cm.pacer, "pace", lambda: inside.append(native_threads())):
            cm.dt_blur(_U, 9.0)
            cm.smooth_ratio(_U, _S, _W, 9.0)
            cm._components(MASKS["both edges"])
            kept("both edges", "all")
        self.assertGreater(len(inside), 60)
        self.assertEqual(set(inside), {base})

    @unittest.skipUnless(getattr(fast._ef, "COLOUR_BATCH_ABI", None) == 1, "needs COLOUR_BATCH_ABI 1 (earthfast 742)")
    def test_steps_out_of_turn(self):
        """The map's hole fill asks for the parts in one call: the same as the paced steps. A step out of its turn is
        refused, and a result is handed out once."""
        for case, mask in MASKS.items():
            with self.subTest(case=case):
                self.assertEqual(digest(*fast._ef.seam_components(mask)), GOLDEN["components", case][0])
        job = fast._ef.ColourBlur(_U, 9.0, 3, None)
        self.assertRaises(ValueError, job.finish)
        while job.pending():
            job.advance()
        self.assertRaises(ValueError, job.advance)
        job.finish()
        self.assertRaises(ValueError, job.finish)
        job = fast._ef.ColourRatio(_U, _S, _W, 9.0, 2, 0.25, 0.001, False, None)
        self.assertRaises(ValueError, job.advance, _W)
        self.assertRaises(ValueError, job.begin, _U[:-1], _S[:-1])
        job.begin(_U, _S)
        self.assertRaises(ValueError, job.begin, _U, _S)
        self.assertRaises(ValueError, job.advance, _W[:-1])
        self.assertRaises(ValueError, job.finish)
        job = fast._ef.SeamComponents(MASKS["full, a cell more"])
        self.assertRaises(ValueError, job.finish)
        self.assertRaises(ValueError, job.groups)


if __name__ == "__main__":
    if OLD:
        assert Path(fast._ef.__file__).parent == Path(cm.__file__).parent == Path(OLD)
        for key, want in answers().items():
            print(f"    {key!r}: {want!r},".replace("'", '"'))
    else:
        unittest.main()
