from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from patchbot.models import Package
from patchbot.inventory import lockfiles, cyclonedx


def collect(paths: List[str], sbom: Optional[str] = None) -> List[Package]:
    packages: List[Package] = []
    for p in paths:
        if not Path(p).is_dir():
            raise RuntimeError(f"not a directory: {p}")
        packages.extend(lockfiles.collect(Path(p)))
    if sbom:
        packages.extend(cyclonedx.collect(Path(sbom)))
    return list(dict.fromkeys(packages))  # overlapping paths list a file twice
