# #542 — etap 1: audyt i projekt dokumentacji Workerów

Status: projekt do wdrożenia w etapach 2–3. Oba pliki projektu znajdują się poza publicznym src. Nie zmieniono SUMMARY, aktywnego public-scope, impact-map, generatora, kodu Workera ani workflow.

## Baza i decyzje
Audyt rozpoczęto na 45a50c2bb43b96cd0b590f88e24966214d0358a0. Przed zapisem wykryto nowy main: `cd1874915a3034cb5a470aa081eeeb6ab25c7ea7`, committer 2026-12-02 02:02:11+01:00 (Europe/Warsaw). Porównanie wykazało wyłącznie merge #541: docs/book/src/panel.md, index.html, web/js/arena.js, tests/e2e/piece-inventory.cjs, tests/test_board_match_card.py. Nie zmieniono źródeł Workerów, ich workflow ani mapy wpływu. Walidację projektu powtórzono na nowej bazie. #542 OPEN, #538 zakończone. Brak innego PR reorganizacji Workerów w sprawdzonych otwartych PR. #533 nadal Draft i niescalony. Pliki projektu 02_stan_obecny.md / 03_decyzje_i_odrzucone.md nie zostały znalezione w dostępnych źródłach rozmowy. Podstawa: kod main, GitHub Issues/PR i metadane wydania, nie aktywne wdrożenie.

## Macierz dowodów (snapshot)
| Platforma | Kod / CI | Wydanie / odbiór |
| --- | --- | --- |
| Android ARM64 | Job android dla PR i android_main dla push main warunkowo aktywne. Natywny executor w kodzie; NATIVE_DISPATCH_ENABLED=false. | Publiczne latest worker-v0.1.5 z APK ARM64 (67933816 B, publikacja 2026-12-01T03:42:34Z); versionCode 1006 według odbioru #461. Nie pobierano APK. #295: ścieżka bez Termux jeszcze do odbioru, domyślna lokalna usługa llama.cpp; fizyczny odbiór #473 otwarty. |
| Windows | Job windows istnieje, warunek false &&; #381: 3/5; PR #533 Draft, niescalony. | Nie potwierdzono aktualnego kontrolnego EXE ani fizycznego E2E; dokładne wymagania pakietu i architekturę potwierdzić w etapie 2. |
| Linux | Job linux istnieje, warunek false &&. | Wstrzymany; brak dowodu aktualnego wydania/instalacji. Opcjonalny Linux Worker na VPS pozostaje planem #500, bez zgody na uruchomienie. |
| macOS Apple Silicon ARM64 | Brak joba macOS w sprawdzonym workflow; #382–#390 stanowią zakres planowania/odbioru (stany poszczególnych podzadań zweryfikować przed opisem). | Pauza do osobnej zgody; target macOS 27 to wymaganie do weryfikacji, nie potwierdzona kompatybilność. #390 otwarte, fizyczny E2E NOT VERIFIED. |

Źródła: .github/workflows/worker-multiplatform.yml (joby linux, windows, android, android_main i detekcja), remote_worker_gui/src-tauri/src/android_native_executor.rs:11, GitHub Releases/latest, #381, #382, #390, #295, #461, #473, #500, #502, #192. Manifesty 0.1.5 nie dowodzą instalacji. #502: obowiązująca decyzja 02.12.2026 rozdziela planowany chmurowy LoRA od bramki Windows; lokalne treningi inne niż Windows pozostają FUTURE. Nie zmieniać zakresu żadnego z tych Issue.

## Docelowa nawigacja
Zachować dziesięć rozdziałów głównych i istniejące workery.md/workery.html. Pod Workery w SUMMARY.md dodać dziewięć pozycji z wcięciem czterech spacji; wszystkie pliki pozostają bezpośrednio w docs/book/src, aby zachować walidator nazw impact.py (tylko [a-z0-9-]+.md). Strona nadrzędna pozostaje indeksem, krótkim opisem i właścicielem obecnego bloku wersji manifestów (bez migracji markera w etapie 2); podstrony odsyłają do jednego źródła wersji.

```markdown
- [Workery](./workery.md)
    - [Architektura i komunikacja](./workery-wspolne.md)
    - [Android Worker](./workery-android.md)
    - [Windows Worker](./workery-windows.md)
    - [Linux Worker](./workery-linux.md)
    - [macOS Worker — Apple Silicon ARM64](./workery-macos.md)
    - [Backend inferencji i modele](./workery-inferencja.md)
    - [Telemetria i zasoby](./workery-telemetria.md)
    - [STOP, checkpoint i recovery](./workery-recovery.md)
    - [Macierz platform i dowodów](./workery-platformy.md)
```

Docelowo 19 rozdziałów (10 głównych + 9 podrozdziałów), 20 Markdown wraz z SUMMARY. Jawnie dopisać wyłącznie powyższe dziewięć plików do public-scope.json; bez wildcardów, katalogów audytowych i dodatkowych aktywnych zasobów. Zachować wyszukiwanie, linki do workery.html i print.html.

## Mapa treści i dowodów do etapu 2
| Podrozdział | Punkty wejścia / przykładowe testy |
| --- | --- |
| Wspólne | remote_worker_protocol.py, remote_worker_pairing.py, remote_worker_registry.py, remote_worker_sessions.py, remote_worker_tokens.py, lib.rs, credential_vault.rs; test_remote_worker_protocol.py, test_remote_worker_pairing.py, test_remote_worker_sessions.py |
| Android | android_native_executor.rs, android_embedded_llama.rs, android_model_cache.rs, android_model_download.rs, android_update_coordinator.rs, android_version_report.rs, android_release_feed.py; test_android_release_feed.py, test_android_release_registry.py, test_remote_worker_phone_api_rollout.py; #295/#461/#473 |
| Windows | Cargo.toml, tauri.conf.json, lib.rs, credential_vault_native.rs, icon.ico, worker-multiplatform.yml; test_worker_platform_icons.py, test_remote_worker_tauri.py; #381 i PR #533 |
| Linux | wspólne manifesty, kod runtime_systemd*.py, deploy/remote-worker przykłady, job linux; test_remote_worker_systemd_template.py; #381/#500. Nie mylić hostowego runtime Areny z desktopowym Workerem. |
| macOS | wspólne manifesty jako punkt startowy; #382–#390 jako plan, brak potwierdzenia docelowych pakietów lub aktywnego joba. Nie wymyślać komend instalacji. |
| Inferencja | remote_worker_inference_delivery.py, remote_worker_model_registry.py, runtime_factory.py, runtime_executor.py, android_llama_runtime.rs, android_model_lifecycle.rs; test_remote_worker_model_registry.py, test_runtime_executor.py |
| Telemetria | worker_telemetry.py, remote_worker_metrics.py, remote_worker_resource_reservations.py, android_resource_snapshot.rs; test_worker_telemetry.py, test_remote_worker_resource_reservations.py |
| Recovery | remote_worker_checkpoint_verifier.py, remote_worker_jobs.py, remote_worker_update_pause.py, tournament_checkpoint.py, android_native_stop_outbox.rs; test_remote_worker_phone_atomic_checkpoint_http.py, test_remote_worker_recovery_checkpoint_conflict.py, test_tournament_checkpoint.py |
| Macierz | worker-multiplatform.yml, worker-rust-tests.yml, release feed/registry i Issue; rozdzielić stan kodu, włączenie CI, build, wydanie, instalację i fizyczne PASS. |

Nazwy plików są punktami wejścia do analizy, nie dowodem semantycznym. W etapie 2 przeanalizować implementacje, wywołania, testy i bieżące decyzje. Linkować kod z pełnym SHA; status decyzji opatrzyć datą. Nie przenosić do portalu identyfikatorów urządzeń, danych środowiska, wartości poświadczeń, wewnętrznych ścieżek i surowych audytów.

## Projekt mapy wpływu
worker-docs-impact-proposal.json zawiera wyłącznie dodatkowe reguły. Etap 2 dopisuje additional_rules do aktywnego impact-map.json po utworzeniu stron, bez usuwania starych reguł lub wyjątków. Aktualny gate łączy mapę wspólnego przodka i HEAD; ta własność musi pozostać. Celowo zachowany szeroki workery.md jako indeks/review fallback, a specyficzne ścieżki wymagają właściwego podrozdziału. Nie dopisujemy pozostałych platform do zmiany wyłącznie Android/Windows/Linux/macOS; wspólny kontrakt opisujemy raz w odpowiednim rozdziale. Przy rzeczywistym wpływie na platformy autor aktualizuje ich strony lub podaje precyzyjne, recenzowane uzasadnienie. Nowe niesklasyfikowane pliki wewnątrz remote_worker_gui/** nadal wymagają indeksu; przy nowych domenach rozszerzyć mapę. Testy pozostają dotychczasowym wyjątkiem, bez osłabienia innych reguł. CI build Workerów ma własne, inne filtry (np. shared obejmuje cały src/**); nie kopiować ich jako definicji wpływu dokumentacji i nie zmieniać triggerów kompilacji.

Regresje etapu 1: stara mapa jest podzbiorem proponowanej na wszystkich śledzonych ścieżkach; osiem przypadków platformowych nie wymaga stron innych platform; wspólne manifesty wymagają wspólnej strony i macierzy, checkpoint i telemetria odpowiednich domen, workflow macierzy i CI/CD; rename obu stron i nieznana ścieżka fail-closed. W etapie 2 utrwalić te testy w repo oraz walidować właściwe, istniejące strony, realną aktualizację i Docs-no-impact.

## Generator i odbiór
Etap 3: zachować trzy istniejące bloki (limit protokołu, schema checkpointu, wersje manifestów). Rozważyć jawnie ograniczony blok literalnych bramek CI i NATIVE_DISPATCH_ENABLED w macierzy; nie zgadywać znaczenia dowolnych wyrażeń YAML ani statusów fizycznych. Dla nieznanych wyrażeń fail-closed, testować każdą zmianę i aktualność; źródła dodać do push paths docs-check. Nie pobierać stanów Issue w generatorze ani nie włączać płatnych API. Stan wydania i E2E to ręcznie recenzowany fakt z datą. Istniejący check/patch/update i read-only artifact pozostają. Etap 4: wymagane tests/docs, testy negatywne, rzeczywisty mdBook, zakres publiczny i 19 rozdziałów w print, sprawdzić Pages po osobno zaakceptowanym merge.

Etap 1 ogranicza się do projektu i audytu. Bez buildów Workerów, pobierania modeli/APK, aktywacji platform, produkcji i zmian publicznej książki. #498 pozostaje końcowym odbiorem, brak nowych bramek w #381/#473/#500.
