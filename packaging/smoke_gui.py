# -*- coding: utf-8 -*-
"""冰魄魄方舟（Bingpopo Ark）冻结版冒烟验收：``--version`` + 桌面会话首窗 + 退出。

用法::

    I:\\python311\\python.exe packaging\\smoke_gui.py <exe> [--keep]

* 隔离 ``LOCALAPPDATA`` / ``TEMP`` / ``TMP`` / ``BINGPOPO_*`` 到临时目录，不碰
  用户真实数据；
* ``--version``：用 ``BINGPOPO_VERSION_OUT`` 读回入口脚本写出的版本号；
* 启动 GUI：按 PID 枚举可见窗口，核对标题含 ``冰魄魄方舟 v<版本>``，持续观察
  数秒确认进程不崩，再用 ``WM_CLOSE`` 正常退出（超时才 taskkill 该 PID）。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WM_CLOSE = 0x0010
user32 = ctypes.windll.user32


def expected_version():
    text = (ROOT / 'bingpopo_gui' / '__init__.py').read_text(encoding='utf-8')
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
    if not m:
        raise SystemExit('读不到 bingpopo_gui/__init__.py 的 __version__')
    return m.group(1)


def make_env(isolated: Path):
    env = os.environ.copy()
    for k in ('PYTHONPATH', 'PYTHONHOME', 'QT_QPA_PLATFORM', 'QT_SCALE_FACTOR',
              'BINGPOPO_FFMPEG'):
        env.pop(k, None)
    local = isolated / 'localappdata'
    temp = isolated / 'temp'
    local.mkdir(parents=True, exist_ok=True)
    temp.mkdir(parents=True, exist_ok=True)
    env['LOCALAPPDATA'] = str(local)
    env['TEMP'] = str(temp)
    env['TMP'] = str(temp)
    env['BINGPOPO_GUI_DATA_DIR'] = str(local / 'bingpopo-gui')
    env['BINGPOPO_DATA_DIR'] = str(local / 'bingpopo')
    env['BINGPO_DIAG_DIR'] = str(isolated / 'diag')
    version_file = local / 'version.txt'
    env['BINGPOPO_VERSION_OUT'] = str(version_file)
    return env, version_file


def windows_for_pid(pid: int):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _cb(hwnd, _lparam):
        p = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buf, 512)
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            if buf.value:
                found.append({'hwnd': int(hwnd), 'title': buf.value,
                              'class': cls.value})
        return True

    user32.EnumWindows(_cb, 0)
    return found


def dialog_texts(pid: int):
    """崩溃弹窗（#32770）里 Static 子控件的文字，方便直报 traceback。"""
    texts = []
    for w in windows_for_pid(pid):
        if w['class'] != '#32770':
            continue

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _child(hwnd, _lparam):
            buf = ctypes.create_unicode_buffer(4096)
            user32.GetWindowTextW(hwnd, buf, 4096)
            if buf.value:
                texts.append(buf.value)
            return True

        user32.EnumChildWindows(w['hwnd'], _child, 0)
    return texts


def main():
    if len(sys.argv) < 2:
        raise SystemExit('用法: smoke_gui.py <exe>')
    exe = Path(sys.argv[1]).resolve()
    if not exe.is_file():
        raise SystemExit(f'找不到 EXE: {exe}')
    ver = expected_version()
    stamp = time.strftime('%Y%m%d_%H%M%S')
    base = Path(os.environ.get('TMPDIR') or os.environ.get('TEMP') or ROOT) \
        / f'bingpopo_gui_smoke_{stamp}'
    isolated = base / 'iso'
    env, version_file = make_env(isolated)
    result = {'exe': str(exe), 'expected_version': ver,
              'isolated_dir': str(isolated), 'checks': {}}
    ok = True

    # 1) --version
    r = subprocess.run([str(exe), '--version'], cwd=str(exe.parent), env=env,
                       capture_output=True, timeout=120)
    vtext = version_file.read_text(encoding='utf-8').strip() \
        if version_file.is_file() else ''
    result['checks']['version'] = {
        'returncode': r.returncode, 'version_file': vtext,
        'stdout': r.stdout.decode('utf-8', 'replace').strip(),
    }
    if r.returncode != 0 or vtext != f'bingpopo-gui {ver}':
        ok = False

    # 2) GUI 启动冒烟（隔离目录）
    proc = subprocess.Popen([str(exe)], cwd=str(exe.parent), env=env)
    pid = proc.pid
    samples = []
    win = None
    title_expected = f'冰魄魄方舟 v{ver}'
    t0 = time.time()
    while time.time() - t0 < 30:
        time.sleep(0.5)
        rc = proc.poll()
        ws = windows_for_pid(pid)
        samples.append({'t': round(time.time() - t0, 1), 'alive': rc is None,
                        'windows': [w['title'] for w in ws]})
        for w in ws:
            if title_expected in w['title']:
                win = w
        if rc is not None:
            break
        if win:
            break
    first_window_s = round(time.time() - t0, 1)
    result['checks']['window'] = {'pid': pid, 'first_window_s': first_window_s,
                                  'window': win, 'expected_title': title_expected}
    if win is None or proc.poll() is not None:
        ok = False
        result['checks']['diagnostics'] = {
            'samples': samples[-6:], 'dialogs': dialog_texts(pid),
            'returncode': proc.poll(),
        }
    else:
        # 窗口出现后再观察几秒，确认不崩
        observe = []
        for _ in range(8):
            time.sleep(0.5)
            observe.append({'alive': proc.poll() is None,
                            'windows': [w['title'] for w in windows_for_pid(pid)]})
        still_alive = proc.poll() is None and any(
            title_expected in w['title'] for w in windows_for_pid(pid))
        result['checks']['observe'] = {'alive_after_4s': still_alive,
                                       'samples': observe[-2:]}
        if not still_alive:
            ok = False
            result['checks']['diagnostics'] = {
                'samples': observe[-4:], 'dialogs': dialog_texts(pid),
                'returncode': proc.poll()}
        else:
            # 3) WM_CLOSE 正常退出，超时再按本进程 PID taskkill
            user32.PostMessageW(win['hwnd'], WM_CLOSE, 0, 0)
            closed = None
            for _ in range(24):
                time.sleep(0.5)
                if proc.poll() is not None:
                    closed = 'WM_CLOSE'
                    break
            if closed is None:
                subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'],
                               capture_output=True, timeout=30)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                closed = 'taskkill'
            time.sleep(0.5)
            result['checks']['exit'] = {'closed_by': closed,
                                        'returncode': proc.poll()}
            if proc.poll() is None:
                ok = False

    # 隔离数据目录里生成的文件（证明启动链路落地，且没碰真实目录）
    data_root = isolated / 'localappdata'
    result['isolated_files'] = sorted(
        str(p.relative_to(data_root)) for p in data_root.rglob('*') if p.is_file()
    )[:30] if data_root.is_dir() else []
    result['ok'] = ok
    out = base / 'result.json'
    try:
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                       encoding='utf-8')
    except OSError:
        out = None
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not ok:
        sys.exit(1)


if __name__ == '__main__':
    main()
