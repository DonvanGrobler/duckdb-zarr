#!/usr/bin/env python3
"""Frozen B1b witness, all arms run with stock engine and no private bridge."""
import argparse,os,json,datetime,itertools,duckdb
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('fixtures',type=Path);p.add_argument('baseline');p.add_argument('v1');p.add_argument('v2');a=p.parse_args()
assert duckdb.__version__=='2.0.1';os.environ.pop('ZARR_B2_BRIDGE',None);os.environ.pop('LD_PRELOAD',None)
def scan(name,extra=''):return f"READ_FN('{a.fixtures/name}{extra}')"
def order(name,select,clause=''):return f'SELECT {select} FROM {scan(name)} {clause}'
jobs={
 'aligned':order('aligned.zarr','col,value,time,row','ORDER BY value'),
 'unsigned':order('aligned.zarr','row','ORDER BY row'),
 'packed_coord':order('ordered_axes.zarr','b,value,k,z','ORDER BY value'),
 'filter_unprojected':order('aligned.zarr','value,row',"WHERE col='b' ORDER BY value"),
 'count':order('aligned.zarr','COUNT(*)'),
 'ragged':order('ragged_misaligned.zarr','other,value,col,row,time','ORDER BY value'),
 'ordinal_filtered':order('ordinal.zarr','col,row,value','WHERE col>=2 ORDER BY value'),
 'ordinal':order('ordinal.zarr','col,row,value','ORDER BY value'),
 'zero_length':order('empty.zarr','*'),
 'empty_result':order('aligned.zarr','value,row','WHERE row=0'),
 'sparse':order('anndata.zarr','*','ORDER BY 1,2'),
}
# Oracle for several historical cases plus exact stock baseline for complete typed outputs.
witness={'strict':('irregular','x > 7 AND x <= 11',[(9,50),(11,30)]),'duplicate':('irregular','x = 7',[(7,0),(7,40)]),'flipped':('irregular','7 < x AND 11 >= x',[(9,50),(11,30)]),'between':('irregular','x BETWEEN 7 AND 9',[(7,0),(7,40),(9,50)]),'disjoint':('irregular','x=100',[]),'contradictory':('irregular','x > 12 AND x < 7',[]),'full_extent':('irregular','x BETWEEN -1 AND 15',None),'or':('irregular','x = 7 OR value = 110',[(7,0),(7,40),(12,110)]),'expr':('irregular','abs(x) > 10',[(11,30),(12,110),(15,None)]),'cast':('irregular','x::DOUBLE > 8.5',[(9,50),(11,30),(12,110),(15,None)]),'null':('irregular','value IS NULL',[(-1,None),(15,None)]),'wideint':('wideint','x = 9007199254740993',[(9007199254740993,4)]),'cf_time':('temporal',"x >= TIMESTAMP '2020-01-01 02:00:00' AND x < TIMESTAMP '2020-01-01 05:00:00'",[(datetime.datetime(2020,1,1,2),None),(datetime.datetime(2020,1,1,3),4),(datetime.datetime(2020,1,1,4),5)]),'time_cast':('temporal',"x::DATE = DATE '2020-01-01'",None),'implicit':('implicit','x=2',[(2,None)]),'float':('float','x=1.25',[(1.25,1)]),'masked_axis':('masked_axis','x >= 1',[(1,0),(3,2),(4,3)])}
for k,(f,pred,ref) in witness.items():jobs[k]=order(f'prior/{f}.zarr','x,value',f'WHERE {pred} ORDER BY 1,2')
def oracle(k,r):
 if k in witness and witness[k][2] is not None:assert r==witness[k][2],(k,r)
 if k=='packed_coord':assert r==[(9.5-.5*ib,16*iz+4*ik+ib,(-1.,None,-2.,-1.875)[ik],4+iz) for iz,ik,ib in itertools.product(range(4),repeat=3)]
 if k=='aligned':assert r==[(['b','a','c'][ix%3],24*it+6*iy+ix,datetime.datetime(2020,1,1,it),2**53+iy) for it,iy,ix in itertools.product(range(4),range(4),range(6))]
 if k=='count': assert r==[(96,)]
for threads in (1,2):
 for k,q in jobs.items():
  ref=None
  for arm,ext,fn,mode in [('base',a.baseline,'read_zarr',''),('v1',a.v1,'read_zarr',''),('v2off',a.v2,'read_zarr_experimental',''),('v2cell',a.v2,'read_zarr_experimental','cell')]:
   sql=q.replace('READ_FN',fn)
   if mode: sql=sql.replace("')", f"', pruning := '{mode}')", 1)
   with duckdb.connect(config={'allow_unsigned_extensions':True,'threads':threads}) as c:
    c.load_extension(str(Path(ext).resolve())); r=c.execute(sql);schema=[str(x[1]) for x in r.description];got=r.fetchall()
    if ref is None:ref=(schema,got);oracle(k,got)
    exact=ref==(schema,got)
    print(json.dumps(dict(case=k,threads=threads,arm=arm,exact=exact,sql=sql,schema=schema,rows=got),default=str),flush=True)
    assert exact,(k,arm,ref,(schema,got))
