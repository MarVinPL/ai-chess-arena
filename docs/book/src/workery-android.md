# Android Worker

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Status i zakres

Bramki jobów Android ARM64 dla PR i main: [generowana macierz](workery-platformy.md#bramki-z-kodu). Publiczny release Latest worker-v0.1.5 zawiera APK ARM64; versionCode 1006 wynika z odbioru [#461](https://github.com/MarVinPL/ai-chess-arena/issues/461). To dowód wydania, nie instalacji ani zgodności każdego aktualnego commita.

## Instalacja i konfiguracja

Do fizycznego odbioru stosować wyłącznie zatwierdzone, właściwie podpisane wydanie i konfigurację zgodną z koordynatorem. GUI zawiera obsługę poświadczeń, wersji i stanu urządzenia. Parowanie i autoryzacja: [mechanizmy wspólne](workery-wspolne.md). Artefakt kontrolnego CI nie jest autoryzowaną aktualizacją. Końcowy zestaw APK/backend oraz instalacja wymagają odbioru [#473](https://github.com/MarVinPL/ai-chess-arena/issues/473).

## Inferencja i modele

W kodzie znajdują się moduły osadzonego llama.cpp, natywnego executora, cyklu życia modelu, preflight, cache, pobierania i QUIC. Aktualną wartość źródłowej bramki natywnego dispatchu podaje [generowana macierz](workery-platformy.md#bramki-z-kodu). Według rozliczenia [#295](https://github.com/MarVinPL/ai-chess-arena/issues/295) domyślna ścieżka używa lokalnej usługi llama.cpp; działająca ścieżka bez Termux pozostaje do odbioru. Obecność modułu nie jest dowodem jego aktywacji. Od #829, gdy natywny dispatch jest włączony, telefon zgłasza gotowość (`/ready`, protokół 4) wyłącznie dla modelu zapisanego w `worker-native-ready.json` po zweryfikowanym przygotowaniu do prywatnego cache (nazwa pliku = SHA-256, zgodność rozmiaru, i-węzła i czasu modyfikacji), a nie dla aliasu z usługi Termux. Pełne SHA-256 jest ponownie sprawdzane przed załadowaniem modelu. Bez takiego modelu Worker pokazuje komunikat o braku pobranego modelu. Przy wyłączonej fladze zachowanie się nie zmienia (alias Termux, protokół 3). Od 21.12.2026 natywny dispatch jest włączony w kodzie: zadania v4 liczy wbudowany llama.cpp w procesie aplikacji, po sprawdzeniu wolnej RAM; nadzorca (handoff) pozostaje wyłączony. Działa to dopiero od następnego APK, a granie na telefonie po stronie serwera włącza osobno globalna zmienna `ARENA_PHONE_INFERENCE_ENABLED`. Fizyczny test na telefonie jest wymagany przed użyciem w turniejach. Zobacz [inferencję](workery-inferencja.md) i [telemetrię](workery-telemetria.md).

## Aktualizacje i diagnostyka

Kod rozdziela rozpoznanie kandydata, pobieranie, tożsamość pakietu, stan instalacji, dziennik i recovery. Aktualizacja wymaga właściwej weryfikacji pakietu i koordynatorowego zezwolenia; sam stan online lub deklaracja idle nie wystarcza. Podpisywanie i wydanie są odrębne od zwykłego CI (zobacz [CI/CD](ci-cd.md)). Testy feedu sprawdzają brak podawania starych kandydatów po awarii, współdzielenie odświeżenia i kontrolę paginacji, nie fizyczną instalację. Przy nierozliczonym STOP lub checkpoint obowiązuje [blokada odzyskiwania](workery-recovery.md). Lokalny trening poza Windows pozostaje odłożonym zakresem [#502](https://github.com/MarVinPL/ai-chess-arena/issues/502).

Nieudane „Uzgodnij dzienniki aktualizacji” podaje krok i pierwszy niespełniony warunek stanu instalatora Androida ([#901](https://github.com/MarVinPL/ai-chess-arena/issues/901)), bez tokenu i identyfikatorów; same warunki się nie zmieniły. Zamiar uzgodnienia zapisany przez próbę, która nie doszła do zapisu pary (np. na starszej wersji aplikacji, zanim administrator zatwierdził stan bazowy), jest po aktualizacji przenoszony na bieżącą wersję z tym samym nonce; wcześniej blokował uzgodnienie na stałe ([#908](https://github.com/MarVinPL/ai-chess-arena/issues/908)). Inny token albo częściowo zapisana para nadal blokują, z nazwanym powodem.

Aplikacja testowa (build z `ARENA_TEST_APP_UPDATES=1`) przyjmuje w dziennikach wyłącznie własny pakiet `…worker.nord` i klucz testowy, więc można w niej uzgodnić dzienniki i pobrać GGUF przed oficjalnym wydaniem ([#913](https://github.com/MarVinPL/ai-chess-arena/issues/913)). Kanał oficjalnych aktualizacji w tym buildzie odmawia; oficjalne APK się nie zmienia.

Źródła kodu i testów (main): [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/.github/workflows/worker-multiplatform.yml), [remote_worker_gui/src-tauri/src/android_native_executor.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_native_executor.rs), [remote_worker_gui/src-tauri/src/android_embedded_llama.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_embedded_llama.rs), [remote_worker_gui/src-tauri/src/android_model_lifecycle.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_model_lifecycle.rs), [remote_worker_gui/src-tauri/src/android_model_cache.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_model_cache.rs), [remote_worker_gui/src-tauri/src/android_model_quic.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_model_quic.rs), [remote_worker_gui/src-tauri/src/android_update_coordinator.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_update_coordinator.rs), [remote_worker_gui/src-tauri/src/android_update_identity.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_update_identity.rs), [android_release_feed.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/android_release_feed.py), [tests/test_android_release_feed.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_android_release_feed.py), [tests/test_android_release_registry.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_android_release_registry.py).

## Pasywna diagnostyka poświadczeń (#465)

Profil CredentialDiagnosticV1 pokazuje ostatni opublikowany wynik zwykłego natywnego odczytu tokenu w bieżącym procesie. Ręczne IPC `inspect_worker_credential_diagnostic` czyta wyłącznie atomową obserwację z RAM: bez otwierania SharedPreferences/Keystore, odszyfrowywania, ponowienia odczytu, dzienników i sieci. Po restarcie albo przy niejednoznacznym dowodzie wynik to UNKNOWN. Starszy poprawnie odszyfrowany format pozostaje zablokowany (LEGACY_UNBOUND oznacza zgodność składniową, nie dowód pochodzenia); MISSING i KEY_MISSING nie są emitowane w tym profilu. COMMIT_UNCERTAIN dotyczy wspólnej niepewności zapisu, nie jest dowodem awarii konkretnego rekordu. Diagnostyka nie zmienia zgód, gotowości, tożsamości, STOP ani ścieżek aktualizacji i nie jest bieżącym stanem lub autoryzacją. Nie resetować danych aplikacji; migracja starszego poświadczenia pozostaje poza tym zakresem, ale „Usuń token” (`delete_credential`) usuwa wyłącznie goły token zapisany przez Workera 0.1.5 (nieparsowalny jako rekord, a składniowo poprawny), po czym można zarejestrować świeży token. Każdy inny nieczytelny lub nieprawidłowy rekord nadal blokuje usunięcie. Po „Usuń token” można zapisać nowy także wtedy, gdy dzienniki aktualizacji są już uzgodnione, o ile obie pozycje są puste i nie trwa rezerwacja, zwolnienie ani raport STOP; błąd zapisu widać obok przycisku. Fizyczny odbiór #473 pozostaje odrębny.

Wskazanie diagnostyczne jest unieważniane również po zakończeniu istniejącego zapisu, usunięcia i odświeżenia stanu tokenu (także przy błędzie). Nie uruchamia to żadnej dodatkowej operacji natywnej.

## Niezależny nadzorca STOP (#291)

Ścieżka nadzorowana wykorzystuje osobny pakiet Android z izolowanym executorem, wzajemną weryfikacją certyfikatów i UID oraz przekazaniem zweryfikowanego deskryptora GGUF przez Binder. Obie bramki wykonania są domyślnie wyłączone. Brak przypiętych produkcyjnych certyfikatów, niepodpisany nadzorca i nieodebrane fizycznie wykonanie nie pozwalają uznać tej ścieżki za gotową do instalacji lub dispatchu. Odbiór fizyczny pozostaje w #473; szczegóły w [recovery](workery-recovery.md#nadzorowany-stop-i-recovery-291).

## Udostępnianie telemetrii (#396)

Pomiary lokalne i transmisja do Areny mają odrębne kontrolki. Od #1037 raportowanie włącza się domyślnie, gdy telefon ma poświadczenie Areny i nikt jeszcze nie zdecydował inaczej; nadal wymaga potwierdzonej epoki i trwałego zapisu sesji. Wcześniejsze wyłączenie, także przed pierwszym połączeniem, zostaje zachowane. Raporty tylko na pierwszym planie, bez dodatkowego kolektora. Wyłączenie zatrzymuje lokalne próby przed uzgodnieniem z serwerem; status rozróżnia stan lokalny, potwierdzenie Areny i niepewność. Po restarcie aplikacji raportowanie wraca samo, jeśli Arena potwierdzi tę samą, nadal aktywną zgodę dla tego samego powiązania. Wyłączenie obowiązuje także po restarcie, nawet gdy aplikację zamknięto w trakcie. Po zmianie powiązania należy jawnie uzgodnić stan i ponownie wyrazić zgodę. Nie resetować danych aplikacji w celu obejścia niepewnego dziennika. Próbka zasobów zawiera też [temperaturę baterii w °C i nagrzanie względem progu ograniczania](workery-telemetria.md#temperatura-baterii-i-nagrzanie), odczytane bez dodatkowych uprawnień. [Telemetria](workery-telemetria.md#transport-i-zgoda-396) nie zastępuje STOP, ACK ani rezerwacji aktualizatora.

## Pasywny odczyt runtime (#394, etap 1)

Istniejąca diagnostyka `inspect_embedded_llama_engine` otrzymuje lokalny `runtime_snapshot` v1. Odróżnia dostępność ABI, fazę natywnego mostu, legacy generation i lokalną tożsamość właściciela sesji. Parametry efektywnego kontekstu pochodzą z getterów przypiętego llama.cpp, a nie deklarowanych ustawień sprzętu. Brak kontekstu, niestabilna obserwacja albo brak powiązania właściciela oznacza nieznane pola. Odczyt nie ładuje GGUF, nie inicjuje inferencji i nie wywołuje benchmarku. Obejmuje proces aplikacji; nie jest atestacją izolowanego executora ani potwierdzeniem gotowości Areny. Obie bramki wykonawcze pozostają wyłączone.

## Natywne preferencje zasobów (#398, etap A)

Wersjonowany magazyn v1 `worker-resource-preferences-v1.json` w prywatnym katalogu no-backup zapisuje żądane preferencje lokalnego operatora. Każdy z ośmiu limitów ma osobny stan configured/not_configured/unknown: rezerwy RAM i dysku, maksymalna pamięć wykonania, maksymalny kontekst i wątki, minimalna bateria, maksymalny stan termiczny i wymóg ładowania. Bajty są całkowite od 0 do 2^53−1; zero maksymalnej pamięci jest świadomym zakazem dodatniego zapotrzebowania. Kontekst i wątki: 1..2147483647, bateria 0..100, termika 0..6, ładowanie boolean. To granice reprezentacji/kontraktu, nie deklaracja obsługi wszystkich wartości przez runtime. Brak konfiguracji nie jest automatycznie zgodą na dowolne zużycie.

Etap A udostępnia natywne IPC `read_local_resource_preferences`, `initialize_local_resource_preferences` i `save_local_resource_preferences` tylko na Androidzie. Zapis przyjmuje dokładną poprzednią rewizję i ścisły dokument JSON desired, bez arbitralnych wartości limitów. Lokalny monitoring jest domyślnie włączony; przy pierwszej inicjalizacji wyłącza go tylko dosłowne "0" z dotychczasowego WebView. Rekord z „wyłączone” zapisany przez wersję, w której domyślne było OFF, jest włączany jeden raz, z zachowaniem limitów. Pusty plik `worker-resource-preferences-v1.monitoring-default-on` obok rekordu oznacza, że to już zrobiono, więc późniejsze wyłączenie przez operatora pozostaje. Starszego domyślnego „wyłączone” nie da się odróżnić od świadomego. Udostępnianie Arenie nadal wymaga osobnej zgody. Etap B dopiero po odczycie trwałego rekordu przełączy UI i usunie stary klucz. Stare suwaki i stan raportowania nie są migrowane. Nie zmieniono dotychczasowego UI ani kolektora.

## Integracja preferencji z panelem (#398, etap B)

Panel Android zastępuje poglądowe suwaki osiem razy wersjonowanymi stanami limitów, z etykietami i jednostkami. Wartości żądane w edytorze, zapisane w natywnym rekordzie oraz niezweryfikowane zastosowanie przez runtime są rozdzielone. Walidacja UI nie zastępuje zamkniętego schematu Rust; błędna wartość wskazuje pole i przenosi fokus. Zapis działa offline. Konflikt CAS lub brak potwierdzenia nie nadpisuje nowszej rewizji ani nie odtwarza poprzednich deklaracji; wymagany jest ponowny odczyt. Wczytanie natywnych preferencji obejmuje potwierdzony odczyt zwrotny przed usunięciem jedynego migrowanego klucza localStorage; awaria pozostawia stary klucz, ale nie uruchamia pomiarów. Brak pliku oznacza inicjalizację z unknown limitami. Nie migrujemy suwaków ani zgody raportowania. Background nadal nieobsługiwany.

## Automatyczna kompilacja bez dystrybucji (#441 A)

PR i main wykonują pełne kontrolne buildy Android ARM64 w wariancie release, z jednorazowym podpisem debug runnera, kontrolą historycznego certyfikatu, wersji i sumy SHA-256, bez publikacji APK. Wynik compile-only nie stanowi wydania, autoryzacji instalacji ani dowodu fizycznego działania Workera. Autoryzowany Trusted Release nadal odrębny; nie zmienia się wersjonowanie, rejestr ani chronione klucze.

## Natywne bramki preferencji (#295, etap A)

W istniejącym magazynie #398 natywna operacja odczytuje typowany snapshot ośmiu limitów i rewizję. Brak pliku, korupcja, stan niepewny lub nieznana obowiązkowa rezerwa oznaczają odmowę. Przygotowanie i ponowne użycie wymagają jawnej rezerwy dysku i rozstrzygniętych preferencji baterii, termiki i ładowania; nie wymagają jeszcze estymacji RAM potrzebnej dla inferencji. Efektywna rezerwa dysku to wartość wpisana przez operatora, także mniejsza od domyślnej, a gdy nikt jej nie ustawił, 3 GB (3·10⁹ bajtów). Do wersji 0.1.32 obowiązywało minimum 10 GiB. Rezerwa jest wspólna dla HTTPS i QUIC/JNI. Istniejąca ścieżka HTTPS sprawdza rezerwę także przed i po pełnej weryfikacji cache; HttpEngine nadal odmawia nadpisania istniejącego modelu. Nie uruchamiamy automatycznego GC lub transferu. Od #910 rekord, którego nikt nigdy nie ustawiał (wszystkie osiem pozycji `unknown`), działa z wartościami domyślnymi: rezerwa dysku 3 GB, rezerwa RAM 0 (obowiązuje dolna granica 512 MiB), pozostałe limity `not_configured`; formularz pokazuje te wartości. Każdy ręczny wybór zostaje bez zmian, a korupcja i stan niepewny nadal oznaczają odmowę. Od #923 każde pole, którego nikt nie ustawił (stan „Nieznany”), przy wykonaniu przyjmuje osobno wartość domyślną: rezerwa dysku 3 GB, rezerwa RAM 0 (obowiązuje minimum 512 MiB), limity opcjonalne „świadomie nieskonfigurowane”. Rezerwa zapisana jako „świadomie nieskonfigurowana” także przyjmuje tę wartość domyślną: oznacza brak dodatkowej rezerwy operatora i nie blokuje przygotowania modelu. Wartości zapisane jawnie pozostają bez zmian.

Load, inferencja i benchmark dodatkowo wymagają jawnej rezerwy RAM, zgodności stałego kontekstu 2048 i co najmniej dwóch wątków oraz znanego limitu pamięci. Od 21.12.2026 (praktyczna ścieżka #295) zamiast estymatora działa sprawdzenie przed startem: GGUF do 16 GiB (od #905; wcześniej 3 GiB) i wolna RAM Androida (`availMem`, `lowMemory`) co najmniej rozmiar + 512 MiB + 1/8 rozmiaru + rezerwa RAM (min. 512 MiB); inaczej zadanie kończy się błędem `model_too_large`, `insufficient_memory` lub `memory_unknown` przed otwarciem modelu. Szczegóły w [inferencji](workery-inferencja.md). Zero maksymalnej pamięci odmawia dodatniego zapotrzebowania. Nie zmieniono parametrów C++ ani flag. Nie deklarujemy zastosowania rewizji ani twardego limitu alokacji. Legacy Termux nie jest dowodem egzekwowania tych limitów; izolowany nadzorca pozostaje nieaktywny i nie ma jeszcze kontraktu applied.

## Ograniczony estymator pamięci (#295, etap B)

W ramach istniejącego przygotowania GGUF, dopiero po dołączeniu transportu oraz pełnym lokalnym readback SHA-256/rozmiaru/magic, ten sam deskryptor dostarcza metadane do ograniczonej analizy. Nie otwieramy dodatkowego pliku, nie uruchamiamy llama.cpp, nie pobieramy modelu dla estymacji, nie przechowujemy dodatkowego cache i nie uruchamiamy pollingu. Wynik należy wyłącznie do tego odczytu i konkretnego artefaktu (model/version/decision/digest/size), nie dowodzi aktualnego cache ani applied revision. Istniejące IPC `prepare_reserved_phone_gguf` zwraca obiekt z dotychczasowym statusem `prepared_local_hold_retained` i lokalnym `memory_estimate` zamiast samego statusu tekstowego; istniejący panel nie wywołuje tej komendy. Nie dodano komendy, HTTP ani raportowania. Hold nadal pozostaje u koordynatora.

Obsługiwany podzbiór to GGUF v3 little-endian, jeden plik, alignment 32, zwykła architektura llama ze skalarnymi wymiarami, bez specjalnych wariantów. Sześć formatów tensorów: F32, F16, Q4_0, Q8_0, Q4_K, Q6_K. Metadane, liczby i tablica tensorów są ograniczone i walidowane; zakres parsera jest celowo wąski. Nie jest to walidator kompletnej topologii lub tokenizera ani dowód, że plik będzie się ładował. Pozostałe przypadki zwracają unknown bez liczb częściowych.

## Walidacja topologii GGUF Llama CPU (#295, B3a)

Dotychczasowy analizator B nadal podaje nominalne rozmiary danych tensorów, bez dowodu ich alokacji. Opcjonalna lokalna diagnostyka dense_spm_topology ma węższy zakres: zwykła gęsta Llama z jawnym output.weight (bez związania wag), oddzielnymi Q/K/V, bez biasów i dodatkowych tensorów, F32/F16 (normy F32), pełnym zgodnym wymiarem głów i FFN. Wymaga dokładnej listy 3 + 9 * liczba warstw tensorów i tych samych wymiarów co przypięty loader. Zwykły tokenizer SentencePiece llama: 259–65536 unikalnych niepustych tokenów UTF-8, max 256 bajtów na token, 4 MiB łącznie, skończone F32 scores, równoliczne typy int32, domyślne specjalne ID 0/1/2 oraz wszystkie 256 kanonicznych tokenów bajtowych. Niestandardowe normalizacje, merges, typy i ustawienia nie uzyskują ścisłej diagnostyki. Są to granice obsługi parsera, nie gwarancja uruchomienia modelu. Brak ścisłej zgodności pozostawia wynik unknown, zachowując istniejący nominalny wynik B, jeśli jego własna walidacja przechodzi.

## ABI metadanych syntetycznych (#295, B3b)

Dwie funkcje sizing GGML są sprawdzane w dotychczas dołączanej libggml-base.so i linkowane bezpośrednio w istniejącym libarena_llama_bridge.so. Nowy symbol arena_llama_planner_metadata_v1 ma wersjonowaną, stałą długość wyniku i nie zmienia wcześniejszych ABI. Źródłowe SHA mostu i przepisu budowania zaktualizowano po przeglądzie tej ograniczonej zmiany; nie oznaczają obserwacji nowego builda na urządzeniu. Żaden produkcyjny konsument nie wywołuje nowego symbolu. Dispatch, benchmark i handoff nadal OFF.

## Jeden loader bibliotek natywnych (#734)

Diagnostyka `libllama.so` i most `libarena_llama_bridge.so` są ładowane przez wspólny moduł `native_bridge_loader.rs` z tą samą walidacją pliku i tymi samymi flagami linkera co wcześniej. Komunikaty widoczne w aplikacji nie zmieniły się. Zmiana jest refaktorem bez nowego builda na urządzeniu i bez zmiany ABI; szczegóły w rozdziale o inferencji.

## Lokalny CacheObservation (#295, C1)

Po zakończonym transferze albo reuse, istniejący readback SHA-256, dokładnego rozmiaru i sygnatury GGUF tworzy opcjonalnego kandydata dowodu w tej samej sesji wyłącznej operacji. To nie jest dodatkowe hashowanie: kandydat pochodzi z dotychczasowej pełnej weryfikacji. Oryginalny czas zapisujemy bezpośrednio po jej zakończeniu. Kandydat trzyma duplikat tego samego deskryptora przez analizę metadanych i końcową kontrolę zasobów oraz reautoryzację dzierżawy; dopiero po ich sukcesie może opublikować jeden lokalny dowód. Brak lub błąd diagnostyki nie zmienia istniejącej lokalnej procedury readback/cleanup i nie zastępuje niezależnego cleanup observera ani nie zwalnia hold. Otwieranie digest-only i recovery nadzorcy nie wystawia dowodu pełnej tożsamości admission; unieważnia stary dowód, nie zmienia dotychczasowych kontroli loadera. Wszystkie flagi wykonawcze pozostają wyłączone.

## Rewizja sprawdzenia a rewizja zastosowana (#295, C2)

Lokalna projekcja resource_revisions w istniejącym RuntimeSnapshot zawiera osobne desired_revision (trwały odczyt LocalResourcePreferences i kontrola generacji Store), checked_revision (najnowsze zgodne, świeże sprawdzenie zakończonego prepare/reuse) i applied_revision (null, applied_state=unknown). Identyfikator właściciela przygotowania jest nowym lokalnym nonce operacji w istniejącym LocalOperationPermit, nie jest sesją inferencji ani tokenem rezerwacji. Dokładne model/version/decision/digest/size pochodzą z ApprovedGguf. Gate zachowuje jedynie rzeczywistą próbkę energii z udanej wymuszonej kontroli, nie z krótkiego cache streamingu. Końcowy odczyt usable bytes pozostaje pojedynczym odczytem; zapisuje rzeczywistą wartość i efektywną rezerwę operatora (domyślnie 3 GB), additional=0 po readback. Zapis dowodu tylko po końcowym powodzeniu reautoryzacji i sprawdzeniu rewizji. Nie potwierdza kosztu szczytu podczas pobrania ani bieżącego uprawnienia do kolejnej operacji.

## Ręczna diagnostyka dowodów (#295, C3)

Przycisk „Sprawdź silnik i pamięć” korzysta nadal z dotychczasowych dwóch IPC: inspect_embedded_llama_engine i inspect_phone_model_storage. RuntimeSnapshot v1 zawiera osobne resource_revisions, cache_observation (null przy braku dowodu) i cache_observed_at_ms. Czytnik C1 korzysta z istniejącego prywatnego katalogu GGUF, nie tworzy katalogu, nie inicjalizuje modelu ani nie odczytuje treści pliku. UI pokazuje zapisane, sprawdzone przy odczycie i nieznane zastosowane rewizje, ostatni historyczny prepare/reuse oraz dowód cache w chwili odczytu. Oryginalne identyfikatory model/version/decision/digest/size są widoczne osobno; wspólny digest nie wiąże właścicieli ani sesji. Zapisane limity pozostają oddzielone od historycznych i rzeczywiście zastosowanych. Ręczne odczyty nie dodają IPC, pollingu, kolektora ani żądania sieciowego.

B1 (#335): akcja Rust Cache w ścieżkach compile-only i Trusted Release jest przypięta do wersji 2.9.3 przez pełny SHA. Tryb restore-only compile-only, klucze cache oraz odrębna polityka wydania pozostają bez zmian. Odbiór wykonawczy pozostaje odroczony.

B2.2 (#335): compile-only PR używa pełnego fingerprintu arena-cargo-v1 jako granicy fallback, registry/git bez bin/target, save-if false i bez incremental. Main zachowuje politykę restore-only, lecz wykonuje zimny build bez dowodu niezależnej izolacji cache; oba kanały Trusted Release mają odrębne domeny kontraktu i zablokowany krok Cargo cache do kwalifikacji zakresu. Brak tożsamości NDK/CMake/Ninja lub nieznana konfiguracja Cargo nie blokuje kompilacji.

Po instalacji ikon i przed kompilacją job Android wylicza SHA-256 wygenerowanego projektu, manifestu i klucza Gradle. W logu pomiarowi towarzyszą SHA checkoutu i drzewa Git.

Inwentarz instalacji obejmuje nazwy względne, tryby plików, SHA-256 zawartości i cele dowiązań w obrębie instalacji. Dowiązanie poza katalog, brak plików lub brak dostępu daje nieznany wynik dla tej instalacji.

Po weryfikacji APK runner wykonuje `cargo metadata --locked --offline` dla ARM64. W logu zapisuje liczbę zewnętrznych skrzynek i skrót ich plików, zależności oraz cech grafu. Wynik opisuje graf zwrócony przez Cargo z domyślnymi cechami. Do decyzji o ponownym użyciu APK potrzebne jest jeszcze potwierdzenie cech rzeczywiście użytych przez Tauri.

Przy braku dokładnego trafienia cache Gradle job compile-only może odtworzyć moduły z potwierdzonego cache joba warm-up dla tej samej wersji cache, systemu i architektury. Gradle nadal rozwiązuje zależności projektu i kompiluje APK. Pomiar JDK obejmuje również bajty systemowego magazynu certyfikatów, gdy instalacja wskazuje na `/etc/ssl/certs/adoptium/cacerts`. Przy innym zewnętrznym łączu log wskazuje przyczynę braku pomiaru.

W logu joba Android każdy wpis `android_cargo_package` zawiera nazwę, wersję, identyfikator Cargo, aktywne cechy, bezpośrednie zależności i SHA-256 rozpakowanego drzewa plików. Przy zmianie skrótu zbiorczego można porównać wersje pakietów, a następnie graf i zawartość drzew.

Po kompilacji porównujemy pliki pakietu tauri z lokalnym archiwum Cargo po sprawdzeniu jego SHA-256 z Cargo.lock. Log zawiera ścieżki dodanych, usuniętych i zmienionych plików oraz skróty ich aktualnej treści. Pomiar służy wyjaśnianiu różnic między przebiegami.

Pole `android_cargo_comparison_sha256` służy do porównania przebiegów. Dla zweryfikowanego archiwum Tauri 2.12.7 treść dwóch plików wygenerowanych przez Gradle i Kotlin (compile-file-map.properties oraz last-build.bin) otrzymuje stały znacznik wyłącznie wtedy, gdy porównanie z archiwum potwierdzi dodanie danej ścieżki. Obecność, ścieżki i tryby plików nadal wpływają na wynik. Pełny skrót drzewa obejmuje również ich treść. Oba wyniki są diagnostyczne.

## Autoryzacja transakcyjna G3A (#467)

G3A (#467): bramka HTTP obowiązuje dla job-poll/job-result; dotychczasowe STOP, pause/resume, update/resource holds i v4 fencing pozostają. Brak testów fizycznego Androida, instalacji lub aktywacji.

## Kreator Latest i Pre-release (#463, etapy 1–4A)

Oba kanały korzystają z jednego przypiętego kandydata. Panel pokazuje tag, versionCode i rozmiar, na żądanie ograniczony opis wydania oraz osobne potwierdzenia pobrania i instalacji. Zmiana wyboru unieważnia stare odpowiedzi i potwierdzenia. Submitted oznacza przekazanie do Androida, nie zainstalowanie; systemowa zgoda i późniejsza rekoncyliacja pozostają wymagane. Instalacja nadal wymaga idle_confirmed; ścieżka przerwanego zadania nie została włączona.

## Jedna ścieżka PackageInstaller po zweryfikowanym STOP (#463, 4B2)

Po osobnym potwierdzeniu instalacji i natywnej weryfikacji przypiętego APK istniejąca komenda może w przyszłości użyć dokładnego nadzorowanego ACK B1 zamiast idle_confirmed. Wymaga braku lokalnej generacji, nierozliczonego STOP/handoff, wcześniejszej sesji i aktywnych GGUF. Nie inicjuje STOP i nie oblicza idle z unknown. Przygotowanie sesji, trwały zapis PendingInstall, ponowna autoryzacja dokładnej rezerwacji i ostateczne sprawdzenie terminu poprzedzają jedno istniejące commit_staged_session. Systemowa zgoda Androida pozostaje niezależna. Kod nowej ścieżki jest domyślnie wyłączony; dotychczasowa instalacja bezczynna zachowana.

## Spójne dowody rekoncyliacji (#463, B3.1A)

Przed nową rezerwacją natywny instalator odrzuca każdą widoczną albo niejednoznaczną wcześniejszą sesję. Rekoncyliacja wykorzystuje istniejące `android_update_install_evidence::collect`: powtórny odczyt PackageManager, czasu instalacji, własnych sesji i callbacku. Wymaga historycznego certyfikatu, jednego signera, właściwej wersji i dokładnego session ID. Terminalny sukces wymaga statusu 0 i docelowego versionCode, a anulowanie/błąd statusu 1–8 i zachowanej poprzedniej wersji, bez widocznej sesji. Brak lub konflikt callbacku zatrzymuje release również przy oczekiwanej wersji. To lokalny dowód, nie atestacja serwera ani fizyczny test Androida.

## Trwały zamiar sesji i recovery pre-commit (#463, B3.1B)

Przed createSession istniejący zaszyfrowany PendingHold przechowuje wersjonowany zamiar: release, SHA-256, wersje, generację poświadczenia, zweryfikowany stan PackageManager i poprzedni callback oraz losową korelację. Android SessionParams otrzymuje lokalny URN referrera (nie sekret, nie adres pobrania ani atestacja); getMySessions, owner/target, tryb pełnej pojedynczej niestaged instalacji, getReferrerUri i isCommitted muszą być zgodne. Po createSession natywny callback zapisuje i odczytuje dokładny PendingInstall przed openWrite. Nie ma ponownego commit po restarcie, a błąd kopiowania zachowuje blokadę. Systemowa zgoda jest jawnie wymagana. API referrera musi zostać sprawdzone na rzeczywistym urządzeniu w #473; brak lub zmiana metadanych blokują operację.

## Historia aktualizacji wysyłana z telefonu (#375)

Worker Android raportuje w tle przebieg aktualizacji APK do `POST /api/remote-workers/update-event`: pobieranie, weryfikację, przekazanie do instalatora i potwierdzenie po restarcie. Raport nie zmienia żadnej bramki instalacji ani dzienników. Pierwsze zdarzenia pojawią się przy aktualizacji wykonywanej przez wersję zawierającą tę zmianę, bo aktualizację zawsze przeprowadza wersja zainstalowana. Szczegóły: [wspólne elementy Workera](workery-wspolne.md#historia-operacji-aktualizacji-375).

## Środowisko development na dodatkowym dysku (#582 / #506)

Jawny profil zadania data-v1 wykorzystuje zweryfikowane kopie Android SDK i Rustup, z przypiętym NDK i toolchainem 1.100.1, kontrolą ścieżek i obecności targetu ARM64. Brak lub zmiana tożsamości montowania blokuje build; rollback do legacy wymaga jawnego wyboru, chronionego profilu UUID dysku systemowego i ponownej kontroli rezerwy systemowej. Izolowany pilot wersji i testy syntetyczne nie są odbiorem pełnej kompilacji, instalacji APK ani fizycznego Workera. Szczegóły w docs/remote-worker/android-apk-build.md.

Aktualizacja decyzji właściciela (11.12.2026, #581 / #506): źródłowa bramka rezerwy systemowej stosuje dokładnie 10 000 000 000 bajtów (10 GB), zastępując w tej roli 11 GiB. Lokalny próg startu 10 GiB, budżety sesji i rezerwy współdzielone nadal obowiązują. / oraz /data współdzielą jedną fizyczną pulę; odrębność wymagana przez profil pozostaje niezakwalifikowana. Zmiana źródłowa nie aktualizuje uruchomionej konfiguracji VPS. Kwalifikacja wersjonowana i operacyjny HOLD pozostają obowiązkowe; bez ciężkich buildów.


## Zgodność metadanych wydania (#623 D1)

Wewnętrzna schema 3 rejestru alokacji nie zmienia ReleaseMetadataV1,
versionCode, identyfikatora operacji, selektora ani instalatora. Historyczne
schema 1/2 zachowują pierwotną politykę źródła niezależnie od późniejszego
stanu PR. Feed i Visual Preview otrzymują tę samą projekcję V1.
Nieznana lub niespójna autoryzacja wewnętrzna oznacza niedostępność
zweryfikowanego wyniku, nie nowe wydanie. Zgodność odczytu jest warunkiem
przyszłej migracji, a nie uruchomieniem nowego kanału Pre-release z main.
Writer schema 3 pozostaje nieaktywny; odbiór fizyczny, runtime, native
dispatch, resume i pozostałe HOLD pozostają bez zmian.


### Ręczne ARM64 compile-only (#623 D2)

Ręczna kwalifikacja z dokładnego main używa tego samego reusable builda,
z dotychczasowym podpisem debug, limitami i kontrolami APK. Nie publikuje
pliku ani nie rezerwuje versionCode; nie jest uprawnieniem do instalacji
lub wydania. Wymaga aktualnego SHA i jawnego potwierdzenia darmowych
zasobów. Zmiana main przed kompilacją oznacza STOP. Odbiór rzeczywistych
przebiegów i integracja bramek trusted release pozostają odrębnymi krokami.

### #623 D3-A — źródło merged-main

Kwalifikacja odczytowa rozróżnia jawny rodzaj źródła od przypadkowej
równości SHA; sprawdza rzeczywisty merge PR i aktualny main przed oraz
po weryfikacji CI. Nie tworzy wydania i nie zmienia metadanych V1.
TR08-B ma izolowane dowody STOP/RECONCILE/PINNED SNAPSHOT. Integracja
autoryzacji i lifecycle, aktywacja writera oraz wydanie pozostają HOLD.

### #623 D3-B — dowód pochodzenia wydania

Inspekcja lifecycle weryfikuje zapisany run rezerwacji oraz powiązanie
sign-intent, builda, atestacji, podpisu i artefaktu. Nie pobiera APK,
nie nadaje uprawnień instalacyjnych ani wydawniczych. Istniejący claim
oznacza wyłącznie RECONCILE. Wszystkie blokady pozostają aktywne.

### #623 D3-C — izolowana próba cyklu zapisu

Testowy rejestr w pamięci przechodzi etapy built, verified, sign-intent,
signed i claim, bez rzeczywistej rezerwacji lub podpisywania APK.
Niezależna zgoda testowa i jednoznaczne ACK są konieczne do decyzji
modelu PINNED SNAPSHOT. Ponowienie niepewnego claim jest blokowane.
Produkcyjny writer, instalacja oraz publikacja nadal pozostają HOLD.

### #623 D3-D — alokacja i receipt w izolacji

Plany schema 3 zachowują historię i zasadę ponownego użycia kodu po
udokumentowanym wycofaniu (#515). Testowy cykl obejmuje teraz
alokację, wszystkie etapy, claim i receipt. Receipt nie jest poleceniem
publikacji i nie wymaga ponownego claim przy zmianie main. Wszystkie
operacje zapisujące wykonuje wyłącznie syntetyczny rejestr.

### #623 APK-5B — kwalifikacja przed rezerwacją i buildem

Odczytowe fazy reserve/build używają tej samej kwalifikacji merged-main
oraz wymagań CI ustalanych z dokładnego zakresu zmian. Faza build wymaga
istniejącej aktywnej alokacji schema 3. Pomyślna kwalifikacja nadal
zwraca release_authorized=false oraz writer_activation=HOLD.
Brak nowej ścieżki zapisującej w workflow trusted release.


### #623 APK-5C — odrębna kwalifikacja recovery

Plan recovery sprawdza istniejący SIGNED, oryginalne SHA-256 APK
i provenance, checksum, signing intent, dokładny origin oraz artefakt,
a także bieżący SHA osobnego workflow recovery. Testowy wykonawca
wymaga odrębnej aktualnej zgody; wcześniejszy token podpisywania
nie wystarcza. Niepewny lub potwierdzony claim nadal oznacza
RECONCILE, bez ponowienia publikacji. Pomyślny odczyt oryginalnych
bajtów nie uruchamia podpisywania, instalacji, writera ani wydania.


### #623 APK-5C.2 — pełny izolowany cykl recovery

Pierwotne release_operation_id, versionCode, source SHA i projekcja
V1 są zachowane. Claim ma odrębną kotwicę workflow recovery, receipt
może mieć kolejną kotwicę bieżącego workflow. Brak lub zmiana tagu,
bajtów, autoryzacji lub dowodów zatrzymuje decyzję. Utrata odpowiedzi
receipt może zostać rozliczona przez dokładny readback bez ponowienia
publikacji. Wszystkie dane wydania są syntetyczne. Produkcyjne
podpisywanie, writer i publikacja pozostają HOLD.


### #623 APK-5D — rollback przed i po schema 3

Przed pierwszym trwałym schema 3 dopuszczalny jest izolowany plan
powrotu do starego czytnika wyłącznie po rozliczeniu operacji
i potwierdzeniu zgodności V1. Po trwałym schema 3 pozostają zgodne
czytniki, zamknięte nowe alokacje, cała historia oraz licznik
versionCode; niepewne claim i próby pozostają reconcile-only.
Kontrakt sprawdza niezmienność dowodów ref/tag, operacji i licznika.
Nie wykonuje migracji, rollbacku rzeczywistych usług ani publikacji.

## Toolchain Android (#508)

Kompilacja kontrolna i etap build autoryzowanego release przypinają Node.js 26.15.1, npm/npx 12.2.3, Rust/Cargo 1.100.1; docelowy Temurin 27.0.1.1+4 (LE02 do odbioru runtime), docelowy compileSdk aplikacji 37.2 rev. 2, NDK 27.2.12479018, Build Tools 37.0.0, Android CLI 24.0 i Platform Tools 37.0.3. Biblioteka Tauri zachowuje SDK 36 oraz zgodnościowe Build Tools 36.0.0. Dowód compile-only nadal wymaga prawdziwego APK, podpisu debug, kontroli zasobów/ABI i SHA-256 bez publikacji. Samo przygotowanie toolchainu nie rozwiązuje jeszcze HTTP 429 ani nie oznacza odbioru #463. Stary cache v2 nie jest podszywany pod v3; warmup i restore generują aktualny projekt z dokładnego checkoutu na API 37.2, z kontrolą metadanych SDK. Cache npm v2 rozdziela wersje narzędzi i lockfile. Odbiór cold/warm nadal wymaga osobnego dowodu. Szczegóły: [CI/CD](ci-cd.md#wspólny-toolchain-ci-i-vps-508).

Aktualizacja źródłowa C5.1B/C5.2B: Tauri 2.13.0, Gradle 9.9.4 i AGP 9.5.3. Wspólny GradleToolchainV1 przygotowuje zweryfikowany wrapper i obie deklaracje AGP po init, przed pomiarem wejść i buildem. Nie zmienia package ID, ABI, wersji aplikacji, JNI, PackageInstaller, manifestu, podpisu ani lifecycle wydania. Wyjątki LE01–LE06 i blokada built-in Kotlin pozostają do odbioru. C5.2C przypina Node.js 26.15.0; C5.3A zmienia wyłącznie SDK i narzędzia Androida opisane wyżej, bez zmiany targetSdk 37, minSdk, JDK, KGP, NDK lub JNI. Nie ma jeszcze wykonawczego dowodu kompilacji dla tego zestawu; #295/#473 oraz publikacja pozostają HOLD.

C5.3A jest odbiorem źródłowym; LE03/LE05/LE06 pozostają do odbioru rzeczywistych instalacji, regeneracji i kompilacji. Platform Tools 37.0.4 nie są wybierane, dopóki oficjalny indeks nie zakwalifikuje ich na kanał Stable.

C5.3B synchronizuje źródłowo osiem ścieżek JDK; nie zmienia Java/Kotlin JVM 1.8, --release 11 Supervisora, JNI ani NDK. Nie instalowano JDK 27 na VPS i nie wykonywano buildów.

Od 22.12.2026 (#402) `:app`, `:tauri-android` i `buildSrc` kompilują do Javy i JVM 17 zamiast 1.8. `minSdk` i ARM64 bez zmian. Szczegóły: rozdział CI/CD, „Aktualizacja 22.12.2026 (#402)”.

C5.3C.1 przygotowuje prywatną, zweryfikowaną kopię :tauri-android z Tauri 2.13.0 i stałe projectDir w wygenerowanym projekcie. Oryginalny Cargo.lock, cache Cargo, kod Kotlin, bytecode, JNI, SDK/NDK i flagi zgodności pozostają bez zmian. Nowe wejścia mają pełne digesty; faktyczna regeneracja, Gradle i migracja built-in Kotlin pozostają do odbioru.\n\nC5.3C.2 przygotowuje built-in Kotlin i nowy DSL w obu znanych modułach bez zmian buildSrc, bytecode, JNI ani Cargo.lock. Wyłącznie lokalny build.gradle.kts biblioteki jest zmieniony; oryginalny crate pozostaje niezmieniony. LE01, rzeczywiste powiązania zadań JNI i efektywny KGP nadal wymagają odbioru. Flaga ProGuard pozostaje do C5.3E.\n\n\nC5.3D.1 przypina źródłowo NDK r30 (30.0.16248370), CMake 4.5.1 i Ninja 1.13.2. Zachowuje API31 dla llama.cpp/Supervisora, minSdk Rust/Tauri, ARM64, JNI, upstream SHA, Java/Kotlin bytecode i zasady podpisu. Nowe bramki ELF/16 KB wymagają odbioru na rzeczywistym APK. LE04 pozostaje otwarty do wykonawczego odbioru.\n

C5.3E.1 usuwa źródłowo historyczne obejście brakujących reguł ProGuard i kwalifikuje rzeczywisty zestaw plików; reguły JNI/refleksji pozostają bajtowo identyczne. Izolowany PluginHandle.kt jawnie sprawdza superclass bez zmiany kolejności indeksowania. W01 i W12 wymagają odbioru wykonawczego. Pozostałe ostrzeżenia i HOLD bez zmian.

C5.3E.2 przygotowuje W10 w izolowanym AppPlugin.kt: bezpośrednie publiczne API OnBackPressedDispatcher, bez zmiany historii WebView, listenerów i sekwencji wyłączenie/delegacja/aktualizacja. Wyjątki zachowują dotychczasową semantykę. Wry ma osobny legacy callback poza zakresem; rzeczywisty graf AndroidX i zachowanie Back pozostają do odbioru.

Rejestr wydań Androida (`tools/android_release_registry.py`, [#815](https://github.com/MarVinPL/ai-chess-arena/issues/815)) uznaje za historię Androida tylko tagi i wydania `worker-v*` i `worker-android-v*`. Tagi Workera Windows (`worker-windows-*`) mają własną przestrzeń i nie blokują feedu `/api/android-worker/release-candidates/v1` ani zaufanego wydania APK; nieznany tag z tych dwóch rodzin nadal blokuje rejestr. Starsze wydania mogą być usunięte z GitHuba (tag zostaje): rejestr pomija skasowane wydanie, a kanał wraca do poprzedniego albo jest pusty (#856).

Wydania Androida od 0.1.20 mają tag `worker-android-vX.Y.Z`, wcześniejsze na stałe `worker-vX.Y.Z` ([#981](https://github.com/MarVinPL/ai-chess-arena/issues/981)), także z `-test.N`. Nazwa pliku APK używa tego samego przedrostka co tag. Granicę wersji trzyma jedno miejsce: `FIRST_RENAMED_VERSION` w `tools/android_release_registry.py`; workflow publikacji pobiera obie nazwy poleceniem `release-names`. Aplikacja rozumie nową nazwę od 0.1.18. Wersje do 0.1.17 odrzucają całą listę wydań, gdy zawiera nową nazwę, więc trzeba w nich raz zainstalować nowszy APK ręcznie.

Zaufane wydanie (`worker-android-trusted-release.yml`) od 20.12.2026 odczytuje skrót certyfikatu podpisanego APK tak samo, akceptując format Build Tools 37 (`V3.0 Signer:`) i dawny (`Signer #1`); oczekiwany certyfikat pozostaje ten sam.

W kroku weryfikacji podpisu CI (`android-worker-apk.yml`, #652) wynik `apksigner verify --print-certs` jest zapisywany do zmiennej przed odczytem skrótu SHA-256 certyfikatu przez `awk`, co zapobiega błędom `SIGPIPE` pod `set -euo pipefail` bez zmiany zasad weryfikacji podpisu ani polityki compile-only.

## Powiązanie przydziału telefonu z decyzją admission (#638)

W warstwie koordynatora `ArenaPhoneMoveProvider` przekazuje dokładny selektor Areny do zapisu przydziału. Odczyt metadanych modelu dla telefonu weryfikuje zapisany przydział w tym samym snapshotcie oraz zachowuje dotychczasowy warunek jednoznacznego źródła; inna decyzja dla tego samego SHA-256 nie jest zamiennikiem. Lokalny sandbox wymaga przy arm jawnych ID modelu, wersji i decyzji oraz SHA-256; nie odtwarza uprawnień z historycznych lease. Nie zmieniono aplikacji natywnej ani formatu wiadomości i nie potwierdzono fizycznego Androida, instalacji lub uruchomienia.

Klient HTTPS Workera (`tls::client_builder`) na Androidzie weryfikuje certyfikaty serwera wbudowanymi korzeniami Mozilli (`webpki-root-certs`, `tls_certs_only`). Domyślny weryfikator platformowy reqwest 0.13 (`rustls-platform-verifier`) wymaga inicjalizacji po stronie Javy, której aplikacja nie wykonuje, i panikuje przy pierwszym żądaniu HTTPS; zapis tokenu, który najpierw łączy się z Areną, wisiał wtedy bez komunikatu. Pozostałe platformy zachowują weryfikator systemowy. Fizyczny odbiór na telefonie pozostaje odrębny.

Gdy token jest zapisany w magazynie Androida, ekran „Połącz” nie pokazuje pustego pola tokenu z przyciskiem „Pokaż”: widoczna jest notatka „Token zapisany w tym urządzeniu.”, „Sprawdź połączenie HTTPS” i „Zmień token”. Po „Zmień token” wracają pole, „Pokaż” i „Zapisz token”; wracają też same, gdy Arena odrzuci token. Udane sprawdzenie połączenia znów je chowa, chyba że w polu jest już wpisany nowy token. Zmiana dotyczy wyłącznie prezentacji; token nadal nie jest nigdy odczytywany ani wyświetlany.

Po otwarciu aplikacji „Sprawdź połączenie HTTPS” uruchamia się samo (jeden raz), gdy token jest zapisany, a adres i identyfikator Workera są wypełnione. Gdy czegoś brakuje albo użytkownik zdążył zmienić pole, aplikacja czeka na ręczne kliknięcie.
## Przycisk „Pobierz” w aplikacji Worker (#830)

Na Androidzie w diagnostyce natywnej jest blok „Model na telefon”. „Pokaż modele do pobrania” wywołuje natywną komendę `list_phone_models` (trasa `resource-models`); WebView dostaje tylko nazwę, plik, rozmiar, SHA-256 i licencję, nigdy token ani identyfikator rezerwacji. „Pobierz” wywołuje `download_phone_model`: rezerwacja `resource-request`, istniejące `download_reserved_preparation` (weryfikacja rozmiaru i SHA-256, bramka dysku), zapis gotowości natywnej (#829) i raport `resource-complete` z rzeczywistym skrótem i rozmiarem pliku. Przy błędzie aplikacja wysyła `failed`; gdy i to się nie uda, Admin zwalnia wygasłą rezerwację w panelu. Pobieranie jest zablokowane, gdy telefon odbiera zadania. Rezerwacja trwa 15 minut, więc duży model na wolnym łączu może nie zdążyć.

Nad przyciskami aplikacja pokazuje „Pobrane na telefonie” (komenda `downloaded_phone_models`: skróty GGUF z cache i informacja, czy paczka Qwen4 nord jest kompletna). Działa bez pytania Areny; nazwy pochodzą z ostatniej listy modeli, a nieznany plik jest pokazany początkiem SHA-256. Telefon wysyła panelowi w polu `cached` także stały skrót oznaczający kompletną paczkę nord (`android_nord_pack::PANEL_DIGEST`, ta sama wartość jest w `web/js/worker-commands.js`), więc „Modele na telefonie” w panelu pokazują ją po nazwie.

Model, który już jest na telefonie, nie ma na liście przycisku „Pobierz”. Przy modelu używanym do zadań (pole `active` z `downloaded_phone_models`, czyli zapis gotowości natywnej) nie ma żadnego przycisku. Przy innym pobranym modelu jest „Użyj tego modelu”: wywołuje to samo `download_phone_model`, które korzysta z pliku na telefonie, sprawdza jego SHA-256 i zapisuje go jako używany. Po usunięciu pliku „Pobierz” wraca. Test na telefonie: NOT VERIFIED.

Od #926 przy pobieranym modelu widać pasek: pobrane i pełny rozmiar, procent, szybkość i szacowany czas, a po pobraniu informację o sprawdzaniu SHA-256. Postęp zgłaszają obie ścieżki transferu: `WorkerQuicTransport.kt` (Android 14+) przez JNI `nativeTransferProgress` oraz reqwest na starszych systemach. Rust wysyła go do ekranu zdarzeniem `phone-model-download-progress` najwyżej co pół sekundy. Zdarzenie służy tylko do wyświetlania i nie wpływa na rezerwację, bramkę miejsca ani weryfikację pliku. Gdy Android wstrzyma pobieranie, zamiast szybkości widać powód, na przykład „czeka na Wi-Fi”. Ten sam pasek pojawia się przy pobieraniu zleconym z panelu. Powód ostatniego nieudanego pobierania zostaje na ekranie także po odświeżeniu listy, do następnej próby. Jeśli zgoda Areny wygaśnie w trakcie długiego transferu, komunikat mówi, że plik został i wystarczy ponownie dotknąć „Pobierz” (#854). Test na telefonie: NOT VERIFIED.

Od #967 po pobraniu ten sam pasek pokazuje procent sprawdzania SHA-256 i pozostały czas, także dla wspólnego folderu (plik bywa sprawdzany więcej niż raz, wtedy procent liczy od nowa). Android pokazuje jedno ciche powiadomienie podczas sprawdzania, a na koniec „Model gotowy” albo błąd, więc wynik widać też z innej aplikacji. Aplikacja prosi o zgodę na powiadomienia przy pierwszym „Pobierz”; bez zgody pobieranie działa tak samo. Test na telefonie: NOT VERIFIED.

## Raport wersji (#375, #822)

Moduł raportu wersji nazywa się teraz `worker_version_report.rs` (wcześniej `android_version_report.rs`) i działa też na desktopie. Na Androidzie zachowanie bez zmian: kod wersji z Package Managera, `evidence_kind: package_manager`, protokół telefonu 3. Raport idzie po każdym udanym „Sprawdź połączenie”, także gdy telefon nie obsługuje inferencji.

## Ikona launchera: skoczek Areny (#811)

`android-pawn.svg` zawiera od #811 logo skoczka na pełnym turkusowym tle; skoczek mieści się w strefie bezpiecznej ikony adaptacyjnej (środkowe 66%). Nazwa pliku i skrypt `android/install_pawn_icons.sh` pozostały, więc kolejność generowania ikon w workflowach i weryfikacja `verify_apk_launcher.py` są bez zmian. Telefon pokaże nową ikonę dopiero po instalacji następnego APK (decyzja właściciela z 20.12.2026: wdrożenie razem z nową wersją Workera Android); fizyczna kontrola ikony na urządzeniu należy do tego wydania.

## Pobieranie modelu GGUF z telefonu (#830)

Wariant A (decyzja Marcina 21.12.2026): pobieranie uruchamia osoba przy telefonie. Serwer udostępnia trzy trasy Workera: `resource-models` (lista dopuszczonych modeli `PURE_AI`, jeden plik GGUF, do 16 GiB od #905; lista w aplikacji pokazuje przy każdym modelu szacowaną potrzebną RAM i ostrzeżenie „teraz się nie zmieści”, gdy wolna RAM Androida jest mniejsza; plik nadal pochodzi wprost z huggingface.co, a rezerwacja trwa 900 s), `resource-request` (rezerwacja `prepare_gguf` na 900 s z tokenem telefonu) i `resource-complete` (raport `prepared` albo `failed`). Po raporcie `prepared` telefon zgłasza gotowość natywną (protokół 4, #829) i może dostać zadanie v4 (#828). Gdy telefon nie zgłosi końca, Admin zwalnia wygasłą rezerwację kartą w panelu. Przycisk „Pobierz” i automatyczny raport w aplikacji Worker to osobny PR; do tego czasu trasy nie są używane przez wydane APK. Szczegóły tras: [API](api.md). Lista „Pobierz” pokazuje każdy model jako osobną kartę z krótką nazwą, szczegółami, ostrzeżeniem o RAM i przyciskiem (#909).

### Pierwsze pobranie przy nieznanym stanie telefonu (#853)

Po awarii serwera Arena nie wie, czy telefon jest bezczynny, i zwykłe „Pobierz” kończyło się odmową 409. Aplikacja po takiej odmowie prosi teraz o jednorazowe wyzwanie (`resource-challenge`) i odpowiada na nie (`resource-prove`) z modułu `android_preparation_proof.rs`. Przez cały czas trzyma wspólne pozwolenie na lokalną operację i sprawdza, że nie ma niepewnego zakończenia silnika, przekazania do nadzorcy, nierozliczonego STOP, rezerwacji aktualizacji ani trwającej instalacji. Gdy coś z tego występuje albo dziennika nie da się odczytać, pobieranie się nie zaczyna. Dalszy transfer, kontrola SHA-256 i raport są bez zmian.

Po takim pobraniu Arena nadal ma stan `unknown`: telefon ma plik, ale zadania dostanie dopiero po potwierdzeniu bezczynności przez Admina albo inną istniejącą drogą. Starsze APK i starszy serwer działają jak dotąd (odmowa 409). Test na telefonie: NOT VERIFIED.

## Opcjonalny silnik nord dla Qwen4-35B-A3B (#841, #861)

Moduł `android_nord_engine.rs` to adapter opcjonalnego modelu `off-grid-ai/qwen4-35b-a3b-phone`, czyli wieloplikowego pakietu r13 (ok. 23,9 GB w profilu tekstowym). Model działa na własnym silniku nord autorów, a nie na llama.cpp. Adapter uruchamia nord jako prywatny proces potomny w trybie `--serve`: komunikacja idzie przez stdin/stdout, bez HTTP/LAN, roota i shella. Argumenty są stałe i wskazują wyłącznie pliki przypiętego pakietu. Tokenizer Qwen4 (BPE, tylko ASCII) jest czytany z `vocab-qwen4.gguf`. Ruch jest przyjmowany tylko z listy legalnych ruchów Areny; normalizowane są wyłącznie `Nf3g5` → `f3g5` i znaki `+`/`#`. STOP wysyła `X`, a zakończenie zabija grupę procesów i robi reap.

Silnik budowany jest jako `libnord_engine.so` (jniLib, uruchamiany z `nativeLibraryDir`) skryptem `android/build_nord_engine.sh` z przypiętego commitu `off-grid-ai/qwen4-phone@1dab7b5`. Od #861 (decyzja właściciela z 21.12.2026: nord jako silnik opcjonalny) skrypt wywołują build CI `android-worker-apk.yml` i zaufane wydanie `worker-android-trusted-release.yml`, zaraz po `build_embedded_llama.sh`, więc APK zawiera silnik, ale ten jest wyłączony, dopóki użytkownik go nie włączy. `scripts/verify_android_native.py` dopuszcza dokładnie jeden plik wykonywalny PIE, `libnord_engine.so`, z interpreterem `/system/bin/linker64`; pozostałe biblioteki nadal nie mogą mieć interpretera. Notka MIT dla fragmentu z llama.cpp jest w `android/NOTICE-nord.txt`. Adapter nie jest podpięty do dispatch ani do pobierania (#830 obsługuje jeden GGUF), a flaga `ARENA_NORD_ENGINE_ENABLED` jest domyślnie wyłączona. Test fizyczny bez roota (Termux, 21.12.2026) dał 5/5 legalnych ruchów po normalizacji, ok. 3,7 GB RSS i 17–26 s na ruch; nie jest to odbiór A4 w aplikacji.

Lokalny test w aplikacji (`android_nord_pack.rs`, decyzja właściciela z 21.12.2026: „Najpierw lokalnie w aplikacji”) jest domyślnie wyłączony. Włącza go przełącznik nord w sekcji „Silniki” (#864; komenda `set_worker_engine_enabled`, znacznik `nord-engine-enabled` w katalogu zewnętrznym aplikacji). Do jego włączenia komendy odpowiadają „wyłączony” i nic nie jest pobierane ani uruchamiane. Wyłączenie nie usuwa pobranego pakietu. Build z `ARENA_EXPERIMENTAL_NORD=1` ma silnik zawsze włączony, pokazuje tylko ten blok i nie zgłasza nord Arenie. Aplikację testową (pakiet `pl.marvin.aichessarena.worker.nord`) `worker-qwen4-test-apk.yml` buduje od #869 bez tej flagi, jako pełnego Workera z sekcją „Silniki”, żeby nord mógł grać zadania Areny; ma własny indeks na VPS, opisany w rozdziale CI/CD (#876). Blok „Qwen4-35B na telefonie” w diagnostyce natywnej przekazuje 11 plików z przypiętej rewizji HF systemowemu DownloadManagerowi Androida (`WorkerNordDownloads.kt`, most JNI `android_nord_dm.rs`), który zapisuje je w katalogu zewnętrznym aplikacji `Android/data/(pakiet)/files/nord-pack-r13`. Pobieranie idzie tylko przez Wi-Fi, zachowuje 2 GiB zapasu miejsca, a Rust sprawdza SHA-256 każdego pliku przed przyjęciem. Potem blok uruchamia test 5 stałych pozycji i zatrzymuje silnik. Nie ma tu tokenu Areny, rezerwacji, admission ani dispatch.

### Wykaz i wybór silników (#864)

`android_engine_catalog.rs` zawiera stały wykaz silników z APK: identyfikator, zgodne modele, przypięty commit i informację, czy silnik liczy zadania Areny (od #869 oba silniki). Ani Arena, ani zadanie, ani WebView nie mogą dodać silnika, ścieżki lub wersji. Komenda `list_worker_engines` tylko odczytuje stan: brak w APK, nieobsługiwany procesor (nord wymaga `dotprod` i `fp16`), wyłączony, brak modelu albo gotowy.

`set_worker_engine_enabled` wymaga wspólnego pozwolenia na lokalną operację, więc odmawia podczas zadania, ładowania lub pobierania modelu GGUF. To samo pozwolenie trzyma test 5 ruchów nord, dlatego nord i llama.cpp nie liczą równocześnie. Wybór jest w plikach aplikacji i przetrwa restart oraz aktualizację: znacznik `llama-engine-disabled` w katalogu prywatnym oznacza wyłączony llama.cpp, a nieczytelny znacznik też jest traktowany jak wyłączenie.

Wyłączony llama.cpp wstrzymuje wyłącznie zgłaszanie gotowości (stan `engine_disabled`). Wcześniej przydzielone zadanie, STOP i odzyskiwanie działają bez zmian. Nie ma automatycznego przejścia na inny silnik. Aplikacja testowa Qwen4 i wersje desktopowe nie pokazują tej sekcji.

### Zadania Areny na silniku nord (#869)

Telefon zgłasza pakiet Qwen4 do Areny tylko wtedy, gdy llama.cpp jest wyłączony, a nord jest włączony, ma zgodny procesor i pobrany, sprawdzony pakiet. Gotowość ma wtedy protokół 5, `engine_id = nord` i SHA-256 kanonicznego manifestu pakietu (`pack_manifest_sha256`, ten sam co `nord_pack_manifest.py` po stronie serwera). Jeden telefon zgłasza jeden silnik naraz. Zadanie v5 dla nord (`android_nord_executor.rs`) nigdy nie trafia do llama.cpp ani Termux. Przydział jest sprawdzany dwukrotnie, a STOP Areny jest odczytywany co sekundę ze skrótem dzierżawy, jak w v4. Silnik zostaje załadowany między ruchami partii (ładowanie ok. 25 s). STOP, błąd albo upływ czasu zabija i zbiera proces silnika, i dopiero potem powstaje trwały raport STOP. Ruch jest wysyłany jako wynik v2 z tokenem dzierżawy, a STOP zauważony po ruchu ma pierwszeństwo. Wyłączenie nord, test 5 ruchów i usunięcie pakietu zamykają załadowany silnik. Po stronie serwera zadania nord włącza osobno `ARENA_NORD_DISPATCH_ENABLED=1`. Fizyczny test na telefonie (E4) jest wymagany przed użyciem w turniejach. Silnik nord jest ładowany na jeden ruch i zamykany przed wysłaniem wyniku, bo zajmuje około 5 GB RAM, których potrzebuje model przeciwnika na tym samym telefonie. Kosztem jest ponowne ładowanie (około 25 s) przy każdym ruchu. Nord nie ma ograniczenia do legalnych ruchów: gdy w zadaniu Areny odpowie spoza listy, dostaje jeszcze dwie próby z uwagą, a potem Worker wysyła ruch wybrany z listy na podstawie pozycji. Taki zastępczy ruch nie jest wyborem modelu i Arena go nie oznacza ([#1035](https://github.com/MarVinPL/ai-chess-arena/issues/1035)).

### Porównanie silników na 200 pozycjach (#890)

Sekcja „Porównanie silników” w aplikacji daje każdemu gotowemu silnikowi te same 200 pozycji standardowych szachów: 60 otwarć, 80 gier środkowych, 40 końcówek i 20 pozycji taktycznych. Zestaw `src-tauri/engine_comparison/positions-v1.jsonl` zawiera ocenę Stockfisha dla każdego legalnego ruchu, policzoną wcześniej skryptem `scripts/build_engine_comparison_dataset.py`, więc telefon nie uruchamia Stockfisha. Ekran pokazuje na szachownicy pozycję, nad którą myśli model, a potem ruch modelu i najlepszy ruch w każdej rozegranej pozycji. W aplikacji testowej sekcja ma własną zakładkę „Porównaj” na dolnym pasku, widoczną także wtedy, gdy żaden silnik nie jest gotowy. W oficjalnym Workerze zostaje w „Limitach”.

Wbudowany llama.cpp wybiera ruch tylko spośród legalnych ruchów podanych przez Arenę. Most `arena_llama_generate_legal_v1` w każdym kroku bierze najbardziej prawdopodobny token, który pasuje do początku któregoś legalnego ruchu, i kończy, gdy ruch jest pełny. To ta sama zasada, którą serwer Areny stosuje przez gramatykę GBNF. Wcześniej model odpowiadał dowolnym tekstem, więc SmolLM2-135M potrafił zamiast ruchu przepisać kawałek FEN, a to zatrzymywało turniej. Worker nadal sprawdza wynik z listą legalnych ruchów. Silnik nord nie ma tego ograniczenia.

Każdy silnik dostaje instrukcję, której używa w zadaniach Areny, a odpowiedź przechodzi tę samą regułę przyjęcia ruchu. Od wprowadzenia tego wyboru llama.cpp nie zwraca ruchów nielegalnych, dlatego wcześniejszych wyników porównania dla llama.cpp nie należy zestawiać z nowymi. Dlatego wynik porównuje cały zestaw silnik + model, a nie sam kod silnika. Strata to różnica między najlepszym a wybranym ruchem, liczona najwyżej do 10 pionków. Odrzucone odpowiedzi są liczone osobno i nie wchodzą do średniej. Punktem odniesienia jest średnia strata losowego legalnego ruchu w tych samych pozycjach. Dwa zestawy są porównywane na wspólnych pozycjach z 95% przedziałem ufności (bootstrap), a poniżej 20 wspólnych pozycji aplikacja nie wskazuje lepszego.

Kod jest w `android_engine_comparison.rs`. Porównanie uruchamia tylko użytkownik, a w jego trakcie telefon trzyma wspólne pozwolenie na lokalną operację, więc nie bierze zadań Areny. Nie ma tu tokenu, rezerwacji, dispatch ani wpływu na Elo. Wynik jest zapisywany po każdej pozycji w katalogu prywatnym `engine-comparison`. Pauza zatrzymuje silnik i nie zapisuje przerwanej pozycji, a ponowne uruchomienie zaczyna od niej. Dla llama.cpp obowiązują limity baterii, temperatury i pamięci ustawione przez użytkownika. Zmiana zestawu pozycji wymaga nowego identyfikatora, bo starsze odpowiedzi nie są z nim porównywalne.

### Pomiar szybkości modelu (#395)

Sekcja „Szybkość modelu” pod listą modeli mierzy pobrany model GGUF we wbudowanym llama.cpp. Pomiar uruchamia użytkownik przyciskiem „Zmierz szybkość” albo Admin poleceniem z panelu (#1051). Nie używa tokenu, rezerwacji ani dispatch i nie wpływa na ranking, Elo, dopuszczenie modelu ani przewidywany czas turnieju.

Jeden pomiar to najwyżej cztery rundy. Runda składa się z dwóch zadań: stałego tekstu z 32 tokenami odpowiedzi (szybkość pisania) i jednego legalnego ruchu w stałej pozycji `middlegame-045` z instrukcją z zadań Areny (szybkość czytania i pełny czas ruchu). Wynik to mediany powtórzeń, zwykle trzech. Wolny model dostaje ich mniej: po pierwszym powtórzeniu kolejna runda rusza tylko wtedy, gdy powinna zmieścić się w 5 minutach. Pierwsza runda, tuż po załadowaniu, zostaje w szczegółach, ale nie wchodzi do mediany. Szybkość to rzeczywiste tokeny z licznika llama.cpp podzielone przez czas tej samej fazy. Czego nie udało się zmierzyć, jest zapisane jako `null`, a na ekranie jako „brak danych”.

Z panelu („Steruj aplikacją”) działają „Zmierz szybkość” i „Zatrzymaj pomiar”, tylko przy włączonym „Pozwól sterować z panelu”. Aplikacja musi być na ekranie telefonu, bo Android pozwala na pomiar tylko wtedy. Telefon, który gra albo jest zajęty, najpierw się zwalnia (opis niżej). „Wykonane” oznacza, że pomiar ruszył. Ostatni wynik (bez szczegółowych próbek) i numer trwającej rundy telefon dosyła wtedy w odpytaniu o polecenia, a panel pokazuje je w „Szybkość modelu”. Gdy pomiar się nie uda, telefon dosyła też powód (`error`, do 120 znaków), aż do następnego pomiaru albo zamknięcia aplikacji. Starszy serwer odrzuca to pole, więc serwer trzeba wdrożyć przed wydaniem aplikacji. Przy wyłączonym sterowaniu nic o pomiarach nie opuszcza telefonu.

Granice pomiaru:

- Pomiar na jednej liczbie wątków trwa najwyżej 10 minut. „Zatrzymaj pomiar” i limit czasu zatrzymują silnik tą samą drogą co STOP, czekają na zakończenie wątku i zwolnienie modelu, a czas tego zatrzymania trafia do wyniku.
- Pomiar odmawia startu, gdy telefon odbiera zadania, liczy ruch, pobiera model, porównuje silniki albo ma niedokończoną aktualizację. W trakcie trzyma wspólne pozwolenie na lokalną operację, więc nie bierze zadań Areny. Te warunki dotyczą przycisku na telefonie; polecenie z panelu samo zwalnia telefon.
- Limity baterii, temperatury, ładowania i pamięci użytkownika są sprawdzane przed startem i przed każdym zadaniem.
- Czas ładowania obejmuje sprawdzenie SHA-256 pliku. Szczyt pamięci to najwyższe `VmRSS` całej aplikacji odczytywane co 50 ms, więc jest oszacowaniem od dołu, a nie limitem.

Na czas pomiaru aplikacja ustawia na WebView flagę Androida `keepScreenOn` (`keep_screen_on` w `lib.rs`), więc ekran nie gaśnie sam, także przy pomiarze zleconym z panelu; wyjście z aplikacji albo ręczne wygaszenie ekranu nadal przerywa serię. Kod jest w `android_speed_benchmark.rs`, a 10 ostatnich wyników w prywatnym pliku `speed-benchmark.json`. „Kopiuj wyniki” daje pełne dane w JSON. Zmiana zadań lub liczby rund wymaga nowego `scenario_version`, bo starsze wyniki nie są wtedy porównywalne. Obie aplikacje robią po jednym przebiegu na 2, 6 i 4 wątkach (4, ustawienie Areny, na końcu, bo panel pokazuje ostatni przebieg); wątki widać w `runtime.effective_context`. Limit wątków użytkownika pomija warianty powyżej niego. Ruchy w Arenie liczą się na 4 wątkach, a przy limicie 2 lub 3 na 2. Na telefonie właściciela (SmolLM2-360M, 28.12) ruch trwał 4,1 s na 2 wątkach, 2,3 s na 4 i 2,4 s na 6. Osobna ścieżka benchmarku z rezerwacją koordynatora (`benchmark_reserved_phone_gguf`) pozostaje wyłączona flagą `MANUAL_NATIVE_BENCHMARK_ENABLED = false`. Działanie na fizycznym telefonie nie jest jeszcze potwierdzone.

### Wnioski z testu na telefonie do wersji produkcyjnej (21.12.2026)

Test na Redmi Note 14 Pro+ (HyperOS 3, Android 16) wykazał problemy, które dotyczą też produkcyjnego pobierania modeli (#830) i każdej przyszłej funkcji Workera. Właściciel poprosił, aby uwzględnić je w produkcji.

- **Duże pobieranie musi iść przez system.** HyperOS odcina sieć aplikacji w tle. Pobieranie z procesu aplikacji (reqwest, a także HttpEngine z `WorkerQuicTransport.kt`) kończy się wtedy błędem `Software caused connection abort (os error 103)` zaraz po przełączeniu aplikacji. Systemowy DownloadManager pobiera dalej w tle, sam wznawia transfer i pokazuje postęp w powiadomieniu. Na Wi-Fi właściciela osiągnął 25–33 MB/s przy kilku plikach naraz. Produkcyjne „Pobierz” (#830) korzysta z DownloadManagera na Androidzie 14 i nowszym (#854). Na starszych systemach pobiera sama aplikacja i trzeba ją zostawić otwartą.
- **DownloadManager rezerwuje od razu pełny rozmiar pliku.** Wolne miejsce spada od razu o cały rozmiar, a rozmiar pliku częściowego nie odpowiada postępowi. Postęp trzeba czytać z `COLUMN_BYTES_DOWNLOADED_SO_FAR`, a bramka miejsca musi liczyć rezerwację systemu. DownloadManager zapisuje tylko w katalogu zewnętrznym aplikacji, a nie w `filesDir`. Przeniesienie pliku do `filesDir` nie jest zwykłym `rename` (inne montowanie) i wymaga drugiej kopii, czyli podwójnego miejsca.
- **Hugging Face przekierowuje na zmienne hosty CDN.** Stała lista hostów w `android_model_download::allowed_redirect` (`cdn-lfs.hf.co`, `cas-bridge.xethub.hf.co`, …) może przestać pasować. Eksperyment dopuszcza `huggingface.co` oraz `*.hf.co` i `*.huggingface.co` wyłącznie przez HTTPS. Błąd pobierania musi pokazywać przyczynę (host, kod HTTP, błąd sieci) i nie może znikać przy kolejnym odświeżeniu stanu. Od 12.2026 produkcyjne pobieranie GGUF (Rust i `WorkerQuicTransport.kt`) dopuszcza przez HTTPS `huggingface.co` i `*.hf.co`, bo Hugging Face przeniósł pliki na `us.aws.cdn.hf.co`; o przyjęciu pliku nadal decydują rozmiar i SHA-256. Plik `.partial` po zabitym procesie jest usuwany przy następnej próbie, także gdy model leży we wspólnym folderze, a komunikat błędu podaje wyjątek Androida. APK musi mieć uprawnienie `ACCESS_NETWORK_STATE`: bez niego wątek `CronetInit` HttpEngine zamyka całą aplikację przy starcie pobierania (log z telefonu 22.12). Podczas pobierania telefon wysyła tylko `resource-validate`; serwer traktuje to uwierzytelnione sprawdzenie jako heartbeat, inaczej po 30 s cofał dzierżawę. Od #854 na Androidzie 14+ sam transfer robi systemowy DownloadManager (tylko Wi-Fi, działa w tle, ma powiadomienie). Plik trafia najpierw do `gguf-incoming` w zewnętrznym katalogu aplikacji, potem jest kopiowany do prywatnego cache ze sprawdzeniem rozmiaru, nagłówka i SHA-256, więc na chwilę potrzeba dwa razy tyle miejsca. Zgoda Areny jest sprawdzana przed i po transferze, już z aplikacją na wierzchu. Jeśli rezerwacja (900 s) wygaśnie w trakcie, plik zostaje i kolejne „Pobierz” tylko go sprawdza. Gdy system ubije apkę w trakcie, ponowne „Pobierz” z tym samym tokenem wznawia jej własną, ważną rezerwację tego pliku; wygasłą serwer zamyka jako nieudaną i tworzy nową. Cudzych rezerwacji ani innych blokad to nie rusza.
- **CSP Tauri blokuje style dodane w trakcie działania.** Tauri dodaje nonce do CSP, więc `style-src 'unsafe-inline'` nie obejmuje elementu style utworzonego z JS. Na urządzeniu taki styl po prostu nie działa, choć w zwykłej przeglądarce działa. Dynamiczne zmiany wyglądu trzeba robić przez `element.style` albo przez klasy zdefiniowane w statycznym CSS.
- **Plik wykonywalny w jniLibs.** `scripts/verify_android_native.py` odrzuca `libnord_engine.so` („unexpected ELF interpreter”), bo jest to plik wykonywalny PIE, a nie biblioteka. Zanim nord trafi do builda CI, weryfikator musi dostać osobną, jawną regułę dla tego pliku.
- **Postęp i szacowany czas.** Przy pobieraniu wielogigabajtowym użytkownik oczekuje procentu, szybkości i szacowanego czasu (eksperyment liczy je w UI z ostatniej minuty).

## Zapasowe pobieranie aktualizacji (#917)

Oficjalny Worker Android pobiera APK najpierw z GitHuba. Gdy to się nie uda (błąd, limit, zerwane albo uszkodzone pobranie), zaczyna od nowa z kopii na serwerze Areny: `https://apk.148-113-182-137.sslip.io/releases/<tag>/<plik APK>`. Dozwolony jest tylko ten adres z dokładną nazwą wybranego APK i bez przekierowań. Rozmiar, SHA-256, pakiet, certyfikat i `versionCode` są sprawdzane tak samo jak dla pliku z GitHuba. Gdy zawiodą oba źródła, komunikat podaje oba powody.

Lista wydań pochodzi jak dotąd z feedu Areny. Od #917 feed nie zużywa limitu API GitHuba i działa z kopii na serwerze, gdy GitHub nie odpowiada (rozdział CI/CD). Ta część działa też w już zainstalowanych Workerach, a zapasowe pobieranie APK dopiero od wydania z tą zmianą.

## Pobieranie aktualizacji APK w tle (#855)

APK aktualizacji pobiera systemowy DownloadManager (`WorkerApkDownloads.kt`, `android_apk_system_download.rs`), w zwykłym Workerze i w aplikacji testowej. Pobieranie trwa po przejściu do innej aplikacji, a postęp widać w powiadomieniu systemu i w zakładce „Aktualizacje” (procent, szybkość, szacowany czas, „czekam na sieć”).

- Kolejność źródeł: GitHub, kopia na serwerze Areny (#917), a na końcu dotychczasowe pobieranie w procesie aplikacji. Następne źródło wchodzi do gry po błędzie, złym rozmiarze lub SHA-256 albo po 90 s ponawiania bez postępu. Brak sieci to czekanie, nie błąd. Anulowanie w powiadomieniu kończy próbę.
- DownloadManager sam podąża za przekierowaniami, więc źródło nie jest dowodem niczego. Rust kopiuje plik z katalogu zewnętrznego aplikacji (`apk-incoming`) do prywatnej pamięci podręcznej i dopiero na kopii sprawdza rozmiar i SHA-256. Certyfikat, pakiet i `versionCode` sprawdzane są jak dotąd. Instalator mógłby czytać z katalogu zewnętrznego, ale kopia chroni przed podmianą pliku po kontroli; na chwilę potrzeba dwa razy tyle miejsca.
- Po zamknięciu aplikacji pobieranie trwa. Ponowne „Pobierz” dla tego samego wydania dołącza do niego albo używa gotowego pliku. Pobrania innych wydań są usuwane. Aplikacja śledzi jedno pobieranie najwyżej 20 minut, czyli krócej niż 30 minut ważności zapisu, który przywraca odbieranie zadań po aktualizacji.
- Pobieranie nie rezerwuje przerwy w Arenie. Stan `idle_confirmed` jest sprawdzany dopiero przy „Zainstaluj”, więc długie pobieranie go nie zużywa.

Aktualizację pobiera wersja już zainstalowana, więc zmiana działa od następnej aktualizacji po jej wydaniu. Test na telefonie: NOT VERIFIED.

## Aktualizacje aplikacji testowej Qwen4 (#887)

Aplikacja „Worker Nord test” ma własny, prosty aktualizator (`android_test_update.rs`, `WorkerTestUpdate.kt`). Oficjalny Worker go nie używa: komendy sprawdzają `ARENA_TEST_APP_UPDATES=1`, a klasa Kotlin trafia tylko do buildu testowego.

- Adres indeksu pochodzi z `assets/qwen4-test-index.json`, który dopisuje job podpisu. Bez tego pliku aktualizacje nie działają.
- Po otwarciu i po naciśnięciu „Sprawdź aktualizację” aplikacja pokazuje nowszą kompilację z opisem zmian. Niczego nie pobiera bez naciśnięcia „Pobierz i zainstaluj”.
- APK musi leżeć obok indeksu. Przed instalacją zgadzać się muszą rozmiar, SHA-256, pakiet, certyfikat testowy i dokładny, wyższy `versionCode`.
- Przyciski są w zakładce „Aktualizacje”. Gdy telefon odbiera zadania Areny, trzeba je najpierw zatrzymać.
- Instalacja wymaga wspólnego pozwolenia na lokalną operację i nie rusza podczas testu, partii ani pobierania modelu. Zgodę zawsze daje użytkownik w oknie Androida. Pakiet modelu zostaje.

Ten aktualizator nie rezerwuje przerwy w Arenie i nie zapisuje historii aktualizacji. Test na telefonie: NOT VERIFIED.

## Odbiór zapisu przerwanej partii (#308, nieaktywny)

`android_resume_checkpoint.rs` rezerwuje generację, pobiera zapis i sprawdza kolejno metadane, rozmiar (do 1 MiB), SHA-256, wersję schematu i identyfikator zadania. Po transferze ponownie porównuje generację poświadczenia w CredentialVault. Wynik jest tylko w pamięci i traci ważność razem z rezerwacją. Moduł jest wyłączony stałą w kodzie i nie ma jeszcze wywołania z interfejsu; użyje go odtworzenie partii w #309. Testy obejmują lokalny serwer HTTP; test na telefonie: NOT VERIFIED.

## Wariant release APK

Kompilacja kontrolna i zaufane wydanie budują wariant `release`: Rust z optymalizacją, bez `debuggable`, bez zgody na nieszyfrowany HTTP w WebView i z usuniętymi symbolami debugowania. `android/configure_release_build.py` po `tauri android init` ustawia podpis jednorazowym kluczem debug runnera, a zaufane wydanie w odizolowanym jobie zastępuje go dotychczasowym kluczem Workera. Certyfikat i identyfikator pakietu się nie zmieniają, więc aktualizacja instaluje się na poprzednią wersję.

Do 0.1.18 włącznie biblioteki natywne w wydaniach nadal miały dane debugowania. Szablon Tauri wpisuje `keepDebugSymbols` w bloku `debug`, ale `packaging` działa tam dla całego modułu, więc ustawienie obejmowało też `release`. `configure_release_build.py` czyści teraz tę listę i Android Gradle usuwa `.symtab` oraz `.debug_*` (#380). Symbole dynamiczne, których używają `dlsym` i JNI, zostają. Ceną są uboższe nazwy funkcji w natywnych raportach awarii.

`scripts/report_apk_size.py <apk> [--baseline <starszy apk>]` pokazuje, z czego składa się APK: silniki, aplikacja, DEX, zasoby i narzut ZIP, przed i po rozpakowaniu. Sumy zgadzają się co do bajtu z rozmiarem pliku. CI dopisuje ten raport do podsumowania joba `apk` i odrzuca APK, w którym biblioteka natywna ma dane debugowania. Limitu rozmiaru nie ma. Pomiar wydania 0.1.18: 35,09 MB, w tym llama.cpp 21,90 MB, aplikacja Rust 6,00 MB, DEX 5,27 MB, zasoby 1,51 MB, nord 0,17 MB; biblioteki po rozpakowaniu zajmują 104,8 MB. Uruchomienie APK z usuniętymi symbolami na telefonie: NOT VERIFIED.

R8 pozostaje wyłączony, bo Rust wywołuje klasy Workera po nazwie przez JNI. `android/verify_apk_release_variant.py` odrzuca APK z `debuggable` lub `usesCleartextTraffic`, a joby atestacji i podpisu ponownie odrzucają APK z `debuggable`. Skrypty kontroli ikon i backupu czytają ścieżki z tabeli zasobów, bo wariant release je skraca. Warmup Gradle i lokalne skrypty pomiarowe nadal budują wariant debug i nie publikują APK.


Gdy pobrany APK przejdzie weryfikację, a Android nie pozwala aplikacji instalować pakietów, zakładka „Aktualizacje” pokazuje przycisk „Zezwól na instalowanie”, który otwiera ekran „Instaluj nieznane aplikacje” dla Workera. Po włączeniu zgody pobierz aktualizację jeszcze raz.

## Polecenia z panelu na telefonie

Przełącznik „Pozwól sterować z panelu” jest pod statusem lokalnej inferencji, tylko na Androidzie, i domyślnie jest wyłączony. Bez zgody aplikacja nie odpytuje o polecenia. Ze zgodą robi to co 7 sekund, gdy jest na ekranie (`poll_panel_command`, `report_panel_command`; token zostaje w części natywnej). Polecenie „Pobierz model” działa tylko po Wi-Fi (sieć bez limitu danych) i korzysta z tej samej drogi co przycisk „Pobierz”; „Usuń model” kasuje jeden plik z pamięci aplikacji (`remove_phone_model`). Pakiet Qwen4 ma osobne polecenia „Pobierz Qwen4” i „Usuń Qwen4”, korzystające z tych samych komend co przyciski na telefonie (`nord_experiment_download`, `nord_experiment_remove`). Wymagają włączonego na telefonie silnika nord, pobieranie także Wi-Fi; aplikacja zgłasza wykonanie, gdy pobieranie ruszy, a usunięcie panel potwierdza pytaniem. Starsza aplikacja nie rozpozna tych poleceń. „Aktualizuj aplikację” działa tylko w aplikacji testowej i korzysta z tej samej drogi co przycisk „Pobierz i zainstaluj” (podpis, rozmiar i SHA-256 sprawdza część natywna). Telefon odpowiada, że ma już najnowszą wersję, odmawia w trakcie zadań i pobierania, a po pobraniu APK zgłasza wykonanie i zostawia potwierdzenie instalacji człowiekowi. Oficjalny Worker odpowiada, że nie umie tego polecenia. W tym samym odpytaniu aplikacja podaje, czy llama.cpp jest włączony w sekcji „Silniki” (`llama_enabled`, #1112), więc automat modeli omija telefon, który nie zagra plikiem GGUF. Starszy serwer odrzuca to pole razem z całym odpytaniem, dlatego serwer trzeba wdrożyć przed wydaniem aplikacji.

W obu aplikacjach (oficjalnej i testowej) jest też przełącznik „Działaj w tle” (domyślnie wyłączony, działa tylko razem z „Pozwól sterować z panelu”). Włącza usługę pierwszoplanową ze stałym powiadomieniem i przyciskiem „Wyłącz” oraz blokadę uśpienia procesora, więc schowana aplikacja dalej odbiera polecenia i liczy ruchy. Aktualizację zawsze potwierdza się w oknie Androida; gdy aplikacja jest schowana, przychodzi też powiadomienie. Prośba o instalację bez okna została usunięta, bo na telefonie z HyperOS przy włączonym przełączniku okno się nie pojawiało i instalacja kończyła się anulowaniem (przyczyna niepotwierdzona). Aplikacja deklaruje w tym celu uprawnienia `FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_SPECIAL_USE`, `WAKE_LOCK`, `SYSTEM_ALERT_WINDOW` i `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`. Przy włączaniu przełącznika otwiera się ekran „Wyświetlanie nad innymi aplikacjami”. Z tą zgodą Worker po aktualizacji sam się otwiera i wraca do pracy, bez niej trzeba dotknąć powiadomienia. Po usunięciu z ostatnich aplikacji trzeba go otworzyć samemu. Zachowanie na HyperOS nie jest jeszcze sprawdzone. Aplikacja odmawia, gdy odbiera zadania (przy pobieraniu i usuwaniu), gdy pobiera model, porównuje silniki, nie ma połączenia albo gdy na telefonie naciśnięto Stop lub Pauzę.

Na czas instalacji aktualizacji aplikacja sama wyłącza „Działaj w tle” i odbiór zadań (`suspend_background_for_update`), a po uruchomieniu nowej wersji albo nieudanej instalacji przywraca je, o ile od tego czasu nie minęło 30 minut i na telefonie nie naciśnięto Stop.

## Limity proponowane z panelu (#912)

Gdy aplikacja jest na ekranie, co 30 sekund, po otwarciu i po powrocie do niej pyta Arenę swoim tokenem o propozycję limitów (`poll_limit_proposal`). Nie wymaga to „Pozwól sterować z panelu”, bo propozycja sama niczego nie zmienia. U góry aplikacji pojawia się wtedy odsyłacz, a w „Limity telefonu” lista różnic „teraz → po zmianie” z przyciskami „Zastosuj” i „Odrzuć”.

Dopiero „Zastosuj” zapisuje limity, tą samą drogą co „Zapisz limity” (`save_local_resource_preferences`, z kontrolą rewizji), i tylko te z propozycji. Niezapisane wpisy w formularzu przepadają, bo formularz pokazuje potem stan zapisany. Część natywna i strona sprawdzają nazwy i zakresy tak samo jak przy ręcznym zapisie, a nieprawidłowej propozycji nie pokazują. Bez sieci zapis działa, a Arena dowiaduje się o nim później. Gdy limity są już takie jak w propozycji, aplikacja zgłasza je jako zastosowane bez zapisu. Ze starszym serwerem propozycje się nie pojawiają, reszta działa bez zmian. Na fizycznym telefonie tego jeszcze nie sprawdzono.

## Co się teraz dzieje (#1022)

Na górze zakładki „Zadanie” jest karta z jednym zdaniem o bieżącym stanie, na przykład „Pytania kontrolne: 2 z 3”, „Telefon liczy ruch”, „Myśli przeciwnik” albo „Arena czeka na telefony”, z numerem turnieju, partii i ruchu. Gdy telefon nie gra, karta podaje powód: brak połączenia, Stop, błąd, brak modelu, wyłączony silnik, aktualizacja albo stan, który administrator musi potwierdzić w panelu.

Stan Areny pochodzi z pola `activity` odpowiedzi `board-view`, odczytywanej co 5 sekund, a w tle co około 15. Część natywna przepuszcza tylko kod stanu, liczby, stronę i nazwę modelu; treść zdań jest w aplikacji. Starszy serwer nie wysyła tego pola i karta pokazuje wtedy tylko to, co wie sam telefon. Karta niczego nie uruchamia ani nie zatrzymuje.

Przy włączonym „Działaj w tle” ten sam stan jest w stałym powiadomieniu (`background_status`). Zmienia się ono tylko razem ze stanem, bez dźwięku, i znika razem z usługą.

Podczas odbierania zadań aplikacja prosi system o niewygaszanie ekranu (`navigator.wakeLock`), bo bez „Działaj w tle” po zgaszeniu przestaje liczyć. Z tym przełącznikiem pracę przejmuje wtedy część natywna (zob. „Praca przy zgaszonym ekranie”).

## Uśpiony telefon i brak sieci (#1039)

Brak łączności z Areną (sieć, HTTP 5xx podczas restartu, HTTP 429) i utracony przydział ruchu nie wyłączają odbierania zadań. Telefon pyta dalej co 7 sekund i sam wraca do pracy. Listę takich błędów ma `arena_link.rs`; każdy inny błąd, na przykład brak pamięci albo trwająca aktualizacja, nadal zatrzymuje odbieranie do naciśnięcia Start lub polecenia z panelu.

Gdy sieć zniknie w trakcie liczenia, telefon liczy dalej i ponawia pytanie o STOP co 2 sekundy, najdłużej do końca czasu na ruch. Bez odpowiedzi Areny, że STOP nie ma, ruch nie jest wysyłany. Jeśli Arena w tym czasie unieważniła przydział, telefon porzuca ten ruch, a silnik nord jest zatrzymywany przed następnym zadaniem.

Przy włączonym „Działaj w tle” aplikacja pokazuje, czy Android ma dla niej wyłączoną optymalizację baterii, i przyciskiem otwiera systemowe pytanie (uprawnienie `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`). Tylko z tym wyłączeniem Android gwarantuje w trybie Doze sieć i blokadę uśpienia procesora. HyperOS ma dodatkowe własne ograniczenie baterii w ustawieniach aplikacji.

### Praca przy zgaszonym ekranie

Test z 28.12.2026 (HyperOS, oba Workery 0.1.23, „Działaj w tle” włączone): po zgaszeniu ekranu telefon dokończył i wysłał liczony ruch, ale nie wziął następnego zadania ani polecenia aż do włączenia ekranu. Zegary strony stanęły, a część natywna działała dalej. Dlatego od tej zmiany stronę zastępuje wtedy `android_screen_off.rs`:

- Dopóki strona działa, tylko ona pyta o zadania i polecenia. Gdy milczy 20 sekund, a usługa „Działaj w tle” pracuje, co 7 sekund pyta część natywna. Krok zadania ma jedną blokadę, więc strona i zastępstwo nigdy nie liczą naraz.
- Każde zatrzymanie na stronie jest zgłaszane części natywnej (`stop_phone_jobs`). Stop naciśnięty na telefonie wygrywa ze Startem, który już czekał w panelu.
- Bez strony działają Start, Stop, „Sprawdź połączenie” oraz pobranie i usunięcie modelu GGUF. Model można pobrać lub usunąć tylko wtedy, gdy telefon nie odbiera zadań, a pobrać tylko po Wi-Fi, tak samo jak na ekranie. W trakcie pobierania telefon nadal odbiera polecenia, ale Start, kolejne pobranie i usunięcie odrzuca jako „zajęty”; Stop nie przerywa pobierania. Inne polecenia (także pakiet Qwen4) czekają na obudzenie strony 90 sekund (aktualizacja 25 minut), a potem telefon odmawia z prośbą o otwarcie Workera.
- Po obudzeniu strona dostaje powód zatrzymania albo informację o Starcie z panelu.
- Bez „Działaj w tle”, po „Wyłącz” w powiadomieniu i po usunięciu z ostatnich aplikacji zastępstwo nie pracuje.

Test na telefonie z 28.12.2026 (HyperOS, testowy Worker 0.1.25-test.48, bez przydzielonego zadania): przez 10 minut przy zgaszonym ekranie telefon zgłaszał się co ok. 8 sekund, z jedną przerwą do 29 sekund przy przejęciu. Po usunięciu z ostatnich aplikacji przestał się zgłaszać i pokazał powiadomienie „Worker został zamknięty”.

Próba w partii z 28.12.2026 (oba Workery 0.1.27, na baterii): Worker z silnikiem nord dokończył ruch po zgaszeniu ekranu, a Worker z llama.cpp przerywał każde zadanie błędem „Local resource operation requires foreground”. Bramka zasobów czyta przed startem modelu i w trakcie ruchu baterię i temperaturę, a pozwalała na to tylko aplikacji widocznej na ekranie. Teraz ładowanie modelu i liczenie ruchu przechodzą także wtedy, gdy działa usługa „Działaj w tle”; limity baterii, temperatury, ładowania i RAM obowiązują bez zmian.

Próba automatycznego pobierania z 28.12.2026 (oba Workery 0.1.28, aplikacje schowane): oba polecenia skończyły się tym samym błędem. Dlatego przygotowanie modelu też przechodzi teraz przy schowanej aplikacji, gdy działa usługa „Działaj w tle”, a zapis pobranego pliku nie czeka wtedy na powrót aplikacji na ekran. Bez tej usługi pobieranie nadal wymaga aplikacji na ekranie, a pomiar szybkości wymaga jej zawsze. Gdy sprawdzenie odmówi w trakcie, panel pokazuje jego prawdziwy powód. Tej zmiany nie sprawdzono jeszcze na telefonie.

Próba tej poprawki w partii z 28.12.2026 (HyperOS, oba Workery 0.1.28, ekran zgaszony):

- Na ładowarce przez 18 minut każdy Worker wziął i zapisał po 8 nowych ruchów, bez przerw w kontakcie dłuższych niż 15 sekund. llama.cpp potrzebował 61–91 s na ruch, nord 53–81 s.
- Na baterii przez 12 minut powstało 9 kolejnych ruchów, także bez przerw: llama.cpp 83–98 s, nord 56–63 s.

NOT VERIFIED: praca w głębokim uśpieniu Androida (Doze), które przychodzi dopiero po dłuższym czasie w nieruszanym telefonie na baterii.

Polecenie z panelu, które potrzebuje telefonu dla siebie („Start”, „Pobierz”, „Usuń”, „Porównaj”, „Zmierz szybkość”, paczka Qwen4), nie odpowiada od razu „zajęty” (`freePhone` w `index.html`). Aplikacja wstrzymuje nowe zadania, czeka do 20 minut na koniec liczonego ruchu lub pobierania, zatrzymuje porównanie i pomiar, wykonuje polecenie i przywraca odbieranie zadań, chyba że w międzyczasie przyszedł Stop. Wstrzymane porównanie nie rusza samo. „Zajęty” zostaje, gdy telefon nie zwolni się w tym czasie albo trwa pobieranie paczki Qwen4. Podczas czekania telefon nie odbiera kolejnych poleceń, więc Stop z panelu dotrze dopiero potem. Serwer czeka na raport 30 minut (dla „Połącz”, „Stop” i zatrzymań nadal 2 minuty). NIEZWERYFIKOWANY na telefonie.

„Włącz pomiary” i „Wyłącz pomiary” zapisują ten sam przełącznik co „Pokazuj bieżące zasoby na tym urządzeniu”. Nowa rewizja preferencji przerwałaby liczony ruch, więc telefon czeka do 20 minut na przerwę między ruchami, a dopiero potem odmawia jako zajęty. Polecenie nie włącza udostępniania: próbki trafiają do Areny dopiero po zgodzie na telefonie, a powstają tylko, gdy aplikacja jest na ekranie. Aplikacja bez obsługi tego polecenia nie odpowie i wygaśnie ono w panelu.

„Porównaj” uruchamia porównanie silników (#890) dla pierwszego gotowego silnika, który nie ma jeszcze kompletu odpowiedzi, więc kolejne polecenie przechodzi do następnego. Telefon zgłasza wykonanie, gdy porównanie ruszy, a nie gdy się skończy. Odmawia, gdy żaden silnik nie jest gotowy albo wszystkie są ukończone; zajęty telefon najpierw zwalnia. „Wstrzymaj porównanie” wstrzymuje je tak jak przycisk na telefonie i cofa czekające jeszcze „Porównaj”. Pauza naciśnięta na telefonie ma pierwszeństwo: panel nie wznowi porównania, dopóki ktoś nie uruchomi go na telefonie. Starsza aplikacja nie rozpozna tych poleceń i wygasną bez odpowiedzi.

Polecenie `compare_model` (#1118) niesie SHA-256 pliku GGUF, który telefon zgłosił, i porównuje ten model w llama.cpp bez zmiany modelu wybranego na telefonie. Wysyła je Claude skryptem `claude_worker_command.py`. Odmawia, gdy llama.cpp jest wyłączony, trwa już porównanie innego modelu („zajęty”), ten model ma komplet odpowiedzi albo porównanie wstrzymano na telefonie. NIEZWERYFIKOWANY na telefonie.

Polecenie „Otwórz aplikację” (`open`, #1122) wyprowadza Workera na ekran. Powiadomienie z Areny niesie wtedy znacznik `open` i aplikacja otwiera się sama, jeśli ma zgodę „Wyświetlanie nad innymi aplikacjami”; inaczej zostaje zwykłe powiadomienie do dotknięcia. Zablokowanego ekranu nie odblokowuje, a HyperOS może wymagać jeszcze zgody na otwieranie okien w tle. Bez skonfigurowanych powiadomień nie działa. Sprawdzony 29.12 na testowej aplikacji (otwarcie z ekranu głównego i po zamknięciu). Strona zapamiętuje, że była na ekranie, nawet gdy zaraz z niej wyjdziesz.

Gdy telefon pozwala na sterowanie, z każdym zapytaniem o polecenie wysyła też krótki stan porównania silników: dla najwyżej 6 zestawów liczbę odpowiedzi, ruchów legalnych, dobrych i błędów, średnią stratę oraz medianę czasu, a dla trwającego liczbę ukończonych pozycji. Nie wysyła pozycji ani ruchów. Panel pokazuje to w „Porównanie silników”, a Claude widzi to w `status` skryptu `scripts/claude_worker_command.py`. Wyłączenie sterowania usuwa zapisany stan z Areny. Telefon pominąłby stan, gdyby zapytanie miało przekroczyć limit 2048 bajtów. Nowa aplikacja wymaga nowego serwera, więc serwer wdraża się najpierw.

### Aktualizacja oficjalnej aplikacji z panelu

Polecenie „Aktualizuj aplikację” działa też w oficjalnym Workerze (nie w 0.1.22 i starszych). Telefon sprawdza wybrany kanał wydań, pobiera APK i weryfikuje SHA-256, certyfikat oraz versionCode tak samo jak po dotknięciu przycisków. Potem zgłasza gotowość do instalacji (`install: true`), a Arena w zamian za polecenie Admina albo Claude’a potwierdza bezczynność telefonu na 30 sekund. To ta sama kontrola co „Zezwól na aktualizację teraz”: przy zadaniu, rezerwacji lub innym nierozliczonym stanie Arena odmawia, panel pokazuje powód, a instalacja nie rusza. Claude może wysłać to polecenie tylko przy włączonym „Pozwól Claude’owi wysyłać polecenia” dla tego Workera; wyłączenie przełącznika cofa czekające polecenie. Tak samo odmową kończy się wyłączone `ARENA_WORKER_UPDATE_WINDOW_ADMIN`. Rezerwacja koordynatora i kontrole instalatora pozostają bez zmian.

Przyciski instalacji w aplikacji i polecenie z panelu same przygotowują Workera: wstrzymują nowe zadania, zatrzymują porównanie silników i pomiar szybkości, czekają do 20 minut na koniec liczonego ruchu lub pobierania modelu, a po aktualizacji (albo gdy się nie uda) wznawiają odbieranie zadań. Ruchu ani pobierania nie przerywają. Przy instalacji dotknięciem aplikacja prosi też Arenę o potwierdzenie bezczynności (`confirm_idle`, wymaga serwera z tą zmianą). Instalację nadal potwierdza się w oknie Androida. Przebieg na telefonie: NIEZWERYFIKOWANY.

Instalację zawsze potwierdza człowiek. Gdy aplikacji nie ma na ekranie, a „Działaj w tle” jest włączone, powinno przyjść powiadomienie „Aktualizacja czeka na potwierdzenie” (zob. „Niedokończona aktualizacja”). Bez pracy w tle najpierw przychodzi „Polecenie z panelu Areny”, którego dotknięcie otwiera aplikację i zaczyna pobieranie. Nowa aplikacja wymaga nowego serwera, więc serwer wdraża się najpierw. Przebieg na telefonie: NIEZWERYFIKOWANY.

### Powiadomienie o poleceniu

Po włączeniu zgody aplikacja pobiera z Areny identyfikatory Firebase, prosi Androida o zgodę na powiadomienia i rejestruje token (`register_panel_push`, `android_push.rs`, `WorkerPush.kt`). Gdy aplikacji nie ma na ekranie, Start i „Sprawdź połączenie” pokazują powiadomienie „Polecenie z panelu Areny”. Trzeba go dotknąć w ciągu 10 minut. Aplikacja nie uruchamia się sama. Stop nie wysyła powiadomienia, bo poza ekranem aplikacja nie bierze nowych zadań.

Stop naciśnięty na telefonie odrzuca Start z panelu, który już czekał. Gdy następne sprawdzenie nie znajdzie czekającego polecenia, nowy Start z panelu znów działa. Zgodę na sterowanie odbiera tylko przełącznik na telefonie.

`inject_package_installer.py` dodaje `firebase-messaging` w stałej wersji, usługę `WorkerPushService` i wyłącza automatyczne tworzenie tokenu. Plik `google-services.json` nie jest częścią repozytorium ani APK. Powiadomienia wymagają usług Google Play. Na Xiaomi mogą wymagać włączenia autostartu i zdjęcia ograniczeń baterii.

### Dziennik uśpienia (#1083)

Służy do sprawdzenia po fakcie, czy głębokie uśpienie Androida (Doze) zatrzymuje Workera. Zbiera się sam przy włączonym „Działaj w tle” i nie zmienia sposobu gry.

- `WorkerSleepDiary.kt` zapisuje wejście i wyjście z Doze (głębokiego i lekkiego), włączenie ekranu i ładowania, a przy każdym wpisie także baterię, oszczędzanie energii i zwolnienie z optymalizacji baterii. Plik w pamięci aplikacji ma najwyżej 1200 wierszy.
- `android_sleep_diary.rs` dodaje potwierdzenie kontaktu co 5 minut, każdy krok zadania od 5 s i każdą przerwę w kontakcie od 45 s. Porównuje dwa zegary systemu i liczy nieudane próby, więc odróżnia uśpiony procesor, brak sieci i zamrożoną aplikację.
- Wiersze trafiają do Areny po udanym pytaniu o polecenia, najwyżej 8 naraz, tylko przy włączonym udostępnianiu telemetrii. Bez tej zgody dziennik jest kasowany na telefonie. Gdy Arena go nie przyjmie (na przykład starszy serwer), aplikacja próbuje ponownie po 10 minutach.
- Arena niezależnie zapisuje każdą przerwę od 45 s w pytaniach o polecenia, także starszych aplikacji. Wpisy obu źródeł znikają po 30 dniach.

Raport, na hoście Areny, tylko odczyt: `python3 scripts/sleep_report.py --db <baza> --hours 24`. Rozstrzyga tylko wtedy, gdy telefon wszedł w głębokie Doze: ekran zgaszony, bez ładowania, telefon nieruszany.

NOT VERIFIED: zapis i raport na telefonie.

## Strona zapasowa po błędzie aktualizacji (#949)

Gdy oficjalny Worker nie odczyta listy wydań albo nie pobierze APK, można pobrać plik ze strony `/aktualizacje` (rozdział CI/CD) i zainstalować go na obecnej aplikacji. W aplikacji testowej odpowiedź 404 z indeksu jest teraz błędem. Wcześniej wyglądała jak „Masz najnowszą wersję testową”. Lista wydań oficjalnego Workera pochodzi z tego samego serwera co strona, więc awaria całego serwera Areny wyłącza obie.

## Wspólny folder modeli (#959)

„Wybierz wspólny folder” (sekcja „Model na telefon”, obie aplikacje) zapamiętuje dostęp do `Download/AiChessArena`; inny folder nie jest przyjmowany. Po wyborze system pobiera `<sha256>.gguf` prosto do tego folderu, bez prywatnej kopii, a plik pobrany przez drugą aplikację jest tylko sprawdzany (rozmiar, SHA-256). llama.cpp ładuje taki plik z uchwytu (`arena_llama_model_open_fd`), bo Android nie pozwala otworzyć go ścieżką. Plik w tym folderze mogą zmienić inne aplikacje albo użytkownik, dlatego pełny SHA-256 jest liczony przed każdym załadowaniem. Usunięcie modelu z panelu usuwa go też ze wspólnego folderu, więc znika dla obu aplikacji. Bez wybranego folderu działa prywatny cache jak dotąd. Paczka Qwen4 (nord) nie korzysta z tego folderu.

## Centrum powiadomień (#487)

Przycisk „Powiadomienia” w nagłówku pokazuje historię z tego telefonu z ostatnich 30 dni i liczbę nowych wpisów. Listę można filtrować i oznaczyć jako przeczytaną, a każdą kategorię wyłączyć. Wyłączona kategoria znika z listy i licznika, ale jej historia zostaje.

| Kategoria | Wpisy | Źródło |
| --- | --- | --- |
| Połączenie | utrata i powrót połączenia | wynik istniejącego odczytu przydziału co 8 s |
| Zadania | zatrzymanie przyjmowania zadań po błędzie, odbiór raportu STOP przez Arenę | wynik lokalnego kroku zadania |
| Modele | start pobierania, model sprawdzony (SHA-256), błąd | „Pobierz” i polecenie z panelu |
| Aktualizacje | APK sprawdzone, zainstalowane, niezainstalowane, błąd | te same fazy co historia z #375 |

- Centrum tylko opisuje to, co aplikacja już wie. Nie wysyła zapytań do Areny i nie wpływa na zadania, STOP/ACK, dzierżawy, checkpointy ani aktualizacje. Błąd zapisu nie zmienia wyniku operacji.
- Zmiana połączenia musi trwać co najmniej 10 s w kolejnych odczytach. Pierwszy stan po starcie i dłuższa przerwa w odczytach nie tworzą wpisu.
- Powtórzenie tego samego zdarzenia zwiększa licznik wpisu i znów oznacza go jako nowy. Powtórka potwierdzonego wyniku jest pomijana.
- Wysłanie prośby o instalację nie jest wynikiem. „Zainstalowana” pojawia się dopiero po potwierdzeniu wersji przez Package Manager.
- Zapis leży w prywatnym katalogu `noBackupFilesDir/worker-notifications-v1`, osobno dla każdej pary adres Areny i identyfikator Workera (najwyżej 8 par, 500 wpisów na parę). Zawiera zamknięte kody, czas i liczby, bez tokenów, adresów, pozycji i treści błędów.
- Zapis przerwany w połowie zostawia poprzednią wersję. Uszkodzona historia jest zgłaszana jako niedostępna, a nie jako pusta. Usuwa ją tylko „Usuń historię”, które kasuje historię wszystkich par.

Ruchy w partii nie tworzą wpisów. Pobieranie paczki Qwen4 (nord) i aktualizacje aplikacji testowej nie są jeszcze wpisywane do historii. Na telefonie: NOT VERIFIED.

### Powiadomienia Androida

Gdy aplikacji nie ma na ekranie, Android powiadamia o sprawach z tabeli. Każda, poza zamknięciem, ma własny przełącznik („Powiadomienia” → „Powiadomienia na telefonie”, domyślnie włączony) i własny kanał w ustawieniach Androida.

| Powiadomienie | Kiedy |
| --- | --- |
| Telefon przestał przyjmować zadania | krok zadania zakończył się błędem, którego telefon sam nie ponawia |
| Worker został zamknięty | aplikację usunięto z ostatnich przy włączonym „Działaj w tle”; ma wspólny przełącznik z powiadomieniem wyżej |
| Brak połączenia z Areną | kolejne odczyty zawodzą co najmniej 3 minuty; powrót połączenia usuwa powiadomienie |
| Aktualizacja jest gotowa | APK pobrane, a podpis, pakiet i wersja sprawdzone; także w aplikacji testowej |

- Treść jest stała: bez tokenów, adresów, pozycji i treści błędu. Dotknięcie otwiera aplikację, a otwarcie aplikacji usuwa te powiadomienia.
- Nie ma nowych zapytań do Areny ani nowych uprawnień. W tle brak połączenia wykrywa tylko odbieranie zadań („Działaj w tle” i Start).
- Po zgaszeniu ekranu odczyty robi część natywna, tylko z „Działaj w tle” (#1039).
- „Worker został zamknięty” zależy od sygnału Androida `onTaskRemoved`. System, który od razu zabija całą aplikację (możliwe na HyperOS), nie da go pokazać.
- Gdy Android czeka na zgodę na instalację, „Aktualizacja jest gotowa” zastępuje przypomnienie opisane niżej.
- Wyłączenie kategorii na liście w aplikacji nie wyłącza powiadomień Androida i odwrotnie.

Na telefonie: NOT VERIFIED.

### Niedokończona aktualizacja

Gdy APK trafiło do Androida, ale nie zostało zainstalowane, telefon przypomina o tym w obu aplikacjach (#1060).

| Co się stało | Powiadomienie | Dotknięcie |
| --- | --- | --- |
| okno instalacji zamknięte bez decyzji | Aktualizacja czeka na potwierdzenie | otwiera to samo okno Androida |
| „Anuluj” albo nieudana instalacja | Aktualizacja nie została zainstalowana | otwiera aplikację w „Aktualizacjach”, gdzie zaczyna się nową próbę |

- Odrzucone powiadomienie wraca od razu, bez dźwięku. Znika po instalacji, na czas pokazania aplikacji na ekranie i po wyłączeniu przełącznika „Aktualizacja gotowa lub niedokończona”.
- APK, którego Android nie może zainstalować na tej aplikacji (inny podpis lub niezgodność z telefonem), nie tworzy przypomnienia.
- Po restarcie telefonu przypomnienie wraca dopiero po otwarciu i opuszczeniu aplikacji.
- Przypomnienie tylko otwiera okna. Nie instaluje i nie zmienia rezerwacji ani dzienników aktualizacji.

Na telefonie: NOT VERIFIED.
