#!/usr/bin/env python3
"""Generate small matched V2 Zarr layouts; no third-party data or Python zarr dependency."""
import argparse,array,itertools,json,sys
from pathlib import Path

def gen(p,shape=(64,256,256),chunks=(16,32,32)):
    assert sys.byteorder=='little' and array.array('f').itemsize==array.array('i').itemsize==4
    p.mkdir(parents=True,exist_ok=False); md={}
    def put(k,x):
        md[k]=x; (p/k).write_text(json.dumps(x))
    put('.zgroup',{'zarr_format':2}); put('.zattrs',{})
    for d,n in zip('tyx',shape):
        (p/d).mkdir();put(d+'/.zattrs',{'_ARRAY_DIMENSIONS':[d]})
        put(d+'/.zarray',dict(zarr_format=2,shape=[n],chunks=[n],dtype='<i4',compressor=None,fill_value=None,order='C',filters=None))
        (p/d/'0').write_bytes(array.array('i',range(n)).tobytes())
    (p/'value').mkdir();put('value/.zattrs',{'_ARRAY_DIMENSIONS':list('tyx')})
    put('value/.zarray',dict(zarr_format=2,shape=list(shape),chunks=list(chunks),dtype='<f4',compressor=None,fill_value=None,order='C',filters=None))
    for i,j,k in itertools.product(*(range(n//c) for n,c in zip(shape,chunks))):
        v=array.array('f',(t*.25+y*.5+x*.125 for t in range(i*chunks[0],(i+1)*chunks[0]) for y in range(j*chunks[1],(j+1)*chunks[1]) for x in range(k*chunks[2],(k+1)*chunks[2])))
        (p/'value'/f'{i}.{j}.{k}').write_bytes(v.tobytes())
    (p/'.zmetadata').write_text(json.dumps(dict(zarr_consolidated_format=1,metadata=md)))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('destination',type=Path);a=p.parse_args();a.destination.mkdir(parents=True,exist_ok=True)
    gen(a.destination/'temporal.zarr');gen(a.destination/'spatial.zarr',chunks=(1,128,128))
