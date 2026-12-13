"""Read-only access to CRI CPK archives (Root.cpk etc.) - list files and extract them.

Handles the encrypted @UTF tables used by EDF 4.1 and CRILAYLA-compressed entries.
Only the TOC (named files) is used; the archive is never written.
"""
import os
import struct


def _decrypt_utf(b):
    """CRI's table obfuscation: XOR with a byte stream m, m *= 0x4115 (16-bit), starting at 0x655F."""
    if b[:4] == b'@UTF':
        return bytes(b)
    out = bytearray(b)
    m = 0x655F
    for i in range(len(out)):
        out[i] ^= m & 0xFF
        m = (m * 0x4115) & 0xFFFF
    return bytes(out)


def parse_utf(b):
    """Parse an @UTF table into (table_name, [row dicts])."""
    b = _decrypt_utf(b)
    if b[:4] != b'@UTF':
        raise ValueError('not an @UTF table')
    size, rows_off, str_off, data_off, name_off, ncols, row_len, nrows = struct.unpack('>IIIIIHHI', b[4:32])
    base = 8
    rows_off += base
    str_off += base
    data_off += base

    def cstr(o):
        o += str_off
        e = b.index(b'\0', o)
        return b[o:e].decode('utf-8', 'replace')

    fmt = {0: ('>B', 1), 1: ('>b', 1), 2: ('>H', 2), 3: ('>h', 2), 4: ('>I', 4), 5: ('>i', 4),
           6: ('>Q', 8), 7: ('>q', 8), 8: ('>f', 4), 9: ('>d', 8)}

    def read(t, o):
        if t in fmt:
            f, n = fmt[t]
            return struct.unpack(f, b[o:o + n])[0], n
        if t == 0xA:
            return cstr(struct.unpack('>I', b[o:o + 4])[0]), 4
        if t == 0xB:
            do, dn = struct.unpack('>II', b[o:o + 8])
            return b[data_off + do:data_off + do + dn], 8
        raise ValueError('unknown UTF column type %x' % t)

    cols = []
    o = 32
    for _ in range(ncols):
        flags = b[o]
        name = cstr(struct.unpack('>I', b[o + 1:o + 5])[0])
        o += 5
        storage, t = flags & 0xF0, flags & 0x0F
        const = None
        if storage in (0x30, 0x70):
            const, n = read(t, o)
            o += n
        cols.append((name, storage, t, const))
    rows = []
    for r in range(nrows):
        o = rows_off + r * row_len
        row = {}
        for name, storage, t, const in cols:
            if storage == 0x50:
                row[name], n = read(t, o)
                o += n
            elif storage in (0x30, 0x70):
                row[name] = const
            else:
                row[name] = None
        rows.append(row)
    return cstr(name_off), rows


def crilayla_decompress(src):
    """Decompress a CRILAYLA block (bit stream read backwards; 0x100-byte raw prefix stored at the end)."""
    uncomp, hdr_off = struct.unpack('<II', src[8:16])
    out = bytearray(uncomp + 0x100)
    out[0:0x100] = src[hdr_off + 0x10:hdr_off + 0x110]
    pos = len(src) - 0x100 - 1
    out_end = 0x100 + uncomp - 1
    pool = 0
    left = 0
    done = 0

    def bits(n):
        nonlocal pos, pool, left
        v = 0
        while n:
            if left == 0:
                pool = src[pos]
                left = 8
                pos -= 1
            take = left if left < n else n
            v = (v << take) | ((pool >> (left - take)) & ((1 << take) - 1))
            left -= take
            n -= take
        return v

    vle = (2, 3, 5, 8)
    while done < uncomp:
        if bits(1):
            ref = out_end - done + bits(13) + 3
            length = 3
            for lv in vle:
                x = bits(lv)
                length += x
                if x != (1 << lv) - 1:
                    break
            else:
                while True:
                    x = bits(8)
                    length += x
                    if x != 0xFF:
                        break
            for _ in range(length):
                out[out_end - done] = out[ref]
                ref -= 1
                done += 1
        else:
            out[out_end - done] = bits(8)
            done += 1
    return bytes(out)


class CPK:
    def __init__(self, path):
        self.path = path
        self.files = {}  # 'DIR/NAME' upper-case -> (offset, size, extract_size, display path)
        with open(path, 'rb') as f:
            head = f.read(16)
            if head[:4] != b'CPK ':
                raise ValueError('not a CPK: %s' % path)
            n = struct.unpack('<Q', head[8:16])[0]
            _, rows = parse_utf(f.read(n))
            h = rows[0]
            toc = h.get('TocOffset')
            content = h.get('ContentOffset') or 0
            if not toc:
                raise ValueError('CPK has no named TOC: %s' % path)
            f.seek(toc)
            th = f.read(16)
            if th[:4] != b'TOC ':
                raise ValueError('bad TOC header in %s' % path)
            _, entries = parse_utf(f.read(struct.unpack('<Q', th[8:16])[0]))
            base = self._find_base(f, entries, [0x800, toc, content, min(toc, content), 0])
            for e in entries:
                d = (e.get('DirName') or '').replace('\\', '/').strip('/')
                name = e.get('FileName') or ''
                disp = (d + '/' + name) if d else name
                self.files[disp.upper()] = (base + e['FileOffset'], e['FileSize'], e.get('ExtractSize') or e['FileSize'], disp)

    @staticmethod
    def _find_base(f, entries, candidates):
        """File offsets are relative to some base that differs between CPK builds (EDF 4.1 Root.cpk: 0x800).
        Pick the candidate that puts compressed entries on a CRILAYLA header."""
        probe = [e for e in entries if (e.get('ExtractSize') or 0) > (e.get('FileSize') or 0)][:8]
        if not probe:
            return candidates[0]
        for base in candidates:
            ok = True
            for e in probe:
                f.seek(base + e['FileOffset'])
                if f.read(8) != b'CRILAYLA':
                    ok = False
                    break
            if ok:
                return base
        raise ValueError('could not locate file data in CPK')

    def list(self, prefix=''):
        p = prefix.upper()
        return [v[3] for k, v in self.files.items() if k.startswith(p)]

    def has(self, name):
        return name.replace('\\', '/').upper() in self.files

    def read(self, name):
        off, size, ext, _ = self.files[name.replace('\\', '/').upper()]
        with open(self.path, 'rb') as f:
            f.seek(off)
            data = f.read(size)
        if data[:8] == b'CRILAYLA':
            data = crilayla_decompress(data)
        return data


def open_game_cpks(game_dir, names=('Root.cpk',)):
    out = []
    for n in names:
        p = os.path.join(game_dir, n)
        if os.path.exists(p):
            out.append(CPK(p))
    return out
