"""Curated lookup data for place resolution: aliases, country aliases, airport notes."""

# Keys are normalised. A str value is a city name as spelled in the data; a tuple is a set of IATA
# codes (metro areas). Applied BEFORE the city lookup, because the data uses English exonyms,
# a few odd spellings, and false friends (its "Roma" is in Australia).
ALIASES: dict[str, str | tuple[str, ...]] = {
    # native names -> the data's English spelling
    "munchen": "munich", "muenchen": "munich", "lisboa": "lisbon", "koln": "cologne",
    "koeln": "cologne", "wien": "vienna", "praha": "prague", "kobenhavn": "copenhagen",
    "warszawa": "warsaw", "geneve": "geneva", "genf": "geneva", "moskva": "moscow",
    "athina": "athens", "bucuresti": "bucharest", "beograd": "belgrade", "bruxelles": "brussels",
    "brussel": "brussels", "firenze": "florence", "napoli": "naples", "torino": "turin",
    "venezia": "venice", "genova": "genoa", "tokio": "tokyo",
    "sankt petersburg": "saint petersburg",
    "berne": "bern", "ciudad de mexico": "mexico city", "new delhi": "delhi", "dehli": "delhi",
    # the data's own odd spellings
    "dusseldorf": "duesseldorf", "nurnberg": "nuernberg", "nuremberg": "nuernberg",
    "goteborg": "gothenborg", "gothenburg": "gothenborg", "seville": "sevilla",
    "hanover": "hannover", "frankfurt am main": "frankfurt",
    # false friends: the data's "Roma" is a small airport in Australia
    "roma": "rome",
    # renamed cities
    "kyiv": "kiev", "bombay": "mumbai", "peking": "beijing", "calcutta": "kolkata",
    "madras": "chennai", "rangoon": "yangon", "saigon": "ho chi minh city", "rio": "rio de janeiro",
    # metro areas (a city name that hides several airports, or airports filed under other names)
    "milan": ("LIN", "MXP"), "milano": ("LIN", "MXP"),
    "nyc": ("JFK", "LGA", "EWR"), "new york": ("JFK", "LGA", "EWR"),
    "new york city": ("JFK", "LGA", "EWR"), "newark": ("EWR",),
    "la": ("LAX",), "sf": ("SFO", "OAK", "SJC"), "san francisco bay area": ("SFO", "OAK", "SJC"),
    "dc": ("IAD", "DCA", "BWI"), "washington dc": ("IAD", "DCA", "BWI"),
    "tokyo": ("NRT", "HND"), "osaka": ("KIX", "ITM"),
}  # fmt: skip

COUNTRY_ALIASES: dict[str, str] = {
    "usa": "united states", "us": "united states", "u s a": "united states",
    "united states of america": "united states", "america": "united states",
    "uk": "united kingdom", "great britain": "united kingdom", "britain": "united kingdom",
    "england": "united kingdom", "holland": "netherlands", "the netherlands": "netherlands",
    "czechia": "czech republic", "turkiye": "turkey", "myanmar": "burma",
    "russian federation": "russia", "uae": "united arab emirates",
    "republic of korea": "south korea", "korea": "south korea",
}  # fmt: skip

# Known staleness of single airports, shown next to results (the data predates these changes).
AIRPORT_NOTES: dict[str, str] = {
    "SXF": "Closed in 2020 (replaced by BER, which is not in this dataset).",
    "TXL": "Closed in 2020 (replaced by BER, which is not in this dataset).",
    "ISL": "Istanbul Atatürk (IATA now ISL in the airport table, 'IST' in the 2014 routes).",
}
