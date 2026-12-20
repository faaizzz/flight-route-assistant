# OpenFlights data (committed, byte-exact)

| | |
|---|---|
| Files | `airports.dat`, `airlines.dat`, `routes.dat` (plus `COMMIT` and `SHA256SUMS`) |
| Source | https://github.com/jpatokal/openflights/tree/2e38b7b630b1ad1341e36357ede6eb8b8247d544/data |
| Raw URLs | `https://raw.githubusercontent.com/jpatokal/openflights/2e38b7b630b1ad1341e36357ede6eb8b8247d544/data/{airports,airlines,routes}.dat` |
| Pinned commit | `2e38b7b630b1ad1341e36357ede6eb8b8247d544` |
| Snapshot | routes: about **June 2014** (OpenFlights stopped updating them); airports: about **2017** |
| Project page | https://openflights.org/data.php |
| Size | about 3.9 MB |

## Licence

This database is **Contains information from OpenFlights.org**, made available under the
[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/) (the
individual contents under the
[Database Contents License](https://opendatacommons.org/licenses/dbcl/1-0/)).

The ODbL applies to **this data directory only**. It stays under the ODbL (attribution and
share-alike if you redistribute or adapt the database) while the code of this repository is MIT
licensed. The files are kept exactly as published, and the route-mcp Docker image carries this
README with them.

## Integrity

The files must stay byte-exact: `routes.dat` uses CRLF line endings, so `.gitattributes` marks
`data/openflights/*.dat` as `-text` and git never rewrites them. Verify after a clone:

```bash
python scripts/fetch_data.py            # checks the committed files against SHA256SUMS (any OS)
# or, on Linux/macOS:  cd data/openflights && shasum -a 256 -c SHA256SUMS
python scripts/fetch_data.py --remote   # downloads the pinned commit and compares it to SHA256SUMS
```
