"""Offline estimates for visible text. Only explicit setup may download dependencies."""

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

VERSION = "0.14.0"
ROOT = Path.home() / ".local" / "share" / "session-inspector" / ("tiktoken-" + VERSION)
LIB = ROOT / sys.implementation.cache_tag
CACHE = ROOT / "cache"
# Cache key and SHA-256 of the o200k_base vocabulary used by the pinned release.
VOCAB = CACHE / "fb374d419588a4632f3f557e76b4b70aebbca790"
SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"


def load_encoding():
    try:
        if not LIB.is_dir() or hashlib.sha256(VOCAB.read_bytes()).hexdigest() != SHA256:
            return None
        sys.path.insert(0, str(LIB))
        previous = os.environ.get("TIKTOKEN_CACHE_DIR")
        try:
            os.environ["TIKTOKEN_CACHE_DIR"] = str(CACHE)
            import tiktoken
            if tiktoken.__version__ == VERSION:
                return tiktoken.get_encoding("o200k_base")
        finally:
            sys.path.pop(0)
            if previous is None:
                os.environ.pop("TIKTOKEN_CACHE_DIR", None)
            else:
                os.environ["TIKTOKEN_CACHE_DIR"] = previous
    except (ImportError, OSError, ValueError, AttributeError):
        return None


if __name__ == "__main__":
    if sys.argv[1:] != ["--install"]:
        sys.exit("Usage: python3 -B local_tokens.py --install")
    subprocess.run([sys.executable, "-m", "pip", "install", "--only-binary=:all:", "--target", str(LIB),
                    "--upgrade", "tiktoken==" + VERSION], check=True)
    subprocess.run([sys.executable, "-B", "-c", "import tiktoken; tiktoken.get_encoding('o200k_base')"],
                   env={**os.environ, "PYTHONPATH": str(LIB), "TIKTOKEN_CACHE_DIR": str(CACHE)}, check=True)
    if load_encoding() is None:
        sys.exit("Could not verify the local tokenizer.")
    print("Ready: o200k_base in", ROOT)
else:
    ENCODING = load_encoding()
    TOKENIZER = ENCODING.name if ENCODING else "utf8-fallback"


def count_tokens(text):
    if ENCODING is None:
        return (len(text.encode("utf-8", errors="replace")) + 3) // 4
    # Treat literal special-token strings as ordinary user text. Bound work on long
    # runs of a single character, which can be very expensive for BPE to merge.
    if len(text) <= 8192 or not re.search(r"\S{8192}|\s{8192}", text):
        return len(ENCODING.encode_ordinary(text))
    return sum(len(ENCODING.encode_ordinary(text[i:i + 8192])) for i in range(0, len(text), 8192))
