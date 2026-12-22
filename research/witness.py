from datetime import datetime
import numpy as np
import zarr

def make(root):
 root.mkdir(parents=True,exist_ok=True)
 def create(name,axis,data,attrs=None):
    g=zarr.open_group(root/f'{name}.zarr',mode='w-',zarr_format=3)
    if axis is not None:
     x=g.create_array('x',data=np.asarray(axis),chunks=(len(axis),),dimension_names=('x',),compressors=None)
     if attrs:x.attrs.update(attrs)
    g.create_array('value',data=np.asarray(data,dtype='uint16'),chunks=(2,),dimension_names=('x',),compressors=None,fill_value=65535,attributes={'_FillValue':65535})
    zarr.consolidate_metadata(g.store)
 create('irregular',np.array([11,7,9,7,15,0,-1,12],dtype='int32'),[30,40,50,0,65535,90,65535,110])
 create('wideint',np.array([2**53,2**53+1,2**53+2,2**53+3],dtype='int64'),[3,4,0,65535])
 create('temporal',np.arange(8,dtype='int64'),[0,2,65535,4,5,6,7,8],{'units':'hours since 2020-01-01 00:00:00','calendar':'proleptic_gregorian'})
 create('implicit',None,[0,11,65535,13])
 create('float',np.array([np.nan,1.25,2.0,1.25000000000001,-0.0,0.0,3.0,4.0]),[0,1,2,3,4,5,6,7])
 create('masked_axis',np.array([1,-9999,3,4],dtype='int32'),[0,1,2,3],{'_FillValue':-9999})

cases={
 'strict':('irregular','x > 7 AND x <= 11',[(9,50),(11,30)]),
 'duplicate':('irregular','x = 7',[(7,0),(7,40)]),
 'flipped':('irregular','7 < x AND 11 >= x',[(9,50),(11,30)]),
 'between':('irregular','x BETWEEN 7 AND 9',[(7,0),(7,40),(9,50)]),
 'disjoint':('irregular','x=100',[]),
 'contradictory':('irregular','x > 12 AND x < 7',[]),
 'full_extent':('irregular','x BETWEEN -1 AND 15',None),
 'or_fallback':('irregular','x = 7 OR value = 110',[(7,0),(7,40),(12,110)]),
 'expr_fallback':('irregular','abs(x) > 10',[(11,30),(12,110),(15,None)]),
 'cast_fallback':('irregular','x::DOUBLE > 8.5',[(9,50),(11,30),(12,110),(15,None)]),
 'null_value_fallback':('irregular','value IS NULL',[(-1,None),(15,None)]),
 'wideint_exact':('wideint','x = 9007199254740993',[(9007199254740993,4)]),
 'cf_time':('temporal',"x >= TIMESTAMP '2020-01-01 02:00:00' AND x < TIMESTAMP '2020-01-01 05:00:00'",[(datetime(2020,1,1,2),None),(datetime(2020,1,1,3),4),(datetime(2020,1,1,4),5)]),
 'time_cast_fallback':('temporal',"x::DATE = DATE '2020-01-01'",None),
 'implicit_fallback':('implicit','x=2',[(2,None)]),
 'float_witness':('float','x=1.25',[(1.25,1)]),
 'masked_axis':('masked_axis','x >= 1',[(1,0),(3,2),(4,3)])
}
