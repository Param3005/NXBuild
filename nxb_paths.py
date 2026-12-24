"""Where NXBuild finds the tools it uses: one place, nothing of a particular PC written into the code.

Order for each: an environment variable, then %LOCALAPPDATA%\\NXBuild\\paths.json (written by the user or the app, never part of the
repository), then a search of the usual install places. Keys of paths.json:

  nx2apple_engine   NX2Apple engine checkout (its dm/gfx/tools build the shaders)               env NXB_ENGINE
  nx2apple_app      NX2Apple checkout with the packed-shader reader (engine/, frontend-qt/)     env NXB_APP_REPO
  spirv_cross       SPIRV-Cross executable, the revision NX2Apple pins (vulkan-sdk-1.4.363.0)    env SPIRV_CROSS
  xlate             dmsh_xlate.exe (default: the engine's own build)                             env XLATE
  nspb_python       NS Port Builder's Python (venv)                                              env NXB_NSPB_PYTHON
  ios_sdk           iPhoneOS SDK folder (default: the newest NS Port Builder downloaded)         env DM_IOS_SDK
  metal / metallib  Apple's Metal compiler for Windows (default: the newest under Program Files) env DM_METAL_EXE / DM_METALLIB_EXE
"""
import json, os
from pathlib import Path

LOCAL = Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData' / 'Local')))
NXB_HOME = LOCAL / 'NXBuild'
NSPB_HOME = LOCAL / 'NS Port Builder'
PROGRAM_FILES = Path(os.environ.get('ProgramFiles', r'C:\Program Files'))


def _config():
    try: return json.loads((NXB_HOME / 'paths.json').read_text('utf-8'))
    except (OSError, ValueError): return {}


def _pick(env, key, *fallbacks):
    v = os.environ.get(env) or _config().get(key)
    if v: return Path(v)
    for f in fallbacks:
        if f and Path(f).exists(): return Path(f)
    return Path(fallbacks[0]) if fallbacks and fallbacks[0] else None


def _newest(pattern_dir, pattern):
    try: return sorted(Path(pattern_dir).glob(pattern))[-1]
    except (IndexError, OSError): return None


def engine(): return _pick('NXB_ENGINE', 'nx2apple_engine')
def app_repo(): return _pick('NXB_APP_REPO', 'nx2apple_app')
def spirv_cross(): return _pick('SPIRV_CROSS', 'spirv_cross')
def nspb_python(): return _pick('NXB_NSPB_PYTHON', 'nspb_python', NSPB_HOME / 'venv' / 'Scripts' / 'python.exe')
def ios_sdk(): return _pick('DM_IOS_SDK', 'ios_sdk', _newest(NSPB_HOME / 'sdks', 'iPhoneOS*.sdk'))
def metal(): return _pick('DM_METAL_EXE', 'metal', _newest(PROGRAM_FILES / 'Metal Developer Tools' / 'metal', '*/bin/metal.exe'))
def metallib(): return _pick('DM_METALLIB_EXE', 'metallib', _newest(PROGRAM_FILES / 'Metal Developer Tools' / 'metal', '*/bin/metallib.exe'))


def xlate():
    e = engine()
    return _pick('XLATE', 'xlate', e / 'dm/gfx/tools/dmsh_xlate/bin/Release/net10.0/win-x64/native/dmsh_xlate.exe' if e else None)


def missing():   # what is not set or not found, as lines for the user
    out = []
    for name, f in (('nx2apple_engine', engine), ('nx2apple_app', app_repo), ('spirv_cross', spirv_cross), ('xlate', xlate),
                    ('nspb_python', nspb_python), ('ios_sdk', ios_sdk), ('metal', metal), ('metallib', metallib)):
        p = f()
        if not p or not p.exists(): out.append(f'{name}: {"not set" if not p else f"not found at {p}"} (set it in {NXB_HOME / "paths.json"})')
    return out
