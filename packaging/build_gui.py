# -*- coding: utf-8 -*-
"""把 bingpopo_gui 打成 Windows 双击可用的 onedir 发布版。

用法（系统 Python 3.11，需 PySide6 / PySide6-Fluent-Widgets / PyInstaller）::

    I:\python311\python.exe packaging\build_gui.py

流程：PyInstaller onedir 构建 → 拷 ffmpeg / README / LICENSE → 核对包体与
排除项 → 部署到 ``I:\冰魄的软件\冰魄魄方舟\`` → 建快捷方式
``I:\冰魄的软件\冰魄魄方舟.lnk`` 并回读 → 打 ZIP 并 testzip。
改名（冰魄魄GUI → 冰魄魄方舟）后旧目录与旧快捷方式在部署时改名/清理，不留两个。
启动冒烟另跑 ``packaging/smoke_gui.py <exe>``。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = Path(r'I:\python311\python.exe')
ENTRY = ROOT / 'packaging' / 'entry_gui.py'
ICON = ROOT / 'bingpopo_gui' / 'assets' / 'app.ico'
NAME = '冰魄魄方舟'
LEGACY_NAME = '冰魄魄GUI'

DIST_ROOT = ROOT / 'dist'
DIST = DIST_ROOT / NAME
TARGET_ROOT = Path(r'I:\冰魄的软件')
TARGET = TARGET_ROOT / NAME
LNK = TARGET_ROOT / '冰魄魄方舟.lnk'
LEGACY_LNK = TARGET_ROOT / '冰魄魄 GUI.lnk'

FFMPEG_CANDIDATES = [
    ROOT / 'ffmpeg' / 'ffmpeg.exe',
    TARGET_ROOT / '冰魄的B站视频下载助手' / 'ffmpeg' / 'ffmpeg.exe',
    Path(os.environ.get('LOCALAPPDATA', '')) / 'hermes' / 'tools'
    / 'ffmpeg-9.0.1-win32-x64' / 'bin' / 'ffmpeg.exe',
]
WORK = Path(os.environ.get('TMPDIR') or os.environ.get('TEMP') or DIST_ROOT) \
    / 'bingpopo_gui_build'

# 旧版 Fluent GUI 打包验证过的排除清单（全限定名；裸名不生效）
EXCLUDES = [
    'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets',
    'PySide6.QtWebEngineQuick', 'PySide6.QtQml', 'PySide6.QtQuick',
    'PySide6.QtQuickWidgets', 'PySide6.Qt3DCore', 'PySide6.Qt3DRender',
    'PySide6.QtCharts', 'PySide6.QtMultimedia', 'PySide6.QtMultimediaWidgets',
    'PySide6.QtPdf', 'PySide6.QtSql', 'PySide6.QtTest', 'PySide6.QtDesigner',
    'PySide6.QtNetworkAuth', 'PySide6.QtPositioning', 'PySide6.QtSensors',
    'PySide6.QtSerialPort',
    'numpy', 'scipy', 'matplotlib', 'contourpy',
]

# 绝不该出现在最终发布目录里的大件 DLL（瘦身核对基线：WebEngineCore 单个约 195MB）
FORBIDDEN_DLLS = ('Qt6WebEngineCore.dll',)
# 必须打进 PYZ 的模块（追更分栏依赖 bingpopo 包）
REQUIRED_MODULES = (
    'bingpopo_gui.app', 'bingpopo_gui.archive_page', 'bingpopo_gui.core',
    'bingpopo_gui.qr_std', 'bingpopo.config', 'bingpopo.store',
    'bingpopo.scheduler', 'bingpopo.watchlist', 'bingpopo.core',
    'bingpopo.archive',
)
FORBIDDEN_MODULES = ('numpy', 'scipy', 'matplotlib', 'contourpy')


def read_version():
    text = (ROOT / 'bingpopo_gui' / '__init__.py').read_text(encoding='utf-8')
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
    if not m:
        raise SystemExit('无法从 bingpopo_gui/__init__.py 读取 __version__')
    return m.group(1)


def find_ffmpeg():
    for p in FFMPEG_CANDIDATES:
        if p.is_file():
            return p
    return None


def dir_stats(root: Path):
    files = [p for p in root.rglob('*') if p.is_file()]
    return len(files), sum(p.stat().st_size for p in files)


def build(version: str, ffmpeg: Path | None):
    if not PYTHON.exists():
        raise SystemExit(f'Python not found: {PYTHON}')
    if ffmpeg is None:
        raise SystemExit('找不到 ffmpeg.exe（候选: %s）' % FFMPEG_CANDIDATES)
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    DIST_ROOT.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(PYTHON), '-m', 'PyInstaller', '--noconfirm', '--clean',
        '--onedir', '--windowed', '--name', NAME,
        '--distpath', str(DIST_ROOT),
        '--workpath', str(WORK / 'work'),
        '--specpath', str(WORK / 'spec'),
        '--paths', str(ROOT),
        '--icon', str(ICON),
        '--add-data', f'{ICON};assets',
        '--add-data', f'{ICON};.',
        '--hidden-import', 'bingpopo_gui.qr_std',
        '--hidden-import', 'bingpopo_gui.archive_page',
        '--collect-all', 'qfluentwidgets',
        '--collect-all', 'qframelesswindow',
        str(ENTRY),
    ]
    for mod in EXCLUDES:
        cmd += ['--exclude-module', mod]
    print('building:', NAME, version, flush=True)
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    # 外置依赖：ffmpeg（GUI 的合并与追更页音频抽取都要用）
    (DIST / 'ffmpeg').mkdir(parents=True, exist_ok=True)
    shutil.copy2(ffmpeg, DIST / 'ffmpeg' / 'ffmpeg.exe')
    for name in ('README.md', 'LICENSE', '更新日志.txt'):
        src = ROOT / name
        if src.exists():
            shutil.copy2(src, DIST / name)

    verify_release(version)
    return DIST


def pyz_modules(exe: Path):
    """读出 PyInstaller 归档内 PYZ 的模块清单（核对依赖是否进包）。"""
    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
    arch = CArchiveReader(str(exe))
    pyz_name = next(n for n in arch.toc if n.lower().endswith('.pyz'))
    tmp = WORK / 'verify_pyz.pyz'
    tmp.write_bytes(arch.extract(pyz_name))
    return set(ZlibArchiveReader(str(tmp)).toc.keys())


def verify_release(version: str):
    exe = DIST / f'{NAME}.exe'
    if not exe.is_file():
        raise SystemExit(f'缺少主程序: {exe}')
    if not (DIST / 'ffmpeg' / 'ffmpeg.exe').is_file():
        raise SystemExit('缺少 ffmpeg/ffmpeg.exe')
    internal = DIST / '_internal'
    for need in (internal / 'assets' / 'app.ico', internal / 'app.ico',
                 internal / 'PySide6' / 'QtWidgets.pyd',
                 internal / 'PySide6' / 'Qt6Widgets.dll'):
        if not need.is_file():
            raise SystemExit(f'缺少 {need}')
    # --collect-all 会把 qfluentwidgets 包内容放到 _internal/qfluentwidgets
    if not (internal / 'qfluentwidgets').is_dir():
        raise SystemExit('缺少 _internal/qfluentwidgets 资源目录')
    big = [p for p in DIST.rglob('*') if p.is_file() and p.name in FORBIDDEN_DLLS]
    if big:
        raise SystemExit('未瘦身，发现应排除的大件: %s' % [p.name for p in big])
    mods = pyz_modules(exe)
    missing = [m for m in REQUIRED_MODULES if m not in mods]
    if missing:
        raise SystemExit('PYZ 缺少模块: %s' % missing)
    leaked = sorted(m for m in mods
                    if any(m == f or m.startswith(f + '.') for f in FORBIDDEN_MODULES))
    if leaked:
        raise SystemExit('PYZ 混入了应排除的模块: %s' % leaked[:8])
    print('pyz modules:', len(mods), '| bingpopo_gui/bingpopo 已进包 | 无 numpy/scipy/matplotlib')
    n, size = dir_stats(DIST)
    print('release dir:', DIST)
    print('exe:', exe)
    print('files:', n, 'bytes:', size, '(%.1f MB)' % (size / 1048576))
    # 版本核对：入口脚本读取的 bingpopo_gui.__version__
    if version not in (ROOT / 'bingpopo_gui' / '__init__.py').read_text(encoding='utf-8'):
        raise SystemExit('版本核对失败')


def make_zip(version: str):
    zip_path = DIST_ROOT / f'bingpopo-ark-v{version}-win64.zip'
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(DIST.rglob('*')):
            if p.is_file():
                z.write(p, arcname=f'{NAME}/{p.relative_to(DIST).as_posix()}')
    with zipfile.ZipFile(zip_path) as z:
        bad = z.testzip()
        if bad is not None:
            raise SystemExit(f'ZIP 校验失败: {bad}')
        names = z.namelist()
    if f'{NAME}/{NAME}.exe' not in names:
        raise SystemExit('ZIP 内缺少主程序')
    if f'{NAME}/ffmpeg/ffmpeg.exe' not in names:
        raise SystemExit('ZIP 内缺少 ffmpeg')
    n, size = dir_stats(DIST)
    if len(names) != n:
        raise SystemExit(f'ZIP 条目数 {len(names)} != 发布目录文件数 {n}')
    print('zip:', zip_path, 'entries:', len(names),
          '(%.1f MB)' % (zip_path.stat().st_size / 1048576))
    return zip_path


def deploy():
    if TARGET.exists():
        backup = TARGET.with_name(TARGET.name + '.previous')
        if backup.exists():
            shutil.rmtree(backup)
        TARGET.rename(backup)
    shutil.copytree(DIST, TARGET)
    print('deployed:', TARGET)


def make_shortcut():
    import win32com.client
    sh = win32com.client.Dispatch('WScript.Shell')
    exe = TARGET / f'{NAME}.exe'
    sc = sh.CreateShortcut(str(LNK))
    sc.TargetPath = str(exe)
    sc.WorkingDirectory = str(TARGET)
    sc.IconLocation = str(exe) + ',0'
    sc.Description = '冰魄魄方舟（Bingpopo Ark）'
    sc.Save()
    # Unicode COM 回读核对
    back = sh.CreateShortcut(str(LNK))
    print('lnk:', LNK)
    print('  TargetPath      :', back.TargetPath)
    print('  WorkingDirectory:', back.WorkingDirectory)
    print('  Arguments       :', back.Arguments)
    if os.path.normcase(back.TargetPath) != os.path.normcase(str(exe)):
        raise SystemExit('快捷方式 TargetPath 回读不一致')
    if os.path.normcase(back.WorkingDirectory) != os.path.normcase(str(TARGET)):
        raise SystemExit('快捷方式 WorkingDirectory 回读不一致')
    return LNK


def retire_legacy():
    """旧名「冰魄魄GUI」目录改名保留（.previous，可回滚），旧快捷方式删掉，别留两个入口。"""
    legacy_dir = TARGET_ROOT / LEGACY_NAME
    if legacy_dir.exists():
        backup = legacy_dir.with_name(legacy_dir.name + '.previous')
        if backup.exists():
            shutil.rmtree(backup)
        legacy_dir.rename(backup)
        print('legacy dir retired:', backup)
    if LEGACY_LNK.exists():
        LEGACY_LNK.unlink()
        print('legacy lnk removed:', LEGACY_LNK)


def main():
    version = read_version()
    ffmpeg = find_ffmpeg()
    print('version:', version)
    print('ffmpeg :', ffmpeg)
    build(version, ffmpeg)
    zip_path = make_zip(version)
    deploy()
    retire_legacy()
    lnk = make_shortcut()
    print('DONE')
    print('exe :', TARGET / f'{NAME}.exe')
    print('lnk :', lnk)
    print('zip :', zip_path)


if __name__ == '__main__':
    main()
