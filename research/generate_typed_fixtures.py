import os,sys,ctypes,hashlib,json,math,shutil
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import duckdb,_duckdb,numpy as np,zarr
from datetime import datetime
fixtures=Path(sys.argv[1]).resolve(); fixtures.mkdir()
import witness
witness.make(fixtures/'prior')
def zgroup(path):
 return zarr.open_group(path, mode='w-',zarr_format=3)
def arr(g,n,data,ch,dims,attrs=None):
 return g.create_array(n,data=np.asarray(data),chunks=ch,dimension_names=dims,compressors=None,attributes=attrs or {})
def make_multi(name,shape,ch,otherch=None):
 p=fixtures/(name+'.zarr');g=zgroup(p); d=('time','row','col'); nt,ny,nx=shape
 t=np.arange(nt,dtype=np.int64);y=np.arange(ny,dtype=np.uint64)[::-1]+2**53
 vals=np.arange(math.prod(shape),dtype=np.int16).reshape(shape)
 arr(g,'time',t,(max(1,nt),),('time',),{'units':'hours since 2020-01-01','calendar':'proleptic_gregorian'})
 arr(g,'row',y[::-1] if name=='aligned' else y,(max(1,ny),),('row',))
 if name!='ordinal':
  arr(g,'col',np.array([['b','a','c'][i%3] for i in range(nx)],dtype=zarr.core.dtype.VariableLengthUTF8().to_native_dtype()),(max(1,nx),),('col',))
 arr(g,'value',vals,ch,d)
 if otherch:arr(g,'other',(vals*.25).astype(np.float32),otherch,d)
 zarr.consolidate_metadata(g.store)
 return p
aligned=make_multi('aligned',(4,4,6),(2,2,3))
odd=make_multi('ragged_misaligned',(3,3,5),(2,2,3),(1,3,5))
ordinal=make_multi('ordinal',(4,4,6),(2,2,3))
empty=make_multi('empty',(0,4,6),(2,2,3))
axis_fixture=fixtures/'ordered_axes.zarr'; g=zgroup(axis_fixture)
arr(g,'z',np.array([4,5,6,7],dtype=np.int16),(4,),('z',))
arr(g,'k',np.array([8,-999,0,1],dtype=np.int16),(4,),('k',),{'_FillValue':-999,'scale_factor':.125,'add_offset':-2.})
arr(g,'b',np.array([9.5,9.,8.5,8.],dtype=np.float32),(4,),('b',))
arr(g,'value',np.arange(64,dtype=np.int16).reshape(4,4,4),(2,2,2),('z','k','b'))
zarr.consolidate_metadata(g.store)
sp=fixtures/'anndata.zarr';g=zgroup(sp)
g.attrs.update({'encoding-type':'anndata','encoding-version':'0.1.0'})
for key,labels in [('obs',['a','b','c']),('var',['X','Y'])]:
 h=g.create_group(key);h.attrs.update({'encoding-type':'dataframe','encoding-version':'0.2.0','_index':'_index','column-order':[]})
 arr(h,'_index',np.array(labels,dtype='T'),(len(labels),),('dim',),{'encoding-type':'string-array','encoding-version':'0.2.0'})
h=g.create_group('X');h.attrs.update({'encoding-type':'csr_matrix','encoding-version':'0.1.0','shape':[3,2]})
for name,data in [('data',np.array([0.,2.,3.],dtype=np.float32)),('indices',np.array([0,1,0],dtype=np.int32)),('indptr',np.array([0,1,2,3],dtype=np.int32))]:
 arr(h,name,data,(len(data),),('dim',))
zarr.consolidate_metadata(g.store)
