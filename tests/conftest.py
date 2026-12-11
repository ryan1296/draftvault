import pytest

from draftvault.config import Config
from draftvault.crypto import Codec
from draftvault.store import Vault


class FakeClock:
    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def vault(tmp_path):
    v = Vault(tmp_path / "vault", Codec(b"k" * 32))
    yield v
    v.close()


@pytest.fixture
def cfg(tmp_path):
    watch = tmp_path / "Desktop"
    watch.mkdir()
    return Config(watch_dirs=[str(watch)], vault_dir=str(tmp_path / "vault"), settle_seconds=0,
                  autorecover_enabled=False, com_snapshot_enabled=False)
