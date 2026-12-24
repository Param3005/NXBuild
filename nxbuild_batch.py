#!/usr/bin/env python3
"""NXBuild batch engine: build a game's shaders in even batches on a small PC, check every batch, and keep them as ONE packed
shader file for the phone. Made from the tools that built all 131,426 shaders of a large Switch 2 game on a 7 GB PC.

  py -3.12 nxbuild_batch.py init   <project folder> --game <title id> --package <shader\\pkg> [--profile <profile folder>]
  py -3.12 nxbuild_batch.py plan   <project folder>              the batch lists (up to 10,000 shaders: one batch; else even batches of at most 9,400)
  py -3.12 nxbuild_batch.py status <project folder>
  py -3.12 nxbuild_batch.py run    <project folder> [--batch N] [--until N]   build, check and add the next batch(es), one at a time
  py -3.12 nxbuild_batch.py start  <project folder> [--batch N] [--until N]   the same in its own minimized window (survives closing VS Code)
            --ask: after each batch it waits; answer with `continue <project>` or `stop <project>`
            --until N: run up to batch N, then stop (go on later with run / start)
  py -3.12 nxbuild_batch.py stop   <project folder>              a running batch finishes, the next one does not start
  py -3.12 nxbuild_batch.py verify <project folder>              read the whole shader file back
  py -3.12 nxbuild_batch.py ipa    <project folder> --work <NS Port Builder work folder> --out <app.ipa> [--romfs auto|bundle|separate]   auto: game files up to 1 GB inside, else separate
  py -3.12 nxbuild_batch.py share  <project folder> [--host IP]  a download link for the phone (only that file)

A batch, in order (each step is skipped on a rerun when it already succeeded, so `run` resumes after a crash or a closed window):
  1. build    dmsh_build.py with the batch's explicit keys (and their pixel partners) into the batch's own empty folders; plain UTF-8 log
  2. retry    shaders that failed (out of memory and the like) are built once more in a folder of their own
  3. check    Apple's validator on every Metal library, the c1 / uniform tables, packing (every file unpacked again and compared),
              every file against the audit, every key of the batch list, 300 random shaders compiled again
  4. delete   the batch's build folders, only if everything passed
  5. add      the batch to <project>\\shaders\\b-<chain>.img; after the last batch the full-library stamp
Nothing is overwritten; nothing of another batch is touched. Never two batches at once (RAM).
"""
import argparse, ctypes, json, math, os, re, runpy, shutil, subprocess, sys, threading, time
from pathlib import Path
sys.dont_write_bytecode = True
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'

HERE = Path(__file__).resolve().parent; TOOLS = HERE / 'tools'
SINGLE_LIMIT, MAX_BATCH = 10_000, 9_400   # the user's rule (Build-Workshop.md 17): up to 10,000 in one build; else batches of at most 9,400
KEY = re.compile(r'^[0-9a-f]{16}$'); MARKER = b'BTCDBTCD'
sys.path.insert(0, str(HERE)); import nxb_paths as NP   # where the tools are: nothing of a particular PC in the code (nxb_paths.py)
DEFAULTS = {'engine': str(NP.engine() or ''), 'XLATE': str(NP.xlate() or ''), 'SPIRV_CROSS': str(NP.spirv_cross() or ''),
            'DM_METAL_EXE': str(NP.metal() or ''), 'DM_METALLIB_EXE': str(NP.metallib() or ''), 'DM_IOS_SDK': str(NP.ios_sdk() or '')}
TOOL_VARS = ('XLATE', 'SPIRV_CROSS', 'DM_METAL_EXE', 'DM_METALLIB_EXE', 'DM_IOS_SDK')


def say(text=''): print(text, flush=True)
def die(text): raise SystemExit(f'[FAILED] {text}')
def free_gb(p): return shutil.disk_usage(Path(p).anchor)[2] / 1e9
def stamp(): return time.strftime('%Y-%m-%d %H:%M:%S')


# ---------------------------------------------------------------- the project

class Project:
    def __init__(self, folder):
        self.dir = Path(folder).resolve(); f = self.dir / 'project.json'
        if not f.is_file(): die(f'{f} does not exist: run init first')
        self.cfg = json.loads(f.read_text('utf-8'))
        self.game = self.cfg['game']; self.engine = Path(self.cfg['engine'])
        self.profile = Path(self.cfg['profile']); self.package = Path(self.cfg['package'])
        m = re.search(r'#define DMSH_CHAIN "([0-9a-f]{12})"', (self.engine / 'dm/gfx/nvn/dmsh_chain.h').read_text('utf-8'))
        if not m: die('no DMSH_CHAIN in dmsh_chain.h')
        self.chain = m.group(1); self.img = f'b-{self.chain}.img'
        self.lists = self.dir / 'batches'; self.final = self.dir / 'shaders' / self.img
    def batch_dir(self, n): return self.dir / f'batch-{n:02d}'
    def batch_list(self, n): return self.lists / f'batch-{n:02d}.txt'
    def plan(self):
        f = self.lists / 'plan.json'
        if not f.is_file(): die('no plan yet: run plan first')
        return json.loads(f.read_text('utf-8'))
    def env(self):   # what the tools and the builder read
        e = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1', DM_GAME=self.game,
                 NXB_ENGINE=str(self.engine), NXB_PROFILE=str(self.profile), NXB_MANIFESTS=str(self.lists), MERGE_ENGINE=str(self.engine))
        for v in TOOL_VARS: e[v] = self.cfg.get(v, DEFAULTS[v])
        for v in ('DMSH_PREFILL', 'DM_GAMES_DIR', 'DM_GAMES_FIRST', 'DM_ROOT', 'GAME'): e.pop(v, None)
        if self.profile.parent.resolve() != (self.engine / 'dm/games').resolve():   # a profile of its own (a provisional one, as NS Port Builder writes it): taken first
            e.update(DM_GAMES_DIR=str(self.profile.parent), DM_GAMES_FIRST='1')   # game.py splits this at ':', so the project must be on the same drive (its cwd)
        return e
    def tool(self, name, *args):   # a tools\ script with the project's paths
        return [sys.executable, '-B', str(TOOLS / name), *map(str, args)]
    def pack_args(self): return ['--engine', self.engine, '--profile', self.profile, '--manifests', self.lists, '--workers', 4]


def shader_map(profile):   # key -> package file, in the map's own order (as the Pokopia allocation)
    keys = {}
    for line in (Path(profile) / 'shader_map.tsv').read_text('utf-8').splitlines():
        c = line.split('\t')
        if len(c) > 4 and c[0].endswith('.bin'):
            k = c[3].lower()
            if not KEY.fullmatch(k): die(f'bad key in shader_map.tsv: {c[3]!r}')
            keys.setdefault(k, c[0])
    if not keys: die(f'{profile}\\shader_map.tsv lists no shaders')
    return keys


def pairs(profile, package):   # vertex -> pixel partners the builder needs with it (the launcher's rule)
    out = {}
    for f in (Path(profile) / 'shader_pairs.tsv', Path(profile) / 'pso_pairs.tsv', Path(package).parent / 'pso_pairs.tsv'):
        if f.name == 'pso_pairs.tsv' and f.parent != Path(profile) and (Path(profile) / 'pso_pairs.tsv').is_file(): continue
        if not f.is_file():
            if f.name == 'shader_pairs.tsv': die(f'{f} is missing')
            continue
        for line in f.read_text('utf-8').splitlines():
            s = line.split()
            if len(s) == 2 and not line.startswith('#'): out.setdefault(s[0].lower(), set()).add(s[1].lower())
    return out


# ---------------------------------------------------------------- init / plan / status

def cmd_init(a):
    d = Path(a.project).resolve(); f = d / 'project.json'
    if f.exists(): die(f'{f} exists; nothing is overwritten')
    engine = Path(a.engine or DEFAULTS['engine']); game = a.game.upper()
    profile = Path(a.profile) if a.profile else engine / 'dm/games' / game
    package = Path(a.package)
    for p, what in ((profile / 'shader_map.tsv', 'the profile\'s shader_map.tsv'), (package, 'the shader package folder (shader\\pkg)')):
        if not p.exists(): die(f'{what} not found: {p}')
    d.mkdir(parents=True, exist_ok=True)
    cfg = {'game': game, 'engine': str(engine), 'profile': str(profile), 'package': str(package), 'created': stamp()}
    f.write_text(json.dumps(cfg, indent=2), 'utf-8')
    say(f'OK: {f}\n  game {game}, {len(shader_map(profile)):,} shaders in its shader map\n  next: py -3.12 nxbuild_batch.py plan "{d}"')


def split(n, total):   # n even parts in order: the first total % n get one more
    q, r = divmod(total, n); return [q + (i < r) for i in range(n)]


def cmd_plan(a):
    p = Project(a.project); keys = list(shader_map(p.profile))
    if p.lists.exists() and any(p.lists.iterdir()): die(f'{p.lists} already holds a plan; nothing is overwritten')
    n = 1 if len(keys) <= SINGLE_LIMIT else math.ceil(len(keys) / MAX_BATCH)
    sizes = split(n, len(keys)); p.lists.mkdir(parents=True, exist_ok=True); at = 0
    for i, s in enumerate(sizes, 1):
        p.batch_list(i).write_text('\n'.join(keys[at:at + s]) + '\n', 'ascii'); at += s
    plan = {'game': p.game, 'chain': p.chain, 'shaders': len(keys), 'batches': n, 'sizes': sizes, 'made': stamp(),
            'rule': f'up to {SINGLE_LIMIT:,} shaders: one batch; else ceil(shaders / {MAX_BATCH:,}) even batches'}
    (p.lists / 'plan.json').write_text(json.dumps(plan, indent=2), 'utf-8')
    say(f'{len(keys):,} shaders: {n} batch{"es" * (n > 1)} of {min(sizes):,}' + (f'-{max(sizes):,}' if min(sizes) != max(sizes) else '') + f'\n  lists in {p.lists}')


def batch_state(p, n):
    """what is done for batch n: 'added' (in the shader file), 'checked' (packed-NN.img ready), 'built', or None"""
    b = p.batch_dir(n); st = b / 'state.json'
    return json.loads(st.read_text('utf-8')).get('done') if st.is_file() else None


def set_state(p, n, done):
    b = p.batch_dir(n); b.mkdir(parents=True, exist_ok=True)
    (b / 'state.json').write_text(json.dumps({'done': done, 'when': stamp()}), 'utf-8')


def cmd_status(a):
    p = Project(a.project); plan = p.plan()
    say(f'{p.game}: {plan["shaders"]:,} shaders, {plan["batches"]} batch(es), chain {p.chain}')
    for n in range(1, plan['batches'] + 1): say(f'  batch {n:02d} ({plan["sizes"][n - 1]:,}): {batch_state(p, n) or "not started"}')
    say(f'  shader file: {p.final} ' + (f'{p.final.stat().st_size:,} bytes' if p.final.is_file() else '(not yet)') + f'; free {free_gb(p.dir):.1f} GB')


# ---------------------------------------------------------------- one build (run in a child process; its output is the log)

def windows_pread():   # os.pread for the builder on Windows
    if os.name != 'nt' or hasattr(os, 'pread'): return
    lock = threading.Lock()
    def pread(fd, count, offset):
        with lock:
            cur = os.lseek(fd, 0, os.SEEK_CUR)
            try:
                os.lseek(fd, offset, os.SEEK_SET); out = bytearray()
                while len(out) < count:
                    c = os.read(fd, min(count - len(out), 8 << 20))
                    if not c: break
                    out += c
                return bytes(out)
            finally: os.lseek(fd, cur, os.SEEK_SET)
    os.pread = pread
    real = os.open
    def bopen(path, flags, *a, **k):
        if str(path).lower().endswith('.bin'): flags |= getattr(os, 'O_BINARY', 0)
        return real(path, flags, *a, **k)
    os.open = bopen


def tool_errors(dmsh_chain):   # the launcher's checks: the translator built from this source, the pinned SPIRV-Cross, the locked Metal compiler
    errs = [f'{v} not found: {os.environ.get(v)}' for v in TOOL_VARS if not Path(os.environ.get(v, '')).exists()]
    if errs: return errs
    r = subprocess.run([os.environ['XLATE'], '--source-sha'], capture_output=True, text=True)
    if r.returncode or r.stdout.strip() != dmsh_chain.xlate_source_sha(): errs.append(f'translator fingerprint {r.stdout.strip()} / {dmsh_chain.xlate_source_sha()}')
    r = subprocess.run([os.environ['SPIRV_CROSS'], '--revision'], capture_output=True, text=True)
    if 'vulkan-sdk-1.4.363.0' not in r.stdout + r.stderr: errs.append('SPIRV-Cross is not the pinned revision')
    r = subprocess.run([os.environ['DM_METAL_EXE'], '--version'], capture_output=True, text=True)
    ver = (r.stdout.splitlines() or ['missing'])[0]
    lock = dict(l.rstrip('\n').split('\t', 1) for l in open(dmsh_chain.LOCK, encoding='utf-8') if '\t' in l and not l.startswith('#'))
    if ver not in (lock.get('metal_iphoneos'), 'Apple metal version 32023.850 (metalfe-custom-windows)'): errs.append(f'Metal compiler {ver}, lock {lock.get("metal_iphoneos")}')
    return errs


def package_records(package, name, cache={}):
    if name not in cache:
        import mmap
        f = Path(package) / name; s = set()
        if not f.is_file(): die(f'{f} is missing')
        if f.stat().st_size:
            with open(f, 'rb') as h, mmap.mmap(h.fileno(), 0, access=mmap.ACCESS_READ) as d:
                s = {d[m.start() + 8:m.start() + 16].hex() for m in re.finditer(MARKER, d)}
        cache[name] = s
    return cache[name]


def child_build(a):
    """the build of one key list, in this process: checks, then dmsh_build.py through runpy (the launcher's way)"""
    p = Project(a.project); keys = [k for k in Path(a.keys).read_text('ascii').lower().split()]
    where = shader_map(p.profile); pr = pairs(p.profile, p.package)
    if not keys or any(not KEY.fullmatch(k) for k in keys) or len(set(keys)) != len(keys): die(f'{a.keys}: empty, invalid or repeated keys')
    if gone := [k for k in keys if k not in where]: die(f'{len(gone)} keys are not in shader_map.tsv, such as {gone[:3]}')
    sel = sorted(set(keys) | {x for k in keys for x in pr.get(k, ()) if x in where})
    if miss := [k for k in sel if k not in package_records(p.package, where[k])]: die(f'{len(miss)} keys have no package record, such as {miss[:3]}')
    say(f'PREFLIGHT: {len(keys):,} keys, {len(sel) - len(keys)} partners added, {len(sel):,} to build; {len(where):,} in the map')
    tools = p.engine / 'dm/gfx/tools'; sys.path.insert(0, str(tools))
    import dmsh_chain, tool_lock
    if errs := tool_errors(dmsh_chain):
        for e in errs: say(f'[ERROR] {e}')
        die('tool check failed: build not started')
    def check():
        if e := tool_errors(dmsh_chain): raise RuntimeError('; '.join(e))
    tool_lock.check_tools = check; windows_pread()
    os.environ.update(DMSH_TARGETS='ios', DMSH_PROCS='0')
    say(f'TOOLS: PASS\nbuilding {len(sel):,} shaders (explicit keys, never a keyless full build) into {os.environ["IOSOUT"]}')
    sys.argv = [str(tools / 'dmsh_build.py'), str(p.package), os.environ['DMSH_OUT'], *sel]
    runpy.run_path(sys.argv[0], run_name='__main__')


def keep_awake(on):   # the system, not the display, stays on while a batch runs
    if os.name == 'nt': ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)


def build(p, n, keys_file, folder, log):
    """one build into folder (its own empty ios-output, mac-cache, cas, work) -> the summary line's numbers, or None"""
    for x in ('ios-output', 'mac-cache', 'cas', 'work', 'logs'): (folder / x).mkdir(parents=True, exist_ok=True)
    if any(any((folder / x).iterdir()) for x in ('ios-output', 'mac-cache', 'cas')): die(f'{folder} already holds build output; nothing is overwritten')
    env = p.env(); env.update(DMSH_OUT=str(folder / 'mac-cache'), IOSOUT=str(folder / 'ios-output'), DMSH_CAS=str(folder / 'cas' / 'cas.db'), WORK=str(folder / 'work'))
    t0 = time.time()
    with open(log, 'w', encoding='utf-8') as f: f.write(f'started {stamp()}; free {free_gb(folder):.1f} GB\n')
    keep_awake(True)
    try:
        with open(log, 'a', encoding='utf-8') as f:   # a plain file: compiler warnings are lines of the log, never errors of a shell (PowerShell 5.1 + Stop ended a build at the first one)
            rc = subprocess.run([sys.executable, '-B', str(Path(__file__)), '_build', str(p.dir), str(keys_file)], stdout=f, stderr=subprocess.STDOUT, env=env, cwd=str(p.dir)).returncode
    finally: keep_awake(False)
    with open(log, 'a', encoding='utf-8') as f: f.write(f'finished {stamp()} after {(time.time() - t0) / 60:.0f} min, exit {rc}; free {free_gb(folder):.1f} GB\n')
    text = Path(log).read_text('utf-8', 'replace')
    m = re.search(r'^shaders (\d+): ok (\d+)', text, re.M)
    say(f'  build of {folder.name}: exit {rc}, ' + (m.group(0) if m else 'no summary line'))
    return (rc, int(m.group(1)), int(m.group(2))) if m else (rc, 0, 0)


def whole_keys(img):   # keys whose files are all in the image (merge_shader_ipas's own rule: Source.scan)
    if not Path(img).is_file(): return set()
    sys.path.insert(0, str(TOOLS)); import merge_shader_ipas as M
    return set(M.Source(img).scan().keys)


# ---------------------------------------------------------------- one batch: build, retry, check, delete, add

def run_batch(p, n, plan):
    nn = f'{n:02d}'; b = p.batch_dir(n); lst = p.batch_list(n); total = plan['batches']; done = batch_state(p, n)
    packed = b / f'packed-{nn}.img'; logs = b / 'logs'
    say(f'\n=== batch {nn} of {total:02d} ({plan["sizes"][n - 1]:,} shaders) {stamp()}: ' + (done or 'starting'))
    if done == 'added': return
    want = set(lst.read_text('ascii').split())
    parts = [('', b)]; retry = b / 'retry'
    if not done:
        if free_gb(p.dir) < 15: die(f'{free_gb(p.dir):.1f} GB free: a batch needs about 15 GB')
        rc, tried, ok = build(p, n, lst, b, logs / 'build.log')
        if rc or not tried: die(f'batch {nn}: the build ended with exit {rc} (see {logs / "build.log"}); fix the cause, delete {b} and run again')
        missing = sorted(want - whole_keys(b / 'ios-output' / p.img))
        if missing:   # the Pokopia Batch 4 case: a few shaders failed (out of memory); built once more on their own
            say(f'  {len(missing)} shaders are not whole: building them again in {retry}')
            (b / 'retry-keys.txt').write_text('\n'.join(missing) + '\n', 'ascii')
            build(p, n, b / 'retry-keys.txt', retry, retry / 'logs' / 'build.log')
            still = sorted(set(missing) - whole_keys(retry / 'ios-output' / p.img))
            if still: die(f'{len(still)} shaders failed twice, such as {still[:3]} (see the logs); nothing was deleted')
            parts.append(('-retry', retry))
        set_state(p, n, 'built')
    elif (b / 'retry-keys.txt').is_file(): parts.append(('-retry', retry))
    if batch_state(p, n) == 'built': check_batch(p, n, parts, want, packed, logs); set_state(p, n, 'checked')
    add_batch(p, n, total, packed, logs); set_state(p, n, 'added')


def check_batch(p, n, parts, want, packed, logs):
    env = p.env(); nn = f'{n:02d}'; t0 = time.time(); retry_keys = set()
    if len(parts) > 1: retry_keys = set((p.batch_dir(n) / 'retry-keys.txt').read_text('ascii').split())
    def start(name, out, cmd):
        log = logs / f'check-{name}.log'
        if not name.startswith('verify') and log.is_file() and re.search(r'^(OK: |\d[\d,]* validated, 0 failed)', log.read_text('utf-8', 'replace'), re.M) and Path(out).exists():
            say(f'  {name}: already done'); return name, None
        return name, subprocess.Popen(cmd, stdout=open(log, 'w', encoding='utf-8'), stderr=subprocess.STDOUT, env=env, cwd=str(p.dir))
    def wait(jobs):
        bad = []
        for name, proc in jobs:
            if proc is None: continue
            rc = proc.wait(); text = (logs / f'check-{name}.log').read_text('utf-8', 'replace')
            say(f'  {name}: {"ok" if not rc else f"FAILED ({rc})"}  ' + (text.strip().splitlines() or [''])[-1][:160])
            if rc or re.search(r'^FAIL ', text, re.M): bad.append(name)
        if bad: die(f'batch {nn}: {", ".join(bad)} failed (see {logs}); nothing was deleted')
    step1, step2, pieces = [], [], []
    for sfx, d in parts:
        ios, mac = d / 'ios-output' / p.img, d / 'mac-cache' / p.img
        audit = d / 'metallib-audit' / 'results.csv'; audit.parent.mkdir(exist_ok=True)
        keys = (want - retry_keys) if not sfx else retry_keys
        kf = logs / f'keys{sfx or "-main"}.txt'; kf.write_text('\n'.join(sorted(keys)) + '\n', 'ascii')
        piece = packed if len(parts) == 1 else p.batch_dir(n) / f'packed{sfx or "-main"}.img'; pieces.append(piece)
        tables = p.dir / 'tables' / f'batch-{nn}{sfx}'; tables.parent.mkdir(exist_ok=True)
        step1 += [start(f'audit{sfx}', audit, p.tool('audit_metallibs.py', ios, '--out', audit, '--workers', 4)),
                  start(f'tables{sfx}', tables, p.tool('merge_shader_ipas.py', '--engine', p.engine, '--profile', p.profile, '--manifests', p.lists, 'tables', mac, '--out', tables)),
                  start(f'pack{sfx}', piece, p.tool('pack_shaders.py', *p.pack_args(), 'pack', ios, '--out', piece, '--expect', kf))]
        step2.append((f'verify{sfx}', None, p.tool('verify_batch_ipa.py', ios, ios, kf, '--audit', audit, '--mac', mac, '--sample', 300 if not sfx else len(keys))))
    wait(step1); wait([start(*j) for j in step2])   # the verify reads the audit, so it starts after it
    if len(parts) > 1: wait([start('join', packed, p.tool('pack_shaders.py', *p.pack_args(), 'join', *pieces, '--out', packed, '--expect', p.batch_list(n)))])
    say(f'  ALL CHECKS PASSED for batch {nn} in {(time.time() - t0) / 60:.0f} min: {packed}')
    for sfx, d in parts:
        for x in ('ios-output', 'mac-cache', 'cas', 'work'):
            if (d / x).is_dir(): shutil.rmtree(d / x); say(f'  deleted {d / x}')
    for piece in pieces:
        if piece != packed and piece.is_file(): piece.unlink()


def add_batch(p, n, total, packed, logs):
    """the batch into the one shader file: the first one starts it, later ones are appended in place (the whole file is read back), the last one adds the stamp"""
    if not packed.is_file():
        if p.final.is_file(): say(f'  add: already in {p.final.name}'); return
        die(f'{packed} is missing')
    p.final.parent.mkdir(exist_ok=True); last = n == total
    expects = [x for i in range(1, n + 1) for x in ('--expect', p.batch_list(i))]
    if not p.final.is_file(): cmd = p.tool('pack_shaders.py', *p.pack_args(), 'join', packed, '--out', p.final, *expects, *(['--stamp'] if last else []))
    else: cmd = p.tool('pack_shaders.py', *p.pack_args(), 'append', p.final, packed, *expects, *(['--stamp'] if last else []))
    with open(logs / 'add.log', 'w', encoding='utf-8') as f: rc = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=p.env(), cwd=str(p.dir)).returncode
    text = (logs / 'add.log').read_text('utf-8', 'replace'); say('  add: ' + ('ok' if not rc else f'FAILED ({rc})') + '\n' + '\n'.join('    ' + l for l in text.splitlines()[-3:]))
    if rc: die(f'adding batch {n:02d} failed: {packed.name} is kept, the shader file is as it was')
    packed.unlink(); say(f'  deleted {packed.name} (it is in {p.final})')


def cmd_run(a):
    p = Project(a.project); plan = p.plan(); total = plan['batches']
    lockf = p.dir / 'running.lock'
    if lockf.is_file():
        pid = lockf.read_text().strip()
        alive = subprocess.run(['tasklist', '/FI', f'PID eq {pid}'], capture_output=True, text=True).stdout.count(pid) > 0 if os.name == 'nt' else False
        if alive: die(f'another run (process {pid}) is working on this project: never two batches at once')
    lockf.write_text(str(os.getpid()))
    try:
        todo = [a.batch] if a.batch else [n for n in range(1, total + 1) if batch_state(p, n) != 'added']
        if a.batch and any(batch_state(p, i) != 'added' for i in range(1, a.batch)): die('earlier batches are not added yet: they go in order')
        if a.until: todo = [n for n in todo if n <= a.until]
        ctl = p.dir / 'control.txt'; ctl.unlink(missing_ok=True)
        for i, n in enumerate(todo):
            run_batch(p, n, plan)
            if i == len(todo) - 1: break
            if ctl.is_file() and ctl.read_text().strip() == 'stop':   # `stop` during a batch: this batch finishes, the next does not start
                ctl.unlink(); say(f'\n{stamp()}: stopped as asked after batch {n:02d}'); break
            if a.ask:   # ask between batches: wait for `continue` or `stop` (the app's buttons write the same file)
                say(f'\n{stamp()}: batch {n:02d} done. WAITING: continue with batch {todo[i + 1]:02d}?  py -3.12 nxbuild_batch.py continue "{p.dir}"   or   ... stop "{p.dir}"')
                (p.dir / 'waiting.txt').write_text(f'{todo[i + 1]}\n')
                while not ctl.is_file(): time.sleep(5)
                answer = ctl.read_text().strip(); ctl.unlink(); (p.dir / 'waiting.txt').unlink(missing_ok=True)
                if answer != 'continue': say(f'{stamp()}: stopped as asked; run again later to go on'); break
                say(f'{stamp()}: continuing')
        left = [n for n in range(1, total + 1) if batch_state(p, n) != 'added']
        say(f'\n{stamp()}: ' + ('ALL BATCHES DONE: ' + str(p.final) if not left else f'paused; batches left: {", ".join(f"{n:02d}" for n in left)}'))
    finally: lockf.unlink(missing_ok=True)


def cmd_start(a):   # the same run in a minimized window of its own, with its output in run.log
    p = Project(a.project); log = p.dir / 'run.log'
    args = [sys.executable, '-B', str(Path(__file__)), 'run', str(p.dir)] + (['--batch', str(a.batch)] if a.batch else []) + (['--until', str(a.until)] if a.until else []) + (['--ask'] if a.ask else [])
    si = subprocess.STARTUPINFO(); si.dwFlags |= subprocess.STARTF_USESHOWWINDOW; si.wShowWindow = 7   # minimized, not active
    with open(log, 'a', encoding='utf-8') as f:
        proc = subprocess.Popen(args, stdout=f, stderr=subprocess.STDOUT, cwd=str(p.dir), creationflags=subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP, startupinfo=si)
    say(f'started (process {proc.pid}); watch it with:\n  Get-Content "{log}" -Wait -Tail 20')


def cmd_verify(a):
    p = Project(a.project); plan = p.plan()
    expects = [x for i in range(1, plan['batches'] + 1) if batch_state(p, i) == 'added' for x in ('--expect', p.batch_list(i))]
    sys.exit(subprocess.run(p.tool('pack_shaders.py', *p.pack_args(), 'verify', p.final, *expects), env=p.env()).returncode)


def cmd_share(a):
    p = Project(a.project)
    host = a.host or next((l.split(':')[-1].strip() for l in subprocess.run(['ipconfig'], capture_output=True, text=True).stdout.splitlines() if 'IPv4' in l), None)
    if not host: die('no network address found: give --host')
    say(f'on the phone (same Wi-Fi): http://{host}:{a.port}/   Ctrl+C stops it')
    sys.exit(subprocess.run([sys.executable, '-B', str(TOOLS / 'share_to_phone.py'), str(p.final), host, str(a.port)]).returncode)


def cmd_ipa(a):   # the IPA, with NS Port Builder's Python and packager (tools\make_ipa.py)
    p = Project(a.project); py = NP.nspb_python()
    if not py or not py.is_file(): die(f'NS Port Builder\'s Python not found: {py} (set nspb_python in {NP.NXB_HOME / "paths.json"})')
    log = p.dir / 'ipa.log'; say(f'building {a.out}; log {log}')
    with open(log, 'w', encoding='utf-8') as f:
        rc = subprocess.run([str(py), '-B', str(TOOLS / 'make_ipa.py'), str(p.dir), a.work, a.out, '--romfs', a.romfs] + (['--version', a.version] if a.version else []) + (['--small'] if a.small else []) + (['--name', a.name] if a.name else []),
                            stdout=f, stderr=subprocess.STDOUT).returncode
    say('\n'.join(log.read_text('utf-8', 'replace').splitlines()[-4:]))
    sys.exit(rc)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('init'); c.add_argument('project'); c.add_argument('--game', required=True); c.add_argument('--package', required=True)
    c.add_argument('--profile'); c.add_argument('--engine'); c.set_defaults(run=cmd_init)
    for name, fn in (('plan', cmd_plan), ('status', cmd_status), ('verify', cmd_verify)):
        c = sub.add_parser(name); c.add_argument('project'); c.set_defaults(run=fn)
    for name, fn in (('run', cmd_run), ('start', cmd_start)):
        c = sub.add_parser(name); c.add_argument('project'); c.add_argument('--batch', type=int); c.add_argument('--until', type=int)
        c.add_argument('--ask', action='store_true', help='after each batch wait for `continue` or `stop`'); c.set_defaults(run=fn)
    for name in ('continue', 'stop'):   # answers a waiting run, or (stop) asks a running one to stop after its current batch
        c = sub.add_parser(name); c.add_argument('project')
        c.set_defaults(run=lambda a, w=name: (Project(a.project).dir.joinpath('control.txt').write_text(w), say(f'{w}: sent')))
    c = sub.add_parser('share'); c.add_argument('project'); c.add_argument('--host'); c.add_argument('--port', type=int, default=8000); c.set_defaults(run=cmd_share)
    c = sub.add_parser('ipa'); c.add_argument('project'); c.add_argument('--work', required=True, help='NS Port Builder\'s work folder (extract, patched_v*)')
    c.add_argument('--out', required=True); c.add_argument('--romfs', choices=('auto', 'bundle', 'separate'), default='auto'); c.add_argument('--small', action='store_true', help='the small IPA (automatic above 10,000 shaders)'); c.add_argument('--version'); c.add_argument('--name'); c.set_defaults(run=cmd_ipa)
    c = sub.add_parser('_build'); c.add_argument('project'); c.add_argument('keys'); c.set_defaults(run=child_build)
    a = ap.parse_args(); a.run(a)


if __name__ == '__main__':
    main()
