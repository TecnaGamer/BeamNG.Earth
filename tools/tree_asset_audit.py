"""Installed tree art sizes and engine collision naming, independent of ZIP compression."""
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET

NS={'c':'http://www.collada.org/2005/11/COLLADASchema'}


def audit(folder):
    folder=Path(folder)
    files=[];collisions=[]
    for p in sorted(folder.glob('*')):
        if p.suffix not in ('.dae','.dds'): continue
        data=p.read_bytes()
        if p.suffix=='.dds' and data[:4]!=b'DDS ': raise ValueError('Not DDS: '+p.name)
        files.append({'file':p.name,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()})
        if p.suffix=='.dae':
            nodes=ET.fromstring(data).findall('.//c:node',NS)
            names=[n.attrib.get('name','') for n in nodes]
            meshes=[n for n in names if n.startswith('Colmesh_')]
            assert len(meshes)==1 and meshes[0].endswith('-1') and 'collision-1' in names,p.name
            collisions.append({'file':p.name,'mesh':meshes[0],'detail':'collision-1'})
    total=lambda pred:sum(f['bytes'] for f in files if pred(f['file']))
    return {'dae_bytes':total(lambda n:n.endswith('.dae')),
            'bark_dds_bytes':total(lambda n:'bark' in n and n.endswith('.dds')),
            'all_dds_bytes':total(lambda n:n.endswith('.dds')),
            'installed_art_bytes':sum(f['bytes'] for f in files),
            'files':files,'collision_nodes':collisions}


if __name__=='__main__':
    import sys
    print(json.dumps(audit(sys.argv[1]),indent=2))
