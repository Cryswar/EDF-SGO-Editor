"""Resolve game paths independently of the host filesystem's case rules."""
import os


def game_name(path):
    return path.replace('\\', '/').rsplit('/', 1)[-1]


def child(parent, name):
    """Use actual spelling, even on case-sensitive volumes. Never guess between duplicates."""
    try:
        names = os.listdir(parent)
    except FileNotFoundError:
        names = []
    key = name.casefold()
    matches = [n for n in names if n.casefold() == key]
    if len(matches) > 1:
        raise ValueError('Ambiguous names in %s: %s. Resolve duplicate casing first.' %
                         (parent, ', '.join(sorted(matches))))
    return os.path.join(parent, matches[0] if matches else name)


def mod_path(root, rel, rename=False):
    parts = rel.replace('\\', '/').split('/')
    if any(part in ('', '.', '..') or ':' in part for part in parts):
        raise ValueError('Invalid Mods path: %s' % rel)
    path = root
    for part in parts[:-1]:
        path = child(path, part)
    # A rename must use the requested final spelling even when the old name matches.
    full = os.path.join(path, parts[-1]) if rename else child(path, parts[-1])
    base = os.path.realpath(root)
    if os.path.commonpath([base, os.path.realpath(full)]) != base:
        raise ValueError('Path outside Mods: %s' % rel)
    return full
