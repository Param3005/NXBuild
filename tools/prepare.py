#!/usr/bin/env python3
"""Prepare a game from its NSP for the NXBuild engine: NS Port Builder's own pipeline (frontend-qt nspb_qt.win.driver, the
upstream build_ipa_from_nsp.py) up to and including the shader split, then STOP before its iOS shader step (the engine builds the
shaders itself, in one build or in batches). Run with NS Port Builder's Python:

  "<NS Port Builder>\\venv\\Scripts\\python.exe" prepare.py <work folder> <game.nsp | folder of NSPs> --keys <prod.keys> [--title-id ID]

Leaves in the work folder: extract\\v<N> (RomFS.img, ExeFS, control.nacp, icon), patched_v<N>, shader\\pkg, and for a game with no
registered profile a provisional one in profile\\<id>. The last line is `PREPARED {json}`: title id, name, profile, package, shaders,
whether the profile is provisional, the romfs size. Nothing is built for the phone here; nothing outside the work folder is written
(the NSP is linked into work\\input, or copied when it is on another drive).
"""
import argparse, json, os, re, shutil, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent)); import nxb_paths as NP
APP_REPO = NP.app_repo() or Path('NX2Apple-packed')
FRONTEND, ENGINE = APP_REPO / 'frontend-qt', APP_REPO / 'engine'


class Prepared(BaseException):   # not an Exception: the pipeline's own error handling must not catch it
    def __init__(self, g, sh): super().__init__('prepared'); self.g, self.sh = g, sh


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('work'); ap.add_argument('nsp'); ap.add_argument('--keys', required=True); ap.add_argument('--title-id')
    a = ap.parse_args()
    work = Path(a.work).resolve(); src = Path(a.nsp).resolve(); keys = Path(a.keys).resolve()
    if not keys.is_file(): raise SystemExit(f'[FAILED] prod.keys not found: {keys}')
    work.mkdir(parents=True, exist_ok=True)
    if src.is_file():   # the pipeline takes a folder holding one game's NSPs
        inp = work / 'input'; inp.mkdir(exist_ok=True); dst = inp / src.name
        if not dst.exists():
            try: os.link(src, dst)
            except OSError: shutil.copy2(src, dst)
        src = inp
    if not src.is_dir(): raise SystemExit(f'[FAILED] no NSP at {a.nsp}')
    os.chdir(FRONTEND); sys.path.insert(0, str(FRONTEND)); os.environ['NSPB_REPO'] = str(ENGINE); os.environ['PYTHONIOENCODING'] = 'utf-8'
    from nspb_qt.win import driver as D
    real_patch = D.patch
    def patch(mod, repo, **kw):   # NS Port Builder's own Windows patches, then the stop before the iOS shaders
        real_patch(mod, repo, **kw)
        def stop(py, repo_, sh, xlate, env, logs, g, *x, **k): raise Prepared(g, Path(sh))
        mod.build_shaders = stop
    D.patch = patch
    argv = [str(src), '-k', str(keys), '--work-dir', str(work), '--keep-extracted', '--progress', 'lines'] + (['--title-id', a.title_id] if a.title_id else [])
    try:
        rc = D.main(argv)
    except Prepared as p:
        g = p.g; prof = Path(g.dir); pkg = work / 'shader' / 'pkg'
        keys_n = sum(1 for l in (prof / 'shader_map.tsv').read_text('utf-8').splitlines() if len(c := l.split('\t')) > 4 and c[0].endswith('.bin'))
        ex = sorted((p for p in (work / 'extract').glob('v*') if (p / 'RomFS.img').is_file()), key=lambda p: int(p.name[1:]))
        romfs = ex[-1] / 'RomFS.img' if ex else None
        name = ''
        try: name = g.get('name') or ''
        except Exception: pass
        info = {'title_id': g.id, 'name': name, 'profile': str(prof), 'package': str(pkg), 'shaders': keys_n,
                'provisional': not prof.resolve().is_relative_to((ENGINE / 'dm/games').resolve()),
                'romfs': str(romfs) if romfs else None, 'romfs_bytes': romfs.stat().st_size if romfs else 0, 'work': str(work)}
        print(f'\nPREPARED {json.dumps(info)}', flush=True)
        return 0
    print(f'[FAILED] the pipeline ended (exit {rc}) before the shader step: see the lines above', flush=True)
    return rc or 1


if __name__ == '__main__':
    sys.exit(main())
