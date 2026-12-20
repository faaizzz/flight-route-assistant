"""Verify or refresh the committed OpenFlights data (data/openflights). Stdlib only, any OS.

  python scripts/fetch_data.py            check the committed files against SHA256SUMS
  python scripts/fetch_data.py --remote   download the pinned commit and compare with SHA256SUMS
  python scripts/fetch_data.py --remote --write
                                          also overwrite data/openflights and update SHA256SUMS
                                          (only after deliberately changing PINNED_COMMIT)

The app and the tests read the committed files; this script is never needed to run them.
OpenFlights data: Open Database License (ODbL) 1.0, see data/openflights/README.md.
"""

from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

PINNED_COMMIT = "2e38b7b630b1ad1341e36357ede6eb8b8247d544"
FILES = ("airports.dat", "airlines.dat", "routes.dat")
URL = "https://raw.githubusercontent.com/jpatokal/openflights/{commit}/data/{name}"
DATA = Path(__file__).resolve().parents[1] / "data" / "openflights"


def read_sums() -> dict[str, str]:
    lines = (DATA / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    return {parts[1]: parts[0] for parts in (ln.split() for ln in lines if ln.strip())}


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def main(argv: list[str]) -> int:
    remote, write = "--remote" in argv, "--write" in argv
    sums = read_sums()
    bad, fetched = 0, {}
    for name in FILES:
        if remote:
            url = URL.format(commit=PINNED_COMMIT, name=name)
            with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310
                body = resp.read()
            fetched[name] = body
        else:
            body = (DATA / name).read_bytes()
        ok = sha(body) == sums.get(name)
        bad += not ok
        print(f"{name}: {len(body)} bytes, {'sha256 OK' if ok else 'sha256 MISMATCH'}")
    if write and remote:
        for name, body in fetched.items():
            (DATA / name).write_bytes(body)
        sums_text = "".join(f"{sha(b)}  {n}\n" for n, b in fetched.items())
        (DATA / "SHA256SUMS").write_text(sums_text, encoding="utf-8", newline="\n")
        (DATA / "COMMIT").write_text(PINNED_COMMIT + "\n", encoding="utf-8", newline="\n")
        print("data/openflights updated")
        return 0
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
