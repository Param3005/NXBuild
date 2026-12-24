#!/usr/bin/env python3
"""Combine the shaders of several IPAs / batch images into one IPA, with no missing and no half shaders.

  check  <ipa|img>                     what it holds, and whether every shader in it is whole
  tables <mac-cache img> --out DIR     save a batch's c1/uniform tables (small) so its Mac cache can be deleted later
  merge  <ipa|img> <ipa|img> ... --out NEW.ipa|NEW.img [--shell APP.ipa] [--mac IMG]... [--tables DIR]... [--expect batch-01.txt]...

Rules
  * Sources are only read. The output must not exist; it gets its final name only after it was read back and every byte matched.
  * Every source must have the engine's current translation chain: the app loads only that one.
  * A shader is taken whole from ONE source (the first that has it complete), never a mix of two builds' files.
  * A shader that is incomplete everywhere stops the merge.
  * The "full build" stamp is written only when every key of shader_map.tsv is present and whole.

IPAs are streamed: their image is never unpacked to disk, so the only space needed is the output's.
"""
import argparse, collections, datetime, hashlib, json, multiprocessing, os, re, shutil, struct, sys, time, zipfile
from pathlib import Path

sys.dont_write_bytecode = True
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'   # the table workers too: nothing is written into the engine folder

# NXBuild: the paths come from the environment nxbuild_batch.py sets (NXB_ENGINE / NXB_PROFILE / NXB_MANIFESTS), or --engine / --profile / --manifests
sys.path.insert(0, str(Path(__file__).resolve().parent.parent)); import nxb_paths as NP
ENGINE = Path(os.environ.get('NXB_ENGINE') or NP.engine() or 'engine')
PROFILE = Path(os.environ.get('NXB_PROFILE', 'profile'))
MANIFESTS = Path(os.environ.get('NXB_MANIFESTS', 'batches'))

HEAD, ENT, MAGIC, ALIGN = struct.Struct('<8sQQQ'), struct.Struct('<QQIHBB'), b'DMROMFS1', 16   # dm/tools/romfs.py, shader_lib.py
CHUNK = 4 << 20
STAMP, LEFT_OUT, BUILD_REPORT = 'inputs.tsv', '_bp_left_out', '_b_build.json'
NAME = re.compile(r'([0-9a-f]{16})(_b|_bx|_bv|_bp|_bf|_bg[0-4]|_bgv|_bl[013])\.(metallib|json)')
IMAGE = re.compile(r'(Payload/[^/]+\.app/)msl/b-([0-9a-f]{12})\.img')
GEOMETRY = tuple(f'_bg{n}' for n in range(5)) + ('_bgv',)
MERGE_INFO = 'shader_merge.json'   # in the app's dm/: what the next merge needs to know (the host does not read it)
TABLES = ('c1_full.tsv', 'cb_extent.tsv')


class MergeError(Exception): pass
def say(text=''): print(text, flush=True)
def now(): return datetime.datetime.now().astimezone().isoformat(timespec='seconds')
def gb(n): return f'{n / 1e9:.2f} GB'


# ---------------------------------------------------------------- sources

class Forward:
    """Reads (offset, size) ranges in ascending order from a stream that need not seek (an image deflated inside an IPA)"""
    def __init__(self, stream, name): self.f, self.pos, self.name = stream, 0, name
    def read(self, size):
        out = bytearray()
        while len(out) < size:
            b = self.f.read(min(CHUNK, size - len(out)))
            if not b: raise MergeError(f'{self.name}: the image ends early (truncated)')
            out += b
        self.pos += size
        return bytes(out)
    def at(self, offset, size):
        if offset < self.pos: raise MergeError(f'{self.name}: its files are not stored in name order')
        if self.f.seekable() and not isinstance(self.f, zipfile.ZipExtFile): self.f.seek(offset); self.pos = offset
        while self.pos < offset: self.read(min(CHUNK, offset - self.pos))
        return self.read(size)
    def finish(self):   # to the end: zipfile compares the entry's CRC there
        if isinstance(self.f, zipfile.ZipExtFile):
            while self.f.read(CHUNK): pass


class Source:
    def __init__(self, path):
        self.path = Path(path); self.label = self.path.name if self.path.suffix.lower() == '.ipa' else '/'.join(self.path.resolve().parts[-3:])   # every batch's image has the same file name
        if not self.path.is_file(): raise MergeError(f'no such file: {self.path}')
        self.is_ipa = zipfile.is_zipfile(self.path)
        self.app = None
        if self.is_ipa:
            with zipfile.ZipFile(self.path) as z:
                infos = z.infolist()
                found = [(i, m) for i in infos if (m := IMAGE.fullmatch(i.filename))]
                if len({i.filename for i in infos}) != len(infos): raise MergeError(f'{self.label}: duplicate names in the IPA')
                if len(found) != 1: raise MergeError(f'{self.label}: expected one msl/b-<chain>.img in the IPA, found {len(found)}')
                self.entry, m = found[0][0].filename, found[0][1]
                self.app, self.chain, self.size = m.group(1), m.group(2), found[0][0].file_size
        else:
            m = re.fullmatch(r'b-([0-9a-f]{12})\.img', self.path.name)
            self.chain = m.group(1) if m else None   # otherwise the shaders' own reflection tells
            self.size = self.path.stat().st_size
        self.files = self._index()
        self.digests, self.problems, self.keys, self.compilers = {}, {}, set(), set()

    def open(self):   # → (Forward, what to close)
        if self.is_ipa:
            z = zipfile.ZipFile(self.path); f = z.open(self.entry)
            return Forward(f, self.label), (f, z)
        f = open(self.path, 'rb')
        return Forward(f, self.label), (f,)

    def _index(self):   # {name: (offset, size)}, held to the rules the app's own loader has (dm/host/romfs_image.h)
        r, close = self.open()
        try:
            magic, off, size, count = HEAD.unpack(r.read(HEAD.size))
            if magic != MAGIC or off + size != self.size or not 1 <= count <= size // ENT.size:
                raise MergeError(f'{self.label}: not a valid shader image')
            idx = r.at(off, size); r.finish()
        finally:
            for c in close: c.close()
        pool, files, last, end = count * ENT.size, {}, b'', HEAD.size
        a, b, _, nl, t, _ = ENT.unpack_from(idx, 0)
        if t or nl or a != 1 or b != count - 1: raise MergeError(f'{self.label}: not a flat shader image')
        for k in range(1, count):
            a, b, no, nl, t, flags = ENT.unpack_from(idx, k * ENT.size); name = idx[pool + no:pool + no + nl]
            if t != 1 or flags or len(name) != nl or name <= last: raise MergeError(f'{self.label}: damaged index at entry {k}')
            if a < end or a + b > off: raise MergeError(f'{self.label}: {name!r} lies outside the image or over another file')
            last, end = name, a + b; files[name.decode('ascii')] = (a, b)
        return files

    def member(self, name):   # a file of the app's dm/ folder, None when it has none
        if not self.is_ipa: return None
        with zipfile.ZipFile(self.path) as z:
            try: return z.read(f'{self.app}dm/{name}')
            except KeyError: return None

    def scan(self):
        """Read every file once: its digest, and for each shader whether all of its files are there and whole"""
        say(f'reading {self.label}: {len(self.files):,} files, {gb(self.size)}')
        bad, refl, parts = collections.defaultdict(list), {}, collections.defaultdict(set)
        r, close = self.open(); t = time.time()
        try:
            for n, (name, (off, size)) in enumerate(self.files.items()):
                data = r.at(off, size); self.digests[name] = hashlib.sha256(data).digest()
                if name in (STAMP, BUILD_REPORT): continue
                if name == LEFT_OUT: raise MergeError(f'{self.label}: was packed without its pulling libraries (_bp); its shaders are not whole')
                m = NAME.fullmatch(name)
                if not m: raise MergeError(f'{self.label}: unknown file {name!r} in the image')
                key, part, ext = m.groups(); parts[key].add(part + '.' + ext)
                if ext == 'metallib':
                    if len(data) < 88 or data[:4] != b'MTLB' or int.from_bytes(data[16:24], 'little') != len(data): bad[key].append(f'{name}: damaged or cut-off Metal library')
                else:
                    try: j = json.loads(data)
                    except ValueError: bad[key].append(f'{name}: damaged JSON'); continue
                    if not isinstance(j, dict): bad[key].append(f'{name}: damaged JSON'); continue
                    if self.chain is None: self.chain = j.get('chain')
                    if j.get('chain') != self.chain: bad[key].append(f'{name}: chain {j.get("chain")}, not {self.chain}')
                    if j.get('key') != key + part: bad[key].append(f'{name}: describes {j.get("key")}')
                    if j.get('chain_compiler'): self.compilers.add(j['chain_compiler'])
                    if part == '_b': refl[key] = {k: bool(j.get(k)) for k in ('alpha', 'logic', 'vin', 'pull', 'fetch')} | {'geometry': bool(j.get('geometry'))}
                if time.time() - t > 15: t = time.time(); say(f'  {100 * n / len(self.files):.0f}%')
            r.finish()
        finally:
            for c in close: c.close()
        for key, have in parts.items():   # the reflection names the side libraries its shader needs; the app looks each one up by name
            f = refl.get(key, {})
            need = {'_b.json', '_b.metallib'}
            if f.get('alpha') or f.get('logic'): need.add('_bx.metallib')
            if f.get('vin'): need.add('_bv.metallib')
            if f.get('pull'): need.add('_bp.metallib')
            if f.get('fetch'): need.add('_bf.metallib')
            if f.get('geometry'): need |= {g + e for g in GEOMETRY for e in ('.json', '.metallib')}
            need |= {p.rsplit('.', 1)[0] + e for p in have if p.startswith(('_bg', '_bl')) for e in ('.json', '.metallib')}
            for p in sorted(need - have): bad[key].append(f'missing {key}{p}')
        self.keys = set(parts) - set(bad); self.problems = dict(bad)
        say(f'  {len(self.keys):,} whole shaders, {len(bad):,} incomplete; chain {self.chain}')
        return self


# ---------------------------------------------------------------- the c1 / uniform tables

def engine_modules():
    for p in ('dm/tools', 'dm/gfx/tools', 'dm/games'):
        p = str(Path(os.environ.get('MERGE_ENGINE', ENGINE)) / p)
        if p not in sys.path: sys.path.insert(0, p)

def table_rows(job):
    """One shader's rows, by the engine's own rules (c1_guard.py unproven, cb_extent.py row) → (key, listed in c1_full, cb_extent text)"""
    path, key, (mo, ms), (jo, js) = job
    engine_modules(); import c1_guard, cb_extent
    with open(path, 'rb') as f: f.seek(mo); text = f.read(ms).decode('utf-8'); f.seek(jo); refl = json.loads(f.read(js))
    text = text.replace('\r\n', '\n')   # as text mode reads it
    accesses = set(c1_guard.ACCESS.findall(text)); listed = False
    if accesses:
        definitions = c1_guard.definitions_of(text)
        span = (len(refl.get('c1') or '') // 2 + 255) // 256 * 256 + 256
        listed = not all(c1_guard.proven(i, definitions, span) for i in accesses)
    b = refl.get('bindings') or []
    cells = [f'{r}:{n}' for r, n in sorted(cb_extent.extents(text, b).items())] + [f's{r}' for r in cb_extent.unwritten(text, b)]
    return key, listed, ' '.join(cells)

class TableSet:
    """covered: the shaders whose MSL was examined. A shader missing from c1_full.tsv counts as proven safe, so one never examined must not simply be absent"""
    def __init__(self): self.covered, self.c1, self.cb = set(), set(), {}
    def add(self, covered, c1, cb):
        new = set(covered) - self.covered
        self.covered |= new; self.c1 |= new & set(c1); self.cb.update({k: v for k, v in cb.items() if k in new})
    def add_mac(self, path, chain):
        s = Source.__new__(Source); s.path, s.label, s.is_ipa, s.size = Path(path), Path(path).name, False, Path(path).stat().st_size
        files = s._index(); jobs = []
        for name in files:
            if name.endswith('_b.metal') and (j := name[:-6] + '.json') in files: jobs.append((str(path), name[:16], files[name], files[j]))
        if not jobs: raise MergeError(f'{path}: holds no .metal sources (give the mac-cache image, not the iOS one)')
        with open(path, 'rb') as f: f.seek(jobs[0][3][0]); c = json.loads(f.read(jobs[0][3][1])).get('chain')
        if c != chain: raise MergeError(f'{path}: chain {c}, not {chain}')
        say(f'making tables from {path}: {len(jobs):,} shaders')
        with multiprocessing.Pool() as pool: rows = pool.map(table_rows, jobs, chunksize=32)
        self.add({r[0] for r in rows}, {r[0] for r in rows if r[1]}, {r[0]: r[2] for r in rows if r[2]})
    def add_text(self, covered, c1, cb):
        lines = lambda b: [x for x in (b or b'').decode('utf-8').splitlines() if x and not x.startswith('#')]
        self.add(covered, {x.strip() for x in lines(c1)}, dict(x.split('\t', 1) for x in lines(cb)))
    def add_dir(self, d, chain):
        d = Path(d); info = json.loads((d / MERGE_INFO).read_text('utf-8'))
        if info['chain'] != chain: raise MergeError(f'{d}: chain {info["chain"]}, not {chain}')
        self.add_text(info['table_keys'], (d / TABLES[0]).read_bytes(), (d / TABLES[1]).read_bytes())
    def render(self, chain, digest, keys):   # for the shaders in keys → {file name: bytes}
        head = f'# chain b-{chain} inputs {digest} {now()}\n'
        # a shader never examined is listed: it gets its own 64 KiB of zeros, which is always right and only costs memory
        c1 = sorted((self.c1 & keys) | (keys - self.covered))
        return {TABLES[0]: (head + ''.join(k + '\n' for k in c1)).encode(),
                TABLES[1]: (head + '# shader key, then reg:bytes / s<reg> (cb_extent.py), joined by merge_shader_ipas.py\n' + ''.join(f'{k}\t{self.cb[k]}\n' for k in sorted(self.cb) if k in keys)).encode()}


# ---------------------------------------------------------------- the project

class Project:
    def __init__(self, a):
        self.engine, self.profile = Path(a.engine), Path(a.profile); os.environ['MERGE_ENGINE'] = str(self.engine)
        m = re.search(r'#define DMSH_CHAIN "([0-9a-f]{12})"', (self.engine / 'dm/gfx/nvn/dmsh_chain.h').read_text('utf-8'))
        if not m: raise MergeError('no DMSH_CHAIN in dmsh_chain.h')
        self.chain = m.group(1); self.game = self.profile.name
        self.map_bytes = (self.profile / 'shader_map.tsv').read_bytes()
        self.map = {c[3].lower() for line in self.map_bytes.decode('utf-8').splitlines() if len(c := line.split('\t')) > 4 and c[0].endswith('.bin')}   # as the batch launcher reads it
        self.batches = {p.stem: set(p.read_text('ascii').lower().split()) for p in sorted(Path(a.manifests).glob('batch-*.txt'))}
    def digest(self):   # dmsh_chain.py --inputs, for this profile folder
        engine_modules(); import game, dmsh_chain
        game.extra_dirs = lambda: [self.profile.parent]   # the engine splits DM_GAMES_DIR at ':', which cuts D:\ in two
        os.environ['DM_GAMES_FIRST'] = '1'; os.environ['DM_GAME'] = self.game
        g = game.load()
        if Path(g.table('shader_map.tsv')).resolve() != (self.profile / 'shader_map.tsv').resolve(): raise MergeError('the engine picked another profile folder')
        return dmsh_chain.inputs(g)
    def report(self, keys):
        for name, want in self.batches.items():
            if n := len(want & keys): say(f'  {name}: {n:,} / {len(want):,}{"  complete" if n == len(want) else ""}')
        say(f'  all: {len(self.map & keys):,} / {len(self.map):,} shaders of the game')


# ---------------------------------------------------------------- writing

def layout(files):   # {name: size} → ({name: offset}, index bytes, header): the bytes dm/tools/shader_lib.py write makes
    off, ents, pool = HEAD.size, {}, bytearray(); idx = bytearray(ENT.pack(1, len(files), 0, 0, 0, 0))
    for name in sorted(files):
        off += -off % ALIGN; ents[name] = off
        idx += ENT.pack(off, files[name], len(pool), len(name), 1, 0); pool += name.encode('ascii'); off += files[name]
    return ents, bytes(idx + pool), HEAD.pack(MAGIC, off, len(idx) + len(pool), len(files) + 1), off

def write_image(out, pick, extra, sources):
    """pick: {name: source number}. Each source is read once, front to back; every file is compared with the digest its check saw"""
    sizes = {n: sources[s].files[n][1] for n, s in pick.items()} | {n: len(b) for n, b in extra.items()}
    ents, idx, head, end = layout(sizes); readers = [s.open() for s in sources]; pos = out.write(head); t = time.time()
    try:
        for n, name in enumerate(sorted(sizes)):
            if name in extra: data = extra[name]
            else:
                s = pick[name]; data = readers[s][0].at(*sources[s].files[name])
                if hashlib.sha256(data).digest() != sources[s].digests[name]: raise MergeError(f'{sources[s].label}: {name} changed while merging')
            out.write(b'\0' * (ents[name] - pos)); out.write(data); pos = ents[name] + len(data)
            if time.time() - t > 15: t = time.time(); say(f'  {100 * n / len(sizes):.0f}%')
        out.write(idx)
    finally:
        for _, close in readers:
            for c in close: c.close()

def zip_digest(z, name):
    h = hashlib.sha256()
    with z.open(name) as f:
        while b := f.read(CHUNK): h.update(b)
    return h.digest()

def write_ipa(part, shell, chain, pick, extra, sources, dm, level):
    sizes = {n: sources[s].files[n][1] for n, s in pick.items()} | {n: len(b) for n, b in extra.items()}
    _, idx, _, end = layout(sizes); replaced = {f'{shell.app}dm/{n}' for n in dm} | {shell.entry}; kept = {}
    with zipfile.ZipFile(shell.path) as old, zipfile.ZipFile(part, 'w', allowZip64=True) as z:
        def fresh(name, like=None):
            i = zipfile.ZipInfo(name, like.date_time if like else time.localtime()[:6])
            i.compress_type = like.compress_type if like else zipfile.ZIP_DEFLATED
            i.external_attr = like.external_attr if like else 0o100644 << 16; i.create_system = 3; i._compresslevel = level
            return i
        for i in old.infolist():
            if i.filename in replaced: continue
            if i.is_dir(): z.writestr(fresh(i.filename, i), b''); kept[i.filename] = hashlib.sha256(b'').digest(); continue
            h = hashlib.sha256(); e = fresh(i.filename, i); e.file_size = i.file_size
            with old.open(i) as src, z.open(e, 'w') as dst:
                while data := src.read(CHUNK): h.update(data); dst.write(data)
            kept[i.filename] = h.digest()
        for n, data in dm.items(): z.writestr(fresh(f'{shell.app}dm/{n}'), data); kept[f'{shell.app}dm/{n}'] = hashlib.sha256(data).digest()
        i = fresh(f'{shell.app}msl/b-{chain}.img'); i.file_size = end + len(idx)   # the size decides whether the entry is zip64
        with z.open(i, 'w') as out: write_image(out, pick, extra, sources)
    return kept


# ---------------------------------------------------------------- commands

def cmd_check(a):
    p = Project(a); s = Source(a.source).scan(); p.report(s.keys)
    if s.chain != p.chain: say(f'[!] chain {s.chain}: the engine now expects {p.chain}. These shaders cannot be merged with current batches')
    for k in list(s.problems)[:10]: say(f'  [bad] {k}: {"; ".join(s.problems[k])}')
    if s.problems: raise MergeError(f'{len(s.problems)} incomplete shaders')
    say('OK: every shader in this file is whole')

def cmd_tables(a):
    p = Project(a); out = Path(a.out)
    if out.exists(): raise MergeError(f'{out} already exists')
    t = TableSet(); t.add_mac(a.mac, p.chain); out.mkdir(parents=True)
    for n, b in t.render(p.chain, 'none', t.covered).items(): (out / n).write_bytes(b)
    (out / MERGE_INFO).write_text(json.dumps({'chain': p.chain, 'table_keys': sorted(t.covered)}), 'utf-8')
    say(f'OK: tables of {len(t.covered):,} shaders ({len(t.c1):,} in c1_full, {len(t.cb):,} in cb_extent) in {out}')

def cmd_merge(a):
    p = Project(a); out = Path(a.out); to_ipa = out.suffix.lower() == '.ipa'
    if out.suffix.lower() not in ('.ipa', '.img'): raise MergeError('--out must end in .ipa or .img')
    side = Path(str(out) + '.tables')
    if out.exists() or (not to_ipa and side.exists()): raise MergeError(f'{out} (or its .tables folder) already exists; nothing is ever overwritten')
    if len({Path(s).resolve() for s in a.sources}) != len(a.sources): raise MergeError('the same source is given twice')
    sources = [Source(s) for s in a.sources]
    digest = p.digest(); tables = TableSet(); history = []

    # the app the shaders go into: the executable names the one chain it loads
    shell = None
    if to_ipa:
        shell = Source(a.shell) if a.shell else next((s for s in sources if s.is_ipa and s.chain == p.chain), None)
        if not shell or not shell.is_ipa: raise MergeError(f'no IPA with chain {p.chain} to put the shaders into: give one with --shell, or write an .img')
        with zipfile.ZipFile(shell.path) as z:
            names = z.namelist(); exe = shell.app + Path(shell.app).stem
            if exe not in names or p.chain.encode() not in z.read(exe): raise MergeError(f'{shell.label}: its app was compiled for another shader chain than {p.chain}, and would not load these shaders')
            if any('/_CodeSignature/' in n for n in names): say('[!] the app IPA is signed: the new IPA must be signed again')
        if hashlib.sha256(shell.member('shader_map.tsv') or b'').digest() != hashlib.sha256(p.map_bytes).digest(): raise MergeError(f'{shell.label}: its shader_map.tsv is not the profile\'s')

    for s in sources:
        if s.chain not in (None, p.chain): raise MergeError(f'{s.label}: chain {s.chain}, but the engine and the current batches are {p.chain}. Its shaders would never load; they must be compiled again')
        s.scan()
        if s.chain != p.chain: raise MergeError(f'{s.label}: chain {s.chain}, not {p.chain}')
        folder = Path(str(s.path) + '.tables'); raw = s.member(MERGE_INFO)
        if raw:
            info = json.loads(raw)
            if info.get('inputs') != digest: raise MergeError(f'{s.label}: built from profile inputs {info.get("inputs")}, the profile now gives {digest}')
            history += info.get('sources', []); tables.add_text(info['table_keys'], s.member(TABLES[0]), s.member(TABLES[1]))
        elif (folder / MERGE_INFO).is_file(): tables.add_dir(folder, p.chain)
    for d in a.tables: tables.add_dir(d, p.chain)
    for m in a.mac: tables.add_mac(m, p.chain)

    # one whole shader from one source
    owner = {}
    for n, s in enumerate(sources):
        for k in s.keys: owner.setdefault(k, n)
    broken = {k: v for s in sources for k, v in s.problems.items() if k not in owner}
    if broken:
        for k, v in list(broken.items())[:10]: say(f'  [bad] {k}: {"; ".join(v)}')
        raise MergeError(f'{len(broken)} shaders are incomplete in every source: compile them again first')
    keys = set(owner)
    if stray := keys - p.map: raise MergeError(f'{len(stray)} shaders are not in this game\'s shader map, such as {min(stray)}')
    for e in a.expect:
        if gone := set(Path(e).read_text('ascii').lower().split()) - keys: raise MergeError(f'{len(gone)} shaders of {Path(e).name} are in no source, such as {min(gone)}')
    pick = {}
    for n, s in enumerate(sources):
        for name in s.files:
            if (m := NAME.fullmatch(name)) and owner[m.group(1)] == n: pick[name] = n
    shared = sum(len(s.keys) for s in sources) - len(keys)
    differ = sum(1 for n, s in enumerate(sources) for k in s.keys if owner[k] != n and s.digests[k + '_b.metallib'] != sources[owner[k]].digests[k + '_b.metallib'])
    compilers = set().union(*(s.compilers for s in sources))
    say(f'\nmerged set: {len(keys):,} shaders, {len(pick):,} files; {shared:,} shaders were in more than one source' + (f' ({differ} compiled differently: the first source\'s are used)' if differ else ''))
    p.report(keys)
    if len(compilers) > 1: say(f'[!] the sources were compiled by {len(compilers)} different Metal compilers')
    if n := len(keys - tables.covered): say(f'[!] no tables for {n:,} shaders (give their batch\'s --mac or --tables): they work, but each takes more memory')

    complete = keys == p.map
    extra = {STAMP: f'# the game and the profile inputs this library was built from (dm/gfx/tools/dmsh_chain.py inputs)\ngame\t{p.game}\ninputs\t{digest}\n'.encode()} if complete else {}
    say('COMPLETE: every shader of the game is here; the full-library stamp is added' if complete else f'PARTIAL: {len(p.map - keys):,} shaders still to come, so no full-library stamp')
    dm = tables.render(p.chain, digest if complete else 'none', keys)
    dm[MERGE_INFO] = json.dumps({'chain': p.chain, 'inputs': digest, 'complete': complete, 'shaders': len(keys), 'table_keys': sorted(tables.covered & keys),
                                 'sources': history + [{'file': s.label, 'shaders': len(s.keys), 'merged': now()} for s in sources if not s.member(MERGE_INFO)]}).encode()

    raw = sum(sources[s].files[n][1] for n, s in pick.items()); need = int(raw * .75) + shell.path.stat().st_size - min(shell.size, shell.path.stat().st_size) + (200 << 20) if to_ipa else raw + (64 << 20)
    out.parent.mkdir(parents=True, exist_ok=True); free = shutil.disk_usage(out.parent).free
    if free < need + (1 << 30): raise MergeError(f'not enough space: about {gb(need)} for the output plus 1 GB spare, {gb(free)} free')
    if a.dry_run: say(f'dry run: would write about {gb(need)} to {out}'); return

    part = Path(str(out) + '.part')
    if part.exists(): raise MergeError(f'{part} is left from a stopped merge; delete it first')
    try:
        say(f'\nwriting {out.name}')
        if to_ipa: kept = write_ipa(part, shell, p.chain, pick, extra, sources, dm, a.level)
        else:
            with open(part, 'wb') as f: write_image(f, pick, extra, sources)
        say('reading the new file back')
        new = Source(part); new.chain = p.chain; new.scan()
        want = {n: sources[s].digests[n] for n, s in pick.items()} | {n: hashlib.sha256(b).digest() for n, b in extra.items()}
        if new.problems or new.keys != keys or new.digests != want: raise MergeError('the new file does not match its sources')
        if to_ipa:
            with zipfile.ZipFile(part) as z:
                if set(z.namelist()) != set(kept) | {new.entry} or any(zip_digest(z, n) != d for n, d in kept.items()): raise MergeError('the new IPA\'s app files do not match')
        if not to_ipa:
            side.mkdir()
            for n, b in dm.items(): (side / n).write_bytes(b)
        os.rename(part, out)   # fails rather than overwrites, on Windows
    except BaseException:
        if part.exists(): part.unlink()
        raise
    say(f'\nOK: {out} ({gb(out.stat().st_size)}), {len(keys):,} whole shaders, every file verified byte for byte')
    for s in sources: say(f'  {s.label}: all {len(s.keys):,} of its shaders are in it')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--engine', default=ENGINE); ap.add_argument('--profile', default=PROFILE); ap.add_argument('--manifests', default=MANIFESTS)
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('check'); c.add_argument('source'); c.set_defaults(run=cmd_check)
    c = sub.add_parser('tables'); c.add_argument('mac'); c.add_argument('--out', required=True); c.set_defaults(run=cmd_tables)
    c = sub.add_parser('merge'); c.add_argument('sources', nargs='+'); c.add_argument('--out', required=True); c.add_argument('--shell')
    c.add_argument('--mac', action='append', default=[]); c.add_argument('--tables', action='append', default=[]); c.add_argument('--expect', action='append', default=[])
    c.add_argument('--level', type=int, default=6); c.add_argument('--dry-run', action='store_true'); c.set_defaults(run=cmd_merge)
    a = ap.parse_args()
    for s in (sys.stdout, sys.stderr): s.reconfigure(encoding='utf-8', errors='replace')
    try: a.run(a)
    except (MergeError, OSError, zipfile.BadZipFile) as e: sys.exit(f'[FAILED] {e}')

if __name__ == '__main__':
    main()
