"""The power plants' steam billows shipped for beamngEarth/plumes.lua (tools/build_plume_assets.py, after devo343's
Earth Power Plants add-on): every billow's detail levels read right by the engine (the "_L" rule, memory
dae-lod-names), no PNG in the folder (the TextureCooker deadlock, memory pmtiles-freeze), the materials name textures
the mod ships, every shape the Lua picks exists, and the tool still makes the shipped files."""
import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server" / "tests"))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))
import test_shape_lods  # noqa: E402

DIR = ROOT / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/power_plants/plumes"
LUA = ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/plumes.lua"
NS = "{http://www.collada.org/2005/11/COLLADASchema}"


class PlumeAssetsTest(unittest.TestCase):
    def test_detail_levels_read_right(self):
        import xml.etree.ElementTree as ET
        files = sorted(DIR.glob("*.dae"))
        self.assertGreater(len(files), 0)
        for p in files:
            self.assertEqual(test_shape_lods.misread(p), [], p.name)
            sizes = []
            for node in ET.parse(p).getroot().iter(NS + "node"):
                if node.find(NS + "instance_geometry") is not None:
                    base, size = test_shape_lods.trailing_number(node.attrib["name"])
                    self.assertEqual(base, p.stem + "_L", f"{p.name}: {node.attrib['name']}")
                    sizes.append(size)
            self.assertEqual(sorted(sizes), [1, 40], p.name)

    def test_no_png_and_small(self):
        names = os.listdir(DIR)
        self.assertEqual([n for n in names if n.lower().endswith(".png")], [])
        self.assertLess(sum((DIR / n).stat().st_size for n in names), 3_000_000)

    def test_materials_name_shipped_dds(self):
        import mod_textures_dds
        mats = json.loads((DIR / "plumes.materials.json").read_text())
        for tag in "ncgtfv":
            self.assertIn("bne_plume_" + tag, mats)
        for m in mats.values():
            st = m["Stages"][0]
            self.assertTrue(st["instanceOpacity"], m["name"])
            for slot in ("baseColorMap", "opacityMap"):
                path = st[slot]
                self.assertTrue(path.endswith(".dds"), path)
                self.assertTrue(mod_textures_dds.is_shipped(ROOT / "mod/beamng_earth" / path.lstrip("/")), path)

    def test_every_shape_the_lua_picks_exists(self):
        lua = LUA.read_text()
        pool = int(re.search(r"M\.POOL = (\d+)", lua).group(1))
        self.assertIn("M.DIR = '/levels/beamng_earth/art/shapes/beamngEarth/power_plants/plumes/'", lua)
        for tag in "ncgtfv":
            for age in "ymot":
                for k in range(1, pool + 1):
                    self.assertTrue((DIR / f"bne_plume_{tag}_{age}{k}.dae").is_file(), (tag, age, k))

    def test_the_tool_makes_the_shipped_shapes(self):
        import build_plume_assets as b
        made = b.shapes()
        self.assertEqual(sorted(made), sorted(p.name for p in DIR.glob("*.dae")))
        for name, text in made.items():
            self.assertEqual(text, (DIR / name).read_text(encoding="utf-8"), name)
        self.assertEqual(b.materials(), json.loads((DIR / "plumes.materials.json").read_text()))


if __name__ == "__main__":
    unittest.main()
