# GTFS Hub CZ/SK

<img src="custom_components/gtfs_hub/brand/logo.png" alt="GTFS Hub CZ/SK API server" width="120" height="120">

**Jízdní řády a odjezdy veřejné dopravy z Česka a Slovenska.** API server zpracovává IDS JMK a plánované odjezdy MHD v Bratislavě, Olomouci a Prešově. U IDS JMK lze zapnout zpoždění, polohy vozidel a upozornění. Stejná data můžete zobrazit i ve webovém prohlížeči nebo použít ve vlastním displeji či aplikaci.

## Obsah

- [Pro uživatele Home Assistantu](#pro-uživatele-home-assistantu)
- [Pro vývojáře](#pro-vývojáře)
- [Jak spolu součásti fungují](#jak-spolu-součásti-fungují)
- [Zdroje a podmínky dat](#zdroje-a-podmínky-dat)

## Pro uživatele Home Assistantu

Pro běžné použití nepotřebujete programovat ani psát YAML. Nastavíte zdroj dat, vyberete zastávku a přidáte kartu přes vizuální editor dashboardu.

![Moderní a kompaktní odjezdy, upozornění a mapa ve skutečných kartách projektu s ukázkovými daty](docs/screenshots/ha-dashboard.png)

*Skutečný kód HA karet v samostatném náhledu, nikoli snímek celé instalace Home Assistantu. Časy, spoje, polohy a omezení jsou ilustrační. [Původ obrázků](docs/screenshots/README.md).*

| Chcete… | Pokračujte zde |
| --- | --- |
| Začít od nuly | [Průvodce instalací pro uživatele](docs/home-assistant.md#než-začnete) |
| Zobrazit odjezdy své zastávky | [Přidání integrace a tabule](docs/home-assistant.md#přidání-serveru-a-první-tabule) |
| Zachovat tabuli po změně zastávky | [Převod a nový výběr bez smazání tabule](docs/home-assistant.md#aktualizace-tabulí-na-040) |
| Vybrat vzhled a pochopit údaje | [Odjezdová karta](docs/home-assistant.md#vlastní-odjezdová-karta) |
| Vidět výluky a omezení | [Karta upozornění](docs/home-assistant.md#karta-upozornění-z-více-tabulí) |
| Sledovat vozidla na mapě | [Mapová karta](docs/home-assistant.md#mapa-vozidel) |
| Vyřešit prázdnou kartu nebo chybu | [Časté potíže](docs/home-assistant.md#časté-potíže) |

**[Otevřít celý návod pro Home Assistant →](docs/home-assistant.md)**

Parser můžete provozovat jako aplikaci přímo v **HA OS** nebo na vlastním Docker serveru. Varianta **GTFS Hub CZ/SK (Dev)** se v obchodě objeví po úspěšném vývojovém sestavení. Stabilní aplikace se objeví po prvním vydání pod novým názvem. Integraci a karty přidáte samostatně přes vlastní repozitář HACS nebo ručně. Podrobně Vás provede uživatelský návod.

## Pro vývojáře

API vrací JSON pro odjezdové tabule, polohy, upozornění a statistiky. Web i integrace HA používají stejné API. Web je volitelný a má samostatný Docker obraz.

| Téma | Dokumentace |
| --- | --- |
| Architektura, lokální spuštění a testy | [Vývojářský průvodce](docs/development.md) |
| Uložit zastávku do displeje nebo aplikace | [Stálé klíče, stará ID a diagnostika](docs/api.md#stálé-klíče-zastávek-a-stanovišť) |
| Endpointy, časy, odhady a datové kontrakty | [Reference API](docs/api.md) |
| Docker, Portainer, reverse proxy a proměnné | [Instalace a provoz serveru](docs/deployment.md) |
| Vydávání a distribuční balíčky | [Vydávání verzí](docs/releases.md) |
| Ukázková data a obnova screenshotů | [Obrázky dokumentace](docs/screenshots/README.md) |

![Webová odjezdová tabule s filtry a přístupem k API](docs/screenshots/web-departures.png)

*Skutečný web s ukázkovými odpověďmi API. Filtry určují odjezdy; tlačítko **API URL / JSON** vytvoří adresu pro vlastní aplikaci. Web není nutný pro provoz HA karet.*

**[Otevřít vývojářský průvodce →](docs/development.md)**

Instalační soubory najdete ve [vydáních projektu](https://github.com/CooLajz/gtfs-hub-cz-sk/releases). Pro ověření změn použijte vývojovou variantu nebo [lokální sestavení](docs/deployment.md#docker-a-portainer). Obrazy API, webu a parseru pro HA se sestavují pro Linux AMD64 a ARM64.

## Jak spolu součásti fungují

| Součást | Co dělá | Kdy ji potřebujete |
| --- | --- | --- |
| Parser / API server | Stahuje a zpracovává GTFS jednotlivých oblastí, poskytuje odjezdy a další údaje | Vždy; stačí jeden společný zdroj pro více klientů |
| Integrace Home Assistantu | Propojuje HA s API, vytváří tabule a diagnostické senzory | Pro použití vlastních HA karet |
| Dashboardové karty | Zobrazují odjezdy, upozornění a mapu vybraných linek | Přidejte si požadované karty do dashboardu |
| Web | Vyhledává zastávky, zobrazuje tabuli a detail spoje, sestavuje API URL | Volitelně, i bez Home Assistantu |

**Realtime je ve výchozím nastavení vypnutý.** Plánované odjezdy fungují i bez něj. Pro zpoždění, vozidla a upozornění zapněte realtime v parseru. Chybějící odhad neznamená nulové zpoždění; mapa zobrazuje jen dostupné čerstvé polohy. [Jak číst údaje](docs/home-assistant.md#jak-číst-odjezdy).

## Zdroje a podmínky dat

Pro **IDS JMK** aplikace stahuje přímo z KORDIS JMK:

- [GTFS jízdní řády](https://kordis-jmk.cz/gtfs/gtfs.zip)
- [GTFS Realtime](https://kordis-jmk.cz/gtfs/gtfsReal.dat)

KORDIS na [oficiální stránce otevřených dat](https://www.idsjmk.cz/a/kontakty.html) uvádí pro statické GTFS i dynamické GTFS Realtime licenci **[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)** (ověřeno 11. 10. 2026). Při dalším použití uveďte původ dat a licenci a rozlišujte vlastní úpravy či odhady. Podrobnosti a doporučené uvedení zdroje jsou v [docs/data-sources.md](docs/data-sources.md).

Týdenní obnova zmíněná na [portálu Brna](https://data.brno.cz/datasets/379d2e9a7907460c8ca7fda1f3e84328/about) se týká jeho kopie ke stažení; není intervalem aktualizace přímých zdrojů KORDIS používaných aplikací.

Pro **MHD Bratislava** zapněte volbu **MHD Bratislava** v aplikaci HA nebo nastavte `BRATISLAVA_ENABLED=true` v Dockeru. Zdroj publikuje Dopravný podnik Bratislava pod licencí CC BY 4.0. Podrobnosti najdete v [přehledu zdrojů](docs/data-sources.md).

Pro pilotní zdroj **Olomouc (MHD)** zapněte **MHD Olomouc — zapnout zdroj** v aplikaci HA nebo nastavte `OLOMOUC_ENABLED=true` v Dockeru. Plánované odjezdy tramvají a autobusů poskytuje DPMO podle vlastních [podmínek pro jízdní řády](docs/data-sources.md#olomouc-mhd).

Pro **Prešov (MHD)** zapněte **MHD Prešov — zapnout zdroj** v aplikaci HA nebo nastavte `PRESOV_ENABLED=true` v Dockeru. Plánované odjezdy poskytuje Dopravný podnik mesta Prešov pod licencí CC BY 4.0. Podrobnosti najdete v [přehledu zdrojů](docs/data-sources.md#prešov-mhd).

Mapový podklad používá OpenStreetMap a načítá se při zobrazení mapy v prohlížeči. Pro větší veřejné instalace zvolte vlastní vhodný mapový server v souladu s [podmínkami OSM dlaždic](https://operations.osmfoundation.org/policies/tiles/).

Projekt je nezávislý a není oficiální aplikací KORDIS JMK. Vlastní kód je dostupný pod [licencí MIT](LICENSE). Licence kódu nemění licenci dopravních dat ani knihoven třetích stran.
