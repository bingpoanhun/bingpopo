"""配置与数据目录。

数据目录默认为系统用户数据目录下的 ``bingpopo``：

* Windows: ``%LOCALAPPDATA%\\bingpopo``
* macOS:   ``~/Library/Application Support/bingpopo``
* 其它:    ``$XDG_DATA_HOME/bingpopo`` 或 ``~/.local/share/bingpopo``

可用 ``--data-dir`` 或环境变量 ``BINGPOPO_DATA_DIR`` 覆盖。
目录内包含 ``config.json``、``cookies.json``、``state.db``、``downloads/``、``logs/``。
"""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

APP_DIRNAME = "bingpopo"

DEFAULT_CONFIG = {
    "download": {
        # 下载根目录；留空表示 <data-dir>/downloads
        "dir": "",
        # 同时下载的条目数（每个条目内部分P串行）
        "concurrency": 2,
        # 单个文件的分块下载线程数
        "threads": 8,
        # 画质 qn：0 = 最高可用；80=1080P，64=720P，32=480P …
        "quality": 0,
        # 编码偏好：auto（优先 HEVC）/ avc / hevc / av1
        "codec": "auto",
        # 音质 id：0 = 最高码率（30280=192K，30232=132K，30216=64K）
        "audio_quality": 0,
        # 封装容器：mp4 / mkv
        "container": "mp4",
        # 音频模式默认值：true = add 未指定时新建追更项默认只下音频（.m4a）+ 封面；
        # add --audio-only / mode 命令按追更项覆盖
        "audio_only": False,
        # 音频模式输出格式：m4a（默认，原流直接落盘不重编码）/ mp3（ffmpeg libmp3lame 320k）/
        # flac（ffmpeg flac 无损编码）。原流本身是 FLAC（Hi-Res 无损）时 m4a / flac 都直接落 .flac。
        # 扩展名按音轨 codecs 定：AAC → .m4a，FLAC → .flac，杜比 ec-3 → .m4a
        "audio_format": "m4a",
        # 相对 <下载根>/<watch 名>/ 的目录模板（可含 / 分一级或多级目录），默认归档布局：
        #   <YYYY-MM>/<YYYY-MM-DD> <标题> [<bvid>]/
        # 可用变量：{title} {part} {p} {bvid} {up} {watch} {date} {year} {month} {day} {cid}
        "template": "{year}-{month}/{year}-{month}-{day} {title} [{bvid}]",
        # 每期文件夹里的文件名模板；留空 = 自动：单P用 {title}，多P用 "P{p:02d} {part}"
        "filename": "",
        # 是否保存弹幕 XML / 字幕 SRT / 封面原图（与视频同目录同名）
        "danmaku": True,
        "subtitle": True,
        "cover": True,
        # 下载失败（含需要登录、风控）的最大尝试次数
        "max_retries": 3,
    },
    "poll": {
        # `run` 的默认轮询间隔（秒）
        "interval": 1200,
        # UP 主投稿列表每页条数与单轮最多翻页数（用于补漏，遇已知即停）
        "space_page_size": 30,
        "max_space_pages": 3,
        # 收藏夹每页条数与单轮最多翻页数（超出会视为“未拉全”，不做 deleted 判定）
        "fav_page_size": 20,
        "max_fav_pages": 100,
        # 展开分P / 翻页之间的礼貌延时（秒）
        "page_delay_s": 0.2,
    },
    "notify": {
        # 通用 webhook：每轮有新完成 / 新 deleted 时 POST JSON；留空不发
        "webhook_url": "",
    },
}


class ConfigError(Exception):
    """config.json 无法解析或取值非法。"""


class Paths:
    """数据目录内的固定路径。"""

    def __init__(self, data_dir):
        self.root = Path(data_dir)
        self.config = self.root / "config.json"
        self.cookies = self.root / "cookies.json"
        self.db = self.root / "state.db"
        self.downloads = self.root / "downloads"
        self.logs = self.root / "logs"

    def ensure(self):
        """创建数据目录骨架（幂等）。"""
        for d in (self.root, self.downloads, self.logs):
            d.mkdir(parents=True, exist_ok=True)


def default_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_DIRNAME


def resolve_data_dir(cli_value=None) -> Path:
    """定位数据目录：--data-dir > BINGPOPO_DATA_DIR > 系统默认。"""
    if cli_value:
        return Path(os.path.abspath(os.path.expanduser(cli_value)))
    env = os.environ.get("BINGPOPO_DATA_DIR")
    if env:
        return Path(os.path.abspath(os.path.expanduser(env)))
    return default_data_dir()


def deep_merge(base: dict, override: dict) -> dict:
    """递归合并用户配置到默认配置上（override 优先，未知键原样保留）。"""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def validate_config(cfg: dict) -> dict:
    """对关键数值做基本校验，返回原对象；非法时抛 ConfigError。"""
    dl = cfg.get("download") or {}
    pl = cfg.get("poll") or {}
    nt = cfg.get("notify") or {}

    def _int(section, key, minimum, name):
        val = section.get(key)
        if isinstance(val, bool) or not isinstance(val, int) or val < minimum:
            raise ConfigError("%s 需为 >=%d 的整数，当前为 %r" % (name, minimum, val))
        return val

    _int(dl, "concurrency", 1, "download.concurrency")
    _int(dl, "threads", 1, "download.threads")
    _int(dl, "quality", 0, "download.quality")
    _int(dl, "audio_quality", 0, "download.audio_quality")
    _int(dl, "max_retries", 1, "download.max_retries")
    _int(pl, "interval", 1, "poll.interval")
    _int(pl, "space_page_size", 1, "poll.space_page_size")
    _int(pl, "max_space_pages", 1, "poll.max_space_pages")
    _int(pl, "fav_page_size", 1, "poll.fav_page_size")
    _int(pl, "max_fav_pages", 1, "poll.max_fav_pages")
    if not isinstance(pl.get("page_delay_s", 0), (int, float)) or pl.get("page_delay_s", 0) < 0:
        raise ConfigError("poll.page_delay_s 需为 >=0 的数字")
    if dl.get("codec") not in ("auto", "avc", "hevc", "av1"):
        raise ConfigError("download.codec 只能是 auto / avc / hevc / av1")
    if dl.get("container") not in ("mp4", "mkv"):
        raise ConfigError("download.container 只能是 mp4 / mkv")
    if not isinstance(dl.get("audio_only", False), bool):
        raise ConfigError("download.audio_only 需为 true / false")
    if dl.get("audio_format") not in ("m4a", "mp3", "flac"):
        raise ConfigError("download.audio_format 只能是 m4a / mp3 / flac")
    if not isinstance(dl.get("template"), str):
        raise ConfigError("download.template 需为字符串（可为空串表示直接放 watch 根目录）")
    if not isinstance(dl.get("filename", ""), str):
        raise ConfigError("download.filename 需为字符串（留空表示按单P/多P自动命名）")
    url = nt.get("webhook_url", "")
    if url is not None and not isinstance(url, str):
        raise ConfigError("notify.webhook_url 需为字符串")
    if url and not (url.startswith("http://") or url.startswith("https://")):
        raise ConfigError("notify.webhook_url 需以 http:// 或 https:// 开头")
    return cfg


def load_config(paths: Paths) -> dict:
    """读取 config.json 并与默认配置合并；文件不存在时写出一份默认配置。

    旧版 config.json 缺的新键（如 download.audio_format）由 deep_merge 自动补默认值。
    """
    paths.ensure()
    if paths.config.is_file():
        try:
            with open(paths.config, "r", encoding="utf-8") as f:
                user = json.load(f)
        except (OSError, ValueError) as e:
            raise ConfigError("config.json 解析失败：%s" % e)
        if not isinstance(user, dict):
            raise ConfigError("config.json 顶层需为 JSON 对象")
        cfg = deep_merge(DEFAULT_CONFIG, user)
    else:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        save_config(paths, cfg)
    return validate_config(cfg)


def save_config(paths: Paths, cfg: dict) -> None:
    paths.ensure()
    tmp = paths.config.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, paths.config)
