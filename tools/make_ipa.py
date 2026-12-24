#!/usr/bin/env python3
"""The IPA for an NXBuild project: NS Port Builder's own packager (frontend-qt nspb_qt.win.build_app) with the engine's shader file
and the c1_full / cb_extent tables merged from every batch. Run with NS Port Builder's Python (its shim environment):

  "<NS Port Builder>\\venv\\Scripts\\python.exe" make_ipa.py <project folder> <NS Port Builder work folder> <out.ipa>
        [--romfs auto|bundle|separate] [--name NAME] [--version V] [--bundle-id ID] [--fps 0|1] [--small]

The work folder is the one NS Port Builder's driver left (--work-dir, --keep-extracted): extract\\v<N>, patched_v<N>.
--small: the IPA without the shader file, which then goes to the phone's Documents/games/<id>/msl/ (Pokopia's way, for a large file).
Nothing is overwritten: the output must not exist.
"""
import argparse, json, os, re, shutil, sys
from pathlib import Path
sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
# the APP is built from NX2Apple-packed: the same engine plus the reader of packed shader files (dm/gfx/nvn/msl_group.h).
# NX2Apple-latest's app passes the packed groups to Metal unchanged: every shader fails with "Invalid library file" (Townscaper, 24 Dec).
sys.path.insert(0, str(HERE.parent)); import nxb_paths as NP
APP_REPO = NP.app_repo() or Path('NX2Apple-packed')
FRONTEND = APP_REPO / 'frontend-qt'; APP_ENGINE = APP_REPO / 'engine'


def die(t): raise SystemExit(f'[FAILED] {t}')
ROMFS_LIMIT = 1_000_000_000   # game files up to 1 GB inside the IPA (user, 24 Dec)
SHADER_LIMIT = 10_000          # up to 10,000 shaders inside the IPA; more: a small IPA + the shader file in Documents (user, 23 Dec)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('project'); ap.add_argument('work'); ap.add_argument('out')
    ap.add_argument('--romfs', choices=('auto', 'bundle', 'separate'), default='auto'); ap.add_argument('--name'); ap.add_argument('--version')
    ap.add_argument('--bundle-id'); ap.add_argument('--fps', default='1'); ap.add_argument('--small', action='store_true')
    ap.add_argument('--bc-cpu', choices=('on', 'keep'), default='on', help='on: decode BC textures on the CPU (needed below A17 Pro / M1); keep: the profile\'s own setting')
    a = ap.parse_args()
    proj = Path(a.project).resolve(); work = Path(a.work).resolve(); out = Path(a.out).resolve()
    cfg = json.loads((proj / 'project.json').read_text('utf-8')); game = cfg['game']; engine = Path(cfg['engine'])
    os.environ.update(NXB_ENGINE=str(engine), NXB_PROFILE=cfg['profile'], NXB_MANIFESTS=str(proj / 'batches'), MERGE_ENGINE=str(engine))
    import merge_shader_ipas as M, pack_shaders as P
    if out.exists(): die(f'{out} exists; nothing is overwritten')
    chain = re.search(r'#define DMSH_CHAIN "([0-9a-f]{12})"', (engine / 'dm/gfx/nvn/dmsh_chain.h').read_text('utf-8')).group(1)
    app_chain = re.search(r'#define DMSH_CHAIN "([0-9a-f]{12})"', (APP_ENGINE / 'dm/gfx/nvn/dmsh_chain.h').read_text('utf-8')).group(1)
    if app_chain != chain: die(f'the app engine {APP_ENGINE} has chain {app_chain}, the shaders {chain}: they must match')
    if not (APP_ENGINE / 'dm/gfx/nvn/msl_group.h').is_file(): die(f'{APP_ENGINE} has no packed shader reader (msl_group.h)')
    shaders = proj / 'shaders' / f'b-{chain}.img'
    if not shaders.is_file(): die(f'no shader file {shaders}: run the batches first')

    # the shader file: every shader and its stamp (the stamp names the profile inputs the tables must name too)
    pk = P.Packed(shaders); keys = set(pk.groups)
    if M.STAMP not in pk.plain: die(f'{shaders} has no stamp: not every batch is in it')
    with open(shaders, 'rb') as f: o, s = pk.plain[M.STAMP]; f.seek(o); stamp = dict(l.split('\t') for l in f.read(s).decode().splitlines() if '\t' in l)
    if stamp.get('game') != game: die(f'the shader file is for game {stamp.get("game")}, not {game}')
    print(f'shader file: {len(keys):,} shaders, stamp inputs {stamp["inputs"]}', flush=True)
    if len(keys) > SHADER_LIMIT and not a.small:
        a.small = True; print(f'{len(keys):,} shaders (more than {SHADER_LIMIT:,}): the small IPA; the shader file goes to the phone on its own', flush=True)
    if a.small and a.romfs == 'bundle': die('a small IPA needs the game files separate too: the app reads Documents/games/<id>/msl only when its romfs.img is in that folder')
    if a.small: a.romfs = 'separate'

    # the tables from every batch, headed with that stamp
    t = M.TableSet()
    for d in sorted((proj / 'tables').iterdir()): t.add_dir(d, chain)
    if n := len(keys - t.covered): die(f'{n} shaders have no tables (a batch\'s tables folder is missing)')
    tables = t.render(chain, stamp['inputs'], keys)
    print(f'tables: {len(t.c1 & keys):,} in c1_full, {sum(k in keys for k in t.cb):,} in cb_extent', flush=True)

    # a copy of the profile with the tables (the packager reads them from the profile folder), and the shader folder for MSL_IOS
    ipa = proj / 'ipa'; ipa.mkdir(exist_ok=True)
    prof = ipa / 'profile' / game
    if prof.exists(): shutil.rmtree(prof)
    shutil.copytree(cfg['profile'], prof)
    for n, d in tables.items(): (prof / n).write_bytes(d)
    # BC-compressed textures: GPUs before the A17 Pro / M1 (the user's iPhone 13, A15) cannot read them, and the app refuses to start
    # ("This device is not supported") unless the profile decodes them on the CPU (tex_bc_cpu, as Pokopia's profile has). Not part of the inputs digest.
    if a.bc_cpu == 'on':
        gt = prof / 'game.tsv'; rows = [l for l in gt.read_text('utf-8').splitlines() if not re.match(r'tex_bc_cpu\s', l)]
        gt.write_text('\n'.join(rows + ['# set by NXBuild make_ipa.py: BC textures decoded on the CPU for GPUs without BC (A15/A16 and older)', 'tex_bc_cpu\ton']) + '\n', 'utf-8')
        print('profile: tex_bc_cpu on (iPhones before the 15 Pro decode BC textures on the CPU)', flush=True)
    msl = ipa / 'msl'; msl.mkdir(exist_ok=True); lib = msl / shaders.name
    if lib.exists(): lib.unlink()   # a link or a placeholder of an earlier run: made again below
    if a.small:
        # the small IPA (Pokopia's way, build_app_shell.py + make_final_ipa.py in one step): inside the app only ONE whole shader of the
        # shader file and its stamp, so the packager's checks (a library holding shaders, a full-build stamp naming these inputs, a
        # c1_full.tsv with that header) pass with the real values. The phone reads the real shader file from Documents/games/<id>/msl.
        key = min(pk.groups); (o, s), names = pk.groups[key]
        with open(shaders, 'rb') as f:
            f.seek(o); blob = f.read(s); so, ss = pk.plain[M.STAMP]; f.seek(so); stamp_bytes = f.read(ss)
        P.open_group(blob)   # whole and readable, or this stops here
        idx = {key: [key + x for x in names], M.STAMP: [M.STAMP]}
        with open(lib, 'wb') as f: P.write(f, iter([(key, blob), (M.STAMP, stamp_bytes)]), idx.__getitem__)
        chk = P.Packed(lib)
        if set(chk.groups) != {key} or M.STAMP not in chk.plain: die('the placeholder library did not read back')
        print(f'small IPA: placeholder library with shader {key} ({len(names)} files) and the stamp; the full shader file stays outside', flush=True)
    elif not lib.exists():
        try: os.link(shaders, lib)   # the same bytes, no second copy on the disk
        except OSError: shutil.copy2(shaders, lib)

    # the game's files from NS Port Builder's work folder: the newest version it extracted and rewrote
    vers = sorted((p for p in work.glob('patched_v*') if p.is_dir()), key=lambda p: int(p.name[9:]))
    if not vers: die(f'no patched_v* in {work}')
    patched = vers[-1]; v = patched.name[8:]; ex = work / 'extract' / v
    romfs = ex / 'RomFS.img'
    for p in (romfs, ex / 'control.nacp'):
        if not p.exists(): die(f'{p} is missing (run NS Port Builder with --keep-extracted)')
    if a.romfs == 'auto':   # the user's rule (24 Dec): game files up to 1 GB go inside the IPA, larger ones are a separate file in Documents
        a.romfs = 'bundle' if romfs.stat().st_size <= ROMFS_LIMIT else 'separate'
    print(f'game files: {patched.name}, {romfs} ({romfs.stat().st_size / 1e6:.0f} MB, {a.romfs})', flush=True)
    if a.romfs == 'separate': print(f'  copy {romfs} to the phone as Documents/games/{game}/romfs.img (once; it stays through reinstalls)', flush=True)

    os.chdir(Path(APP_ENGINE).anchor)   # the engine's game.py splits DM_GAMES_DIR at ':'; from the drive's root the pieces still find the folder
    sys.path.insert(0, str(FRONTEND)); from nspb_qt.win import shim
    env = shim.build_env(dict(os.environ), python_exe=sys.executable); os.environ.clear(); os.environ.update(env)
    if str(shim.shim_dir()) not in sys.path: sys.path.insert(0, str(shim.shim_dir()))
    import sitecustomize  # noqa: F401  (the xcrun / xcodebuild stand-ins in every child Python, as driver.py does)
    os.environ.update(NSPB_REPO=str(APP_ENGINE), GAME=game, W=str(ipa / 'work'), PATCHED=str(patched), ROMFS=str(romfs), MSL_IOS=str(msl),
                      GFXAPI='nvn', FONT_PY=sys.executable, CONTROL=str(ex / 'control.nacp'), DM_LANG=os.environ.get('DM_LANG', 'en-US'),
                      DM_GAMES_DIR=str(prof.parent), DM_GAMES_FIRST='1', DM_GAME=game, PYTHONIOENCODING='utf-8', DM_PSO_GPUS='none',
                      DM_SHOW_FPS=a.fps, AOC='')
    if (ex / 'icon.jpg').is_file(): os.environ['DM_ICON'] = str(ex / 'icon.jpg')
    if a.name: os.environ['DM_DISPLAY_NAME'] = a.name
    if a.version: os.environ['DM_APP_VERSION'] = a.version
    if a.bundle_id: os.environ['DM_BUNDLE_ID'] = a.bundle_id
    if a.romfs == 'separate': os.environ['DM_COPY_ROMFS'] = 'NO'; os.environ.pop('DM_FULL_ROMFS', None)   # the game files go to the phone's Documents
    else: os.environ['DM_FULL_ROMFS'] = '1'   # the packager's switch for the RomFS inside the IPA (build_app.py: only sensible for small games)
    # the packager that matches this engine: the engine checkout's own frontend (the installed NS Port Builder is newer and expects engine
    # files this checkout does not have, such as dm/tools/make_shared_fonts.py); the installed app only supplies the environment above
    for m in [m for m in sys.modules if m == 'nspb_qt' or m.startswith('nspb_qt.')]: del sys.modules[m]
    sys.path.insert(0, str(FRONTEND)); from nspb_qt.win import build_app as B
    if not Path(B.__file__).resolve().is_relative_to(FRONTEND): die(f'loaded the wrong packager: {B.__file__}')
    print(f'packager: {B.__file__}', flush=True)
    rc = B.main([str(out)])
    if rc == 0 and out.is_file():
        print(f'OK: {out} ({out.stat().st_size / 1e6:.1f} MB)', flush=True)
        if a.small: print(f'PHONE: copy {shaders} to Documents/games/{game}/msl/{shaders.name}', flush=True)
        if a.romfs == 'separate': print(f'PHONE: copy {romfs} to Documents/games/{game}/romfs.img', flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
