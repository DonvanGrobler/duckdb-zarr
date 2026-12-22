from http.server import SimpleHTTPRequestHandler
import re,io
from pathlib import Path

class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass
    def send_head(self):
        path=Path(self.translate_path(self.path))
        if not path.is_file():
            if self.command == 'GET': seen.append((self.path,None,0,404))
            if self.command == "HEAD": heads.append((self.path, None, 404))
            self.send_error(404)
            return None
        total=path.stat().st_size
        r=self.headers.get("Range")
        lo,hi=0,total-1
        if r:
            m=re.fullmatch(r"bytes=(\d*)-(\d*)",r)
            if not m or not any(m.groups()):
                self.send_error(416)
                return None
            left,right=m.groups()
            if left:
                lo=int(left)
                hi=min(hi,int(right)) if right else hi
            else:
                lo=max(0,total-int(right))
            if lo>hi:
                self.send_error(416)
                return None
        self.send_response(206 if r else 200)
        self.send_header("Content-Length",str(hi-lo+1))
        self.send_header("Accept-Ranges","bytes")
        if r:
            self.send_header("Content-Range",f"bytes {lo}-{hi}/{total}")
        if self.command=="GET":
            seen.append((self.path,r,hi-lo+1, 206 if r else 200))
        if self.command == "HEAD": heads.append((self.path,r,206 if r else 200))
        self.end_headers()
        with path.open("rb") as f:
            f.seek(lo)
            return io.BytesIO(f.read(hi-lo+1))


seen=[]
heads=[]
