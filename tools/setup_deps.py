#!/usr/bin/env python3
"""NXBuild setup: checks every tool NXBuild needs and installs what can be installed without the user.

  py -3.12 setup_deps.py check                 one line per requirement: OK / MISSING, and what to do
  py -3.12 setup_deps.py nx2apple [--deps DIR] NX2Apple from GitHub, its engine (tools/engine.py sync), NXBuild's packed-shader patch
  py -3.12 setup_deps.py xlate                 the shader translator (dmsh_xlate, .NET NativeAOT) from the engine's own source
  py -3.12 setup_deps.py spirv [--deps DIR]    SPIRV-Cross at the revision NX2Apple pins (needs CMake and a C++ compiler)

Every step writes what it made into %LOCALAPPDATA%\\NXBuild\\paths.json, so the app and the engine find it. Downloads go to
--deps (default %LOCALAPPDATA%\\NXBuild\\deps). Nothing is installed system-wide; nothing outside --deps and paths.json is changed.
The things that cannot be installed for the user (NS Port Builder, Apple's Metal Developer Tools for Windows) are checked and
linked. A line `SETUP {json}` ends every command (what passed), for the app.
"""
import argparse, json, os, shutil, subprocess, sys
from pathlib import Path
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent; sys.path.insert(0, str(ROOT)); import nxb_paths as NP

NX2APPLE_GIT = 'https://github.com/LNPANDY/NX2Apple.git'
# the NX2Apple version NXBuild is proven with (Pokopia 131,426 shaders and Townscaper on an iPhone 13): its engine plus NXBuild's two patches
# give shader chain e8a3f8915140. A newer NX2Apple needs the patches made again (setup refuses a patch that does not fit, it never half-applies)
NX2APPLE_PIN, CHAIN_EXPECTED = '791b54edfd1967fd38760d99b32279f66179b11d', 'e8a3f8915140'
NX2APPLE_RELEASES = 'https://github.com/LNPANDY/NX2Apple/releases'
SPIRV_GIT, SPIRV_TAG = 'https://github.com/KhronosGroup/SPIRV-Cross.git', 'vulkan-sdk-1.4.363.0'
METAL_URL = 'https://developer.apple.com/download/all/?q=Metal%20Developer%20Tools%20for%20Windows'
PATCHES = [ROOT / 'patches' / 'nx2apple-windows-engine.patch',   # the Windows fixes of the shader tools (rewrite, compilers, Metal cache, tool checks)
           ROOT / 'patches' / 'nx2apple-packed-shaders.patch']   # the app's reader of packed shader files (dm/gfx/nvn/msl_group.h)
MARKERS = {'nx2apple-windows-engine.patch': 'dm/gfx/nvn/dmsh_chain.h', 'nx2apple-packed-shaders.patch': 'dm/gfx/nvn/msl_group.h'}
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def say(t): print(t, flush=True)
def run(cmd, cwd=None, check=True, env=None):
    say('$ ' + ' '.join(map(str, cmd)))
    p = subprocess.run([str(c) for c in cmd], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', creationflags=NOWIN, env=env)
    for l in p.stdout.splitlines()[-40:]: say('  ' + l)
    if check and p.returncode: raise SystemExit(f'[FAILED] exit {p.returncode}: {" ".join(map(str, cmd))}')
    return p


def set_paths(**kv):
    f = NP.NXB_HOME / 'paths.json'; NP.NXB_HOME.mkdir(parents=True, exist_ok=True)
    try: cfg = json.loads(f.read_text('utf-8'))
    except (OSError, ValueError): cfg = {}
    cfg.update({k: str(v) for k, v in kv.items()}); f.write_text(json.dumps(cfg, indent=2), 'utf-8')
    say(f'saved in {f}: ' + ', '.join(kv))


def deps_dir(a): d = Path(a.deps) if getattr(a, 'deps', None) else NP.NXB_HOME / 'deps'; d.mkdir(parents=True, exist_ok=True); return d


def chain_of(engine):
    import re
    try: return re.search(r'#define DMSH_CHAIN "([0-9a-f]{12})"', (Path(engine) / 'dm/gfx/nvn/dmsh_chain.h').read_text('utf-8')).group(1)
    except (OSError, AttributeError): return None


def _vs_cpp():   # Visual Studio (or its Build Tools) with the C++ compiler: NativeAOT and the SPIRV-Cross build link with it
    vsw = Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')) / 'Microsoft Visual Studio' / 'Installer' / 'vswhere.exe'
    if not vsw.is_file(): return None
    r = subprocess.run([str(vsw), '-products', '*', '-prerelease', '-requires', 'Microsoft.VisualStudio.Component.VC.Tools.x86.x64', '-property', 'installationPath'],
                       capture_output=True, text=True, creationflags=NOWIN)
    return (r.stdout.strip().splitlines() or [None])[0]


def _dotnet10():
    if not shutil.which('dotnet'): return None
    r = subprocess.run(['dotnet', '--list-sdks'], capture_output=True, text=True, creationflags=NOWIN)
    return next((l.split()[0] for l in r.stdout.splitlines() if l.startswith('10.')), None)


def requirements():
    """[(key, ok, what it is, what to do, download page or None)], in the order to install them"""
    e, app = NP.engine(), NP.app_repo(); x, s = NP.xlate(), NP.spirv_cross()
    built = lambda p: bool(p and Path(p).is_file())
    out = []
    g = shutil.which('git')
    out.append(('git', bool(g), f'Git ({g or "not found"})', 'Download and install it (the default options are fine).', 'https://git-scm.com/download/win'))
    vs = _vs_cpp()
    out.append(('vscpp', bool(vs) or (built(x) and built(s)), f'Visual Studio C++ build tools ({vs or ("not needed: translator and SPIRV-Cross are built" if built(x) and built(s) else "not found")})',
                'Download "Build Tools for Visual Studio", run it, tick "Desktop development with C++", press Install (a few GB).', 'https://visualstudio.microsoft.com/visual-cpp-build-tools/'))
    dn = _dotnet10()
    out.append(('dotnet', bool(dn) or built(x), f'.NET 10 SDK ({dn or ("not needed: the translator is built" if built(x) else "not found")})',
                'Download the .NET 10 SDK for Windows x64 and install it.', 'https://dotnet.microsoft.com/download/dotnet/10.0'))
    cm = shutil.which('cmake') or _vs_cmake()
    out.append(('cmake', bool(cm) or built(s), f'CMake ({cm or ("not needed: SPIRV-Cross is built" if built(s) else "not found")})',
                'Comes with the Visual Studio C++ tools above ("C++ CMake tools"); or install it from cmake.org.', 'https://cmake.org/download/'))
    py = NP.nspb_python()
    out.append(('nspb', built(py), f'NS Port Builder ({py if built(py) else "not installed"})',
                'Download NS Port Builder for Windows, install it and open it once.', NX2APPLE_RELEASES))
    sdk = NP.ios_sdk()
    out.append(('sdk', bool(sdk and sdk.is_dir()), f'iPhoneOS SDK ({sdk if sdk and sdk.is_dir() else "not found"})',
                'Open NS Port Builder → Dependencies → download the iPhoneOS SDK.', None))
    m = NP.metal()
    out.append(('metal', built(m) and built(NP.metallib()), f'Apple Metal Developer Tools for Windows ({m if built(m) else "not found"})',
                'Sign in with a free Apple account, download "Metal Developer Tools for Windows", install it.', METAL_URL))
    ok = bool(e and (e / 'dm/gfx/tools/dmsh_build.py').is_file())
    out.append(('nx2apple', ok and bool(app and (app / 'engine/dm/gfx/nvn/msl_group.h').is_file()),
                f'NX2Apple engine with NXBuild\'s patches ({e if ok else "not set"}{", shader chain " + chain_of(e) if ok and chain_of(e) else ""})',
                'Press "Get NX2Apple" (needs Git): downloads NX2Apple, syncs its engine, applies NXBuild\'s two patches.', None))
    if ok and app and chain_of(e) != chain_of(app / 'engine'):
        out.append(('chain', False, f'shader engine and app engine have different chains ({chain_of(e)} / {chain_of(app / "engine")})', 'Press "Get NX2Apple" to use one NX2Apple for both.', None))
    out.append(('xlate', built(x), f'Shader translator dmsh_xlate.exe ({x if built(x) else "not built"})',
                'Press "Build translator" (needs .NET 10 and the Visual Studio C++ tools; a few minutes).', None))
    out.append(('spirv', built(s), f'SPIRV-Cross {SPIRV_TAG} ({s if built(s) else "not built"})',
                'Press "Build SPIRV-Cross" (needs CMake and the Visual Studio C++ tools; a few minutes).', None))
    keys = NP.NXB_HOME / 'keys' / 'prod.keys'
    out.append(('keys', keys.is_file(), 'Your prod.keys (and title.keys)', 'Dump them from your own console, then press "Add prod.keys".', None))
    return out


def _vs_cmake():   # Visual Studio ships a CMake of its own
    for base in (Path(os.environ.get('ProgramFiles', r'C:\Program Files')), Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'))):
        for c in sorted((base / 'Microsoft Visual Studio').glob('*/*/Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe')): return str(c)
    return None


def cmd_check(a):
    reqs = requirements()
    for k, ok, what, todo, url in reqs: say(f'{"OK     " if ok else "MISSING"} {what}' + ('' if ok else f'\n        → {todo}' + (f'\n          {url}' if url else '')))
    say('SETUP ' + json.dumps({k: ok for k, ok, *_ in reqs}))
    return 0 if all(ok for k, ok, *_ in reqs) else 1


def cmd_nx2apple(a):
    if not shutil.which('git'): raise SystemExit('[FAILED] git is needed: https://git-scm.com/download/win')
    repo = deps_dir(a) / 'NX2Apple'; g = ['git', '-c', 'core.autocrlf=false']   # the files as upstream has them (LF): the patches are made that way
    if not (repo / '.git').is_dir():
        run(g + ['clone', '--no-checkout', NX2APPLE_GIT, repo])
        run(g + ['checkout', NX2APPLE_PIN], cwd=repo)
    else: say(f'{repo} is there already: kept as it is')
    eng = repo / 'engine'
    if not (eng / 'dm/gfx/tools/dmsh_build.py').is_file():
        run([sys.executable, 'tools/engine.py', 'sync'], cwd=repo)   # NX2Apple's own way: nxnative at its pin plus its patches
    if not (eng / 'dm/gfx/tools/dmsh_build.py').is_file(): raise SystemExit('[FAILED] the engine sync made no engine/ (see the lines above)')
    done = eng / '.nxbuild-patches'
    applied = set(done.read_text().split()) if done.is_file() else set()
    for pf in PATCHES:
        if pf.name in applied: say(f'{pf.name}: applied already'); continue
        chk = run(g + ['apply', '-p1', '--check', pf], cwd=eng, check=False)
        if chk.returncode: raise SystemExit(f'[FAILED] {pf.name} does not fit this NX2Apple (it is made for {NX2APPLE_PIN[:12]}); nothing was changed by it')
        run(g + ['apply', '-p1', pf], cwd=eng); applied.add(pf.name); done.write_text('\n'.join(sorted(applied)) + '\n')
    ch = chain_of(eng)
    if ch != CHAIN_EXPECTED: say(f'[!] shader chain {ch}, NXBuild is proven with {CHAIN_EXPECTED}')
    set_paths(nx2apple_engine=eng, nx2apple_app=repo)
    say(f'NX2Apple ready: {repo} (NX2Apple {NX2APPLE_PIN[:12]}, shader chain {ch})'); say('SETUP ' + json.dumps({'nx2apple': True})); return 0


def cmd_xlate(a):
    eng = NP.engine()
    if not eng or not eng.is_dir(): raise SystemExit('[FAILED] get NX2Apple first')
    if not shutil.which('dotnet'): raise SystemExit('[FAILED] the .NET 10 SDK is needed: https://dotnet.microsoft.com/download/dotnet/10.0')
    proj = eng / 'dm/gfx/tools/dmsh_xlate/dmsh_xlate.csproj'
    # NativeAOT links with Visual Studio's C++ tools, which it finds with vswhere.exe: not on the PATH outside a Developer prompt
    env = dict(os.environ); vsw = Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')) / 'Microsoft Visual Studio' / 'Installer'
    if (vsw / 'vswhere.exe').is_file(): env['PATH'] = str(vsw) + os.pathsep + env.get('PATH', '')
    else: say('[!] vswhere.exe not found: install Visual Studio (or its Build Tools) with "Desktop development with C++"')
    run(['dotnet', 'publish', proj, '-c', 'Release', '-r', 'win-x64', '-p:PublishAot=true'], env=env)   # NativeAOT: one .exe, as the tool lock expects
    exe = eng / 'dm/gfx/tools/dmsh_xlate/bin/Release/net10.0/win-x64/native/dmsh_xlate.exe'
    if not exe.is_file(): exe = next(iter(sorted((eng / 'dm/gfx/tools/dmsh_xlate/bin').rglob('publish/dmsh_xlate.exe'))), exe)
    if not exe.is_file(): raise SystemExit('[FAILED] no dmsh_xlate.exe after the build (see the lines above; NativeAOT needs Visual Studio\'s "Desktop development with C++")')
    sys.path.insert(0, str(eng / 'dm/gfx/tools')); import dmsh_chain
    got = subprocess.run([str(exe), '--source-sha'], capture_output=True, text=True).stdout.strip()
    if got != dmsh_chain.xlate_source_sha(): raise SystemExit(f'[FAILED] the translator\'s fingerprint {got} is not the source\'s {dmsh_chain.xlate_source_sha()}')
    set_paths(xlate=exe); say(f'translator ready: {exe}'); say('SETUP ' + json.dumps({'xlate': True})); return 0


def cmd_spirv(a):
    cmake = shutil.which('cmake') or _vs_cmake()
    if not cmake: raise SystemExit('[FAILED] CMake is needed: https://cmake.org/download/ (or Visual Studio with its CMake tools)')
    src = deps_dir(a) / 'SPIRV-Cross'   # a short name: its reference test files have very long paths (Windows' 260-character limit)
    if not (src / 'CMakeLists.txt').is_file():
        if src.exists(): shutil.rmtree(src, ignore_errors=True)   # a clone that stopped halfway
        run(['git', '-c', 'core.longpaths=true', 'clone', '--depth', '1', '--branch', SPIRV_TAG, SPIRV_GIT, src])
    run([cmake, '-S', src, '-B', src / 'build', '-DCMAKE_BUILD_TYPE=Release', '-DSPIRV_CROSS_ENABLE_TESTS=OFF', '-DSPIRV_CROSS_SHARED=OFF'])
    run([cmake, '--build', src / 'build', '--config', 'Release', '--target', 'spirv-cross', '--parallel'])
    exe = next((p for p in (src / 'build/Release/spirv-cross.exe', src / 'build/spirv-cross.exe') if p.is_file()), None)
    if not exe: raise SystemExit('[FAILED] no spirv-cross.exe after the build (see the lines above)')
    rev = subprocess.run([str(exe), '--revision'], capture_output=True, text=True); text = rev.stdout + rev.stderr
    if SPIRV_TAG not in text: raise SystemExit(f'[FAILED] spirv-cross does not report {SPIRV_TAG}: {text.strip()[:200]}')
    set_paths(spirv_cross=exe); say(f'SPIRV-Cross ready: {exe}'); say('SETUP ' + json.dumps({'spirv': True})); return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); sub = ap.add_subparsers(dest='cmd', required=True)
    for name, fn in (('check', cmd_check), ('nx2apple', cmd_nx2apple), ('xlate', cmd_xlate), ('spirv', cmd_spirv)):
        c = sub.add_parser(name); c.add_argument('--deps'); c.set_defaults(run=fn)
    a = ap.parse_args(); sys.exit(a.run(a))


if __name__ == '__main__':
    main()
