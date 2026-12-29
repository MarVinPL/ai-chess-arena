# API i protokoły

Status: dokumentacja robocza, zweryfikowana względem analizowanego kodu i testów; końcowy odbiór pozostaje w #498. Nie potwierdza wdrożenia ani fizycznego E2E.

Zakres: kontrakty, wersjonowanie, przydziały, checkpointy, obsługa błędów i odzyskiwanie.

## Parametr odczytywany z kodu

<!-- BEGIN generated: remote-worker-message-limit -->

Limit rozmiaru reprezentacji komunikatu w walidatorze protokołu: **16384 bajtów**.

<!-- END generated: remote-worker-message-limit -->

To parametr walidatora, a nie deklaracja limitu transportu HTTP ani potwierdzenie fizycznego odbioru.

## Kontrakt zadania i wyniku

Walidator `validate_job` akceptuje komunikat o dokładnym zestawie pól. Podstawowe dane to wersja, identyfikator zadania, FEN, SHA-256 modelu, budżet tokenów i timeout. Kolejne wersje rozszerzają kontrakt:

| Wersja zadania | Dodatkowe wymagania |
| --- | --- |
| 1 | Pola podstawowe |
| 2 | Kompletna, posortowana lista legalnych ruchów UCI |
| 3 | Jak v2 oraz wariant gry |
| 4 | Jak v3 oraz token dzierżawy (fencing) |
| 5 | Jak v4 oraz `engine_id` (`llama.cpp` albo `nord`, #869) |

`validate_result` porównuje pozycję i wariant z przydziałem, identyfikator zadania i legalność UCI. Dla zadania v4 i v5 wymagany jest wynik v2 z pasującym fencing tokenem; dla wcześniejszych wersji wynik v1. Nieznane pola lub niepoprawne typy są odrzucane. To kontrakt walidatora, a nie deklaracja, które wersje są włączone w aktualnym wdrożeniu.

## Granica transportu i odzyskiwanie

`handle_phone_request` obsługuje rozpoznane trasy Workera po sprawdzeniu osobnej flagi przez wywołującego. Wymaga określonych pól i waliduje nonce; błędna struktura jest odrzucana. Walidator HTTP czyta jeden obiekt JSON UTF-8 i odrzuca niejednoznaczne ramowanie. Zadania STOP i recovery nie są równoznaczne z dowodem zakończenia fizycznego procesu; weryfikacja checkpointu i ścieżek odzyskiwania pozostaje częścią odbioru.

Silnik w gotowości (#869): `/ready` przyjmuje opcjonalne `engine_id` tylko razem z `protocol_version = 5`. Gotowość v2–v4 oznacza wyłącznie llama.cpp. Arena przydziela zadanie tylko telefonowi, który zgłosił ten sam model i ten sam silnik; niezgodny silnik oznacza odmowę, bez przejścia na inny silnik. Telefon zgłaszający v5 z llama.cpp nadal dostaje zadania v4 z llama.cpp. Żaden kod Areny nie tworzy jeszcze zadań v5; to kolejne etapy #869.

Nie publikujemy wartości tokenów, konfiguracji połączeń ani danych sesji.

Źródła i testy: [remote_worker_protocol.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_protocol.py), [remote_worker_phone_api.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_phone_api.py), [remote_worker_http_validation.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_http_validation.py), [tests/test_remote_worker_protocol.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_remote_worker_protocol.py), [tests/test_remote_worker_phone_atomic_checkpoint_http.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_remote_worker_phone_atomic_checkpoint_http.py).

## Nadzorowana inferencja Android v4

Kontrakt pozostaje wyłączony domyślnie. Worker oferuje dokładny przydział i dzierżawę przez `native-stop-handoff`; niezależny obserwator podpisuje rejestrację, wynik lub potwierdzenie śmierci izolowanego executora. `native-stop-handoff-status` zwraca uwierzytelniony, związany z nonce stan pending, registered lub terminated dla konkretnego job i skrótu dzierżawy. Sam status nie zatwierdza ruchu, nie zwalnia dzierżawy Areny i nie zezwala na instalację. STOP wymaga dowodu obserwatora, trwałego raportu Workera i transakcji checkpointu Areny. Osobny podpisany `stop_claim` obsługuje STOP po ofercie, ale przed rejestracją wykonawcy; nie zezwala na załadowanie modelu.

## Macierz routingu (#314)

Macierz audytowa obejmuje 80 pozycji WWW (44 GET i 36 POST), 27 maszynowych POST (24 dotychczasowe, 2 telemetrii #396 i 1 historii aktualizacji #375), jeden podpisany POST obserwatora STOP i jeden GET informacyjnego feedu wydań. Wzorce dynamiczne liczone są jednokrotnie. Dodatkowo cztery POST loopback i 16 pozycji izolowanego sandboxa (1 GET, 15 POST) dają 129 pozycji na trzech granicach nasłuchu; część tras sandboxa powtarza publiczne wzorce. Odrębne 56 zasobów statycznych jest podzbiorem reguły GET WWW. Dotychczasowe URI, metody, odpowiedzi, kolejność dopasowania, flagi i kontrakty danych zachowano. GET metrics, registry, versions i update-history wymagają sesji WWW mimo wspólnego prefiksu nazw. Nieznane POST nie wykonują operacji maszynowych; zachowana jest dotychczasowa ścieżka odrzucenia. Testy macierzy w `tests/test_issue_314_web_panel_backend.py`, `tests/test_issue_314_worker_backend.py` i `tests/test_issue_314_listener_matrix.py` kontrolują kompletność granic i odrzucenia; nie oznaczają sprawdzenia wszystkich możliwych poprawnych stanów biznesowych.

## Transport telemetrii v1 (#396)

Dwa dokładne POST w Worker API: `/api/remote-workers/telemetry-consent` i `/api/remote-workers/telemetry-report`. Wspólne pola: `schema_version=1`, `worker_id`, `token`, `nonce` (32 małe cyfry hex). Akcja read nie zmienia zgody; enable wymaga `expected_epoch`, disable również `purge` (bool). Porównanie epoki CAS obowiązuje także przy powtórzeniu stanu. Raport wymaga `consent_epoch`, `stream_kind`, `sequence`, `sample_id`, `observed_at_ms`, `payload`. Odpowiedź 200 koreluje schemat, Worker ID i nonce, dodatkowo epokę oraz tożsamość raportu i pierwotny czas przyjęcia. Limity: parser 2048 B, kanoniczny payload 1400 B, 12 żądań/min na tożsamość dla każdej trasy. 401 oznacza brak autoryzacji, 403 brak bieżącej zgody dla raportu, 409 konflikt/replay, 503 błąd SQLite; pozostałe błędy zgodnie z parserem i limiterem. Nie dodano tras do loopback/sandbox ani zmieniono dotychczasowych limitów. Szczegóły: [telemetria](workery-telemetria.md#transport-i-zgoda-396).

## Autoryzacja transakcyjna G3A (#467)

G3A (#467): sieciowe job-poll i job-result wymagają autoryzacji maszynowej w tej samej transakcji co właściwy odczyt lub zapis. Osobne zaufane metody wewnętrzne nie zastępują autoryzacji HTTP. Brak zmiany formatu protokołu i schematu danych.

## Odczyt stanu wznowienia (#463 A4)

Istniejący POST `/api/remote-workers/update-resume-status` przyjmuje worker_id, token i nonce. Po kontroli HTTP ponownie uwierzytelnia token w tym samym snapshot SQLite co odczyt checkpointu, zadania, ACK i hold. Utrata autoryzacji daje 401. Odpowiedź nie zawiera sekretu hold, request_id ani bajtów checkpointu i zawsze ma resume_available=false. Nie jest zgodą na instalację ani nową dzierżawą.

## Warianty przerwanej aktualizacji (#463, 4B2)

Istniejące POST update-resume-status i update-reserve zachowują dotychczasowe formaty i limity. Ścisłe warianty mode=interrupted-offer (odczyt dokładnego STOP/ACK), interrupted-reserve (finalizacja B1) i interrupted-check (wyłącznie istniejące potwierdzenie, nigdy nowa rezerwacja) korzystają z tych samych uwierzytelnienia, nonce, parsera i rate policy. Origin musi odpowiadać kanonicznemu, skonfigurowanemu ARENA_AUTH_ORIGIN; Host i forwarding nie są dowodem. Odpowiedź nie zwraca tokenu hold ani bajtów checkpointu, install_allowed=false i resume_available=false. Ścieżka pozostaje wyłączona w kodzie; wymaga też istniejących bramek Worker API i STOP observer. Brak nowych tras lub listenera.

`update-release` z tokenem, który nie odpowiada żadnej rezerwacji Workera, trwale go wycofuje i zwraca zwykłe potwierdzenie (#464). Gdy Worker ma rezerwację z innym tokenem, odpowiedź to nadal 409. Szczegóły: [workery-wspolne.md](workery-wspolne.md).

## Rekomendacje Workerów — kontrakt wewnętrzny (#400)

Rekomendacje nie mają odrębnej trasy HTTP. Polityka v2 przyjmuje dowody wybranej już pary i bieżącej konfiguracji, zgody oraz poświadczenia z tego samego odczytu. Zwraca stan, przyczyny, ranking, czas oceny i górną granicę ważności. Ten wynik nie przyznaje prawa do zadania. Adapter migawki jest wewnętrzny; integracja konsumentów WWW pozostaje oddzielna (#353/#359).

## Migawka rekomendacji koordynatora (#400)

Wewnętrzne `read_coordinator_recommendations` przyjmuje zaufany selektor: turniej, parę, stronę, model, wersję, decyzję admission, zakres, konfigurację i wersję protokołu. Nie jest endpointem HTTP ani poleceniem dla Workera. Zwraca identyfikator pary o aktualnym priorytecie, wynik kontroli kolejki i admission oraz ranking dla wybranej strony; nie ujawnia tokenu ani jego skrótu. Nie wybiera wykonawcy i nie daje uprawnienia do rozpoczęcia partii. Brak lub błąd dowodów oznacza niepotwierdzoną rekomendację lub odrzucenie wyliczenia. Integracja konsumentów WWW #353/#359 jest oddzielna.

## Bramka START nadzorcy IPC i recheck dzierżaw (#584)

Handlery IPC nadzorcy (`runtime_supervisor_handlers.py`, `runtime_supervisor_ipc.py`) wymagają potwierdzonego zakończenia recovery przed obsługą `START` oraz ponownie weryfikują oczekujące dzierżawy. Kontrakt źródłowy; nie aktywuje wdrożenia ani nowych uprawnień na VPS.

## Rozszerzenie `/api/remote-workers/registry` (#649)

Endpoint `/api/remote-workers/registry` w `web_panel_read_api.py` wywołuje `registry_snapshot(DB, include_details=True)`, zachowując wszystkie dotychczasowe pola każdego Workera i dodając wstecznie kompatybilne pola: `loaded_model`, `readiness` (`eligible`, `status`, `reasons`), `active_job`, `recent_jobs` oraz `tokens_per_second`. Pole `last_signal_at` to czas najnowszego uwierzytelnionego kontaktu (heartbeat, `ready` lub `command-poll`); z niego wynika `presence`, a `heartbeat_at` pozostaje czasem samego heartbeat. Wszystkie wartości mają charakter wyłącznie obserwacyjny i nie uczestniczą w autoryzacji ani przydziale zadań.

## Tabela krzyżowa Head-to-Head i eksport PGN z metadanymi AI (#648)

- `GET /api/tournaments/<id>/statistics?stage=league|draft` zachowuje dotychczasowe pola (`players`, `calendar_game_seconds`) i rozszerza odpowiedź o sekcję `head_to_head` (`models`, `matrix`) z bilansem W/D/L między parami modeli oraz polami per model: `move_count`, `illegal_attempts`, `total_attempts`, `illegal_move_rate` i `avg_move_seconds`.
- `GET /api/games/<id>/pgn` (oraz `GET /api/export/pgn?metadata=1`, przy zachowaniu surowego eksportu domyślnego `/api/export/pgn`) zwraca PGN wzbogacony o nagłówki metadanych AI (`WhiteModel`, `BlackModel`, `GameId`, `TournamentId`, `WhiteWorker`, `BlackWorker`, `WhiteRuntime`, `BlackRuntime`, `WhiteAvgMoveSeconds`, `BlackAvgMoveSeconds`, `WhiteIllegalAttempts`, `BlackIllegalAttempts`, `AvgMoveSeconds`, `IllegalAttempts`, `AdjudicationStatus`) i komentarze per ruch (czas ruchu, liczba retry, identyfikator workera, interwencja arbitra). Parametr `?download=1` ustawia `Content-Disposition: attachment` przy zachowaniu domyślnego `inline`.
- `GET /api/games` oraz `GET /api/games/<id>` udostępniają dodatkowo `pgn_url`, `lichess_url` (oraz `pgn_with_metadata` w widoku pojedynczej partii) bez dodawania nowych ścieżek w zamrożonym inwentarzu tras panelu.

## Zasoby statyczne trybu Stream / Kiosk (#653)

Allowlista statyczna `web_panel_assets.py` została rozszerzona o dwa jawnie wymienione zasoby: `GET /assets/kiosk-mode.css` (`text/css; charset=utf-8`) oraz `GET /assets/kiosk-mode.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Zamrożony inwentarz tras HTTP i API pozostaje bez zmian.

## Zasoby statyczne paska oceny materiałowej (#654)

Allowlista statycznych zasobów panelu w `web_panel_assets.py` została rozszerzona o dwa jawne wpisy chronione bramką sesji WWW: `/assets/eval-bar.css` (`text/css; charset=utf-8`) oraz `/assets/eval-bar.js` (`text/javascript; charset=utf-8`). Zamrożony inwentarz tras `/api/*` pozostaje bez zmian.

## Zasoby statyczne widoku Multi-board (#660)

Allowlista statyczna `web_panel_assets.py` została rozszerzona o dwa jawnie wymienione zasoby: `GET /assets/multi-board.css` (`text/css; charset=utf-8`) oraz `GET /assets/multi-board.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Moduł korzysta wyłącznie z istniejących odczytowych endpointów `GET /api/live` oraz `GET /api/games`; zamrożony inwentarz tras HTTP i API pozostaje bez zmian.

## Zasoby statyczne alertów operacyjnych panelu (#659)

Allowlista statyczna `web_panel_assets.py` została rozszerzona o dwa jawnie wymienione zasoby: `GET /assets/panel-alerts.css` (`text/css; charset=utf-8`) oraz `GET /assets/panel-alerts.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Moduł alertów działa pasywnie po stronie klienta na bazie istniejących odczytów `/api/live`, `/api/remote-workers/registry` i `/api/tournaments`, bez nowych tras HTTP i bez zmian w kontraktach API.

## Zasoby statyczne powiadomień przeglądarki (#915)

Allowlista obejmuje `GET /assets/panel-notify.js` i `GET /assets/panel-notify-sw.js` (service worker o zasięgu `/assets/`), oba za bramką sesji. Nie ma nowych tras API. Przy włączonych powiadomieniach ukryta karta panelu odczytuje istniejące `GET /api/remote-workers/registry` co 30 sekund.

## Telemetria per ruch w `/api/live` i `/api/games/<id>` oraz zasoby statyczne (#658)

- `GET /api/live` i `GET /api/games/<id>` zachowują w 100% dotychczasowy kontrakt pól i opcjonalnie dołączają znormalizowaną, tylko-do-odczytu listę `move_telemetry` (per półruch: `ply`, `san`, `uci`, `color`, `model`, `worker`, `seconds`, `response_ms`, `illegal_attempts`, `total_attempts`, `tokens_per_second`, `fallback_reason`, `arbiter_intervention`, `model_proposed_uci`). Dla historycznych rekordów bez pełnego `inference_metadata_json` lista bezpiecznie uzupełnia zapis SAN z PGN oraz czasy z `move_times_json` (jeśli kolumna istnieje), pozostawiając brakujące pola jako `null`.
- Allowlista statyczna `web_panel_assets.py` została rozszerzona o jawnie wymienione zasoby `GET /assets/move-telemetry.css` (`text/css; charset=utf-8`) i `GET /assets/move-telemetry.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Zamrożony inwentarz tras HTTP i API pozostaje bez zmian.

## Zadanie telefonu w `/api/live` (#359)

`GET /api/live` dołącza pole `remote_execution`: `null` albo widok zadania, na które czeka bieżąca para. Pola: `tournament_id`, `pairing_id`, `worker_id`, `job_id`, `state` (`ASSIGNED`, `DELIVERED`, `RESULT_RECEIVED`, `CHECKPOINT_COMMITTED`, `EXPIRED`, `UNKNOWN`), `stop_state` (`null`, `STOP_REQUESTED`, `STOP_ACKNOWLEDGED`, `PAUSED`), `arena_waiting`, `presence`, `committed_ply` oraz czasy `assigned_at`, `delivered_at`, `result_at`, `committed_at`, `deadline_at`, `last_signal_at`, `observed_at` (sekundy Unix lub `null`). Odpowiedź nie zawiera lease ani tokenu. `executor` ma wartość `remote`, gdy partię gra telefon, a `remote_worker_status` wartość `observed`, gdy widok zadania istnieje. `dispatch_queue` turnieju przekazuje ten sam `executor` dla aktywnej pary. Trasa, uprawnienia i protokół Workera bez zmian.

## Wewnętrzny kontrakt admission przydziału (#638)

W zakresie źródłowym #638 `assign_from_arena` wymaga od zaufanego koordynatora osobnego selektora `model_id`, `version_id`, `decision_id` i `scope=PURE_AI`. Nie jest to rozszerzenie koperty Worker API v1–v4 ani nowa trasa HTTP. Istniejący job-poll ponownie sprawdza zapisaną tożsamość admission; brak, zmiana lub błąd dowodu blokuje wydanie zadania. Odczyt źródła przypisanego modelu nie może zastąpić decyzji inną decyzją dla tego samego digestu. Przyjęcie wyniku i jego finalizacja pozostają odrębnymi operacjami; o szczegółach mówi [backend inferencji](workery-inferencja.md). Status wdrożenia i migracji nie jest potwierdzony.

## Jednoklikowy smoke test FEN dla Remote Workera (#664)

Dodano chroniony endpoint panelu `POST /api/remote-workers/smoke-test` (w `web_panel_write_api.py`, z logiką w `remote_worker_smoke_test.py`) przyjmujący JSON `{worker_id, fen?, timeout_s?}`. Żądanie wymaga aktywnej sesji przeglądarki (`401` bez sesji) i zgodnego nagłówka `Origin` (`403` przy niezgodności), waliduje `worker_id`, poprawność oraz nieterminalność `fen` przez `chess.Board(fen)` i ogranicza `timeout_s` do zakresu `0.5–15.0 s` (`400` dla błędnych danych). Przydział i odbiór odbywają się wyłącznie przez `WorkerInferenceDelivery` (`409` fail-closed dla workera offline, zajętego, wstrzymanego, zablokowanego lub bez gotowego modelu), a wynik JSON `{ok, worker_id, fen, uci, legal, latency_ms, model_sha256, status, error}` obejmuje weryfikację legalności ruchu UCI i natychmiastowe sprzątanie zadania testowego.

## Zasoby statyczne wykresu historii Elo i porównywarki 1-na-1 (#675)

Allowlista statyczna `web_panel_assets.py` została rozszerzona o dwa jawnie wymienione zasoby: `GET /assets/elo-history.css` (`text/css; charset=utf-8`) oraz `GET /assets/elo-history.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Moduł działa wyłącznie po stronie klienta na bazie istniejącego odczytowego endpointu `GET /api/games`; zamrożony inwentarz tras HTTP i kontrakty `/api/*` pozostają bez zmian.

## Eksport pełnej paczki turnieju JSON (#677)

- Dodano odczytowy endpoint `GET /api/tournaments/<id>/bundle` w `web_panel_read_api.py` (dopasowywany ścisłym wyrażeniem regularnym `/api/tournaments/[1-9][0-9]{0,17}/bundle`, wyłącznie za bramką sesji przeglądarki panelu WWW).
- Endpoint otwiera bazę SQLite w trybie tylko-do-odczytu (`mode=ro`, `PRAGMA query_only = ON`) i zwraca `200 OK` z nagłówkami `Content-Type: application/json; charset=utf-8`, `Content-Disposition: attachment; filename="tournament-<id>-bundle.json"`, `Cache-Control: no-store` oraz `X-Content-Type-Options: nosniff`.
- Struktura JSON obejmuje `schema_version` (`1`), `exported_at` (UTC ISO-8601), `tournament` (wyłącznie dozwolone publiczne metadane turnieju), `standings`, `h2h_matrix` (z reużyciem logiki H2H z #648 oraz bezpiecznym fallbackiem dla starszych schematów bez `games.tournament_id` wykrywanym przez `PRAGMA table_info(games)`) oraz `games` (w tym `id`, `white_model`, `black_model`, `result`, `moves_count`, statystyki partii i pełny `pgn` wzbogacony o metadane AI). Dla nieistniejącego lub niepoprawnego identyfikatora turnieju zwraca `404`, bez sesji `401`.
- Allowlista statyczna `web_panel_assets.py` została rozszerzona o `GET /assets/tournament-bundle.js` (`text/javascript; charset=utf-8`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`).


### Ograniczenie wykonawcze #638 — SECURITY HOLD

Opis wykonawczego smoke testu FEN powyżej dokumentuje historyczny kontrakt #664, nie aktywną funkcjonalność w kandydacie #638. Po walidacji wejścia funkcja `run_fen_smoke_test` bezwarunkowo odmawia wykonania (HTTP 409 `unavailable`), przed inicjalizacją delivery, przydziałem, rezerwacją lub sprzątaniem. Odczytowa diagnostyka gotowości pozostaje dostępna; brak nowej authority, automatycznego zwolnienia dzierżawy lub zmiany J2/STOP. Przywrócenie wykonania wymaga osobnego odbioru dokładnego selektora admission i niezależnej terminalności.

## Zasoby statyczne klasyfikacji debiutów ECO i podsumowania zwrotów (#676)

Allowlista statycznych zasobów panelu w `web_panel_assets.py` została rozszerzona o dwa jawne wpisy chronione bramką sesji WWW: `/assets/eco-openings.css` (`text/css; charset=utf-8`) oraz `/assets/eco-openings.js` (`text/javascript; charset=utf-8`). Zamrożony inwentarz tras `/api/*` pozostaje bez zmian.

## Zasoby statyczne odtwarzacza powtórek partii (#683)

Allowlista statyczna `web_panel_assets.py` została rozszerzona o dwa jawnie wymienione zasoby: `GET /assets/replay-player.css` (`text/css; charset=utf-8`) oraz `GET /assets/replay-player.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Moduł działa wyłącznie po stronie przeglądarki na danych przekazywanych do `renderGameExportPreview`, bez dodawania nowych endpointów ani zmian w zamrożonym inwentarzu `/api/*`.

## Zasoby statyczne skrótów szachownicy (#684)

Allowlista statyczna `web_panel_assets.py` została rozszerzona o dwa jawnie wymienione zasoby: `GET /assets/board-shortcuts.css` (`text/css; charset=utf-8`) oraz `GET /assets/board-shortcuts.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Moduł działa wyłącznie lokalnie w przeglądarce; zamrożony inwentarz tras HTTP i API pozostaje bez zmian.

## Zasoby statyczne narzędzi tabeli wyników (#685)

Allowlista statyczna `web_panel_assets.py` została rozszerzona o dwa jawnie wymienione zasoby: `GET /assets/leaderboard-tools.css` (`text/css; charset=utf-8`) oraz `GET /assets/leaderboard-tools.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu WWW z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Moduł działa całkowicie po stronie klienta i nie dodaje nowych tras HTTP ani zmian w zamrożonym inwentarzu `/api/*`.

## Odczytowy endpoint modelu grafu `GET /api/arena-graph/model` (#709)

Endpoint w `web_panel_read_api.py` leży za bramką sesji przeglądarki (`401` bez sesji) i zwraca zawsze `200` z obiektem `{"state": "OK" | "EMPTY" | "INVALID", ...}`. `EMPTY` oznacza brak pliku modelu, `INVALID` niesie stały kod przyczyny (`SCHEMA_MISMATCH`, `TOO_LARGE`, `NOT_JSON`, `LIMIT`, `DUPLICATE_NODE`, `DANGLING_EDGE` itd.), a `OK` zawiera `sha256` pliku i rzutowany `model` (schemat `AG03-MODEL-V1`). Węzeł może mieć opcjonalne pole `title` (#843, do 256 znaków, oczyszczone); w plikach modelu sprzed #843 pola nie ma i odpowiedź pozostaje poprawna, a `title` innego typu niż tekst daje `INVALID` z kodem `INVALID_TITLE`. Panel nie wywołuje GitHuba i nie ma tokenu: czyta lokalną kopię `ag03-model-complete.json` (domyślnie `<katalog bazy>/arena-graph/ag03-model-complete.json`, nadpisywana zmienną `ARENA_GRAPH_MODEL_FILE`). Allowlista `web_panel_assets.py` obejmuje `GET /assets/arena-graph.css` i `GET /assets/arena-graph.js`; strona `GET /graph` serwuje `graph.html` z nagłówkiem `Content-Security-Policy` (stała `GRAPH_CSP` w `web_panel_assets.py`, AG-06 #710: tylko zasoby i `fetch` z tego samego źródła, bez skryptów inline i osadzania w ramkach). Brak zapisów: żaden endpoint POST nie dotyczy grafu.

### Administracja poświadczeniami Workera (#691, nieaktywna)

W ścieżce RBAC V2 (domyślnie wyłączonej; dodatkowo `ARENA_WORKER_CREDENTIAL_ADMIN=1`) istnieją dwie trasy tylko dla roli Admin: `POST /api/admin/worker-credentials/create` (pola `operation_id`, `worker_id`, `ttl_seconds`, `confirm_worker_id`, `step_up_password`; 201 z jednorazowym `token`, 200 przy powtórzeniu bez tokenu; kody 400/401/403/409/503) oraz `GET /api/admin/worker-credentials/operation?operation_id=…` (status historyczny z receipt). Szczegóły i granice bezpieczeństwa: rozdział Bezpieczeństwo.

Tylko dla roli Admin w ścieżce RBAC V2 i przy `ARENA_WORKER_UPDATE_WINDOW_ADMIN=1`: `POST /api/admin/worker-update-window/open` (pola `worker_id`, `confirm_worker_id`, `step_up_password`). 200 zwraca `opened`, `worker_id`, `expires_at`, `window_seconds` (30) i `install_allowed=false`; 400 `invalid`, 401 `unauthorized`, 403, 409 `not_idle` (zadanie, dzierżawa, rezerwacja, pauza, wznowienie, konserwacja, hold, fence, niezastosowany wynik albo nieaktywny token), 503 `disabled`/`unavailable`. Trasa zapisuje wyłącznie świeży dowód bezczynności, taki sam jak po zatwierdzonym wyniku zadania; nie tworzy rezerwacji i nie zezwala na instalację.
### Ukrywanie Workera na liście (#691)

`POST /api/admin/worker-labels/hide` (Admin, RBAC V2, Origin i CSRF, bez hasła) ukrywa lub pokazuje istniejącego Workera na liście: ciało dokładnie `{worker_id, hidden}` (`hidden` to boolean). To czysto kosmetyczny, odwracalny znacznik w tabeli `worker_hidden` (tworzonej przy pierwszym użyciu): token, heartbeat i zadania nie są ruszane. `GET /api/remote-workers/registry` pomija wtedy Workera w `workers` i podaje jego id w `hidden_workers`. 400 przy złym ciele, 404 `unknown_worker`.

`POST /api/admin/worker-preparation/release` (#830; Admin, RBAC V2, Origin i CSRF, bez hasła) zwalnia **wygasłą** rezerwację pobierania GGUF (`prepare_gguf`), której telefon nie zgłosił. Ciało dokładnie `{worker_id, confirm_worker_id}` (identyczne). 200 zwraca `ok`, `state=released`, `outcome=admin_released` i `reservation_id`; 400 `invalid`, 409 `not_expired` (rezerwacja jeszcze trwa), `no_reservation` albo `conflict` (inny otwarty stan Workera), 503 `unavailable`. Zwolnienie trafia do `worker_resource_worker_reports` z autorem `admin:<login>`.

Trasy maszynowe telefonu dla pobierania modelu (#830, wariant A; token Workera + `nonce`, za `ARENA_PHONE_WORKER_API_ENABLED=1`):
- `POST /api/remote-workers/resource-models` (`worker_id`, `token`, `nonce`): lista do 20 modeli z aktualnym admission (#460), zakres `PURE_AI`, jeden plik GGUF bez draftu, rozmiar ≤ 16 GiB, czyli limit pamięci modeli telefonu (`max_size_bytes`, #905); czy model zmieści się w RAM, sprawdza telefon. Pola: `model_id`, `version_id`, `name`, `source_path`, `sha256`, `size_bytes`, `license`.
- `POST /api/remote-workers/resource-request` (`+ model_id`, `version_id`, liczby całkowite): telefon prosi o rezerwację `prepare_gguf` na 900 s. Wymaga stanu `idle_confirmed` bez zadania (lub pierwszej rejestracji) i braku innych blokad; zapytanie odświeża obecność jak `ready`/heartbeat, a istniejące `reserve(...)` ponownie sprawdza token, blokady i admission. Odpowiedź jak `resource-poll` (`state=resource_reserved`).
- `POST /api/remote-workers/resource-complete` (`+ reservation_id`, `outcome` = `prepared`|`failed`, `sha256`, `size_bytes`; przy `failed` oba `null`): ten sam token co przy rezerwacji; przy `prepared` skrót i rozmiar muszą równać się artefaktowi rezerwacji. Zwraca `state=released`. Konflikt lub niezgodność: 409.
- `POST /api/remote-workers/resource-challenge` (`+ origin`, `model_id`, `version_id`; #853): jednorazowe wyzwanie ważne 60 s dla telefonu w stanie `unknown` bez zadania. Zwraca `state=preparation_challenge`, `challenge_id`, `ttl_seconds`. `origin` musi równać się `ARENA_AUTH_ORIGIN` (inaczej 400). Każda blokada, nierozliczona praca albo inny stan niż `unknown`: 409.
- `POST /api/remote-workers/resource-prove` (`+ origin`, `model_id`, `version_id`, `challenge_id`, `observation`; #853): odpowiedź telefonu. `observation` to dokładnie `schema_version=1` oraz `local_operation_exclusive`, `native_cleanup_certain`, `supervisor_clear`, `stop_outbox_empty`, `update_hold_absent`, `install_journal_absent`, wszystkie `true`. Arena ponownie sprawdza swoje dane i w tej samej transakcji zużywa wyzwanie oraz tworzy rezerwację `prepare_gguf` na 900 s. Odpowiedź jak `resource-poll`; odmowa: 409 bez zużycia wyzwania.

### Rotacja tokena Workera (#691)

`POST /api/admin/worker-credentials/rotate` (Admin, RBAC V2, dodatkowo `ARENA_WORKER_CREDENTIAL_ADMIN=1` i osobna flaga `ARENA_WORKER_CREDENTIAL_ROTATE=1`, domyślnie wyłączona) wydaje nowy token dla istniejącego `worker_id`. Ciało dokładnie jak przy tworzeniu (`operation_id`, `worker_id`, `ttl_seconds`, `confirm_worker_id`, `step_up_password`). Odpowiedzi: 201 z tokenem (raz), 200 bez tokenu dla powtórzenia tej samej operacji, 400, 401, 404 `unknown_worker`, 409 `operation_conflict`, 503. Poprzedni token przestaje działać natychmiast, zgoda na telemetrię jest unieważniana jak przy wydaniu tokenu. Unieważnianie bez nowego tokenu (REVOKE) nadal nie ma trasy.

### Nazwa wyświetlana Workera (#691)

`POST /api/admin/worker-labels/set` (rola Admin, Origin i CSRF jak inne zapisy V2, tylko po włączeniu V2) przyjmuje dokładnie `{"worker_id": "...", "label": "..."}`: etykieta ma do 40 drukowalnych znaków (NFC, przycięta), pusta usuwa nazwę. Odpowiedzi: 200 `{"ok": true, "worker_id", "label"}`, 400 `invalid`, 404 `unknown_worker` (identyfikator musi mieć token). Nazwa trafia do tabeli `worker_labels` (tworzonej przy pierwszym zapisie) i jest dodawana jako `label` do workerów w `GET /api/remote-workers/registry`; nigdy nie służy do autoryzacji, kluczem pozostaje `worker_id`.

Sam Worker może zmienić własną nazwę wyświetlaną przez `POST /internal/remote-worker/label` (kanał ingestu Workera, ciało dokładnie `{worker_id, token, label}`): ważny token tego Workera jest jedynym uwierzytelnieniem, zły token lub nadmiarowe pola dają 401, nieprawidłowa nazwa 400, sukces 202. Zmienia tylko etykietę tego jednego `worker_id`; aplikacja Worker nie wywołuje jeszcze tej trasy (brak builda APK).

## Historia aktualizacji Workera (#375)

`POST /api/remote-workers/update-event` przyjmuje jedno zdarzenie `WorkerUpdateEvent` (schema 1) z poświadczeniem Workera i świeżym `nonce` (32 znaki hex). Pola zdarzenia: `schema_version`, `event_id`, `operation_id`, `phase`, `previous_version_code`, `target_version_code`, `release_identity`, `channel`, `outcome`, `reason_code`, `evidence_kind`, `observed_at`. Fazy: `download_started`, `downloaded`, `verified`, `awaiting_consent`, `install_submitted` (`outcome=pending`) oraz końcowe `confirmed_after_restart` (`succeeded`), `failed` i `cancelled` (z zamkniętą listą `reason_code`). Odpowiedź 200 zwraca `status` `accepted` albo `duplicate` z pierwotnym `received_at`; 400 dla niepoprawnego zdarzenia, 401 dla poświadczenia, 409 dla konfliktu (ten sam `event_id` z inną treścią, faza nie posuwa operacji naprzód, zmiana tożsamości operacji, operacja zakończona lub obserwacja spoza okna 7 dni / +5 minut). Limit: 30 żądań na Workera na minutę.

`GET /api/remote-workers/update-history` wymaga sesji WWW i zwraca `observed_at` oraz `workers[].operations[]` (do 20 najnowszych operacji na zarejestrowanego Workera) z polami tożsamości, `state` (`in_progress`, `unknown`, `succeeded`, `failed`, `cancelled`), `last_phase`, `reason_code`, `gap`, `started_at`, `last_observed_at` i listą zdarzeń. Odczyt nie ujawnia tokenów.

## Zasoby statyczne motywu i fontów (#749)

Allowlista statyczna `web_panel_assets.py` dostała jawnie wymienione zasoby `GET /assets/theme-tokens.css` (`text/css; charset=utf-8`) i `GET /assets/theme.js` (`text/javascript; charset=utf-8`) oraz sześć plików fontów `GET /assets/fonts/{inter|space-grotesk|jetbrains-mono}-{latin|latin-ext}-wght-normal.woff2` (`font/woff2`) z katalogu `web/vendor/fonts/`. Nazwy są budowane wyłącznie ze stałych list w kodzie, bez interpolacji ścieżki z żądania; nieznana ścieżka daje `404`. Zasoby leżą za tą samą bramką sesji co reszta `/assets/` (`VIEWER`), z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Endpointy i dane API bez zmian.

## Ikona karty przeglądarki (#809)

`GET /favicon.svg` (`image/svg+xml`), `GET /favicon.ico` (`image/x-icon`) i `GET /apple-touch-icon.png` (`image/png`) zwracają stałe pliki z `web/icons/` według dokładnej allowlisty `PUBLIC_ICONS` w `web_panel_assets.py`, bez interpolacji ścieżki z żądania. Trasy działają bez sesji WWW (ikona jest widoczna na stronie logowania), z nagłówkami `Cache-Control: public, max-age=86400` i `X-Content-Type-Options: nosniff`; SVG dostaje dodatkowo `Content-Security-Policy: default-src 'none'`. Każda inna ścieżka, w tym `/assets/*`, pozostaje za bramką sesji. Endpointy i dane `/api/*` bez zmian.

## Zasoby statyczne analityki modeli (#834)

Allowlista statyczna `web_panel_assets.py` została rozszerzona o dwa jawnie wymienione zasoby: `GET /assets/model-analytics.css` (`text/css; charset=utf-8`) oraz `GET /assets/model-analytics.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu WWW z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Moduł działa wyłącznie po stronie klienta na bazie istniejącego odczytowego endpointu `GET /api/games`; zamrożony inwentarz tras HTTP i kontrakty `/api/*` pozostają bez zmian.

## Zasoby statyczne inspektora pozycji FEN / UCI (#833)

Allowlista statyczna `web_panel_assets.py` została rozszerzona o dwa jawnie wymienione zasoby: `GET /assets/fen-sandbox.css` (`text/css; charset=utf-8`) oraz `GET /assets/fen-sandbox.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu WWW z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Moduł działa wyłącznie po stronie przeglądarki i nie wprowadza nowych tras HTTP ani zmian w inwentarzu `/api/*`.

## Zasoby statyczne syntezowanych dźwięków ruchów (#835)

Allowlista statyczna `web_panel_assets.py` została rozszerzona o dwa jawnie wymienione zasoby: `GET /assets/sound-fx.css` (`text/css; charset=utf-8`) oraz `GET /assets/sound-fx.js` (`text/javascript; charset=utf-8`), serwowane wyłącznie za bramką sesji panelu WWW z nagłówkami `Cache-Control: no-store` i `X-Content-Type-Options: nosniff`. Moduł działa wyłącznie po stronie przeglądarki (pasywny odczyt `GET /api/live` przez `response.clone()`, Web Audio API bez zewnętrznych plików audio) i nie dodaje żadnych tras `/api/*` ani zmian po stronie backendu.

## Transport zapisu przerwanej partii (#308, nieaktywny)

Trzy trasy maszynowe są wyłączone stałą `RESUME_CHECKPOINT_TRANSPORT_ENABLED=False` w kodzie i dodatkowo wymagają `ARENA_PHONE_WORKER_API_ENABLED=1`; bez obu odpowiadają 503 przed odczytem treści żądania.

- `POST /api/remote-workers/resume-authorize` (12/min na Workera) rezerwuje nieaktywną generację wznowienia na 300 s. Zwraca jej publiczny identyfikator, pozostały czas i rozmiar zapisu, zawsze z `resume_available=false`.
- `POST /api/remote-workers/resume-checkpoint` (6/min na Workera) wymaga dodatkowo `resume_generation_id` i zwraca oryginalne bajty UTF-8 jako `application/octet-stream`, bez JSON, kompresji i ponownej serializacji. Tożsamość, nonce, generacje, schemat i SHA-256 są w pojedynczych nagłówkach `X-Arena-*`.
- `POST /api/remote-workers/resume-acknowledge` (12/min na Workera, #309) wymaga dodatkowo `resume_generation_id`, `instance_id`, `model_sha256` i `signature` (podpis nadzorcy, hex). Zwraca `state=resume_acknowledged`; powtórzenie tego samego żądania zwraca to samo potwierdzenie i niczego nie zapisuje. Odpowiedź nie zawiera dzierżawy: telefon odbiera zadanie zwykłym `job-poll`. Niezgodny podpis nadzorcy to 409.

Wspólny, dokładny zestaw pól: `worker_id`, `token`, `nonce`, `origin`, `job_id`, `request_id`, `checkpoint_sha256`, `credential_generation`. Kody odmowy: 400 (format lub origin), 401 (poświadczenie), 409 (inna partia, zmieniony stan albo wygasła generacja), 429 (limit), 503 (wyłączone, brak bazy lub zegara). Odmowa nie zawiera tożsamości, nonce ani treści zapisu.

## Potwierdzenie bezczynności workera po restarcie `POST /api/admin/worker-recovery/confirm-idle` (#899)

Trasa w `web_panel_backend.py` / `worker_idle_recovery_admin.py` (rola `ADMIN` w `arena_route_policy.py`, dokładny `Origin` i token CSRF w bramce V2) przyjmuje wyłącznie pola `{"worker_id": "…", "confirm_worker_id": "…"}` i wywołuje `BoundWorkerResults.confirm_idle_after_restart(worker_id, operator_confirmed=True, worker_reconnected=True)`. Zwraca `200` z `{"ok": true, "worker_id": "…", "state": "idle_confirmed"}` albo zamknięte kody błędu (`400 invalid`, `409 not_eligible`, `409 conflict`, `503 unavailable`).

## Polecenia z panelu do telefonu (sterowanie Workerem)

- `POST /api/admin/worker-commands/send` (rola `ADMIN`, dokładny `Origin` i CSRF, pola `worker_id`, `kind` = `connect`|`start`|`stop`|`download`|`remove`|`update`|`compare`|`compare_pause`|`nord_download`|`nord_remove`|`monitoring_on`|`monitoring_off`|`speed`|`speed_stop`|`compare_model`|`open`; `download` wymaga `model_id` i `version_id`, `remove` i `compare_model` wymagają `sha256` pliku, który telefon zgłosił): zapisuje jedno polecenie. Odmowy: `400 invalid`, `409 unsupported` (telefon nigdy nie zgłosił obsługi), `409 not_allowed` (brak zgody na telefonie), `409 pending`, `409 model` (model niedopuszczony), `503 disabled` (brak `ARENA_WORKER_REMOTE_COMMANDS=1`), `503 unavailable`.
- `POST /api/admin/worker-commands/agent` (rola `ADMIN`, `Origin` i CSRF, pola `worker_id`, `allowed`): włącza albo wyłącza polecenia od Claude'a dla jednej aplikacji.
- `GET /api/remote-workers/commands` (rola `OPERATOR`): zgoda, przełącznik Claude'a (`agent`), SHA-256 modeli na telefonie (`models`, `null` dla starszej aplikacji), pliki, których nic nie potrzebuje (`unused`, patrz [modele na telefonach](architektura.md)), lista modeli do pobrania (`catalog`), ostatni kontakt i do 5 ostatnich poleceń każdego telefonu.
- `POST /api/remote-workers/command-poll` (`worker_id`, `token`, `nonce`, `allowed`, opcjonalnie `cached` = do 16 SHA-256 modeli w pamięci aplikacji i `comparison` = `{"runs": [...], "live": [...]|null}` z najwyżej 6 wierszami `[nazwa, ukończone, wszystkie, legalne, dobre, błędy, średnia_strata_cp, strata_losowa_cp, mediana_s]` albo `[nazwa]` przy uszkodzonym zapisie): telefon zgłasza stan zgody i odbiera najwyżej jedno polecenie, jeden raz. Opcjonalnie też `speed` (#1051) = `{"live": runda|null, "run": [początek SHA-256 modelu, czas pomiaru, wynik, powtórzenia, ms na ruch, tok./s czytania, tok./s pisania, ms ładowania]|null}`, a po nieudanym pomiarze także `error` (powód, 1–200 znaków); aplikacja wysyła go tylko przy włączonym sterowaniu z panelu, a panel pokazuje go w „Szybkość modelu”. Opcjonalnie także `llama_enabled` (#1112, `true`/`false`): przełącznik llama.cpp na telefonie, również tylko przy włączonym sterowaniu; zapytanie bez niego usuwa zapamiętany stan.
- `POST /api/remote-workers/command-result` (`+ command_id`, `outcome` = `done`|`refused`, `reason`, przy odmowie opcjonalnie `detail` do 200 znaków; przy wykonanym `update` opcjonalnie `install: true`): wynik odebranego polecenia; `install` prosi o 30-sekundowe potwierdzenie bezczynności przed instalacją APK, a gdy Arena ma nierozliczony stan telefonu, odpowiedź to `not_idle` i polecenie kończy się odmową; powtórzenie tego samego raportu jest dozwolone, inny lub spóźniony daje 409.
- `POST /api/remote-workers/push-register` (`+ package_name`, `push_token` albo `null`): z `null` zwraca `config` (identyfikatory klienta Firebase dla tej aplikacji), z tokenem telefonu zapisuje go (`registered`). Bez zgody na telefonie 409, a gdy powiadomienia nie są skonfigurowane, `disabled`.
- `POST /api/admin/worker-limits/propose` (#912; rola `ADMIN`, dokładny `Origin` i CSRF, pola `worker_id` i `limits`): zapisuje propozycję limitów dla jednego telefonu i zastępuje poprzednią. `limits` to niepusty podzbiór ośmiu limitów z ekranu „Limity telefonu” (rozmiary w bajtach), każdy jako `{"state":"configured","value":…}` albo `{"state":"not_configured"}`; limitu, którego brak, propozycja nie dotyczy. Odmowy: `400 invalid`, `404 unknown_worker`, `503 unavailable`. `POST /api/admin/worker-limits/withdraw` (`worker_id`) wycofuje propozycję bez odpowiedzi, inaczej `409 nothing_pending`.
- `GET /api/remote-workers/limit-proposals` (rola `OPERATOR`): ostatnia propozycja każdego Workera ze stanem `pending`, `applied`, `rejected` albo `withdrawn`, autorem oraz czasem utworzenia, odebrania i odpowiedzi.
- `POST /api/remote-workers/limit-poll` (`worker_id`, `token`, `nonce`): zwraca `none` albo `proposal` z `proposal_id` i `limits`, przy każdym pytaniu, aż człowiek odpowie. `POST /api/remote-workers/limit-result` (`+ proposal_id`, `outcome` = `applied`|`rejected`) zapisuje odpowiedź; powtórzenie jest dozwolone, a odpowiedź na zastąpioną lub wycofaną propozycję daje 409. Limit po 12 na minutę.
- `POST /api/remote-workers/sleep-diary` (`+ entries`, 1–8 wierszy dziennika uśpienia, #1083): zapisuje wiersze telefonu (`recorded`), a bez zgody na telemetrię nic nie zapisuje (`disabled`). Wiersz ma dokładnie `at` (ms), `kind`, `doze`, `light` (`null` przed Androidem 13), `screen`, `power`, `exempt`, `saver`, `battery`; `gap` dodatkowo `ms`, `asleep_ms`, `failed`, a `step` `ms`, `asleep_ms`, `ok`. Powtórzony wiersz nic nie zmienia, wiersz z niemożliwym czasem jest pomijany. Limit 12 na minutę.

Pole `push` w `GET /api/remote-workers/commands` mówi, czy telefon może dostać powiadomienie, a przy poleceniu: `sent`, `failed` albo `null`. Token telefonu nie jest zwracany.

## Strona zapasowa wydań Workera (#949)

- `GET /aktualizacje`: publiczna strona HTML bez skryptów, zawsze 200; brak kopii jest opisany na stronie.
- `GET /aktualizacje/windows.json`: publiczny manifest aktualizatora Windows z adresem kopii na serwerze Areny; 503, gdy nie ma poprawnej kopii.

Obie trasy tylko czytają pliki z dysku i nie łączą się z GitHubem.

## Start turnieju z czekaniem na telefony (#983)

- `POST /api/tournaments/start` przyjmuje opcjonalne `wait_for_phones: true`. Gdy brakuje tylko gotowego telefonu, odpowiada `status: waiting_for_phones` i `expires_at` (sekundy uniksowe). Bez tego pola zwraca błąd 422 jak wcześniej.
- `GET /api/tournaments/<id>/preflight` ma dodatkowo `only_phones_missing` oraz `start_waits_until` (sekundy uniksowe albo `null`). W trybie telefonów `phone_pair` to `[model na ruchu, przeciwnik]` albo `null`, a każdy zawodnik ma `phone_ready`. Brak telefonu przeciwnika nie blokuje startu.
- `POST /api/tournaments/stop` bez działającego turnieju cofa czekający start i zwraca `status: wait_cancelled`, a gdy nic nie czekało, `not_running`. Każde wywołanie wyłącza też automatyczne wznowienie po restarcie serwera (#1020); włącza je następny start.

## Stan magazynu modeli `GET /api/storage` (#891)

Odczyt niczego nie tworzy na dysku. Brak katalogu modeli oznacza pusty magazyn, a wolne miejsce jest wtedy mierzone na najbliższym istniejącym katalogu nadrzędnym. Gdy katalogu nie da się odczytać, odpowiedź to `503` z polem `error`, bez ścieżek i szczegółów systemowych; przyczyna trafia do dziennika usługi.

## Bieżący stan dla Workera (#1022)

Odpowiedź `POST /api/remote-workers/board-view` (token maszyny, nonce, limit 120/min) ma dodatkowe pole `activity`. Zawiera zamknięty kod `state` i, gdy są znane, `tournament_id`, `game`, `games`, `move`, `color`, `model`, `question` i `elapsed_seconds`. Kody: `idle`, `other_tournament`, `preparing`, `model_check`, `waiting_for_phones`, `my_move`, `opponent_move`, `game`, `finished`, `stopped`, `failed`, `paused`, `unconfirmed`.

Buduje je `remote_worker_activity.py`, tylko z odczytu. Pole nigdy nie zawiera pozycji, zadania, dzierżawy ani identyfikatora innego Workera. Szczegóły turnieju dostaje tylko Worker, którego ostatnio zgłoszony model w nim gra; pozostałe widzą `other_tournament`.

## Publiczny podgląd turnieju (#1047)

- `GET /podglad/<id>-<kod>`: strona HTML bez logowania. `<kod>` to 32 znaki szesnastkowe HMAC numeru turnieju.
- `GET /podglad/<id>-<kod>/stan.json`: `tournament` (`number`, `name`, `status`, `games_planned`, `games_finished`), `score` (`name`, `points` ze wszystkich zakończonych partii), `game` i najwyżej 50 ostatnich `results`. `game` ma `number`, `finished`, `result`, `white`, `black`, `fen` i `moves` (`uci`, `san`), a gdy turniej nie ma stanu `running`, jest `null`.
- `GET /podglad/plik/<nazwa>`: skrypt, styl i bierki ze stałej listy.
- `GET /podglad/najnowszy-<kod>` i `…/stan.json`: to samo dla trwającego, a w razie braku najnowszego turnieju (#1070). `<kod>` to osobny HMAC, niezależny od kodów pojedynczych turniejów.

Zły kod, nieznany turniej i wyłączony podgląd dają to samo 404. Limit 1200 zapytań na minutę dla linku daje 429, a niedostępna baza 503. Baza jest czytana najwyżej raz na 2 sekundy dla turnieju, tylko do odczytu.

`GET /api/live` (#1049): `game_state` wraca z `preparing` do `active` przy kolejnym zadaniu lub ruchu, gdy partia czekała na telefon.
