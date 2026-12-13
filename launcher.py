"""Game profiles, Steam discovery and per-game settings. No game writes at startup."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from edfpaths import child

VERSION = '1.0.0-rc2'


def user_data():
    if os.getenv('SGOEDITOR_DATA'):
        return Path(os.environ['SGOEDITOR_DATA']).expanduser()
    if sys.platform == 'darwin':
        return Path.home() / 'Library/Application Support/EDF SGO Editor'
    if sys.platform == 'win32':
        return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'EDF SGO Editor'
    return xdg_data() / 'edf-sgo-editor'


def xdg_data():
    path = Path(os.getenv('XDG_DATA_HOME', ''))
    return path if path.is_absolute() else Path.home() / '.local/share'


DATA = user_data().resolve()

PROFILES = {
    'EDF41': dict(id='EDF41', title='EDF 4.1', exe='EDF41.exe', app='410320', port=8741,
                  table='WEAPON/_WEAPONTABLE.SGO', text='WEAPON/_WEAPONTEXT.SGO',
                  text_langs=[], text_pattern=None, texttable='ETC/TEXTTABLE_STEAM_EN.TXT_SGO',
                  features=dict(stars=False, textSync=False, weaponClone=False, scaling=False, classCards=False)),
    'EDF5': dict(id='EDF5', title='EDF 5', exe='EDF5.exe', app='1007040', port=8742,
                 table='WEAPON/WEAPONTABLE.SGO', text='WEAPON/WEAPONTEXT.EN.SGO',
                 text_langs=['EN', 'JA', 'CN', 'KR'], text_pattern='WEAPON/WEAPONTEXT.%s.SGO',
                 texttable='ETC/TEXTTABLE_XBOX.EN.TXT_SGO',
                 features=dict(stars=True, textSync=True, weaponClone=True, scaling=True, classCards=True)),
}


def read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return {}


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            f.close()
            tmp.unlink()
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def valid(folder, profile):
    try:
        return all(os.path.isfile(child(folder, name)) for name in (profile['exe'], 'Root.cpk'))
    except (NotADirectoryError, PermissionError):
        return False


def remember(profile, value):
    folder = Path(value.strip().strip('"')).expanduser()
    if not folder.is_absolute() or not valid(folder, profile):
        raise ValueError('Select the full folder containing %s and Root.cpk.' % profile['exe'])
    write_json(DATA / profile['id'] / 'settings.json', {'folder': str(folder)})
    return folder


def steam_roots():
    home = Path.home()
    if sys.platform == 'darwin':
        yield home / 'Library/Application Support/Steam'
        return
    if sys.platform != 'win32':
        yield xdg_data() / 'Steam'
        for location in ('.local/share/Steam', '.steam/steam', '.steam/root',
                         '.var/app/com.valvesoftware.Steam/.local/share/Steam',
                         'snap/steam/common/.local/share/Steam'):
            yield home / location
        return
    import winreg
    for hive, key, value in [(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam', 'SteamPath'),
                             (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Valve\Steam', 'InstallPath')]:
        try:
            with winreg.OpenKey(hive, key) as k:
                yield Path(winreg.QueryValueEx(k, value)[0])
        except OSError:
            pass
    for key in ('ProgramFiles(x86)', 'ProgramFiles'):
        if os.getenv(key):
            yield Path(os.environ[key]) / 'Steam'
    for drive in 'CDEFGHIJKLMNOPQRSTUVWXYZ':
        for name in ('Steam', 'SteamLibrary'):
            yield Path(drive + ':/') / name


def vdf_values(path, key):
    try:
        content = path.read_text(encoding='utf-8-sig')
    except (OSError, UnicodeError):
        return []
    return [s.replace('\\\\', '\\') for s in re.findall('"' + key + r'"\s*"([^"]+)"', content, re.I)]


def discover(profile, roots=None):
    seen = set()
    for root in steam_roots() if roots is None else roots:
        try:
            if not root.is_dir():
                continue
            libraries = vdf_values(Path(child(root, 'steamapps')) / 'libraryfolders.vdf', 'path')
        except (NotADirectoryError, PermissionError):
            continue
        for library in [root, *map(Path, libraries)]:
            if library in seen:
                continue
            seen.add(library)
            if not library.is_absolute():
                continue
            try:
                apps = Path(child(library, 'steamapps'))
            except (NotADirectoryError, PermissionError):
                continue
            for name in vdf_values(apps / ('appmanifest_%s.acf' % profile['app']), 'installdir'):
                try:
                    folder = Path(child(child(apps, 'common'), name))
                except (NotADirectoryError, PermissionError):
                    continue
                if valid(folder, profile):
                    return folder


def choose(profile):
    title = 'Select the %s folder containing %s and Root.cpk' % (profile['title'], profile['exe'])
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox
    except ImportError:
        return remember(profile, input(title + '\n> '))
    try:
        root = tk.Tk()
    except tk.TclError:
        return remember(profile, input(title + '\n> '))
    root.withdraw()
    try:
        while True:
            value = filedialog.askdirectory(title=title, mustexist=True, parent=root)
            if not value:
                raise SystemExit(0)
            try:
                return remember(profile, value)
            except ValueError as exc:
                messagebox.showerror(title, str(exc), parent=root)
    finally:
        root.destroy()


def resolve(game=None, browse=False, interactive=False):
    explicit = os.getenv('SGOEDITOR_GAME')
    profiles = [PROFILES[game]] if game else list(PROFILES.values())
    if explicit and not browse:
        folder = Path(explicit.strip().strip('"')).expanduser().resolve()
        for profile in profiles:
            if valid(folder, profile):
                return str(folder), profile
        raise ValueError('Invalid SGOEDITOR_GAME for the requested game: %s' % folder)
    if not game:
        for folder in (Path.cwd(), Path(__file__).resolve().parent.parent):
            for profile in profiles:
                if valid(folder, profile):
                    return str(folder), profile
        if not interactive:
            raise ValueError('Set SGOEDITOR_GAME or run launcher.py.')
        game = {'1': 'EDF41', '2': 'EDF5'}.get(input('1. EDF 4.1\n2. EDF 5\nSelect 1 or 2 > ').strip())
        if not game:
            raise ValueError('Choose 1 or 2.')
    profile = PROFILES[game]
    if not browse:
        saved = read_json(DATA / game / 'settings.json').get('folder')
        if saved and valid(Path(saved), profile):
            return saved, profile
        folder = discover(profile)
        if folder:
            return str(folder), profile
    if not interactive:
        raise ValueError('Could not locate ' + profile['title'])
    return str(choose(profile)), profile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('game', choices=PROFILES, nargs='?')
    parser.add_argument('--browse', action='store_true')
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    folder, profile = resolve(args.game, args.browse, interactive=True)
    os.environ['SGOEDITOR_GAME'] = folder
    os.environ['SGOEDITOR_PROFILE'] = profile['id']
    import server
    server.main()


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Editor startup failed:', exc)
        if getattr(sys, 'frozen', False) and not sys.argv[1:]:
            input('Press Enter to close.')
        raise
