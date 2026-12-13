"""Build allowlisted, versioned Windows and source ZIPs in releases/."""
from pathlib import Path
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from launcher import VERSION, PROFILES

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'releases'
NAME = 'EDF-SGO-Editor-' + VERSION


def archive(folder, suffix):
    target = OUT / (NAME + '-' + suffix + '.zip')
    with zipfile.ZipFile(target.with_suffix('.tmp'), 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(folder.rglob('*')):
            if path.is_file():
                arcname = (Path(NAME) / path.relative_to(folder)).as_posix()
                if path.suffix in ('.command', '.sh'):
                    info = zipfile.ZipInfo(arcname)
                    info.create_system = 3  # Unix mode bits even when packaging on Windows
                    info.external_attr = 0o100755 << 16
                    z.writestr(info, path.read_bytes().replace(b'\r\n', b'\n'), zipfile.ZIP_DEFLATED)
                else:
                    z.write(path, arcname)
    target.with_suffix('.tmp').replace(target)
    print(target.name, target.stat().st_size, 'bytes')
    return hashlib.sha256(target.read_bytes()).hexdigest() + '  ' + target.name


def build(work):
    src = work / 'source'
    src.mkdir()
    for name in ('launcher.py', 'edfpaths.py', 'server.py', 'sgo.py', 'cpk.py', 'textsync.py', 'index.html',
                 'model_colors.json', 'LICENSE', 'README.md', 'build_release.py', 'test_editor.py'):
        shutil.copy2(ROOT / name, src)
    labels = json.loads((ROOT / 'labels.json').read_text(encoding='utf-8'))
    for key, entry in list(labels['monsters'].items()):
        if key.startswith('SUMMON_') or key == 'STORMBEE' and 'Copy of' in str(entry):
            del labels['monsters'][key]
    (src / 'labels.json').write_text(json.dumps(labels, ensure_ascii=False, indent=1), encoding='utf-8')
    for p in PROFILES.values():
        for ext in ('bat', 'sh', 'command'):
            shutil.copy2(ROOT / (p['title'] + ' Editor.' + ext), src)
    if sys.platform != 'win32' or '--source-only' in sys.argv:
        print(archive(src, 'Source'))
        return
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--onedir', '--noupx', '--console',
                    '--name', 'EDFEditor', '--log-level', 'WARN',
                    '--add-data', 'source/index.html:.', '--add-data', 'source/labels.json:.',
                    '--add-data', 'source/model_colors.json:.', '--distpath', str(work / 'dist'),
                    '--workpath', str(work / 'build'), '--specpath', str(work),
                    str(src / 'launcher.py')], cwd=src, check=True)
    binary = work / 'dist' / 'EDFEditor'
    shutil.copy2(src / 'README.md', binary)
    shutil.copy2(src / 'LICENSE', binary)
    shutil.copy2(Path(sys.base_prefix) / 'LICENSE.txt', binary / 'Python-LICENSE.txt')
    for p in PROFILES.values():
        (binary / (p['title'] + ' Editor.bat')).write_text(
            '@echo off\n"%~dp0EDFEditor.exe" ' + p['id'] + ' %*\nif errorlevel 1 pause\n', encoding='ascii')
    checks = [archive(binary, 'Windows-x64'), archive(src, 'Source')]
    (OUT / (NAME + '-SHA256.txt')).write_text('\n'.join(checks) + '\n', encoding='ascii')


if __name__ == '__main__':
    OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        build(Path(tmp))

