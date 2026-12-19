# Mapa prac: EPIC-i, zależności i kolejność PR

Stan na 2026-12-19 (otwarte Issue i PR). Źródłem prawdy pozostaje GitHub: relacje *Sub-issues* i *Blocked by* w Issue, checklisty EPIC-ów i sekcje „Powiązania” w opisach PR. Ten plik jest migawką ułatwiającą przegląd; przy rozbieżności obowiązuje GitHub.

Kolejność pracy nadal wyznacza [CONTRIBUTING.md](../CONTRIBUTING.md): najstarsza niedokończona pozycja spośród otwartych PR i Issue. Relacje poniżej opisują, *co musi być gotowe wcześniej*, a nie zmieniają tej zasady.

## Kolejność merge otwartych PR

| Kolejność | PR | Issue | Uwagi |
|---|---|---|---|
| 1 | #682 | #676 | Pierwszy z grupy panelu WWW. |
| 2 | #686 | #683 | Po #682; wymaga rebase (wspólne `index.html`, `web_panel_assets.py`, `tests/e2e/*.cjs`). |
| 3 | #687 | #684 | Po #686; wymaga rebase. |
| 4 | #688 | #685 | Po #687; wymaga rebase. |
| — | #711 | #705 | AG-01. |
| — | #712 (draft) | #706 | AG-02, po #711; wymaga rebase (`docs/book/src/ci-cd.md`). |
| — | #673 (draft) | #638 | S03; koliduje z PR panelu w 4 plikach `docs/book/src/*`. |

Grupa panelu WWW wzajemnie się wyklucza: każdy PR dopisuje swój CSS/JS w tej samej linii `index.html`, więc po merge jednego pozostałe mają konflikty. Test #689 (spójność zasobów panelu) wchodzi po #676, #683, #684 i #685.

## EPIC-i i podzadania

### #190 EPIC: LoRA — niezależne backendy treningowe i eksperyment UCI dla 3 modeli

Sub-issues: 1/7 zamkniętych.

- #450 LoRA: backendy treningowe i preflight (HF / lokalny Worker)
- #451 LoRA: wspólny cykl życia treningu, checkpointy i blokada inferencji
- #452 LoRA: wspólne sterowanie treningiem i zakładka Windows
- #453 LoRA: wspólny eksport, Hugging Face Hub i opcjonalny GGUF
- #454 LoRA: A/B trzech modeli niezależnie od backendu i regresja
- #713 LoRA: odbiór live START — C1/C2 po lifecycle #451

### #192 EPIC: Remote Worker — zdalna inferencja AI Chess Arena (Android i desktop)

Sub-issues: 0/7 zamkniętych.

- #295 Android Worker: natywne llama.cpp i uruchamianie modeli GGUF bez Termux
- #307 [EPIC] Android Worker — bezpieczne wznowienie partii po aktualizacji APK
- #373 Remote Worker: dodatkowa weryfikacja integracyjna bezpieczeństwa HTTP
- #382 EPIC: macOS Worker 27 ARM64 — Apple Silicon
- #391 EPIC: Android Worker — Hardware Discovery, Telemetry & Resource-Aware Scheduling
- #638 #192 SEC-A — S03: integracja admission przy przydziale Workera
- #639 #192 SEC-B — S04: integralność rekoncyliacji rezerwacji Workera

### #243 EPIC: Android Worker — kreator aktualizacji Latest / Pre-release i bezpieczny versionCode

Rodzic: #307.

Sub-issues: 0/4 zamkniętych.

- #464 Android Worker #243: integracja aktualizatora, odporność na awarie i regresja
- #640 #243 APK-A — kwalifikacja niezależnego CI ARM64 i zasobów wydawniczych
- #641 #243 APK-B — integracja autoryzowanego lifecycle Pre-release z main
- #642 #243 APK-C — integracja readers-first/writer-last i recovery rejestru

### #304 EPIC: przebudowa UX/UI panelu WWW AI Chess Arena (#299–#303)

Sub-issues: 22/31 zamkniętych.

- #303 UI redesign 5/5: responsywność mobile, dostępność i końcowy audyt E2E
- #359 UI: rzeczywiste etapy zdalnej inferencji w karcie postępu partii
- #676 Web Panel: ECO opening recognition and blunder summary card
- #683 Web Panel: Game replay auto-play, speed selector (0.5x-4x) and move scrubber
- #684 Web Panel: Board keyboard shortcuts, orientation flip and quick FEN/PGN copy
- #685 Web Panel: Leaderboard search/filter, column sorting and Markdown table copy
- #689 Tests: enforce index.html, web_panel_assets.py, and Browser E2E asset allowlist parity
- #691 UI/SEC: administracyjne zarządzanie tokenami Workerów w panelu WWW
- #692 SEC/UI: RBAC panelu WWW — role Admin, Operator i Viewer

### #307 [EPIC] Android Worker — bezpieczne wznowienie partii po aktualizacji APK

Rodzic: #192.

Sub-issues: 0/5 zamkniętych.

- #243 EPIC: Android Worker — kreator aktualizacji Latest / Pre-release i bezpieczny versionCode
- #308 Android Worker: bezpieczne dostarczenie checkpointu wznowienia do natywnego klienta
- #309 Android Worker: natywne odtworzenie silnika i atomowe ACK checkpointu po aktualizacji
- #310 Android Worker: regresje awaryjne wznowienia checkpointu po aktualizacji
- #380 Android Worker: audyt rozmiaru APK, optymalizacja llama.cpp i opcjonalne dodatki

### #319 EPIC: Dodać Qwen2.5-0.5B (Q4_K_M i Q4_0), MobileLLM-Flash, LFM2 i Tiny 2.1

Sub-issues: 0/5 zamkniętych.

- #320 Zweryfikować i zarejestrować Qwen2.5-0.5B-Instruct w Q4_K_M
- #321 Zweryfikować i dodać MobileLLM-Flash do AI Chess Arena
- #322 Zweryfikować i dodać LFM2 do AI Chess Arena
- #323 Zweryfikować i zarejestrować Qwen2.5-0.5B-Instruct w Q4_0
- #324 Zweryfikować i dodać Tiny 2.1 do AI Chess Arena

### #382 EPIC: macOS Worker 27 ARM64 — Apple Silicon

Rodzic: #192.

Sub-issues: 0/8 zamkniętych.

- #383 macOS ARM64: audyt kompatybilności Tauri, Rust, SDK i runnerów
- #384 macOS ARM64: natywna kompilacja GUI Workera
- #385 macOS ARM64: llama.cpp Metal i kontrola zasobów
- #386 macOS ARM64: Apple Keychain i cykl życia tokenów
- #387 macOS ARM64: ikona ICNS oraz pakiet .app i DMG
- #388 macOS ARM64: selektywne CI i cache zależności
- #389 macOS ARM64: kanały aktualizacji i integralność pakietów
- #390 macOS ARM64: staging E2E na fizycznym macOS 27

### #391 EPIC: Android Worker — Hardware Discovery, Telemetry & Resource-Aware Scheduling

Rodzic: #192.

Sub-issues: 0/2 zamkniętych.

- #375 Android Worker: raportowanie wersji aplikacji i historii aktualizacji
- #395 Android Worker: Benchmark wydajności inferencji

### #500 EPIC: Decentralizacja inferencji — Arena Worker-only bez modeli na VPS, opcjonalny Linux Worker

Sub-issues: 0/3 zamkniętych.

- #501 #500: Audyt i utworzenie implementacyjnych podzadań Worker-only
- #503 #500: Audyt wspólnego runtime inferencji Rust — bridge llama.cpp vs llama-cpp-2
- #504 #500: Wydzielenie wspólnego runtime inferencji Rust dla Workerów

### #505 EPIC: Android Worker — bezpieczne i obserwowalne buildy oraz modernizacja Gradle/Tauri

Sub-issues: 2/7 zamkniętych.

- #318 CI/VPS: automatyczne bezpieczne czyszczenie artefaktów kompilacji po zakończeniu jobów
- #507 #505 B — Android build: trwałe logi i rzeczywisty postęp Cargo/Gradle
- #509 #505 D — Android build: integracja obu workflow i odbiór cold/warm
- #631 #505 E — Android build: fizyczna kwalifikacja stagingu na GitHub-hosted runnerze
- #644 #505 F — Data-v2: jedna pula dyskowa, wersjonowane profile Android i jawny rollback

### #553 EPIC: Ewaluacja Turso Database jako potencjalnego następcy SQLite

Sub-issues: 0/6 zamkniętych.

- #554 #553 A: PoC Turso — zgodność SQL, API i ACID
- #555 #553 B: Benchmark SQLite, Turso, libSQL i DuckDB
- #556 #553 C: Turso — kompatybilność Rust/Python, Android ARM64, desktop, RAM i APK
- #557 #553 D: Turso — trwałość, wieloprocesowość i bezpieczeństwo kontraktów Workera
- #558 #553 E: Turso — offline, synchronizacja i odwracalność architektury
- #559 #553 F: ADR — końcowa decyzja o następcy SQLite

### #565 EPIC: Cross-platform Visual Preview — rzeczywiste podglądy aplikacji

Sub-issues: 3/6 zamkniętych.

- #568 #565 C — Visual Preview Android: rzeczywisty APK ARM64
- #570 #565 E — Visual Preview: końcowa regresja i odbiór
- #693 #565 F — Visual Preview: admission jednej fizycznej puli VPS i rezerwa R1

### #581 EPIC: Reorganizacja VPS — cykl życia wydań, retencja 3–5 i bezpieczny rollback

Sub-issues: 4/6 zamkniętych.

- #585 #581 D — Trwałe dane, backupy, logi i dowody
- #643 ArtifactRetirementV1 — trwałe wycofanie artefaktów HF i blokada ponownego pobrania

### #694 EPIC: Branch Lifecycle Cleanup — GitHub branches, worktree i odzyskiwalność Git

Sub-issues: 0/3 zamkniętych.

- #695 BLC-01 Recovery — odzyskiwalność BROKEN worktree i dowodów Git
- #696 BLC-02 Remote Branch Cleanup — kwalifikacja referencji GitHub
- #697 BLC-03 Local Lifecycle — retencja branchy, worktree i archiwów

### #698 EPIC: Python CI — Sharding & Resource Control

Sub-issues: 0/5 zamkniętych.

- #699 #698 S1 — Globalna kontrola współbieżności
- #700 #698 S2 — Deterministyczny podział testów
- #701 #698 S3 — Zbiorczy required check tests
- #702 #698 S4 — Deduplikacja push i pull_request
- #703 #698 S5 — Benchmark i końcowy odbiór

### #704 EPIC: Arena Graph Adapter — odczytowy graf EPIC, Issues i PR

Sub-issues: 0/6 zamkniętych.

- #705 AG-01: Arena Graph Adapter — Transport i izolacja read-only
- #706 AG-02: Arena Graph Adapter — Pełna paginacja i kompletność
- #707 AG-03: Arena Graph Adapter — Model grafu i zależności
- #708 AG-04: Arena Graph Adapter — Import macierzy P01–P86
- #709 AG-05: Arena Graph Adapter — Interaktywny dashboard
- #710 AG-06: Arena Graph Adapter — Bezpieczeństwo, regresje i odbiór

## Zależności „blocked by” (otwarte)

Issue po lewej czeka na Issue po prawej.

| Issue | Czeka na |
|---|---|
| #303 UI redesign 5/5: responsywność mobile, dostępność i końcowy audyt E2E | #359 |
| #309 Android Worker: natywne odtworzenie silnika i atomowe ACK checkpointu  | #295, #308 |
| #310 Android Worker: regresje awaryjne wznowienia checkpointu po aktualizac | #295, #308, #309 |
| #318 CI/VPS: automatyczne bezpieczne czyszczenie artefaktów kompilacji po z | #585, #644 |
| #320 Zweryfikować i zarejestrować Qwen2.5-0.5B-Instruct w Q4_K_M | #295 |
| #321 Zweryfikować i dodać MobileLLM-Flash do AI Chess Arena | #295 |
| #322 Zweryfikować i dodać LFM2 do AI Chess Arena | #295 |
| #323 Zweryfikować i zarejestrować Qwen2.5-0.5B-Instruct w Q4_0 | #295 |
| #324 Zweryfikować i dodać Tiny 2.1 do AI Chess Arena | #295 |
| #359 UI: rzeczywiste etapy zdalnej inferencji w karcie postępu partii | #295 |
| #373 Remote Worker: dodatkowa weryfikacja integracyjna bezpieczeństwa HTTP | #638, #639 |
| #380 Android Worker: audyt rozmiaru APK, optymalizacja llama.cpp i opcjonal | #295 |
| #384 macOS ARM64: natywna kompilacja GUI Workera | #383 |
| #385 macOS ARM64: llama.cpp Metal i kontrola zasobów | #295, #383, #384 |
| #386 macOS ARM64: Apple Keychain i cykl życia tokenów | #383, #384 |
| #387 macOS ARM64: ikona ICNS oraz pakiet .app i DMG | #384 |
| #388 macOS ARM64: selektywne CI i cache zależności | #383 |
| #389 macOS ARM64: kanały aktualizacji i integralność pakietów | #387 |
| #390 macOS ARM64: staging E2E na fizycznym macOS 27 | #384, #385, #386, #387, #388, #389 |
| #395 Android Worker: Benchmark wydajności inferencji | #295 |
| #451 LoRA: wspólny cykl życia treningu, checkpointy i blokada inferencji | #450, #616, #617, #618 |
| #452 LoRA: wspólne sterowanie treningiem i zakładka Windows | #450, #451 |
| #453 LoRA: wspólny eksport, Hugging Face Hub i opcjonalny GGUF | #450, #451, #452 |
| #454 LoRA: A/B trzech modeli niezależnie od backendu i regresja | #450, #451, #452, #453 |
| #464 Android Worker #243: integracja aktualizatora, odporność na awarie i r | #308, #309, #310, #375 |
| #473 Android Worker: końcowe fizyczne E2E po zamknięciu bieżącej kolejki | #295, #303, #318, #373, #395, #402, #434, #464, #487, #509, #512, #642 |
| #487 Android Worker: natywne i wewnętrzne centrum powiadomień, kategorie or | #644 |
| #498 FINAL: kompletna dokumentacja działania AI Chess Arena — ostatnie Issu | #190, #192, #243, #304, #307, #319, #374, #391, #473, #487, #500, #505 |
| #502 FUTURE: Worker — opcjonalny trening LoRA poza Windows (Android, Linux, | #190, #500 |
| #504 #500: Wydzielenie wspólnego runtime inferencji Rust dla Workerów | #295, #503 |
| #509 #505 D — Android build: integracja obu workflow i odbiór cold/warm | #507, #631, #644 |
| #555 #553 B: Benchmark SQLite, Turso, libSQL i DuckDB | #554 |
| #556 #553 C: Turso — kompatybilność Rust/Python, Android ARM64, desktop, RA | #554 |
| #557 #553 D: Turso — trwałość, wieloprocesowość i bezpieczeństwo kontraktów | #554 |
| #558 #553 E: Turso — offline, synchronizacja i odwracalność architektury | #554, #557 |
| #559 #553 F: ADR — końcowa decyzja o następcy SQLite | #554, #555, #556, #557, #558 |
| #570 #565 E — Visual Preview: końcowa regresja i odbiór | #568 |
| #617 LoRA C2: autoryzowany adapter wykonawczy Hugging Face / Gradio | #616, #618 |
| #619 LoRA C5: lokalny backend Windows (CUDA/CPU) — IMPLEMENTATION HOLD | #451, #618 |
| #640 #243 APK-A — kwalifikacja niezależnego CI ARM64 i zasobów wydawniczych | #509, #631 |
| #641 #243 APK-B — integracja autoryzowanego lifecycle Pre-release z main | #640 |
| #642 #243 APK-C — integracja readers-first/writer-last i recovery rejestru | #641 |
| #689 Tests: enforce index.html, web_panel_assets.py, and Browser E2E asset  | #676, #683, #684, #685 |
| #692 SEC/UI: RBAC panelu WWW — role Admin, Operator i Viewer | #512, #691 |
| #696 BLC-02 Remote Branch Cleanup — kwalifikacja referencji GitHub | #695 |
| #697 BLC-03 Local Lifecycle — retencja branchy, worktree i archiwów | #696 |
| #700 #698 S2 — Deterministyczny podział testów | #699 |
| #701 #698 S3 — Zbiorczy required check tests | #700 |
| #702 #698 S4 — Deduplikacja push i pull_request | #701 |
| #703 #698 S5 — Benchmark i końcowy odbiór | #702 |
| #706 AG-02: Arena Graph Adapter — Pełna paginacja i kompletność | #705 |
| #707 AG-03: Arena Graph Adapter — Model grafu i zależności | #706 |
| #708 AG-04: Arena Graph Adapter — Import macierzy P01–P86 | #707 |
| #709 AG-05: Arena Graph Adapter — Interaktywny dashboard | #708 |
| #710 AG-06: Arena Graph Adapter — Bezpieczeństwo, regresje i odbiór | #709 |
| #713 LoRA: odbiór live START — C1/C2 po lifecycle #451 | #451, #616, #617, #618 |

## Issue bez rodzica

Samodzielne z założenia albo bez jednoznacznego EPIC:

- #374 Walidacja pięciu modeli w Szachach Eliminacyjnych po #189
- #402 Dług techniczny: audyt i usunięcie ostrzeżeń kompilatorów oraz CI
- #434 SEC: triage i remediacja podatności zależności RustSec
- #473 Android Worker: końcowe fizyczne E2E po zamknięciu bieżącej kolejki
- #487 Android Worker: natywne i wewnętrzne centrum powiadomień, kategorie oraz deduplikacja
- #498 FINAL: kompletna dokumentacja działania AI Chess Arena — ostatnie Issue projektu
- #502 FUTURE: Worker — opcjonalny trening LoRA poza Windows (Android, Linux, macOS)
- #512 Android Worker: przebudować ekran główny i nawigację według zatwierdzonej makiety
- #548 Docs proposal: Wydania Android — rejestr i podpisywanie APK
- #549 Docs proposal: Hugging Face — audyt i dopuszczanie modeli
- #550 Docs proposal: Izolacja runtime i pochodzenie artefaktów
- #614 CI: przywrócenie etykietowania PR przez ograniczoną Actions Policy dla auto-label.yml
- #690 Tests: add deterministic invariant and stress tests for elimination chess and league scoring

## Uwagi

- #616 i #617 nie mają relacji „blocked by” #451, choć ich rzeczywisty START wymaga #451: odwrotna relacja już istnieje (#451 po #616–#618), a GitHub nie dopuszcza cykli. Warunek live START zapisano w #713.
- Łańcuchy AG-01→AG-06, S1→S5 i BLC-01→BLC-03 wynikają z numeracji podzadań.
- Przydział etykiet `kolejka:` pozostaje decyzją właściciela.
