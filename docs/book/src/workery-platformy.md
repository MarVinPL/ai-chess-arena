# Macierz platform i dowodów

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Bramki z kodu

Poniższy blok jest deterministycznie sprawdzany względem źródeł bieżącego commita. Rozpoznaje wyłącznie jawnie obsługiwane warunki jobów, nie przewiduje wyniku CI ani nie potwierdza dostępności platformy. Wersje manifestów: [rozdział nadrzędny](workery.md#aplikacja-i-kontrakt).

<!-- BEGIN generated: worker-ci-gates -->

| Job / platforma | Bramka w kodzie |
| --- | --- |
| Linux | Blokada literalna false |
| Windows | Warunkowa selekcja |
| Android — PR | Warunkowa selekcja |
| Android — main | Warunkowa selekcja (push / ręczna kwalifikacja) |
| macOS Apple Silicon | Brak osobnego joba w tym workflow |

Stała źródłowa `NATIVE_DISPATCH_ENABLED`: **true**.

<!-- END generated: worker-ci-gates -->

## Snapshot wydania i odbioru

Stan z 02.12.2026 z aktualizacją dowodów Windows z 12.12.2026. Nie jest to dynamiczny monitoring ani potwierdzenie instalacji.

| Platforma | Wydanie / odbiór |
| --- | --- |
| [Android ARM64](workery-android.md) | Latest worker-v0.1.5 ARM64; versionCode 1006 według [#461](https://github.com/MarVinPL/ai-chess-arena/issues/461); [#295](https://github.com/MarVinPL/ai-chess-arena/issues/295) i [#473](https://github.com/MarVinPL/ai-chess-arena/issues/473) otwarte |
| [Windows](workery-windows.md) | [#381](https://github.com/MarVinPL/ai-chess-arena/issues/381): kontrolny EXE zweryfikowany na 22555f93, odbiór docelowej konfiguracji w toku |
| [Linux](workery-linux.md) | Wstrzymany; brak dowodu aktualnego wydania i instalacji |
| [macOS Apple Silicon ARM64](workery-macos.md) | Planowany, pauza [#382](https://github.com/MarVinPL/ai-chess-arena/issues/382), fizyczny [#390](https://github.com/MarVinPL/ai-chess-arena/issues/390) NOT VERIFIED |

## Jak interpretować dowody

- Manifest: wersja projektu z kodu, dostępna w [rozdziale nadrzędnym](workery.md#aplikacja-i-kontrakt).
- CI: definicja i warunki uruchomienia joba, nie dowód zbudowania artefaktu.
- Build: wynik dla dokładnego SHA, zidentyfikowany plik i digest; cache HIT lub skipped nie zastępują builda.
- Wydanie: osobno zweryfikowany publiczny release i jego metadane; nie dowód instalacji.
- Fizyczny odbiór: test na uzgodnionym urządzeniu i zestawie wersji, z wymaganymi scenariuszami.

Android release zweryfikowano przez publiczne [metadane Latest](https://github.com/MarVinPL/ai-chess-arena/releases/tag/worker-v0.1.5) i dowód w [#461](https://github.com/MarVinPL/ai-chess-arena/issues/461); w etapie dokumentacji nie pobierano APK. Aktualizować snapshot wraz z zatwierdzonymi zmianami w main i osobnymi dowodami platform; nie przenosić funkcji z otwartych PR jako zrealizowanych. Wspólny proces build/release: [CI/CD](ci-cd.md).

Źródła kodu i testów (main): [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/.github/workflows/worker-multiplatform.yml), [.github/workflows/worker-rust-tests.yml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/.github/workflows/worker-rust-tests.yml), [remote_worker_gui/src-tauri/src/android_native_executor.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_native_executor.rs), [android_release_feed.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/android_release_feed.py), [tests/test_worker_platform_icons.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_worker_platform_icons.py), [tests/test_android_release_registry.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_android_release_registry.py).

## Granica nadzorowanego dispatchu (#291)

Oprócz generowanej powyżej bramki NATIVE_DISPATCH_ENABLED kod Android zawiera osobną stałą SUPERVISOR_HANDOFF_ENABLED, ustawioną na false (natywny dispatch działa w procesie aplikacji, bez nadzorcy). Kontrolna kompilacja nadzorcy i kontraktu Binder nie jest dowodem aktywacji ani podpisanego wydania osobnego pakietu. Nie zmienia statusu Windows, Linux i macOS Apple Silicon ani wymagań fizycznego odbioru #473. Zobacz [walidację nadzorcy](ci-cd.md#walidacja-nadzorcy-stop).

## Diagnostyka natywnego Androida (#394)

Etap 1 dodaje pasywny odczyt fazy, build identity i efektywnego kontekstu istniejącego mostu. Nie zmienia macierzy platform, flag dispatchu, ręcznego benchmarku ani przekazania do nadzorcy. Kontrolna kompilacja nie jest testem fizycznym ani wydaniem APK.

## Polityka Android CI (#441 A)

Joby Android PR i main zachowują selektywne rzeczywiste buildy, ale nie udostępniają plików APK. Zmiana jednego z dwóch plików polityki selektywnego/reusable Android CI uruchamia Android także bez zmiany kodu aplikacji. Linux pozostaje wstrzymany. Windows korzysta z selekcji źródeł. Retencja desktopu jest bez zmian, kompilacja Android nie zastępuje istniejącego artefaktu. Osobny release wymaga dotychczasowej autoryzacji.

## Zakres bramki zasobów Android (#295)

Bramka etapu A dotyczy istniejącego natywnego wykonawcy i przygotowania modeli Android. Nie zmienia polityki Windows, Linux, macOS ani legacy Termux; nie deklaruje zastosowania limitów w tych środowiskach. Wszystkie flagi natywnego wykonania i benchmarku pozostają wyłączone.

## Zakres estymatora #295

Analiza jest przeznaczona dla zreviewowanej polityki natywnego Android CPU ARM64, a nie dla Termux, Windows, Linux czy macOS. Współdzielone testy hosta nie dowodzą rzeczywistych alokacji na urządzeniu.

Pomiar wejść #442 działa w wybranym przez istniejący selektor jobie Android ARM64, zarówno dla PR, jak i dla main. Przy niedostępnym pomiarze job kontynuuje kompilację.

Job Android zapisuje w logu także pomiary zainstalowanych narzędzi i drzewa node_modules. Inwentarz służy do kwalifikacji wejść przed uruchomieniem selektora BUILD/REUSE.

## Przypięte narzędzia kompilacji (#508)

Docelowe wspólne przypięcia CI/VPS to Node.js 26.15.1 LTS, npm/npx 12.2.3 i Rust/Cargo 1.100.1. Zmiana deklaracji w jobach Linux/Windows nie wznawia tych platform, ich warunki pause zachowano. Kontrole Rust i Android nadal nie publikują aplikacji ani nie zmieniają jej wersji; odbiór rzeczywistego builda i regresji pozostaje w istniejącym EPIC #505.

Wybór Rust/Cargo odbywa się przez rustup bez zewnętrznej akcji, a oddzielny manualny tryb toolchain_only sprawdza Linux/Windows bez kompilacji i bez wznowienia zatrzymanych buildów.

C5.2C synchronizuje źródłowo Node 26.15.0 LTS; nie oznacza instalacji na VPS ani odbioru runtime platform desktopowych.

## Przypięcie akcji cache Rust (#335, B1)

Windows i aktywne ścieżki Android używają bezpośrednio przypiętej akcji Rust Cache 2.9.3. Linux pozostaje w pauzie; B1 nie zmienia selekcji platform, kluczy cache, podpisywania ani publikacji.

B2.2 + #635: osobne domeny PR/main i pełny fingerprint w `prefix-key`. Android oraz `rust-tests` zachowują dotychczasowy tryb (`cache-targets: false`, brak zapisu). Dla Windows (#635) odblokowano `cache-targets: true`, weryfikację zakresu `windows-main` oraz fail-closed zapis na `push` do `main` po odczycie budżetu GitHub Actions Cache ≤ 8 GB (`actions: read`); `windows-pr` przywraca cache z prefiksu `windows-main` w trybie read-only (`save-if: false`). Kompilacja Windows buduje wyłącznie binarkę (`-- --bin ai-chess-arena-worker`) z best-effort wykluczeniem Windows Defender. Linux i historyczne joby pozostają bez zmian.


## Ręczna kwalifikacja Android ARM64 (#623 D2)

Ręczna ścieżka exact-main w istniejącym callerze wybiera tylko ARM64,
z zachowaniem pauzy desktopu, automatycznych filtrów PR/push i dotychczasowej
polityki compile-only. Nie zmienia stanu runtime, uprawnień instalatora ani
retencji platform. Odbiór rzeczywistej kolejki i bramek wydania pozostaje HOLD.

## Stabilizacja buildów Windows i Android po aktualizacji toolchainu (#645)

W jobie Windows (`worker-multiplatform.yml`) kompilacja wywołuje lokalne `.\node_modules\.bin\tauri.cmd build --no-bundle -- --bin ai-chess-arena-worker` bezpośrednio po `npm ci`, ponieważ `npx` z `npm 12.2.3` usuwa separator `--` przed argumentami Cargo. W bootstrapie natywnego toolchainu Android (`scripts/native_android_toolchain.py`) preinstalowane NDK `30.0.16248370` na runnerze jest używane bez nadpisywania wyłącznie po przejściu pełnej weryfikacji SHA-256 (`verify_ndk`).

W ścieżce compile-only Android (`android-worker-apk.yml`, #652) krok `Verify signature and SHA-256` buforuje wyjście `apksigner verify --print-certs` przed parsowaniem skrótu certyfikatu w `awk`, eliminując wyścig `SIGPIPE` pod `pipefail` bez zmiany selekcji platform ani bramek wydania.

## Aktualizator Windows (#724)

Konfiguracja Tauri zawiera sekcję `plugins.updater` z kluczem publicznym właściciela (minisign, ID `FF40658E0BC01354`, od 20.12.2026), więc aktualizator działa tylko na Windows: sprawdza wydania, a od etapu 3 po kliknięciu użytkownika pobiera, weryfikuje i instaluje wskazaną wersję. Rejestracja jest możliwa wyłącznie na Windows; Linux (wstrzymany) i macOS (planowany) jej nie mają. `bundle.active` pozostaje `false`, więc CI nadal buduje tylko niepodpisany EXE. Instalator NSIS i podpisywanie to kolejne etapy [#724](https://github.com/MarVinPL/ai-chess-arena/issues/724).

## Instalator Windows (#724, etap 2a)

Bundling jest włączony tylko nakładką `tauri.windows.conf.json`; bazowa konfiguracja dalej ma `bundle.active=false`. CI Windows buduje i testuje (cicha instalacja/deinstalacja) niepodpisany instalator NSIS. To dowód kompilacji i instalowalności na hostowanym runnerze, nie odbiór na fizycznym Windows ani wydanie.

## Opcjonalny silnik nord w APK (#861)

Build Android CI i zaufane wydanie dołączają `libnord_engine.so` (plik wykonywalny PIE z przypiętego commitu `off-grid-ai/qwen4-phone@1dab7b5`, NDK r30, ARM64, strony 16 KiB). Silnik jest wyłączony, dopóki użytkownik go nie włączy w aplikacji; wydanie APK z nim nadal wymaga zwykłej decyzji właściciela. Windows i Linux go nie zawierają.

## Kanały aktualizacji według platformy

Windows: dwa manifesty (`worker-windows-stable`, `worker-windows-nord`), instalacja przez instalator NSIS, opcjonalnie automatyczna. Android zachowuje własną ścieżkę APK bez zmian; Linux (wstrzymany) i macOS (planowany) nie mają aktualizatora.
