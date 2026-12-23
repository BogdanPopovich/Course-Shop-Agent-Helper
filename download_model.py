"""Download the pinned, public GGUF weights. No account or API key required."""


import argparse
import hashlib
import zipfile
from pathlib import Path
from urllib.request import urlopen

MODEL = Path(__file__).resolve().parent / ".runtime" / "qwen2.5-1.5b-instruct-q4_k_m.gguf"
REVISION = "91cad51170dc346986eccefdc2dd33a9da36ead9"
URL = f"https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/{REVISION}/{MODEL.name}"
SHA256 = "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"

BUILD = "b13581"
BINARIES = {
    "cpu": "9760b160c061e02bb024f2d64de00a08dd5cd449654b4a831f13d350be3703a4",
    "vulkan": "da43d4ff72e94c50e95e4f3289d83373345602b4fa243a5792e20483c4ce5109",
}


def verify(path, checksum=SHA256):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest() == checksum


def fetch(url, path, checksum):
    path.parent.mkdir(exist_ok=True)
    if not path.exists() or not verify(path, checksum):
        tmp = path.with_suffix(".part")
        with urlopen(url, timeout=120) as src, tmp.open("wb") as dest:
            while chunk := src.read(4 * 1024**2):
                dest.write(chunk)
                if dest.tell() % (64 * 1024**2) == 0:
                    print(dest.tell() // 1024**2, "MiB", flush=True)
        if not verify(tmp, checksum):
            raise SystemExit("Неверная контрольная сумма. Повторите загрузку.")
        tmp.replace(path)
    print("SHA-256 OK", path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--windows", choices=BINARIES, help="Движок для Windows x64")
    args = parser.parse_args()
    if args.windows:
        name = f"llama-{BUILD}-bin-win-{args.windows}-x64.zip"
        link = f"https://github.com/ggml-org/llama.cpp/releases/download/{BUILD}/{name}"
        archive = MODEL.parent / name
        fetch(link, archive, BINARIES[args.windows])
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(MODEL.parent / args.windows)
    fetch(URL, MODEL, SHA256)
