"""Inspect every installed tree revision in the explicitly selected isolated review profile."""
import argparse
import json
from pathlib import Path
from tree_review_bridge import lua

ROOT=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--profile',type=Path,default=ROOT/'dist/forest-review-profile')
args=parser.parse_args()
models=json.loads((ROOT/'tools/tree_assets/models.json').read_text())
rows=[]
base='/levels/beamng_earth/art/shapes/beamngEarth/trees_europe/'
for row in models:
    path=base+row['asset_file']
    code="local p=ShapePreview();p:setObjectModel('"+path+"');return p:getTSShapeInfo()"
    info=lua(args.profile/'current',code,timeout=120)
    assert [d['size'] for d in info['details']] == [600,180,60,25,-1], row['asset_file']
    assert info['details'][3]['subShapeNum'] == -1, 'Imposter not registered'
    rows.append({'model':row['asset_file'],'shape_info':info})
out=ROOT/'tools/tree_assets/perf_results'
(out/'v3-engine-shapes.json').write_text(json.dumps(rows,indent=2)+'\n')
settings=lua(args.profile/'current',"return {fps=settings.getValue('fpsLimitEnabled'),background=settings.getValue('fpsLimitBackgroundEnabled'),vsync=settings.getValue('vsync'),resolution=settings.getValue('GraphicDisplayResolutions'),limiter=Engine.getCurrentFpsLimitReason and Engine.getCurrentFpsLimitReason() or {}}")
(out/'post-run-settings.json').write_text(json.dumps(settings,indent=2)+'\n')
print('Imported',len(rows),'v3 shapes; saved shape tables and restored settings')
print(json.dumps(rows[0],indent=2)[:2000])
