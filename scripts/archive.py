from __future__ import annotations

import argparse
from hashlib import sha1
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
import time
from urllib.request import urlopen


FMA_URL = "https://os.unil.cloud.switch.ch/fma/fma_metadata.zip"
FMA_SHA1 = "f0df49ffe5f2a6008d7dc83c6915b31835dfe733"
DEFAULT_ARCHIVE = Path(".local/fma_metadata.zip")
BLOCK_SIZE = 1024 * 1024


def verify_archive(path: Path) -> str:
    digest = sha1()
    with path.open("rb") as stream:
        while chunk := stream.read(BLOCK_SIZE):
            digest.update(chunk)
    checksum = digest.hexdigest()
    if checksum != FMA_SHA1:
        raise ValueError(f"{path} does not match the publisher's SHA-1 ({FMA_SHA1}).")
    return checksum


def fetch_archive(path: Path = DEFAULT_ARCHIVE) -> Path:
    if path.is_file():
        verify_archive(path)
        return path

    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, 4):
        try:
            with NamedTemporaryFile(dir=path.parent, suffix=".download", delete=False) as stream:
                temporary = Path(stream.name)
                checksum = sha1()
                try:
                    print(f"Downloading the FMA metadata archive (attempt {attempt}/3)", flush=True)
                    with urlopen(FMA_URL, timeout=45) as response:
                        while chunk := response.read(BLOCK_SIZE):
                            checksum.update(chunk)
                            stream.write(chunk)
                    if checksum.hexdigest() != FMA_SHA1:
                        raise ValueError("Downloaded archive did not match the publisher's SHA-1.")
                    stream.close()
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
            return path
        except (OSError, HTTPException, ValueError):
            if attempt == 3:
                raise
            time.sleep(attempt)
    raise RuntimeError("Unreachable download state")


def main() -> None:
    parser = argparse.ArgumentParser(description="Download the verified FMA metadata archive.")
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    args = parser.parse_args()
    try:
        print(fetch_archive(args.archive))
    except (OSError, HTTPException, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
