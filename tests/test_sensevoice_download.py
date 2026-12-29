from __future__ import annotations

import hashlib
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from b2t import bootstrap, sensevoice_download as download
from b2t.user_config import AppConfig


@pytest.fixture
def requests(monkeypatch):
    # Keep real filenames and validation, replace only the network and digests.
    digests = {
        name: (len(name), hashlib.sha256(name.encode()).hexdigest())
        for name in download._FILES
    }
    monkeypatch.setattr(download, "_FILES", digests)
    calls = []

    def open_model(url, *, timeout):
        assert url.startswith(f"https://www.modelscope.cn/models/{download.MODEL_ID}/")
        name = url.rsplit("/", 1)[1]
        calls.append(name)
        return BytesIO(name.encode())

    monkeypatch.setattr(download, "urlopen", open_model)
    return calls


def answers(monkeypatch, *values):
    replies = iter(values)
    for method in ("text", "select", "confirm"):
        monkeypatch.setattr(
            bootstrap.inquirer, method, lambda **kw: SimpleNamespace(execute=lambda: next(replies))
        )


@pytest.mark.parametrize("model", ["", download.MODEL_ID])
def test_bootstrap_downloads_once_and_repairs_one_file(tmp_path, monkeypatch, requests, model):
    config = AppConfig()
    answers(monkeypatch, model, "yue", False)
    bootstrap._configure_sensevoice(config, "zh-CN", tmp_path)

    directory = Path(config.sensevoice.model_dir)
    assert directory == download.managed_model_dir(tmp_path)
    assert config.sensevoice.language == "yue"
    assert not config.sensevoice.use_itn
    assert set(requests) == {"model_quant.onnx", "am.mvn", "config.yaml", download.SENSEVOICE_TOKENIZER}

    requests.clear()
    assert download.download_sensevoice(tmp_path) == directory
    assert not requests
    (directory / download.SENSEVOICE_TOKENIZER).write_bytes(b"damaged")
    download.download_sensevoice(tmp_path)
    assert requests == [download.SENSEVOICE_TOKENIZER]


def test_manual_directory_stays_offline(tmp_path, monkeypatch, requests):
    config = AppConfig()
    local = str(tmp_path / "existing model")
    answers(monkeypatch, local, "auto", True)
    bootstrap._configure_sensevoice(config, "en-US", tmp_path)
    assert config.sensevoice.model_dir == local
    assert not requests
    assert not list(tmp_path.iterdir())


def test_bad_download_is_not_published(tmp_path, monkeypatch, requests):
    directory = download.download_sensevoice(tmp_path)
    weights = directory / "model_quant.onnx"
    weights.unlink()
    broken = BytesIO(b"truncated")
    monkeypatch.setattr(download, "urlopen", lambda *a, **kw: broken)
    with pytest.raises(OSError, match="SHA-256"):
        download.download_sensevoice(tmp_path)
    assert not weights.exists()
    assert {p.name for p in directory.iterdir()} == set(download._FILES) - {weights.name}


def test_interrupted_download_can_retry(tmp_path, monkeypatch, requests):
    original = download.urlopen

    def interrupted(*args, **kwargs):
        monkeypatch.setattr(download, "urlopen", original)
        raise IncompleteRead(b"partial")

    monkeypatch.setattr(download, "urlopen", interrupted)
    config = AppConfig()
    answers(monkeypatch, "", "", "zh", True)
    bootstrap._configure_sensevoice(config, "en-US", tmp_path)
    assert Path(config.sensevoice.model_dir) == download.managed_model_dir(tmp_path)
    assert len(requests) == 4


def test_failure_can_switch_to_local_directory(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        raise TimeoutError("offline")

    monkeypatch.setattr(download, "urlopen", offline)
    config = AppConfig()
    answers(monkeypatch, "", "my-model", "auto", False)
    bootstrap._configure_sensevoice(config, "zh-CN", tmp_path)
    assert config.sensevoice.model_dir == "my-model"
    assert not any(download.managed_model_dir(tmp_path).iterdir())
