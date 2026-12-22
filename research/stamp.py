from pathlib import Path
import sys
lib, out = map(Path, sys.argv[1:])
out.mkdir(parents=True,exist_ok=True)
raw=lib.read_bytes()
for name,abi,api in [('zarr','C_STRUCT','v1.5.6'),('zarrv2','C_STRUCT_UNSTABLE','v2.0.1'),('zarrreduce','C_STRUCT','v1.5.6')]:
    fields=['','','',abi,'research-v0.1.0',api,'linux_amd64','4']
    (out/(name+'.duckdb_extension')).write_bytes(raw+b''.join(x.encode().ljust(32,b'\0') for x in fields)+bytes(256))
