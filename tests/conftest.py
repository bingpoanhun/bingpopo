import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from biliwatch import config as config_mod  # noqa: E402
from biliwatch.store import Store  # noqa: E402


@pytest.fixture
def cfg():
    c = copy.deepcopy(config_mod.DEFAULT_CONFIG)
    c["poll"]["page_delay_s"] = 0
    return c


@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    return d


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "state.db")
    yield s
    s.close()
