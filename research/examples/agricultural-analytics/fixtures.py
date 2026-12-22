"""Generate deterministic, uncompressed Zarr v2 and independent truth."""
import csv
import datetime as dt
import itertools
import json
import math
from pathlib import Path
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pyproj import CRS
from shapely.geometry import Polygon, Point, box

T,X0,Y0 = 40,600000,5250000
X = X0 + 5 + 10*np.arange(32)
Y = Y0 - 5 - 10*np.arange(32)
DATES = [dt.date(2026,3,2)+dt.timedelta(days=7*i) for i in range(T)]
MISSING = -9999.
CRS32 = CRS.from_epsg(32632).to_json_dict()

def dump(path, obj):
    path.write_text(json.dumps(obj,sort_keys=True)+'\n')

def csvout(path, data, columns=None):
    if columns is None: columns = list(data[0])
    with path.open('w',newline='') as f:
        w=csv.writer(f); w.writerow(columns)
        for row in data: w.writerow([row[k] for k in columns] if isinstance(row,dict) else row)

def zarr(root, a, chunk):
    root.mkdir(exist_ok=True)
    metadata={'.zgroup':{'zarr_format':2},'.zattrs':{'title':'Synthetic projected NDVI','Conventions':'CF-1.10'}}
    def arr(name, values, ch, dims, fill, attrs):
        p=root/name; p.mkdir(exist_ok=True)
        meta={'zarr_format':2,'shape':list(values.shape),'chunks':list(ch),'dtype':values.dtype.str,
              'compressor':None,'filters':None,'fill_value':fill,'order':'C','dimension_separator':'.'}
        attrs={'_ARRAY_DIMENSIONS':dims,**attrs}
        metadata.update({name+'/.zarray':meta,name+'/.zattrs':attrs})
        for key in itertools.product(*(range(math.ceil(n/c)) for n,c in zip(values.shape,ch))):
            sl=tuple(slice(k*c,(k+1)*c) for k,c in zip(key,ch))
            v=values[sl]; padded=np.zeros(ch,dtype=values.dtype)
            padded[tuple(slice(n) for n in v.shape)]=v
            padded.tofile(p/'.'.join(map(str,key)))
    arr('time',np.array([(d-dt.date(1970,1,1)).days for d in DATES],dtype='<i4'),(40,),['time'],None,
        {'units':'days since 1970-01-01','calendar':'proleptic_gregorian','standard_name':'time'})
    arr('x',X.astype('<i4'),(32,),['x'],None,{'units':'m','standard_name':'projection_x_coordinate'})
    arr('y',Y.astype('<i4'),(32,),['y'],None,{'units':'m','standard_name':'projection_y_coordinate'})
    arr('ndvi',a,chunk,['time','y','x'],MISSING,{'units':'1','long_name':'Synthetic normalized difference vegetation index',
        '_FillValue':MISSING,'proj:code':'EPSG:32632','proj:projjson':CRS32,
        'spatial:shape':[32,32],'spatial:registration':'pixel','spatial:bbox':[X0,Y0-320,X0+320,Y0],'spatial:transform':[10,0,X0,0,-10,Y0],'spatial:dimensions':['y','x']})
    for key,v in metadata.items(): dump(root/key,v)
    dump(root/'.zmetadata',{'zarr_consolidated_format':1,'metadata':metadata})

def generate(root):
    root.mkdir(parents=True,exist_ok=True)
    coords=[0,75,155,235,320]; parcels=[]
    for j,i in itertools.product(range(4),repeat=2):
        x1,x2=X0+coords[i],X0+coords[i+1]; y1,y2=Y0-coords[j+1],Y0-coords[j]
        p=box(x1,y1,x2,y2) if (j+i)%2==0 else Polygon([(x1,y1),(x2,y1),(x2,y2-12),(x2-19,y2),(x1,y2)])
        assert p.is_valid
        parcels.append(dict(parcel_id=f'P{4*j+i+1:02}',crop=['Barley','Maize','Wheat','Rapeseed'][i],
            soil=['Loam','Sand','Clay','Silt'][j],wkt=p.wkt,geometry=p.wkb,geom=p))
    geo={'version':'1.1.0','primary_column':'geometry','columns':{'geometry':{'encoding':'WKB','geometry_types':['Polygon'],'crs':CRS32}}}
    tbl=pa.Table.from_pylist([{k:p[k] for k in ('parcel_id','geometry')} for p in parcels])
    pq.write_table(tbl.replace_schema_metadata({b'geo':json.dumps(geo).encode()}),root/'parcels.parquet')
    attrs=[{k:p[k] for k in ('parcel_id','crop','soil','wkt')} for p in parcels]
    csvout(root/'parcels.csv',attrs)
    csvout(root/'attributes.csv',attrs,['parcel_id','crop','soil'])
    owners={}; boundary=0
    for j,i in itertools.product(range(32),repeat=2):
        point=Point(int(X[i]),int(Y[j]))
        owners[j,i]=[p['parcel_id'] for p in parcels if p['geom'].contains(point)]
        boundary+=any(p['geom'].boundary.covers(point) for p in parcels)
        assert len(owners[j,i])<=1
    assert boundary>0
    a=np.full((T,32,32),MISSING,dtype='<f4')
    precip=[]
    for n,p in enumerate(parcels,1):
        for t,date in enumerate(DATES):
            precip.append(dict(parcel_id=p['parcel_id'],date=date,precip_mm=float(2 + n%4 if 9<=t<=21 else 15+(3*t+n)%12)))
    for (j,i),ids in owners.items():
        n=int(ids[0][1:]) if ids else 0
        for t in range(T):
            stress=(n in (1,5,9,13) and 10<=t<=17) or (n in (2,6,10,14) and 14<=t<=18) or (n in (3,7,11,15) and 12<=t<=16)
            if (n in (1,3,7,11,15) and t==14) or (t*37+j*11+i*7)%41==0 or (n==2 and t==17 and (i+j)%2==0): continue
            a[t,j,i]=(0.23 if stress else 0.57)+0.001*((t+3*j+i)%15)
    pq.write_table(pa.Table.from_pylist(precip),root/'precipitation.parquet')
    for layout,ch in [('spatial',(1,8,8)),('temporal',(8,8,8))]: zarr(root/layout,a,ch)
    return a,owners,attrs,precip

def reference(a, owners, attrs, precip):
    rain={(r['parcel_id'],r['date']):r['precip_mm'] for r in precip}
    daily=[]; episodes=[]; ranked=[]; wrong=[]
    for p in attrs:
        id=p['parcel_id']; idx=[(j,i) for (j,i),ids in owners.items() if id in ids]
        streak=[]; gap_streak=[]
        def flush(seq, dest):
            if len(seq)>=3:
                dest.append(dict(parcel_id=id,start_date=seq[0]['date'],end_date=seq[-1]['date'],
                                 observations=len(seq),precip_mm=sum(r['precip_mm'] for r in seq)))
            seq.clear()
        for t,date in enumerate(DATES):
            values=[float(a[t,j,i]) for j,i in idx if a[t,j,i]!=MISSING]
            row=dict(parcel_id=id,date=date,valid_count=len(values),pixel_count=len(idx),
                     ndvi_mean=math.fsum(values)/len(values) if values else None,
                     precip_mm=rain[id,date],eligible=4*len(values)>=3*len(idx))
            daily.append(row)
            if row['eligible'] and row['ndvi_mean']<.35:
                streak.append(row); gap_streak.append(row)
            else:
                flush(streak,episodes)
                if row['eligible']: flush(gap_streak,wrong)
        flush(streak,episodes); flush(gap_streak,wrong)
        ep=[r for r in episodes if r['parcel_id']==id]
        ranked.append(dict(parcel_id=id,crop=p['crop'],soil=p['soil'],episodes=len(ep),
            longest_observations=max([r['observations'] for r in ep],default=0),
            total_stress_observations=sum(r['observations'] for r in ep),
            stress_precip_mm=sum((r['precip_mm'] for r in ep),0.)))
    assert not any(r['parcel_id']=='P03' for r in episodes) and any(r['parcel_id']=='P03' for r in wrong)
    ranked.sort(key=lambda r:(-r['longest_observations'],-r['total_stress_observations'],r['parcel_id']))
    return {'daily':daily,'episodes':episodes,'ranked':ranked,'negative_gap_merging':wrong}
