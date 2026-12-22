#!/usr/bin/env python3
"""Focused matched integration checks, not a new benchmark campaign.
Pass absolute extension paths for V1, V2, optional reducer and previous matched comparators.
"""
import argparse,functools,hashlib,json,math,os,random,resource,subprocess,sys,threading,time
from pathlib import Path
from http.server import ThreadingHTTPServer
import trace_server as ts

def quote(x): return "'"+str(x).replace("'","''")+"'"
def expected(case):
    if case.endswith('point'): return [(t,100,100,t*.25+62.5) for t in range(64)]
    if case=='small': return [(t,2*t/8+(.5+.125)*107.5,256) for t in range(64)]
    if case=='medium': return [(t,t*.25+(.5+.125)*111.5,4096) for t in range(64)]
    if case=='global': return [(87.5625,)]
    if case=='combined': return [(4194304,367263744.,87.5625,0.,175.125)]
    if case=='coords': return [(4194304,31.5,127.5,127.5)]
    if case=='unfiltered': return [(4194304,)]
    raise ValueError(case)

def query(case,store,fn,reducer=False,pruning=None):
    option = '' if pruning is None else ', pruning := ' + quote(pruning)
    s=f'{fn}({quote(store)}{option})'
    if case.endswith('point'): return f'SELECT t,y,x,value FROM {s} WHERE x=100 AND y=100 ORDER BY t,y,x'
    if case in ('small','medium'):
        lo,hi=(100,115) if case=='small' else (80,143)
        if reducer:
            b=f"[['y','{lo}','{hi}'],['x','{lo}','{hi}']]"
            return f"SELECT group_key::INTEGER AS t,b5b_sum(partial_exact)/NULLIF(SUM(valid_count),0),SUM(valid_count)::BIGINT FROM {fn}({quote(store)}, bounds := {b}, group_axis := 't') GROUP BY group_key ORDER BY group_key"
        return f'SELECT t,avg(value),count(value) FROM {s} WHERE y BETWEEN {lo} AND {hi} AND x BETWEEN {lo} AND {hi} GROUP BY t ORDER BY t'
    if case=='global': return f'SELECT b5b_sum(partial_exact)/nullif(sum(valid_count),0) FROM {s}' if reducer else f'SELECT avg(value) FROM {s}'
    if case=='combined': return f'SELECT COALESCE(SUM(valid_count),0)::BIGINT,b5b_sum(partial_exact),b5b_sum(partial_exact)/NULLIF(SUM(valid_count),0),MIN(partial_min)::FLOAT,MAX(partial_max)::FLOAT FROM {s}' if reducer else f'SELECT count(value),sum(value),avg(value),min(value),max(value) FROM {s}'
    if case=='coords': return f'SELECT count(*),avg(t),avg(y),avg(x) FROM {s}'
    if case=='unfiltered': return f'SELECT count(*) FROM {s}'
    raise ValueError(case)

def child(spec):
    import duckdb
    if spec.get('cpu') is not None: os.sched_setaffinity(0,{spec['cpu']})
    assert duckdb.__version__=='2.0.1',duckdb.__version__
    legacy = spec['fn'] != 'read_zarr_experimental' and bool(spec['mode'])
    if legacy: os.environ['U4D_DIAGNOSTIC']=spec['mode']  # Frozen U4d comparator only
    else: os.environ.pop('U4D_DIAGNOSTIC',None)
    con=duckdb.connect(config={'allow_unsigned_extensions':True,'threads':1})
    assert con.execute('PRAGMA version').fetchone()[:2]==('v2.0.1','8d78114e90')
    for ext in spec['exts']: con.load_extension(str(Path(ext).resolve()))
    q=query(spec['case'],spec['store'],spec['fn'],spec['reducer'],(spec['mode'] or None) if not legacy else None); want=expected(spec['case'])
    if spec['profile']:
        got=con.execute(q).fetchall();assert got==want,(got[:3],want[:3]);
        plan=con.execute('EXPLAIN ANALYZE '+q).fetchone()[1]
        print(json.dumps(dict(profile=True,plan=plan,sql=q)),flush=True);return
    for phase in ('first','repeat'):
        cpu=time.process_time_ns(); start=time.monotonic_ns();r=con.execute(q); got=r.fetchall(); end=time.monotonic_ns(); cput=time.process_time_ns()-cpu
        schema=[(x[0],str(x[1])) for x in r.description]; assert got==want,(spec['case'],got[:3],want[:3])
        print(json.dumps(dict(phase=phase,start=start,end=end,wall_ms=(end-start)/1e6,cpu_ms=cput/1e6,rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,rows=len(got),schema=schema,result=got,sql=q,exact=True)),flush=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('--fixtures',type=Path,required=True);p.add_argument('--v1',required=True);p.add_argument('--v2',required=True);p.add_argument('--reducer');p.add_argument('--frozen-v1');p.add_argument('--frozen-v2');p.add_argument('--b1a');p.add_argument('--b1b');p.add_argument('--out',type=Path,required=True);p.add_argument('--blocks',type=int,default=3);p.add_argument('--cpu',type=int,default=None);p.add_argument('--profiles',action='store_true');p.add_argument('--local-only',action='store_true');a=p.parse_args()
    a.out.mkdir(parents=True,exist_ok=True); arms={'integrated_v1':([a.v1],'read_zarr','',False),'integrated_v2':([a.v2],'read_zarr_experimental','cell',False)}
    if a.frozen_v1:arms['frozen_original']=([a.frozen_v1],'read_zarr','',False)
    if a.frozen_v2:arms['frozen_u4d']=([a.frozen_v2],'read_zarr','cell',False)
    if a.b1a:arms['stage_b1a']=([a.b1a],'read_zarr','',False)
    if a.b1b:arms['stage_b1b']=([a.b1b],'read_zarr','',False)
    if a.reducer:arms['integrated_b5b']=([a.v1,a.reducer],'read_zarr_reduce_b5b','',True)
    # Bound the smoke to eight queries per transport. Frozen original and V1 are compatibility controls,
    # not a causal isolation of each patch. Exact same stock U4d binary is the V2 comparator.
    cases=['temporal_point','spatial_point','small','medium','global','combined','coords','unfiltered']
    def eligible(arm,v,case):
        if arm.startswith('stage_'): return case in ('global','combined','coords','unfiltered')
        return not v[3] or case in ('small','medium','global','combined')
    server=ThreadingHTTPServer(('127.0.0.1',0),functools.partial(ts.Handler,directory=str(a.fixtures.resolve())))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    env=os.environ.copy(); env.pop('LD_PRELOAD',None);env['OPENBLAS_NUM_THREADS']='1';env['OMP_NUM_THREADS']='1';env['RAYON_NUM_THREADS']='1'
    rng=random.Random(5231); layouts={c:'spatial' if c=='spatial_point' else 'temporal' for c in cases}
    with (a.out/'raw.jsonl').open('w') as raw,(a.out/'profiles.jsonl').open('w') as prof,(a.out/'stderr.log').open('w') as log:
        def run(arm,case,transport,block,profile=False):
            exts,fn,mode,reduce=arms[arm]; store=layouts[case]+'.zarr'
            if transport=='local': store=str((a.fixtures/store).resolve())
            else: store=f'http://127.0.0.1:{server.server_port}/{store}'
            spec=dict(exts=exts,fn=fn,mode=mode,reducer=reduce,case=case,store=store,profile=profile,cpu=a.cpu)
            # Timestamp trace entries rather than mixing phases. Use a single case client at a time.
            ts.seen=TimedList();ts.heads=TimedList()
            r=subprocess.run([sys.executable,__file__,'--child',json.dumps(spec)],capture_output=True,text=True,env=env); log.write(r.stderr);log.flush()
            if r.returncode: raise RuntimeError(f'{arm} {case} {transport}: {r.stderr[-3000:]}')
            for row in map(json.loads,r.stdout.splitlines()):
                row.update(arm=arm,case=case,transport=transport,block=block,layout=layouts[case])
                if not profile:
                    get=[x for t,x in ts.seen if row['start']<=t<=row['end']];head=[x for t,x in ts.heads if row['start']<=t<=row['end']]
                    def val(x):return '/value/' in x[0] and x[0].rsplit('/',1)[1] not in {'.zarray','.zattrs','.zgroup','.zmetadata','zarr.json'}
                    vg=[x for x in get if val(x)];vh=[x for x in head if val(x)]; row.update(get=get,head=head,value_get=vg,value_head=vh,value_bytes=sum(x[2] for x in vg),non_value_gets=len(get)-len(vg),non_value_heads=len(head)-len(vh))
                target=prof if profile else raw;target.write(json.dumps(row)+'\n');target.flush()
        for transport in (['local'] if a.local_only else ['local','http']):
            for block in range(a.blocks):
                for case in cases:
                    choices=[x for x,v in arms.items() if eligible(x,v,case)];rng.shuffle(choices)
                    for arm in choices:run(arm,case,transport,block)
            if a.profiles:
                for case in cases:
                    for arm,v in arms.items():
                        if eligible(arm,v,case):run(arm,case,transport,-1,True)
    server.shutdown()
class TimedList(list):
    def append(self,x):super().append((time.monotonic_ns(),x))
if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='--child':child(json.loads(sys.argv[2]))
    else:main()
