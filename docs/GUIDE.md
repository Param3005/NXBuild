# NXBuild guide

Everything learned while building games with NXBuild, for anyone using it. Start with **Setup**, then **Build**.

## 1. Setup (once per PC)

Open NXBuild; the **Setup** window opens by itself when something is missing (or press **Setup**). Green is ready.

| Needed | How |
|---|---|
| NX2Apple engine with the packed-shader reader | **Get NX2Apple** button: downloads [NX2Apple](https://github.com/LNPANDY/NX2Apple), syncs its engine (`tools/engine.py sync`) and applies `patches/nx2apple-packed-shaders.patch` |
| Shader translator (`dmsh_xlate.exe`) | **Build translator** button (needs the .NET 10 SDK and Visual Studio's "Desktop development with C++" for NativeAOT) |
| SPIRV-Cross at the revision NX2Apple pins (`vulkan-sdk-1.4.363.0`) | **Build SPIRV-Cross** button (needs CMake, e.g. the one inside Visual Studio, and the C++ tools) |
| NS Port Builder | install it from NX2Apple's releases and open it once; NXBuild uses its Python and build tools |
| iPhoneOS SDK | NS Port Builder → Dependencies |
| Apple Metal Developer Tools for Windows | Apple's download page (free Apple account) |
| `prod.keys` (and `title.keys`) | dumped from **your own** console; **Add prod.keys** stores them once in `%LOCALAPPDATA%\NXBuild\keys` |

Paths that are not found by themselves go in `%LOCALAPPDATA%\NXBuild\paths.json` (keys in `nxb_paths.py`).
Every NSP needs `prod.keys` (Switch 1 and Switch 2); only a dump folder or a NUP container needs none.

## 2. Build

Choose the NSP, press **Build**. NXBuild:

1. reads the NSP with NS Port Builder's own pipeline (extract, survey, rewrite, finds the shaders) — about 10 minutes for a small game;
2. shows the plan and asks before building:
   - **up to 10,000 shaders**: one build, shaders inside the IPA;
   - **more**: even batches of at most 9,400 (e.g. 131,426 → 14 × ~9,388), one shader file for the phone;
   - **game files (RomFS) up to 1 GB** inside the IPA, larger ones (and always for a big game) a separate file;
   - **known game** (NX2Apple has a profile) or **NEW GAME** (a best-guess profile; it may not run);
3. builds and checks each batch (Apple's validator on every library, the tables, packing read back, 300 shaders compiled again); only then deletes the batch's build folders and adds it to the one shader file;
4. makes the IPA (with BC textures decoded on the CPU, see 5);
5. puts the IPA in the output folder and, for separate files, starts a download link for the phone.

Batches: tick **Ask before every next batch** to decide after each one; **Stop after this step** lets the running batch finish.
Everything resumes: press **Build** again after a crash, a sleep or a closed window. Closing NXBuild never stops a running batch.

A batch of about 9,400 shaders took 21-117 minutes on a 7 GB PC (it depends on the shaders and on the PC's load) and needs about 15 GB free.
Never run two batches at once: they compete for memory and shaders fail with out-of-memory (NXBuild builds failed shaders once more by itself).

## 3. Phone

- **Install** the IPA with your usual tool and Apple ID. With a free Apple ID the app expires after 7 days: install the same IPA again **over** the old one.
  **Never delete the app first**: deleting it deletes its Documents (game files, shader file, saves).
- **Separate files** go into On My iPhone › the game's app › `games/<title id>/`:
  `romfs.img` (game files) and `msl/b-<chain>.img` (shader file). Open the download link NXBuild shows in Safari (same Wi-Fi):
  up to 2 GB in all it offers one zip (tap it in Files to unzip, then move the `games` folder into the app); larger files come one by one.
  Downloads resume if they stop. Copy them once: they stay through reinstalls.
- When the game files are in `games/<title id>/`, the save is in `games/<title id>/save` (not in `Documents/save`).

## 4. Storage while playing

The emulator keeps the game's memory (the Switch's RAM) in temporary files on the phone, up to the profile's memory pool
(9 GB for large Switch 2 games). It **stops the game when less than 2 GB is free** (it looks like a freeze). Keep at least
**pool + 2 GB free** before playing (about 11 GB for a large game). The files are deleted when the app closes.

## 5. iPhones

- Shaders are built for "iphoneos" (Apple's device-independent format): the same IPA works on every supported iPhone; nothing is built per model.
- GPUs before the A17 Pro / M1 (e.g. iPhone 13, A15) cannot read BC-compressed textures; NXBuild always sets `tex_bc_cpu on`, so they are
  decoded on the CPU. Newer GPUs ignore it.
- "Preparing shaders" at a start is normal (the phone compiles the shaders it already met for its GPU); it is quick once iOS has them cached.
- Low Power Mode lowers the frame rate; heat lowers it too.

## 6. What the log means

| Line | Meaning |
|---|---|
| `This device is not supported ... BC-compressed textures` | the IPA lacks `tex_bc_cpu on` (NXBuild sets it; rebuild the IPA with NXBuild) |
| `failed to load shader ... Invalid library file`, no `packed (LZMA groups)` line | the app was built from an NX2Apple without the packed-shader reader (Setup → Get NX2Apple) |
| `failed to load shader ... (not in the file)` for some keys | those shaders are not in the shader file: a batch is missing |
| `[RED] [mem] guest file: ... under 2.0 GB left, stopping the game` | the phone is too full, see 4 |
| `multisample texture of 8 samples: this GPU has no such texture` | the GPU has no 8× MSAA; that one effect is skipped |
| `shader library stamp: game ..., inputs ...` / `uniform read extents: N shaders` | all good: the full shader file and its tables are used |

## 7. Known limits

- Games without an NX2Apple profile get a best guess; they may need engine work to run.
- NXBuild builds NVN games (most Switch games, Unity included). Vulkan / OpenGL games use another shader path that NXBuild does not batch yet.
- The pipeline archive for a specific GPU (`--gpu`) needs a Mac; on Windows it is left out (the phone builds pipelines itself).
