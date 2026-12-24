#!/usr/bin/env python3
"""Run Apple's metallib --app-store-validate on the Metal libraries of a batch image.

  py -3.12 audit_metallibs.py <batch image .img> --out results.csv [--limit N] [--workers N]

Main libraries (_b) and side libraries (_bx, _bv, _bp, _bg*) alike. --limit takes N random libraries of every kind.
The CSV has the columns verify_batch_ipa.py --audit reads. Only reads the image; scratch files are removed.
"""
import argparse, collections, concurrent.futures as cf, csv, hashlib, os, random, subprocess, sys, tempfile, time
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent)); import merge_shader_ipas as M
sys.path.insert(0, str(Path(__file__).resolve().parent.parent)); import nxb_paths as NP
TOOL = str(NP.metallib() or 'metallib.exe')

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('image'); ap.add_argument('--out', required=True)
    ap.add_argument('--limit', type=int); ap.add_argument('--workers', type=int, default=8)
    a = ap.parse_args()
    if Path(a.out).exists(): sys.exit(f'{a.out} exists; not overwritten')
    files = M.Source(a.image).files; kinds = collections.defaultdict(list)
    for n in files:
        if n.endswith('.metallib'): kinds[n[16:-9]].append(n)
    random.seed(1); names = sorted(n for v in kinds.values() for n in (random.sample(v, min(a.limit, len(v))) if a.limit else v))
    t = time.time()
    with tempfile.TemporaryDirectory(prefix='audit-metallib-') as td:
        def one(n):
            off, size = files[n]
            with open(a.image, 'rb') as f: f.seek(off); data = f.read(size)
            p = os.path.join(td, n); Path(p).write_bytes(data)
            r = subprocess.run([TOOL, '--app-store-validate', p], cwd=td, capture_output=True, text=True, errors='replace'); os.unlink(p)
            return n, size, hashlib.sha256(data).hexdigest(), r.returncode, 'PASS' if r.returncode == 0 else 'FAIL', (r.stdout + r.stderr).strip().replace('\n', ' | ')
        with cf.ThreadPoolExecutor(a.workers) as ex: rows = list(ex.map(one, names))
    with open(a.out, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f); w.writerow('filename size_bytes sha256 exit_code result diagnostic'.split()); w.writerows(rows)
    c = collections.Counter((r[0][16:-9], r[4]) for r in rows)
    for k in sorted(kinds): print(f'  {k}: {c[k, "PASS"]:,} PASS, {c[k, "FAIL"]:,} FAIL of {len(kinds[k]):,} in the image')
    bad = [r for r in rows if r[3]]
    print(f'{len(rows):,} validated, {len(bad):,} failed, {sum(1 for r in rows if r[5]):,} with any message, {time.time() - t:.0f} s')
    for r in bad[:10]: print('  FAIL', r[0], r[5][:300])
    sys.exit(1 if bad else 0)

if __name__ == '__main__': main()
