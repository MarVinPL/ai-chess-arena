# Workery

Status: dokumentacja robocza, zweryfikowana względem analizowanego kodu i testów; końcowy odbiór pozostaje w #498. Nie potwierdza wdrożenia ani fizycznego E2E. Nie deklaruje wsparcia żadnej platformy.

Zakres: macierz platform, instalacja, konfiguracja, inferencja, zasoby, telemetria, aktualizacje i diagnostyka.

## Aplikacja i kontrakt

Repozytorium zawiera aplikację Worker opartą na Tauri i Rust oraz moduły GUI. Manifesty opisują wersję projektu, nie zainstalowaną wersję APK ani aktualny kanał wydania.

<!-- BEGIN generated: worker-manifest-versions -->

| Manifest | Wersja w kodzie |
| --- | --- |
| package.json | 0.1.5 |
| Cargo.toml | 0.1.5 |
| tauri.conf.json | 0.1.5 |

<!-- END generated: worker-manifest-versions -->

Zadanie zawiera tożsamość modelu, pozycję i limity inferencji; wynik jest sprawdzany przez koordynatora zgodnie z [kontraktem API](api.md). Źródła Android obejmują moduły natywnej inferencji, cyklu życia modelu, preflight, cache, pobierania, obsługi STOP oraz aktualizacji i przechowywania poświadczeń. Są to obszary kodu, nie lista funkcji odebranych fizycznie.

## Telemetria i platformy

`TelemetryReport.canonical` sprawdza wersję schematu, identyfikatory, numer sekwencyjny, czas próbki oraz rodzaj strumienia. Profil i dane zasobów są walidowane odrębnie, po czym powstaje kanoniczna reprezentacja i digest. Testy magazynu obejmują izolację Workerów, zgodę, idempotencję, retencję i wycofanie zmian przy błędzie.

Workflow multiplatform zawiera selektywną kompilację źródeł Workera, a oddzielny workflow testuje Rust. Android, Windows, Linux i macOS należy rozliczać osobno według aktualnej konfiguracji CI i wyniku E2E; nie wyprowadzamy statusu wsparcia z samej obecności manifestu lub nazwy workflow.

Źródła i testy: [remote_worker_gui/package.json](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_gui/package.json), [remote_worker_gui/src-tauri/Cargo.toml](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_gui/src-tauri/Cargo.toml), [remote_worker_gui/src-tauri/tauri.conf.json](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_gui/src-tauri/tauri.conf.json), [worker_telemetry.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/worker_telemetry.py), [tests/test_worker_telemetry.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_worker_telemetry.py), [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/.github/workflows/worker-multiplatform.yml), [remote_worker_gui/src-tauri/src/android_native_executor.rs](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_gui/src-tauri/src/android_native_executor.rs), [remote_worker_gui/src-tauri/src/android_update_coordinator.rs](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_gui/src-tauri/src/android_update_coordinator.rs).

## Niezależny nadzorca Android

Kod przygotowuje oddzielny pakiet nadzorcy z izolowanym executorem oraz wzajemną weryfikacją bieżących certyfikatów i UID. Worker przekazuje tylko zweryfikowany deskryptor GGUF i identyfikatory przydziału. Dziennik utrwalony przed ofertą blokuje nowe wykonanie, zmianę poświadczeń i konserwację zasobów do uzyskania dokładnego dowodu zakończenia. Po restarcie można ponowić identyczną ofertę przed rejestracją albo odtworzyć zapisany podpisany dowód. Utrata dowodu przed jego trwałym zapisem pozostawia blokadę. Brak przypiętych certyfikatów i wyłączone bramki nie pozwalają uruchomić tej ścieżki domyślnie. Testy na fizycznym urządzeniu pozostają osobnym odbiorem.
