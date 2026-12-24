# NXBuild

**Put in a Switch game's NSP, press Build, get the files for your iPhone.**

NXBuild is a Windows app on top of [NS Port Builder / NX2Apple](https://github.com/LNPANDY/NX2Apple) (based on [nxnative](https://github.com/seedds/nxnative)). It runs NX2Apple's own pipeline,
then builds the game's shaders itself: in one go for small games, or in even batches for very large ones, so a PC
with little memory (7 GB) can build games with more than 100,000 shaders. Every batch is checked before anything is
deleted, and everything ends up as one IPA plus, for large games, one shader file and one game-files file for the phone.

![icon](assets/nxbuild.png)

## What it does

1. **Read the NSP** with NS Port Builder's own pipeline (extract, survey / profile, rewrite, find the shaders), and stop before its shader step.
2. **Plan**, and show it before building:
   | Game | Shaders | Game files (RomFS) |
   |---|---|---|
   | up to 10,000 shaders | one build, inside the IPA | up to 1 GB inside the IPA, else a separate file |
   | more than 10,000 | even batches of at most 9,400; one shader file for the phone | always a separate file |
3. **Build** each batch (explicit shader keys and their pixel partners), retry shaders that failed once, then check:
   Apple's validator on every Metal library, the c1 / uniform tables, packing (every file unpacked and compared),
   300 random shaders compiled again. Only then are the build folders deleted and the batch added to the one shader file.
   Resumes after a crash, sleep or closed window; never two batches at once; optional "ask before every next batch".
4. **IPA**: the NX2Apple app that reads packed shader files, with BC textures decoded on the CPU (needed below iPhone 15 Pro /
   M1, harmless above). Large games get a small IPA (about 40 MB) and their files go to the phone once.
5. **Phone**: a download page on your Wi-Fi with the separate files and where each goes in the app's folder
   (one zip up to 2 GB in all, else one link per file; downloads resume).

A live log is always shown (and kept as `nxbuild.log` in the game's folder).

## On a new PC

1. Install **Python 3.12** from python.org (keep "py launcher" and "tcl/tk" ticked). `NXBuild.cmd` opens that page by itself if Python is missing.
2. `git clone https://github.com/Param3005/NXBuild.git` (or download the ZIP from GitHub) and double-click **`NXBuild.cmd`**.
3. The **Setup** window opens and scans the PC. Work down its numbered list: green is ready; red rows have a **Download page**
   button and one line of what to do, or a button that installs it (Get NX2Apple, Build translator, Build SPIRV-Cross).
   Press **Check again** after each install. When everything is green, add your keys.
4. Choose a game's NSP and press **Build**.

## Setup (Windows)

Open NXBuild: the **Setup** window opens by itself when something is missing and installs what it can with one click.

| Needed | How |
|---|---|
| NX2Apple engine | **Get NX2Apple**: clones [NX2Apple](https://github.com/LNPANDY/NX2Apple) at the version NXBuild is proven with (`791b54e`), syncs its engine and applies NXBuild's two patches (below). Result: shader chain `e8a3f8915140`, file for file the engine that built and ran the test games |
| Shader translator | **Build translator** (.NET 10 SDK + Visual Studio / Build Tools with "Desktop development with C++") |
| SPIRV-Cross `vulkan-sdk-1.4.363.0` | **Build SPIRV-Cross** (CMake, e.g. the one in Visual Studio, + the C++ tools) |
| NS Port Builder | install it from NX2Apple's releases and open it once (NXBuild uses its Python and build tools); it downloads the iPhoneOS SDK |
| Apple Metal Developer Tools for Windows | Apple's download page (free Apple account) |
| Python 3.12 (`py -3.12`), git | python.org, git-scm.com |
| **Your own** `prod.keys` / `title.keys` | dumped from your own console; **Add prod.keys** stores them once |

Anything installed elsewhere goes in `%LOCALAPPDATA%\NXBuild\paths.json` (keys in `nxb_paths.py`). Nothing of a particular PC is in the code.
The command line does the same: `py -3.12 tools/setup_deps.py check | nx2apple | xlate | spirv`.

### The two NX2Apple patches (`patches/`, MIT like NX2Apple)

- `nx2apple-windows-engine.patch`: Windows fixes of the shader tools (21 files: the MSL rewrite and its compiler-warning clean-up, the compiler / Metal cache handling, the tool checks, the chain header). Made while building a 131,426-shader game on Windows.
- `nx2apple-packed-shaders.patch`: `dm/gfx/nvn/msl_group.h` and its use in `nvn_mtl.m`, so the app reads the packed (LZMA) shader files NXBuild makes.

A newer NX2Apple needs both made again; Setup refuses a patch that does not fit (it never half-applies one).

See **[docs/GUIDE.md](docs/GUIDE.md)** for the phone, storage, iPhone models and what the log lines mean.

## Use

Double-click `NXBuild.cmd` (or `py -3.12 nxbuild_app.py`), add your keys once, choose the NSP and press **Build**.

The engine also works on its own from a terminal:

```
py -3.12 nxbuild_batch.py init <project> --game <title id> --package <shader\pkg> [--profile <profile>]
py -3.12 nxbuild_batch.py plan <project>
py -3.12 nxbuild_batch.py start <project> [--ask] [--until N]     # stop / continue <project>
py -3.12 nxbuild_batch.py ipa <project> --work <NS Port Builder work folder> --out <app.ipa>
```

## On the phone

- Install the IPA with your usual tool and Apple ID; always install over the old app, never delete it first (that deletes its files and saves).
- Separate files go to On My iPhone › the game's app › `games/<title id>/` (`romfs.img`, `msl/b-<chain>.img`).
- Keep about 11 GB free while playing: the emulator keeps the game's memory in temporary files and stops the game under 2 GB free.

## What this repository does not contain

No keys, no game files, no shader files built from games, no IPAs, and no code of NS Port Builder or NX2Apple.
Use it only with games you own.

## License

MIT (see `LICENSE`). The Manrope font in `assets/` is under the SIL Open Font License 1.1.
