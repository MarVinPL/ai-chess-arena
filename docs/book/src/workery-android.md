# Android Worker

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Status i zakres

Bramki jobów Android ARM64 dla PR i main: [generowana macierz](workery-platformy.md#bramki-z-kodu). Publiczny release Latest worker-v0.1.5 zawiera APK ARM64; versionCode 1006 wynika z odbioru [#461](https://github.com/MarVinPL/ai-chess-arena/issues/461). To dowód wydania, nie instalacji ani zgodności każdego aktualnego commita.

## Instalacja i konfiguracja

Do fizycznego odbioru stosować wyłącznie zatwierdzone, właściwie podpisane wydanie i konfigurację zgodną z koordynatorem. GUI zawiera obsługę poświadczeń, wersji i stanu urządzenia. Parowanie i autoryzacja: [mechanizmy wspólne](workery-wspolne.md). Artefakt kontrolnego CI nie jest autoryzowaną aktualizacją. Końcowy zestaw APK/backend oraz instalacja wymagają odbioru [#473](https://github.com/MarVinPL/ai-chess-arena/issues/473).

## Inferencja i modele

W kodzie znajdują się moduły osadzonego llama.cpp, natywnego executora, cyklu życia modelu, preflight, cache, pobierania i QUIC. Aktualną wartość źródłowej bramki natywnego dispatchu podaje [generowana macierz](workery-platformy.md#bramki-z-kodu). Według rozliczenia [#295](https://github.com/MarVinPL/ai-chess-arena/issues/295) domyślna ścieżka używa lokalnej usługi llama.cpp; działająca ścieżka bez Termux pozostaje do odbioru. Obecność modułu nie jest dowodem jego aktywacji. Zobacz [inferencję](workery-inferencja.md) i [telemetrię](workery-telemetria.md).

## Aktualizacje i diagnostyka

Kod rozdziela rozpoznanie kandydata, pobieranie, tożsamość pakietu, stan instalacji, dziennik i recovery. Aktualizacja wymaga właściwej weryfikacji pakietu i koordynatorowego zezwolenia; sam stan online lub deklaracja idle nie wystarcza. Podpisywanie i wydanie są odrębne od zwykłego CI (zobacz [CI/CD](ci-cd.md)). Testy feedu sprawdzają brak podawania starych kandydatów po awarii, współdzielenie odświeżenia i kontrolę paginacji, nie fizyczną instalację. Przy nierozliczonym STOP lub checkpoint obowiązuje [blokada odzyskiwania](workery-recovery.md). Lokalny trening poza Windows pozostaje odłożonym zakresem [#502](https://github.com/MarVinPL/ai-chess-arena/issues/502).

Źródła kodu i testów (main): [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/.github/workflows/worker-multiplatform.yml), [remote_worker_gui/src-tauri/src/android_native_executor.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_native_executor.rs), [remote_worker_gui/src-tauri/src/android_embedded_llama.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_embedded_llama.rs), [remote_worker_gui/src-tauri/src/android_model_lifecycle.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_model_lifecycle.rs), [remote_worker_gui/src-tauri/src/android_model_cache.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_model_cache.rs), [remote_worker_gui/src-tauri/src/android_model_quic.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_model_quic.rs), [remote_worker_gui/src-tauri/src/android_update_coordinator.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_update_coordinator.rs), [remote_worker_gui/src-tauri/src/android_update_identity.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_update_identity.rs), [android_release_feed.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/android_release_feed.py), [tests/test_android_release_feed.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_android_release_feed.py), [tests/test_android_release_registry.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_android_release_registry.py).

## Niezależny nadzorca STOP (#291)

Ścieżka nadzorowana wykorzystuje osobny pakiet Android z izolowanym executorem, wzajemną weryfikacją certyfikatów i UID oraz przekazaniem zweryfikowanego deskryptora GGUF przez Binder. Obie bramki wykonania są domyślnie wyłączone. Brak przypiętych produkcyjnych certyfikatów, niepodpisany nadzorca i nieodebrane fizycznie wykonanie nie pozwalają uznać tej ścieżki za gotową do instalacji lub dispatchu. Odbiór fizyczny pozostaje w #473; szczegóły w [recovery](workery-recovery.md#nadzorowany-stop-i-recovery-291).

## Udostępnianie telemetrii (#396)

Pomiary lokalne i transmisja do Areny mają odrębne kontrolki. Włączenie raportowania wymaga jawnego działania, potwierdzonej epoki i trwałego zapisu sesji. Raporty tylko na pierwszym planie, bez dodatkowego kolektora. Wyłączenie zatrzymuje lokalne próby przed uzgodnieniem z serwerem; status rozróżnia stan lokalny, potwierdzenie Areny i niepewność. Po restarcie procesu lub zmianie powiązania należy jawnie uzgodnić stan i ponownie wyrazić zgodę. Nie resetować danych aplikacji w celu obejścia niepewnego dziennika. [Telemetria](workery-telemetria.md#transport-i-zgoda-396) nie zastępuje STOP, ACK ani rezerwacji aktualizatora.

## Pasywny odczyt runtime (#394, etap 1)

Istniejąca diagnostyka `inspect_embedded_llama_engine` otrzymuje lokalny `runtime_snapshot` v1. Odróżnia dostępność ABI, fazę natywnego mostu, legacy generation i lokalną tożsamość właściciela sesji. Parametry efektywnego kontekstu pochodzą z getterów przypiętego llama.cpp, a nie deklarowanych ustawień sprzętu. Brak kontekstu, niestabilna obserwacja albo brak powiązania właściciela oznacza nieznane pola. Odczyt nie ładuje GGUF, nie inicjuje inferencji i nie wywołuje benchmarku. Obejmuje proces aplikacji; nie jest atestacją izolowanego executora ani potwierdzeniem gotowości Areny. Obie bramki wykonawcze pozostają wyłączone.

## Natywne preferencje zasobów (#398, etap A)

Wersjonowany magazyn v1 `worker-resource-preferences-v1.json` w prywatnym katalogu no-backup zapisuje żądane preferencje lokalnego operatora. Każdy z ośmiu limitów ma osobny stan configured/not_configured/unknown: rezerwy RAM i dysku, maksymalna pamięć wykonania, maksymalny kontekst i wątki, minimalna bateria, maksymalny stan termiczny i wymóg ładowania. Bajty są całkowite od 0 do 2^53−1; zero maksymalnej pamięci jest świadomym zakazem dodatniego zapotrzebowania. Kontekst i wątki: 1..2147483647, bateria 0..100, termika 0..6, ładowanie boolean. To granice reprezentacji/kontraktu, nie deklaracja obsługi wszystkich wartości przez runtime. Brak konfiguracji nie jest automatycznie zgodą na dowolne zużycie.

Etap A udostępnia natywne IPC `read_local_resource_preferences`, `initialize_local_resource_preferences` i `save_local_resource_preferences` tylko na Androidzie. Zapis przyjmuje dokładną poprzednią rewizję i ścisły dokument JSON desired, bez arbitralnych wartości limitów. Lokalny monitoring jest jedynym polem migrowanym z dotychczasowego WebView: tylko dosłowne "1" oznacza ON, pozostałe wartości OFF; istniejący rekord nie jest nadpisywany migracją. Etap B dopiero po odczycie trwałego rekordu przełączy UI i usunie stary klucz. Stare suwaki i stan raportowania nie są migrowane. Nie zmieniono dotychczasowego UI ani kolektora.

## Integracja preferencji z panelem (#398, etap B)

Panel Android zastępuje poglądowe suwaki osiem razy wersjonowanymi stanami limitów, z etykietami i jednostkami. Wartości żądane w edytorze, zapisane w natywnym rekordzie oraz niezweryfikowane zastosowanie przez runtime są rozdzielone. Walidacja UI nie zastępuje zamkniętego schematu Rust; błędna wartość wskazuje pole i przenosi fokus. Zapis działa offline. Konflikt CAS lub brak potwierdzenia nie nadpisuje nowszej rewizji ani nie odtwarza poprzednich deklaracji; wymagany jest ponowny odczyt. Wczytanie natywnych preferencji obejmuje potwierdzony odczyt zwrotny przed usunięciem jedynego migrowanego klucza localStorage; awaria pozostawia stary klucz, ale nie uruchamia pomiarów. Brak pliku oznacza inicjalizację z unknown limitami. Nie migrujemy suwaków ani zgody raportowania. Background nadal nieobsługiwany.

## Automatyczna kompilacja bez dystrybucji (#441 A)

PR i main wykonują pełne kontrolne buildy Android ARM64, z podpisem debug, kontrolą historycznego certyfikatu, wersji i sumy SHA-256, bez publikacji APK. Wynik compile-only nie stanowi wydania, autoryzacji instalacji ani dowodu fizycznego działania Workera. Autoryzowany Trusted Release nadal odrębny; nie zmienia się wersjonowanie, rejestr ani chronione klucze.

## Kreator Latest i Pre-release (#463, etapy 1–4A)

Oba kanały korzystają z jednego przypiętego kandydata. Panel pokazuje tag, versionCode i rozmiar, na żądanie ograniczony opis wydania oraz osobne potwierdzenia pobrania i instalacji. Zmiana wyboru unieważnia stare odpowiedzi i potwierdzenia. Submitted oznacza przekazanie do Androida, nie zainstalowanie; systemowa zgoda i późniejsza rekoncyliacja pozostają wymagane. Instalacja nadal wymaga idle_confirmed; ścieżka przerwanego zadania nie została włączona.

## Jedna ścieżka PackageInstaller po zweryfikowanym STOP (#463, 4B2)

Po osobnym potwierdzeniu instalacji i natywnej weryfikacji przypiętego APK istniejąca komenda może w przyszłości użyć dokładnego nadzorowanego ACK B1 zamiast idle_confirmed. Wymaga braku lokalnej generacji, nierozliczonego STOP/handoff, wcześniejszej sesji i aktywnych GGUF. Nie inicjuje STOP i nie oblicza idle z unknown. Przygotowanie sesji, trwały zapis PendingInstall, ponowna autoryzacja dokładnej rezerwacji i ostateczne sprawdzenie terminu poprzedzają jedno istniejące commit_staged_session. Systemowa zgoda Androida pozostaje niezależna. Kod nowej ścieżki jest domyślnie wyłączony; dotychczasowa instalacja bezczynna zachowana.

## Spójne dowody rekoncyliacji (#463, B3.1A)

Przed nową rezerwacją natywny instalator odrzuca każdą widoczną albo niejednoznaczną wcześniejszą sesję. Rekoncyliacja wykorzystuje istniejące `android_update_install_evidence::collect`: powtórny odczyt PackageManager, czasu instalacji, własnych sesji i callbacku. Wymaga historycznego certyfikatu, jednego signera, właściwej wersji i dokładnego session ID. Terminalny sukces wymaga statusu 0 i docelowego versionCode, a anulowanie/błąd statusu 1–8 i zachowanej poprzedniej wersji, bez widocznej sesji. Brak lub konflikt callbacku zatrzymuje release również przy oczekiwanej wersji. To lokalny dowód, nie atestacja serwera ani fizyczny test Androida.

## Trwały zamiar sesji i recovery pre-commit (#463, B3.1B)

Przed createSession istniejący zaszyfrowany PendingHold przechowuje wersjonowany zamiar: release, SHA-256, wersje, generację poświadczenia, zweryfikowany stan PackageManager i poprzedni callback oraz losową korelację. Android SessionParams otrzymuje lokalny URN referrera (nie sekret, nie adres pobrania ani atestacja); getMySessions, owner/target, tryb pełnej pojedynczej niestaged instalacji, getReferrerUri i isCommitted muszą być zgodne. Po createSession natywny callback zapisuje i odczytuje dokładny PendingInstall przed openWrite. Nie ma ponownego commit po restarcie, a błąd kopiowania zachowuje blokadę. Systemowa zgoda jest jawnie wymagana. API referrera musi zostać sprawdzone na rzeczywistym urządzeniu w #473; brak lub zmiana metadanych blokują operację.
