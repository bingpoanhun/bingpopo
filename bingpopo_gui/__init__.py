# -*- coding: utf-8 -*-
"""冰魄魄方舟（Bingpopo Ark / bingpopo-gui）：PySide6 + qfluentwidgets 桌面端。

与 ``bingpopo`` 命令行共用同一个仓库与数据约定：

* 追更归档的账本 / 配置 / 下载目录走 ``bingpopo`` 的数据目录，CLI 与 GUI 互通；
* GUI 自身的设置 / 任务队列 / 封面缓存放在 ``%LOCALAPPDATA%\\bingpopo-gui``。

可选依赖见 ``pyproject.toml`` 的 ``[gui]`` extra。
"""

__version__ = "1.5.0"
