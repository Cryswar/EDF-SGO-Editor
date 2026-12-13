"""EDF SGO Editor - local web server (Python 3 standard library only). Works for EDF 4.1 and EDF 5.

Run launcher.py EDF41 or launcher.py EDF5. Legacy SGOEDITOR_GAME launchers also work.

Only listens on localhost. Every save first copies the current file to the backups folder.
Vanilla files are read straight out of the game's Root.cpk (read-only); saving one writes the
edited copy into Mods/ (the ModLoader then uses it instead of the archive copy).
"""
import json
import os
import re
import shutil
import struct
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import cpk
import sgo
import textsync
from sgo import Node, PTR, INT, FLOAT, STRING, DATA, TYPE_NAMES, TYPE_IDS, f32

HERE = os.path.dirname(os.path.abspath(__file__))

from edfpaths import child, mod_path, game_name
from launcher import DATA as USER_ROOT, VERSION, resolve, read_json, write_json, remember

GAME, PROFILE = resolve(os.getenv('SGOEDITOR_PROFILE'), interactive=__name__ == '__main__')
FEATURES = PROFILE['features']
USER = USER_ROOT / PROFILE['id']
LABEL_FILE = USER / 'labels.json'
MODS = os.environ.get('SGOEDITOR_MODS') or child(GAME, 'Mods')
BACKUPS = os.environ.get('SGOEDITOR_BACKUPS') or str(USER / 'backups')
PORT = int(os.environ.get('SGOEDITOR_PORT', PROFILE['port']))

WEAPONTABLE = PROFILE['table']
WEAPONTEXT = PROFILE['text']
CONFIG = 'DEFAULTPACKAGE/CONFIG.SGO'
TEXTTABLE = PROFILE['texttable']

_lock = threading.Lock()
_cache = {}  # relpath -> (mtime, size, SGO); vanilla entries are keyed 'vanilla:' + PATH
_cpks = None
_names = {}  # mods path (lower) -> (mtime, size, english name), for weapons not in the table
_vnames = {}  # vanilla path (upper) -> english name, for weapons not in the table
SGO_EXTS = ('.SGO', '.TXT_SGO')


def cpks():
    """Game archives holding the vanilla files, opened once. A missing archive is skipped."""
    global _cpks
    if _cpks is None:
        _cpks = []
        try:
            _cpks = cpk.open_game_cpks(GAME, [game_name(child(GAME, 'Root.cpk'))])
        except Exception:
            traceback.print_exc()
    return _cpks


def vkey(rel):
    return rel.replace('\\', '/').lstrip('/').upper()


def vanilla_has(rel):
    return any(c.has(vkey(rel)) for c in cpks())


def vanilla_bytes(rel):
    for c in cpks():
        if c.has(vkey(rel)):
            return c.read(vkey(rel)), c.files[vkey(rel)][3]
    raise FileNotFoundError(rel)


def vanilla_doc(rel):
    """The archive copy only (never the Mods one), parsed and cached. None if not in the archive."""
    key = 'pristine:' + vkey(rel)
    c = _cache.get(key)
    if c:
        return c[2]
    if not vanilla_has(rel):
        return None
    s = sgo.SGO.parse(vanilla_bytes(rel)[0])
    _cache[key] = (None, None, s)
    return s


# --------------------------------------------------------------------------- helpers
def safe_path(rel):
    return mod_path(MODS, rel)


def find_ci(rel):
    full = safe_path(rel)
    return full if os.path.isfile(full) else None


def load_doc(rel):
    """(SGO, source, canonical path). The Mods copy wins; otherwise the vanilla copy from Root.cpk."""
    full = find_ci(rel)
    if full:
        return load_cached(rel), 'mods', os.path.relpath(full, MODS).replace('\\', '/')
    key = 'vanilla:' + vkey(rel)
    c = _cache.get(key)
    if c:
        return c[2], 'vanilla', c[1]
    data, disp = vanilla_bytes(rel)
    s = sgo.SGO.parse(data)
    _cache[key] = (None, disp, s)
    return s, 'vanilla', disp


def load_cached(rel):
    full = find_ci(rel)
    if not full:
        return load_doc(rel)[0]
    st = os.stat(full)
    key = os.path.relpath(full, MODS).replace('\\', '/').lower()
    c = _cache.get(key)
    if c and c[0] == st.st_mtime and c[1] == st.st_size:
        return c[2]
    s = sgo.SGO.load(full)
    _cache[key] = (st.st_mtime, st.st_size, s)
    return s


def try_doc(rel):
    try:
        return load_doc(rel)[0]
    except Exception:
        return None


def short_float(x):
    """Shortest decimal that round-trips to the same float32 (so 0.05 shows as 0.05)."""
    if x != x or x in (float('inf'), float('-inf')):
        return None
    for p in range(1, 10):
        s = '%.*g' % (p, x)
        if f32(float(s)) == x:
            return float(s)
    return x


def node_to_json(n, blob_preview=None):
    if n.t == PTR:
        return {'t': 'ptr', 'v': [node_to_json(c, blob_preview) for c in n.v]}
    if n.t == FLOAT:
        return {'t': 'float', 'v': short_float(n.v)}
    if n.t == DATA:
        a, c = n.v
        j = {'t': 'data', 'ref': [a, c], 'len': c}
        if blob_preview is not None:
            j['head'] = blob_preview[a:a + min(c, 16)].hex()
        return j
    return {'t': TYPE_NAMES[n.t], 'v': n.v}


def plain(n):
    """Node -> plain Python value (lists / numbers / strings; blobs become ('data', len))."""
    return n.to_py()


def json_plain(j):
    """Editor JSON node -> plain Python value."""
    if j['t'] == 'ptr':
        return [json_plain(c) for c in j['v']]
    if j['t'] == 'data':
        return ('data', j.get('len', 0))
    if j['t'] == 'float':
        return f32(float(j['v']))
    if j['t'] == 'int':
        return int(j['v'])
    return j['v']


def doc_dict(s):
    return {n: plain(s.vars[i]) for n, i in s.names}


def json_to_node(j, old):
    """Build/merge a Node from editor JSON. Reuses `old` where shape matches (keeps offsets)."""
    t = TYPE_IDS[j['t']]
    if old is not None and old.t == t:
        if t == PTR:
            vals = j['v']
            if len(vals) == len(old.v):
                old.v = [json_to_node(c, o) for c, o in zip(vals, old.v)]
                return old
            # length changed: rebuild children, reuse matching prefix nodes' contents
            return Node(PTR, [json_to_node(c, old.v[i] if i < len(old.v) else None) for i, c in enumerate(vals)])
        if t == DATA:
            old.v = tuple(j['ref'])
            return old
        old.v = coerce(t, j['v'])
        return old
    if t == PTR:
        return Node(PTR, [json_to_node(c, None) for c in j['v']])
    if t == DATA:
        return Node(DATA, tuple(j['ref']))
    return Node(t, coerce(t, j['v']))


def coerce(t, v):
    if t == INT:
        if isinstance(v, str):
            v = v.strip()
            v = int(v, 0) if v else 0
        v = int(v)
        if not -2**31 <= v < 2**32:
            raise ValueError('int out of range: %s' % v)
        if v >= 2**31:
            v -= 2**32
        return v
    if t == FLOAT:
        return f32(float(v))
    if t == STRING:
        return '' if v is None else str(v)
    raise ValueError('bad type')


def kind_of(rel):
    r = rel.replace('\\', '/').lower()
    if r.startswith('weapon/_weapontable') or r.startswith('weapon/weapontable'):
        return 'weapontable'
    if r.startswith('weapon/_weapontext') or r.startswith('weapon/weapontext'):
        return 'weapontext'
    if r.startswith('weapon/'):
        return 'weapon'
    if r.startswith('object/'):
        return 'object'
    if r.endswith('config.sgo') or r.endswith('package.sgo') or '/config.' in r:
        return 'config'
    return 'other'


def labels():
    with open(os.path.join(HERE, 'labels.json'), encoding='utf-8') as f:
        base = json.load(f)
    def merge(dst, updates):
        for key, value in updates.items():
            if value is None:
                dst.pop(key, None)
            elif isinstance(value, dict) and isinstance(dst.get(key), dict):
                merge(dst[key], value)
            else:
                dst[key] = value
    merge(base, read_json(LABEL_FILE))
    return base


def backup(full):
    rel = os.path.relpath(full, MODS)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    dst = os.path.join(BACKUPS, os.path.dirname(rel))
    os.makedirs(dst, exist_ok=True)
    base, ext = os.path.splitext(game_name(rel))
    out = os.path.join(dst, '%s.%s%s' % (base, stamp, ext))
    n = 1
    while os.path.exists(out):
        out = os.path.join(dst, '%s.%s-%d%s' % (base, stamp, n, ext))
        n += 1
    shutil.copy2(full, out)
    return os.path.abspath(out)


def write_sgo(rel, s):
    full = safe_path(rel)
    data = s.to_bytes()
    sgo.SGO.parse(data)  # must re-parse before touching disk
    bk = backup(full) if os.path.exists(full) else None
    os.makedirs(os.path.dirname(full), exist_ok=True)
    _cache.pop('vanilla:' + vkey(rel), None)  # from now on the Mods copy is the one in use
    tmp = full + '.sgoeditor-tmp'
    with open(tmp, 'wb') as f:
        f.write(data)
    os.replace(tmp, full)
    # refresh cache from the bytes we wrote (keeps in-place patching possible next time)
    st = os.stat(full)
    key = os.path.relpath(full, MODS).replace('\\', '/').lower()
    _cache[key] = (st.st_mtime, st.st_size, sgo.SGO.parse(data))
    return bk, len(data)


# --------------------------------------------------------------------------- weapon level math
def game_level(raw):
    """In-game 'Lv' shown for a weapon-table level value.

    EDF41.exe (FUN_14047e520 @ 0x14047ed1c) and EDF5.exe (@ 0x1400919a1) both compute, in single
    precision (movss / mulss 0.25 / mulss 100.0 / cvttss2si):  (int)(level * 0.25f * 100.0f), clamped at 0.
    i.e. displayed Lv = table value x 25, truncated toward zero - so 0.94 (23.4999...) shows Lv23.
    """
    v = f32(f32(raw * 0.25) * 100.0)
    return max(0, int(v))


def raw_for_level(lv):
    """Smallest 'nice' float32 table value that displays as Lv `lv`."""
    x = f32(lv / 25.0)
    for _ in range(64):
        if game_level(x) >= lv:
            return x
        x = struct.unpack('<f', struct.pack('<i', struct.unpack('<i', struct.pack('<f', x))[0] + 1))[0]
    return x


# --------------------------------------------------------------------------- weapon text
def text_path(lang):
    return PROFILE['text_pattern'] % lang if PROFILE['text_pattern'] else WEAPONTEXT


def text_rows(s):
    return s.vars[s.var_index('text_table')].v


def row_name(trow, lang='EN'):
    """Display name in a text row. EDF5: [name, description, stats]; EDF4.1: [jp, ?, en, ...]."""
    try:
        if PROFILE['text_pattern']:
            return trow.v[0].v
        return trow.v[2].v if lang == 'EN' else trow.v[0].v
    except (AttributeError, IndexError):
        return ''


def table_rows():
    t = load_cached(WEAPONTABLE)
    return t, t.vars[t.var_index('table')].v


def table_lookup():
    """weapon file basename (lower, no ext) -> (row index, id, level, english name, star caps, category)."""
    try:
        _, rows = table_rows()
    except Exception:
        return {}
    try:
        trows = text_rows(load_cached(WEAPONTEXT))
    except Exception:
        trows = []
    out = {}
    for i, r in enumerate(rows):
        try:
            path = r.v[1].v
            base = os.path.splitext(game_name(path))[0].lower()
            name = row_name(trows[i]) if i < len(trows) else ''
            stars = plain(r.v[6]) if len(r.v) > 6 and r.v[6].t == PTR else None
            out.setdefault(base, (i, r.v[0].v, r.v[4].v, name, stars, r.v[2].v))
        except Exception:
            pass
    return out


def object_info(path):
    """Summary of an object SGO referenced by a weapon (summoned vehicle, bomber...)."""
    rel = 'OBJECT/' + game_name(path)
    try:
        s, src, relc = load_doc(rel)
    except Exception:
        return {'path': path, 'missing': True}
    d = {}
    for k in ('game_object_durability', 'game_object_level_adjust', 'xgs_scene_object_class'):
        n = s.get(k)
        if n is not None and n.t != PTR:
            d[k] = short_float(n.v) if n.t == FLOAT else n.v
    return {'path': path, 'file': relc, 'src': src, 'hp': d.get('game_object_durability'),
            'level_adjust': d.get('game_object_level_adjust'), 'cls': d.get('xgs_scene_object_class')}


def object_hp(path):
    return object_info(path).get('hp')


def weapon_ref_info(path):
    rel = 'WEAPON/' + game_name(path)
    try:
        s, src, relc = load_doc(rel)
    except Exception:
        return {'path': path, 'missing': True}
    d = doc_dict(s)
    return {'path': path, 'file': relc, 'src': src, 'name': own_name(s),
            'damage': textsync.base(d.get('AmmoDamage')), 'cls': d.get('AmmoClass'),
            'count': textsync.base(d.get('AmmoCount'))}


def refs_in(v, out):
    if isinstance(v, str):
        low = v.replace('\\', '/').lower()
        if low.startswith('app:/object/') and low.endswith('.sgo'):
            out['objects'].setdefault(v, None)
        elif low.startswith('app:/weapon/') and low.endswith('.sgo'):
            out['weapons'].setdefault(v, None)
    elif isinstance(v, list):
        for x in v:
            refs_in(x, out)


def weapon_refs(d):
    out = {'objects': {}, 'weapons': {}}
    refs_in(d.get('Ammo_CustomParameter'), out)
    for k in out['objects']:
        out['objects'][k] = object_info(k)
    for k in list(out['weapons'])[:24]:
        out['weapons'][k] = weapon_ref_info(k)
    return out


def text_context(rel, d, ref_d=None):
    """Text row + regeneration plan for weapon file `rel` with (possibly edited) values `d`.
    ref_d: the weapon the current text was written for (default: the saved file); lets a line with no vanilla
    counterpart (renamed in the editor, new weapon) find which field it shows."""
    if not FEATURES['textSync']:
        return None
    base = os.path.splitext(game_name(rel))[0].lower()
    info = table_lookup().get(base)
    if not info:
        return None
    i = info[0]
    try:
        trows = text_rows(load_cached(WEAPONTEXT))
    except Exception as e:
        return {'error': 'weapon text: %s' % e}
    if i >= len(trows):
        return {'error': 'weapon text has no row %d' % i}
    cur_row = plain(trows[i])
    # vanilla pair: archive weapon + archive text row, if the archive table has the same weapon in row i;
    # for a weapon added by cloning, the pair of the vanilla weapon its text lines were copied from
    van_d = van_row = None
    vt = vanilla_doc(WEAPONTABLE)
    vx = vanilla_doc(WEAPONTEXT)
    if vt is not None and vx is not None:
        vrows = vt.vars[vt.var_index('table')].v
        vtrows = text_rows(vx)
        _, rows = table_rows()
        vw = vanilla_doc(rel)
        if vw is not None and i < len(vrows) and i < len(vtrows) and vrows[i].v[0].v == rows[i].v[0].v:
            van_d, van_row = doc_dict(vw), plain(vtrows[i])
        else:
            origin = clones_meta().get(rows[i].v[0].v, {}).get('text_from')
            j = vanilla_row_of(origin)
            if j is not None and j < len(vtrows):
                ow = vanilla_doc('WEAPON/' + game_name(vrows[j].v[1].v))
                if ow is not None:
                    van_d, van_row = doc_dict(ow), plain(vtrows[j])
    if ref_d is None:
        try:
            ref_d = doc_dict(load_cached(rel))
        except Exception:
            ref_d = None
    items = textsync.plan_row(d, cur_row, van_d, van_row, {'object_hp': object_hp, 'ref_d': ref_d})
    # which tuple values are ints (JSON loses the difference; ints round half up in game)
    ints = []
    try:
        for st in trows[i].v[2].v:
            ints.append([a.t == PTR and len(a.v) == 6 and a.v[0].t == INT for a in st.v[2:]] if st.t == PTR else [])
    except (AttributeError, IndexError):
        pass
    meta = clone_meta(table_rows()[1][i].v[0].v)
    return {'row': i, 'name': cur_row[0] if cur_row else '', 'desc': cur_row[1] if len(cur_row) > 1 else '',
            'stats': cur_row[2] if len(cur_row) > 2 else [], 'ints': ints, 'items': items,
            'has_vanilla': van_d is not None, 'changes': sum(1 for x in items if x.get('changed')),
            'clone': meta}


def edit_text(rel, name=None, desc=None, lang='EN', stats=None, owned=None, lines=None):
    """Write a weapon's menu name / description into one language's WEAPONTEXT row.
    stats: optional [[label, value], ...] of plain-text stat lines (support equipment). With `owned` (the labels
    the editor generates) they are merged into the row; without it they replace all its stat lines.
    lines: optional [{i, label?, fmt?, del?}, ...] edits of existing stat lines by index (label / the text around
    the numbers / remove). The number tuples stay as they are."""
    base = os.path.splitext(game_name(rel))[0].lower()
    info = table_lookup().get(base)
    if not info:
        raise ValueError('%s has no weapon table row, so it has no menu text' % rel)
    p = text_path(lang)
    s = try_doc(p)
    rows = text_rows(s)
    row = rows[info[0]]
    n = 0
    for k, val in ((0, name), (1, desc)):
        if val is None:
            continue
        val = str(val).replace('\r\n', '\n')
        if row.v[k].t != STRING:
            raise ValueError('text row %d entry %d is not a string' % (info[0], k))
        if row.v[k].v != val:
            row.v[k].v = val
            n += 1
    if lines:
        if len(row.v) < 3 or row.v[2].t != PTR:
            raise ValueError('text row %d has no stat list' % info[0])
        L = row.v[2].v
        drop = set()
        for e in lines:
            i = int(e['i'])
            if not 0 <= i < len(L) or L[i].t != PTR or not L[i].v or L[i].v[0].t != STRING:
                raise ValueError('stat line %d does not exist in text row %d' % (i, info[0]))
            st = L[i]
            if e.get('label') is not None and st.v[0].v != str(e['label']):
                st.v[0].v = str(e['label'])
                n += 1
            if e.get('fmt') is not None:
                fmt = str(e['fmt'])
                if len(st.v) < 2 or st.v[1].t != STRING:
                    raise ValueError('stat line %d (%s) has no text to edit' % (i, st.v[0].v))
                nargs = len(st.v) - 2
                bad = [k for k in re.findall(r'\$(\d)', fmt) if int(k) >= nargs]
                if bad:
                    raise ValueError('stat line "%s": $%s does not exist (this line has %d number%s)'
                                     % (st.v[0].v, bad[0], nargs, '' if nargs == 1 else 's'))
                if st.v[1].v != fmt:
                    st.v[1].v = fmt
                    n += 1
            if e.get('del'):
                drop.add(i)
        if drop:
            row.v[2].v = [st for i, st in enumerate(L) if i not in drop]
            n += len(drop)
    if stats is not None:
        new = [[str(l), str(v)] for l, v in stats]
        if len(row.v) < 3 or row.v[2].t != PTR:
            raise ValueError('text row %d has no stat list' % info[0])
        if owned is not None:
            # merge: lines the editor generates (labels in `owned`) are replaced in place, dropped when no
            # longer generated, or appended when new; every other line (e.g. a core's "Maximum Energy $0")
            # is kept exactly as it is
            want = dict(new)
            owned_set = set(owned) | set(want)
            out, seen = [], set()
            for st in row.v[2].v:
                lab = st.v[0].v if st.t == PTR and st.v and st.v[0].t == STRING else None
                if lab in want:
                    if lab not in seen:
                        out.append(Node(PTR, [Node(STRING, lab), Node(STRING, want[lab])]))
                        seen.add(lab)
                elif lab not in owned_set:
                    out.append(st)
            out += [Node(PTR, [Node(STRING, l), Node(STRING, v)]) for l, v in new if l not in seen]
            merged = Node(PTR, out)
        else:
            merged = Node(PTR, [Node(PTR, [Node(STRING, l), Node(STRING, v)]) for l, v in new])
        if json_plain(node_to_json(row.v[2])) != json_plain(node_to_json(merged)):
            row.v[2] = merged
            n += 1
    if not n:
        return None
    bk, size = write_sgo(p, s)
    return {'lang': lang, 'file': p, 'backup': bk, 'fields': n}


def sync_text(rel, d, langs=None, ref_d=None):
    """Apply the regeneration plan to the weapon text files. Returns a report list."""
    ctxt = text_context(rel, d, ref_d)
    if not ctxt or 'error' in ctxt or not ctxt['changes']:
        return []
    items = ctxt['items']
    i = ctxt['row']
    report = []
    for lang in PROFILE['text_langs']:
        p = text_path(lang)
        in_mods = find_ci(p) is not None
        if lang != 'EN' and not in_mods and not (langs and lang in langs):
            continue  # only languages you already mod (or asked for); English always
        s = try_doc(p)
        if s is None:
            continue
        rows = text_rows(s)
        if i >= len(rows):
            report.append({'lang': lang, 'error': 'no row %d' % i})
            continue
        n = textsync.apply_plan(rows[i], items, english=(lang == 'EN'))
        if n:
            bk, size = write_sgo(p, s)
            report.append({'lang': lang, 'file': p, 'values': n, 'backup': bk, 'created': not in_mods})
    return report


# --------------------------------------------------------------------------- API
def api_info(q):
    return {'game': PROFILE['id'], 'title': PROFILE['title'], 'mods': MODS, 'gamedir': GAME,
            'stars': FEATURES['stars'], 'table': WEAPONTABLE, 'text': WEAPONTEXT}


def api_files(q):
    out = []
    for root, dirs, files in os.walk(MODS):
        dirs[:] = [d for d in dirs if not d.startswith('_backup')]
        for f in files:
            full = os.path.join(root, f)
            try:
                with open(full, 'rb') as fh:
                    m = fh.read(4)
            except OSError:
                continue
            if m not in (b'SGO\0', b'\0OGS'):
                continue
            rel = os.path.relpath(full, MODS).replace('\\', '/')
            out.append({'path': rel, 'kind': kind_of(rel), 'size': os.path.getsize(full), 'src': 'mods',
                        'mtime': os.path.getmtime(full)})
    have = {f['path'].upper() for f in out}
    for c in cpks():
        for k, (off, size, ext, disp) in c.files.items():
            if k in have or not k.endswith(SGO_EXTS):
                continue
            have.add(k)
            out.append({'path': disp, 'kind': kind_of(disp), 'size': ext, 'src': 'vanilla'})
    with _lock:
        names = weapon_names(out)
    mn = monster_names()
    for f in out:  # friendly monster names for object files (labels.json 'monsters')
        if f['kind'] == 'object':
            lab = mn.get(os.path.splitext(game_name(f['path']))[0].upper())
            if lab and lab.get('name'):
                names[f['path'].upper()] = lab['name']
    for f in out:
        n = names.get(f['path'].upper())
        if n:
            f['name'] = n
    out.sort(key=lambda x: x['path'].lower())
    return {'files': out, 'mods': MODS, 'cpk': [c.path for c in cpks()], 'game': PROFILE['id'],
            'title': PROFILE['title'], 'features': FEATURES, 'version': VERSION,
            'gameFolder': GAME, 'userFolder': str(USER), 'backups': BACKUPS,
            'hasMods': os.path.isdir(MODS), 'winmm': os.path.isfile(child(GAME, 'winmm.dll')),
            'tableName': os.path.splitext(game_name(WEAPONTABLE))[0]}


def weapon_names(files):
    """English names for weapon files: from the weapon table/text first, else the file's own name."""
    tl = table_lookup()
    out = {}
    for f in files:
        if f['kind'] != 'weapon':
            continue
        key = f['path'].upper()
        info = tl.get(os.path.splitext(game_name(f['path']))[0].lower())
        if info and info[3]:
            out[key] = info[3]
            continue
        try:
            if f['src'] == 'mods':
                st = os.stat(os.path.join(MODS, f['path']))
                c = _names.get(f['path'].lower())
                if not c or c[0] != st.st_mtime or c[1] != st.st_size:
                    c = (st.st_mtime, st.st_size, own_name(load_cached(f['path'])))
                    _names[f['path'].lower()] = c
                name = c[2]
            else:
                if key not in _vnames:
                    _vnames[key] = own_name(sgo.SGO.parse(vanilla_bytes(f['path'])[0]))
                name = _vnames[key]
        except Exception:
            name = ''
        if name:
            out[key] = name
    return out


def own_name(s):
    """English name stored in a weapon SGO: EDF5 'name.en', EDF4.1 'name' = [JP, EN, ...]."""
    n = s.get('name.en')
    if n is not None and n.t == STRING:
        return n.v
    n = s.get('name')
    if n is not None and n.t == PTR and len(n.v) > 1 and n.v[1].t == STRING:
        return n.v[1].v
    return ''


# ------------------------------------------------------------------ monsters (enemy objects)
# Scene classes of enemies/monsters. Friendly names live in labels.json 'monsters' (file base -> {name, note}).
MONSTER_CLASSES = {'GiantAnt', 'GiantBee', 'GiantSpider', 'GiantDango', 'Nephila', 'DragonSmall', 'Monster501',
                   'Monster504', 'Deiroi', 'UfoSmall507', 'UfoSmall515', 'Humanoid_Basic', 'AlienTrailer',
                   'DropBoat512', 'UfoCarrier508', 'AntHill', 'BigNest', 'Humanoid_BigGreyBoss', 'UfoMother511',
                   'MovingFortress', 'GeneratorPoll'}
_vmonsters = None  # vanilla monster summaries, built once from the archive
# The variable each class reads its model tint from (EDF5.exe strings): [[part, 'diffuse', [r,g,b,a]],
# [part, 'fall_off_offset', [x]], ...]. 'diffuse' multiplies the model's texture colors.
TINT_VARS = {'GiantAnt': 'ant_ChangeModelParam', 'GiantBee': 'bee_ChangeModelParam',
             'GiantAntEgg': 'ChangeModelParam'}
_model_colors = None


def model_colors():
    """Average texture color per model (model_colors.json, made by tools/make_model_colors.py)."""
    global _model_colors
    if _model_colors is None:
        try:
            with open(os.path.join(HERE, 'model_colors.json'), encoding='utf-8') as f:
                _model_colors = json.load(f)
        except (OSError, ValueError):
            _model_colors = {}
    return _model_colors


def _first_mdb(x):
    if isinstance(x, str):
        return x if x.lower().endswith('.mdb') else None
    if isinstance(x, (list, tuple)):
        for y in x:
            r = _first_mdb(y)
            if r:
                return r
    return None


def monster_info(d):
    """Plain dict of an object SGO -> identifying summary, or None if it isn't a monster/enemy."""
    cls = d.get('xgs_scene_object_class')
    if cls not in MONSTER_CLASSES:
        return None
    am = d.get('animation_model')
    out = {'class': cls, 'model': None, 'size': None, 'tint': None}
    if isinstance(am, list) and am:
        out['model'] = _first_mdb(am[0])
        # [3] = [[grid], [min xyz], [max xyz], ...]: the model's bounding box in metres
        bb = am[3] if len(am) > 3 and isinstance(am[3], list) else None
        try:
            lo, hi = bb[1], bb[2]
            out['size'] = [round(hi[0] - lo[0], 1), round(hi[1] - lo[1], 1), round(hi[2] - lo[2], 1)]
        except (TypeError, IndexError, KeyError):
            pass
    for k, v in d.items():  # ant_/spd_/bee_ChangeModelParam: [[part, 'diffuse', [r,g,b,a]], ...] tints the model
        if k.endswith('ChangeModelParam') and isinstance(v, list):
            for e in v:
                if isinstance(e, list) and len(e) > 2 and e[1] == 'diffuse' and isinstance(e[2], list):
                    out['tint'] = [round(float(c), 3) for c in e[2][:3]]
    out['tint_var'] = TINT_VARS.get(cls)
    mc = model_colors().get((out['model'] or '').lower())
    if mc and mc.get('avg'):
        out['base_color'] = mc['avg']
        out['base_texture'] = mc.get('texture')
    v = d.get('ant_AiSetting')
    out['ai_start'] = v[0] if isinstance(v, list) and v and isinstance(v[0], int) else None
    if isinstance(d.get('insectbase_MoveSpeed'), (int, float)):
        out['speed'] = d['insectbase_MoveSpeed']
    w = d.get('weapon')
    if isinstance(w, str) and w:
        out['weapon'] = w
    drop = d.get('game_object_drop_item')
    if isinstance(drop, list) and len(drop) > 2:
        out['drop'] = drop[2]
    out['hp'] = d.get('game_object_durability')
    out['level_adjust'] = d.get('game_object_level_adjust')
    out['kill_counter'] = d.get('game_object_kill_counter')
    return out


def vanilla_monsters():
    """{FILE BASE: summary} for every vanilla monster object (archive copies)."""
    global _vmonsters
    if _vmonsters is None:
        res = {}
        for c in cpks():
            for k in c.files:
                if not (k.startswith('OBJECT/') and k.endswith('.SGO')):
                    continue
                try:
                    info = monster_info(doc_dict(sgo.SGO.parse(c.read(k))))
                except Exception:
                    continue
                if info:
                    res[os.path.splitext(game_name(k))[0].upper()] = info
        _vmonsters = res
    return _vmonsters


def monster_names():
    return {k.upper(): v for k, v in labels().get('monsters', {}).items() if not k.startswith('_')}


def monster_context(relc, d):
    info = monster_info(d)
    if not info:
        return None
    base = os.path.splitext(game_name(relc))[0].upper()
    names = monster_names()
    van = vanilla_monsters()
    lab = names.get(base)
    info['name'] = lab.get('name') if lab else None
    info['note'] = lab.get('note') if lab else None
    if base not in van:
        # a Mods copy: the vanilla monster with the same class, model and tint (closest HP) it was made from
        cands = [(k, v) for k, v in van.items()
                 if v['class'] == info['class'] and v['model'] == info['model'] and v['tint'] == info['tint']]
        if not cands:  # re-tinted copy: same class and model
            cands = [(k, v) for k, v in van.items() if v['class'] == info['class'] and v['model'] == info['model']]
        if cands:
            hp = info.get('hp') or 0
            k, v = min(cands, key=lambda kv: (abs((kv[1].get('hp') or 0) - hp), len(kv[0])))
            info['based_on'] = {'file': k, 'name': (names.get(k) or {}).get('name')}
    return info


def add_var(s, name, node):
    """Add a top-level variable. Vanilla SGOs keep names sorted (UTF-16) with var i = name i; keep both."""
    items = [(n, s.vars[i]) for n, i in s.names] + [(name, node)]
    items.sort(key=lambda x: x[0].encode('utf-16-be', 'surrogatepass'))
    s.vars = [v for _, v in items]
    s.names = [(n, i) for i, (n, _) in enumerate(items)]


def _one():
    return Node(FLOAT, f32(1.0))


# Optional fields the editor can add to an object, with their neutral default (= what the game uses when absent)
ADDABLE_VARS = {
    # SetLevel: [obj+2F8] = level x this (attack strength); the game's default without the field is 1.0
    'game_object_level_adjust': lambda: _one(),
}


def api_addvar(body):
    """body: {path, var}. Adds a missing optional field (ADDABLE_VARS or this class's tint) at its neutral
    default and saves the file to Mods (a vanilla file becomes a Mods override)."""
    var = body.get('var')
    with _lock:
        s, src, relc = load_doc(body['path'])
        info = monster_info(doc_dict(s)) or {}
        if var in ADDABLE_VARS:
            node = ADDABLE_VARS[var]()
        elif var and var == info.get('tint_var'):
            node = Node(PTR, [Node(PTR, [Node(INT, 0), Node(STRING, 'diffuse'),
                                         Node(PTR, [_one(), _one(), _one(), _one()])])])
        else:
            raise ValueError('%s cannot be added here' % var)
        if s.get(var) is not None:
            raise ValueError('%s already has %s' % (relc, var))
        s = sgo.SGO.parse(s.to_bytes())  # work on a copy: the cached vanilla doc stays pristine
        add_var(s, var, node)
        bk, size = write_sgo(relc, s)
        return {'ok': True, 'path': relc, 'var': var, 'backup': bk}


def api_addtint(body):
    """body: {path}. Gives a monster that has no tint variable one (white = no change) and saves it to Mods."""
    with _lock:
        s, _, _ = load_doc(body['path'])
        var = (monster_info(doc_dict(s)) or {}).get('tint_var')
    if not var:
        raise ValueError('this object class has no tint variable')
    return api_addvar({'path': body['path'], 'var': var})


def api_open(q):
    rel = q['path'][0]
    with _lock:
        s, src, relc = load_doc(rel)
        k = kind_of(relc)
        big = k in ('weapontext',)
        res = {
            'path': relc, 'kind': k, 'endian': 'big' if s.endian == '>' else 'little',
            'source': src, 'in_vanilla': src == 'vanilla' or vanilla_has(relc),
            'size': len(s.src) if s.src is not None else 0,
            'vars': [node_to_json(n, None if big else s.data) for n in s.vars],
            'names': s.names,
            'labels': labels(),
            'game': PROFILE['id'],
        }
        if k == 'weapon':
            base = os.path.splitext(game_name(relc))[0].lower()
            info = table_lookup().get(base)
            if info:
                res['table'] = {'index': info[0], 'id': info[1], 'level': short_float(info[2]),
                                'lv': game_level(info[2]), 'name': info[3], 'stars': info[4],
                                'cat': info[5], 'cat_name': category_name(info[5])}
                if FEATURES['scaling']:
                    res['scaling'] = {'stats_lv': stats_level(info[1], game_level(info[2])),
                                      'cls': soldier_class(info[5]), 'curves': LEVEL_CURVES}
            d = doc_dict(s)
            res['refs'] = weapon_refs(d)
            pd = safe_path('Patches')
            res['patches'] = sorted(os.listdir(pd)) if os.path.isdir(pd) else []
            try:
                res['text'] = text_context(relc, d)
            except Exception as e:
                traceback.print_exc()
                res['text'] = {'error': '%s: %s' % (type(e).__name__, e)}
        if k == 'object':
            try:
                res['monster'] = monster_context(relc, doc_dict(s))
            except Exception:
                traceback.print_exc()
        # vanilla values for every variable, so the UI can mark what this Mods file changes
        vw = vanilla_doc(relc) if src == 'mods' and not big and k != 'weapontable' else None
        if vw is not None:
            res['vanilla_vars'] = {n: node_to_json(vw.vars[i]) for n, i in vw.names
                                   if vw.vars[i].t != DATA and n not in ('animation_model',)}
        if src == 'mods':
            full = find_ci(relc)
            res['mtime'] = os.path.getmtime(full) if full else None
        return res


def api_textplan(body):
    """Live preview: plan for the edited (unsaved) weapon values."""
    with _lock:
        s, src, relc = load_doc(body['path'])
        d = {n: json_plain(body['vars'][i]) for n, i in s.names}
        return {'text': text_context(relc, d), 'refs': weapon_refs(d) if body.get('refs') else None}


def check_class_params(s, new_vars):
    """Refuse custom_parameter layouts that crash the game on mission load (EDF5.exe class constructors)."""
    idx = {n: i for n, i in s.names}
    if 'xgs_scene_object_class' not in idx or 'custom_parameter' not in idx:
        return
    cls = new_vars[idx['xgs_scene_object_class']].get('v')
    cp = new_vars[idx['custom_parameter']]
    if cp.get('t') != 'ptr':
        return
    v = cp.get('v') or []
    # Weapon_BasicShoot ctor (399040): with more than 4 entries it reads [4] as a nested list -> crash on a number
    if cls == 'Weapon_BasicShoot' and len(v) > 4 and (v[4] or {}).get('t') != 'ptr':
        raise ValueError('Weapon_BasicShoot: custom_parameter[4] must be a list (or be removed). It is a %s here, '
                         'which crashes the game when a mission loads. Use "Trim to [0]-[3]" on the Weapon class card.'
                         % (v[4] or {}).get('t'))


def api_save(body):
    rel = body['path']
    with _lock:
        s, src, rel = load_doc(rel)
        if FEATURES['classCards'] and body.get('weapon_changed', True) and len(body.get('vars') or []) == len(s.vars):
            check_class_params(s, body['vars'])
        res = {'ok': True, 'path': rel, 'created': False}
        te = body.get('text_edit')
        if te and FEATURES['textSync'] and kind_of(rel) == 'weapon':
            res['text_edit'] = edit_text(rel, te.get('name'), te.get('desc'), stats=te.get('stats'), owned=te.get('owned'),
                                         lines=te.get('lines'))
        if kind_of(rel) == 'weapon' and (body.get('table_lv') is not None or body.get('stats_lv') is not None):
            info = table_lookup().get(os.path.splitext(game_name(rel))[0].lower())
            if not info:
                raise ValueError('%s has no weapon table row' % rel)
            if body.get('table_lv') is not None:
                t = load_cached(WEAPONTABLE)
                r = t.vars[t.var_index('table')].v[info[0]]
                lv = int(body['table_lv'])
                if game_level(r.v[4].v) != lv:
                    r.v[4].v = raw_for_level(lv)
                    res['table_backup'] = write_sgo(WEAPONTABLE, t)[0]
            if body.get('stats_lv') is not None:
                set_meta(info[1], stats_lv=int(body['stats_lv']))
        ref_d = None
        if body.get('weapon_changed', True):
            ref_d = doc_dict(s)  # the weapon as saved before this edit = what the current text was written for
            new_vars = body['vars']
            if len(new_vars) != len(s.vars):
                raise ValueError('variable count changed - adding/removing top-level variables is not supported')
            s.vars = [json_to_node(j, o) for j, o in zip(new_vars, s.vars)]
            mode = 'patched in place' if (not s.dirty_struct and s._layout_intact()) else 'rebuilt'
            if src == 'vanilla':
                mode = 'copied from Root.cpk into Mods, ' + mode
            bk, n = write_sgo(rel, s)
            res.update({'backup': bk, 'bytes': n, 'mode': mode, 'created': src == 'vanilla'})
        else:
            res['mode'] = 'weapon file unchanged'
        if body.get('sync_text') and kind_of(rel) == 'weapon' and FEATURES['textSync']:
            try:
                res['text'] = sync_text(rel, doc_dict(load_cached(rel)), body.get('langs'), ref_d)
            except Exception as e:
                traceback.print_exc()
                _cache.clear()
                res['text_error'] = '%s: %s' % (type(e).__name__, e)
        return res


def api_textsync(body):
    """Regenerate the text of an already-saved weapon (no weapon write)."""
    if not FEATURES['textSync']:
        raise ValueError('Text sync unavailable for this game')
    with _lock:
        s, src, rel = load_doc(body['path'])
        return {'ok': True, 'text': sync_text(rel, doc_dict(s), body.get('langs'))}


def categories():
    """[{id, key, name}]. EDF5 entries are [id, key]; EDF4.1 entries are [key, ...] indexed by position."""
    out = []
    try:
        c = load_cached(CONFIG)
        cats = c.vars[c.var_index('SoldierWeaponCategory')].v
    except Exception:
        return out
    tt = {}
    try:
        t = load_cached(TEXTTABLE)
        tt = {n: t.vars[i].v for n, i in t.names if t.vars[i].t == STRING}
    except Exception:
        pass
    for pos, e in enumerate(cats):
        if e.t != PTR or not e.v:
            continue
        if e.v[0].t == INT and len(e.v) > 1 and e.v[1].t == STRING:
            cid, key = e.v[0].v, e.v[1].v
        else:
            cid, key = pos, e.v[0].v if e.v[0].t == STRING else ''
        out.append({'id': cid, 'key': key, 'name': tt.get(key, key)})
    return out


def category_name(cid):
    for c in categories():
        if c['id'] == cid:
            return c['name']
    return None


def api_weapontable(q):
    with _lock:
        t, rows = table_rows()
        try:
            trows = text_rows(load_cached(WEAPONTEXT))
        except Exception:
            trows = []
        jrows = []
        if PROFILE['text_pattern']:
            js = try_doc(text_path('JA'))
            jrows = text_rows(js) if js else []
        wdir = safe_path('WEAPON')
        have = {f.lower() for f in os.listdir(wdir)} if os.path.isdir(wdir) else set()
        out = []
        for i, r in enumerate(rows):
            v = [c.v if c.t != PTR else plain(c) for c in r.v]
            tr = trows[i] if i < len(trows) else None
            fname = game_name(v[1]).lower() if len(v) > 1 and isinstance(v[1], str) else ''
            if PROFILE['text_pattern']:
                jp = row_name(jrows[i]) if i < len(jrows) else ''
            else:
                jp = row_name(tr, 'JA') if tr is not None else ''
            out.append({
                'i': i, 'id': v[0], 'file': v[1], 'cat': v[2], 'drop': short_float(v[3]),
                'raw': short_float(v[4]), 'lv': game_level(v[4]), 'flag': v[5],
                'stars': v[6] if len(v) > 6 else None, 'extra': v[7] if len(v) > 7 else None,
                'en': row_name(tr) if tr is not None else '', 'jp': jp,
                'loose': fname in have,
                'vanilla': fname not in have and vanilla_has('WEAPON/' + fname),
            })
        return {'rows': out, 'categories': categories(), 'text_rows': len(trows),
                'endian': 'big' if t.endian == '>' else 'little', 'game': PROFILE['id']}


def api_weapontable_save(body):
    """body: {edits: [{i, cat?, drop?, raw?, lv?, flag?, id?, file?}], duplicate: [i,...]}"""
    with _lock:
        t = load_cached(WEAPONTABLE)
        rows = t.vars[t.var_index('table')]
        for e in body.get('edits', []):
            r = rows.v[int(e['i'])].v
            if 'id' in e:
                r[0].v = str(e['id'])
            if 'file' in e:
                r[1].v = str(e['file'])
            if 'cat' in e:
                r[2].v = int(e['cat'])
            if 'drop' in e:
                r[3].v = f32(float(e['drop']))
            if 'lv' in e and e['lv'] is not None and e['lv'] != '':
                r[4].v = raw_for_level(int(e['lv']))
            if 'raw' in e and e['raw'] is not None and e['raw'] != '':
                r[4].v = f32(float(e['raw']))
            if 'flag' in e:
                r[5].v = int(e['flag'])
        dups = body.get('duplicate', [])
        res = {'ok': True}
        if dups:
            # every language file must keep the same row count as the table
            paths = [text_path(l) for l in PROFILE['text_langs']] if PROFILE['text_pattern'] else [WEAPONTEXT]
            docs = []
            for p in paths:
                x = try_doc(p)
                if x is None:
                    continue
                trows = x.vars[x.var_index('text_table')]
                if len(trows.v) != len(rows.v):
                    raise ValueError('weapon table (%d rows) and %s (%d rows) differ in length; '
                                     'refusing to append' % (len(rows.v), p, len(trows.v)))
                docs.append((p, x, trows))
            for i in dups:
                rows.v.append(rows.v[int(i)].clone())
                for p, x, trows in docs:
                    trows.v.append(trows.v[int(i)].clone())
            res['text_backup'] = [write_sgo(p, x)[0] for p, x, _ in docs]
        res['backup'], res['bytes'] = write_sgo(WEAPONTABLE, t)
        res['rows'] = len(rows.v)
        return res


# --------------------------------------------------------------------------- cloning (EDF 5)
# A clone is a new weapon file + an appended WEAPONTABLE row + an appended row in every WEAPONTEXT
# language (the same thing Sandlot did for the DLC weapons, which sit at the end of the table).
# Mods/SGOEditor_clones.json remembers which vanilla weapon each clone came from, so the text sync can
# check its rules against that weapon's vanilla text. The game never reads that file.
CLONES = 'SGOEditor_clones.json'
FILE_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,47}$')
_vrow_ids = None
_donors = None


def clones_meta():
    try:
        with open(safe_path(CLONES), encoding='utf-8') as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def save_clones_meta(m):
    p = safe_path(CLONES)
    with open(p + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(m, f, indent=1, ensure_ascii=False)
    os.replace(p + '.tmp', p)


def clone_meta(wid):
    """The clone record for `wid`, or None if it was not made by cloning (the file also stores levels)."""
    m = clones_meta().get(wid)
    return m if m and m.get('source') else None


def vanilla_row_of(wid):
    """Row index of weapon id `wid` in the vanilla (archive) table, or None."""
    global _vrow_ids
    if not wid:
        return None
    if _vrow_ids is None:
        vt = vanilla_doc(WEAPONTABLE)
        _vrow_ids = {} if vt is None else {
            r.v[0].v.lower(): i for i, r in enumerate(vt.vars[vt.var_index('table')].v)}
    return _vrow_ids.get(wid.lower())


def text_origin(wid):
    """The vanilla weapon id whose text lines a weapon uses: itself, or what it was cloned from."""
    if vanilla_row_of(wid) is not None:
        return wid
    return clones_meta().get(wid, {}).get('text_from')


def is_vehicle_drop(s):
    cls = s.get('AmmoClass')
    cp = s.get('Ammo_CustomParameter')
    try:
        return (cls is not None and cls.v == 'SmokeCandleBullet01' and cp.t == PTR and len(cp.v) > 4
                and cp.v[3].v == 1 and cp.v[4].t == PTR and len(cp.v[4].v) > 3 and cp.v[4].v[2].t == STRING)
    except AttributeError:
        return False


def has_data(n):
    return n.t == DATA or (n.t == PTR and any(has_data(c) for c in n.v))


def vehicle_donors():
    """Every weapon in the table that drops a vehicle: [{file, id, name, vehicle, cat, lv}]. Scanned once."""
    global _donors
    if _donors is None:
        _, rows = table_rows()
        trows = text_rows(load_cached(WEAPONTEXT))
        out = []
        for i, r in enumerate(rows):
            f = 'WEAPON/' + game_name(r.v[1].v)
            try:
                s = load_doc(f)[0]
            except Exception:
                continue
            if not is_vehicle_drop(s):
                continue
            cp = s.get('Ammo_CustomParameter').v[4]
            out.append({'file': f, 'id': r.v[0].v, 'name': row_name(trows[i]) if i < len(trows) else '',
                        'desc': trows[i].v[1].v if i < len(trows) else '',
                        'vehicle': game_name(cp.v[2].v), 'cat': r.v[2].v, 'lv': game_level(r.v[4].v),
                        'lines': [st.v[0].v for st in trows[i].v[2].v if st.t == PTR and st.v and st.v[0].t == STRING]
                        if i < len(trows) else []})
        _donors = out
    return _donors


# --------------------------------------------------------------------------- level scaling
# How much stronger the game makes "the same weapon" at a higher level, fitted on vanilla EDF 5:
#   weapons that share category, bullet class, magazine, fire interval, reload and pellets (385 weapons in
#   140 groups) -> AmmoDamage ~ (Lv + 20)^p, p per soldier class;
#   vehicle drops grouped by vehicle object -> HP x and damage x multipliers ~ (Lv + 40)^p.
# (tools/fit_level_curves.py reproduces the numbers.) Other stats do not follow level in vanilla.
LEVEL_CURVES = {
    'damage': {'k': 20, 'p': {'Ranger': 1.88, 'Wing Diver': 1.77, 'Fencer': 1.69, 'Air Raider': 1.51}},
    'vehicle_hp': {'k': 40, 'p': 3.31},
    'vehicle_dmg': {'k': 40, 'p': 3.08},
}


def soldier_class(cat):
    return 'Ranger' if cat < 100 else 'Wing Diver' if cat < 200 else 'Fencer' if cat < 300 else 'Air Raider'


def level_factor(curve, lv_from, lv_to, cat=0):
    c = LEVEL_CURVES[curve]
    p = c['p'][soldier_class(cat)] if isinstance(c['p'], dict) else c['p']
    return ((max(0, lv_to) + c['k']) / (max(0, lv_from) + c['k'])) ** p


def nice_scaled(x, is_int):
    if is_int:
        return int(round(x))
    a = abs(x)
    return f32(round(x) if a >= 100 else round(x, 1) if a >= 10 else round(x, 2) if a >= 0.1 else round(x, 4))


def scale_targets(s):
    """[(label, curve, node)] for the numbers that follow level: damage (star value) and vehicle HP x / damage x."""
    out = []
    cls = s.get('xgs_scene_object_class')
    if cls is not None and cls.t == STRING and cls.v == 'Weapon_Accessory':  # support equipment / cores: no damage
        return out
    n = s.get('AmmoDamage')
    if n is not None and not is_vehicle_drop(s):  # a vehicle drop's own AmmoDamage is just the smoke candle
        if n.t == PTR and textsync.is_tup(n.to_py()):
            out.append(('Damage', 'damage', n.v[0]))
        elif n.t in (INT, FLOAT):
            out.append(('Damage', 'damage', n))
    if is_vehicle_drop(s):
        setup = s.get('Ammo_CustomParameter').v[4].v[3]
        try:
            m = setup.v[0]
            if m.t == PTR and len(m.v) >= 2 and m.v[0].t in (INT, FLOAT) and m.v[1].t in (INT, FLOAT):
                out += [('Vehicle HP ×', 'vehicle_hp', m.v[0]), ('Vehicle damage ×', 'vehicle_dmg', m.v[1])]
        except (AttributeError, IndexError):
            pass
    return out


def energy_target(s, cat):
    """(value node, base, label) of a Wing Diver weapon's or core's EnergyChargeRequire = [star tuple or number, base],
    else None. Every vanilla WD weapon (energy cost) and core (max energy) has: star-5 value = base x 2^(min(level, 100) / 25)."""
    if not (100 <= cat < 200):
        return None
    cls = s.get('xgs_scene_object_class')
    core = cls is not None and cls.t == STRING and cls.v == 'Weapon_Accessory'
    ec = s.get('EnergyChargeRequire')
    if ec is None or ec.t != PTR or len(ec.v) < 2:
        return None
    if ec.v[0].t == PTR and textsync.is_tup(ec.v[0].to_py()):
        node = ec.v[0].v[0]
    elif ec.v[0].t == FLOAT:  # some cores (Reverse Core S) store a plain number
        node = ec.v[0]
    else:
        return None
    base = ec.v[1]
    if base.t not in (INT, FLOAT) or base.v <= 0:
        return None
    return node, float(base.v), 'Max energy' if core else 'Energy cost'


def energy_for(base, lv):
    return f32(base * 2 ** (min(max(lv, 0), 100) / 25.0))


def scale_weapon(s, cat, lv_from, lv_to):
    changes = []
    for label, curve, node in scale_targets(s):
        f = level_factor(curve, lv_from, lv_to, cat)
        old = node.v
        node.v = nice_scaled(old * f, node.t == INT)
        changes.append({'field': label, 'old': short_float(old) if node.t == FLOAT else old,
                        'new': short_float(node.v) if node.t == FLOAT else node.v, 'factor': round(f, 3)})
    return changes


def stats_level(wid, table_lv):
    """The level a weapon's stats were made for: recorded by the editor, else its vanilla level, else its table level."""
    m = clones_meta().get(wid) or {}
    if m.get('stats_lv') is not None:
        return m['stats_lv']
    j = vanilla_row_of(wid)
    vt = vanilla_doc(WEAPONTABLE)
    if j is not None and vt is not None:
        return game_level(vt.vars[vt.var_index('table')].v[j].v[4].v)
    return table_lv


def set_meta(wid, **kw):
    m = clones_meta()
    e = m.setdefault(wid, {})
    e.update(kw)
    save_clones_meta(m)


def clone_suggestion(base, taken):
    for n in range(2, 1000):
        cand = '%s_v%d' % (base, n)
        if cand.lower() not in taken and not find_ci('WEAPON/%s.SGO' % cand) and not vanilla_has('WEAPON/%s.SGO' % cand):
            return cand
    return base + '_new'


def api_cloneinfo(q):
    if not FEATURES['weaponClone']:
        raise ValueError('weapon cloning is set up for EDF 5 only')
    rel = 'WEAPON/' + game_name(q['path'][0])
    with _lock:
        s, src, relc = load_doc(rel)
        base = os.path.splitext(game_name(relc))[0]
        info = table_lookup().get(base.lower())
        if not info:
            raise ValueError('%s has no weapon table row; only weapons from the table can be cloned' % relc)
        _, rows = table_rows()
        taken = {r.v[0].v.lower() for r in rows} | {os.path.splitext(game_name(r.v[1].v))[0].lower() for r in rows}
        trows = text_rows(load_cached(WEAPONTEXT))
        row = rows[info[0]].to_py()
        base = os.path.splitext(game_name(row[1]))[0]  # the table's spelling (archive names are upper case)
        lv = game_level(info[2])
        res = {'source': relc, 'id': info[1], 'name': info[3], 'desc': trows[info[0]].v[1].v,
               'lv': lv, 'cat': info[5], 'flag': row[5], 'pack': row[7] if len(row) > 7 else 0,
               'suggestion': clone_suggestion(base, taken), 'categories': categories(),
               'vehicle': None, 'donors': [], 'clone': clone_meta(info[1]),
               'stats_lv': stats_level(info[1], lv), 'curves': LEVEL_CURVES,
               'targets': [{'label': l, 'curve': c, 'value': short_float(n.v) if n.t == FLOAT else n.v}
                           for l, c, n in scale_targets(s)]}
        et = energy_target(s, 100)  # the dialog checks the chosen category is Wing Diver
        if et:
            res['energy'] = {'value': short_float(et[0].v), 'base': et[1], 'label': et[2]}
        if is_vehicle_drop(s):
            res['vehicle'] = game_name(s.get('Ammo_CustomParameter').v[4].v[2].v)
            res['donors'] = vehicle_donors()
        return res


def api_clone(body):
    """body: {source, file, id?, name, desc?, lv?, cat?, vehicle_from?}. Creates the weapon, table row, text rows."""
    if not FEATURES['weaponClone']:
        raise ValueError('weapon cloning is set up for EDF 5 only')
    new = str(body.get('file', '')).strip()
    if new.lower().endswith('.sgo'):
        new = new[:-4]
    wid = str(body.get('id') or new).strip()
    name = str(body.get('name', '')).strip()
    for what, v in (('file name', new), ('id', wid)):
        if not FILE_RE.match(v):
            raise ValueError('bad %s %r: use letters, digits and _ (start with a letter, max 48)' % (what, v))
    if not name:
        raise ValueError('give the new weapon a name')
    with _lock:
        _cache.clear()  # work from what is on disk
        src_s, _, src_rel = load_doc('WEAPON/' + game_name(body['source']))
        src_base = os.path.splitext(game_name(src_rel))[0]
        info = table_lookup().get(src_base.lower())
        if not info:
            raise ValueError('%s has no weapon table row' % src_rel)
        si = info[0]
        t = load_cached(WEAPONTABLE)
        rows = t.vars[t.var_index('table')]
        for r in rows.v:
            if r.v[0].v.lower() == wid.lower():
                raise ValueError('id %s is already in the weapon table' % wid)
            if os.path.splitext(game_name(r.v[1].v))[0].lower() == new.lower():
                raise ValueError('a table row already uses the file %s.sgo' % new)
        new_rel = 'WEAPON/%s.SGO' % new
        if find_ci(new_rel) or vanilla_has(new_rel):
            raise ValueError('WEAPON/%s.SGO already exists' % new)

        # 1) weapon file: an independent copy of the source, with its own name
        w = sgo.SGO.parse(src_s.to_bytes())
        for k in ('name.en', 'name.ja', 'name.cn', 'name.kr', 'name'):
            n = w.get(k)
            if n is not None and n.t == STRING:
                n.v = name
        donor_id = None
        donor_rel = body.get('vehicle_from')
        if donor_rel:
            ds, _, donor_rel = load_doc('WEAPON/' + game_name(donor_rel))
            if not is_vehicle_drop(w) or not is_vehicle_drop(ds):
                raise ValueError('vehicle swap needs two vehicle-drop weapons (SmokeCandleBullet01, mode 1)')
            dblk = ds.get('Ammo_CustomParameter').v[4]
            if has_data(dblk):
                raise ValueError('the donor vehicle block holds binary data; cannot copy it')
            w.get('Ammo_CustomParameter').v[4] = dblk.clone()
            dinfo = table_lookup().get(os.path.splitext(game_name(donor_rel))[0].lower())
            if not dinfo:
                raise ValueError('%s has no weapon table row' % donor_rel)
            donor_id = dinfo[1]
        # the level the copied numbers belong to (vehicle multipliers come from the donor when one is used)
        src_lv = stats_level(info[1], game_level(info[2]))
        donor_lv = stats_level(donor_id, game_level(dinfo[2])) if donor_id else None
        new_lv = int(body['lv']) if body.get('lv') not in (None, '') else game_level(info[2])
        new_cat = int(body['cat']) if body.get('cat') not in (None, '') else info[5]
        scaled = []
        if body.get('scale'):
            for label, curve, node in scale_targets(w):
                frm = donor_lv if (donor_lv is not None and curve.startswith('vehicle')) else src_lv
                f = level_factor(curve, frm, new_lv, new_cat)
                old = node.v
                node.v = nice_scaled(old * f, node.t == INT)
                scaled.append({'field': label, 'old': short_float(old) if node.t == FLOAT else old,
                               'new': short_float(node.v) if node.t == FLOAT else node.v, 'factor': round(f, 3),
                               'from_lv': frm})
        if body.get('scale'):
            et = energy_target(w, new_cat)
            if et:
                node, base, elabel = et
                old = node.v
                node.v = energy_for(base, new_lv)
                scaled.append({'field': elabel, 'old': short_float(old), 'new': short_float(node.v),
                               'factor': round(node.v / old, 3) if old else None, 'from_lv': src_lv})
        stats_lv = new_lv if body.get('scale') else src_lv
        wdata = w.to_bytes()
        sgo.SGO.parse(wdata)

        # 2) table row: copy of the source row with the new id/file/level/category; drops like a normal weapon
        nr = rows.v[si].clone()
        nr.v[0].v = wid
        nr.v[1].v = 'app:/weapon/%s.sgo' % new
        if body.get('cat') not in (None, ''):
            nr.v[2].v = int(body['cat'])
        if body.get('lv') not in (None, ''):
            nr.v[4].v = raw_for_level(int(body['lv']))
        if nr.v[5].v in (1, 3):  # starting weapon / bonus item -> normal drop
            nr.v[5].v = 0
        if nr.v[3].t == FLOAT and nr.v[3].v <= 0:
            nr.v[3].v = 1.0
        if len(nr.v) > 7 and nr.v[7].t == INT:  # DLC mission pack -> main game
            nr.v[7].v = 0

        # 3) text rows in every language (all files must keep the table's row count)
        docs = []
        for lang in PROFILE['text_langs']:
            p = text_path(lang)
            x = try_doc(p)
            if x is None:
                continue
            tr = text_rows(x)
            if len(tr) != len(rows.v):
                raise ValueError('weapon table (%d rows) and %s (%d rows) differ in length; fix that first'
                                 % (len(rows.v), p, len(tr)))
            row = tr[si].clone()
            row.v[0].v = (body.get('names') or {}).get(lang) or name
            if donor_id:
                di = table_lookup()[os.path.splitext(game_name(donor_rel))[0].lower()][0]
                row.v[2] = tr[di].v[2].clone()
                row.v[1].v = tr[di].v[1].v
            if lang == 'EN' and body.get('desc') is not None:
                row.v[1].v = str(body['desc']).replace('\r\n', '\n')
            tr.append(row)
            docs.append((p, x))
        rows.v.append(nr)
        for p, x in docs:
            sgo.SGO.parse(x.to_bytes())
        sgo.SGO.parse(t.to_bytes())

        # 4) write: weapon, texts, table (table last: until it exists nothing points at the new rows)
        full = safe_path(new_rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full + '.sgoeditor-tmp', 'wb') as f:
            f.write(wdata)
        os.replace(full + '.sgoeditor-tmp', full)
        res = {'ok': True, 'path': new_rel, 'row': len(rows.v) - 1, 'id': wid,
               'text_backups': [write_sgo(p, x)[0] for p, x in docs]}
        res['backup'] = write_sgo(WEAPONTABLE, t)[0]
        m = clones_meta()
        m[wid] = {'file': new_rel, 'source': text_origin(info[1]) or info[1], 'source_file': src_rel,
                  'vehicle_from': donor_id, 'text_from': text_origin(donor_id or info[1]),
                  'stats_lv': stats_lv, 'created': time.strftime('%Y-%m-%d %H:%M:%S')}
        save_clones_meta(m)
        res['scaled'] = scaled
        global _donors
        _donors = None
        # 5) the copied text numbers now follow the clone (e.g. its own re-request cost with a donor vehicle)
        try:
            res['text'] = sync_text(new_rel, doc_dict(load_cached(new_rel)))
        except Exception as e:
            traceback.print_exc()
            res['text_error'] = '%s: %s' % (type(e).__name__, e)
        return res


def set_object_name(base, name, note=None):
    lab = read_json(LABEL_FILE)
    entry = labels().get('monsters', {}).get(base.upper(), {})
    entry['name'] = name
    if note:
        entry['note'] = note
    lab.setdefault('monsters', {})[base.upper()] = entry
    write_json(LABEL_FILE, lab)


def api_cloneobject(body):
    """body: {source, file, name?, nodrop?}. Copies an object SGO (the Mods copy if there is one, else vanilla)
    to Mods/Object/<file>.SGO unchanged, except nodrop zeroes game_object_drop_item[2]. Nothing points at the copy
    until something uses its path (app:/Object/<file>.sgo), e.g. a summon weapon's payload."""
    new = str(body.get('file', '')).strip()
    if new.lower().endswith('.sgo'):
        new = new[:-4]
    if not FILE_RE.match(new):
        raise ValueError('bad file name %r: use letters, digits and _ (start with a letter, max 48)' % new)
    name = str(body.get('name') or '').strip()
    with _lock:
        _cache.clear()
        src_s, _, src_rel = load_doc(body['source'])
        if kind_of(src_rel) != 'object':
            raise ValueError('%s is not in OBJECT/' % src_rel)
        odir = game_name(safe_path('Object'))
        new_rel = '%s/%s.SGO' % (odir, new)
        if find_ci(new_rel) or vanilla_has('OBJECT/%s.SGO' % new):
            raise ValueError('OBJECT/%s.SGO already exists' % new)
        s = sgo.SGO.parse(src_s.to_bytes())
        changed = []
        if body.get('nodrop'):
            d = s.get('game_object_drop_item')
            if d is not None and d.t == PTR and len(d.v) > 2 and d.v[2].t in (FLOAT, INT) and d.v[2].v:
                d.v[2].v = 0.0 if d.v[2].t == FLOAT else 0
                changed.append('item drops off')
        write_sgo(new_rel, s)
        src_base = os.path.splitext(game_name(src_rel))[0].upper()
        if name:
            set_object_name(new, name, 'Copy of %s%s.' % (src_base, ' (%s)' % ', '.join(changed) if changed else ''))
        return {'ok': True, 'path': new_rel, 'game_path': 'app:/Object/%s.sgo' % new, 'changed': changed}


def api_rename(body):
    """body: {path, file, id?}. Renames a weapon the editor (or you) added: its Mods file, its table row's id and
    file path, and its SGOEditor_clones.json record. The row keeps its position, so saves (which store row
    numbers) and the WEAPONTEXT rows (matched by position) stay attached. Vanilla weapons cannot be renamed:
    the game's own copy would come back under the old name and the save/table would no longer line up."""
    if not FEATURES['weaponClone']:
        raise ValueError('renaming is set up for EDF 5 only')
    new = str(body.get('file', '')).strip()
    if new.lower().endswith('.sgo'):
        new = new[:-4]
    wid = str(body.get('id') or new).strip()
    for what, v in (('file name', new), ('id', wid)):
        if not FILE_RE.match(v):
            raise ValueError('bad %s %r: use letters, digits and _ (start with a letter, max 48)' % (what, v))
    with _lock:
        _cache.clear()
        old_rel = 'WEAPON/' + game_name(body['path'])
        old_full = find_ci(old_rel)
        if not old_full:
            raise ValueError('%s is not in Mods' % old_rel)
        old_rel = os.path.relpath(old_full, MODS).replace('\\', '/')
        old_base = os.path.splitext(game_name(old_rel))[0]
        if vanilla_has(old_rel):
            raise ValueError('%s is a vanilla weapon file; only added weapons can be renamed' % old_rel)
        info = table_lookup().get(old_base.lower())
        if not info:
            raise ValueError('%s has no weapon table row' % old_rel)
        ri, old_id = info[0], info[1]
        if vanilla_row_of(old_id) is not None:
            raise ValueError('%s is a vanilla weapon id; only added weapons can be renamed' % old_id)
        t = load_cached(WEAPONTABLE)
        rows = t.vars[t.var_index('table')]
        for i, r in enumerate(rows.v):
            if i == ri:
                continue
            if r.v[0].v.lower() == wid.lower():
                raise ValueError('id %s is already used by table row %d' % (wid, i))
            if os.path.splitext(game_name(r.v[1].v))[0].lower() == new.lower():
                raise ValueError('table row %d already uses the file %s.sgo' % (i, new))
        new_rel = 'WEAPON/%s.SGO' % new
        same_file = new.lower() == old_base.lower()
        if not same_file and (find_ci(new_rel) or vanilla_has(new_rel)):
            raise ValueError('WEAPON/%s.SGO already exists' % new)
        if new == old_base and wid == old_id:
            raise ValueError('nothing to change')

        row = rows.v[ri]
        row.v[0].v = wid
        row.v[1].v = 'app:/weapon/%s.sgo' % new
        sgo.SGO.parse(t.to_bytes())

        # file first (a backup copy is kept), then the table, then the editor's notes
        bk_file = backup(old_full)
        new_full = mod_path(MODS, new_rel, rename=True)
        if old_full != new_full:
            os.replace(old_full, new_full)  # also fixes the case of a same-name rename
        try:
            res = {'ok': True, 'path': new_rel, 'id': wid, 'row': ri, 'file_backup': bk_file,
                   'backup': write_sgo(WEAPONTABLE, t)[0]}
        except Exception:
            os.replace(new_full, old_full)
            raise
        m = clones_meta()
        if old_id in m or any(e.get('source_file', '').lower() == old_rel.lower() for e in m.values()):
            e = m.pop(old_id, None)
            if e is not None:
                e['file'] = new_rel
                e['renamed_from'] = old_id
                m[wid] = e
            for e in m.values():  # clones made from this one point at its file
                if e.get('source_file', '').lower() == old_rel.lower():
                    e['source_file'] = new_rel
                for k in ('source', 'vehicle_from', 'text_from'):
                    if e.get(k) == old_id:
                        e[k] = wid
            save_clones_meta(m)
        global _donors
        _donors = None
        return res


def _object_ref_re(base):
    """Matches a game path to OBJECT/<base>.sgo (any case, app:/ or not)."""
    return re.compile(r'^(.*?\bobject/)%s(\.sgo)$' % re.escape(base), re.I)


def _retarget_strings(n, rx, new):
    """Rewrite STRING nodes matching rx to point at <new>.sgo, keeping their prefix. Returns the count."""
    if n.t == STRING:
        m = rx.match(n.v or '')
        if m:
            n.v = m.group(1) + new + m.group(2)
            return 1
        return 0
    if n.t == PTR:
        return sum(_retarget_strings(c, rx, new) for c in n.v)
    return 0


def api_rename_object(body):
    """body: {path, file}. Renames an object file you added (Mods/OBJECT, not a game file) and repoints every
    app:/Object/<old>.sgo string in your Mods SGO files (summon payloads, other objects, ...) at the new name.
    Mission scripts and patches cannot be rewritten safely, so a mention of the old name there blocks the rename."""
    new = str(body.get('file', '')).strip()
    if new.lower().endswith('.sgo'):
        new = new[:-4]
    if not FILE_RE.match(new):
        raise ValueError('bad file name %r: use letters, digits and _ (start with a letter, max 48)' % new)
    with _lock:
        _cache.clear()
        old_full = find_ci(body['path'])
        if not old_full:
            raise ValueError('%s is not in Mods' % body['path'])
        old_rel = os.path.relpath(old_full, MODS).replace('\\', '/')
        if kind_of(old_rel) != 'object':
            raise ValueError('%s is not in OBJECT/' % old_rel)
        if vanilla_has(old_rel):
            raise ValueError('%s is one of the game\'s own objects; only objects you added can be renamed '
                             '(the game would keep using its own copy under the old name)' % old_rel)
        old = os.path.splitext(game_name(old_rel))[0]
        new_rel = os.path.dirname(old_rel) + '/%s.SGO' % new
        same = new.lower() == old.lower()
        if new == old:
            raise ValueError('nothing to change')
        if not same and (find_ci(new_rel) or vanilla_has('OBJECT/%s.SGO' % new)):
            raise ValueError('OBJECT/%s.SGO already exists' % new)

        # every Mods file that mentions <old>.sgo: SGOs get rewritten, anything else blocks the rename
        rx = _object_ref_re(old)
        needles = [('object/%s.sgo' % old.lower()).encode(e) for e in ('utf-16-le', 'utf-16-be', 'utf-8')]
        sgo_hits, blockers = [], []
        for root, dirs, files in os.walk(MODS):
            for fn in files:
                full = os.path.join(root, fn)
                if os.path.normcase(full) == os.path.normcase(old_full):
                    continue
                try:
                    if os.path.getsize(full) > 64 << 20:
                        continue
                    with open(full, 'rb') as f:
                        low = f.read().lower()
                except OSError:
                    continue
                if not any(nd in low for nd in needles):
                    continue
                rel = os.path.relpath(full, MODS).replace('\\', '/')
                (sgo_hits if fn.lower().endswith('.sgo') else blockers).append(rel)
        if blockers:
            raise ValueError('not renamed: these Mods files mention %s.sgo and cannot be rewritten by the editor: %s. '
                             'Change them to the new name by hand first (or rename back later).'
                             % (old, ', '.join(blockers)))
        docs = []
        for rel in sgo_hits:
            s = sgo.SGO.load(os.path.join(MODS, rel))
            n = sum(_retarget_strings(v, rx, new) for v in s.vars)
            if n:
                sgo.SGO.parse(s.to_bytes())
                docs.append((rel, s, n))

        bk_file = backup(old_full)
        new_full = mod_path(MODS, new_rel, rename=True)
        os.replace(old_full, new_full)  # also fixes the case of a same-name rename
        updated = []
        for rel, s, n in docs:
            updated.append({'file': rel, 'refs': n, 'backup': write_sgo(rel, s)[0]})

        # the editor's display name follows the file
        mons = labels().get('monsters', {})
        if old.upper() in mons and not same:
            lab = read_json(LABEL_FILE)
            edits = lab.setdefault('monsters', {})
            edits[new.upper()] = mons[old.upper()]
            edits[old.upper()] = None
            write_json(LABEL_FILE, lab)
        _cache.clear()
        return {'ok': True, 'path': new_rel, 'game_path': 'app:/Object/%s.sgo' % new, 'file_backup': bk_file,
                'updated': updated}


def api_level(q):
    if 'lv' in q:
        lv = int(q['lv'][0])
        r = raw_for_level(lv)
        return {'lv': lv, 'raw': short_float(r), 'check': game_level(r)}
    raw = float(q['raw'][0])
    return {'raw': raw, 'lv': game_level(f32(raw))}


ROUTES_GET = {'/api/files': api_files, '/api/open': api_open, '/api/weapontable': api_weapontable,
              '/api/level': api_level, '/api/info': api_info, '/api/cloneinfo': api_cloneinfo}
def api_folder(body):
    return {'folder': str(remember(PROFILE, body['folder']))}


ROUTES_POST = {'/api/folder': api_folder, '/api/save': api_save, '/api/weapontable/save': api_weapontable_save, '/api/clone': api_clone,
              '/api/rename': api_rename, '/api/renameobject': api_rename_object, '/api/addtint': api_addtint,
              '/api/cloneobject': api_cloneobject, '/api/addvar': api_addvar,
               '/api/textplan': api_textplan, '/api/textsync': api_textsync}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        pass

    def _send(self, code, body, ctype='application/json; charset=utf-8'):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _guard(self):
        # refuse cross-site requests: only our own page may call the API
        host = self.headers.get('Host', '')
        allowed = ('127.0.0.1:%d' % PORT, 'localhost:%d' % PORT)
        if host not in allowed:
            self._send(403, {'error': 'forbidden host'})
            return False
        origin = self.headers.get('Origin')
        if origin and origin != 'http://' + host:
            self._send(403, {'error': 'forbidden origin'})
            return False
        return True

    def do_GET(self):
        if not self._guard():
            return
        u = urlparse(self.path)
        if u.path in ('/', '/index.html'):
            with open(os.path.join(HERE, 'index.html'), 'rb') as f:
                return self._send(200, f.read(), 'text/html; charset=utf-8')
        fn = ROUTES_GET.get(u.path)
        if not fn:
            return self._send(404, {'error': 'not found'})
        try:
            self._send(200, fn(parse_qs(u.query)))
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass  # the page went away mid-reply (e.g. you clicked another file); nothing to report
        except Exception as e:
            print('%s GET %s failed:' % (time.strftime('%H:%M:%S'), self.path))
            traceback.print_exc()
            self._send(500, {'error': '%s: %s' % (type(e).__name__, e)})

    def do_POST(self):
        if not self._guard():
            return
        u = urlparse(self.path)
        fn = ROUTES_POST.get(u.path)
        if not fn:
            return self._send(404, {'error': 'not found'})
        try:
            n = int(self.headers.get('Content-Length', '0'))
            body = json.loads(self.rfile.read(n).decode('utf-8'))
            self._send(200, fn(body))
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass
        except Exception as e:
            print('%s POST %s failed:' % (time.strftime('%H:%M:%S'), self.path))
            traceback.print_exc()
            _cache.clear()  # a failed save may have half-applied edits to cached trees; reload from disk
            self._send(500, {'error': '%s: %s' % (type(e).__name__, e)})


class ExclusiveHTTPServer(ThreadingHTTPServer):
    """Binds the port exclusively, so two editors can never share it."""
    allow_reuse_address = False

    def server_bind(self):
        import socket
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):  # Windows
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class _Tee:
    """Copies console output to the log file, so errors survive the window being closed."""
    def __init__(self, stream, log):
        self.stream, self.log = stream, log

    def write(self, x):
        for out in (self.stream, self.log):
            try:
                out.write(x)
                out.flush()
            except Exception:
                pass
        return len(x)

    def flush(self):
        pass


def _setup_console_and_log():
    """Log to the profile folder, and switch off QuickEdit: clicking inside the editor's console window starts a
    text selection that FREEZES the program until a key is pressed, so the page's requests hang or fail."""
    if os.name == 'nt':
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-10)  # console input
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, (mode.value & ~0x0040) | 0x0080)  # QuickEdit off (ENABLE_EXTENDED_FLAGS)
        except Exception:
            pass
    try:
        USER.mkdir(parents=True, exist_ok=True)
        lp = str(USER / 'server.log')
        if os.path.exists(lp) and os.path.getsize(lp) > 2 << 20:
            os.replace(lp, lp + '.old')
        log = open(lp, 'a', encoding='utf-8')
        log.write('\n==== %s  %s editor started (pid %d) ====\n' % (time.strftime('%Y-%m-%d %H:%M:%S'),
                                                                   PROFILE['title'], os.getpid()))
        sys.stdout = _Tee(sys.stdout, log)
        sys.stderr = _Tee(sys.stderr, log)
        return lp
    except Exception:
        return None


def main():
    url = 'http://127.0.0.1:%d/' % PORT
    logp = _setup_console_and_log()
    try:
        srv = ExclusiveHTTPServer(('127.0.0.1', PORT), Handler)
    except OSError:
        # Python's HTTP server normally sets SO_REUSEADDR, which on Windows lets a second copy share the port with an
        # old one still running older code; requests then land on either. Refuse instead.
        print('Another SGO Editor is already running on port %d.' % PORT)
        print('Close its window first (it may be running an older version), then start the editor again.')
        sys.exit(1)  # the launcher .bat pauses on a non-zero exit
    print('%s SGO Editor running at %s' % (PROFILE['title'], url))
    print('Game folder', GAME)
    print('Editing files in', MODS)
    print('Backups go to', BACKUPS)
    if logp:
        print('Log file', logp)
    print('Close this window (or Ctrl+C) to stop.')
    if '--no-browser' not in sys.argv:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('%s stopped: Ctrl+C was pressed in this window.' % time.strftime('%H:%M:%S'))
    except BaseException:
        print('%s stopped by an error:' % time.strftime('%H:%M:%S'))
        traceback.print_exc()
        sys.exit(1)  # the launcher .bat pauses so the error stays readable


if __name__ == '__main__':
    main()
