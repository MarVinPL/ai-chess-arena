# Infrastruktura

Status: dokumentacja robocza, zweryfikowana względem analizowanego kodu i testów; końcowy odbiór pozostaje w #498. Nie potwierdza wdrożenia ani fizycznego E2E.

Zakres: ogólna architektura wdrożenia, wymagania, konfiguracja z bezpiecznymi placeholderami i diagnostyka. Szczegóły operatorskie podlegają osobnemu przeglądowi przed publikacją.

## Wzorzec wdrożenia z repozytorium

Wersjonowane pliki `deploy/systemd/` opisują wydzieloną usługę Arena API i wzorce konfiguracji nadzorcy runtime; `deploy/caddy/` zawiera moduł routingu Arena. Są to pliki projektowe — nie odczytano bieżącej topologii hosta, konfiguracji systemd, certyfikatów ani danych produkcyjnych.

| Element | Funkcja |
| --- | --- |
| Usługa API | Uruchamianie koordynatora i obsługa cyklu życia usługi |
| Nadzorca runtime | Wersjonowane mechanizmy separacji i zarządzania procesami |
| Reverse proxy | Warstwa dostępu HTTP do usług; aktywacja wymaga kontroli operatora |
| SQLite | Trwałość rejestru, stanu i checkpointów |
| GitHub Pages | Osobny hosting statycznej dokumentacji, nie aplikacji Arena |

## Weryfikacja i utrzymanie

Dokumenty deploymentowe przewidują bramkę instalacji, walidację, rollback i kontrolę zapisywalności ścieżki SQLite. Testy jednostek systemd, ścieżki zapisu SQLite i modułu Caddy są źródłami regresji. Przed rzeczywistą zmianą wymagany jest osobny przegląd konfiguracji, kopii zapasowej, uprawnień i planu wycofania. Nie publikujemy wewnętrznych adresów, portów, kont usługowych ani konkretnych ścieżek produkcyjnych.

Przygotowanie zależności Python (#609) rozdziela świeże środowiska runtime (9 przypięć, także dla testów WWW), dev (15) oraz registry (9). Profil serwerowego rejestru wydań Androida zachowuje PyJWT[crypto] 2.15.1 i gunicorn 27.0.1, bez chess i pytest. [Bootstrap](https://github.com/MarVinPL/ai-chess-arena/blob/8f195530676a56c79355ce2ec40c140dc03da25f/tools/bootstrap_python.py) odmawia nadpisania istniejącego środowiska; nowy staging venv wymaga uprzedniej kontroli zasobów, a przełączenie usługi osobnej zgody na wdrożenie. Kwalifikacja na Linux x86_64/Python 3.13 nie potwierdza działania na pozostałych platformach, nawet przy przypiętych hashach ich wheel. Nie jest to globalna aktualizacja Pythona ani potwierdzenie zmiany aktywnego środowiska.

Źródła i testy: [deploy/systemd/README.md](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/deploy/systemd/README.md), [deploy/caddy/README.md](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/deploy/caddy/README.md), [tests/test_systemd_unit.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_systemd_unit.py), [tests/test_sqlite_systemd_write_path.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_sqlite_systemd_write_path.py), [tests/test_caddy_module.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_caddy_module.py).

## Izolowane środowisko testów WWW

Wspólny manifest i lockfile w `deploy/playwright-tools` przypinają Playwright 1.65.1 i axe-core 4.14.1 (MPL-2.0, bez dodatkowych zależności wykonawczych). Instalacja używa `npm ci --ignore-scripts` bez pobierania przeglądarki. GitHub-hosted CI wykorzystuje istniejący Chrome z obrazu Ubuntu 24.04 oraz Xvfb do natywnego zoomu. Testy korzystają z syntetycznych fixture i izolowanego backendu loopback; nie korzystają z produkcji. Konfiguracja działającego środowiska VPS nie jest zmieniana przez ten workflow.

## Granica wykonania nadzorowanego

Nie dodano usługi VPS, portu ani kontenera. Ścieżka v4 używa istniejącego HTTPS Areny i osobnego pakietu Android; wewnątrz urządzenia przekazywanie następuje przez Binder. Obserwator i Worker nie współdzielą UID ani prywatnych kluczy. Konfiguracja wdrożeniowa (nieobjęta bieżącym PR) musi wskazywać zaufane publiczne certyfikaty pakietów i przypiąć niezależny publiczny klucz obserwatora.

### Magazyn Visual Preview na VPS (#569, 6P.3G)

Kod w /opt/arena-visual-preview/releases, konfiguracja w /etc/arena-visual-preview, prealokowany obraz ext4 1 GiB na /data/arena-visual-preview-volume, osobny mount /var/lib/arena-visual-preview i prywatny katalog store. Odrębne konto bez sudo i dodatkowych grup. Szablony systemd w deploy/visual-preview/systemd (mount, audit.service, audit.timer) zainstalowano w 6P.3E, timer nieaktywny. Audit wyłącznie read-only (plan co 5 minut), bez DELETE; 256 MiB/25% CPU/32 tasks. Rezerwy niezależnie na / i /data: 11 GiB i 350000 inode. W 6P.3D/E zweryfikowano UUID, FSID, ENOSPC, sandbox i cgroup, pusty magazyn oraz jednorazowy dry-run. Wykryto auto-mount przez local-fs.target. Źródłowa korekta 6P.3G przenosi boot link do multi-user.target i zachowuje fail-closed; rzeczywista migracja i odbiór po odrębnej zgodzie, bez restartu VPS. Nie zmieniamy istniejących partycji, Caddy ani Agent Browser. Szczegóły: docs/visual-preview-volume.md.

6P.4B (planowane, niezainstalowane): prywatny reader bez publicznego listenera, /run/arena-visual-preview-reader/gallery.sock root:arena-preview-operator 0660, parent 0751 i root-owned reader.json. Szablony reader.socket/service i tmpfiles.d; wyłącznie SSH local forwarding z osobnym kontem operatora, lokalny port klienta 18790, Caddy bez zmian. Sandbox 256 MiB/25% CPU/32 tasks, ten sam UID magazynu wymaga odbioru izolacji od writable peer processes. Bez aktywacji i zmian innych usług, szczegóły w docs/visual-preview-reader.md.

6P.4D.3: ciężkie syntetyczne benchmarki Visual Preview wyłącznie w prywatnym scratch /data/development/arena-visual-preview-bench/<execution-id> na nowym /data, bez fallback /var/tmp. Sprawdzić UUID, rezerwy 11 GiB/350000 inode na obu dyskach, budżet scratch 1 GiB, jeden cięższy benchmark, izolowane transient cgroup i cleanup własnych danych po zapisaniu dowodów. /opt, /etc i istniejący wolumen 1 GiB bez zmian. Źródłowa optymalizacja readera #591 nie jest wdrożeniem; timer i reader nadal wyłączone.

6P.4D.4 (source only): planned arena-visual-preview-reader distinct UID/GID, access.json root:root 0644, writer remains 971:962. Directories 0750/files 0640 with exact named-reader read-only ACL, owning group and other deny, no default ACL. Existing installed release and 0700/0600 store unchanged until separately approved migration. Tests on /data only, no persistent numeric test accounts, no global ptrace/SSH/Caddy changes. See docs/visual-preview-access.md.

6P.4D.5 (source only): planned root-owned /usr/local/libexec/arena-preview-login and operator Match fragment, key-only fixed command arena-preview-relay-v1, operator separate from reader/writer, all SSH forwarding disabled. Existing gallery AF_UNIX socket only; relay.lock root:arena-preview-operator 0640 under existing 0751 parent, bounded one admitted relay. Client 127.0.0.1:18790 on trusted local device, not VPS; no Caddy/new sshd/public listener. Actual account, config, key, reload, peer and revocation require separate approval. See docs/visual-preview-ssh.md.

6P.4D.6 (source only): planned /etc/arena-visual-preview/time root:root 0755, state.json 0644 and issuer.lock 0600, persistent outside dedicated PNG volume; no actual creation or activation. Explicit trusted root maintenance issuer, no timer or implicit recovery; preserve highest durable ceiling across rollback. Reader read-only, no CAP_SYS_TIME, no host clock changes. Test checkout/state fixtures on /data, cleanup after evidence. See docs/visual-preview-clock.md.

## Dodatkowy dysk dla development i testów (#582)

Kierunek A zatwierdzony: ciężkie lokalne buildy pozostają niedopuszczone; wyłącznie osobno zatwierdzone bezpłatne GitHub-hosted workflow. Odbiór kopii SDK/Rustup 2C i izolowany pilot 2D potwierdziły integralność, ścieżki i wersje, nie pełną kompilację ani trwałe przełączenie. Kontrakt #506/PR #510 (Handoff v2, data-v1/legacy, UUID, rezerwa 11 GiB, HOLD) zachowany jako nieaktywny kontrakt ciężkiego builda, bez odtwarzania wycofanego brokera.

2J proponuje niezależne, ograniczone lekkie zadania na /data: SDK/Rustup tylko do odczytu, jawna allowlista operacji wersji/metadanych i małych testów offline, chroniona tożsamość wykonawcy bez sudo, rzeczywiste limity cgroup, prywatny ograniczony tmpfs, małe chronione dowody, aktualny preflight obu dysków i brak fallbacku. Proponowane limity pilota (do review): jedna sesja, 300 s, 25% jednego CPU, 256 MiB RAM, 0 swap, 32 tasks, scratch 64 MiB/4096 inode, dowody 4 MiB; rezerwa / 11 GiB po planowanym wzroście. To specyfikacja, nie aktywowany executor. Gradle/Cargo/npm, worktrees, dowody i runnery przenoszone etapami po osobnej zgodzie w #586. Produkcja, SQLite, pozostałe magazyny i konfiguracja globalna bez zmian. Szczegóły: [development-storage-contract.md](https://github.com/MarVinPL/ai-chess-arena/blob/ca4d683b7665d9c5880ec3d1cde0bf4b3185c5b6/docs/deployment/development-storage-contract.md).

2K (inwentaryzacja, bez migracji): 112 nazwanych zasobów, 111 pomiarów zajętych bloków, 44 kandydatów Git (42 odczytane, 7 z lokalnymi zmianami/untracked, 2 niezakwalifikowane). Gradle/Cargo/npm razem 1,78 GiB; oba katalogi runnerów 1,34 GiB. Systemowy zapas ponad 11 GiB tylko ok. 410 MiB w chwili pomiaru. Chronić wspólne katalogi Git, produkcję, historyczne dowody, aktywnego runnera i osobny service home. Selektywne przenoszenie po sprawdzeniu logicznych rozmiarów, manifestów, konsumentów, UUID, zasobów, rollbacku; źródła zachowane. Limity 2J nadal propozycją; odczyt cgroup v2 i historyczne 2D nie dowodzą rzeczywistej izolacji. Przyjąć do review konserwatywne bramki PSI/health z #510 bez uruchamiania jego launchera. Szczegółowa kolejność i budżety w ADR.

2L: ADR rozlicza także docelowy układ chronionych wydań według pełnego SHA, selektory current/previous, konfigurację, trwałe dane, prywatne backupy, manifesty i zgodność pary kod/SQLite. Docelowy layout nie jest wdrożony; chronimy aktywne wydanie, historyczne odtworzone wydanie bez potwierdzonej pary rollback oraz nadrzędne repozytorium Git. Retencja 3/5 w #583, deployment w #584, dane i restore w #585, migracja lekkich środowisk w #586. Przekazanie planu nie zastępuje CI ani odbioru operacyjnego; limity lekkich sesji nadal wymagają sprawdzenia w izolowanym pilocie.

#601 / 6P.4E.2C (source only): planned root:root 0644
/etc/arena-visual-preview/import.json is a short-lived explicit
provider handoff, not a lease; never written by network preparation
or reader. Dedicated split writer verifies current release, pinned
volume, approval and qualified UTC. No real config created, services
or accounts activated, or storage imported. Bounded scratch on /data;
historical receipt/ledger and original TTL preserved through recovery,
no synthetic ACL rollback after admission. See
docs/visual-preview-historical.md.

6P.4E.5A.2 / #603 (source only): closed historical ingestion and
private serving use separate lease purposes but one persistent root-owned
state, lock and monotonic reservation floor. Import cannot authorize
reader access; serving cannot authorize import/recovery. Actual SSH
acceptance remains a distinct gate for serving. No new daemon, account,
mount, configuration or time-state change in this source stage.

#583 etap 1: planowana struktura /opt/ai-chess-arena/releases, chronione current/previous, staging liczone osobno; nieznane wpisy i brak pełnej kwalifikacji blokują kandydatów retencji. Ograniczony skaner tylko do odczytu, bez tworzenia katalogów wydań i zmian produkcji. #584/#585 zachowują granice odpowiedzialności.

#583 etap 2: proponowany chroniony /opt/ai-chess-arena/slot-state (0700), istniejące lock i reservations.jsonl (0600), bez automatycznego tworzenia ani zerowania. Rezerwacje i staging liczone łącznie do 5, zapas 11 GiB na / i rzeczywiste inode/mount; pełna weryfikacja konsumentów i rekoncyliacja pozostają bramkami. Nie utworzono tych zasobów produkcyjnych.

#583 etap 3: rejestr v2 nie migruje automatycznie v1; wymagany niezależny aktualny hash, jawne potwierdzenie rezygnacji/wycofania, brak zwolnienia slotu na podstawie samego zniknięcia katalogu. Chronione pin/rollback/current/previous i kwalifikacja konsumentów, pełny zakres w docs/deployment/release-retention-contract.md. Nie utworzono produkcyjnego rejestru.

#584 etap 1: docs/deployment/systemd-effective-contract.md rozlicza różnice między szablonem systemd a efektywnymi ustawieniami VPS, osobną ścieżkę trwałej SQLite, historyczny runtime, chronione referencje do sekretów i bramki #583/#585/#586. Prywatny drop-in pozostaje niezakwalifikowany; nie instalowano jednostek ani nie dodawano zależności /data.

#584 etap 2: docs/deployment/systemd-modular-candidates.md — polityka API niezależna od /data, osobna zależność jedynie od wybranego SDK/Rustup, weryfikacja UUID/mount ID/ext4, stała SQLite /var/lib/ai-chess-arena/arena.sqlite3 i rezerwa 11 GiB. Chroniony drop-in i efektywne środowisko nadal do odbioru; przykłady blokują start. Równoległe projekty źródłowe skonsolidowano, bez drugiego kontrolera.

#584 etap 3A: docs/deployment/systemd-protected-observer-contract.md — chroniony obserwator i współdzielony handoff #583, odrębne lokalne STOP i zdalne HOLD #600, bez nowych usług, uprawnień, blokady rejestru lub zmiany szablonów. Rzeczywista kompletność widoczności, wyłączność, timer i trwały latch nadal do kwalifikacji.

#584 etap 3B: chroniony adapter źródłowy w tools/systemd_owned_observer.py, osobny zachowany pidfd dla STOP, marker z fsync bez automatycznego resetu. Nie utworzono usługi ani produkcyjnego markera. Awaria całego kontrolera, pełne cgroup/namespace i writer exclusion pozostają bramkami.

Aktualizacja decyzji właściciela (11.12.2026, #581 / #584): docelowa rezerwa systemowa wynosi dokładnie 10 000 000 000 B (10 GB). / oraz /data (bind mount) korzystają z jednej fizycznej puli; pojemności i inode nie sumuje się. Wcześniejsze 11 GiB i odrębność urządzeń opisują niezmienione historyczne bramki kodu. Profil light-development wymagający odrębności fizycznej nie jest zakwalifikowany w obecnej topologii. Nie zmieniono progów, chronionych pinów, budżetów, warunków START ani STOP. Wersjonowana kwalifikacja wspólnej pojemności i osobny odbiór operacyjny pozostają obowiązkowe. Bez zmian jednostek, montowań, produkcji i aktywacji; wszystkie HOLD zachowane.
