from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass
class State:
    uidvalidity: int | None = None
    last_uid: int = 0

    @classmethod
    def load(cls, path: Path) -> State:
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, ValueError):
            log.warning("State file '%s' is corrupted — reinitializing.", path)
            return cls()
        return cls(
            uidvalidity=data.get("uidvalidity"),
            last_uid=data.get("last_uid", 0),
        )

    def save(self, path: Path) -> None:
        data = json.dumps(
            {"uidvalidity": self.uidvalidity, "last_uid": self.last_uid},
            indent=2,
        )
        tmp = path.with_suffix(".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        tmp.replace(path)
