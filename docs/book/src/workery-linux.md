# Linux Worker

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Status

Aktualny warunek joba Linux: [generowana macierz](workery-platformy.md#bramki-z-kodu). Platforma jest wstrzymana do osobnej decyzji; nie potwierdzono aktualnej kompilacji, wydania ani instalacji. Zasady pauzy: [#381](https://github.com/MarVinPL/ai-chess-arena/issues/381) i [#382](https://github.com/MarVinPL/ai-chess-arena/issues/382).

## Kod i granice

Workflow przewiduje Linux executable i sprawdzenie, czy plik jest niepusty. Wspólne manifesty Tauri/Rust i GUI nie oznaczają zgodności z konkretną dystrybucją. Nie wyprowadzamy wymagań instalacyjnych z nazwy runnera. Mechanizmy runtime systemd i testy jednostek usług dotyczą infrastruktury/koordynatora lub jego bramek i nie są dowodem działającego desktopowego Workera.

## Plan opcjonalnej instancji

EPIC [#500](https://github.com/MarVinPL/ai-chess-arena/issues/500) przewiduje opcjonalną niezależną instancję Linux na VPS, z własną tożsamością, cache, limitami i cyklem życia. To plan, nie aktywna usługa ani zgoda na instalację. Lokalne trenowanie LoRA pozostaje FUTURE ([#502](https://github.com/MarVinPL/ai-chess-arena/issues/502)). Wymagania runtime, rejestracji i odzyskiwania rozlicza się według [wspólnych kontraktów](workery-wspolne.md) po aktywacji i właściwym odbiorze.

Źródła kodu i testów (main): [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/.github/workflows/worker-multiplatform.yml), [remote_worker_gui/src-tauri/Cargo.toml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/Cargo.toml), [remote_worker_gui/src-tauri/tauri.conf.json](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/tauri.conf.json), [runtime_systemd.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/runtime_systemd.py), [runtime_systemd_backend.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/runtime_systemd_backend.py), [tests/test_runtime_systemd.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_runtime_systemd.py), [tests/test_remote_worker_systemd_template.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_systemd_template.py).

## Ikona skoczka (#811)

`32x32.png`, `128x128.png` i `128x128@2x.png` pokazują logo skoczka Areny (przezroczyste narożniki, turkusowe tło, ciemny skoczek). Budowy Linux pozostają wstrzymane jak dotąd.
