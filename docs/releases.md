# Vydávání

Změny se nejprve ověří v CI a na testovací instalaci. Repozitář obsahuje dva Dockerfile, HA variantu API (target `home-assistant`) a samostatnou HA integraci.

1. Ověřte aktuálnost licence MIT a podmínek jednotlivých zdrojů v `docs/data-sources.md`.
2. Sjednoťte verzi v `pyproject.toml`, `web/package.json`, `web/package-lock.json`, manifestu integrace, API a Compose konfiguracích. Nastavení aplikace upravujte ve společné šabloně `home-assistant/gtfs_hub/manifest.json`; distribuované `config.json` neměňte ručně, aktualizuje je workflow až po publikování obrazů. Obnovte `uv.lock` a export `requirements.txt`, pokud se změnily závislosti.
3. Spusťte testy, build webu, hassfest a všechny tři Docker obrazy včetně HA varianty na ARM64 a AMD64. Ověřte první import, proxy webu a persistentní data po restartu.
4. Nahrajte odpovídající tag `vX.Y.Z` pouze pro schválené vydání.
5. Workflow sestaví obrazy `ghcr.io/coolajz/gtfs-hub-api:X.Y.Z`, `ghcr.io/coolajz/gtfs-hub-web:X.Y.Z` a `ghcr.io/coolajz/gtfs-hub-ha:X.Y.Z` pro AMD64 a ARM64 a vytvoří **draft** GitHub releasu se třemi Compose konfiguracemi, příkladem prostředí, licencí, uvedením zdrojů dat a ZIPem integrace.
6. Při prvním publikování ověřte veřejnou viditelnost všech tří GHCR balíčků; veřejný repozitář nezaručuje veřejný balíček. Otestujte stažení bez přihlášení, doplňte poznámky a teprve potom zveřejněte release.

Již vydané tagy nepřepisujte. Při aktualizaci v Portaineru změňte tag obrazu na vybrané vydání, stáhněte nový obraz a znovu nasaďte Stack. Zachovejte stejný svazek s daty. Zachovejte soubor `instance-id` i databáze jízdních řádů. Obsahují historii stálých klíčů, kterou nové stažení nedokáže obnovit. Viz [aktualizace na 0.4.0](deployment.md#aktualizace-na-040).

Tag spouští také znovu všechny kontroly z CI. Pro každý nový release ověřte jejich konkrétní běh; úspěch starší verze nezaručuje funkčnost aktuálního vydání.

## Vydání aplikace HA

Aplikace používá předem sestavený obraz, který Supervisor stáhne z registru podle verze v instalačním manifestu. Při vydání sjednoťte zdrojové verze na nové nepoužité číslo a aktualizujte changelog aplikace. Distribuovaný manifest odkazuje na poslední sestavenou verzi. Vydávací workflow jej aktualizuje po publikování obrazů a přípravě příloh releasu.

## Pracovní a distribuční větev

Vývoj provádějte ve větvi `develop` a nastavte její upstream na `origin/develop`. Codex pak běžně commituje a pushuje tuto pracovní větev. Větev `main` slouží pro distribuci: workflow do ní po úspěšném sestavení přenese zdroje a aktualizuje manifesty HA. Do `main` neprovádějte běžné vývojové commity. Zdrojové definice workflow se používají přímo z `develop`; automatika je do `main` nekopíruje. Pokud je potřeba sladit definice workflow i ve výchozí větvi GitHubu, proveďte to jednorázovým běžným pushem po kontrole změny.

HACS a obchod aplikací Home Assistantu čtou nabídku z výchozí větve repozitáře.

Vydání připravujte a tagujte nad otestovaným commitem pracovní větve. Již existující tagy a vzdálené commity nepřepisujte.

## Kanály aplikace HA

Workflow **Kontroly** po úspěšném pushi do pracovní větve `develop` publikuje také HA obraz s jedinečnou verzí `<verze-projektu>-dev<pořadové-číslo>`. Čítač je `číslo běhu × 1000 + pokus`, takže jej knihovna verzí Home Assistantu správně řadí i při opakovaném spuštění (pokus 1–999). Nadále zachovává aliasy `dev` a `dev-<SHA>` pro Docker instalace. HA varianta Dev odkazuje na konkrétní sestavení, aby Supervisor mohl nabídnout aktualizaci.

Teprve po úspěšném dokončení všech vývojových obrazů zavolá workflow publikování nabídky Dev. Workflow **Vydání** aktualizuje stabilní nabídku po dokončení obrazů i příloh releasu. Společný workflow `ha-channel.yaml` přenese úspěšně otestované zdroje z `develop` do distribuční větve `main`, vygeneruje manifesty ze společné šablony a zapíše je účtem `github-actions[bot]`. Používá `GITHUB_TOKEN` s oprávněním `contents: write`; nepotřebuje další tajný token. Pravidla větve musí tento zápis dovolovat. Pokud zápis selže, nabídka zůstane na předchozím sestavení a workflow hlásí chybu.

Automatické commity obsahují `[skip ci]` a použitý `GITHUB_TOKEN` při pushi sám nespouští další workflow, takže nevzniká nekonečné sestavování. Automatika nezapisuje do pracovní větve `develop`, takže nevyžaduje stahování svých commitů před dalším vývojovým pushem. GitHub, HACS i stávající HA repozitář nadále používají `main`.

Před vydáním ověřte čistou instalaci i přímý přechod z 0.2.0 a 0.3.0. Databáze se převádí ze schématu 3 na 4 před dalším stažením. Zkontrolujte zachování stálého klíče po restartu, obě verze jízdního řádu kolem půlnoci a identitu původních entit při automatickém převodu i novém výběru. Automatický přechod ze staré integrace s jiným názvem není podporován. Cache schématu 2 z dosavadního Dev sestavení server znovu stáhne a atomicky nahradí běžným importem GTFS. Do dokončení importu vracejí datové endpointy 503. Identita zdroje a statistiky se zachovají. Při chybě importu původní soubor zůstane uložený a server import zopakuje. Starší interní a neznámé formáty server ohlásí při startu bez úprav souboru.

Opožděné publikování stabilní verze zachová zdroje novějšího úspěšně publikovaného Dev sestavení ve větvi `main`.

Starý vývojový běh nesmí aktualizovat nabídku, pokud `develop` již obsahuje novější změny zdrojů. Opakovaný starší release ani starší dev sestavení nesmí nabídku vrátit zpět. Souběžné zápisy kanálů jsou serializované; při závodu s jiným pushem se zápis zkusí znovu bez force push.

Soubory `home-assistant/gtfs_hub/config.json` a `home-assistant/gtfs_hub_dev/config.json` jsou distribuční výstupy, nikoli zdrojové nastavení. Dev manifest, překlad a changelog se vytvoří až po prvním úspěšném sestavení. Testy a CI používají zdrojovou šablonu `manifest.json`, takže mohou ověřit budoucí nastavení před jeho nabídnutím uživatelům. Obě varianty používají stejný runtime bez dalších balíčků; odlišují se manifestem a verzí obrazu.

Před označením aplikace jako stabilní ověřte instalaci z tohoto repozitáře v HA OS, připojení integrace přes interní hostname z protokolu, změnu voleb, restart, aktualizaci a zálohu/obnovu. Na RPi změřte špičkovou RAM a místo při importu. CI testuje kontejner na obou architekturách, nikoli celý Supervisor.

Lokální sestavení HA obrazu z kořene repozitáře:

```sh
docker build --target home-assistant --build-arg BUILD_VERSION=dev -t gtfs-hub-ha:test .
```

Spouštěcí skript připraví vlastní podadresář `/data/parser`, načte `/data/options.json` a před spuštěním API přejde na UID/GID 10001. Nepřidávejte web ani nástroje pro sestavení do výsledného HA obrazu.


Nastavení zdrojů používá předpony `IDSJMK_` a `BRATISLAVA_`, v aplikaci HA `idsjmk_` a `bratislava_`. Před aktualizací původního Dev sestavení upravte `.env` nebo volby aplikace podle aktuálního příkladu. Konverze interních voleb se neprovádí. Pro vydání workflow nastaví `IMAGE_TAG` v exportovaném `env.example` na vydávanou verzi; pracovní `.env.example` používá `dev`.
