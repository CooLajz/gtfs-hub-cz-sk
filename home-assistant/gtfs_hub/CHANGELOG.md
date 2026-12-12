# 0.2.0

- Po obnovení zálohy v Home Assistant OS aplikace obnoví oprávnění databází obou zdrojů.

- Každý zdroj má vlastní zapnutí a interval obnovy. Realtime volby mají předponu IDS JMK.
- Web a integrace nabízejí zapnuté oblasti podle API, včetně provozu pouze s Bratislavou.

- GTFS Hub CZ/SK přidává plánované odjezdy MHD Bratislava a výběr oblasti v integraci a na webu.
- API používá cesty `/api/v1/sources/{source_id}/…` pro všechny oblasti.
- Aplikace, integrace a karty používají nové identifikátory. Přidejte je v Home Assistantu pod novým názvem.
