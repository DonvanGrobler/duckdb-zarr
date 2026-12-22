#!/usr/bin/env python3
import argparse,collections,csv,json,re,statistics
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('out',type=Path);a=p.parse_args()
raw=[json.loads(l) for l in (a.out/'raw.jsonl').read_text().splitlines()];profiles=[json.loads(l) for l in (a.out/'profiles.jsonl').read_text().splitlines()]
assert raw and all(r['exact'] for r in raw)
rows={}
for r in profiles:
    m=re.search(r'Function: READ_ZARR(?:_EXPERIMENTAL|_REDUCE_B5B)?[^╰]*?([0-9][0-9,]*) rows?\s+',r['plan'],re.I);k=(r['transport'],r['case'],r['arm']);rows[k]=int(m.group(1).replace(',','')) if m else None
by=collections.defaultdict(list)
for r in raw:by[(r['transport'],r['case'],r['arm'],r['phase'])].append(r)
fields=['transport','case','arm','phase','n','median_ms','min_ms','max_ms','median_cpu_ms','median_rss_kib','median_value_get','median_value_head','median_value_bytes','median_metadata_get','median_metadata_head','median_other_get','median_other_head','scan_rows','result_rows']
def is_meta(x):return x[0].rsplit('/',1)[1] in {'.zarray','.zattrs','.zgroup','.zmetadata','zarr.json'}
with (a.out/'summary.csv').open('w',newline='') as f:
 w=csv.writer(f);w.writerow(fields)
 for k,rr in sorted(by.items()):
    m=lambda val:statistics.median(val);v=[r['wall_ms'] for r in rr];w.writerow([*k,len(rr),m(v),min(v),max(v),m([r['cpu_ms'] for r in rr]),m([r['rss_kib'] for r in rr]),m([len(r['value_get']) for r in rr]) if k[0]=='http' else '',m([len(r['value_head']) for r in rr]) if k[0]=='http' else '',m([r['value_bytes'] for r in rr]) if k[0]=='http' else '',m([sum(map(is_meta,r['get'])) for r in rr]) if k[0]=='http' else '',m([sum(map(is_meta,r['head'])) for r in rr]) if k[0]=='http' else '',m([len(r['get'])-len(r['value_get'])-sum(map(is_meta,r['get'])) for r in rr]) if k[0]=='http' else '',m([len(r['head'])-len(r['value_head'])-sum(map(is_meta,r['head'])) for r in rr]) if k[0]=='http' else '',rows.get(k[:3]),rr[0]['rows']])
# Complete value request fingerprints, including duplicate paths/ranges/status/bytes.
index={(r['transport'],r['case'],r['arm'],r['block'],r['phase']):r for r in raw};matches=[]
for k,r in index.items():
 if k[0]!='http' or k[2]!='integrated_v2':continue
 b=index.get((k[0],k[1],'frozen_u4d',k[3],k[4]));
 if b is None:continue
 same=sorted(r['value_get'],key=str)==sorted(b['value_get'],key=str) and sorted(r['value_head'],key=str)==sorted(b['value_head'],key=str)
 matches.append((k,same))
print('exact timed records',len(raw),'profile records',len(profiles),'scan rows parsed',sum(v is not None for v in rows.values()),'integrated-v2/frozen U4d HTTP parity',sum(v for _,v in matches),'/',len(matches));
for k,v in matches:
 if not v:print('fingerprint difference',k)
for cmp,base in [('integrated_v1','frozen_original'),('stage_b1a','frozen_original'),('stage_b1b','stage_b1a'),('integrated_b5b','integrated_v2')]:
 pairs=[]
 for k,r in index.items():
  if k[0]!='http' or k[2]!=cmp:continue
  b=index.get((k[0],k[1],base,k[3],k[4]))
  if b is None:continue
  same=sorted(r['value_get'],key=str)==sorted(b['value_get'],key=str) and sorted(r['value_head'],key=str)==sorted(b['value_head'],key=str)
  pairs.append((k,same))
 print(cmp,'vs',base,'HTTP value parity',sum(v for _,v in pairs),'/',len(pairs))
 for k,v in pairs:
  if not v:print('fingerprint difference',k)
