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
            tmp.replace(path)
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
