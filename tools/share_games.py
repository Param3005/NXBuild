#!/usr/bin/env python3
"""A download page for the phone with a game's separate files (only these files, nothing else on the PC).

  py -3.12 share_games.py <host> <port> <title id> <game name> <dest=local file>...
      dest: the path the file has in the app's Documents, e.g. games/0400A3A01EE4C000/msl/b-e8a3f8915140.img

Up to 2 GB in all: also ONE zip (stored, made once beside the first file) holding the `games` folder as it goes into the app's folder:
download it, tap it in the Files app (it unzips), move `games` into On My iPhone -> the game's app. Larger (Pokopia: 20 GB) gives one
link per file, because unzipping on the phone would need the space twice. Every download can resume (Range). Ctrl+C / closing stops it.
"""
import html, http.server, os, re, sys, time, zipfile
from pathlib import Path
from urllib.parse import unquote

ZIP_LIMIT = 2_000_000_000
HOST, PORT, TITLE, NAME = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
FILES = {}   # url name -> (local path, destination in Documents)
for spec in sys.argv[5:]:
    dest, local = spec.split('=', 1); p = Path(local)
    if not p.is_file(): sys.exit(f'[FAILED] no file {p}')
    FILES[p.name] = (p, dest.replace('\\', '/'))
total = sum(p.stat().st_size for p, _ in FILES.values())
if total <= ZIP_LIMIT:
    first = next(iter(FILES.values()))[0]
    z = first.parent / f'{re.sub(r"[^\w.-]+", "-", NAME)}-phone-files.zip'
    if not z.is_file() or z.stat().st_mtime < max(p.stat().st_mtime for p, _ in FILES.values()):
        part = z.with_suffix('.zip.part')
        with zipfile.ZipFile(part, 'w', zipfile.ZIP_STORED) as o:
            for p, dest in FILES.values(): o.write(p, dest)
        with zipfile.ZipFile(part) as r:
            if r.testzip() is not None: sys.exit('[FAILED] the zip does not read back')
        part.replace(z)
    FILES = {z.name: (z, 'games/ (unzip, then move the games folder)'), **FILES}


def page():
    rows = ''.join(f'<li><a href="/{html.escape(n)}">{html.escape(n)}</a> <small>({p.stat().st_size / 1e6:,.1f} MB)</small><br><small>→ On My iPhone › {html.escape(NAME)} › {html.escape(d)}</small></li>'
                   for n, (p, d) in FILES.items())
    tip = ('<p><b>Easiest:</b> download the <b>zip</b>, open the Files app → Downloads, tap the zip (it unzips), then move the <b>games</b> folder into On My iPhone › '
           f'{html.escape(NAME)}. (Or take the files one by one.)</p>' if total <= ZIP_LIMIT else
           '<p>Download each file, then in the Files app <b>move</b> it into the folder shown under it (make the folders if they are missing).</p>')
    return (f'<!DOCTYPE html><meta name=viewport content="width=device-width"><title>{html.escape(NAME)}</title>'
            f'<body style="font:17px -apple-system,sans-serif;padding:1.2em;background:#000;color:#f5f5f7"><h2 style="color:#fff0d6">{html.escape(NAME)} – files for the phone</h2>'
            f'{tip}<ul style="line-height:1.7">{rows}</ul><p><small>Downloads resume if they stop. Keep the PC awake until they are done.</small></p>').encode()


class H(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'; timeout = 120
    def log_message(self, f, *a): print(f'{self.client_address[0]} {f % a}', flush=True)
    def do_HEAD(self): self.serve(False)
    def do_GET(self): self.serve(True)
    def serve(self, body):
        name = unquote(self.path.lstrip('/'))
        if not name:
            d = page(); self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.send_header('Content-Length', str(len(d))); self.end_headers()
            if body: self.wfile.write(d)
            return
        if name not in FILES: self.send_error(404); return
        path = FILES[name][0]; size = path.stat().st_size; a, b, part = 0, size - 1, False
        m = re.fullmatch(r'bytes=(\d*)-(\d*)', self.headers.get('Range', ''))
        if m and (m[1] or m[2]):
            if m[1]: a = int(m[1]); b = min(int(m[2]), size - 1) if m[2] else size - 1
            else: a = max(0, size - int(m[2]))
            part = True
            if a > b: self.send_response(416); self.send_header('Content-Range', f'bytes */{size}'); self.send_header('Content-Length', '0'); self.end_headers(); return
        self.send_response(206 if part else 200); self.send_header('Content-Type', 'application/octet-stream'); self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Disposition', f'attachment; filename="{name}"'); self.send_header('Content-Length', str(b - a + 1))
        if part: self.send_header('Content-Range', f'bytes {a}-{b}/{size}')
        self.end_headers()
        if not body: return
        left, t0, shown = b - a + 1, time.time(), 0
        with open(path, 'rb') as f:
            f.seek(a)
            while left:
                d = f.read(min(1 << 20, left))
                if not d: return
                self.wfile.write(d); left -= len(d)
                if time.time() - shown > 10: shown = time.time(); print(f'{name}: {100 * (1 - left / (b - a + 1)):.0f}% sent', flush=True)
        print(f'{name}: bytes {a}-{b} sent in {time.time() - t0:.0f} s', flush=True)


class S(http.server.ThreadingHTTPServer):
    daemon_threads = True
    def handle_error(self, request, client): print('connection ended early:', client[0], sys.exc_info()[1], flush=True)


print(f'LINK http://{HOST}:{PORT}/  ({len(FILES)} file(s), {total / 1e9:.2f} GB' + (', one zip offered' if total <= ZIP_LIMIT else '') + ')', flush=True)
S((HOST, PORT), H).serve_forever()
