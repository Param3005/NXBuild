#!/usr/bin/env python3
"""Share ONE file with the phone over the local network.  py -3.12 share_to_phone.py <file> <this PC's LAN address> [port]

Only that file can be fetched, nothing else on the PC. Interrupted downloads can resume (Range). Ctrl+C stops it.
"""
import http.server, os, re, sys, time
PATH, HOST, PORT = sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 8000
NAME, SIZE = os.path.basename(PATH), os.path.getsize(PATH)

class H(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'; timeout = 120
    def do_HEAD(self): self.serve(False)
    def do_GET(self): self.serve(True)
    def serve(self, body):
        if self.path == '/':
            page = (f'<!DOCTYPE html><meta name=viewport content="width=device-width"><body style="font:20px sans-serif;padding:2em">'
                    f'<p><a href="/{NAME}">Download {NAME}</a><p>{SIZE:,} bytes').encode()
            self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.send_header('Content-Length', str(len(page))); self.end_headers()
            if body: self.wfile.write(page)
            return
        if self.path != '/' + NAME: self.send_error(404); return
        a, b, part = 0, SIZE - 1, False
        m = re.fullmatch(r'bytes=(\d*)-(\d*)', self.headers.get('Range', ''))
        if m and (m[1] or m[2]):
            if m[1]: a = int(m[1]); b = min(int(m[2]), SIZE - 1) if m[2] else SIZE - 1
            else: a = max(0, SIZE - int(m[2]))
            part = True
            if a > b:
                self.send_response(416); self.send_header('Content-Range', f'bytes */{SIZE}'); self.send_header('Content-Length', '0'); self.end_headers(); return
        self.send_response(206 if part else 200)
        self.send_header('Content-Type', 'application/octet-stream'); self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Disposition', f'attachment; filename="{NAME}"'); self.send_header('Content-Length', str(b - a + 1))
        if part: self.send_header('Content-Range', f'bytes {a}-{b}/{SIZE}')
        self.end_headers()
        if not body: return
        left, t, shown = b - a + 1, time.time(), 0
        with open(PATH, 'rb') as f:
            f.seek(a)
            while left:
                d = f.read(min(1 << 20, left))
                if not d: self.close_connection = True; return
                self.wfile.write(d); left -= len(d)
                if time.time() - shown > 5: shown = time.time(); print(f'{100 * (SIZE - left - (SIZE - 1 - b)) / SIZE:.0f}% sent', flush=True)
        print(f'range {a}-{b} sent in {time.time() - t:.0f} s', flush=True)

class S(http.server.ThreadingHTTPServer):
    daemon_threads = True
    def handle_error(self, request, client): print('connection ended early:', client[0], sys.exc_info()[1], flush=True)

print(f'open on the phone: http://{HOST}:{PORT}/', flush=True)
S((HOST, PORT), H).serve_forever()
