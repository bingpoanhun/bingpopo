# -*- coding: utf-8 -*-
"""冰魄魄方舟（Bingpopo Ark）的 PyInstaller 入口脚本。

* 双击：正常启动 ``bingpopo_gui`` 图形界面；
* ``--version``：只输出版本号（窗口模式没有控制台时，可用环境变量
  ``BINGPOPO_VERSION_OUT`` 指定写到哪个文件），不创建窗口；
* 打包后的 onedir 目录若带 ``ffmpeg/ffmpeg.exe``，把它设成
  ``BINGPOPO_FFMPEG``，供命令行内核 ``bingpopo.core.find_ffmpeg()`` 使用
  （GUI 内核自己会先找 ``BASE_DIR/ffmpeg/ffmpeg.exe``）。
"""
import os
import sys


def _base_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _print_version():
    from bingpopo_gui import __version__
    text = 'bingpopo-gui %s' % __version__
    out = os.environ.get('BINGPOPO_VERSION_OUT')
    if out:
        try:
            with open(out, 'w', encoding='utf-8') as f:
                f.write(text + '\n')
        except OSError:
            pass
    for stream in (sys.stdout, sys.__stdout__):
        try:
            if stream is not None:
                stream.write(text + '\n')
                stream.flush()
                break
        except Exception:
            continue
    return 0


def main():
    if '--version' in sys.argv[1:]:
        return _print_version()
    base = _base_dir()
    ffmpeg = os.path.join(base, 'ffmpeg', 'ffmpeg.exe')
    if os.path.isfile(ffmpeg) and not os.environ.get('BINGPOPO_FFMPEG'):
        os.environ['BINGPOPO_FFMPEG'] = ffmpeg
    from bingpopo_gui.app import main as gui_main
    gui_main()
    return 0


if __name__ == '__main__':
    sys.exit(main())
