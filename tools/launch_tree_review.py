"""Prepare and launch a separate Smallgrid profile; does not close other games or touch their profiles."""
import sys,json,subprocess,shutil,argparse
from pathlib import Path
r=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--game',required=True,type=Path)
parser.add_argument('--profile',type=Path,default=r/'dist/forest-review-profile')
args=parser.parse_args()
profile=args.profile.resolve();cur=profile/'current'
for path in ('settings','mods','screenshots','lua/ge/extensions','mods/unpacked/tree_review/lua/ge/extensions','mods/unpacked/tree_review/scripts/tree_review'):
    (cur/path).mkdir(parents=True,exist_ok=True)
shutil.copyfile(r/'tools/tree_review_bridge.lua',cur/'mods/unpacked/tree_review/lua/ge/extensions/treeReview.lua')
shutil.copyfile(r/'tools/tree_review_bridge.lua',cur/'lua/ge/extensions/treeReview.lua')
(cur/'mods/unpacked/tree_review/scripts/tree_review/modScript.lua').write_text("extensions.load('treeReview')")
(cur/'settings/settings.json').write_text(json.dumps({'GraphicDisplayResolutions':'1600 900','GraphicDisplayModes':'Window','GraphicOverallQuality':'High','AudioMasterVol':0,'onlineFeatures':'disable','telemetry':False,'lastVersion':'0.40.6.0.312033','disableModsAfterUpdate':False}))
p=subprocess.Popen([str(args.game),'-nosteam','-userpath',str(profile),'-lua',"extensions.load('treeReview')"],
                   creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
(profile/'game.pid').write_text(str(p.pid));print('Review game PID',p.pid)
