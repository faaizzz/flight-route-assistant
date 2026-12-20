# OpenFlights data analysis: format, quality, and the RAG question

Data: jpatokal/openflights @ `2e38b7b…` (`airports.dat`, `airlines.dat`, `routes.dat`). All numbers below were measured with `data-analysis-scripts/analyse.py` and `followup.py` (raw output in `result.json` and `followup.json`). Field docs from https://openflights.org/data.php were fetched and read; they match the columns I observed.

## Verdict

- **Structured.** Three headerless, fixed-width-column CSV tables with typed fields and numeric foreign keys (`airport_id`, `airline_id`). There is no free text to retrieve over.
- **RAG: no.** Every expected question is an exact-key lookup, a normalised text match or a small graph traversal. Embeddings add hallucination risk, latency and non-determinism, and give nothing the dict indexes don't.
- **Fuzzy and semantic help is still needed at the edges** (native-language names, "NYC", typos, "near X"). It is solved by normalisation, an alias table, `rapidfuzz` and haversine, and all of these stay deterministic and testable inside the tool.
- **The bigger risk is data quality and age, not retrieval.** The airport table is newer than the route table, so some codes resolve to the wrong airport (IST) and there is no BER. The loader must handle that (section 2, recommendations).

---

## 1. Format

| | airports.dat | airlines.dat | routes.dat |
|---|---|---|---|
| Size | 1,127,225 B | 396,896 B | 2,377,148 B |
| Rows | 7,698 | 6,162 | 67,663 |
| Columns | 14 (every row) | 8 (every row) | 9 (every row) |
| Encoding | UTF-8, no BOM | UTF-8, no BOM | UTF-8, no BOM |
| Line ending | LF | LF | **CRLF** (all 67,663 lines) |
| Header row | none | none | none |
| Delimiter | `,` | `,` | `,` |
| Quoting | text fields `"…"`, numbers bare | same | **none** (no field contains a comma) |
| Null marker | `\N` (unquoted) | `\N`, and also `""` | `""` (empty) for codeshare, 18 empty equipment; `\N` for IDs |

`csv.reader` parses all three with no special options. The only trap is that `\N` is not an empty string. The empty string `""` is a second null form in airlines.dat (4,625 empty IATA codes, 808 empty countries). There are **no integer/float parse failures** (all 7,698 lat/lon pairs are valid).

**airports.dat** (example: `1,"Goroka Airport","Goroka","Papua New Guinea","GKA","AYGA",-6.081689834590001,145.391998291,5282,10,"U","Pacific/Port_Moresby","airport","OurAirports"`)

| # | Column | Type | `\N` count |
|---|---|---|---|
| 0 | airport_id | int, unique (1–14110) | 0 |
| 1 | name | str | 0 |
| 2 | city | str (49 are `""`) | 0 |
| 3 | country | str, English names (237 distinct) | 0 |
| 4 | iata | 3 chars | **1,626** |
| 5 | icao | 4 chars | 1 |
| 6, 7 | lat, lon | float | 0 |
| 8 | altitude (ft) | int | 0 |
| 9 | timezone offset | float | 353 |
| 10 | dst | char (E/A/S/O/Z/N/U) | 353 |
| 11 | tz database name | str | 1,021 |
| 12 | type | always `airport` (7,698) | 0 |
| 13 | source | always `OurAirports` (7,698) | 0 |

**airlines.dat** (example: `2,"135 Airways",\N,"","GNL","GENERAL","United States","N"`). Columns: airline_id (int, unique; includes `-1 "Unknown"`), name, alias (`\N` ×5,478), iata (2 chars; 4,628 null/empty/`-`), icao (3 chars; 275 null/empty/`N/A`), callsign, country, active (`Y` 1,255, `N` 4,906, **`n` ×1**).

**routes.dat** (example: `2B,410,AER,2965,KZN,2990,,0,CR2`). Columns: airline code (2 chars ×67,290, 3 chars ×373 = IATA or ICAO), airline_id (`\N` ×479), source code (always 3 chars), source_id (`\N` ×220), dest code (3 chars), dest_id (`\N` ×221), codeshare (`Y` ×14,597 / empty ×53,066), stops (`0` ×67,652, `1` ×11), equipment (space-separated list, 18 empty).

**Classification: structured (relational, tabular).** Each row has a fixed schema, typed atomic fields, primary keys and foreign keys, and there is no prose. Only two things are free text: airport and city names (short labels). The inconsistencies are normal dirty-structured-data problems (null conventions, stale keys, spelling variants), not unstructured content.

## 2. Data quality that affects the tools

### Airports

| Check | Result |
|---|---|
| Airports without IATA | **1,626 of 7,698 (21%)**. All `type=airport` (military, airfields, heliports). They can still appear in routes by ID (see below). |
| Duplicate IATA / ICAO / airport_id | **0 / 0 / 0**. Unique, so a dict by IATA is safe. |
| IATA not `[A-Z]{3}` | 1 (`DU9`, Dunnville) |
| Airports with an empty city | 49 (39 have IATA, e.g. `DWD` King Salman Abdulaziz). They break "city → airports" grouping unless dropped. |
| City names with whitespace oddities | 9 cities, 3 names (e.g. `"Phoenix "`) |
| Case variants of the same city | `BRISTOL`/`Bristol`, `DALLAS`/`Dallas`, `MONTGOMERY`/`Montgomery`, `Las vegas`, `Rio De Janeiro`/`Rio de Janeiro`: 11 collisions after normalising. A case-sensitive dict would split them. |
| Cities with IATA airports | 5,602 distinct city strings |
| **Cities with more than one IATA airport** | **305** (250 when keyed by city+country). Counting only airports that appear in routes: **104**. |

**City → airports** (IATA airports only):

| City | Airports |
|---|---|
| Berlin | SXF, THF, TXL (no BER) |
| London | LHR, LGW, LCY, STN, LTN, **plus YXU London Ontario, LOZ London KY** (7) |
| Paris | CDG, ORY, LBG, **plus PRX Paris TX** |
| New York | JFK, LGA, JRB, JRA (two are heliports). **EWR is filed under city "Newark"**, so "New York" misses Newark. |
| Tokyo | NRT, HND |
| Chicago | ORD, MDW, UGN, CGX |
| Moscow | SVO, DME, VKO, BKA, OSF |
| Istanbul | ISL (Atatürk), SAW, IST (new) |
| Milan | only LIN. MXP is filed under city **"Milano"**. (Milan has no "Milan" entry for Malpensa.) |

**Cities that exist in several countries:** 97 city strings (46 once restricted to airports with routes).

| City | Countries (with routes) |
|---|---|
| Portland | US: PDX (230 routes), PWM (20); Australia: PTJ (1) |
| San Jose | US: SJC (120); Costa Rica: SJO (149), SYQ (2); Philippines: SJI (2) |
| Santiago | Chile, Dominican Republic, Spain (+Panama without routes) |
| London | UK, Canada (+US without routes) |
| Birmingham | UK, US |
| Valencia | Spain, Venezuela |
| Newcastle | Australia, UK (+South Africa without routes) |
| Frankfurt | **Germany only as a city value.** The ambiguity is within Germany: `FRA` (city "Frankfurt", 990 route rows), `HHN` (name "Frankfurt-Hahn", city "Hahn", 94), `QEF` (name "Frankfurt-Egelsbach", city "Egelsbach", 0). A name-substring match finds three airports, a city match one. |

So "Frankfurt" is not ambiguous across countries in this data. "Portland" and "San Jose" are. The rule "if candidates span several countries, ask the user, ranked by route count" resolves them correctly (PDX and SJC would win by traffic).

**Non-ASCII and language of names.** 72 distinct city strings are non-ASCII (e.g. `Győr`, `Östersund`, `Béchar`), and 638 airport names are (e.g. `Berlin-Schönefeld`, `Zürich Airport`, `Sabiha Gökçen`). The data uses **English exonyms** for the major cities and is not transliterated consistently:

| Query | Data has |
|---|---|
| München / Munich | **Munich** only (no `München`) |
| Lisboa / Lisbon | **Lisbon** only. `Lisboa` appears just in `Nova Lisboa Airport` (Huambo, Angola). |
| Köln / Cologne | Cologne only |
| Wien / Vienna | Vienna only |
| Praha / Prague | city **Prague**. `Praha` is a military base (Kbely) with no IATA. |
| Roma / Rome | `Rome` (4 IATA airports in Italy and the US). **`Roma` is Roma Airport in Australia (RMA)**, so "Roma" does not mean Rome here. |
| Milano / Milan | both exist: `Milano` (MXP, Malpensa) and `Milan` (LIN, Linate) |
| Sevilla / Seville | **Sevilla** only. `Seville` does not exist. |
| Hannover / Hanover | **Hannover** (HAJ). `Hanover` is a small Canadian airport without IATA. |
| Kyiv / Kiev | **Kiev** only |
| Mumbai / Bombay | Mumbai only |
| Zürich / Zurich | city `Zurich`, airport name `Zürich Airport` |
| Düsseldorf, Nürnberg/Nuremberg, Göteborg/Gothenburg, København, Warszawa, Genève | `Düsseldorf` → city **`Duesseldorf`** (DUS); `Nuremberg`/`Nürnberg` → city **`Nuernberg`** (NUE, airport name "Nuremberg Airport"); `Gothenburg` → city **`Gothenborg`** (GOT, a misspelling). København, Warszawa, Genève are absent (the data has Copenhagen, Warsaw, Geneva). So a city lookup for Düsseldorf, Nuremberg or Gothenburg fails, and only the airport-name match or an alias finds them. |
| NYC / New York City | none (`New York` only) |

Within the 72 non-ASCII cities only 2 have an ASCII twin (`Macaé`/`Macae`, `San Cristóbal`/`San Cristobal`). Python `NFKD` + drop-combining handles accents but **not** `ß ø æ ł ð ı` (and the typographic `–` and `’`). These need an explicit map. `St.` vs `Saint` vs `St`: 30 / 5 / 5 city spellings.

Raw lookups hit exactly the normalised key for the 72 non-ASCII city strings only if the user types the diacritics. Normalising both sides (casefold + NFKD + strip + map `ß→ss` etc.) makes `zurich`, `Zürich` and `ZURICH` the same key.

### Routes and airlines

| Check | Result |
|---|---|
| Distinct directed airport pairs | 37,595 (36,677 have a reverse; 918 are one-way) |
| Airports touched / airlines | 3,334 airport IDs / 547 airline IDs |
| Airports with IATA but no route | 2,871 |
| **Endpoints with null ID** | source 220, destination 221 |
| **IDs not found in airports.dat** | source 263, destination 267 (112 distinct IDs, range 2611–10119, so they come from the extended file, not the 7,698-row one) |
| Codes not resolvable by IATA or ICAO | source 406, destination 416 (top: `INC` 65 and 66, `NTG`, `MRA`, `MLH`, `FSZ`) |
| Routes with an endpoint unresolvable by ID, then IATA, then ICAO | **571 of 67,663 (0.84%)** |
| Routes dropped if only an IATA index is used | **729**. By ID only: 892. |
| Endpoints where the airport (by ID) has **no IATA** | 354 route rows, 20 airports (e.g. Yinchuan `INC`: ICAO ZLIC, IATA null). |
| **ID and code disagree** (airport found by ID has a different non-null IATA than the code in the route) | **727 endpoint rows**: `IST` → Atatürk `ISL` ×719, `ZCO` → `PZS` ×6, `SIC` → `NOP` ×2 |
| Airline ID null | 479 routes (only a code, e.g. `WT` ×75, `3H` ×64); none of those codes resolve through airlines.dat |
| Airline code vs ID mismatch | 0 (when both are present they agree) |
| Duplicate airline IATA codes | 320 codes are shared by 2+ airlines; 19 are shared by 2+ **active** airlines (e.g. `LH` = Lufthansa and Lufthansa Cargo). Resolve airline by ID, never by code. |
| `stops` | `0` ×67,652; `1` ×11 (so "direct" needs `stops == 0`; the 11 are e.g. AC ABJ→BRU) |
| `codeshare` | `Y` ×14,597 (21.6% of rows); 3,103 of the 37,595 airport pairs are served **only** by codeshare rows (United 1,275 and American 1,089 lead). |
| Self-loop / exact duplicate rows | 1 (`PKN→PKN`, airline IL) / 0 |
| Inactive airlines in routes | 673 route rows by 25 airlines flagged `N` (e.g. Birmingham European 102, Harmony Airways 88). Another 479 rows have unknown airline status. |
| `active` flag reliability | Docs say it is **not reliable** (e.g. Ansett `AN` still `Y`). In this snapshot Air Berlin, Germanwings, Monarch, Thomas Cook, Kingfisher, Virgin America are all `Y`. |

**The IST finding matters most.** Route rows say `IST` and mean Atatürk (airport ID 1701, which airports.dat now lists as IATA `ISL`). `airports.dat` reassigns `IST` to the new Istanbul Airport (ID 13696, LTFM), which has **0 routes**. If the loader joins on IATA code, 719 Istanbul routes attach to the wrong, route-less airport, and "Berlin to Istanbul" looks like it has no flights or gets the wrong airport. **Join on airport ID first and fall back to the code only when the ID is null/missing.**

## 3. Staleness evidence

| Evidence | Finding |
|---|---|
| Route data age | openflights.org: route data "ceased providing updates in June 2014"; "of historical value only". The airport table was updated later (docs say "as of January 2017"; it contains Beijing Daxing `PKX` and Istanbul Airport `IST`/LTFM, which opened after 2014). **The two tables are from different eras.** |
| BER (Berlin Brandenburg) | **absent** from airports.dat; no airport name containing "Brandenburg" except Neubrandenburg |
| TXL | present: 208 routes out, 210 in |
| SXF | present: 83 out, 82 in |
| THF (Tempelhof, closed 2008) | present, **0 routes** |
| TXL's top airlines | Air Berlin 67, Germanwings 27, Lufthansa 17 |
| SXF's top airlines | easyJet 38, Condor 13, Norwegian 9, Ryanair 6 |
| Airlines in data | Air Berlin (`AB`, `Y`) 798 routes (ceased 2017); Germanwings (`4U`, `Y`) 470 (ceased 2020); Eurowings (`EW`) **1** route; Monarch (`ZB`, `Y`) 210 (ceased 2017); Thomas Cook Airlines `Y`; Kingfisher `Y`; Virgin America `VX` 66; Wow Air absent. |
| Other | Kiev, not Kyiv; Crimea's SIP filed under Ukraine with 14 routes; countries still "Burma", "Swaziland"-style names (Burma ×43, Myanmar ×1), "Czech Republic", "Macedonia". |

**Berlin → Lisbon direct:** yes, in this data, from **SXF only** (no TXL, no THF):

| Direction | Airline | Route | Codeshare | Stops | Equipment |
|---|---|---|---|---|---|
| SXF → LIS | TAP Portugal (`TP`) | SXF-LIS | no | 0 | 319 320 |
| SXF → LIS | easyJet (`U2`) | SXF-LIS | no | 0 | 319 |
| LIS → SXF | TAP Portugal, easyJet | LIS-SXF | no | 0 | same |

So a correct answer in 2026 terms ("the airport SXF closed in 2020 and today's flights use BER") is **not derivable from the data**. The assistant must say "in the 2014 snapshot, TAP and easyJet flew SXF–LIS; check current schedules". For comparison, 16 German-airport→LIS airline pairs exist (FRA, MUC, HAM, DUS, CGN, STR, HHN, SXF).

## 4. Query patterns → lookup structure

| Capability | Lookup needed | Structure | Measured |
|---|---|---|---|
| Airport by IATA / ICAO | exact key | `dict[str, Airport]` (6,072 IATA, 7,697 ICAO) | **0.05 µs** |
| Airports by city | normalised exact, then ambiguity handling | `dict[norm(city), list]` (6,945 keys) | 1.2 µs (incl. normalise) |
| Airports by country | exact on normalised name (237 keys); needs alias table for "USA", "UK" | `dict[norm(country), list]` | µs |
| City autocomplete / prefix | prefix | sorted key list + `bisect` | 0.8 µs |
| Airport by name | token or substring | pre-normalised `name + city` strings, linear scan | **0.34 ms** (vs 16 ms un-normalised) |
| Typo tolerance | fuzzy | `rapidfuzz.process.extract` over ~7k keys (not installed here); `difflib` is the stdlib fallback at **5 ms** | |
| Direct routes A→B | exact key | `dict[(src, dst)] → list[Route]` (37,595 keys) | **0.05 µs** |
| Routes from A | exact key | `dict[src] → list` (3,409 keys) | 0.05 µs |
| City → city routes | expand each side, then pair lookups | up to 7 × 7 dict hits | µs |
| Alternatives (1 stop) | graph traversal over adjacency sets | `dict[src] → set[dst]`, intersect | **6 µs** (TXL→LIS, 42 hubs); 12 µs (FRA→SYD, 18 hubs) |
| "Airports near X" | geo radius | haversine scan of ~6k IATA airports | 7.5 ms (TXL: THF 12 km, SXF 26 km, QXH 41 km) |

**Footprint:** parsing routes.dat takes ~42 ms; building all indexes takes ~65 ms; process RSS ~77 MB with the three files in memory (22 MB for the index objects alone). Everything fits in memory with a large margin, so a vector store would only add a dependency.

## 5. RAG decision

**Answer: not needed and not useful for this dataset.** Retrieval over embeddings solves "find relevant passages in a large body of text". Here the "documents" are 7,698 airport rows, and the questions are "does a route from X to Y exist?", which is a key lookup plus a join.

| Criterion | Deterministic tools (+ LLM extracts parameters) | RAG over chunks / embeddings |
|---|---|---|
| **Accuracy / hallucination** | Exact. An answer is a row or "none". The LLM only fills `origin` and `destination`. | Top-k chunks are approximate. "TXL→LIS" can match "TLL→LIS"; absence of a route (a negative) can't be proven by retrieval. The LLM may fill gaps from memory. |
| **Explainability** | Result carries airports, airlines, snapshot date, the matching rule used. Tool output can be shown to the user. | Similarity scores; no way to say why a route was absent. |
| **Cost / latency** | µs lookups, no model call, no index to build or host. | An embedding call per query, a vector store, an index rebuild per data change. 7.7k airports ≈ trivial to embed, but 67k route rows as text chunks is noise. |
| **Freshness** | Reload the files, bump `dataset_version`. | Re-embed and re-index; stale vectors are easy to forget. |
| **Testability** | Pure functions; golden cases such as Berlin→Lisbon = SXF {TP, U2}. Run in CI with no LLM. | Needs recall/precision evals and thresholds; non-deterministic across embedding model versions. |
| **MCP tool boundary** | Typed, bounded inputs and outputs; matches the case study ("simple, typed, independently testable"). | Free-text retrieval hides what the tool does; hard to give a strict schema. |

**Where fuzzy or semantic matching helps, and the minimal non-RAG solution:**

| Need | Example in this data | Minimal solution |
|---|---|---|
| Accents / case / whitespace | `Zürich`, `ZURICH`, `Phoenix ` | `normalise()` = NFKD, drop combining marks, casefold, collapse whitespace, map `ß→ss ø→o æ→ae ł→l ð→d ı→i`, unify `St.`/`Saint` |
| Native-language names | `München`, `Lisboa`, `Köln`, `Wien`, `Praha`, `København` are **absent**; `Düsseldorf`, `Nuremberg`, `Gothenburg` are spelled `Duesseldorf`, `Nuernberg`, `Gothenborg`; `Seville` is absent (`Sevilla`) | Small curated alias table (about 100 rows: native and exonym, mapped to IATA codes or a canonical city) |
| Short aliases | `NYC`, `LA`, `SF`, `DC`, `Frankfurt am Main`, `Bombay`, `Kyiv`, `Peking` | Same alias table. NYC maps to {JFK, LGA, EWR}, which also fixes the Newark gap. |
| Metropolitan areas | Berlin = {SXF, TXL, THF}; Milan = {LIN, MXP}; New York | Alias table or "city group" list; the resolver expands them |
| Typos | `Lisabon` → lisbon, `Fankfurt` → frankfurt (difflib, cutoff 0.8) | `rapidfuzz` fallback, only after exact and alias fail, with a score threshold; below it return candidates, not a guess |
| Ambiguous names | Portland, San Jose, Santiago, London | Return `ambiguous_location` with candidates (country, IATA, route count); let the LLM ask the user |
| "Airports near X" | Berlin: THF, SXF, QXH | Haversine radius over lat/lon; no embeddings |
| False friends | `Roma` → Roma, Australia (RMA) | Alias `roma → Rome` before the exact lookup |
| Semantic questions ("a warm beach city") | Not in the data at all | Out of scope; say so |

**When RAG would become relevant:** if the tool layer gains unstructured sources: airline baggage or travel policies, airport guides and terminal info, visa or transfer FAQs, customer-support articles, or reviews. Those are long-form text where "find the relevant paragraph" is the real problem. Even then, keep it a **separate tool** (`search_knowledge`) with citations behind the same MCP boundary, and keep the route tools deterministic.

---

## Recommendations for the plan

1. **Loader: join on ID first.** Resolve route endpoints by `airport_id`, then by IATA, then ICAO. Do not key routes by IATA string alone (fixes the 719 `IST` rows; keeps 729 routes that an IATA-only index would drop). Count and expose unresolved routes (571, 0.84%) in `get_dataset_info` as `routes_skipped`.
2. **Loader: normalise nulls.** Treat `\N`, `""`, `-` and `N/A` as `None`. Do not use `\N` as a dict key. Handle the CRLF in routes.dat (use `splitlines()` or `newline=''`). Parse with `csv.reader`; no pandas needed.
3. **Loader checks (fail the build or warn):** column counts 14/8/9; airport_id unique; IATA unique; `lat/lon` in range; unresolved route share below a threshold (e.g. 2%). Log the counts above as the dataset fingerprint.
4. **Drop or flag odd records:** empty-city airports (49) from city grouping (keep them findable by IATA and name); the 1 self-loop; `stops != 0` rows excluded from "direct" (11 rows). Treat `active == "n"` as `N`.
5. **Resolver rules (`resolve_place`):** (a) 3-letter token matching an IATA → airport; (b) 4-letter ICAO; (c) normalised city exact (grouped by city, not by airport); (d) alias table (native names, NYC, metro groups); (e) normalised airport-name token match; (f) `rapidfuzz` fallback with threshold, returning candidates, never auto-picking. Return `ambiguous_location(candidates)` when several countries match (rank by route count), and accept the optional `country` argument to disambiguate.
6. **City expansion filters:** when a city expands to airports, drop airports with no routes and optionally heliports (`JRB`, `JRA`), so "New York" → JFK, LGA (+ EWR via alias) and "Berlin" → SXF, TXL. Mention that THF has 0 routes.
7. **Alias table (start with ~60–100 entries):** München, Köln, Wien, Lisboa, Praha, Düsseldorf, Nürnberg, København, Warszawa, Genève, Göteborg, Roma→Rome, Seville→Sevilla, Hanover→Hannover, Dusseldorf/Nuremberg/Gothenburg spellings, Kyiv, NYC, LA, SF, DC, Peking, Bombay, Frankfurt am Main, Saint Petersburg; plus country aliases (USA, UK, Holland, Czechia, Türkiye, Myanmar/Burma).
8. **Stale-data messaging:** put `snapshot: routes ≈ June 2014; airports ≈ 2017` in the envelope and in `get_dataset_info`. Flag in tool output that BER is absent and that TXL and SXF no longer operate (closed 2020), so the assistant can say "this data predates BER". Never phrase Berlin→Lisbon as available today. Add `codeshare` and `airline_active` to each route record, and set a `confidence_note` when all airlines for a pair are inactive or codeshare-only (3,103 pairs are codeshare-only).
9. **Routes output:** group by airport pair and list airlines; keep `codeshare` per airline; resolve airline by ID, and fall back to the code only when the ID is null (479 rows, none of whose codes resolve in airlines.dat, so show the raw code).
10. **No embeddings, no vector store.** Put "why not RAG" into the architecture notes with the table above, and keep a `search_knowledge` placeholder in the "future evolution" slide.

**Test fixtures worth extracting** (small slices of the real files, or a hand-written 30-row fixture):

| Fixture | Why |
|---|---|
| Berlin→Lisbon = SXF→LIS {TP, U2}, no TXL/BER | headline demo and staleness warning |
| `Berlin` → {SXF, THF, TXL}; THF has no routes | city expansion |
| `London` → UK ×5 + Ontario/Kentucky; `Portland`, `San Jose`, `Santiago` | ambiguity across countries |
| `München`, `Lisboa`, `Köln`, `Wien`, `NYC`, `Roma` | alias and normalisation, false friend |
| `Lisabon`, `Fankfurt` | fuzzy fallback |
| `IST` route rows (airport_id → Atatürk `ISL`) | join-by-ID regression test |
| `INC` (Yinchuan, null IATA, 65+66 routes) | airport with null IATA in routes |
| `ZCO`/`PZS` and `SIC`/`NOP` | the other code/ID disagreements |
| 1 row with airline_id `\N` (`WT`) | null airline ID |
| 1 codeshare-only pair; 1 `stops=1` row; the `PKN→PKN` self-loop | "direct" semantics |
| An inactive-airline route (Birmingham European) | warning flag |
| 1 empty-city airport (`DWD`) and a `BRISTOL`/`Bristol` pair | loader edge cases |
| `TXL→LIS` one-stop = 42 hubs (e.g. BCN, ZRH, PRG, MXP) | alternatives ranking |
