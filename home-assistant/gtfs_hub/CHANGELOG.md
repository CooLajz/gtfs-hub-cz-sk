# 0.4.0

- Přibyly plánované odjezdy MHD Prešov z dat Dopravného podniku mesta Prešov. Zdroj povolíte v konfiguraci aplikace. Konkrétní stanoviště vyberete přímo ve výsledcích vyhledávání.
- Parser uchová i dosavadní jízdní řád, pokud nový začne platit později. Odjezdy včetně nočních spojů vybírá podle provozního dne.
- Zastávky a stanoviště mají stálé klíče. Při každém importu parser kontroluje změny, uchovává historii ID a zpřístupňuje přehled změn v API a ve webových statistikách.
- Před aktualizací zálohujte celý datový svazek. Databáze verzí 0.2.0 a 0.3.0 se převedou při prvním spuštění. Pokud již máte jen nový jízdní řád, můžete před převodem dodat starší export stejného zdroje jako `stop-history.zip`.
- Aktualizujte také integraci. Jednoznačné tabule převede automaticky. Při sporné změně můžete vybrat zastávku přímo na stávající tabuli a zachovat své entity a automatizace.

# 0.3.0

- Přibyly plánované odjezdy tramvají a autobusů MHD Olomouc z dat Dopravního podniku města Olomouce. Zdroj povolíte v konfiguraci aplikace.
- Vyhledávání v Bratislavě a Olomouci seskupuje stanoviště téže zastávky. V detailu můžete vybrat konkrétní stanoviště a odjezdová karta zobrazuje dostupný popisek stanoviště.
- U karet Home Assistantu můžete zvolit češtinu nebo angličtinu pro každou kartu zvlášť. Integrace a aplikace mají aktualizované ikony a loga.

# 0.2.0

- Po obnovení zálohy v Home Assistant OS aplikace obnoví oprávnění databází obou zdrojů.

- Každý zdroj má vlastní zapnutí a interval obnovy. Realtime volby mají předponu IDS JMK.
- Web a integrace nabízejí zapnuté oblasti podle API, včetně provozu pouze s Bratislavou.

- GTFS Hub CZ/SK přidává plánované odjezdy MHD Bratislava a výběr oblasti v integraci a na webu.
- API používá cesty `/api/v1/sources/{source_id}/…` pro všechny oblasti.
- Aplikace, integrace a karty používají nové identifikátory. Přidejte je v Home Assistantu pod novým názvem.
