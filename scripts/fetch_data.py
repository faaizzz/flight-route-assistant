"""Download the OpenFlights data files at a pinned commit and verify their sha256.

Usage: python scripts/fetch_data.py [target_dir]     (default: data/raw)
Stdlib only, so it runs the same in Docker and on any host OS.
OpenFlights data is licensed under the Open Database License (ODbL): https://openflights.org/data.php
"""

from __future__ import annotations

import hashlib
import os
import sys
import urllib.request
from pathlib import Path

DEFAULT_COMMIT = "2e38b7b630b1ad1341e36357ede6eb8b8247d544"
SHA256 = {  # valid for DEFAULT_COMMIT only
    "airports.dat": "9387cdb38df5bd664da823f8ccb69fdd9b33a1888f5b7cca09c34a3cd9ff59f9",
    "airlines.dat": "39be1a432e8b04ebc12860c29281c974a9cb52169c82b2456a835d66ab1548a1",
    "routes.dat": "bd373706238134f619c624c606dccc74c05c2582a977c489c81de501735f2390",
}
URL = "https://raw.githubusercontent.com/jpatokal/openflights/{commit}/data/{name}"


def fetch(target: Path, commit: str) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name, expected in SHA256.items():
        with urllib.request.urlopen(URL.format(commit=commit, name=name), timeout=60) as resp:  # noqa: S310
            body = resp.read()
        digest = hashlib.sha256(body).hexdigest()
        if digest != expected:
            sys.exit(
                f"{name}: sha256 {digest} does not match the pinned {expected} (commit {commit})"
            )
        (target / name).write_bytes(body)
        print(f"{name}: {len(body)} bytes, sha256 ok")
    (target / "COMMIT").write_text(commit + "\n", encoding="utf-8")


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/raw")
    fetch(out, os.environ.get("OPENFLIGHTS_COMMIT", DEFAULT_COMMIT))
