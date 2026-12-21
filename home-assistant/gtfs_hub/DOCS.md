# Instalace a provoz

Aplikace vyžaduje Home Assistant OS na ARM64 nebo AMD64. Home Assistant Container ani 32bitový systém nejsou podporovány.

## Verze a podpora

HA stáhne předem sestavený obraz `ghcr.io/coolajz/gtfs-hub-ha` ve verzi uvedené v konfiguraci aplikace. Aplikace má označení experimentální. Kontejnery ověřuje CI na ARM64 i AMD64.

## Stabilní a vývojová varianta

**GTFS Hub CZ/SK** nabízí číselná vydání po úspěšném sestavení releasu. **GTFS Hub CZ/SK (Dev)** nabízí samostatně instalovatelné vývojové sestavení po úspěšných kontrolách a publikování změn z větve `develop`. Obě aplikace najdete ve stejném repozitáři; Dev se poprvé objeví až po prvním úspěšném sestavení s podporou kanálů.

HA kontroluje aktualizace při obnově seznamu aplikací. V nastavení aplikace si můžete zapnout automatické aktualizace. Samotný push do Gitu nemění právě běžící kontejner.

Varianty mají vlastní nastavení, data, identitu a adresu API. Přechod proto vyžaduje připojení integrace k nové instanci; data se automaticky nepřevádějí. Pro běžný provoz zvolte vydanou variantu a ponechte spuštěný jeden parser. [Postup pro Dev](https://github.com/CooLajz/gtfs-hub-cz-sk/blob/main/home-assistant/gtfs_hub_dev/DOCS.md).

## Přidání repozitáře

1. V **Nastavení → Aplikace → Obchod s aplikacemi → ⋮ → Repozitáře** přidejte `https://github.com/CooLajz/gtfs-hub-cz-sk`. Ve starších verzích HA se aplikace označují jako doplňky.
2. Vyberte **GTFS Hub CZ/SK**, nainstalujte jej a zapněte spouštění při startu systému.
3. Na kartě **Konfigurace** případně povolte realtime, uložte nastavení a spusťte aplikaci.
4. V **Protokolu** najděte řádek „Adresa API pro integraci na tomto HA“. Tuto adresu zadejte při přidávání integrace GTFS Hub CZ/SK v **Nastavení → Zařízení a služby**.
5. Vyčkejte na dokončení prvního importu. Do té doby API hlásí, že se jízdní řády připravují. Doba závisí na výkonu zařízení, rychlosti úložiště a připojení.

Repozitář aplikací a HACS mají rozdílnou funkci. Přidání tohoto repozitáře do obchodu s aplikacemi samo nenainstaluje integraci ani kartu; ty nadále přidejte přes HACS nebo ručně podle hlavního návodu.

## Nastavení

Každý zdroj má vlastní označené volby. Olomouc povolíte volbou **MHD Olomouc — zapnout zdroj** a Prešov volbou **MHD Prešov — zapnout zdroj**. V integraci potom vyberte oblast **Olomouc (MHD)** nebo **Prešov (MHD)**.

| Volba | Výchozí hodnota | Význam |
| --- | --- | --- |
| `idsjmk_enabled` | `true` | Zapnutí zdroje IDS JMK |
| `idsjmk_gtfs_interval_seconds` | `86400` | Obnova jízdních řádů IDS JMK, minimum 3600 s |
| `idsjmk_realtime_enabled` | `false` | Realtime IDS JMK |
| `idsjmk_realtime_interval_seconds` | `60` | Obnova realtime IDS JMK, minimum 15 s |
| `idsjmk_realtime_idle_timeout_seconds` | `300` | Uspání realtime IDS JMK; `0` znamená nepřetržitý provoz |
| `idsjmk_realtime_max_age_seconds` | `180` | Maximální stáří realtime IDS JMK, minimum 30 s |
| `bratislava_enabled` | `false` | Zapnutí zdroje MHD Bratislava |
| `bratislava_gtfs_interval_seconds` | `86400` | Obnova jízdních řádů Bratislavy, minimum 3600 s |
| `olomouc_enabled` | `false` | Zapnutí plánovaných odjezdů MHD Olomouc |
| `olomouc_gtfs_interval_seconds` | `86400` | Obnova jízdních řádů DPMO, minimum 3600 s |
| `presov_enabled` | `false` | Zapnutí plánovaných odjezdů MHD Prešov |
| `presov_gtfs_interval_seconds` | `86400` | Obnova jízdních řádů DPMP, minimum 3600 s |

Při aktualizaci dosavadní Dev aplikace přejmenujte její původní volby bez předpony na odpovídající `idsjmk_…`. Původní `gtfs_interval_seconds` byl společný; jeho hodnotu podle potřeby nastavte u obou zdrojů. Aplikace nepodporované klíče ohlásí. Uložené jízdní řády, identita a statistiky se touto změnou nepřesouvají.

Povolený realtime se začne stahovat až na požadavek klienta a po pěti minutách neaktivity se uspí. V nastavení jednotlivé tabule v integraci můžete vypnout **Používat realtime data (zpoždění a upozornění)**; taková tabule ani statistické senzory stahování neudržují.

Po změně nastavení aplikaci restartujte. Bez realtime jsou dostupné plánované odjezdy. Aplikace stahuje data přímo od poskytovatelů zapnutých zdrojů; nepotřebuje externí instanci našeho parseru.

## Připojení a porty

Pro integraci na stejném HA použijte interní adresu z protokolu, například `http://<identifikátor-repozitáře>-gtfs-hub-parser:8080`. Nepoužívejte `localhost`, který by v integraci označoval samotný HA Core. Interní adresa je dostupná v síti HA, nikoli přímo z běžného prohlížeče v LAN.

Port do LAN je výchozí vypnutý. Potřebujete-li přístup pro jiný displej či zařízení, nastavte na kartě Konfigurace v části Síť volný hostitelský port a použijte `http://<adresa-HA>:<zvolený-port>`. API nemá vlastní přihlášení; port zpřístupněte pouze důvěryhodné místní síti.

## Data, místo a zálohy

Databáze, statistiky a identita serveru se ukládají do `/data/parser`, odděleně od nastavení spravovaného HA. Restart a aktualizace data zachovají. Při zálohování vyberte i tuto aplikaci. Používá studenou zálohu: HA ji před zálohou zastaví, aby během kopírování neprobíhal import ani zápis do databáze. Po dobu zálohy může být senzor nedostupný.

Obraz vychází ze stejného Python slim základu jako samostatné API. Přidává pouze spouštěcí skript ze standardní knihovny Pythonu; neobsahuje web, Node.js, nginx ani nový správce procesů. K místu obrazu připočtěte jízdní řády a prostor pro obnovu: během importu nových dat zůstává stará databáze zachována a vzniká nová. Reálné nároky na RAM a úložiště na RPi zatím nebyly změřeny.

Při obnově zálohy zachovejte celý datový adresář včetně `instance-id`, podle kterého integrace rozpoznává server. Odinstalace aplikace může odstranit její data; před odinstalací vytvořte zálohu.

## Kontrola běhu

Watchdog kontroluje běh API přes `/health/live`. Připravenost jízdních řádů ukazuje `/health/ready`; během importu může vracet 503. Chyba stažení nemá vést k restartovací smyčce: parser se pokusí o stažení znovu a při obnově ponechá poslední funkční jízdní řád.

## Zdroje dat

Podmínky použití dat pro jednotlivé oblasti uvádí [dokumentace zdrojů](https://github.com/CooLajz/gtfs-hub-cz-sk/blob/main/docs/data-sources.md).
