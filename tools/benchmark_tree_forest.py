"""Replay one recorded geographic forest with production Forest routing; write raw A/B/B/A frame logs."""
import sys,json,time,zipfile,shutil,hashlib,argparse
from pathlib import Path
r=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(r/'tools'))
from tree_review_bridge import lua as execute
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--profile',type=Path,default=r/'dist/forest-review-profile')
parser.add_argument('--duration',type=float,default=30)
args=parser.parse_args()
if args.duration < 10:parser.error('Use at least ten seconds per sample')
CUR=args.profile.resolve()/'current'
def lua(code):return execute(CUR,code)
out=r/'tools/tree_assets/perf_results'
expected=json.loads((out/'forest-input.json').read_text())['items']
deadline=time.monotonic()+120
while time.monotonic()<deadline:
    if lua("return getMissionFilename():find('smallgrid',1,true) ~= nil and scenetree.MissionGroup ~= nil"):break
    time.sleep(2)
else:raise RuntimeError('Review level did not load')
lua("if package.loaded['treeForestBench'] then package.loaded['treeForestBench'].stop() end;return true")
source=r/'dist/beamng_europe_tree_models_prototype.zip'
name='tree-review-'+hashlib.sha256(source.read_bytes()).hexdigest()[:10]+'.zip'
shutil.copyfile(source,CUR/'mods'/name)
lua("core_modmanager.workOffChangedMod('/mods/"+name+"','added');return true")
target=r/'dist/tree-review-runtime-prepared.zip'
with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED) as z:
    root=r/'mod/beamng_earth'
    for p in (root/'lua/ge/extensions/beamngEarth').rglob('*.lua'):z.write(p,p.relative_to(root).as_posix())
    z.write(r/'tools/tree_forest_bench.lua','lua/ge/extensions/treeForestBench.lua')
runtime='tree-review-runtime-'+hashlib.sha256(target.read_bytes()).hexdigest()[:10]+'.zip'
shutil.copyfile(target,CUR/'mods'/runtime)
lua("core_modmanager.workOffChangedMod('/mods/"+runtime+"','added');package.loaded['beamngEarth/trees']=nil;package.loaded['beamngEarth/easterntrees']=nil;package.loaded['treeForestBench']=nil;return true")
shutil.copyfile(out/'forest-replay.json',CUR/'tree-forest-replay.json')
print('runtime mounted',flush=True)
stats=[]
try:
    for i,v in enumerate(('stock','east','east','stock')):
        print('start',i,v,lua("return require('treeForestBench').start('"+v+"')"),flush=True)
        deadline=time.monotonic()+150
        while time.monotonic()<deadline:
            state=lua("return require('treeForestBench').status()")
            if state['items']==expected and state['pending']==0:break
            time.sleep(2)
        else:raise RuntimeError('Forest never settled: '+str(state))
        validation=lua("return require('treeForestBench').validate()")
        (out/f'shapes-{i}-{v}.json').write_text(json.dumps(validation,indent=2)+'\n')
        lua('be:reloadCollision();return true')
        time.sleep(10)
        shot='forest-'+v
        lua("screenshot.doScreenshot(nil,nil,'/screenshots/"+shot+"','png');return true")
        time.sleep(2)
        shutil.copyfile(CUR/('screenshots/'+shot+'.png'),out/(shot+'.png'))
        print('recording',i,v,flush=True)
        logpath=CUR/'beamng.log'
        logoffset=logpath.stat().st_size
        lua("return require('treeForestBench').record()")
        time.sleep(args.duration)
        filename=f'forest-perf-{i}-{v}.json'
        print(lua("return require('treeForestBench').finish('/"+filename+"')"),flush=True)
        shutil.copyfile(CUR/filename,out/filename)
        data=json.loads((out/filename).read_text());samples=sorted(data['frame_ms'])
        with logpath.open('rb') as engine_log:
            engine_log.seek(logoffset)
            if b'GameEngineLua:Exception' in engine_log.read():
                raise RuntimeError('Engine Lua exception during timed sample; discard run')
        # First sample can include command response latency; retain every measured frame.
        tail=samples[-max(1,int(len(samples)*.01)):]
        stats.append({'run':i,'variant':v,'frames':len(samples),'duration_s':sum(samples)/1000,
                      'fps':1000*len(samples)/sum(samples),'one_percent_low_fps':1000/(sum(tail)/len(tail)),
                      'p99_frame_ms':samples[min(len(samples)-1,int(.99*len(samples)))],
                      'worst_frame_ms':max(samples),'status':data['status']})
        (out/'summary.json').write_text(json.dumps(stats,indent=2)+'\n')
finally:
    lua("require('treeForestBench').stop();return true")
print(json.dumps(stats,indent=2),flush=True)
