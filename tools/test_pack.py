#!/usr/bin/env python3
"""Tests pack_shaders.py and the app's own unpacking code (msl_group.h, compiled here for Windows with Python's LZMA standing in for Apple's).
Usage: py -3.12 test_pack.py <image to take shaders from> [shaders]"""
import ctypes, lzma, os, random, subprocess, sys, tempfile
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent)); import merge_shader_ipas as M, pack_shaders as P
CLANG = Path(os.environ['LOCALAPPDATA']) / r'NS Port Builder\tools\llvm-mingw-20261020\bin\clang.exe'
sys.path.insert(0, str(Path(__file__).resolve().parent.parent)); import nxb_paths as NP
HDR = (NP.app_repo() or Path('NX2Apple-packed')) / 'engine' / 'dm' / 'gfx' / 'nvn'
SHIM = '''#pragma once
#include <stddef.h>
#include <stdint.h>
#define COMPRESSION_LZMA 0x306
extern size_t (*g_dec)(uint8_t *, size_t, const uint8_t *, size_t);
static size_t compression_decode_buffer(uint8_t *d, size_t n, const uint8_t *s, size_t m, void *x, int a) { (void)x; (void)a; return g_dec(d, n, s, m); }
'''
C = '''#include "msl_group.h"
size_t (*g_dec)(uint8_t *, size_t, const uint8_t *, size_t);
__declspec(dllexport) void set_dec(void *f) { g_dec = f; }
__declspec(dllexport) int get(const void *p, size_t n, const char *name, void **o, size_t *s) { return msl_group_get(p, n, name, o, s) ? 0 : errno; }
__declspec(dllexport) void drop(void *p) { free(p); }
'''
def main():
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 150
    try: pk = P.Packed(sys.argv[1]); pk = pk if pk.groups else None   # a packed image works as the sample source too
    except M.MergeError: pk = None
    if pk is None:
        src = M.Source(sys.argv[1]); allk = {n[:16] for n in src.files if M.NAME.fullmatch(n)}
    else: allk = set(pk.groups)
    keys = sorted(random.Random(7).sample(sorted(allk), count))
    raw = {}
    if pk is not None:
        with open(pk.path, 'rb') as f:
            for k in keys:
                (o, sz), _ = pk.groups[k]; f.seek(o)
                for s2, d in P.open_group(f.read(sz)).items(): raw[k + s2] = d
    ok = lambda c, t: (print(('PASS ' if c else 'FAIL ') + t), c)[1]; res = []
    with tempfile.TemporaryDirectory(prefix='test-pack-', ignore_cleanup_errors=True) as td:
        td = Path(td)
        if not raw:
            with open(src.path, 'rb') as f:
                for n in src.files:
                    if n[:16] in set(keys): f.seek(src.files[n][0]); raw[n] = f.read(src.files[n][1])
        def raw_image(path, ks):   # an unpacked image of these keys' files
            names = [n for n in raw if n[:16] in set(ks)]; ents, idx, head, _ = M.layout({n: len(raw[n]) for n in names})
            with open(path, 'wb') as o:
                o.write(head)
                for n in sorted(names): o.write(b'\0' * (ents[n] - o.tell())); o.write(raw[n])
                o.write(idx)
        img = td / 'b-e8a3f8915140.img'; raw_image(img, keys); want = dict(raw)
        run = lambda *a: subprocess.run([sys.executable, '-B', str(Path(__file__).parent / 'pack_shaders.py'), '--workers', '4', *map(str, a)], capture_output=True, text=True, encoding='utf-8')
        r = run('pack', img, '--out', td / 'p.img'); print(r.stdout[-330:], r.stderr); res.append(ok(r.returncode == 0, 'pack'))
        res.append(ok(run('pack', img, '--out', td / 'p.img').returncode != 0, 'an existing output is refused'))
        (td / 'c').mkdir(); (td / 'c/compression.h').write_text(SHIM); (td / 'c/t.c').write_text(C)
        b = subprocess.run([str(CLANG), '-O1', '-Wall', '-Wextra', '-Werror', '-shared', f'-I{td / "c"}', f'-I{HDR}', str(td / 'c/t.c'), '-o', str(td / 't.dll')], capture_output=True, text=True)
        res.append(ok(b.returncode == 0, 'the app\'s unpacking code compiles ' + b.stderr)); lib = ctypes.CDLL(str(td / 't.dll'))
        refuse = [False]; full = [0]
        FT = ctypes.CFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
        def dec(d, n, s, m):
            try: x = lzma.LZMADecompressor(); out = x.decompress(ctypes.string_at(s, m), max_length=n)
            except lzma.LZMAError: return 0
            if refuse[0] and not x.eof: return 0   # a decoder that cannot stop early
            full[0] += x.eof; ctypes.memmove(d, out, len(out)); return len(out)
        cb = FT(dec); lib.set_dec(cb)
        lib.get.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_size_t)]; lib.drop.argtypes = [ctypes.c_void_p]
        def get(blob, name):
            o, s = ctypes.c_void_p(), ctypes.c_size_t(); e = lib.get(blob, len(blob), name.encode(), ctypes.byref(o), ctypes.byref(s))
            if e: return e
            d = ctypes.string_at(o, s.value); lib.drop(o); return d
        p = P.Packed(td / 'p.img'); data = (td / 'p.img').read_bytes(); blob = {k: data[a:a + n] for k, ((a, n), _) in p.groups.items()}
        for mode in (False, True):
            refuse[0] = mode; same = sum(get(blob[n[:16]], n) == want[n] for n in want)
            res.append(ok(same == len(want), f'C code unpacks {same} / {len(want)} files byte for byte' + (' (decoder that cannot stop early)' if mode else '')))
        refuse[0] = False; k = keys[0]
        res.append(ok(get(blob[k], k + '_bzz.metallib') == 2, 'a file the group lacks: not found'))
        res.append(ok(isinstance(get(blob[k][:len(blob[k]) // 3], k + '_b.metallib'), int), 'a cut-off group is refused, no crash'))
        junk = bytearray(blob[k]); junk[16:20] = b'\xff' * 4; res.append(ok(isinstance(get(bytes(junk), k + '_b.metallib'), int), 'a damaged header is refused'))
        bad = bytearray(data); (a, n), _ = p.groups[k]; bad[a + n // 2] ^= 1; (td / 'bad.img').write_bytes(bad)
        r = run('verify', td / 'bad.img'); res.append(ok(r.returncode != 0, 'verify finds one flipped bit: ' + r.stderr.strip()[-80:]))
        r = run('join', td / 'p.img', '--out', td / 'j.img'); r2 = run('verify', td / 'j.img'); res.append(ok(r.returncode == r2.returncode == 0, 'join and verify ' + r.stderr + r2.stderr))
        res.append(ok(run('join', td / 'p.img', '--stamp', '--out', td / 'k.img').returncode != 0, 'the full-library stamp is refused for a partial set'))
        r = run('join', td / 'p.img', td / 'j.img', '--out', td / 'd.img'); same = P.Packed(td / 'd.img').groups.keys() == p.groups.keys() if r.returncode == 0 else False
        res.append(ok(r.returncode == 0 and same and 'identical: taken once' in r.stdout, f'a shader in two sources is taken once ({len(p.groups)} shaders)'))
        # append: shaders added in place to a packed image
        half = len(keys) // 2; A, B = keys[:half], keys[half:]
        (td / 'a').mkdir(); (td / 'b').mkdir(); raw_image(td / 'a' / img.name, A); raw_image(td / 'b' / img.name, B)
        run('pack', td / 'a' / img.name, '--out', td / 'A.img'); run('pack', td / 'b' / img.name, '--out', td / 'B.img')
        import shutil, hashlib
        shutil.copy(td / 'A.img', td / 'T.img'); before = (td / 'T.img').stat().st_size
        r = run('append', td / 'T.img', td / 'B.img'); r2 = run('verify', td / 'T.img')
        t = P.Packed(td / 'T.img')
        def files_of(pp):
            out = {}
            with open(pp.path, 'rb') as f:
                for k, ((o, sz), _) in pp.groups.items(): f.seek(o); out.update({k + s: d for s, d in P.open_group(f.read(sz)).items()})
            return out
        res.append(ok(r.returncode == r2.returncode == 0 and set(t.groups) == set(keys) and files_of(t) == want and not P.journal_of(td / 'T.img').exists(),
                      f'append adds {len(B)} shaders in place, every file byte for byte ({before:,} → {(td / "T.img").stat().st_size:,} bytes) ' + r.stderr + r2.stderr))
        sha = lambda q: hashlib.sha256(q.read_bytes()).hexdigest(); s0 = sha(td / 'T.img')
        r = run('append', td / 'T.img', td / 'B.img'); res.append(ok(r.returncode != 0 and sha(td / 'T.img') == s0, 'appending shaders already there: refused, file unchanged'))
        r = run('append', td / 'T.img', td / 'B.img', '--stamp'); res.append(ok(r.returncode != 0 and sha(td / 'T.img') == s0, 'the stamp is refused for a partial set, file unchanged'))
        # an append cut off half way: journal written, new data half written, header not changed
        shutil.copy(td / 'A.img', td / 'U.img'); s1 = sha(td / 'U.img'); size = (td / 'U.img').stat().st_size
        head = (td / 'U.img').read_bytes()[:32]; P.journal_of(td / 'U.img').write_text(__import__('json').dumps({'size': size, 'head': head.hex()}))
        with open(td / 'U.img', 'ab') as f: f.write(os.urandom(5000))
        r = run('append', td / 'U.img', td / 'B.img'); res.append(ok(r.returncode != 0 and 'interrupted' in r.stderr, 'an append is refused while an interrupted one is not recovered'))
        r = run('recover', td / 'U.img'); res.append(ok(r.returncode == 0 and sha(td / 'U.img') == s1 and not P.journal_of(td / 'U.img').exists(), 'recover puts the file back byte for byte'))
        r = run('append', td / 'U.img', td / 'B.img', '--expect', td / 'keys.txt') if (td / 'keys.txt').write_text('\n'.join(keys)) else None
        res.append(ok(r.returncode == 0 and set(P.Packed(td / 'U.img').groups) == set(keys), 'after recover the append goes through, --expect of all keys holds'))
        import _ctypes; _ctypes.FreeLibrary(lib._handle)
    print('ALL PASSED' if all(res) else 'FAILED'); return not all(res)
if __name__ == '__main__': sys.exit(main())
