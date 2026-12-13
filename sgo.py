"""Native reader/writer for Sandlot SGO files (EDF 4.1).

File layout (both endiannesses; magic 'SGO\\0' = little endian, '\\0OGS' = big endian):

  0x00  magic            'SGO\\0' / '\\0OGS'
  0x04  version          0x102
  0x08  variable count   number of top-level nodes
  0x0C  variable offset  absolute offset of the top-level node array (always 0x20)
  0x10  name count
  0x14  name offset      table of (int32 rel_string_offset, int32 variable_index), 8 bytes each
  0x18  (unused, 0)
  0x1C  data offset      start of the raw data-blob region (or of the string pool if no blobs)

Each node is 12 bytes: (uint32 type, uint32 count, int32 value).
  type 0 ptr    count = number of children, value = offset of child array relative to this node
  type 1 int    count = 4, value = the int
  type 2 float  count = 4, value = the float
  type 3 string count = number of UTF-16 code units, value = offset of the string relative to node
  type 4 data   count = byte length, value = offset of the blob relative to node

Child arrays are stored in depth-first pre-order directly after the top-level array, then the
name table, then the data region (opaque blobs, kept byte-for-byte), then the string pool
(deduplicated, sorted by UTF-16 code units, each NUL-terminated).

Values are held in a small tree of Node objects. Editing a scalar keeps the original layout, so
saving rewrites only those 4 bytes; any structural or string change rebuilds the file in the same
layout the original tools use (verified byte-identical on every stock/modded file tested).
"""
import struct

PTR, INT, FLOAT, STRING, DATA = 0, 1, 2, 3, 4
TYPE_NAMES = {PTR: 'ptr', INT: 'int', FLOAT: 'float', STRING: 'string', DATA: 'data'}
TYPE_IDS = {v: k for k, v in TYPE_NAMES.items()}


class Node:
    __slots__ = ('t', 'v', 'off', 'raw')

    def __init__(self, t, v, off=None, raw=None):
        self.t = t      # type id
        self.v = v      # list[Node] | int | float | str | (data_offset, length)
        self.off = off  # absolute offset of this node in the source file (None if new)
        self.raw = raw  # original 12 bytes (for exact empty-ptr reproduction)

    def to_py(self):
        if self.t == PTR:
            return [c.to_py() for c in self.v]
        if self.t == DATA:
            return ('data', self.v[1])
        return self.v

    def clone(self):
        if self.t == PTR:
            return Node(PTR, [c.clone() for c in self.v])
        return Node(self.t, self.v)


def f32(x):
    """Round a Python float to the nearest IEEE float32."""
    return struct.unpack('<f', struct.pack('<f', x))[0]


class SGO:
    def __init__(self):
        self.endian = '>'
        self.version = 0x102
        self.vars = []        # list[Node] top-level nodes
        self.names = []       # list[(name, var_index)] in file order
        self.data = b''       # raw data region bytes
        self.data_off = 0     # absolute start of data region in the source file
        self.src = None       # original file bytes
        self.dirty_struct = False
        self.empty_last = False
        self.align_names = self.align_data = self.align_pool = True

    # ---------------------------------------------------------------- reading
    @classmethod
    def load(cls, path):
        with open(path, 'rb') as f:
            return cls.parse(f.read())

    @classmethod
    def parse(cls, d):
        s = cls()
        if d[:4] == b'SGO\0':
            E = '<'
        elif d[:4] == b'\0OGS':
            E = '>'
        else:
            raise ValueError('not an SGO file (bad magic %r)' % d[:4])
        s.endian, s.src = E, bytes(d)
        _, s.version, vc, vo, nc, no, _, do = struct.unpack(E + '8I', d[:32])
        enc = 'utf-16-le' if E == '<' else 'utf-16-be'

        def rstr(o):
            i, n = o, len(d) - 1
            while i < n and (d[i] or d[i + 1]):
                i += 2
            if i >= n:
                raise ValueError('unterminated string at 0x%x' % o)
            return d[o:i].decode(enc, errors='surrogatepass')

        data_lo, data_hi = None, None
        empties, others = [], []

        def node(o):
            nonlocal data_lo, data_hi
            t, c, v = struct.unpack(E + 'IIi', d[o:o + 12])
            raw = d[o:o + 12]
            if t == PTR:
                return Node(PTR, [node(o + v + 12 * i) for i in range(c)], o, raw)
            if t == INT:
                return Node(INT, v, o, raw)
            if t == FLOAT:
                return Node(FLOAT, struct.unpack(E + 'f', d[o + 8:o + 12])[0], o, raw)
            if t == STRING:
                s_ = rstr(o + v)
                if s_ == '':
                    empties.append(o + v)
                else:
                    others.append(o + v)
                return Node(STRING, s_, o, raw)
            if t == DATA:
                a = o + v
                data_lo = a if data_lo is None else min(data_lo, a)
                data_hi = a + c if data_hi is None else max(data_hi, a + c)
                return Node(DATA, (a, c), o, raw)
            raise ValueError('unknown node type %d at 0x%x' % (t, o))

        s.vars = [node(vo + 12 * i) for i in range(vc)]
        # some tools put the empty string at the end of the pool instead of the start
        s.empty_last = bool(empties and others and min(empties) > max(others))
        for k in range(nc):
            e = no + 8 * k
            so, vi = struct.unpack(E + 'Ii', d[e:e + 8])
            s.names.append((rstr(e + so), vi))
        # remember the source tool's padding habits so a rebuild matches it
        nodes_end = vo + 12 * vc
        def walk_end(n):
            nonlocal nodes_end
            if n.t == PTR and n.v:
                nodes_end = max(nodes_end, n.v[-1].off + 12)
                for c in n.v:
                    walk_end(c)
        for n in s.vars:
            walk_end(n)
        names_end = no + 8 * nc
        pool_lo = min(empties + others + [e for e in [no + 8 * k + struct.unpack(E + 'I', d[no + 8 * k:no + 8 * k + 4])[0] for k in range(nc)]], default=len(d))
        s.align_names = no != nodes_end            # padded to 16 after the node arrays?
        s.align_data = do != names_end             # padded to 16 after the name table?
        s.align_pool = pool_lo != (data_hi if data_hi is not None else do)
        # data region: from header data offset up to the string pool
        s.data_off = do
        if data_lo is not None:
            end = data_hi
            s.data = d[do:end]
            # rebase blob offsets to region-relative
            def rebase(n):
                if n.t == PTR:
                    for c in n.v:
                        rebase(c)
                elif n.t == DATA:
                    n.v = (n.v[0] - do, n.v[1])
            for n in s.vars:
                rebase(n)
        return s

    # ---------------------------------------------------------------- access
    def var_index(self, name):
        for n, i in self.names:
            if n == name:
                return i
        return -1

    def get(self, name):
        i = self.var_index(name)
        return self.vars[i] if i >= 0 else None

    def blob(self, n):
        a, c = n.v
        return self.data[a:a + c]

    # ---------------------------------------------------------------- writing
    def to_bytes(self):
        """Serialize. Uses in-place patching when the structure is unchanged."""
        if self.src is not None and not self.dirty_struct and self._layout_intact():
            return self._patch_in_place()
        return self._rebuild()

    def _layout_intact(self):
        ok = True

        def chk(n):
            nonlocal ok
            if not ok:
                return
            if n.off is None:
                ok = False
                return
            if n.t == PTR:
                for c in n.v:
                    chk(c)
            elif n.t == STRING:
                t, c, v = struct.unpack(self.endian + 'IIi', n.raw)
                if t != STRING:
                    ok = False
                    return
                # string must be unchanged (strings live in a shared pool)
                o = n.off + v
                if self.src[o:o + 2 * len(n.v) + 2] != n.v.encode(self._enc(), 'surrogatepass') + b'\0\0' or c != len(n.v):
                    ok = False
            else:
                if struct.unpack(self.endian + 'I', n.raw[:4])[0] != n.t:
                    ok = False
        for n in self.vars:
            chk(n)
        return ok

    def _enc(self):
        return 'utf-16-le' if self.endian == '<' else 'utf-16-be'

    def _patch_in_place(self):
        E = self.endian
        b = bytearray(self.src)

        def put(n):
            if n.t == PTR:
                for c in n.v:
                    put(c)
            elif n.t == INT:
                struct.pack_into(E + 'i', b, n.off + 8, int(n.v))
            elif n.t == FLOAT:
                # only touch bytes if the value really changed (keeps NaN payloads etc.)
                old = struct.unpack(E + 'f', b[n.off + 8:n.off + 12])[0]
                if not (old == n.v or (old != old and n.v != n.v)):
                    struct.pack_into(E + 'f', b, n.off + 8, float(n.v))
        for n in self.vars:
            put(n)
        return bytes(b)

    def _rebuild(self):
        E, enc = self.endian, self._enc()
        # 1. place arrays depth-first pre-order
        pos = 0x20 + 12 * len(self.vars)
        placed = []  # (node, absolute node offset)
        child_at = {}

        def place(arr, base):
            nonlocal pos
            for i, n in enumerate(arr):
                o = base + 12 * i
                placed.append((n, o))
                if n.t == PTR:
                    child_at[id(n)] = pos
                    start = pos
                    pos += 12 * len(n.v)
                    place(n.v, start)
        place(self.vars, 0x20)
        nodes_end = pos
        name_off = _align(nodes_end, 16) if self.align_names else nodes_end
        names_end = name_off + 8 * len(self.names)
        data_off = _align(names_end, 16) if self.align_data else names_end
        if self.data:
            # keep the region's original 16-byte phase so blobs (MAB/nested SGO) stay aligned
            if self.src is not None:
                data_off += (self.data_off - data_off) % 16
            end = data_off + len(self.data)
            pool = _align(end, 16) if self.align_pool else end
        else:
            pool = data_off
        # 2. string pool, sorted by UTF-16 code units, deduplicated
        strs = {nm for nm, _ in self.names}
        for n, _ in placed:
            if n.t == STRING:
                strs.add(n.v)
        soff = {}
        order = sorted(strs, key=lambda x: x.encode('utf-16-be', 'surrogatepass'))
        if self.empty_last and '' in strs:
            order.remove('')
            order.append('')
        for s_ in order:
            soff[s_] = pool
            pool += 2 * len(s_) + 2
        buf = bytearray(pool)
        buf[0:4] = b'SGO\0' if E == '<' else b'\0OGS'
        struct.pack_into(E + '7I', buf, 4, self.version, len(self.vars), 0x20,
                         len(self.names), name_off, 0, data_off)
        for n, o in placed:
            if n.t == PTR:
                struct.pack_into(E + 'IIi', buf, o, PTR, len(n.v), child_at[id(n)] - o)
            elif n.t == INT:
                struct.pack_into(E + 'IIi', buf, o, INT, 4, int(n.v))
            elif n.t == FLOAT:
                struct.pack_into(E + 'IIf', buf, o, FLOAT, 4, float(n.v))
            elif n.t == STRING:
                struct.pack_into(E + 'IIi', buf, o, STRING, len(n.v), soff[n.v] - o)
            elif n.t == DATA:
                a, c = n.v
                struct.pack_into(E + 'IIi', buf, o, DATA, c, data_off + a - o)
        for k, (nm, vi) in enumerate(self.names):
            e = name_off + 8 * k
            struct.pack_into(E + 'Ii', buf, e, soff[nm] - e, vi)
        buf[data_off:data_off + len(self.data)] = self.data
        for s_, o in soff.items():
            raw = s_.encode(enc, 'surrogatepass')
            buf[o:o + len(raw)] = raw
        return bytes(buf)

    def save(self, path):
        out = self.to_bytes()
        SGO.parse(out)  # sanity: must re-parse
        with open(path, 'wb') as f:
            f.write(out)
        return out


def _align(x, a):
    return (x + a - 1) // a * a


def load(path):
    return SGO.load(path)
