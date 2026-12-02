# Windows Worker

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Status

Aktualny warunek joba Windows: [generowana macierz](workery-platformy.md#bramki-z-kodu). Wznowienie kompilacji to odrębne zadanie [#381](https://github.com/MarVinPL/ai-chess-arena/issues/381) (3/5 kontroli według obowiązującego zapisu). [PR #533](https://github.com/MarVinPL/ai-chess-arena/pull/533) jest niescalonym projektem zmiany; nie jest częścią main ani dowodem aktywacji.

## Kod i wymagania

Wspólne manifesty Tauri/Rust określają aplikację, wersję i konfigurację ikon; workflow definiuje runner Windows i oczekuje EXE. Testy ikon weryfikują routing i strukturę ICO. Testy scaffold Tauri sprawdzają ograniczenia zdalnych poleceń, most statusu i magazyn poświadczeń. Są to dowody obecności kodu i testów, nie aktualnej kompilacji Windows. Nie podajemy niepotwierdzonych minimalnych wymagań sprzętowych ani komendy instalacji nieistniejącego wydania.

## Instalacja, runtime i LoRA

Dopiero po osobno zatwierdzonym kontrolnym buildzie, weryfikacji EXE, SHA-256, wersji i ikon można opisać faktyczny pakiet. Konfiguracja rejestracji, protokół i zasoby korzystają ze wspólnych kontraktów: [architektura](workery-wspolne.md), [inferencja](workery-inferencja.md), [telemetria](workery-telemetria.md). Nie twierdzimy, że zostały odebrane na Windows. Lokalny trening LoRA jest odrębnym zakresem [#190](https://github.com/MarVinPL/ai-chess-arena/issues/190) i wymaga właściwej bramki Windows oraz zgód. Warunkowy chmurowy LoRA nie stanowi dowodu wsparcia desktopu.

Źródła kodu i testów (main): [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/.github/workflows/worker-multiplatform.yml), [remote_worker_gui/src-tauri/Cargo.toml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/Cargo.toml), [remote_worker_gui/src-tauri/tauri.conf.json](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/tauri.conf.json), [remote_worker_gui/src-tauri/icons/icon.ico](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/icons/icon.ico), [tests/test_worker_platform_icons.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_worker_platform_icons.py), [tests/test_remote_worker_tauri.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_tauri.py).
