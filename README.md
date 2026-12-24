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

## Requirements (Windows)

- Python 3.12 (`py -3.12`) with Pillow only for the icon (not needed to run)
- [NS Port Builder](https://github.com/LNPANDY/NX2Apple) installed (its Python, the iPhoneOS SDK, the Windows build tools)
- An NX2Apple checkout for the shader tools, and one with the packed-shader reader (`engine/dm/gfx/nvn/msl_group.h`) for the app
- The SPIRV-Cross revision NX2Apple pins, and Apple's Metal Developer Tools for Windows
- **Your own** `prod.keys` (and `title.keys`), dumped from your own console, and your own game dumps

Paths are found automatically where possible; anything else goes in `%LOCALAPPDATA%\NXBuild\paths.json`
(see `nxb_paths.py` for the keys). Nothing of a particular PC is written in the code.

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
