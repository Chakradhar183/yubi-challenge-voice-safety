"""Private storage for uploaded recordings.

Files are stored under AUDIO_STORAGE_DIR named by the SHA-256 of their content
(``<hash>.<ext>``):
- the original filename (which may contain a customer's name) is never used
  as a path, so it can't be used for path traversal and isn't exposed;
- uploading the same recording twice stores it once;
- the directory is not served statically; recordings are only returned by the
  API for a conversation that references them.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

_REF = re.compile(r"^[0-9a-f]{64}\.[a-z0-9]{2,5}$")


class AudioStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def save(self, data: bytes, fmt: str) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        ref = f"{hashlib.sha256(data).hexdigest()}.{fmt}"
        path = self.root / ref
        if not path.exists():
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)  # atomic: readers never see a half-written file
        return ref

    def path_for(self, ref: str) -> Path:
        if not _REF.match(ref or ""):
            raise ValueError("invalid audio reference")
        return self.root / ref

    def exists(self, ref: str) -> bool:
        try:
            return self.path_for(ref).is_file()
        except ValueError:
            return False

    def read(self, ref: str) -> bytes:
        return self.path_for(ref).read_bytes()
