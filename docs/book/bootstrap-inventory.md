# Documentation Bootstrap — inwentaryzacja etapu 1 (#538)

Status: inwentaryzacja statyczna kodu, nie dokumentacja końcowa i nie dowód działania wdrożonej aplikacji. Ten plik znajduje się poza `src/`, nie jest rozdziałem publikowanym przez mdBook.

## Baza i dowody

- Repozytorium: MarVinPL/ai-chess-arena, main w chwili rozpoczęcia.
- Commit: `8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6`.
- Czas committera: 2026-12-02 01:30:39+01:00 (Europe/Warsaw).
- Analiza w tymczasowym klonie na SentinelX, wyłącznie Git i Python AST, bez importowania aplikacji, bez konfiguracji produkcyjnej. Katalog usunięty.
- Odtwarzanie inwentaryzacji z pełnego commita: `python3 docs/book/bootstrap_inventory.py --ref 8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6`. Wynik JSON jest materiałem do review, nie treścią automatycznie publikowaną.

| Kategoria | Liczba |
| --- | ---: |
| Śledzone ścieżki Git | 672 |
| Pliki Python | 351 |
| Błędy parsowania AST Python | 0 |
| Pliki Python w katalogu głównym | 90 |
| Pliki Python w tests/ (także fixture) | 216 |
| Definicje workflow | 16 |
| Wybrane manifesty Workera | 3 |
| Pliki JS/CSS/HTML w web/ | 8 |
| Śledzone pliki caddy/, deploy/, systemd/ | 24 |
| Markdown w publicznym src/ (wraz z SUMMARY) | 11 |

Liczby dotyczą powyższego snapshotu, nie liczby działających funkcji, testów zaliczonych ani wdrożeń. Grupy mogą się pokrywać. Submoduły nie są rozwijane, pliki Rust/JS/YAML/TOML nie były jeszcze analizowane semantycznie.

## Mapa źródeł do etapu 2

| Rozdział | Punkty wejścia w kodzie | Materiał do weryfikacji |
| --- | --- | --- |
| Wprowadzenie | README.md, docs/book/src/SUMMARY.md | Zakres projektu i ograniczenia, bez obietnic działania |
| Architektura i dane | server.py, league.py, runtime_factory.py, runtime_supervisor.py, tournament_checkpoint.py | Granice komponentów, schematy danych, zależności i checkpointy |
| API i protokoły | server.py, remote_worker_protocol.py, remote_worker_phone_api.py | Routing, typy komunikatów i walidacja; rozróżnić kod aktywny od pomocniczego |
| Panel WWW | index.html, login.html, remote_workers.html, web/js/arena.js, web/js/navigation.js | Widoki i stany; sprawdzić testy interfejsu |
| Workery | remote_worker_gui/package.json, remote_worker_gui/src-tauri/Cargo.toml, remote_worker_gui/src-tauri/tauri.conf.json, remote_worker_service.py, worker_telemetry.py | Zaimplementowane możliwości vs platformy odebrane fizycznie |
| Modele i turnieje | model_admission.py, model_store.py, model_permissions.py, league.py, elimination_chess.py, tournament_checkpoint.py | Reguły, dopuszczanie, warianty, stany; bez twierdzeń o modelach aktualnie dostępnych |
| Bezpieczeństwo | arena_auth.py, remote_worker_tokens.py, remote_worker_http_validation.py, remote_worker_checkpoint_verifier.py | Opis mechanizmów bez tokenów, kluczy, adresów wewnętrznych ani danych operacyjnych |
| Infrastruktura | deploy/systemd/README.md, deploy/caddy/README.md, publiczne przykłady konfiguracji | Tylko wzorce architektury; nie publikować surowych konfiguracji ani rzeczywistej topologii |
| CI/CD i wydania | .github/workflows/docs-check.yml, python-tests.yml, worker-rust-tests.yml, worker-multiplatform.yml (w .github/workflows/) | Rzeczywiste triggery, uprawnienia, rozróżnienie testu/build/release/deploy |
| Utrzymanie | docs/book/README.md, docs/book/contracts.py, docs/book/impact.py, tests/ | Odtwarzalność, reguły aktualizacji, bezpieczne procedury; odróżnić deklarację testu od jego wykonania |

Przykładowe punkty AST zweryfikowane bez wykonania: `league.create_round_robin`, `league.create_late_admission_batch`, `elimination_chess.EliminationBoard`, `remote_worker_protocol.validate_job`, `remote_worker_protocol.validate_result`, `remote_worker_phone_api.handle_phone_request`, `runtime_factory.create_runtime`, `tournament_checkpoint.save`, `tournament_checkpoint.load`, `worker_telemetry.WorkerTelemetryStore`. Przed opisem semantyki odczytać implementację, wywołania i testy w konkretnym SHA; sama obecność symbolu nie jest dowodem zachowania.

## Ograniczenia i następny krok

Etap 1 nie zmienia rozdziałów w `src/`, nie uruchamia publikacji i nie tworzy opisów funkcji na podstawie samych nazw. Etap 2: uzupełnić rozdziały na podstawie kodu i testów; generować tylko deterministyczne, jawnie dopuszczone fragmenty; nie nadpisywać treści ręcznej. Aktualny main ponownie sprawdzić przed implementacją i końcowym scaleniem. #498 pozostaje końcowym odbiorem po wymaganych fizycznych E2E.
