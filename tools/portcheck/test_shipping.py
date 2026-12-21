"""Regression checks for the tracked release input inventory."""
import unittest

from shipping import inventory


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

    def test_payload_includes_new_extensions_and_ignores_unrelated_projects(self):
        paths = ["mod/beamng_earth/ui/a.vue", "mod/texture_sources/a.NEW", "server/data/example",
                 "mod/other/a.lua", "native/viewer/src/main.rs", "native/earthfast/vendor/lib/src/lib.rs",
                 "native/earthfast/src/host/mod.rs", "tools/gcpatch/bngearth_cloudctl.c", "tools/gcpatch/test_sigs.c"]
        self.assertEqual(inventory(paths), {"payload.vue": [paths[0]], "payload.new": [paths[1]],
                                            "payload.extensionless": [paths[2]], "rust_sources.earthfast": [paths[6]],
                                            "linux_helper.c": [paths[7]]})


if __name__ == "__main__":
    unittest.main()
