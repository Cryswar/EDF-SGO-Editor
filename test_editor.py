"""Run python -B test_editor.py. Game tests read stock archives and write only in temporary folders."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import edfpaths
import launcher as L
import textsync


class Tests(unittest.TestCase):
    def test_secondary_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps = root / 'steamapps'
            apps.mkdir()
            library = root / 'Other Library'
            (apps / 'libraryfolders.vdf').write_text('"path" ' + json.dumps(str(library), ensure_ascii=False), encoding='utf8')
            game = library / 'steamapps/common/Custom'
            game.mkdir(parents=True)
            (library / 'steamapps/appmanifest_1007040.acf').write_text('"installdir" "Custom"')
            (game / 'EDF5.exe').touch()
            p = L.PROFILES['EDF5']
            self.assertIsNone(L.discover(p, [root]))
            (game / 'Root.cpk').touch()
            self.assertEqual(L.discover(p, [root]), game)
            with patch.object(L, 'DATA', root), patch.dict(os.environ, SGOEDITOR_GAME=''):
                L.remember(p, str(game))
                self.assertEqual(L.resolve('EDF5')[0], str(game))
                with self.assertRaises(ValueError):
                    L.remember(L.PROFILES['EDF41'], str(game))
                with patch.dict(os.environ, SGOEDITOR_GAME=str(game)):
                    with self.assertRaises(ValueError):
                        L.resolve('EDF41')

    def test_platform_defaults(self):
        home = Path.home()
        with patch.dict(os.environ, SGOEDITOR_DATA='', XDG_DATA_HOME=str(home / 'my data')):
            with patch.object(sys, 'platform', 'linux'):
                roots = list(L.steam_roots())
                self.assertIn(home / 'my data/Steam', roots)
                self.assertIn(home / '.var/app/com.valvesoftware.Steam/.local/share/Steam', roots)
                self.assertIn(home / 'snap/steam/common/.local/share/Steam', roots)
                self.assertEqual(L.user_data(), home / 'my data/edf-sgo-editor')
            with patch.object(sys, 'platform', 'darwin'):
                support = home / 'Library/Application Support'
                self.assertEqual(list(L.steam_roots()), [support / 'Steam'])
                self.assertEqual(L.user_data(), support / 'EDF SGO Editor')

    def test_case_sensitive_paths(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'WeaPon'
            folder.mkdir()
            original = folder / 'Sample.sgo'
            original.touch()
            self.assertEqual(edfpaths.mod_path(root, r'WEAPON\SAMPLE.SGO'), str(original))
            self.assertEqual(edfpaths.mod_path(root, 'weapon/New.SGO'), str(folder / 'New.SGO'))
            renamed = edfpaths.mod_path(root, 'weapon/SAMPLE.SGO', rename=True)
            os.replace(original, renamed)
            self.assertEqual(os.listdir(folder), ['SAMPLE.SGO'])
            for invalid in ('../test', 'WEAPON/../outside', '/absolute', r'C:\test'):
                with self.assertRaises(ValueError):
                    edfpaths.mod_path(root, invalid)
            with patch.object(os, 'listdir', return_value=['weapon', 'WEAPON']):
                with self.assertRaisesRegex(ValueError, 'Ambiguous'):
                    edfpaths.mod_path(root, 'weapon/test.sgo')
            self.assertEqual(edfpaths.game_name(r'app:\Weapon\Mixed.sgo'), 'Mixed.sgo')

    def test_mixed_case_steam(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps = root / 'SteamApps'
            folder = apps / 'Common/EDF Test'
            folder.mkdir(parents=True)
            (apps / 'appmanifest_410320.acf').write_text('"installdir" "edf test"')
            (folder / 'edf41.EXE').touch()
            (folder / 'ROOT.CPK').touch()
            self.assertEqual(str(L.discover(L.PROFILES['EDF41'], [root])), str(folder))

    def test_star_preview(self):
        for mode, expected in [(0, [75, 100, 115]), (1, [125, 100, 85])]:
            self.assertEqual([textsync.star_value([100, mode, 0, 8, .25, 1], n)
                              for n in (0, 5, 10)], expected)

    def game(self, key):
        with patch.dict(os.environ, SGOEDITOR_GAME=''):
            try:
                folder, profile = L.resolve(key)
            except ValueError:
                self.skipTest('No installation for ' + key)
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, SGOEDITOR_GAME=folder, SGOEDITOR_PROFILE=key,
                       SGOEDITOR_DATA=tmp, SGOEDITOR_MODS=str(Path(tmp) / 'Mods'), SGOEDITOR_BACKUPS='')
            subprocess.run([sys.executable, '-B', __file__, '--isolated', tmp], check=True, env=env)

    def test_edf41(self):
        self.game('EDF41')

    def test_edf5(self):
        self.game('EDF5')


def integration(tmp):
    import server as s
    import sgo
    key = s.PROFILE['id']
    mods = Path(tmp) / 'Mods'
    if (Path(s.MODS) != mods or s.USER != Path(tmp) / key or
            Path(s.BACKUPS) != s.USER / 'backups' or mods.exists()):
        raise RuntimeError('Tests require isolated storage')
    assert s.api_info({})['game'] == key
    assert s.PORT == int(os.getenv('SGOEDITOR_PORT') or (8741 if key == 'EDF41' else 8742))
    profile = s.api_files({})
    assert not profile['hasMods'] and profile['cpk'] and profile['files']
    assert profile['features']['weaponClone'] == (key == 'EDF5')
    rows = s.api_weapontable({})['rows']
    assert len(rows) == {'EDF41': 827, 'EDF5': 1187}[key], len(rows)
    rel = 'WEAPON/' + os.path.basename(rows[0]['file'])
    for path in [rel, s.WEAPONTABLE, s.WEAPONTEXT, s.CONFIG]:
        data = s.vanilla_bytes(path)[0]
        assert sgo.SGO.parse(data).to_bytes() == data, path
    doc = s.api_open({'path': [rel]})
    assert doc['source'] == 'vanilla' and not mods.exists()
    assert doc['table']['name'] == rows[0]['en']
    weapon_dir = mods / 'Weapon'
    if key == 'EDF5':
        weapon_dir.mkdir(parents=True)
        assert doc['text'] and doc['scaling']
        clone = s.api_clone(dict(source=rel, file='TestClone', name='Editor Regression Test'))
        assert clone['ok'] and len(s.api_weapontable({})['rows']) == len(rows) + 1
        renamed = s.api_rename(dict(path=clone['path'], file='TESTCLONE'))
        assert renamed['ok'] and 'TESTCLONE.SGO' in os.listdir(weapon_dir)
        assert 'TestClone.SGO' not in os.listdir(weapon_dir)
        for lang in s.PROFILE['text_langs']:
            assert len(s.text_rows(s.load_cached(s.text_path(lang)))) == len(rows) + 1
    else:
        try:
            s.api_clone({})
        except ValueError:
            pass
        else:
            raise AssertionError('Cloning enabled on EDF 4.1')
    node = doc['vars'][dict(doc['names'])['AmmoDamage']]
    if node['t'] == 'ptr':
        node = node['v'][0]
    node['v'] += 1
    body = dict(path=rel, vars=doc['vars'], sync_text=key == 'EDF5')
    result = s.api_save(body)
    assert result['created'] and 'text_error' not in result, result
    if key == 'EDF5':
        assert result['text']
    written = Path(s.find_ci(rel.swapcase()))
    if key == 'EDF5':
        assert str(written.parent) == str(weapon_dir) and 'WEAPON' not in os.listdir(mods)
    first = written.read_bytes()
    assert first != s.vanilla_bytes(rel)[0]
    assert s.api_open({'path': [rel]})['vars'] == doc['vars']
    node['v'] += 1
    saved = s.api_save(body)
    assert Path(saved['backup']).read_bytes() == first and written.read_bytes() != first
    src = Path(s.HERE) / 'labels.json'
    before = src.read_bytes()
    s.set_object_name('TEST', 'Demo')
    assert s.labels()['monsters']['TEST']['name'] == 'Demo' and src.read_bytes() == before
    print(key, len(rows), 'rows, isolated edits and backups passed')


if __name__ == '__main__':
    if sys.argv[1:2] == ['--isolated']:
        integration(sys.argv[2])
    else:
        unittest.main(verbosity=2)
