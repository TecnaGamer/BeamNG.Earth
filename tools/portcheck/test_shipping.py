"""Regression checks for the tracked release input inventory."""
import unittest

from shipping import inventory, source_lines


class ShippingTest(unittest.TestCase):
    def test_server_builder_glob_and_root_candidates(self):
        self.assertEqual(inventory(["launcher.py", "server/z.py", "server/tests/test_a.py", "server/a.py",
                                    "tools/build_app.py", "server/other/sub.py"]),
                         {"root_python_candidates": ["launcher.py"],
                          "server_hidden_imports": ["server/a.py", "server/z.py"]})

    def test_transport_crate_keeps_its_own_source_group(self):
        core = "native/earthfast/transport/src/lib.rs"
        self.assertEqual(inventory([core, "native/earthfast/transport/target/build/out.rs",
                                    "native/earthfast/transport/src/notes.md"]),
                         {"rust_sources.earth-transport": [core]})

    def test_lines_count_shared_sources_once_and_skip_payload(self):
        files = ["native/launcher/src/lib.rs", "native/texdds/src/lib.rs", "native/earthfast/src/texdds.rs",
                 "native/earthfast/transport/src/lib.rs", "launcher.py", "server/a.py",
                 "tools/gcpatch/bngearth_gcpatch.c", "tools/gcpatch/bngearth_common.h",
                 "mod/beamng_earth/ui/a.vue", "tools/build_app.py", "native/viewer/src/main.rs"]
        counts = source_lines(inventory(files), lambda paths: [10] * len(paths))
        self.assertEqual(counts, {"lines": {"Rust": 40, "Python": 20, "C and headers": 20},
                                  "rust_source_percent": 50.0})
        self.assertIsNone(source_lines({}, lambda paths: [])["rust_source_percent"])

    def test_payload_includes_new_extensions_and_ignores_unrelated_projects(self):
        paths = ["mod/beamng_earth/ui/a.vue", "mod/texture_sources/a.NEW", "server/data/example",
                 "mod/other/a.lua", "native/viewer/src/main.rs", "native/earthfast/vendor/lib/src/lib.rs",
                 "native/earthfast/src/host/mod.rs", "tools/gcpatch/bngearth_cloudctl.c", "tools/gcpatch/test_sigs.c"]
        self.assertEqual(inventory(paths), {"payload.vue": [paths[0]], "payload.new": [paths[1]],
                                            "payload.extensionless": [paths[2]], "rust_sources.earthfast": [paths[6]],
                                            "linux_helper.c": [paths[7]]})


if __name__ == "__main__":
    unittest.main()
