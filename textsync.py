"""EDF5 weapon text <-> weapon stat sync, and the star-upgrade formula.

EDF5's WEAPONTEXT.<LANG>.SGO stores, per weapon, the stat lines shown in the equip menu:
    [label, format, arg0, arg1, ...]     e.g. ['Damage', '$0～$1', [15, 8, 1, 8, 0.5, 0.5], [7.5, 8, 1, 8, 0.5, 0.5]]
The `$N` args are copies of the weapon's star-upgrade tuples (sometimes unit-converted), and some lines
are plain text with a number typed in by hand ('Durability', '330'). Nothing keeps them in step with the
weapon file, so this module works out where every number comes from and regenerates it.

How a source is found for one text number:
  1. The label/format suggests candidate weapon fields and conversions (Range = AmmoSpeed x AmmoAlive,
     'm/s' = AmmoSpeed x 60, 'sec' = frames / 60, the second damage of '$0～$1' = damage x AmmoDamageReduce[0] ...).
  2. If the vanilla weapon + vanilla text are available, the candidate that reproduces the vanilla number is
     used. If none does but the source field is clear, the vanilla ratio is kept (e.g. melee charge x1.5).
  3. Without a vanilla pair (new weapons), the first candidate is used.
Lines with no trustworthy source are reported as 'manual' and never touched.
"""
import math
import re

from sgo import Node, PTR, INT, FLOAT, STRING, f32

NUM_RE = re.compile(r'-?\d+(?:\.\d+)?')


# ----------------------------------------------------------------------------- star tuples
def is_tup(v):
    return (isinstance(v, list) and len(v) == 6
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)
            and all(isinstance(v[k], int) for k in (1, 2, 3)) and 0 <= v[2] <= 15)


def star_value(t, star):
    """Value of a star tuple [V, e1, slot, maxStar, e4, e5] at `star` stars (EDF5.exe 0x14008c8c0).

    s = min(star, maxStar); u = (s / 5) ** e5; d = |V| * e4
    e1 & 3 == 0 -> grows with stars:  max(0, |V| - d + d*u)
    e1 & 3 == 1 -> shrinks:           max(0, |V| + d - d*u)
    result keeps V's sign; integer tuples round half up (trunc(x + 0.5)).
    So V itself is the 5-star value and 0 stars is V * (1 -/+ e4).
    """
    V, e1, slot, mx, e4, e5 = t
    s = max(0, min(int(star), int(mx)))
    u = (s / 5.0) ** e5 if s > 0 else (1.0 if e5 == 0 else 0.0)
    a = abs(V)
    d = f32(a * e4)
    mode = int(e1) & 3
    if mode == 0:
        r = max(0.0, a - d + d * u)
    elif mode == 1:
        r = max(0.0, a + d - d * u)
    else:
        r = 0.0
    r = f32(r * (-1.0 if V < 0 else 1.0))
    if isinstance(V, int):
        return int(math.trunc(r + 0.5))
    return r


# ----------------------------------------------------------------------------- weapon access
def get(d, path):
    """d: weapon as {name: plain value}; path: ('Field', i, j, ...)."""
    try:
        v = d[path[0]]
        for k in path[1:]:
            v = v[k]
        return v
    except (KeyError, IndexError, TypeError):
        return None


def base(v):
    """Scalar value of a field: the 5-star value of a tuple, or the number itself."""
    if is_tup(v):
        return v[0]
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    if isinstance(v, list) and len(v) == 1 and isinstance(v[0], (int, float)):
        return v[0]
    return None


def tuples_in(d):
    out = []

    def walk(v, path):
        if is_tup(v):
            out.append((path, v))
        if isinstance(v, list) and len(path) < 4:
            for i, x in enumerate(v):
                walk(x, path + (i,))
    for k, v in d.items():
        if k in ('AmmoColor', 'MuzzleFlash_CustomParameter', 'FireSe', 'AmmoHitSe', 'ShellCase'):
            continue
        walk(v, (k,))
    return out


def pstr(path):
    return path[0] + ''.join('[%d]' % i for i in path[1:])


# ----------------------------------------------------------------------------- conversions
def _alive(d):
    return base(d.get('AmmoAlive'))


CONV = {
    # name: (description, fn(source value, weapon) -> value)
    'x1': ('', lambda v, d: v),
    'range': ('× AmmoAlive', lambda v, d: v * _alive(d) if _alive(d) is not None else None),
    'x60': ('× 60', lambda v, d: v * 60.0),
    'd60': ('÷ 60', lambda v, d: v / 60.0),
    'reduce': ('× AmmoDamageReduce[0]', lambda v, d: v * get(d, ('AmmoDamageReduce', 0))
               if isinstance(get(d, ('AmmoDamageReduce', 0)), (int, float)) else None),
}


def conv_value(conv, v, d):
    if conv.startswith('k:'):
        return v * float(conv[2:])
    return CONV[conv][1](v, d)


def conv_desc(conv):
    if conv.startswith('k:'):
        k = float(conv[2:])
        return '× %s (vanilla ratio)' % _fmt_g(k)
    return CONV[conv][0]


def _fmt_g(x):
    return ('%.4f' % x).rstrip('0').rstrip('.')


def close(a, b):
    if a is None or b is None:
        return False
    return abs(a - b) <= max(1e-4, abs(b) * 2e-3)


# ----------------------------------------------------------------------------- rules for $N tuples
def _arg_ctx(fmt, argi):
    """What surrounds `$argi` in the format string."""
    m = re.search(r'\$%d' % argi, fmt)
    if not m:
        return '', ''
    return fmt[:m.start()], fmt[m.end():]


RANGE_LABELS = {'Range', 'Beacon Range', 'Laser Range', 'Projection Range'}


def tuple_rules(label, fmt, argi):
    """(preferred source fields, conversions to try) for one $argi of a text line."""
    pre, post = _arg_ctx(fmt, argi)
    if pre.endswith('～') or pre.endswith('~'):
        return [('AmmoDamage',)], ['reduce', 'x1']
    if pre.endswith('×') or 'target' in post:
        return [('FireCount',), ('AmmoCount',)], ['x1']
    if label in RANGE_LABELS or pre.endswith('Range:'):
        return [('AmmoSpeed',)], ['range', 'x1']
    if post.startswith('m/s'):
        return [('AmmoSpeed',)], ['x60']
    if 'Lock-on' in label and post.startswith('m'):
        return [('LockonRange',)], ['x1']
    if post.strip().startswith('sec') and 'per sec' not in post:
        return [('ReloadTime',), ('LockonTime',), ('ExtPrams', 0)], ['d60', 'x1']
    if post.startswith('pt'):
        return [('ReloadTime',)], ['x1']
    if label in ('ROF', 'Beacon ROF'):
        return [('FireInterval',), ('FireBurstInterval',)], ['x1']
    if label in ('Accuracy',):
        return [('FireAccuracy',)], ['x1']
    if label in ('Capacity', 'Number', 'Beacon Capacity', 'Spray Count', 'Shots', 'Durability'):
        return [('AmmoCount',), ('AmmoDamage',)], ['x1']
    if label in ('Blast Area', 'Effective Range', 'Search Distance'):
        return [('AmmoExplosion',)], ['x1']
    if label in ('Energy Cost', 'Maximum Energy', 'Emergency Charge'):
        return [('EnergyChargeRequire', 0)], ['x1']
    if label in ('Charge Speed', 'Swing Speed', 'Ready Speed', 'Delay'):
        return [('ExtPrams', 0)], ['x1']
    if label in ('Increase Rate', 'Reduction Rate'):
        return [('AmmoDamage',)], ['x1']
    return [('AmmoDamage',)], ['x1']


def find_source(d, tup, prefer):
    """Weapon tuple field with the same star parameters as text tuple `tup`."""
    if not is_tup(tup):
        return None
    hits = [p for p, t in tuples_in(d) if list(t[1:]) == list(tup[1:])]
    for p in prefer:
        if p in hits:
            return p
    if len(hits) >= 1:
        return hits[0]
    return None


def plan_tuple(label, fmt, argi, cur_d, cur_t, van_d, van_t):
    """-> dict(path, conv, new) or dict(manual=reason)."""
    prefer, convs = tuple_rules(label, fmt, argi)
    path = conv = None
    if van_d is not None and is_tup(van_t):
        path = find_source(van_d, van_t, prefer)
        if path is not None:
            vsrc = get(van_d, path)[0]
            for c in convs + ['x1']:
                if close(conv_value(c, vsrc, van_d), van_t[0]):
                    conv = c
                    break
            if conv is None and vsrc:
                conv = 'k:%r' % (van_t[0] / vsrc)
    if path is None:
        path = find_source(cur_d, cur_t, prefer)
        if path is None:
            for p in prefer:
                if is_tup(get(cur_d, p)):
                    path = p
                    break
        conv = convs[0] if path is not None else None
    if path is None:
        return {'manual': 'no weapon field with matching star parameters'}
    src = get(cur_d, path)
    if not is_tup(src):
        return {'manual': '%s is not a star tuple in this weapon' % pstr(path)}
    v = conv_value(conv, src[0], cur_d)
    if v is None:
        return {'manual': 'cannot compute %s' % conv_desc(conv)}
    return {'path': path, 'conv': conv, 'new': [v] + list(src[1:])}


# ----------------------------------------------------------------------------- rules for plain-text numbers
def _cp(*idx):
    def fn(d, ctx):
        return base(get(d, ('Ammo_CustomParameter',) + idx))
    fn.__name__ = pstr(('Ammo_CustomParameter',) + idx)
    return fn


def _f(name, k=1.0, inv=False):
    def fn(d, ctx):
        v = base(d.get(name))
        if v is None:
            return None
        if inv:
            return 60.0 / v if v else None
        return v * k
    fn.__name__ = ('60 ÷ %s' % name) if inv else (name + ('' if k == 1.0 else ' ÷ 60' if abs(k - 1 / 60.0) < 1e-9 else ' × %g' % k))
    return fn


def vehicle_hp(d, ctx):
    """Summoned vehicle HP = object's game_object_durability x Ammo_CustomParameter[4][3][0][0]."""
    cp = d.get('Ammo_CustomParameter')
    try:
        if d.get('AmmoClass') != 'SmokeCandleBullet01' or cp[3] != 1:
            return None
        hp = ctx['object_hp'](cp[4][2])
        mul = cp[4][3][0][0]
        return hp * mul if hp is not None else None
    except (TypeError, IndexError, KeyError):
        return None


vehicle_hp.__name__ = 'vehicle HP × Ammo_CustomParameter[4][3][0][0]'


def _range(d, ctx):
    s, a = base(d.get('AmmoSpeed')), base(d.get('AmmoAlive'))
    return s * a if s is not None and a is not None else None


_range.__name__ = 'AmmoSpeed × AmmoAlive'


STATIC = {
    'Durability': [vehicle_hp, _f('AmmoCount'), _f('AmmoDamage')],
    'Fuel': [_cp(4, 3, 2, 0)],
    'Fuel Cost': [_cp(4, 3, 2, 1)],
    'Zoom': [_f('SecondaryFire_Parameter')],
    'Effective Time': [_f('AmmoAlive', 1 / 60.0)],
    'Detonation Time': [_f('AmmoAlive', 1 / 60.0)],
    'Capacity': [_f('AmmoCount')],
    'Number': [_f('AmmoCount')],
    'Beacon Capacity': [_f('AmmoCount')],
    'Attack Radius': [_f('AmmoExplosion')],
    'Hit Error': [_f('AmmoExplosion')],
    'Blast Area': [_cp(4, 9), _cp(2, 10, 9), _f('AmmoExplosion')],
    'Effective Range': [_f('AmmoExplosion'), _cp(4, 9)],
    'Shots': [_cp(4, 2), _cp(2, 10, 2), _f('FireBurstCount'), _f('AmmoCount'), _f('FireCount')],
    'ROF': [_f('FireInterval', inv=True)],
    'Reload': [_f('ReloadTime', 1 / 60.0), _f('ReloadTime')],
    'Reload Time': [_f('ReloadTime', 1 / 60.0), _f('ReloadTime')],
    'Charge Time': [_f('ReloadTime', 1 / 60.0)],
    'Full Charge Time': [_f('ReloadTime', 1 / 60.0)],
    'Re-request': [_f('ReloadTime')],
    'Lock-on Time': [_f('LockonTime', 1 / 60.0)],
    'Range': [_range],
    'Search Distance': [_f('AmmoExplosion'), _cp(4)],
    'Loaded Ammo': [_cp(10)],
}
# trusted without a vanilla pair to check against (new weapons)
STATIC_SAFE = {'Durability', 'Fuel', 'Fuel Cost', 'Zoom', 'Effective Time', 'Capacity', 'Number',
               'Re-request', 'Range', 'Charge Time', 'Full Charge Time'}


def first_num(s):
    m = NUM_RE.search(s)
    return (float(m.group()), m) if m else (None, None)


def replace_num(s, new):
    """Replace the first number in `s`, keeping its number of decimals where that is exact enough."""
    old, m = first_num(s)
    if m is None:
        return s
    tok = m.group()
    dec = len(tok.split('.')[1]) if '.' in tok else 0
    txt = '%.*f' % (dec, new)
    if abs(float(txt) - new) > max(1e-6, abs(new) * 1e-4):  # needs more precision than the original showed
        txt = ('%.3f' % new).rstrip('0').rstrip('.')
        if '.' not in txt and dec:
            txt += '.' + '0' * dec
    return s[:m.start()] + txt + s[m.end():]


def zoom_text(d):
    """Menu 'Zoom' line: '4.0x' for SecondaryFire_Type 1 (zoom) with a numeric parameter, else '----'.
    Matches every vanilla EDF5 weapon (type 1 always has a plain float; others show '----')."""
    t, p = d.get('SecondaryFire_Type'), base(d.get('SecondaryFire_Parameter'))
    if t == 1 and isinstance(p, (int, float)) and not isinstance(p, bool) and p > 0:
        return '%.1fx' % p, float(p)
    return '----', None


def plan_static(label, s, cur_d, van_d, van_s, ctx):
    if label == 'Zoom' and 'SecondaryFire_Type' in cur_d:
        new, v = zoom_text(cur_d)
        if van_d is not None and van_s is not None and zoom_text(van_d)[0] != van_s:
            return {'manual': 'vanilla Zoom text does not match its SecondaryFire fields'}
        return {'new': new, 'value': v, 'how': 'SecondaryFire_Type 1 + SecondaryFire_Parameter (zoom)'}
    fns = STATIC.get(label)
    old, _ = first_num(s)
    if not fns or old is None:  # unknown line, or no number to keep in step ('----', 'Equipped')
        return None
    pick = None
    if van_d is not None and van_s is not None:
        vold, _ = first_num(van_s)
        for fn in fns:
            try:
                vv = fn(van_d, ctx)
            except Exception:
                vv = None
            if vv is not None and vold is not None and _shown_equal(vv, van_s):
                pick = fn
                break
        if pick is None:
            return {'manual': 'source not found (vanilla text does not match any known field)'}
    else:
        # no vanilla line to learn from (new weapon, or a line renamed in the editor): take the field whose value
        # in the weapon the text was written for (ctx ref_d, else the edited one) is what the line shows now;
        # else the only candidate of a safe label
        ref = ctx.get('ref_d') or cur_d
        for fn in fns:
            try:
                vv = fn(ref, ctx)
            except Exception:
                vv = None
            if vv is not None and _shown_equal(vv, s):
                pick = fn
                break
        if pick is None and label in STATIC_SAFE:
            pick = fns[0]
        if pick is None:
            return {'manual': 'new weapon: not sure which field this line shows'}
    try:
        v = pick(cur_d, ctx)
    except Exception:
        v = None
    if v is None:
        return {'manual': 'source field missing in this weapon'}
    if _shown_equal(v, s):
        return {'new': s, 'value': v, 'how': getattr(pick, '__name__', '')}
    return {'new': replace_num(s, v), 'value': v, 'how': pick.__name__ if hasattr(pick, '__name__') else ''}


def _shown_equal(v, s):
    """Does number v display as the first number of text s (at that text's precision)?"""
    old, m = first_num(s)
    tok = m.group()
    dec = len(tok.split('.')[1]) if '.' in tok else 0
    return abs(v - old) <= 0.5 * 10 ** (-dec) + 1e-6 or close(v, old)


# ----------------------------------------------------------------------------- whole row
def plan_row(cur_d, cur_row, van_d=None, van_row=None, ctx=None):
    """Work out the regenerated stat lines for one weapon.

    cur_d / van_d: weapon dicts (plain values); cur_row / van_row: plain EN text rows [name, desc, stats].
    Returns a list of items: {entry, arg, label, kind: 'tuple'|'text', old, new, changed, source, manual}.
    """
    ctx = ctx or {}
    items = []
    stats = cur_row[2] if len(cur_row) > 2 and isinstance(cur_row[2], list) else []
    vstats = van_row[2] if van_row and len(van_row) > 2 and isinstance(van_row[2], list) else []
    for ei, st in enumerate(stats):
        if not isinstance(st, list) or not st or not isinstance(st[0], str):
            continue
        label = st[0]
        fmt = st[1] if len(st) > 1 and isinstance(st[1], str) else ''
        vst = vstats[ei] if ei < len(vstats) and vstats[ei] and vstats[ei][0] == label else None
        if vst is None:  # entries reordered/added: look up by label
            vst = next((x for x in vstats if x and x[0] == label), None)
        args = st[2:]
        if not args:
            if '$' in fmt:
                continue
            r = plan_static(label, fmt, cur_d, van_d if vst else None, vst[1] if vst and len(vst) > 1 else None, ctx)
            if r is None:
                continue
            it = {'entry': ei, 'arg': None, 'label': label, 'kind': 'text', 'old': fmt}
            if 'manual' in r:
                it.update(manual=r['manual'], new=fmt, changed=False)
            else:
                it.update(new=r['new'], changed=r['new'] != fmt, source=r.get('how', ''))
            items.append(it)
            continue
        for ai, a in enumerate(args):
            if not is_tup(a):
                continue
            va = vst[2 + ai] if vst and len(vst) > 2 + ai else None
            r = plan_tuple(label, fmt, ai, cur_d, a, van_d if va is not None else None, va)
            it = {'entry': ei, 'arg': ai, 'label': label, 'fmt': fmt, 'kind': 'tuple', 'old': a}
            if 'manual' in r:
                it.update(manual=r['manual'], new=a, changed=False)
            else:
                new = list(r['new'])
                if isinstance(a[0], int) and not isinstance(a[0], bool):
                    new[0] = int(round(new[0]))
                elif abs(new[0] - a[0]) <= abs(a[0]) * 5e-5:
                    new[0] = a[0]  # same value up to float rounding (e.g. 110/60): keep the original bits
                else:
                    new[0] = f32(float(new[0]))
                changed = any(not _num_eq(x, y) for x, y in zip(new, a))
                it.update(new=new, changed=changed,
                          source=pstr(r['path']) + ((' ' + conv_desc(r['conv'])) if conv_desc(r['conv']) else ''))
            items.append(it)
    return items


def _num_eq(x, y):
    if isinstance(x, float) or isinstance(y, float):
        return f32(float(x)) == f32(float(y))
    return x == y


# ----------------------------------------------------------------------------- apply to SGO nodes
def apply_plan(row_node, items, english=True, en_old=None):
    """Write planned values into a text row Node (any language). Returns number of values changed.

    For non-English rows, plain-text lines are only changed when their first number equals the
    English line's old number (so translated wording is kept and nothing is guessed).
    """
    n = 0
    try:
        stats = row_node.v[2].v
    except (AttributeError, IndexError):
        return 0
    for it in items:
        if not it.get('changed'):
            continue
        if it['entry'] >= len(stats) or stats[it['entry']].t != PTR:
            continue
        st = stats[it['entry']].v
        if it['kind'] == 'tuple':
            k = 2 + it['arg']
            if k >= len(st) or st[k].t != PTR or len(st[k].v) != 6:
                continue
            for node, val in zip(st[k].v, it['new']):
                if node.t == INT:
                    val = int(round(val))
                elif node.t == FLOAT:
                    val = f32(float(val))
                else:
                    continue
                if node.v != val:
                    node.v = val
                    n += 1
        else:
            if len(st) < 2 or st[1].t != STRING:
                continue
            if english:
                if st[1].v != it['new']:
                    st[1].v = it['new']
                    n += 1
            else:
                old_en, _ = first_num(it['old'])
                mine, _ = first_num(st[1].v)
                if mine is not None and old_en is not None and abs(mine - old_en) < 1e-6:
                    new_v, _ = first_num(it['new'])
                    # the new English text has no number (e.g. Zoom '2.0x' -> '----'): use it as is in every language
                    s2 = it['new'] if new_v is None else replace_num(st[1].v, new_v)
                    if s2 != st[1].v:
                        st[1].v = s2
                        n += 1
    return n
