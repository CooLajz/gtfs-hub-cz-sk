# Pro vývojáře

[← Rozcestník](../README.md) · [API](api.md) · [Provoz serveru](deployment.md)

## Obsah

- [Architektura a tok dat](#architektura-a-tok-dat)
- [Místní spuštění pro vývoj](#místní-spuštění-pro-vývoj)
- [Orientace v repozitáři](#orientace-v-repozitáři)
- [První klient API](#první-klient-api)
- [Ověření](#ověření)
- [Úpravy dokumentace a obrázků](#úpravy-dokumentace-a-obrázků)

## Architektura a tok dat

```mermaid
flowchart LR
  K["KORDIS JMK: GTFS a volitelný realtime"] --> A["Parser / API"]
  A --> D[("SQLite a persistentní data")]
  A --> W["Volitelný web"]
  A --> H["Integrace Home Assistant"]
  A --> C["Vlastní klient / displej"]
  H --> S["Senzory odjezdů a statistik"]
  S --> B["Karty odjezdů a upozornění"]
  H --> M["Mapová karta přes HA WebSocket"]
```

Parser stahuje společná zdrojová data a API z nich obsluhuje všechny klienty. Web ani HA znovu neimportují GTFS. Odjezdová a upozorňovací karta čtou atributy senzorů; mapa žádá přes HA WebSocket o filtrované polohy a zastávky, nevytváří entity pro jednotlivá vozidla. Mapový podklad se načítá z OpenStreetMap v prohlížeči.

API funguje samostatně. Jeden datový svazek patří jedné instanci API s jedním procesem Uvicornu. Nový GTFS se importuje odděleně a teprve po úspěchu nahradí původní databázi. Časy, kalendář provozních dnů a čerstvost realtime mají význam pro správnost klienta: [podrobnosti API](api.md).

## Identita zastávek při importu

Každý zdroj má vlastní SQLite databázi. Tabulka `stop_keys` spojuje místní GTFS ID se stálým klíčem. `stop_imports` eviduje revize a součty, `stop_changes` uchovává pouze vznik a změny vazeb. Historie se přenáší z posledního přijatého importu. Jako základ porovnání slouží jízdní řád pro první provozní den nového exportu. Před publikováním parser sestaví jízdní řád, vazby i historii v jednom souboru. Při čtení zůstává otevřena konzistentní sada databází pro celý dotaz.

Nejdříve se porovnávají stanoviště se shodným ID. Při změně ID může pomoci jednoznačný kód stanoviště u téže identifikované skupiny. Musí souhlasit druh místa a vyplněné kódy. Přesun nad 150 m nebo nad 35 m při změně názvu shodu vyloučí. Samotná poloha ani název k přiřazení nestačí.

U skupin parser vyhodnotí všechny vazby rozpoznaných stanovišť v obou směrech. Při změně ID potřebuje jedinou navazující skupinu s nadpoloviční většinou členů na obou stranách. Sloučení a rozdělení přeruší automatické přiřazení skupiny. Jednoznačná stanoviště si přitom ponechají své klíče. Pravidla nepoužívají číselné části ID KORDIS. Seskupování podle `stop_code` se řídí definicí konkrétního zdroje.

Změna konfigurace tabule v HA nikdy neodvozuje nové ID zařízení ze zvolené zastávky. Ověření duplicity porovnává výběr zastávky, linku a směr ve stejném připojení. Při automatické migraci se aktualizuje jen klíč podřízené konfigurace.

## Větve Gitu

Pro vývoj používejte `develop` s upstreamem `origin/develop`. Automatika publikuje otestované zdroje a manifesty aplikací do `main`; do pracovní větve nezapisuje. Push z Codexu proto není blokovaný následným automatickým commitem. HA a HACS nadále používají stejný repozitář a `main`. Podrobnosti uvádí [postup vydávání](releases.md#pracovní-a-distribuční-větev).

## Místní spuštění pro vývoj

Požadavky: Python 3.13, [uv](https://docs.astral.sh/uv/) a Node.js 22.12+.

```sh
uv sync --frozen
uv run uvicorn api.main:app --host 127.0.0.1 --port 8000
```

V druhém terminálu:

```sh
cd web
npm ci
npm run dev
```

Web: [http://127.0.0.1:5173](http://127.0.0.1:5173). API dokumentace: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

První start automaticky stáhne jízdní řády a vytvoří databázi v `data/`. Během importu API vrací stav 503 s vysvětlením; web počká a připojí se automaticky.

## Orientace v repozitáři

| Umístění | Odpovědnost |
| --- | --- |
| `api/main.py`, `api/models.py` | HTTP endpointy a datové modely |
| `api/gtfs.py`, `api/realtime.py`, `api/vehicle_map.py` | Jízdní řády, odhady a polohy |
| `api/stop_identity.py` | Párování zastávek, historie, převod starých ID a diagnostika |
| `api/downloads.py`, `api/statistics.py` | Obnova zdrojů a statistiky |
| `web/` | Samostatný web, Vite a nginx proxy |
| `custom_components/gtfs_hub/` | HA konfigurace, klient, senzory a WebSocket |
| `custom_components/gtfs_hub/www/` | Tři vlastní dashboardové karty a Leaflet |
| `home-assistant/gtfs_hub/` | Společná šablona, spouštění a vydaná aplikace HA OS |
| `home-assistant/gtfs_hub_dev/` | Samostatná vývojová varianta v obchodě HA |
| `scripts/ha_channels.py` | Publikování nabídky verzí po dokončení sestavení |
| `tests/` | Python testy a JavaScript testy karet |
| `docs/preview/`, `docs/screenshots/` | Ukázková data, náhled a obrázky dokumentace |

## První klient API

1. Ověřte `GET /health/ready`; 503 během prvního importu znamená přípravu dat.
2. Vyhledejte zastávku a z odpovědi převezměte `stop_key`. Uložte i oblast a `instance_id` serveru.
3. Načtěte detail zastávky pro stanoviště, linky a směry.
4. Vyžádejte odjezdy. `departure_time` již obsahuje dostupný odhad; zpoždění k němu znovu nepřičítejte.

```sh
curl --fail 'http://127.0.0.1:8000/api/v1/sources/idsjmk/stops?query=nadrazi&limit=5'
# STOP_KEY nahraďte hodnotou stop_key z odpovědi.
curl --fail 'http://127.0.0.1:8000/api/v1/sources/idsjmk/stops/STOP_KEY/departures?limit=6'
```

Ve webu lze stejnou URL sestavit tlačítkem **API URL / JSON** podle aktuálních filtrů. Pro interaktivní zkoušení slouží `/docs`, pro generování klienta `/openapi.json`. [Reference API](api.md) popisuje také vypnutý realtime, upozornění, mapové endpointy a statistiky. Syntetické příklady v dokumentaci nejsou živý jízdní řád.

## Ověření

Regresní testy změn jízdních řádů a identit jsou v `tests/test_stop_identities.py`. Testy registrů, migrace a ručního výběru v `tests/test_ha_config_flow.py` spusťte také v prostředí s Home Assistantem podle CI. Testy `tests/web_stops.test.mjs` ověřují staré odkazy a zachování filtrů.

```sh
uv run pytest -q
uv run ruff check api custom_components tests
node --test tests/*.test.mjs
cd web
npm ci
npm run build
```

Testy používají malé syntetické GTFS archivy, nikoli síťové služby. Pokrývají import, zachování staré databáze, kalendáře a výjimky, časy po půlnoci, změny času, odhady a stáří realtime i odpovědi API.

GitHub Actions ověřují Python testy, web, hassfest, oba Docker obrazy, první import, webovou proxy a zachování identity po restartu. Publikování obrazů je podmíněné úspěchem těchto kontrol. Samostatná testovací instalace byla ověřena za HTTPS reverse proxy; konfigurace a senzor integrace byly ověřeny v izolovaném Home Assistantu 2025.12.5. Vlastní karta byla ověřena i v dashboardu tohoto HA, v grafickém editoru a ve světlém i tmavém motivu na mobilní šířce. Konkrétní prostředí a fyzický displej si ověřte ve své instalaci.

Piktogramy dopravy a vybavení pocházejí z [Material Design Icons od Pictogrammers](https://pictogrammers.com/library/mdi/). Web obsahuje původní SVG cesty z balíčku `@mdi/js` 7.4.47, HA využívá vestavěnou sadu MDI. Licenční oznámení webu je přiloženo v `web/public/THIRD-PARTY-NOTICES.txt`.

## Úpravy dokumentace a obrázků

### Překlady dashboardových karet

Sdílený modul `custom_components/gtfs_hub/www/localize.js` obsahuje slovníky
zpráv a metadata jazyků v `LANGUAGES`. Pro další jazyk přidejte jeho kód,
nativní název, locale pro `Intl` a slovník se stejnými klíči. Zprávy jsou celé
věty s pojmenovanými parametry; množná čísla používají kategorie
`Intl.PluralRules` (`one`, `few`, `other` podle jazyka). Chybějící překlad klíče
použije českou zprávu. Hodnoty ze zdrojů dat do slovníků nepatří a před vložením
do HTML se nadále escapují.

Pouze `getStubConfig` nových karet přidává `language: auto`. Výchozí hodnoty,
`setConfig` a editory nesmějí změnit existující konfiguraci bez tohoto klíče.
Při změně jazyka HA se režim `auto` překreslí bez dalšího datového požadavku.
Testy pokrývají také explicitní jazyk opačný k HA, zachování českých textů
poskytovatele a ukládání nesouvisejících voleb bez migrace jazyka.

Uživatelské postupy patří do [návodu HA](home-assistant.md), provozní nastavení do [provozního návodu](deployment.md) a datové kontrakty do [reference API](api.md). Ve veřejných českých textech používejte vykání.

Obrázky vykreslují skutečné zdrojové soubory karet s umělými daty. [Původ a obnova screenshotů](screenshots/README.md) uvádí postup, omezení a ověření. Při změně karet aktualizujte také jejich obrázky. Postup vydávání a CI je popsán v [releases.md](releases.md).


## Přidání dalšího zdroje

Definice zdrojů jsou v `api/config.py` v `SOURCE_DEFINITIONS`. Záznam obsahuje název, časové pásmo, adresy dat a atribuci. API z něj vytvoří samostatný jízdní řád, downloader a cesty `/api/v1/sources/{source_id}/…`. Proměnné prostředí používají identifikátor zdroje velkými písmeny jako předponu. Realtime volby se načítají pouze u zdrojů s definovaným realtime feedem.

Přidejte odpovídající volby do všech Compose variant, `.env.example`, šablony aplikace HA, spouštěče a překladu voleb. Web a integrační průvodce HA si nabídku zapnutých oblastí načítají z `/api/v1/sources`.
