# Architektura i dane

Status: dokumentacja robocza, zweryfikowana względem analizowanego kodu i testów; końcowy odbiór pozostaje w #498. Nie potwierdza wdrożenia ani fizycznego E2E.

Zakres: komponenty systemu, granice odpowiedzialności, przepływy danych, schematy, migracje i źródła prawdy.

## Podział odpowiedzialności

| Warstwa | Odpowiedzialność widoczna w kodzie |
| --- | --- |
| Panel WWW | HTML oraz moduły JS/CSS; prezentacja stanu i operacje operatorskie |
| Koordynator | Routing HTTP, stan turnieju i obsługa wyników |
| Liga i rejestr | SQLite: modele, wersje, uczestnicy, pary, decyzje dopuszczenia |
| Worker | Wykonanie zadania inferencji; komunikat wyniku podlega walidacji |
| Runtime | Fabryka wyboru implementacji inferencji; nie jest to dowód konfiguracji produkcji |

W `league.init` tworzone są tabele rejestru modeli i wersji, turniejów, uczestników, par, decyzji dopuszczenia oraz profili budżetu tokenów; migracje uzupełniają brakujące kolumny. Powiązanie uczestnika z wersją modelu pozwala oddzielić tożsamość modelu od konkretnego artefaktu. Źródłem reguł jest kod, nie nazwa wyświetlana w panelu.

## Trwałość i odtwarzanie

`tournament_checkpoint.save` serializuje stan do kanonicznego JSON, oblicza SHA-256 i zapisuje checkpoint w transakcji SQLite. Odczyt sprawdza integralność oraz identyfikator turnieju. `save_in_transaction` wymaga transakcji wywołującego i oczekiwanego hasha; odrzuca nieaktualny lub uszkodzony checkpoint. Kontrakt tej funkcji zakłada wspólną transakcję z zatwierdzonym wynikiem zdalnym i zwolnieniem dzierżawy. Sam opis nie dowodzi wykonania wszystkich ścieżek STOP na sprzęcie.

<!-- BEGIN generated: checkpoint-schema -->

Wersja schematu checkpointu w kodzie: **1**.

<!-- END generated: checkpoint-schema -->

## Runtime

`create_runtime` wybiera domyślnie llamafile; jawne wybranie llama-server wymaga dodatkowego opt-in. Nie ma automatycznego fallbacku po błędzie wybranego upstream runtime. Jest to stan fabryki w analizowanym kodzie, nie deklaracja aktywnego silnika na VPS.

Źródła i testy: [league.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/league.py), [runtime_factory.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/runtime_factory.py), [tournament_checkpoint.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tournament_checkpoint.py), [tests/test_tournament_checkpoint.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_tournament_checkpoint.py).

## Granice HTTP (#314)

`server.py` pozostaje composition root jednej usługi HTTP: normalizuje ścieżkę, obsługuje informacyjny odczyt wydań Androida przed sesją i przekazuje rozpoznane POST maszynowe do `worker_backend.py` przed granicą WWW. `web_panel_backend.py` kontroluje sesję oraz Origin i deleguje do `web_panel_read_api.py`, `web_panel_write_api.py`; `web_panel_assets.py` odpowiada za pliki HTML i ścisłą allowlistę zasobów. Moduły nie importują zwrotnie composition root. Koordynator przekazuje istniejące zależności i jawne callbacki, a stan gry, blokady, checkpointy, fencing, autorytatywna SQLite i rejestr modeli nie są kopiowane. Loopback ingest i sandbox zachowują odrębne granice. Zmiana jest refaktoryzacją źródeł, nie rozdzieleniem procesów ani wdrożeniem.

## Transport telemetrii (#396)

Adapter `worker_telemetry_http.py` jest wywoływany wyłącznie z granicy Worker API, przed sesją WWW. Współdzieli parser, rate policy oraz autorytatywną SQLite z magazynem `worker_telemetry.py`. Ponowna autoryzacja i CAS odbywają się wewnątrz transakcji domenowej. Rotacja tokenu i zamknięcie epoki zgody są atomowe. Nie powstaje dodatkowy listener, proces, baza ani powiązanie z aktywacją inferencji.

## Kreator aktualizacji (#463)

Kreator korzysta z istniejącego selektora natywnego, downloadera i instalatora. Odczyt stanu wznowienia delegowany przez server.py do worker_backend.py pozostaje w jednej granicy Worker API; nie powstaje dodatkowy listener ani baza. Odczyt 4A używa WorkerUpdatePause i istniejącego magazynu rezerwacji.

## Integracja B1 z natywnym instalatorem (#463, 4B2)

WorkerUpdatePause pozostaje jedynym koordynatorem atomowej finalizacji przerwanego zadania. worker_backend.py jedynie waliduje rozłączne formaty w istniejących trasach, przekazuje zaufany origin i mapuje odpowiedź z oryginalnym czasem rezerwacji. Natywny klient korzysta z jednego PackageInstaller, dwóch istniejących szyfrowanych slotów dziennika i wspólnego CredentialVault. Nie powstaje dodatkowy scheduler, magazyn, trasa, IPC ani proces. Włączenie ścieżki przerwanej aktualizacji wymaga osobnego odbioru B3 i decyzji właściciela.

## Rekomendacje — granica odczytu (#400)

`read_recommendation_telemetry` korzysta z transakcji przekazanej przez zaufanego koordynatora. Pobiera aktualny stan poświadczenia i epokę zgody oraz pomiary tej epoki w tym samym widoku SQLite, bez otwierania drugiej bazy, tworzenia schematu lub zapisu. Czas oceny jest przekazywany przez wywołującego. Funkcja rekomendująca pozostaje czysta; pełne pobranie dostępnych dowodów kolejki, admission i gotowości odbywa się w adapterze opisanym poniżej. Nie używać projekcji rejestru WWW jako dowodu gotowości.

## Jedna transakcja rekomendacji (#400)

`remote_worker_recommendation_snapshot.py` otwiera istniejącą SQLite w trybie `mode=ro`, ustawia `query_only=ON`, rozpoczyna jedną transakcję i ustala wspólny czas oceny. W tym samym widoku odczytuje kolejkę i kontrolę checkpointu, roster i dokładne admission, wspólną bramkę `check_assignment`, bieżące poświadczenie i epokę telemetrii. Funkcja rekomendująca działa przed zamknięciem połączenia. Nie wykonuje inicjalizacji schematu, zapisu, połączeń z Workerami, przygotowania modelu, tworzenia rozstawień ani przydziałów. Limit 256 kandydatów powoduje odrzucenie nadmiarowego wejścia zamiast częściowego rankingu. Pełne źródło kosztów runtime, limitów operatora i zweryfikowanego cache jest jeszcze niedostępne: zaufany opcjonalny czytnik ma korzystać z tej samej transakcji i wiązać dowody z selektorem, epoką, identyfikatorem próbki i terminem ważności. Bez czytnika brak pozytywnej oceny pełnego wykonania; nie tworzymy zastępczej bazy dowodów.

## Rozszerzona projekcja rejestru Workerów (#649)

`remote_worker_registry.registry_snapshot(..., include_details=True)` rozszerza odczytową projekcję SQLite (`mode=ro`, pojedyncza transakcja `BEGIN`) o opcjonalne pola obserwacyjne dla panelu WWW: `loaded_model` (rozwiązanie zgłoszonego SHA-256 przez `model_versions` i `league_models`), `readiness` (obserwacyjny status `ready`/`busy`/`not_ready` oraz kody przyczyn), `active_job` (z `deadline`), `recent_jobs` (do 5 ostatnich wpisów z `worker_task_metrics`) oraz `tokens_per_second` (gdy raportowane). Domyślne wywołanie bez `include_details=True` zachowuje wcześniejszy format odpowiedzi.

## Macierz Head-to-Head i eksport PGN z metadanymi (#648)

Kalkulacja macierzy Head-to-Head, odsetka nielegalnych ruchów oraz pomocników eksportu PGN i linku analizy Lichess znajduje się w module tylko-do-odczytu `tournament_statistics.py`. Warstwa HTTP w `web_panel_read_api.py` korzysta z tych samych, istniejących tras odczytowych (`/api/tournaments/<id>/statistics`, `/api/games`, `/api/games/<id>`, `/api/games/<id>/pgn`, `/api/export/pgn`), nie modyfikując zapisu rozgrywki ani ścieżek mutujących.

## Moduł trybu Stream / Kiosk panelu WWW (#653)

Logika i style trybu pełnoekranowego Stream / Kiosk zostały wydzielone do niezależnych zasobów statycznych `web/js/kiosk-mode.js` (eksponującego interfejs `window.ArenaKioskMode`) oraz `web/css/kiosk-mode.css`, zarejestrowanych w ścisłej allowliście `web_panel_assets.py`. Moduł działa wyłącznie po stronie przeglądarki nad istniejącym widokiem `#view-live`, bez nowych ścieżek API i bez zmian w logice rozgrywki czy workerów.

## Kliencki moduł oceny materiałowej (#654)

Obliczenia bilansu materiałowego (`evaluateFenMaterial` dla wag P=1, N=3, B=3, R=5, Q=9 z ograniczeniem wypełnienia do zakresu 5%–95%) oraz serii przewagi i punktów zwrotnych (`computeAdvantageSeries`) działają wyłącznie po stronie przeglądarki w dedykowanym module `web/js/eval-bar.js` ze stylami `web/css/eval-bar.css`. Pliki statyczne są udostępniane wyłącznie przez jawną allowlistę w `web_panel_assets.py` (`/assets/eval-bar.js`, `/assets/eval-bar.css`), bez dodawania nowych endpointów API ani modyfikacji stanu bazy danych.

## Moduł widoku równoległego Multi-board panelu WWW (#660)

Logika i style równoległego widoku 2–4 szachownic zostały wydzielone do czysto klienckich zasobów statycznych `web/js/multi-board.js` (eksportującego `selectMultiBoardGames`, `parseFenToBoardGrid` i `renderMultiBoardGrid` przez `window.ArenaMultiBoard` oraz `module.exports`) i `web/css/multi-board.css`, zarejestrowanych w ścisłej allowliście `web_panel_assets.py`. Moduł działa nad widokiem `#view-live` wyłącznie na bazie istniejących odczytowych endpointów `/api/live` i `/api/games`, bez zmian po stronie backendu, bez nowych tras HTTP i bez ingerencji w domyślny widok pojedynczej szachownicy ani tryb Kiosk.

## Moduł alertów operacyjnych panelu WWW (#659)

Klientowy silnik detekcji przejść i centrum alertów operacyjnych zostały wydzielone do niezależnych zasobów `web/js/panel-alerts.js` (eksportującego `createAlertMonitor`, funkcje pomocnicze oraz `window.ArenaPanelAlerts`) i `web/css/panel-alerts.css`, zarejestrowanych w ścisłej allowliście `web_panel_assets.py`. Moduł pasywnie obserwuje odpowiedzi JSON `GET` dla `/api/live`, `/api/remote-workers/registry` oraz `/api/tournaments` przez `response.clone()`, wykrywając rozłączenia Remote Workerów, serie błędów (timeout/nielegalny ruch/fallback) oraz zakończenie obserwowanego turnieju bez modyfikacji backendu ani strumienia danych `arena.js`.

## Powiadomienia przeglądarki (#915)

`web/js/panel-notify.js` (`window.ArenaPanelNotify`) pokazuje dymki i powiadomienia. Korzystają z niego `worker-credential-admin.js` po udanej akcji oraz `panel-alerts.js` przez `onAlert`, wywoływane tylko dla niewyciszonych alertów. Powiadomienia idą przez service worker, bo Chrome na Androidzie nie pozwala na `new Notification()` ze strony.

## Moduł inspektora telemetrii per ruch (#658)

Inspektor telemetrii ruchów został wydzielony do samowystarczalnego modułu `web/js/move-telemetry.js` (eksponującego interfejs `window.ArenaMoveTelemetry`) oraz arkusza `web/css/move-telemetry.css`, ładowanych w `index.html` przed `arena.js`. Moduł pasywnie obserwuje odpowiedzi tylko-do-odczytu `/api/live` i `/api/state` (przez `response.clone()`, bez modyfikacji odpowiedzi) oraz po zdarzeniu `DOMContentLoaded` podpina się do `window.renderGameExportPreview` dla podglądu i powtórki partii. Po stronie serwera funkcja `_build_move_telemetry` w `web_panel_read_api.py` normalizuje istniejące metadane ruchów bez modyfikowania stanu bazy ani ścieżek zapisu rozgrywki.

## Trwałe powiązanie admission i wyniku (#638)

Rozszerzenie źródłowe używa tej samej SQLite i istniejącego resolvera `resolve_admitted_artifact`, bez drugiego autorytetu. `worker_inference_assignments.admission_json` zachowuje tożsamość przydziału, a `worker_result_journal.admission_history_json` — historię J2 po finalizacji. Obie kolumny są nullable; rekordy legacy pozostają bez dowodu, bez backfill. Finalizacja Areny wiąże zapis checkpointu CAS, historię J2, usunięcie aktywnego przydziału i wyniku oraz zmianę stanu Workera z jednym COMMIT. Writer dziennika używa jawnej listy kolumn; starszy writer pozycyjny nie jest zgodny z rozszerzonym schematem. Migracja produkcyjna i rollback wymagają osobnego odbioru.

## Smoke test FEN Remote Workera przez kontrakt WorkerInferenceDelivery (#664)

Moduł `remote_worker_smoke_test.py` realizuje diagnostyczny test pojedynczego ruchu dla wskazanego workera bez tworzenia równoległej ścieżki wykonawczej ani naruszania stanu turniejów i partii. Korzysta z istniejącej tabeli gotowości `worker_inference_capabilities`, transakcyjnego przydziału `WorkerInferenceDelivery.assign_from_arena` (z bramką `check_assignment`) oraz odbioru `read_arena_result`, po czym w bloku końcowym usuwa przypisanie i wynik zadania `smoke_*` i przywraca stan `idle_confirmed` (lub `unknown`, jeśli w trakcie testu pojawiła się bariera bezpieczeństwa). `server.py` przekazuje ścieżkę bazy `DB` do `dispatch_panel_post` / `dispatch_panel_write`.

## Moduł wykresu historii Elo i porównywarki 1-na-1 (#675)

Symulacja chronologicznej historii rankingu Elo (`computeEloHistory`), porównywarka bezpośrednia dwóch modeli (`compareModelsHeadToHead`) oraz generator responsywnego wykresu SVG (`buildEloHistorySvg`) zostały wydzielone do niezależnych zasobów klienckich `web/js/elo-history.js` (eksportującego `window.ArenaEloHistory` i `module.exports`) oraz `web/css/elo-history.css`, ładowanych w `index.html` przed `arena.js` i zarejestrowanych w ścisłej allowliście `web_panel_assets.py`. Moduł pasywnie obserwuje odpowiedzi `GET /api/games` przez `response.clone()` bez zmian w backendzie, bez nowych tras HTTP i bez modyfikacji bazy danych.

## Pole `elo_change` w odczycie rankingu (#752)

`league.elo_ratings` pozostaje czystym odczytem z jednej bazy SQLite: nowe pole `elo_change` (Elo − `INITIAL_ELO`) powstaje w pamięci przy tym samym przeliczeniu rankingu, bez nowej tabeli, kolumny, migracji ani trasy HTTP. Zapis wyników, kolejność rankingu i kontrakt pozostałych pól są bez zmian.

## Paczka eksportu turnieju JSON (#677)

Funkcja `_build_tournament_export_bundle` w `web_panel_read_api.py` agreguje w pojedynczej transakcji SQLite tylko-do-odczytu (`mode=ro`, `PRAGMA query_only = ON`) publiczne metadane turnieju, klasyfikację ligową (`league._league_standings`), macierz Head-to-Head (`tournament_statistics.read_statistics` z kompatybilnym odczytem dla starszych schematów bazy bez kolumny `games.tournament_id`) oraz wszystkie partie turnieju z PGN wzbogaconym o metadane AI (`tournament_statistics.enrich_pgn_with_metadata`). Po stronie klienta niezależny moduł `web/js/tournament-bundle.js` (zarejestrowany w `web_panel_assets.py`, ładowany przed `arena.js`) pasywnie obserwuje odczyty `GET /api/tournaments/<id>/view` i synchronizuje link pobierania paczki bez ingerencji w `arena.js`.


### Ograniczenie wykonawcze #638 — SECURITY HOLD

Opis wykonawczego smoke testu FEN powyżej dokumentuje historyczny kontrakt #664, nie aktywną funkcjonalność w kandydacie #638. Po walidacji wejścia funkcja `run_fen_smoke_test` bezwarunkowo odmawia wykonania (HTTP 409 `unavailable`), przed inicjalizacją delivery, przydziałem, rezerwacją lub sprzątaniem. Odczytowa diagnostyka gotowości pozostaje dostępna; brak nowej authority, automatycznego zwolnienia dzierżawy lub zmiany J2/STOP. Przywrócenie wykonania wymaga osobnego odbioru dokładnego selektora admission i niezależnej terminalności.

## Kliencki moduł klasyfikacji debiutów ECO i podsumowania zwrotów (#676)

Rozpoznawanie debiutów szachowych ECO (A00–E99, najdłuższe dopasowanie prefiksu ruchów UCI z obsługą fallbacku SAN w `classifyOpening`) oraz podsumowanie punktów zwrotnych/blunderów dla obu stron (`summarizeBlunders` korzystające z `window.ArenaEvalBar.computeAdvantageSeries` lub równoważnego lokalnego fallbacku oceny materiału) działają wyłącznie po stronie przeglądarki w module `web/js/eco-openings.js` ze stylami `web/css/eco-openings.css`. Pliki są ładowane w `index.html` przed `arena.js` i serwowane wyłącznie przez jawną allowlistę `web_panel_assets.py`, bez zmian backendu i bez modyfikacji stanu bazy danych.

## Kliencki odtwarzacz powtórek partii (#683)

Logika sterowania odtwarzaniem powtórek została wydzielona do samowystarczalnego modułu klienckiego `web/js/replay-player.js` (eksponującego `window.ArenaReplayPlayer` oraz `module.exports` z funkcjami `SPEED_OPTIONS`, `intervalMsForSpeed` i `createReplayController`) oraz arkusza `web/css/replay-player.css`, ładowanych w `index.html` przed `arena.js`. Po `DOMContentLoaded` moduł owija `window.renderGameExportPreview` bez modyfikacji `arena.js` ani backendu, rekonstruuje klatki FEN z metadanych ruchów lub zapisu PGN oraz wiąże cykl życia timera z kontenerem podglądu (automatyczne `destroy()` przy zamknięciu lub zmianie partii).

## Moduł skrótów szachownicy i szybkiego kopiowania FEN/PGN (#684)

Obsługa skrótów klawiszowych, obracania orientacji szachownicy (`toggleBoardFlip`), deterministycznego formatowania zapisu ruchów (`formatMovesAsPgn`) oraz detekcji edytowalnych kontrolek (`isEditableTarget`) została wydzielona do czysto klienckiego modułu `web/js/board-shortcuts.js` (eksponującego `window.ArenaBoardShortcuts` oraz `module.exports`) i arkusza `web/css/board-shortcuts.css`, zarejestrowanych w ścisłej allowliście `web_panel_assets.py`. Moduł działa wyłącznie po stronie przeglądarki, podpina się nieinwazyjnie do `window.draw` bez modyfikacji `arena.js` i bez zmian po stronie backendu ani bazy danych.

## Kliencki moduł narzędzi tabeli wyników (#685)

Filtrowanie, stabilne sortowanie oraz eksport tabeli wyników do formatu GFM Markdown zostały wydzielone do niezależnych zasobów statycznych `web/js/leaderboard-tools.js` (eksportującego czyste funkcje `filterRows`, `sortRows`, `escapeMarkdownCell` i `formatMarkdownTable` przez `module.exports` oraz `window.ArenaLeaderboardTools`) i `web/css/leaderboard-tools.css`, zarejestrowanych w ścisłej allowliście `web_panel_assets.py` i ładowanych w `index.html` przed `arena.js`. Moduł działa wyłącznie po stronie przeglądarki nad istniejącą tabelą `#tournament-standings` bez zmian w backendzie ani w `web/js/arena.js`, obserwując przebudowy tabeli wyłącznie przez `MutationObserver` i nie wykonując żadnych mutacji DOM w stanie domyślnym.

## Moduł `arena_graph_panel.py` (#709)

Dashboard grafu (AG-05) jest cienką warstwą odczytową nad modelem `AG03-MODEL-V1` budowanym offline przez `tools.arena_graph_model` na VPS. Moduł `arena_graph_panel.py` ładuje lokalną kopię pliku, sprawdza rozmiar (do 2 MiB), schemat i limity (4096 węzłów, 16384 krawędzi) i rzutuje dokument na stały zestaw pól, po czym `web_panel_read_api.py` zwraca go przez `GET /api/arena-graph/model`. Zależności: biblioteka standardowa i wspólny moduł `tools/arena_graph_title.py` (czyszczenie tytułów, #843, używany też przez inventory i model); brak sieci, procesów potomnych i tokenów. Przepływ danych pozostaje jednokierunkowy: GitHub → adapter na VPS → plik modelu → (ręczna kopia) → panel. Ostatnią warstwą jest przeglądarka: `web_panel_assets.send_html_file` dokłada do `graph.html` ścisłe CSP (`HTML_CSP`), więc nawet wrogi tekst etykiety z GitHuba nie może uruchomić skryptu (AG-06, #710).

## Historia aktualizacji Workerów (#375)

`remote_worker_update_events.py` utrzymuje tabelę `worker_update_events` w głównej SQLite (inicjalizacja przy starcie obok raportów wersji, przycinanie wygasłych wierszy w ograniczonych porcjach). Zapis wykonuje `worker_backend.py` w jednej transakcji `BEGIN IMMEDIATE` z uwierzytelnieniem tokenu w tym samym snapshot; odczyt panelu (`web_panel_read_api.py`) używa połączenia `mode=ro` i jednej transakcji `BEGIN`, łącząc zdarzenia z `worker_tokens`.

## Warstwa tokenów designu (#749)

Wygląd panelu ma jedną warstwę tokenów: `web/css/theme-tokens.css` (kolory dla trybu ciemnego i jasnego, kroje `--font-body`, `--font-display`, `--font-mono`, `@font-face` samohostowanych fontów OFL) ładowaną przed `arena.css` na stronach `index.html`, `remote_workers.html` i `graph.html`, oraz mały skrypt `web/js/theme.js`, który przed pierwszym malowaniem ustawia `html[data-theme]` z `localStorage`. Pozostałe arkusze modułów i SVG rysowane w `eval-bar.js` oraz `elo-history.js` odwołują się do tokenów przez `var(--…)`, więc kolejne etapy EPIC #756 (#750–#753) zmieniają układ, a nie kolory w wielu plikach. `arena-graph.css` zachowuje na razie własne zmienne i `prefers-color-scheme`; przejście na tokeny należy do #753.

Tabela `worker_labels` (worker_id, label, updated_at, updated_by) przechowuje nazwy wyświetlane Workerów obok tożsamości technicznej; moduły `worker_labels.py` (magazyn) i `worker_label_admin.py` (adapter HTTP) nie są importowane przez trasy maszynowe.

Pobieranie modelu z telefonu (#830): klasa `WorkerPreparationRequests` w `remote_worker_resource_reservations.py` obsługuje trasy maszynowe `resource-models`, `resource-request` i `resource-complete` (przez `remote_worker_phone_api.py`) oraz zwolnienie Admina; adapter HTTP panelu to `worker_preparation_admin.py`. Tabela `worker_resource_worker_reports` powstaje przy pierwszym zwolnieniu i jest oddzielona od `worker_resource_cleanup_evidence`.

Zgoda na pierwsze pobranie przy stanie `unknown` (#853): `WorkerPreparationProof` w `remote_worker_preparation_proof.py` rozszerza `WorkerPreparationRequests` o trasy `resource-challenge` i `resource-prove`. Tabela `worker_preparation_challenges` łączy zużyte wyzwanie z rezerwacją; czyta ją `proven_preparation` w `remote_worker_assignment.py`.

Rotacja tokena Workera (#691): `WorkerTokenStore.rotate` podmienia skrót tokenu istniejącego `worker_id` w jednej transakcji `BEGIN IMMEDIATE` i zapisuje receipt w `worker_credential_rotations`; trasa `/api/admin/worker-credentials/rotate` jest w tym samym module Admina co tworzenie.

Ukrywanie Workera (#691): `worker_labels.set_hidden` zapisuje id w tabeli `worker_hidden`, a trasa rejestru `/api/remote-workers/registry` odfiltrowuje takie id z listy `workers` i zwraca je w `hidden_workers`.

## Ikona karty przeglądarki przed bramką sesji (#809)

`server.py` w `do_GET`, zaraz po publicznym odczycie wydań Androida, wywołuje `web_panel_assets.send_public_icon`. Funkcja obsługuje wyłącznie trzy stałe ścieżki z allowlisty `PUBLIC_ICONS` (`/favicon.svg`, `/favicon.ico`, `/apple-touch-icon.png`, pliki w `web/icons/`); dla każdej innej ścieżki zwraca `False` i żądanie trafia jak dotąd do `web_panel_backend.py`. Dzięki temu ikona jest widoczna na stronie logowania, a granica sesji dla `/assets/*`, stron i `/api/*` się nie zmienia.

## Kliencki moduł analityki modeli (#834)

Podsumowanie stylu gry poszczególnych modeli (bilans kolorów, rozkład sposobów zakończenia i repertuar debiutów) zostało wydzielone do niezależnych zasobów `web/js/model-analytics.js` i `web/css/model-analytics.css`, zarejestrowanych w statycznej allowliście `web_panel_assets.py` i ładowanych w `index.html` przed `arena.js`. Moduł eksportuje czyste funkcje `classifyTermination`, `computeModelAnalytics` oraz `buildTerminationSvg` przez `module.exports` i `window.ArenaModelAnalytics`, wykorzystuje opcjonalnie `window.ArenaEcoOpenings.classifyOpening` (lub przekazany `options.classifyOpening`) do klasyfikacji top 3 debiutów i pasywnie przechwytuje wyłącznie odpowiedzi `GET /api/games` przez `response.clone()` — bez zmian w backendzie, bazie SQLite ani w `web/js/arena.js`.

## Kliencki moduł inspektora pozycji FEN / UCI (#833)

Walidacja 6 pól FEN (`parseAndValidateFen`), odtwarzanie kanonicznego zapisu (`buildNormalizedFen`) oraz inspekcja pozycji FEN i sekwencji ruchów UCI (`inspectPosition`, z delegacją do `window.ArenaEvalBar` i `window.ArenaEcoOpenings` oraz równoważnym lokalnym fallbackiem) zostały wydzielone do samowystarczalnego modułu `web/js/fen-sandbox.js` (eksportującego `SANDBOX_PRESETS`, `parseAndValidateFen`, `buildNormalizedFen` i `inspectPosition` przez `module.exports` i `window.ArenaFenSandbox`) oraz arkusza `web/css/fen-sandbox.css`. Pliki są ładowane w `index.html` przed `arena.js` i serwowane przez jawną allowlistę `web_panel_assets.py`, bez modyfikacji `web/js/arena.js`, backendu ani bazy danych.

## Kliencki moduł syntezowanych dźwięków ruchów (#835)

Synteza dźwięków ruchów szachowych została wydzielona do samowystarczalnego modułu klienckiego `web/js/sound-fx.js` (eksportującego `STORAGE_KEY`, `SOUND_PROFILES`, `classifyMoveSound` i `createSoundEngine` przez `module.exports` oraz `window.ArenaSoundFx`) i arkusza `web/css/sound-fx.css`, ładowanych w `index.html` przed `arena.js` i zarejestrowanych w dokładnej allowliście `web_panel_assets.py`. Moduł pasywnie obserwuje odczyty `GET /api/live` przez `response.clone()` bez modyfikacji `arena.js`, backendu ani schematu bazy danych, deduplikuje zdarzenia po tożsamości partii, liczbie ruchów i stanie zakończenia gry oraz pomija odtwarzanie na początkowej migawce po załadowaniu strony.

## Drabinka pucharowa potęg dwójki i niezmienniki (#836)

Poprawka w `league.next_draft_match` i `league.draft_champion` nie zmienia schematu SQLite ani tras HTTP: runda `round_no = 0` jest rezerwowana wyłącznie dla rzeczywistych meczów play-in przy niepotęgowej liczbie zakwalifikowanych (`n < size`), natomiast dla `n == size` (`2, 4, 8, ...`) drabinka rozpoczyna się od `round_no = 1` w kolejności `_seed_order(size)` i tylko zakończony finał z `round_no >= 1` wyznacza mistrza. Zestaw `tests/test_tournament_schedule_invariants.py` weryfikuje te niezmienniki razem z harmonogramem ligowym i rundą eksportu PGN przez `web_panel_read_api.py` i `tournament_statistics.py`.

## Transport zapisu przerwanej partii (#308)

`remote_worker_resume_transport.py` korzysta z istniejącego magazynu `worker_update_resume` i nie tworzy drugiej kopii zapisu. Własna tabela `worker_resume_authorizations` przechowuje najwyżej jedną rezerwację na Workera. Jest osobna, a nie dopisana kolumnami do `worker_update_resume`, dlatego starsza wersja serwera po rollbacku działa bez zmian i po prostu jej nie czyta. `worker_backend.py` waliduje żądanie i wysyła surowe bajty, a natywny `android_resume_checkpoint.rs` je sprawdza. Resume ACK i aktywację dzierżawy zapisuje `remote_worker_resume_ack.py` (#309, tabela `worker_resume_receipts`); odtworzenie silnika na telefonie pozostaje w #309.

## Odzyskiwanie stanu idle po czystym restarcie i adapter `worker_idle_recovery_admin.py` (#899)

Po czystym zatrzymaniu serwera HTTP (`SIGTERM`/`SIGINT`) `server.py` wywołuje `WorkerJobRegistry(DB).mark_clean_shutdown()`, utrwalając w `worker_clean_restart_recovery` jednorazowe bilety dla czysto bezczynnych workerów przed kolejnym startem i `recover_after_restart()`. Konsumpcję biletu realizuje wspólna funkcja `consume_clean_restart_recovery()` w `remote_worker_jobs.py`, używana przez `remote_worker_inference_delivery.py` i `remote_worker_resource_reservations.py`. Ręczny fallback dla Admina obsługuje moduł `worker_idle_recovery_admin.py` podpięty do bramki V2 w `web_panel_backend.py` i `arena_route_policy.py`.

## Widok zadania telefonu (`remote_worker_execution_view.py`, #359)

Wątek turnieju zapamiętuje w pamięci procesu, które zadanie wydał (turniej, para, Worker, `job_id`), a trasa `job-poll` — kiedy uwierzytelniony telefon je pobrał. Każdy odczyt `/api/live` buduje etap z istniejących tabel przydziału, lease, wyniku, dziennika wyników i STOP w jednym połączeniu `query_only`. Moduł nie dodaje tabel ani drugiego magazynu, nie przydziela zadań, nie potwierdza STOP i nie zwalnia lease. Braki i sprzeczności dają `UNKNOWN`. Pobranie zadania nie jest dowodem rozpoczęcia inferencji.

## Start czekający na telefony (`tournament_start_requests.py`)

Zgłoszenie gotowości telefonu jest ważne 30 s, więc start może czekać. Gdy preflight blokuje wyłącznie brak gotowego telefonu (`only_phones_missing`), panel proponuje czekanie i wysyła `/api/tournaments/start` z `wait_for_phones: true`. Prośba trafia do tabeli `tournament_start_requests`, a wątek serwera co 5 s wywołuje zwykłe `start_tournament` z tymi samymi kontrolami, najdłużej przez 20 minut. Każda inna odmowa kończy prośbę. Jednocześnie czeka najwyżej jedna. „Anuluj czekanie” (`/api/tournaments/stop`) ją cofa, a restart serwera unieważnia. Wymagany jest tylko telefon z modelem na ruchu (`phone_pair`: model na ruchu i jego przeciwnik, z checkpointu albo następnej pary). Drugi może być uśpiony lub zamknięty aż do swojego ruchu, a `phone_ready` przy zawodniku pokazuje jego stan. Gdy następna para nie jest jeszcze znana (runda pucharowa), wymagane są telefony wszystkich zawodników. Przed kolejną partią serwer nie czeka osobno, robi to dopiero dostawca ruchu. Opisuje to rozdział „Telefon milknie w trakcie partii”.

Tą samą drogą turniej uruchamia skrypt na serwerze: `scripts/claude_tournament_command.py --db ŚCIEŻKA start ID` (oraz `cancel` i `status` z powodem odmowy). Serwer przyjmuje prośby skryptu tylko z `ARENA_HOST_TOURNAMENT_START=1`, domyślnie je odrzuca. Granicą jest dostęp do serwera i bazy.

`stop ID` w tym samym skrypcie działa jak Stop w panelu, bez zmiennej środowiskowej. Skrypt zapisuje w bazie znak zatrzymania, a wątek serwera co 5 s go sprawdza i przerywa turniej, także gdy partia czeka na telefon (samo czekanie trwa do godziny). Zapisane ruchy zostają, a turniej nie wznawia się sam.

## Polecenia z panelu (`remote_worker_commands.py`)

Arena nie łączy się z telefonem. `worker_command_admin.py` zapisuje polecenie w `worker_remote_commands`, a telefon odbiera je własnym odpytywaniem. `worker_remote_control` przechowuje zgodę zgłoszoną przez telefon i czas ostatniego kontaktu. Na Workera przypada najwyżej jedno otwarte polecenie (częściowy indeks unikalny), a Stop zastępuje wcześniejsze. `worker_agent_access` przechowuje przełącznik Claude'a, a `worker_phone_models` listę modeli zgłoszoną przez telefon. Claude wysyła polecenia skryptem `scripts/claude_worker_command.py` uruchamianym na serwerze Areny, zawsze jako `claude`. Raport z pobierania może przyjść do 30 minut po odebraniu polecenia. Moduł nie zmienia `worker_job_safety`, rezerwacji, przydziałów ani zapisów partii.

`worker_push.py` wysyła przez Firebase Cloud Messaging (HTTP v1) powiadomienie, że polecenie czeka. Dzieje się to w osobnym wątku po zapisaniu polecenia, bez ponawiania. Powiadomienie niczego nie wykonuje: po dotknięciu otwiera się aplikacja, która odbiera polecenie zwykłym odpytaniem. Błąd Firebase nie wpływa na polecenie. Token telefonu jest w `worker_push_tokens`.

## Propozycje limitów telefonu (`worker_limit_proposals.py`)

Tabela `worker_limit_proposals` (#912) trzyma najwyżej jedną, ostatnią propozycję limitów na Workera; powstaje przy pierwszej propozycji. To sugestia dla człowieka przy telefonie: Arena nie zna limitów zapisanych na telefonie i nie używa propozycji przy przydziale zadań ani jako dowodu egzekwowania. Trasy Admina są w `worker_limit_admin.py`, a trasy telefonu w `remote_worker_phone_api.py`.

## Dziennik uśpienia telefonu (`remote_worker_sleep_diary.py`)

Tabela `worker_sleep_diary` łączy dwa niezależne źródła (#1083): `arena`, czyli przerwy od 45 s między pytaniami o polecenia zauważone przez serwer (z oznaczeniem, że Arena w tym czasie startowała), oraz `phone`, czyli wiersze przysłane przez aplikację. Wpisy służą wyłącznie do diagnozy skryptem `scripts/sleep_report.py`; nie wpływają na przydziały, gotowość ani dzierżawy. Limit: 30 dni i 6000 wierszy na Workera i źródło.

## Modele na telefonach (`worker_model_sync.py`)

Plik GGUF na telefonie jest nieużywany, gdy nie należy do turnieju w stanie `planned`, `running`, `stopped` albo `failed`, nie jest modelem, który telefon ostatnio zgłosił jako gotowy, i nie jest paczką Qwen4. Panel pokazuje dla takich plików „Usuń nieużywane”.

Z `ARENA_WORKER_MODEL_SYNC=1` (domyślnie wyłączone, wymaga też `ARENA_WORKER_REMOTE_COMMANDS=1`) turniej czekający na telefon sam go przygotowuje: `stop`, `download` (dla pliku obecnego na telefonie tylko sprawdza go i wybiera) i `start`, każde po potwierdzeniu poprzedniego, z aktorem `sync`. Gdy telefon zgłosi brak miejsca, najpierw znika największy nieużywany plik. Jeden model dostaje jeden telefon. Po trzech pobraniach tego samego modelu w godzinę serwer przestaje próbować. Telefon liczący ruch, zatrzymany z panelu przez człowieka albo z wyłączonym llama.cpp jest pomijany (#1112): nie zagra modelem GGUF, a silnik wybiera osoba przy telefonie. Starsza aplikacja nie zgłasza tego przełącznika, więc rozstrzyga silnik jej ostatniej gotowości: `nord` oznacza wyłączony llama.cpp. Zgoda „Pozwól sterować z panelu”, warunek Wi-Fi i blokada usuwania wczytanego modelu działają po stronie telefonu bez zmian. Kontrola przed startem przygotowuje telefony obu graczy najbliższej partii, a oczekiwanie na ruch tylko telefon gracza na ruchu. Telefonowi z modelem przeciwnika serwer nie zmienia wtedy modelu.

## Turniej rusza dalej po restarcie serwera (`tournament_auto_resume.py`)

Przy starcie `db_init` zapamiętuje w tabeli `tournament_auto_resume` turniej, który działał i ma checkpoint, zanim zmieni jego stan na `stopped`. Wątek startów wstawia wtedy prośbę z aktorem `restart`, ważną godzinę, i co 5 s wywołuje zwykłe `start_tournament`. Partia rusza od ostatniego zapisanego ruchu, a przerwany ruch jest liczony od nowa. Kolejny restart w czasie czekania ponawia prośbę i nie liczy się jako próba.

- „Zatrzymaj” i „Anuluj czekanie” wyłączają automatyczne wznowienie, także gdy restart nastąpi przed końcem zatrzymywania. Włącza je dopiero następny start.
- Ten sam checkpoint dostaje najwyżej 3 automatyczne starty. Nowy zapisany ruch zeruje licznik. Po trzeciej próbie, po godzinie czekania albo przy innej odmowie status na żywo podaje powód.
- Turniej bez checkpointu nie jest wznawiany (`failed`, `resume_blocked`).
- Gdy brakuje telefonu, serwer co najwyżej co 2 minuty wysyła zwykłe polecenie `start` telefonom, które w ostatniej dobie zgłaszały model z tego turnieju. Pomija te, których ostatnim poleceniem z panelu był Stop, oraz te bez zgody na sterowanie. Wymaga `ARENA_WORKER_REMOTE_COMMANDS=1`.

## Telefon milknie w trakcie partii (#1040)

Brak ruchu z telefonu nie jest wynikiem szachowym, więc nie kasuje partii. `ArenaPhonePoolProvider` działa w turnieju tak:

- Gdy żaden telefon z modelem na ruchu nie jest gotowy, partia czeka do godziny (etap `waiting_for_phones`). Checkpoint pozostaje bez zmian.
- Gdy ruch nie przyjdzie w 10 minut, ta sama pozycja jest wydawana ponownie jako nowe zadanie, najwyżej 3 razy na ruch. Telefon jest najpierw zwalniany (rozdział o odzyskiwaniu Workerów).
- Gdy to nie pomoże, turniej przechodzi w `stopped`, bez wpisu w `games` i bez rozstrzygania partii. „Wznów” rusza od ostatniego zapisanego ruchu.
- Serwer wysyła `start` telefonom z modelem na ruchu: od razu, gdy partia czeka na telefon, a gdy telefon ma zadanie, po 2 minutach bez odpowiedzi. Obowiązują te same ograniczenia co po restarcie. Aplikacja, która już odbiera zadania, ignoruje to polecenie.

Błąd silnika na serwerze nadal kończy partię jak dotąd.
