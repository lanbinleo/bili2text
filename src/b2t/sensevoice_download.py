"""Download the four files needed by the quantized SenseVoice ONNX runtime."""

from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from tqdm import tqdm

from b2t.transcribers.sensevoice_local import SENSEVOICE_TOKENIZER, _validate_model_dir

MODEL_ID = "iic/SenseVoiceSmall-onnx"
# This snapshot includes the SentencePiece model alongside the ONNX weights.
_REVISION = "6f1df9091c8cde300fdf69fbdcf6a9969416755c"
_FILES = {
    "config.yaml": (1_855, "f71e239ba36705564b5bf2d2ffd07eece07b8e3f2bbf6d2c99d8df856339ac19"),
    "am.mvn": (11_203, "29b3c740a2c0cfc6b308126d31d7f265fa2be74f3bb095cd2f143ea970896ae5"),
    SENSEVOICE_TOKENIZER: (377_341, "aa87f86064c3730d799ddf7af3c04659151102cba548bce325cf06ba4da4e6a8"),
    "model_quant.onnx": (241_216_270, "21dc965f689a78d1604717bf561e40d5a236087c85a95584567835750549e822"),
}


def managed_model_dir(workspace: Path) -> Path:
    return workspace.resolve() / "models" / "sensevoice" / _REVISION[:8]


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def download_sensevoice(workspace: Path) -> Path:
    """Reuse verified files on retry. Only publish a file after checking it."""
    directory = managed_model_dir(workspace)
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as staging:
        for name, (size, expected) in _FILES.items():
            target = directory / name
            if target.is_file() and _digest(target) == expected:
                continue
            url = f"https://www.modelscope.cn/models/{MODEL_ID}/resolve/{_REVISION}/{name}"
            partial = Path(staging) / name
            digest = hashlib.sha256()
            with tqdm(desc=name, total=size, unit="B", unit_scale=True) as bar:
                with urlopen(url, timeout=60) as response, partial.open("wb") as out:
                    for block in iter(lambda: response.read(1024 * 1024), b""):
                        if out.tell() + len(block) > size:
                            raise OSError(f"Unexpected file size for {name}")
                        out.write(block)
                        digest.update(block)
                        bar.update(len(block))
            if digest.hexdigest() != expected:
                raise OSError(f"SHA-256 mismatch for {name}")
            partial.replace(target)

    _validate_model_dir(directory)
    return directory
