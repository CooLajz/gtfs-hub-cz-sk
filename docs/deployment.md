# Instalace a provoz serveru

[← Rozcestník](../README.md) · [Uživatelský návod HA](home-assistant.md) · [Vývoj](development.md)

Tato část je určena správcům Dockeru a samostatného serveru. Pro Home Assistant OS použijte také [návod aplikace GTFS Hub CZ/SK](../home-assistant/gtfs_hub/DOCS.md).

## Obsah

- [Docker a Portainer](#docker-a-portainer)
- [Reverse proxy](#použití-interní-sítě-reverse-proxy)
- [Vývojové obrazy](#vývojové-verze-z-hlavní-větve)
- [Nastavení API](#nastavení-api)

## Docker a Portainer

Projekt lze sestavit ze zdrojů lokálně:

```sh
docker compose -f compose.web.yaml -f compose.build.yaml up -d --build
```

Pro instalaci vydané verze použijte v Portaineru **Stacks → Add stack → Web editor**:

- [compose.yaml](../compose.yaml) pro samotné API;
- [compose.web.yaml](../compose.web.yaml) pro API a web;
- [compose.proxy.yaml](../compose.proxy.yaml) pro API a web pouze za existující Docker reverse proxy, bez publikovaných portů.

V prostředí Stacku nastavte `BIND_IP` na konkrétní interní IP Docker serveru, dále `API_PORT` a případně `WEB_PORT`. Výchozí vazba `127.0.0.1` zpřístupní porty jen na samotném serveru. Pro přístup z LAN je nutné `BIND_IP` změnit. Na webovém portu je dostupné také API přes proxy, takže ho může použít i Home Assistant.

Příklad proměnných je v [.env.example](../.env.example). Datový svazek `gtfs-hub-data` uchovává jízdní řády a identitu serveru. Nemažte jej při aktualizaci. Nasazujte pouze jednu instanci API nad jedním svazkem a jeden proces Uvicornu; plánovač i realtime snapshot žijí v této instanci.

Služba v této verzi nemá vlastní přihlášení. Pro provoz mimo důvěryhodnou síť ji umístěte za odpovídajícím zabezpečením reverzní proxy. Prohlížeč používá API stejného původu, takže není potřeba povolovat plošné CORS.

### Použití interní sítě reverse proxy

V Portaineru použijte `compose.proxy.yaml` a nastavte `PROXY_NETWORK` na existující Docker síť, ke které je připojená vaše proxy (výchozí `proxy`). V proxy nastavte upstream **HTTP**, host **`gtfs-hub-web`**, port **`8080`**. Doménu a HTTPS certifikát spravuje reverse proxy.

Tento Stack nepublikuje žádné porty API ani webu na hostitele. Do společné sítě je připojen pouze web; API je dostupné přes jeho `/api/v1/` proxy. Web, API i `/docs` tedy používají jednu doménu. Případný vnější nestandardní HTTPS port generátor URL automaticky zachová. Pro více samostatných instalací v jedné proxy síti zvolte unikátní síťový alias webu.

Pro lokální sestavení tohoto režimu:

```sh
docker compose -f compose.proxy.yaml -f compose.build.yaml up -d --build
```

### Vývojové verze z hlavní větve

Po každém pushi do pracovní větve `develop` workflow **Kontroly** spustí testy a po jejich úspěchu publikuje tři vývojové obrazy pro Linux AMD64 a ARM64:

- `ghcr.io/coolajz/gtfs-hub-api:dev`
- `ghcr.io/coolajz/gtfs-hub-web:dev`
- `ghcr.io/coolajz/gtfs-hub-ha:dev` (parser pro HA OS)

Tag `dev` označuje poslední publikovanou vývojovou verzi. Každý obraz dostane také tag `dev-<celý SHA commitu>` pro nasazení konkrétní revize. Nový push ruší starší probíhající běh kontrol pro stejnou větev; při rychlém sledu pushů se tedy publikuje nejnovější úspěšně dokončený běh. Publikování vývojových obrazů nemění stabilní tag `latest` ani vydané verze. Pull requesty a ostatní větve se pouze testují.

Pro testování za reverse proxy ponechte v Portaineru repozitář, větev `refs/heads/main` a cestu `compose.proxy.yaml`. V **Environment variables** nastavte `IMAGE_TAG=dev`. Při zapnutém GitOps pollingu Portainer zachytí distribuční commit, který workflow zapisuje do `main` po úspěšném publikování vývojových obrazů. Compose díky `pull_policy: always` při aktualizaci stacku stáhne aktuální obraz pro zvolený tag. Stejné nastavení stažení používají i ostatní instalační Compose konfigurace.

Pro okamžitou aktualizaci po dokončení workflow **Kontroly** použijte **Pull and redeploy**. Po aktualizaci ověřte, že oba kontejnery hlásí stav `healthy`. [Ruční aktualizace v Portaineru](https://docs.portainer.io/user/docker/stacks/edit#pull-and-redeploy)

Obrazy se publikují samostatně. Pokud některé publikování selže nebo je běh přerušen, nenasazujte jej; vyčkejte na úspěšné dokončení všech obrazů. Pro návrat ke konkrétnímu úspěšnému běhu nastavte `IMAGE_TAG=dev-<celý SHA commitu>`, případně pro návrat ke stabilní verzi použijte její číselný tag. Datový svazek při aktualizaci zachovejte.

Sledujte distribuční větev `main`, aby kontrola Gitu navazovala na publikování obrazů. Samotné přepsání tagu v registru Portainer při GitOps pollingu nezachytí. [Automatické aktualizace Portaineru](https://docs.portainer.io/faqs/troubleshooting/stacks-deployments-and-updates/how-do-automatic-updates-for-stacks-applications-work)

### Nastavení API

| Proměnná | Výchozí hodnota | Význam |
| --- | --- | --- |
| `DATA_DIR` | `data` (v obrazu `/data`) | Persistentní data všech zdrojů |
| `IDSJMK_ENABLED` | `true` | Zapne zdroj IDS JMK |
| `IDSJMK_GTFS_INTERVAL_SECONDS` | `86400` | Kontrola jízdních řádů IDS JMK, minimum 3600 s |
| `IDSJMK_REALTIME_ENABLED` | `false` | Zapne realtime IDS JMK |
| `IDSJMK_REALTIME_INTERVAL_SECONDS` | `60` | Kontrola realtime IDS JMK při aktivitě klientů, minimum 15 s |
| `IDSJMK_REALTIME_IDLE_TIMEOUT_SECONDS` | `300` | Uspání realtime IDS JMK po neaktivitě; `0` znamená nepřetržité stahování |
| `IDSJMK_REALTIME_MAX_AGE_SECONDS` | `180` | Maximální stáří realtime IDS JMK, minimum 30 s |
| `BRATISLAVA_ENABLED` | `false` | Zapne zdroj MHD Bratislava |
| `BRATISLAVA_GTFS_INTERVAL_SECONDS` | `86400` | Kontrola jízdních řádů Bratislavy, minimum 3600 s |
| `OLOMOUC_ENABLED` | `false` | Zapne plánované odjezdy MHD Olomouc |
| `OLOMOUC_GTFS_INTERVAL_SECONDS` | `86400` | Kontrola jízdních řádů DPMO, minimum 3600 s |
| `PRESOV_ENABLED` | `false` | Zapne plánované odjezdy MHD Prešov |
| `PRESOV_GTFS_INTERVAL_SECONDS` | `86400` | Kontrola jízdních řádů DPMP, minimum 3600 s |

Každý zdroj má vlastní interval obnovování. Pro samotnou Bratislavu nastavte `IDSJMK_ENABLED=false` a `BRATISLAVA_ENABLED=true`. Vypnutí zdroje zastaví jeho stahování a odebere jej z nabídky API, webu a nově přidávaných připojení HA. Data vypnutého zdroje se zachovají pro opětovné zapnutí. Při vypnutí všech zdrojů API vrátí prázdný seznam a `/health/ready` stav 503. Proces dál běží a `/health/live` vrací 200. Healthcheck samostatného API kontejneru používá readiness, takže Docker tento neaktivní stav označí jako `unhealthy`. Aplikace HA sleduje živost procesu.

Přímé spuštění API dovoluje také přepsat adresy pomocí `IDSJMK_GTFS_URL`, `IDSJMK_REALTIME_URL`, `BRATISLAVA_GTFS_URL`, `OLOMOUC_GTFS_URL` a `PRESOV_GTFS_URL`. V Compose jsou použity oficiální zdroje.

Intervaly můžete změnit v Portaineru v části **Environment variables** daného Stacku pomocí `IDSJMK_GTFS_INTERVAL_SECONDS` a `IDSJMK_REALTIME_INTERVAL_SECONDS` (hodnoty v sekundách). Pokud proměnné neuvedete, použije se 86400 a 60 sekund. Po změně znovu nasaďte Stack. Při prvním startu bez cache se jízdní řád načte ihned. Při restartu s platnou cache se dodrží uložený čas další kontroly. Povolený realtime standardně čeká na první požadavek klienta, který jej potřebuje; po pěti minutách bez takového požadavku se uspí. Parametr API `realtime=false`, statistiky ani healthchecky aktivitu neprodlužují. `IDSJMK_REALTIME_IDLE_TIMEOUT_SECONDS=0` obnoví nepřetržité stahování od startu. Interval určuje prodlevu mezi dokončením obnovy a dalším stažením; při chybách realtime se prodlužuje až na 15 minut (nebo nastavený interval, je-li delší). Po neúspěšném stažení GTFS se pokus opakuje za 60 sekund a při dalších chybách se čekání zdvojnásobuje až na hodinu. Oba zdroje respektují `Retry-After` u HTTP 429/503 a čekání přetrvá restart. Obnova webové tabule a HA integrace z API zůstává každých 30 sekund.

Realtime je **výchozí vypnutý**. Pro jeho použití nastavte v `.env` nebo v Portaineru `IDSJMK_REALTIME_ENABLED=true` a znovu nasaďte Stack. Nastavení platí pro všechny přiložené Compose varianty. Hodnota `false` nebo neuvedená proměnná znamená provoz pouze podle jízdního řádu: realtime se nestahuje, odjezdy neobsahují odhady, zpoždění, polohy ani upozornění. Web nabídne mapu zastávek spoje bez vozidel. Statické GTFS se nadále obnovuje podle `IDSJMK_GTFS_INTERVAL_SECONDS`.

Stejný obsah GTFS se znovu neimportuje. Parser nový archiv zkontroluje a zveřejní atomicky. Pokud má nový jízdní řád jiné datum začátku platnosti, parser uchová dosavadní kopii ve stejném svazku. Odjezdy a detail spoje vybírají jízdní řád podle provozního dne, takže noční spoj zůstává ve správném jízdním řádu i po půlnoci. Při pravidelné kontrole zdroje parser odstraní doběhlé kopie, jakmile je nepotřebuje ani pro minulé odjezdy. Čistá instalace má k dispozici provozní dny staženého feedu.

Při chybě importu zůstávají uložené jízdní řády dostupné. Realtime snapshot se pravidelně nahrazuje a ověřená cache se obnovuje po restartu.

## Aktualizace na 0.4.0

Zastavte parser a před aktualizací zálohujte celý datový svazek. Zachovejte strukturu všech oblastí včetně `instance-id`, `schedule.sqlite3`, případných `schedule-history-*.sqlite3` a statistik. Od schématu 4 obsahuje hlavní databáze také stálé klíče a historii zastávek. Samotné nové stažení GTFS je neobnoví. Při návratu ke staršímu parseru obnovte odpovídající zálohu.

První start nad daty 0.2.0 nebo 0.3.0 převede schéma 3 před pravidelným stahováním. Vyhraďte místo pro dočasnou kopii databáze. Pro každou oblast ověřte `ready=true`, `schedule.schema_version=4` a `stop_identities` v [odpovědi API](api.md#diagnostika-importu). Potom aktualizujte integraci a web.

### Volitelná obnova již ztracených ID

Pokud starší parser už nahradil jízdní řád z doby nastavení tabule, můžete **před prvním převodem schématu 3** vložit jeden důvěryhodný starší export stejné oblasti jako `stop-history.zip` vedle jejího souboru `schedule.sqlite3`. V kontejneru API jde u IDS JMK o kořen datového svazku, u ostatních oblastí o adresář daného zdroje. Při běžné aktualizaci tento krok vynechte.

Parser archiv dočasně zpracuje, zkontroluje počátek platnosti a shodu většiny stanovišť. Převezme z něj historii pro porovnání s nejstarší uloženou databází. Jeho spoje nezpřístupní. Pokud kontrola neprojde, odložte archiv mimo datový adresář a spusťte parser znovu. Po úspěšném převodu můžete vlastní ZIP odstranit. Ve schématu 4 jej server již nenačítá.

Bez původních dat nelze zpětně určit, které místo staré ID označovalo. Vyberte zastávku [ve stávající tabuli](home-assistant.md#změna-zastávky-bez-smazání-tabule). Server další historické exporty sám nestahuje.
