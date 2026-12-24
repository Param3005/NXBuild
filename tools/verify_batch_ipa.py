#!/usr/bin/env python3
"""Verify that an IPA holds one compiled batch completely, before that batch's build folders are deleted.

  py -3.12 verify_batch_ipa.py <ipa> <batch ios-output image> <manifest batch-NN.txt> [--audit validation-results.csv] [--mac <mac-cache image> --sample N]

1. every file of the batch image is in the IPA's image with the same SHA256, and nothing else is (whole shaders, tool check)
2. every key of the manifest is present
3. with --audit: every _b.metallib in the IPA has the SHA256 that passed metallib --app-store-validate
4. with --mac: N random shaders' sources compiled again the way the iOS build does (ios_metal: unused-temporary cleanup, same flags), warnings counted
Reads only; compiler scratch files go to a temporary folder that is removed.
"""
import argparse, collections, concurrent.futures as cf, csv, hashlib, os, random, re, subprocess, sys, tempfile
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent)); import merge_shader_ipas as M

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('ipa'); ap.add_argument('image'); ap.add_argument('manifest')
    ap.add_argument('--audit'); ap.add_argument('--mac'); ap.add_argument('--sample', type=int, default=300)
    a = ap.parse_args(); bad = 0
    def result(ok, text):
        nonlocal bad; bad += not ok; print(('PASS ' if ok else 'FAIL ') + text, flush=True)

    ipa, img = M.Source(a.ipa).scan(), M.Source(a.image).scan()
    result(not ipa.problems and not img.problems, f'every shader whole: IPA {len(ipa.keys):,}, batch {len(img.keys):,}, incomplete {len(ipa.problems) + len(img.problems)}')
    missing = [n for n in img.files if ipa.digests.get(n) != img.digests[n]]
    extra = [n for n in ipa.files if n not in img.files and M.NAME.fullmatch(n) and n[:16] in img.keys]
    result(not missing and not extra, f'all {len(img.files):,} files of the batch are in the IPA with identical bytes (different or missing {len(missing)}, extra files for its shaders {len(extra)})')
    want = set(Path(a.manifest).read_text('ascii').lower().split())
    result(want <= ipa.keys, f'{Path(a.manifest).name}: {len(want & ipa.keys):,} / {len(want):,} keys present')
    kinds = collections.Counter(re.sub(r'^[0-9a-f]{16}', '', n) for n in ipa.files if n[:16] in img.keys)
    print('     files per kind: ' + ', '.join(f'{k} {v:,}' for k, v in sorted(kinds.items())), flush=True)

    if a.audit:
        rows = {r['filename']: r for r in csv.DictReader(open(a.audit, encoding='utf-8-sig'))}
        side = any(not n.endswith('_b.metallib') for n in rows)   # an audit_metallibs.py audit covers the side libraries too
        libs = [n for n in ipa.files if n.endswith('.metallib' if side else '_b.metallib') and n[:16] in img.keys]
        ok = [n for n in libs if n in rows and rows[n]['result'] == 'PASS' and rows[n]['exit_code'] == '0' and bytes.fromhex(rows[n]['sha256']) == ipa.digests[n]]
        result(len(ok) == len(libs) == len(rows), f'metallib audit: {len(ok):,} of {len(libs):,} shader libraries in the IPA are byte-identical to ones that PASSED --app-store-validate ({len(rows):,} audit rows)')

    if a.mac:
        sys.path.insert(0, str(M.ENGINE / 'dm/ios/tools')); sys.path.insert(0, str(M.ENGINE / 'dm/gfx/tools'))
        import dmsh_rewrite, ios_metal
        mac = M.Source(a.mac); keys = sorted(k for k in img.keys if k + '_b.metal' in mac.files)
        random.seed(20261218); pick = random.sample(keys, min(a.sample, len(keys)))
        with open(a.mac, 'rb') as f: src = {k: (f.seek(mac.files[k + '_b.metal'][0]), f.read(mac.files[k + '_b.metal'][1]))[1].decode('utf-8') for k in pick}
        with tempfile.TemporaryDirectory(prefix='verify-metal-') as td:
            def one(k):
                p = os.path.join(td, k + '.metal'); Path(p).write_text(dmsh_rewrite.remove_unused_scalar_temporaries(src[k]), 'utf-8', newline='\n')
                r = subprocess.run(ios_metal.METAL + ios_metal.DEPTH + [p, '-o', os.path.join(td, k + '.air')], capture_output=True, text=True, errors='replace')
                os.unlink(p)
                return k, r.returncode, re.findall(r'warning: (.*?)(?: \[(-W[\w-]+)\])?$', r.stderr, re.M)
            with cf.ThreadPoolExecutor(os.cpu_count()) as ex: out = list(ex.map(one, pick))
        failed = [k for k, rc, _ in out if rc]
        warn = collections.Counter((w[1] or w[0][:60]) for _, _, ws in out for w in ws)
        bmix = sum(1 for k in pick if re.search(r'\bdm_bmix\b', src[k]) and 'unused' in ' '.join(w[0] for kk, _, ws in out if kk == k for w in ws))
        result(not failed, f'{len(pick)} random shaders recompiled as the iOS build does: {len(pick) - len(failed)} compiled, {len(failed)} failed')
        print(f'     shaders with any warning: {sum(1 for _, _, ws in out if ws)} of {len(pick)}; warnings by kind: ' + (', '.join(f'{k} {v}' for k, v in warn.most_common(12)) or 'none'), flush=True)
        for name, flag in (('unused variable', '-Wunused-variable'), ('uninitialized', '-Wsometimes-uninitialized'), ('unused function (dm_bmix)', '-Wunused-function')):
            n = sum(v for k, v in warn.items() if flag in k or name.split()[0] in k)
            print(f'     {name}: {n}', flush=True)
    print('\nALL CHECKS PASSED' if not bad else f'\n{bad} CHECK(S) FAILED', flush=True)
    sys.exit(1 if bad else 0)

if __name__ == '__main__':
    main()
