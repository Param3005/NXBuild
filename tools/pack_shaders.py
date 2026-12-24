#!/usr/bin/env python3
"""Pack shader images (b-<chain>.img) into a compressed one the app of NX2Apple-packed reads directly.

  pack   <img> --out NEW.img [--expect batch-03.txt]...   compress one image; every file is unpacked again and compared
  join   <packed img>... --out NEW.img [--stamp] [--expect ...]   put packed images together without compressing again
  verify <packed img> [--expect ...]                      unpack everything: CRC of each group, wholeness of each shader, keys
  append <packed img> <packed piece>... [--stamp] [--expect ...]   add the pieces' shaders to the image in place (needs only their size free)
  recover <packed img>                                    undo an append that was interrupted (its .append-journal)

Format: DMROMFS1 as before; the entries of one shader's files point at one compressed group (engine dm/gfx/nvn/msl_group.h).
Sources are only read. An output must not exist and gets its name only after it was read back and checked.
--stamp: add the full-library stamp; refused unless every shader of the game is there.
"""
import argparse, collections, hashlib, json, lzma, multiprocessing, os, shutil, struct, sys, time, zlib
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent)); import merge_shader_ipas as M

MAGIC, GHEAD, GFILE = b'DMSHGRP1', struct.Struct('<8sIIII'), struct.Struct('<16sII')
# what every load reads first, the rarely used side libraries last: the app unpacks only up to the file it wants
ORDER = {'_b.json': 0, '_b.metallib': 1, '_bv.metallib': 2, '_bp.metallib': 3, '_bf.metallib': 4, '_bx.metallib': 5}
rank = lambda suffix: (ORDER.get(suffix, 9), suffix)
say = M.say


def make_group(files):   # [(suffix, bytes)] in order → the stored bytes
    raw, table = bytearray(), b''
    for suffix, data in files:
        raw += b'\0' * (-len(raw) % 16)
        if len(suffix) > 16 or not data: raise M.MergeError(f'cannot pack {suffix}')
        table += GFILE.pack(suffix.encode(), len(raw), len(data)); raw += data
    size = 4096
    while size < len(raw) and size < 1 << 23: size *= 2
    z = lzma.compress(raw, lzma.FORMAT_XZ, lzma.CHECK_CRC32, filters=[{'id': lzma.FILTER_LZMA2, 'preset': 6, 'dict_size': size}])
    return GHEAD.pack(MAGIC, 1, len(files), len(raw), zlib.crc32(raw)) + table + z

def open_group(blob):   # → {suffix: bytes}, everything checked
    magic, codec, n, size, crc = GHEAD.unpack_from(blob)
    if magic != MAGIC or codec != 1: raise M.MergeError('not a shader group')
    raw = lzma.decompress(blob[GHEAD.size + n * GFILE.size:], lzma.FORMAT_XZ)
    if len(raw) != size or zlib.crc32(raw) != crc: raise M.MergeError('a shader group is damaged')
    out = {}
    for k in range(n):
        s, off, ln = GFILE.unpack_from(blob, GHEAD.size + k * GFILE.size)
        if off + ln > size: raise M.MergeError('a shader group is damaged')
        out[s.rstrip(b'\0').decode()] = raw[off:off + ln]
    return out


class Packed:
    """Index of a packed image: {key: ((offset, size), [suffixes])} and the files stored as they are"""
    def __init__(self, path):
        self.path = Path(path); size = self.path.stat().st_size; self.groups, self.plain = {}, {}
        with open(self.path, 'rb') as f:
            magic, off, ln, count = M.HEAD.unpack(f.read(M.HEAD.size))
            if magic != M.MAGIC or off + ln != size or not 1 <= count <= ln // M.ENT.size: raise M.MergeError(f'{path}: not a valid image')
            f.seek(off); idx = f.read(ln)
        pool, last = count * M.ENT.size, b''
        if M.ENT.unpack_from(idx, 0)[:2] != (1, count - 1): raise M.MergeError(f'{path}: not a flat image')
        for k in range(1, count):
            a, b, no, nl, t, fl = M.ENT.unpack_from(idx, k * M.ENT.size); name = idx[pool + no:pool + no + nl]
            if t != 1 or fl or len(name) != nl or name <= last or a < M.HEAD.size or a + b > off: raise M.MergeError(f'{path}: damaged index at {k}')
            last = name; name = name.decode()
            if not M.NAME.fullmatch(name): self.plain[name] = (a, b); continue
            where, names = self.groups.setdefault(name[:16], ((a, b), []))
            if where != (a, b): raise M.MergeError(f'{path}: the files of {name[:16]} lie in two groups')
            names.append(name[16:])

def write(out, blobs, index_of):
    """blobs: iterator of (key or plain name, stored bytes). index_of(key) → the file names that point there"""
    ents, pos = {}, M.HEAD.size
    out.write(b'\0' * pos)
    for key, blob in blobs:
        pad = -pos % 16; out.write(b'\0' * pad); pos += pad
        for n in index_of(key):
            if n in ents: raise M.MergeError(f'{n} is there twice')
            ents[n] = (pos, len(blob))
        out.write(blob); pos += len(blob)
    idx, pool = bytearray(M.ENT.pack(1, len(ents), 0, 0, 0, 0)), bytearray()
    for n in sorted(ents):
        idx += M.ENT.pack(*ents[n], len(pool), len(n), 1, 0); pool += n.encode()
    out.write(idx + pool); out.seek(0); out.write(M.HEAD.pack(M.MAGIC, pos, len(idx) + len(pool), len(ents) + 1))
    out.flush(); os.fsync(out.fileno())

def pack_job(job):
    path, files = job; data = []
    with open(path, 'rb') as f:
        for suffix, off, size in files: f.seek(off); data.append((suffix, f.read(size)))
    blob = make_group(data)
    if open_group(blob) != dict(data): raise M.MergeError('round trip failed')
    return blob

def check_job(job):   # one group of a packed image → (key, its files' digests, what is wrong)
    path, key, (off, size), names = job
    with open(path, 'rb') as f: f.seek(off); blob = f.read(size)
    try: files = open_group(blob)
    except (M.MergeError, lzma.LZMAError, struct.error) as e: return key, {}, str(e), None
    if sorted(files) != sorted(names): return key, {}, 'the group and the index name different files', None
    wrong, refl, chain = [], {}, None
    for s, d in files.items():
        if s.endswith('.metallib'):
            if len(d) < 88 or d[:4] != b'MTLB' or int.from_bytes(d[16:24], 'little') != len(d): wrong.append(f'{s} damaged')
        else:
            j = json.loads(d); chain = j.get('chain')
            if j.get('key') != key + s[:-5]: wrong.append(f'{s} describes {j.get("key")}')
            if s == '_b.json': refl = j
    need = {'_b.json', '_b.metallib'}   # the rule of merge_shader_ipas.Source.scan
    for flag, part in (('alpha', '_bx'), ('logic', '_bx'), ('vin', '_bv'), ('pull', '_bp'), ('fetch', '_bf')):
        if refl.get(flag): need.add(part + '.metallib')
    if refl.get('geometry'): need |= {g + e for g in M.GEOMETRY for e in ('.json', '.metallib')}
    need |= {s.rsplit('.', 1)[0] + e for s in files if s.startswith(('_bg', '_bl')) for e in ('.json', '.metallib')}
    wrong += [f'missing {s}' for s in sorted(need - set(files))]
    return key, {s: hashlib.sha256(d).digest() for s, d in files.items()}, '; '.join(wrong), chain

def check(path, workers):   # → {file name: digest} of everything in the groups
    p = Packed(path); jobs = [(str(path), k, w, n) for k, (w, n) in p.groups.items()]; digests, chains, t = {}, set(), time.time()
    with multiprocessing.Pool(workers) as pool:
        for n, (key, d, wrong, chain) in enumerate(pool.imap(check_job, jobs, chunksize=16), 1):
            if wrong: raise M.MergeError(f'{key}: {wrong}')
            chains.add(chain); digests.update({key + s: h for s, h in d.items()})
            if time.time() - t > 20: t = time.time(); say(f'  checked {n:,} / {len(jobs):,}')
    if len(chains) != 1: raise M.MergeError(f'mixed chains {chains}')
    return p, digests, chains.pop()

def expect(a, keys):
    for e in a.expect:
        want = set(Path(e).read_text('ascii').lower().split()); gone = want - keys
        if gone: raise M.MergeError(f'{len(gone)} shaders of {Path(e).name} are missing, such as {min(gone)}')
        say(f'  {Path(e).name}: {len(want):,} / {len(want):,}')

def finish(a, part, out, digests_wanted, keys):
    say('reading the new file back')
    p, got, chain = check(part, a.workers)
    if digests_wanted is not None and got != digests_wanted: raise M.MergeError('the new file does not match its source')
    if set(p.groups) != keys: raise M.MergeError('the new file does not hold the same shaders')
    expect(a, keys); os.rename(part, out)
    h = hashlib.sha256()
    with open(out, 'rb') as f:
        while b := f.read(M.CHUNK): h.update(b)
    say(f'OK: {out}\n  {len(keys):,} whole shaders, {len(got):,} files, {out.stat().st_size:,} bytes, chain {chain}\n  SHA256 {h.hexdigest().upper()}')

def guarded(a, body):
    out = Path(a.out); part = Path(str(out) + '.part')
    if out.exists() or part.exists(): raise M.MergeError(f'{out} or its .part already exists; nothing is overwritten')
    out.parent.mkdir(parents=True, exist_ok=True)
    try: body(part, out)
    except BaseException: part.exists() and part.unlink(); raise

def cmd_pack(a):
    def body(part, out):
        s = M.Source(a.source).scan()
        if s.is_ipa: raise M.MergeError('give the .img, not an IPA')
        if s.problems: raise M.MergeError(f'{len(s.problems)} incomplete shaders')
        by = collections.defaultdict(list)
        for n in s.files:
            if M.NAME.fullmatch(n): by[n[:16]].append(n[16:])
        keys = sorted(by); by = {k: sorted(by[k], key=rank) for k in keys}; t = time.time()
        def blobs():
            nonlocal t
            with multiprocessing.Pool(a.workers) as pool:
                jobs = ((str(s.path), [(x, *s.files[k + x]) for x in by[k]]) for k in keys)
                for n, (k, b) in enumerate(zip(keys, pool.imap(pack_job, jobs, chunksize=8)), 1):
                    yield k, b
                    if time.time() - t > 20: t = time.time(); say(f'  packed {n:,} / {len(keys):,}')
        with open(part, 'wb') as f: write(f, blobs(), lambda k: [k + x for x in by[k]])
        say(f'{s.size:,} → {part.stat().st_size:,} bytes ({100 * part.stat().st_size / s.size:.1f}%)')
        finish(a, part, out, {n: d for n, d in s.digests.items() if M.NAME.fullmatch(n)}, set(keys))
    guarded(a, body)

def cmd_join(a):
    def body(part, out):
        src = [Packed(p) for p in a.sources]; take = []   # (source, key): a shader in two sources is taken once, from the first (as merge_shader_ipas does)
        def blob(p, where):
            with open(p.path, 'rb') as f: f.seek(where[0]); return f.read(where[1])
        first = {}
        for p in src:
            for k, (where, _) in p.groups.items():
                if k not in first: first[k] = (p, where); take.append((p, k)); continue
                q, w = first[k]
                if open_group(blob(q, w)) != open_group(blob(p, where)): say(f'[!] {k} is in {q.path.name} and {p.path.name} with different bytes: the first is used')
                else: say(f'  {k} is in {q.path.name} and {p.path.name}, identical: taken once')
        keys = list(first)
        names = {k: [k + x for x in p.groups[k][1]] for p, k in take}; stamp = None
        if a.stamp:
            pr = M.Project(a)
            if set(keys) != pr.map: raise M.MergeError(f'{len(pr.map - set(keys)):,} shaders are missing: no stamp')
            stamp = f'# the game and the profile inputs this library was built from (dm/gfx/tools/dmsh_chain.py inputs)\ngame\t{pr.game}\ninputs\t{pr.digest()}\n'.encode()
            names[M.STAMP] = [M.STAMP]
        def blobs():
            for p in src:
                mine = {k for q, k in take if q is p}
                with open(p.path, 'rb') as f:
                    for k, ((off, size), _) in sorted(p.groups.items(), key=lambda e: e[1][0]):
                        if k in mine: f.seek(off); yield k, f.read(size)
            if stamp: yield M.STAMP, stamp
        with open(part, 'wb') as f: write(f, blobs(), names.__getitem__)
        finish(a, part, out, None, set(keys))
    guarded(a, body)

def journal_of(path): return Path(str(path) + '.append-journal')

def recover(path):   # an append that did not finish: the old header back, the file cut to its old size
    j = journal_of(path); data = json.loads(j.read_text('ascii'))
    with open(path, 'r+b') as f:
        f.seek(0); f.write(bytes.fromhex(data['head'])); f.truncate(data['size']); f.flush(); os.fsync(f.fileno())
    Packed(path); j.unlink(); say(f'recovered {path}: back to {data["size"]:,} bytes, as before the append')

def cmd_append(a):
    """Add the shaders of packed pieces to the end of a packed image, in place: only the new shaders' size is needed on the disk.
    The new data goes after the old index and the header changes last, so until then the file is the old one (a journal keeps its old size and header)."""
    dst = Path(a.target)
    if journal_of(dst).exists(): raise M.MergeError(f'{journal_of(dst)} exists: an append was interrupted; run "recover {dst}" first')
    old = Packed(dst); src = [Packed(p) for p in a.sources]
    if M.STAMP in old.plain: raise M.MergeError(f'{dst} is stamped (complete): nothing is added to it')
    take, have = [], set(old.groups)
    def blob(p, where):
        with open(p.path, 'rb') as f: f.seek(where[0]); return f.read(where[1])
    for p in src:
        for k, (where, names) in p.groups.items():
            if k in have:
                q, w = (old, old.groups[k][0]) if k in old.groups else next((q, q.groups[k][0]) for q, kk in take if kk == k)
                if open_group(blob(q, w)) != open_group(blob(p, where)): say(f'[!] {k} is already there with different bytes: the one there is kept')
                else: say(f'  {k} is already there, identical: taken once')
                continue
            take.append((p, k)); have.add(k)
    stamp = None
    if a.stamp:
        pr = M.Project(a)
        if have != pr.map: raise M.MergeError(f'{len(pr.map - have):,} shaders are missing: no stamp')
        stamp = f'# the game and the profile inputs this library was built from (dm/gfx/tools/dmsh_chain.py inputs)\ngame\t{pr.game}\ninputs\t{pr.digest()}\n'.encode()
    if not take and not stamp: raise M.MergeError('nothing new to add')
    need = sum(p.groups[k][0][1] + 16 for p, k in take) + len(have) * 3 * 60
    if shutil.disk_usage(dst.parent)[2] < need + (1 << 30): raise M.MergeError(f'not enough free space: {need / 1e9:.1f} GB needed and 1 GB to spare')
    size = dst.stat().st_size
    with open(dst, 'rb') as f: head = f.read(M.HEAD.size)
    _, ioff, _, _ = M.HEAD.unpack(head)
    j = journal_of(dst)
    with open(j, 'w', encoding='ascii') as f: f.write(json.dumps({'size': size, 'head': head.hex()})); f.flush(); os.fsync(f.fileno())
    ents = {k + s: w for k, (w, names) in old.groups.items() for s in names}; ents.update(old.plain)
    added = hashlib.sha256(); t = time.time()
    try:
        with open(dst, 'r+b') as out:
            out.seek(size); pos = size
            def put(names, data):
                nonlocal pos
                pad = -pos % 16; out.write(b'\0' * pad); pos += pad
                for n in names:
                    if n in ents: raise M.MergeError(f'{n} is there twice')
                    ents[n] = (pos, len(data))
                out.write(data); pos += len(data)
            for n, (p, k) in enumerate(take, 1):
                data = blob(p, p.groups[k][0]); added.update(data); put([k + s for s in p.groups[k][1]], data)
                if time.time() - t > 20: t = time.time(); say(f'  added {n:,} / {len(take):,}')
            if stamp: put([M.STAMP], stamp)
            idx, pool = bytearray(M.ENT.pack(1, len(ents), 0, 0, 0, 0)), bytearray()
            for nm in sorted(ents):
                idx += M.ENT.pack(*ents[nm], len(pool), len(nm), 1, 0); pool += nm.encode()
            out.write(idx + pool); out.flush(); os.fsync(out.fileno())
            out.seek(0); out.write(M.HEAD.pack(M.MAGIC, pos, len(idx) + len(pool), len(ents) + 1)); out.flush(); os.fsync(out.fileno())
        say(f'{len(take):,} shaders added{" and the stamp" if stamp else ""}: {size:,} → {dst.stat().st_size:,} bytes')
        say('reading the whole file back')
        p, got, chain = check(dst, a.workers)
        if set(p.groups) != have: raise M.MergeError('the file does not hold the shaders it should')
        back = hashlib.sha256()
        with open(dst, 'rb') as f:
            for q, k in take: f.seek(p.groups[k][0][0]); back.update(f.read(p.groups[k][0][1]))
        if back.digest() != added.digest(): raise M.MergeError('the added shaders differ from their pieces')
        expect(a, have)
    except BaseException:
        say('[!] the append failed: putting the file back as it was'); recover(dst); raise
    j.unlink()
    h = hashlib.sha256()
    with open(dst, 'rb') as f:
        while b := f.read(M.CHUNK): h.update(b)
    say(f'OK: {dst}\n  {len(have):,} whole shaders, {len(got):,} files, {dst.stat().st_size:,} bytes, chain {chain}, stamp {"yes" if stamp else "no"}\n  SHA256 {h.hexdigest().upper()}')

def cmd_recover(a):
    if not journal_of(a.target).exists(): raise M.MergeError(f'no interrupted append on {a.target}')
    recover(Path(a.target))

def cmd_verify(a):
    p, d, chain = check(Path(a.source), a.workers); expect(a, set(p.groups))
    say(f'OK: {len(p.groups):,} whole shaders, {len(d):,} files, chain {chain}, stamp {"yes" if M.STAMP in p.plain else "no"}')

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--engine', default=M.ENGINE); ap.add_argument('--profile', default=M.PROFILE); ap.add_argument('--manifests', default=M.MANIFESTS)
    ap.add_argument('--workers', type=int, default=os.cpu_count())
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('pack'); c.add_argument('source'); c.add_argument('--out', required=True); c.set_defaults(run=cmd_pack)
    j = sub.add_parser('join'); j.add_argument('sources', nargs='+'); j.add_argument('--out', required=True); j.add_argument('--stamp', action='store_true'); j.set_defaults(run=cmd_join)
    v = sub.add_parser('verify'); v.add_argument('source'); v.set_defaults(run=cmd_verify)
    p = sub.add_parser('append'); p.add_argument('target'); p.add_argument('sources', nargs='+'); p.add_argument('--stamp', action='store_true'); p.set_defaults(run=cmd_append)
    r = sub.add_parser('recover'); r.add_argument('target'); r.set_defaults(run=cmd_recover)
    for x in (c, j, v, p): x.add_argument('--expect', action='append', default=[])
    a = ap.parse_args()
    for s in (sys.stdout, sys.stderr): s.reconfigure(encoding='utf-8', errors='replace')
    try: a.run(a)
    except (M.MergeError, OSError) as e: sys.exit(f'[FAILED] {e}')

if __name__ == '__main__': main()
