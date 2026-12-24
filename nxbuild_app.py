#!/usr/bin/env python3
"""NXBuild: put in a game's NSP, press Build; it makes the iPhone files on its own (Build-Workshop.md section 17).

  py -3.12 nxbuild_app.py        (or double-click NXBuild.cmd)

Keys are added once (prod.keys, title.keys) and kept in %LOCALAPPDATA%\\NXBuild\\keys. For each NSP:
  1. prepare  NS Port Builder's pipeline up to the shader split (tools\\prepare.py): extract, survey / profile, rewrite, shaders found
  2. decide   up to 10,000 shaders: one build, else even batches of at most 9,400; game files up to 1 GB inside the IPA, else separate
  3. build    nxbuild_batch.py: every batch built, checked, its folders deleted, added to the one shader file (pause / stop / ask between batches)
  4. IPA      nxbuild_batch.py ipa (NX2Apple-packed app, tex_bc_cpu on)
  5. phone    the files and, for a separate file, a download link
A live log is always shown and kept in <game folder>\\nxbuild.log. Closing the window stops nothing that runs in its own process; Build again resumes.
"""
import json, os, queue, re, shutil, socket, subprocess, sys, threading, time, tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); import nxb_paths as NP   # where the tools are (nxb_paths.py; this PC's own values in %LOCALAPPDATA%\NXBuild\paths.json)
NSPB_PY = NP.nspb_python() or Path('python.exe')
HOME = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'NXBuild'; KEYS = HOME / 'keys'; SETTINGS = HOME / 'settings.json'
SINGLE_LIMIT, ROMFS_LIMIT = 10_000, 1_000_000_000
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def load_settings():
    try: return json.loads(SETTINGS.read_text('utf-8'))
    except Exception: return {'out': str(Path.home() / 'NXBuild Games'), 'ask': True}


def save_settings(s): HOME.mkdir(parents=True, exist_ok=True); SETTINGS.write_text(json.dumps(s, indent=2), 'utf-8')


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(('10.255.255.255', 1)); ip = s.getsockname()[0]; s.close(); return ip
    except OSError: return None


class Job(threading.Thread):
    """One game, from its NSP to the phone files. Talks to the window only through `post` (lines and questions)."""
    def __init__(self, app, nsp):
        super().__init__(daemon=True); self.app, self.nsp = app, Path(nsp); self.proc = None; self.stopping = False
        name = re.sub(r'-{2,}', '-', re.sub(r'[^\w.-]+', '-', re.sub(r'(?i)[\[(]?-?nsp-?[\])]?', '', self.nsp.stem))).strip('-.') or 'game'   # 'Townscaper -NSP-' -> 'Townscaper'
        self.dir = Path(app.settings['out']) / name; self.work = self.dir / 'work'; self.proj = self.dir / 'nxb'; self.log = self.dir / 'nxbuild.log'

    def say(self, text):
        line = f'[{time.strftime("%H:%M:%S")}] {text}'
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.log, 'a', encoding='utf-8') as f: f.write(line + '\n')
        self.app.post('log', line)

    def run_cmd(self, cmd, watch=None):
        """runs cmd, every output line to the log; watch(line) may react to a line. -> exit code"""
        self.say('$ ' + ' '.join(f'"{c}"' if ' ' in str(c) else str(c) for c in cmd))
        self.proc = subprocess.Popen([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                                     creationflags=NOWIN, env=dict(os.environ, PYTHONIOENCODING='utf-8'))
        for line in self.proc.stdout:
            line = line.rstrip()
            if line: self.say('  ' + line)
            if watch: watch(line)
        rc = self.proc.wait(); self.proc = None
        return rc

    def engine(self, *a): return [sys.executable, '-B', str(HERE / 'nxbuild_batch.py'), *a]

    def run(self):
        try: self.steps()
        except SystemExit as e: self.say(f'STOPPED: {e}'); self.app.post('done', False)
        except Exception as e:
            import traceback; self.say(f'ERROR: {type(e).__name__}: {e}\n{traceback.format_exc()}'); self.app.post('done', False)

    def fail(self, text): raise SystemExit(text)

    def steps(self):
        keys = KEYS / 'prod.keys'
        if not keys.is_file(): self.fail('add prod.keys first')
        self.say(f'=== {self.nsp.name} → {self.dir}')
        info_f = self.dir / 'prepared.json'
        # 1. prepare (kept: a second Build continues from here)
        if info_f.is_file(): info = json.loads(info_f.read_text('utf-8')); self.say('1. prepare: already done')
        else:
            self.app.post('stage', '1/5 Reading the NSP (extract, survey, rewrite, find shaders)…')
            got = {}
            def watch(l):
                if l.startswith('PREPARED '): got.update(json.loads(l[9:]))
            rc = self.run_cmd([NSPB_PY, '-B', HERE / 'tools' / 'prepare.py', self.work, self.nsp, '--keys', keys], watch)
            if self.stopping: self.fail('stopped by you')
            if rc or not got: self.fail('reading the NSP failed: see the log above (the last [RED] or FAILED line says why)')
            info = got; info_f.write_text(json.dumps(info, indent=2), 'utf-8')
        n, prov = info['shaders'], info['provisional']
        batches = 1 if n <= SINGLE_LIMIT else -(-n // 9400)
        separate_romfs = info['romfs_bytes'] > ROMFS_LIMIT or batches > 1   # a big game's small IPA needs its game files in Documents too (that is where the app then reads the shader file)
        plan = (f'{info.get("name") or info["title_id"]} ({info["title_id"]})\n'
                f'Shaders: {n:,} → ' + ('one build, inside the IPA' if batches == 1 else f'{batches} batches of about {n // batches:,}, one shader file for the phone') + '\n'
                f'Game files: {info["romfs_bytes"] / 1e9:.2f} GB → ' + ('a separate file for the phone' if separate_romfs else 'inside the IPA') + '\n'
                + ('Profile: NEW GAME (best guess): it may not run on the phone.' if prov else 'Profile: known game (NX2Apple has a profile for it).'))
        self.say('2. plan:\n' + plan)
        if not self.app.ask('Start the build?', plan): self.fail('not started (your choice)')
        # 3. the engine project and its batches
        if not (self.proj / 'project.json').is_file():
            if self.run_cmd(self.engine('init', self.proj, '--game', info['title_id'], '--package', info['package'], '--profile', info['profile'])): self.fail('init failed')
        if not (self.proj / 'batches' / 'plan.json').is_file():
            if self.run_cmd(self.engine('plan', self.proj)): self.fail('plan failed')
        self.app.post('stage', '3/5 Building the shaders…')
        def watch_run(l):
            if 'WAITING: continue with batch' in l:
                nb = re.search(r'batch (\d+)\?', l)
                go = self.app.ask('Next batch?', f'A batch is done and added to the shader file.\nContinue with batch {nb.group(1) if nb else "?"} now?\n(No = stop here; Build again later goes on.)')
                subprocess.run(self.engine('continue' if go else 'stop', self.proj), creationflags=NOWIN)
        # the run goes in its own window (engine `start`): closing this window never stops a batch; its run.log is followed here
        runlog = self.proj / 'run.log'; at = runlog.stat().st_size if runlog.is_file() else 0
        if not (self.proj / 'running.lock').is_file():
            if self.run_cmd(self.engine('start', self.proj, *(['--ask'] if self.app.settings.get('ask') and batches > 1 else []))): self.fail('could not start the build')
        else: self.say('a build of this game is already running: following it')
        t0 = time.time(); seen_lock = False; failed = False
        while True:
            if runlog.is_file():
                with open(runlog, 'r', encoding='utf-8', errors='replace') as f:
                    f.seek(at); chunk = f.read(); at = f.tell()
                for l in chunk.splitlines():
                    if l.strip(): self.say('  ' + l)
                    if l.startswith('[FAILED]'): failed = True
                    watch_run(l)
            lock = (self.proj / 'running.lock').is_file(); seen_lock |= lock
            if (seen_lock and not lock) or (not seen_lock and time.time() - t0 > 60): break
            time.sleep(2)
        st = subprocess.run(self.engine('status', self.proj), capture_output=True, text=True, creationflags=NOWIN).stdout
        if failed: self.fail('the shader build stopped: see the log (nothing was deleted that was not checked)')
        if 'not started' in st or re.search(r': (built|checked)$', st, re.M): self.say('paused: press Build again to go on with the next batches'); self.app.post('done', False); return
        # 4. the IPA
        self.app.post('stage', '4/5 Making the IPA…')
        ipa = Path(self.app.settings['out']) / f'{re.sub(r"[^\w.-]+", "-", info.get("name") or self.nsp.stem).strip("-")}.ipa'   # the IPAs side by side in the output folder
        if ipa.exists(): self.say(f'4. IPA: {ipa} exists (delete it to make it again)')
        elif self.run_cmd(self.engine('ipa', self.proj, '--work', self.work, '--out', ipa, '--romfs', 'separate' if separate_romfs else 'bundle')): self.fail('the IPA step failed: see the log')
        # 5. what goes to the phone: the IPA, and for separate files a download page (one zip up to 2 GB, else one link per file)
        self.app.post('stage', '5/5 Done')
        tid = info['title_id']; files = {}
        if separate_romfs: files[f'games/{tid}/romfs.img'] = info['romfs']
        if batches > 1:
            shader = next((self.proj / 'shaders').glob('b-*.img'), None)
            if shader: files[f'games/{tid}/msl/{shader.name}'] = str(shader)
        out = [f'IPA: {ipa}', '   install it with iloader (the same Apple ID), over the old one; never delete the app first']
        if files:
            out.append('Files for the phone (once; they stay through reinstalls): the download link starts now')
            out += [f'   {d}  ←  {s}' for d, s in files.items()]
        out.append('Keep about 11 GB free on the phone while playing (the game\'s memory files).')
        self.say('DONE\n' + '\n'.join('  ' + x for x in out))
        self.app.post('done', True)
        if files: self.app.post('share', (info.get('name') or tid, tid, files))

    def stop(self):
        self.stopping = True
        if (self.proj / 'running.lock').is_file(): subprocess.run(self.engine('stop', self.proj), creationflags=NOWIN); self.say('stop asked: the running batch finishes, no new one starts')
        elif self.proc: self.proc.terminate(); self.say('stopped')


# NS Port Builder's look (frontend-qt nspb_qt/style.py): near-black, cream accent, Manrope
BG, SURFACE, CARD, BORDER, TEXT, MUTED, FAINT = '#000000', '#141416', '#1a1a1c', '#2c2c2e', '#f5f5f7', '#9e9ea6', '#73737a'
ACCENT, ACCENT_HOVER, ACCENT_INK, ACCENT_OFF = '#fff0d6', '#fff6e6', '#0d0d0f', '#3a3834'
GREEN, AMBER, RED, BTN, BTN_HOVER, FIELD = '#52d97a', '#ffbd38', '#ff6161', '#1b1b1c', '#242425', '#161617'


def load_manrope():   # private to this process (FR_PRIVATE), before Tk starts: then Tk knows the family
    f = HERE / 'assets' / 'Manrope.ttf'
    if os.name == 'nt' and f.is_file():
        try:
            import ctypes
            if ctypes.windll.gdi32.AddFontResourceExW(str(f), 0x10, 0): return 'Manrope'
        except Exception: pass
    return 'Segoe UI'


class Btn(tk.Label):
    """A flat button in NS Port Builder's style: kind 'accent' (cream, dark ink) or 'plain' (dark)"""
    def __init__(self, parent, text, command, kind='plain', font=None):
        self.kind, self.command, self.enabled = kind, command, True
        super().__init__(parent, text=text, font=font, padx=16, pady=8, cursor='hand2')
        self.bind('<Button-1>', lambda e: self.enabled and self.command()); self.bind('<Enter>', lambda e: self.paint(True)); self.bind('<Leave>', lambda e: self.paint(False))
        self.paint(False)
    def paint(self, hover):
        if self.kind == 'accent':
            bg = ACCENT_OFF if not self.enabled else ACCENT_HOVER if hover else ACCENT; fg = FAINT if not self.enabled else ACCENT_INK
        else:
            bg = BTN_HOVER if hover and self.enabled else BTN; fg = TEXT if self.enabled else FAINT
        self.config(bg=bg, fg=fg, highlightthickness=1, highlightbackground=BORDER if self.kind != 'accent' else bg)
    def set(self, enabled=None, text=None):
        if enabled is not None: self.enabled = enabled; self.config(cursor='hand2' if enabled else 'arrow')
        if text is not None: self.config(text=text)
        self.paint(False)


class App(tk.Tk):
    def __init__(self):
        fam = load_manrope()
        if os.name == 'nt':   # its own taskbar button and icon, not Python's
            try: import ctypes; ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('NXBuild.App')
            except Exception: pass
        super().__init__(); self.title('NXBuild'); self.configure(bg=BG)
        try: self.iconbitmap(default=str(HERE / 'assets' / 'nxbuild.ico'))   # the window, its dialogs and the taskbar
        except tk.TclError: pass
        w, h = min(1060, self.winfo_screenwidth() - 60), min(760, self.winfo_screenheight() - 110)   # fits above the taskbar
        self.geometry(f'{w}x{h}+{max(0, (self.winfo_screenwidth() - w) // 2)}+20'); self.minsize(760, 480)
        st = ttk.Style(self); st.theme_use('clam')   # a dark scrollbar (the plain Windows one is white)
        st.configure('Dark.Vertical.TScrollbar', background=CARD, troughcolor=SURFACE, bordercolor=SURFACE, arrowcolor=MUTED, lightcolor=CARD, darkcolor=CARD, gripcount=0)
        st.map('Dark.Vertical.TScrollbar', background=[('active', BTN_HOVER)])
        self.settings = load_settings(); self.q = queue.Queue(); self.job = None; self.share = None; self.last_share = None
        F = lambda size, w='normal': (fam, size, w); self.F = F
        # header
        head = tk.Frame(self, bg=BG); head.pack(fill='x', padx=22, pady=(18, 6))
        tk.Label(head, text='NXBuild', font=F(20, 'bold'), fg=TEXT, bg=BG).pack(side='left')
        tk.Label(head, text='  NSP in, iPhone files out', font=F(11), fg=MUTED, bg=BG).pack(side='left', pady=(8, 0))
        self.pill = tk.Label(head, text='●  Ready', font=F(10, 'bold'), fg=MUTED, bg=SURFACE, padx=12, pady=4); self.pill.pack(side='right')
        Btn(head, 'Setup', self.open_setup, font=F(10)).pack(side='right', padx=8)
        # cards
        body = tk.Frame(self, bg=BG); body.pack(fill='x', padx=22)
        def card(title):
            c = tk.Frame(body, bg=CARD, highlightthickness=1, highlightbackground=BORDER); c.pack(fill='x', pady=6)
            tk.Label(c, text=title.upper(), font=F(8, 'bold'), fg=FAINT, bg=CARD).pack(anchor='w', padx=14, pady=(10, 2))
            inner = tk.Frame(c, bg=CARD); inner.pack(fill='x', padx=14, pady=(0, 12)); return inner
        k = card('Keys (stored once)')
        self.keys_lbl = tk.Label(k, font=F(10), fg=MUTED, bg=CARD, anchor='w'); self.keys_lbl.pack(side='left', fill='x', expand=True)
        Btn(k, 'Add title.keys', lambda: self.add_key('title.keys'), font=F(10)).pack(side='right', padx=(6, 0))
        Btn(k, 'Add prod.keys', lambda: self.add_key('prod.keys'), font=F(10)).pack(side='right')
        g = card('Game')
        self.nsp = tk.StringVar(value=self.settings.get('last_nsp', ''))
        self.field(g, self.nsp).pack(side='left', fill='x', expand=True, ipady=6)
        Btn(g, 'Choose NSP…', self.pick_nsp, font=F(10)).pack(side='left', padx=(8, 0))
        o = card('Output folder (IPAs here; each game\'s work in a folder of its own)')
        self.out = tk.StringVar(value=self.settings['out'])
        self.field(o, self.out).pack(side='left', fill='x', expand=True, ipady=6)
        Btn(o, 'Choose…', self.pick_out, font=F(10)).pack(side='left', padx=(8, 0))
        Btn(o, 'Open', self.open_folder, font=F(10)).pack(side='left', padx=(6, 0))
        self.ask_var = tk.BooleanVar(value=self.settings.get('ask', True))
        tk.Checkbutton(body, text='Ask before every next batch (games over 10,000 shaders)', variable=self.ask_var, font=F(10), fg=MUTED, bg=BG, activebackground=BG,
                       activeforeground=TEXT, selectcolor=SURFACE, highlightthickness=0, bd=0).pack(anchor='w', pady=(4, 0))
        # actions
        bar = tk.Frame(self, bg=BG); bar.pack(fill='x', padx=22, pady=10)
        self.build_btn = Btn(bar, 'Build', self.build, kind='accent', font=F(12, 'bold')); self.build_btn.pack(side='left')
        self.stop_btn = Btn(bar, 'Stop after this step', self.stop, font=F(10)); self.stop_btn.pack(side='left', padx=8); self.stop_btn.set(False)
        self.share_btn = Btn(bar, 'Download link for the phone', self.toggle_share, font=F(10)); self.share_btn.pack(side='left'); self.share_btn.set(False)
        self.stage = tk.Label(bar, text='', font=F(10), fg=MUTED, bg=BG); self.stage.pack(side='left', padx=14)
        self.link = tk.Label(self, text='', font=F(12, 'bold'), fg=ACCENT, bg=BG, cursor='hand2'); self.link.pack(fill='x', padx=22)
        # live log
        lc = tk.Frame(self, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER); lc.pack(fill='both', expand=True, padx=22, pady=(6, 18))
        tk.Label(lc, text='LIVE LOG', font=F(8, 'bold'), fg=FAINT, bg=SURFACE).pack(anchor='w', padx=12, pady=(8, 0))
        self.text = tk.Text(lc, wrap='none', font=('Cascadia Mono', 9) if 'Cascadia Mono' in self.tk.call('font', 'families') else ('Consolas', 9),
                            bg=SURFACE, fg='#d8d8dc', insertbackground=TEXT, bd=0, highlightthickness=0, padx=10, pady=6)
        sb = ttk.Scrollbar(lc, command=self.text.yview, style='Dark.Vertical.TScrollbar'); self.text.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y'); self.text.pack(fill='both', expand=True)
        for tag, col in (('red', RED), ('ok', GREEN), ('warn', AMBER), ('step', ACCENT)): self.text.tag_configure(tag, foreground=col)
        self.refresh_keys(); self.after(100, self.pump); self.protocol('WM_DELETE_WINDOW', self.close); self.after(10, self.dark_title)
        self.after(600, lambda: self.open_setup(only_if_missing=True))   # first start on a new PC: show what is missing

    def dark_title(self, win=None):   # a dark title bar, as NS Port Builder's (Windows 10/11: DWMWA_USE_IMMERSIVE_DARK_MODE)
        win = win or self
        try:
            import ctypes
            h = ctypes.windll.user32.GetParent(win.winfo_id()); v = ctypes.c_int(1)
            for attr in (20, 19): ctypes.windll.dwmapi.DwmSetWindowAttribute(h, attr, ctypes.byref(v), ctypes.sizeof(v))
            win.withdraw(); win.deiconify()   # repaints the frame
        except Exception: pass

    def field(self, parent, var):
        return tk.Entry(parent, textvariable=var, font=self.F(10), bg=FIELD, fg=TEXT, insertbackground=TEXT, relief='flat', highlightthickness=1,
                        highlightbackground=BORDER, highlightcolor=ACCENT)

    def set_pill(self, text, col): self.pill.config(text=f'●  {text}', fg=col)

    # ---- keys, paths
    def refresh_keys(self):
        have = [k for k in ('prod.keys', 'title.keys') if (KEYS / k).is_file()]
        self.keys_lbl.config(text=('✓ stored: ' + ', '.join(have)) if have else 'none yet: add prod.keys (and title.keys if you have it)', fg=GREEN if 'prod.keys' in have else AMBER)
    def add_key(self, name):
        f = filedialog.askopenfilename(title=f'Choose {name}', filetypes=[('keys', '*.keys'), ('all', '*.*')])
        if not f: return
        KEYS.mkdir(parents=True, exist_ok=True); shutil.copy2(f, KEYS / name); self.refresh_keys(); self.log(f'{name} stored in {KEYS}')
    def pick_nsp(self):
        f = filedialog.askopenfilename(title='Choose the game', filetypes=[('Switch games', '*.nsp *.nsz *.xci *.nup'), ('all', '*.*')])
        if f: self.nsp.set(f)
    def pick_out(self):
        d = filedialog.askdirectory(title='Output folder')
        if d: self.out.set(d)
    def open_folder(self):
        d = Path(self.out.get())
        if d.exists(): os.startfile(d)

    # ---- setup: what NXBuild needs, with a button for what it can install itself
    def requirements(self):
        sys.path.insert(0, str(HERE / 'tools')); import importlib, setup_deps; importlib.reload(NP); importlib.reload(setup_deps)
        return setup_deps.requirements()
    def open_setup(self, only_if_missing=False):
        reqs = self.requirements(); missing = [r for r in reqs if not r[1]]
        if only_if_missing and not missing: return
        if getattr(self, 'setup_win', None) and self.setup_win.winfo_exists(): self.setup_win.destroy()
        w = self.setup_win = tk.Toplevel(self, bg=BG); w.title('NXBuild setup'); w.geometry(f'900x{min(700, self.winfo_screenheight() - 120)}'); w.transient(self)
        w.after(10, lambda: self.dark_title(w))
        try: w.iconbitmap(str(HERE / 'assets' / 'nxbuild.ico'))
        except tk.TclError: pass
        F = self.F
        tk.Label(w, text='Setup', font=F(18, 'bold'), fg=TEXT, bg=BG).pack(anchor='w', padx=22, pady=(16, 0))
        tk.Label(w, text='What NXBuild needs on this PC. Green is ready; for the rest, the button installs it or the link says where to get it.',
                 font=F(10), fg=MUTED, bg=BG, wraplength=840, justify='left').pack(anchor='w', padx=22, pady=(2, 10))
        bar = tk.Frame(w, bg=BG); bar.pack(fill='x', side='bottom', padx=22, pady=(10, 16))
        Btn(bar, 'Check again', self.open_setup, font=F(10)).pack(side='left')
        Btn(bar, f'Open {NP.NXB_HOME.name} folder', lambda: (NP.NXB_HOME.mkdir(parents=True, exist_ok=True), os.startfile(NP.NXB_HOME)), font=F(10)).pack(side='left', padx=8)
        Btn(bar, 'Close', w.destroy, font=F(10)).pack(side='right')
        if not missing: tk.Label(bar, text='Everything is ready.', font=F(10, 'bold'), fg=GREEN, bg=BG).pack(side='left', padx=12)
        outer = tk.Frame(w, bg=CARD, highlightthickness=1, highlightbackground=BORDER); outer.pack(fill='both', expand=True, padx=22)
        cv = tk.Canvas(outer, bg=CARD, highlightthickness=0, bd=0); sb = ttk.Scrollbar(outer, command=cv.yview, style='Dark.Vertical.TScrollbar')
        cv.configure(yscrollcommand=sb.set); sb.pack(side='right', fill='y'); cv.pack(side='left', fill='both', expand=True)
        box = tk.Frame(cv, bg=CARD); win = cv.create_window((0, 0), window=box, anchor='nw')   # the list scrolls when it is taller than the window
        box.bind('<Configure>', lambda e: cv.configure(scrollregion=cv.bbox('all'))); cv.bind('<Configure>', lambda e: cv.itemconfigure(win, width=e.width))
        w.bind('<MouseWheel>', lambda e: cv.yview_scroll(int(-e.delta / 120), 'units'))
        actions = {'nx2apple': ('Get NX2Apple', 'nx2apple'), 'chain': ('Get NX2Apple', 'nx2apple'), 'xlate': ('Build translator', 'xlate'), 'spirv': ('Build SPIRV-Cross', 'spirv')}
        for n, (key, ok, what, todo, url) in enumerate(reqs, 1):
            row = tk.Frame(box, bg=CARD); row.pack(fill='x', padx=14, pady=5)
            tk.Label(row, text=f'{n:>2}', font=F(9), fg=FAINT, bg=CARD, width=3).pack(side='left', anchor='n')
            tk.Label(row, text='●', font=F(12), fg=GREEN if ok else RED, bg=CARD).pack(side='left', anchor='n')
            col = tk.Frame(row, bg=CARD); col.pack(side='left', fill='x', expand=True, padx=8)
            tk.Label(col, text=what, font=F(10, 'normal' if ok else 'bold'), fg=TEXT if ok else ACCENT, bg=CARD, anchor='w', justify='left', wraplength=560).pack(anchor='w')
            if ok: continue
            tk.Label(col, text='→ ' + todo, font=F(9), fg=MUTED, bg=CARD, anchor='w', justify='left', wraplength=560).pack(anchor='w')
            if key in actions:
                label, cmd = actions[key]; Btn(row, label, lambda c=cmd: self.run_setup(c), kind='accent', font=F(10, 'bold')).pack(side='right')
            elif key == 'keys': Btn(row, 'Add prod.keys', lambda: (self.add_key('prod.keys'), self.open_setup()), font=F(10)).pack(side='right')
            if url: Btn(row, 'Download page', lambda u=url: os.startfile(u), font=F(10)).pack(side='right', padx=(0, 6))

    def run_setup(self, cmd):
        if getattr(self, 'setup_busy', False): return
        self.setup_busy = True; self.set_pill(f'Setup: {cmd}', AMBER); self.log(f'=== setup: {cmd} (this can take several minutes)')
        def go():
            p = subprocess.Popen([sys.executable, '-B', str(HERE / 'tools' / 'setup_deps.py'), cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, encoding='utf-8', errors='replace', creationflags=NOWIN, env=dict(os.environ, PYTHONIOENCODING='utf-8'))
            for line in p.stdout:
                if line.strip(): self.post('log', '[setup] ' + line.rstrip())
            rc = p.wait(); self.post('setupdone', (cmd, rc))
        threading.Thread(target=go, daemon=True).start()

    # ---- the build
    def build(self):
        if self.job and self.job.is_alive(): return
        if not Path(self.nsp.get()).is_file(): messagebox.showerror('NXBuild', 'Choose the game\'s NSP first.'); return
        if not (KEYS / 'prod.keys').is_file(): messagebox.showerror('NXBuild', 'Add prod.keys first (once).'); return
        if [r for r in self.requirements() if not r[1]]:
            messagebox.showerror('NXBuild', 'Something NXBuild needs is missing: see Setup.'); self.open_setup(); return
        self.settings.update(out=self.out.get(), ask=self.ask_var.get(), last_nsp=self.nsp.get()); save_settings(self.settings)
        self.job = Job(self, self.nsp.get()); self.build_btn.set(False); self.stop_btn.set(True); self.set_pill('Building', AMBER); self.job.start()
    def stop(self):
        if self.job: threading.Thread(target=self.job.stop, daemon=True).start()

    # ---- the phone: a download page with the game's separate files
    def start_share(self, spec):
        name, tid, files = spec; ip = lan_ip()
        if not ip: self.log('[RED] no network address: is the PC on Wi-Fi?'); return
        self.stop_share()
        args = [sys.executable, '-B', str(HERE / 'tools' / 'share_games.py'), ip, '8000', tid, name] + [f'{d}={s}' for d, s in files.items()]
        self.share = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', creationflags=NOWIN)
        self.last_share = spec; self.share_btn.set(True, 'Stop the download link')
        def follow(p=self.share):
            for line in p.stdout:
                line = line.rstrip()
                if line: self.post('log', '[link] ' + line)
                if line.startswith('LINK '): self.post('link', line[5:].split()[0])
        threading.Thread(target=follow, daemon=True).start()
    def stop_share(self):
        if self.share and self.share.poll() is None: self.share.terminate(); self.log('download link stopped')
        self.share = None; self.link.config(text='')
        if self.last_share: self.share_btn.set(True, 'Download link for the phone')
    def toggle_share(self):
        if self.share and self.share.poll() is None: self.stop_share()
        elif self.last_share: self.start_share(self.last_share)

    # ---- thread -> window
    def post(self, kind, value): self.q.put((kind, value))
    def ask(self, title, text):
        ev, box = threading.Event(), {}
        self.post('ask', (title, text, ev, box)); ev.wait(); return box.get('yes', False)
    def log(self, line):
        tag = ('red' if re.search(r'\[RED\]|FAILED|ERROR|STOPPED', line) else 'ok' if re.search(r'PASS|ALL CHECKS PASSED|DONE|OK: ', line)
               else 'warn' if 'NEW GAME' in line or 'WAITING' in line else 'step' if re.match(r'\[[\d:]+\] (\d\.|===)', line) else None)
        self.text.insert('end', line + '\n', tag); self.text.see('end')
    def pump(self):
        try:
            while True:
                kind, v = self.q.get_nowait()
                if kind == 'log': self.log(v)
                elif kind == 'stage': self.stage.config(text=v)
                elif kind == 'ask':
                    title, text, ev, box = v; box['yes'] = messagebox.askyesno(title, text); ev.set()
                elif kind == 'done':
                    self.build_btn.set(True); self.stop_btn.set(False); self.stage.config(text='')
                    self.set_pill('Done' if v else 'Stopped', GREEN if v else RED)
                elif kind == 'share': self.start_share(v)
                elif kind == 'setupdone':
                    self.setup_busy = False; cmd, rc = v; self.set_pill('Ready' if not rc else f'Setup {cmd} failed', GREEN if not rc else RED)
                    self.log(f'setup {cmd}: ' + ('done' if not rc else 'FAILED (see the lines above)')); self.open_setup()
                elif kind == 'link':
                    self.link.config(text=f'On the iPhone (same Wi-Fi), open in Safari:   {v}')
                    self.link.bind('<Button-1>', lambda e, u=v: (self.clipboard_clear(), self.clipboard_append(u), self.log(f'copied {u}')))
        except queue.Empty: pass
        self.after(100, self.pump)
    def close(self):
        if self.job and self.job.is_alive() and not messagebox.askyesno('NXBuild', 'A build is running. Close the window anyway?\n(A running batch keeps going in its own window; Build again later continues.)'): return
        if self.share and self.share.poll() is None and not messagebox.askyesno('NXBuild', 'The download link is on. Close it (a download still running stops)?'): return
        self.stop_share(); self.destroy()


if __name__ == '__main__':
    App().mainloop()
