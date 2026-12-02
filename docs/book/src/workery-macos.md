# macOS Worker — Apple Silicon ARM64

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Status

Platforma pozostaje planowana i wstrzymana do osobnej zgody. Stan jobów multiplatform podaje [generowana macierz](workery-platformy.md#bramki-z-kodu). Wspólne manifesty Tauri/Rust stanowią punkt wyjścia, lecz nie dowodzą, że aplikacja działa na Apple Silicon.

## Zakres planowany (nie implementacja)

EPIC [#382](https://github.com/MarVinPL/ai-chess-arena/issues/382) przewiduje ARM64/aarch64, docelową zgodność z macOS 27, audyt SDK/Xcode i runnera, natywną kompilację GUI, runtime llama.cpp/Metal z fallback CPU, integrację Keychain, ikonę ICNS, pakiety .app/DMG, aktualizacje i selektywny CI. Są to wymagania projektowe, nie potwierdzone możliwości z main. Nie podajemy instrukcji instalacji ani deklaracji obsługi macOS 27 przed weryfikacją. Lokalne LoRA pozostaje FUTURE ([#502](https://github.com/MarVinPL/ai-chess-arena/issues/502)).

## Odbiór

Fizyczne E2E [#390](https://github.com/MarVinPL/ai-chess-arena/issues/390) pozostaje otwarte: wymagane są właściwe urządzenie, wersja systemu, parowanie, limity, legalne ruchy, odłączenie, STOP/ACK, checkpoint/resume oraz odwołanie poświadczenia. Gotowość platformy nie wynika z samej architektury ARM64 ani istnienia macOS runnera. Wspólny kontrakt opisano w [architekturze](workery-wspolne.md).

Źródła kodu i testów (main): [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/.github/workflows/worker-multiplatform.yml), [remote_worker_gui/src-tauri/Cargo.toml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/Cargo.toml), [remote_worker_gui/src-tauri/tauri.conf.json](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/tauri.conf.json).
