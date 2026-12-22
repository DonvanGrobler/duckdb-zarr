"""One-command P3 generation, DuckDB analysis, independent validation and diagnostics."""
import argparse
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import re
import json
import math
import os
from pathlib import Path
import resource
import threading
import time
import duckdb
from fixtures import DATES, MISSING, X, Y, csvout, dump, generate, reference

HERE=Path(__file__).resolve().parent
SCOPES={
    'region': (600005,600145,5249855,5249995,DATES[8],DATES[23]),
    'broad': (600005,600315,5249685,5249995,DATES[0],DATES[-1]),
}
QUERIES={'daily':'SELECT * FROM parcel_daily ORDER BY parcel_id,date',
         'episodes':'SELECT * FROM stress_episodes ORDER BY parcel_id,start_date',
         'ranked':'SELECT * FROM ranked_parcels ORDER BY longest_observations DESC,total_stress_observations DESC,parcel_id'}
NEGATIVE = """WITH eligible_only AS (
 SELECT *, count(*) FILTER (WHERE ndvi_mean >= 0.35)
 OVER (PARTITION BY parcel_id ORDER BY date ROWS UNBOUNDED PRECEDING) AS gap
 FROM parcel_daily WHERE eligible
)
SELECT parcel_id,min(date) AS start_date,max(date) AS end_date,count(*) AS observations,sum(precip_mm) AS precip_mm
FROM eligible_only WHERE ndvi_mean < 0.35 GROUP BY parcel_id,gap HAVING count(*)>=3 ORDER BY parcel_id,start_date"""
SCHEMAS={'daily':['VARCHAR','DATE','BIGINT','BIGINT','DOUBLE','DOUBLE','BOOLEAN'],
         'episodes':['VARCHAR','DATE','DATE','BIGINT','DOUBLE'],
         'ranked':['VARCHAR','VARCHAR','VARCHAR','BIGINT','BIGINT','BIGINT','DOUBLE']}

def lit(p): return "'"+str(p).replace("'","''")+"'"

def selection(fn,path,scope,pruning=None):
    x0,x1,y0,y1,d0,d1=SCOPES[scope]
    mode = '' if pruning is None else ', pruning := ' + lit(pruning)
    return (f'SELECT time::DATE AS time,y,x,ndvi FROM {fn}({lit(path)}{mode}) '
            f"WHERE x BETWEEN {x0} AND {x1} AND y BETWEEN {y0} AND {y1} "
            f"AND time BETWEEN TIMESTAMP '{d0} 00:00:00' AND TIMESTAMP '{d1} 00:00:00'")

def conn(a, arm):
    c=duckdb.connect(config={'allow_unsigned_extensions':'true','threads':'1'})
    assert c.execute('SELECT version()').fetchone()[0]=='v2.0.1'
    c.execute('LOAD '+(lit(a.spatial.resolve()) if a.spatial else 'spatial'))
    for ext in ([a.artifacts/'zarr.duckdb_extension'] if arm=='v1' else [a.artifacts/'zarrv2.duckdb_extension']):
        c.execute('LOAD '+lit(ext.resolve()))
    return c

def inputs(c,root,sql,scope):
    d0,d1=SCOPES[scope][-2:]
    c.execute('CREATE TEMP VIEW selected_observations AS '+sql)
    c.execute('CREATE TEMP VIEW parcel_polygons AS SELECT * FROM read_parquet('+lit(root/'parcels.parquet')+')')
    c.execute('CREATE TEMP TABLE parcel_attributes AS SELECT * FROM read_csv('+lit(root/'attributes.csv')+', header=true)')
    c.execute('CREATE TEMP VIEW precipitation AS SELECT * FROM read_parquet('+lit(root/'precipitation.parquet')+')')
    dates=', '.join(f"(DATE '{d}')" for d in DATES if d0<=d<=d1)
    c.execute('CREATE TEMP TABLE season_dates AS SELECT col0 AS date FROM (VALUES '+dates+')')
    c.execute((HERE/'workflow.sql').read_text())

def rows(c,sql):
    c.execute(sql)
    schema=[str(x[1]) for x in c.description]
    keys=[x[0] for x in c.description]
    return [dict(zip(keys,row)) for row in c.fetchall()],schema

def check(actual,expected):
    assert len(actual)==len(expected),(len(actual),len(expected))
    for got,want in zip(actual,expected):
        assert got.keys()==want.keys(),(got,want)
        for k,v in want.items():
            g=got[k]
            if isinstance(v,float): assert math.isclose(g,v,rel_tol=1e-12,abs_tol=1e-12),(k,g,v)
            else: assert g==v,(k,g,v)

class Trace(SimpleHTTPRequestHandler):
    def log_message(self,*_): pass
    def send_response(self,status,message=None):
        self.record={'method':self.command,'path':self.path,'status':status,
            'range':self.headers.get('Range'),'body_bytes':0}
        self.server.requests.append(self.record)
        return super().send_response(status,message)
    def send_head(self):
        path=Path(self.translate_path(self.path))
        if not path.is_file():
            self.send_error(404); return None
        total=path.stat().st_size
        lo,hi=0,total-1
        spec=self.headers.get('Range')
        if spec:
            match=re.fullmatch(r'bytes=(\d*)-(\d*)',spec)
            if not match or not any(match.groups()):
                self.send_error(416); return None
            left,right=match.groups()
            if left:
                lo=int(left)
                hi=min(hi,int(right)) if right else hi
            else:
                lo=max(0,total-int(right))
            if lo>hi:
                self.send_error(416); return None
        self.send_response(206 if spec else 200)
        self.send_header('Content-Length',str(hi-lo+1))
        self.send_header('Accept-Ranges','bytes')
        if spec: self.send_header('Content-Range',f'bytes {lo}-{hi}/{total}')
        self.end_headers()
        if self.command=='HEAD': return io.BytesIO()
        with path.open('rb') as f:
            f.seek(lo)
            return io.BytesIO(f.read(hi-lo+1))
    def copyfile(self, source, output):
        n=0
        while data:=source.read(1<<16):
            output.write(data); n+=len(data)
        self.record['body_bytes']=n

def operators(tree):
    for node in tree:
        yield node
        yield from operators(node.get('children',[]))

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts',type=Path,required=True)
    parser.add_argument('--spatial',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--local-only',action='store_true',help='Skip controlled loopback HTTP')
    a=parser.parse_args()
    a.out=a.out.resolve(); a.out.mkdir(parents=True,exist_ok=True)
    root=a.out/'fixtures'
    cube,owners,attrs,precip=generate(root)
    truth=reference(cube,owners,attrs,precip)
    for k,data in truth.items(): csvout(a.out/f'expected_{k}.csv',data)
    csvout(a.out/'parcels.csv',attrs)
    expected_members=[dict(parcel_id=ids[0],x=int(X[i]),y=int(Y[j])) for (j,i),ids in owners.items() if ids]
    expected_members.sort(key=lambda r:(r['parcel_id'],r['x'],r['y']))
    records=[]; assertions=[]; traces=[]
    srv=ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Trace,directory=str(root)))
    srv.requests=[]
    thread=threading.Thread(target=srv.serve_forever,daemon=True); thread.start()
    try:
        for layout in ('spatial','temporal'):
            for arm in ('v1','off','on'):
                for scope in ('broad','region'):
                    for transport in (('local',) if a.local_only else ('local','loopback')):
                        c=conn(a,arm)
                        path=str(root/layout) if transport=='local' else f'http://127.0.0.1:{srv.server_port}/{layout}'
                        fn='read_zarr' if arm=='v1' else 'read_zarr_experimental'
                        sql=selection(fn,path,scope, {'off':'off','on':'cell'}.get(arm))
                        inputs(c,root,sql,scope)
                        start=len(srv.requests); ticks=time.perf_counter(); cpu=time.process_time()
                        rank,schema=rows(c,QUERIES['ranked'])
                        wall=(time.perf_counter()-ticks)*1000; cpu=(time.process_time()-cpu)*1000
                        req=srv.requests[start:].copy()
                        ident=f'{layout}_{arm}_{scope}_{transport}'
                        plans=c.execute('EXPLAIN ANALYZE '+QUERIES['ranked']).fetchone()[1]
                        (a.out/f'{ident}.plan.txt').write_text(plans.replace(str(root),'$FIXTURES').replace(str(srv.server_port),'$PORT'))
                        source=sql.replace(str(root),'$FIXTURES').replace(str(srv.server_port),'$PORT')
                        (a.out/f'{ident}.sql').write_text(source+';\n'+QUERIES['ranked']+';\n')
                        tree=json.loads(c.execute('EXPLAIN (ANALYZE, FORMAT JSON) '+QUERIES['ranked']).fetchone()[1])
                        ops=list(operators(tree['operator']))
                        scan=[o for o in ops if fn.upper() in str(o.get('extra_info',{})).upper()
                              and 'SCAN' in o.get('type','')]
                        filters=[o['extra_info'] for o in ops if o['type']=='FILTER']
                        if arm=='on' and scope=='region': assert filters,plans
                        dump(a.out/f'{ident}.operators.json',{'scan':scan,'filters':filters,
                             'relational_operators':[o['name'] for o in ops if o not in scan]})
                        value=[r for r in req if '/ndvi/' in r['path'] and r['path'].rsplit('/',1)[1][0].isdigit()]
                        record=dict(case=ident,wall_ms=wall,cpu_ms=cpu,peak_process_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                                    http_value_gets=sum(r['method']=='GET' for r in value) if transport=='loopback' else None,
                                    http_value_body_bytes=sum(r['body_bytes'] for r in value) if transport=='loopback' else None,
                                    http_total_requests=len(req) if transport=='loopback' else None,final_rows=len(rank),
                                    scan_rows=sum(o['intermediate_rows'] for o in scan) if scan else None)
                        records.append(record)
                        traces.extend(dict(case=ident,**r) for r in req)
                        assert schema==SCHEMAS['ranked'],schema
                        xlo,xhi,ylo,yhi,first,last=SCOPES[scope]
                        pixels,pixel_schema=rows(c,'SELECT * FROM selected_observations ORDER BY time,y DESC,x')
                        assert pixel_schema==['DATE','INTEGER','INTEGER','FLOAT'], pixel_schema
                        expected_pixels=[dict(time=date, y=int(y), x=int(x),
                                        ndvi=None if cube[t,j,i]==MISSING else float(cube[t,j,i]))
                           for t,date in enumerate(DATES) if first<=date<=last
                           for j,y in enumerate(Y) if ylo<=y<=yhi
                           for i,x in enumerate(X) if xlo<=x<=xhi]
                        assert pixels==expected_pixels,(ident,len(pixels),len(expected_pixels))

                        if scope=='broad':
                            check(rank,truth['ranked'])
                            wrong,_=rows(c,NEGATIVE)
                            check(wrong,truth['negative_gap_merging'])
                            if ident=='spatial_v1_broad_local': csvout(a.out/'negative_gap_merging.csv',wrong)
                            for k in ('daily','episodes'):
                                data,typ=rows(c,QUERIES[k]); assert typ==SCHEMAS[k],(k,typ); check(data,truth[k])
                                if ident=='spatial_v1_broad_local': csvout(a.out/f'{k}.csv',data)
                            members,_=rows(c,'SELECT DISTINCT parcel_id,x,y FROM parcel_pixels ORDER BY parcel_id,x,y')
                            check(members,expected_members)
                            if ident=='spatial_v1_broad_local':
                                csvout(a.out/'ranked.csv',rank)
                                snapshot,_=rows(c,f"SELECT time AS date,x,y,ndvi FROM selected_observations WHERE time=DATE '{DATES[13]}' ORDER BY y,x")
                                owner_by_xy={(int(X[i]),int(Y[j])): ids[0] for (j,i),ids in owners.items() if ids}
                                csvout(a.out/'pixels.csv',[dict(**r,parcel_id=owner_by_xy.get((r['x'],r['y']))) for r in snapshot])
                        else:
                            # Independent regional truth masks pixels before membership and limits the date spine.
                            x0,x1,y0,y1,d0,d1=SCOPES['region']
                            cut={k:v for k,v in owners.items() if x0<=X[k[1]]<=x1 and y0<=Y[k[0]]<=y1}
                            eligible={id for ids in cut.values() for id in ids}
                            # Region equals complete included parcels under strict containment.
                            assert all(k in cut for k,ids in owners.items() if ids and ids[0] in eligible)
                            regional={k:[r for r in truth[k] if r['parcel_id'] in eligible and
                                       (k!='daily' or d0<=r['date']<=d1)] for k in ('ranked','daily','episodes')}
                            check(rank,regional['ranked'])
                            for k in ('daily','episodes'):
                                data,typ=rows(c,QUERIES[k]); assert typ==SCHEMAS[k],(k,typ); check(data,regional[k])
                        assertions.append(dict(case=ident,ranked_rows=len(rank),exact_pixel_rows=len(pixels),exact_schema=True,independent_truth='pass'))
                        c.close()
    finally: srv.shutdown(); srv.server_close()
    csvout(a.out/'diagnostics.csv',records)
    csvout(a.out/'http.csv',traces,['case','method','path','status','range','body_bytes'])
    dump(a.out/'validation.json',assertions)
    # Separate reducer: an axis-aligned window, never parcel polygons or arbitrary WHERE restrictions.
    c=conn(a,'v1')
    c.execute('LOAD '+lit((a.artifacts/'zarrreduce.duckdb_extension').resolve()))
    reducer=f"""SELECT b5b_sum(partial_exact)/sum(valid_count), sum(valid_count)
    FROM read_zarr_reduce_b5b({lit(root/'temporal')}, array_path := 'ndvi', bounds := [['x','600005','600145'],['y','5249855','5249995']])"""
    expected=[float(v) for v in cube[:,:15,:15].flat if v!=MISSING]
    got=c.execute(reducer).fetchone()
    assert got[1]==len(expected) and math.isclose(got[0],math.fsum(expected)/len(expected),abs_tol=1e-12)
    dump(a.out/'reducer.json',{'mean':got[0],'valid_count':got[1],'selection':'rectangular region, all dates'})
    (a.out/'reducer.sql').write_text(reducer.replace(str(root),'$FIXTURES')+';\n')
    print(f'{len(assertions)} mixed-workflow validations; reducer matches independent reference')

if __name__=='__main__': main()
