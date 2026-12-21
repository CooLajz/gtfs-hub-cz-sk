# Zdroje a licence dopravních dat

GTFS Hub CZ/SK je nezávislá aplikace pro zpracování jízdních řádů.

## IDS JMK

Poskytovatelem jízdních řádů a realtime dat je **KORDIS JMK, a.s.**

- [Statické GTFS](https://kordis-jmk.cz/gtfs/gtfs.zip)
- [Dynamické GTFS Realtime](https://kordis-jmk.cz/gtfs/gtfsReal.dat)
- [Oficiální podmínky](https://www.idsjmk.cz/a/kontakty.html), sekce „Otevřená data (GTFS)“
- [Licence CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

Ověřeno 11. 10. 2026: přímo nad odkazy na oba zdroje poskytovatel uvádí „Data lze použít v souladu s licencí CC BY40.“ Tato konkrétní informace o GTFS má přednost před obecným licenčním textem v patičce webu poskytovatele.

Parser stahuje původní zdroje přímo z KORDIS, nikoli týdenní kopii z portálu Brna. Stažená data nejsou součástí zdrojového repozitáře, Docker obrazů ani instalačních archivů. Každá instance získá při spuštění statické GTFS a následně je aktualizuje. Realtime se stahuje pouze při zapnutí pomocí `IDSJMK_REALTIME_ENABLED=true`; výchozí je vypnutý.

## Uvedení zdroje ve vlastních aplikacích

Pro odjezdové tabule, Živý obraz, Home Assistant nebo jiného klienta použijte například:

> Data: KORDIS JMK, CC BY 4.0. Zpracování: GTFS Hub CZ/SK. Odhady odjezdů jsou vypočtené z dostupných dat.

Uveďte odkazy na poskytovatele, licenci a [projekt](https://github.com/CooLajz/gtfs-hub-cz-sk) na vhodném místě rozhraní nebo v informacích o zdrojích. Zachovejte rozlišení mezi jízdním řádem, přímou předpovědí a vlastním odhadem (`source`). Zpracovaná odpověď JSON a vlastní odhad nejsou nezměněným původním GTFS feedem.

Licence MIT v kořeni projektu platí pro vlastní kód a dokumentaci, nikoli pro data poskytovatele. Mapový podklad podléhá samostatným [podmínkám OpenStreetMap](https://www.openstreetmap.org/copyright) a [provozu dlaždic](https://operations.osmfoundation.org/policies/tiles/). Web zobrazuje mapovou atribuci přímo v mapě.

## Bratislava (MHD)

- [GTFS ZIP](https://www.arcgis.com/sharing/rest/content/items/aba12fd2cbac4843bc7406151bc66106/data)
- [Katalog města](https://data.bratislava.sk/datasets/aba12fd2cbac4843bc7406151bc66106/about) a [metadata licence](https://www.arcgis.com/sharing/rest/content/items/aba12fd2cbac4843bc7406151bc66106/info/metadata/metadata.xml?format=default&output=html)

> Data: Dopravný podnik Bratislava, a. s., CC BY 4.0. Zpracování: GTFS Hub CZ/SK.

Zdroj `bratislava` poskytuje plánované odjezdy tramvají, trolejbusů a autobusů MHD v pásmu `Europe/Bratislava`. Zahrnuje nástupiště tak, jak je poskytuje GTFS. Regionální autobusy a železniční doprava mají samostatné zdroje.

## Olomouc (MHD)

- [Jízdní řády GTFS na webu DPMO](https://www.dpmo.cz/informace-pro-cestujici/jizdni-rady/jizdni-rady-gtfs/)
- [Oficiální GTFS ZIP](https://www.dpmo.cz/doc/dpmo-olomouc-cz.zip)
- [Podmínky DPMO pro využití jízdních řádů (PDF)](https://www.dpmo.cz/doc/dpmo-podminky-vyuzivani-dat-jizdnich-radu.pdf)

Pilotní zdroj `olomouc` poskytuje plánované odjezdy tramvají a autobusů DPMO v pásmu `Europe/Prague`. Ve vlastních aplikacích označte tabuli jako **Plánované odjezdy** a uveďte poskytovatele.

> Zdroj dopravních dat: Dopravní podnik města Olomouce, a.s. – www.dpmo.cz

Podmínky DPMO umožňují zpracování a zobrazování jízdních řádů i v komerčních službách. Každá instance parseru stahuje GTFS přímo od DPMO, ve výchozím nastavení jednou za 24 hodin po zapnutí zdroje. Původní ZIP je mimo distribuci GTFS Hubu.

Souřadnice zastávek odpovídají údajům ve zdrojovém GTFS. Při výběru zastávky u Horky ověřte název, stanoviště a směr odjezdu.

## Prešov (MHD)

- [Katalog města Prešov](https://www.arcgis.com/home/item.html?id=f1033ca6c2f4461d9aba285e1c7cb079)
- [Oficiální GTFS ZIP](https://www.arcgis.com/sharing/rest/content/items/f1033ca6c2f4461d9aba285e1c7cb079/data)
- [Licence CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

> Data: Dopravný podnik mesta Prešov, akciová spoločnosť (DPMP), CC BY 4.0. Zpracování: GTFS Hub CZ/SK.

Zdroj `presov` je ve výchozím nastavení vypnutý. Po zapnutí poskytuje plánované odjezdy v pásmu `Europe/Bratislava`. Parser stahuje oficiální ZIP z katalogu města Prešov a ve výchozím nastavení kontroluje aktualizaci jednou za 24 hodin.

V exportu jsou stanoviště samostatně. Pole `parent_station` a `stop_code` jsou prázdná, označení stanoviště poskytuje `platform_code`. Ve výsledcích vyhledávání vyberte například **Železničná stanica · 2**. Každé stanoviště má vlastní stálý klíč `stop_key`.
