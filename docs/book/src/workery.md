# Workery

## Aktualizacja zależności (#434)

Lockfile przypina serde_json 1.0.157, rodzinę serde 1.0.230 i pin-project-lite 0.2.19. Aktualizacja nie zmienia wersji aplikacji, protokołu ani gotowości Workera i nie oznacza dystrybucji APK. Pozostałe ostrzeżenia stosu GTK wymagają osobnego rozliczenia przed aktywacją desktopu.

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

Zakres: macierz platform, instalacja, konfiguracja, inferencja, zasoby, telemetria, aktualizacje i diagnostyka.

## Aplikacja i kontrakt

Repozytorium zawiera aplikację Worker opartą na Tauri i Rust oraz moduły GUI. Manifesty opisują wersję projektu, nie zainstalowaną wersję APK ani aktualny kanał wydania.

<!-- BEGIN generated: worker-manifest-versions -->

| Manifest | Wersja w kodzie |
| --- | --- |
| package.json | 0.1.28 |
| Cargo.toml | 0.1.28 |
| tauri.conf.json | 0.1.28 |

<!-- END generated: worker-manifest-versions -->

Zadanie zawiera tożsamość modelu, pozycję i limity inferencji; wynik jest sprawdzany przez koordynatora zgodnie z [kontraktem API](api.md). Szczegóły: [architektura i komunikacja](workery-wspolne.md), [backend inferencji](workery-inferencja.md).

Pasywna diagnostyka poświadczeń Android (#465) pokazuje wyłącznie ostatnią zredagowaną obserwację istniejącego odczytu natywnego w bieżącym procesie. Nie wykonuje dodatkowego odczytu magazynu i nie potwierdza aktualnej autoryzacji ani gotowości Workera. Brak rozstrzygającej obserwacji oznacza UNKNOWN. Szczegóły: [Android Worker](workery-android.md). Wskazanie jest czyszczone po zakończeniu lokalnej zmiany poświadczeń, także gdy odczyt diagnostyczny wyprzedził jej zakończenie.

Raport wersji aplikacji (`worker_version_report.rs`, #822) wysyłają wszystkie platformy po udanym sprawdzeniu połączenia: Android z kodem APK z Package Managera, desktop tylko jako deklarację wersji. Szczegóły: [architektura i komunikacja](workery-wspolne.md).

## Telemetria i platformy

Walidacja telemetrii i zasobów jest wspólna dla mechanizmów koordynatora; zobacz [telemetrię](workery-telemetria.md). Workflow multiplatform zawiera selektywną kompilację źródeł Workera, a oddzielny workflow testuje Rust. Status każdej platformy wymaga niezależnych dowodów: [macierz platform](workery-platformy.md).

## Podrozdziały

- [Architektura i komunikacja](workery-wspolne.md)
- [Android Worker](workery-android.md)
- [Windows Worker](workery-windows.md)
- [Linux Worker](workery-linux.md)
- [macOS Worker — Apple Silicon ARM64](workery-macos.md)
- [Backend inferencji i modele](workery-inferencja.md)
- [Telemetria i zasoby](workery-telemetria.md)
- [STOP, checkpoint i recovery](workery-recovery.md)
- [Macierz platform i dowodów](workery-platformy.md)


Źródła kodu i testów (main): [remote_worker_gui/package.json](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/package.json), [remote_worker_gui/src-tauri/Cargo.toml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/Cargo.toml), [remote_worker_gui/src-tauri/tauri.conf.json](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/tauri.conf.json), [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/.github/workflows/worker-multiplatform.yml).

## Niezależny nadzorca Android

Kod przygotowuje oddzielny pakiet nadzorcy z izolowanym executorem oraz wzajemną weryfikacją bieżących certyfikatów i UID. Worker przekazuje tylko zweryfikowany deskryptor GGUF i identyfikatory przydziału. Dziennik utrwalony przed ofertą blokuje nowe wykonanie, zmianę poświadczeń i konserwację zasobów do uzyskania dokładnego dowodu zakończenia. Po restarcie można ponowić identyczną ofertę przed rejestracją albo odtworzyć zapisany podpisany dowód. Utrata dowodu przed jego trwałym zapisem pozostawia blokadę. Brak przypiętych certyfikatów i wyłączone bramki nie pozwalają uruchomić tej ścieżki domyślnie. Testy na fizycznym urządzeniu pozostają osobnym odbiorem.

## Dobrowolny transport telemetrii (#396)

Android ma odrębną zgodę na transmisję profilu i lokalnych pomiarów. Transport korzysta z istniejącego kolektora, trwałego outboxa oraz osobnych operacji Worker API. Nie uruchamia obliczeń i nie jest dowodem gotowości. [Kontrakt i ograniczenia telemetrii](workery-telemetria.md#transport-i-zgoda-396).

## Metryki istniejącego runtime (#394)

Lokalna diagnostyka Androida udostępnia spójny snapshot oraz ostatnią obserwację sesji, bez dodatkowego kolektora i transportu. Rzeczywista dostępność zasobów, limity operatora i koszt pamięci pozostają odrębnymi dowodami. Nie zmieniono przydziałów ani gotowości.

## Trwałe preferencje lokalne Android (#398)

Etap A udostępnia natywny magazyn żądanych limitów z wersjonowaniem i atomową aktualizacją CAS. Nie zmienia aktywacji Workerów, UI, zgody raportowania, gotowości ani egzekwowania limitów przez wykonawcę. Integracja panelu i zastosowanie limitów mają odrębne etapy.

## Panel lokalny preferencji (#398, etap B)

Używa istniejącego natywnego magazynu i jednego kolektora. Wyświetla rzeczywistą lokalną migawkę #394 oraz osobną historię pomiarów. Brak dowodu zastosowanych limitów pozostaje nieznany; #295 i transport dowodów do #400 są oddzielnymi zadaniami.

## Lokalne limity natywnego wykonawcy (#295)

Etap A egzekwuje jawne preferencje dysku i energii przy przygotowaniu oraz bramkuje natywne wykonanie, które pozostaje fail-closed bez estymacji RAM. Nie uruchamia dispatchu, benchmarku, publikacji ani nowych raportów. Rewizja preferencji nie jest jeszcze dowodem applied.

## Estymator pamięci Android (#295)

Ograniczona analiza metadanych pozwala rozliczyć nominalne payloady w wąskim podzbiorze GGUF. Nie jest estymatorem górnej granicy całego RAM i nie nadaje gotowości do wykonania. Żadna flaga wykonawcza nie jest aktywowana.

## Błędy lokalnego mostu UNIX (#537)

Klient `runtime_unix_bridge.unix_request` zgłasza `BridgeError` dla błędów
transportu podczas łączenia, wysyłania i odczytu odpowiedzi. Dotyczy to także
`BrokenPipeError`, gdy peer zamknie połączenie przed wysłaniem żądania.
Zmiana nie osłabia kontroli `SO_PEERCRED`/`allowed_uid` ani allowlisty endpointów.

## Autoryzacja transakcyjna G3A (#467)

G3A (#467): źródłowa autoryzacja transakcyjna S01/S02, bez aktywacji dispatch/handoff/benchmark, zmiany bazy lub nowych uprawnień. G3B/S03, G3C/S04 i G4 oraz #295 pozostają HOLD; wymagany odrębny odbiór CI i operacyjny.

## Zezwolenie Admina na aktualizację telefonu (#473)

Karta Admina „Zezwól na aktualizację teraz” daje 30-sekundowy dowód bezczynności dla telefonu bez zadań, bez zmiany bramek instalatora. Szczegóły: [wspólne elementy Workera](workery-wspolne.md).
## Historia aktualizacji z aplikacji (#375)

Worker Android wysyła obserwacyjne zdarzenia aktualizacji do Areny (jedna kolejka w tle, bez wpływu na instalację). Szczegóły: [wspólne elementy Workera](workery-wspolne.md#historia-operacji-aktualizacji-375).

## Wspólny kreator aktualizacji (#463)

Kreator rozróżnia wybór wydania, pobranie, weryfikację, przekazanie do systemowego instalatora oraz stan rezerwacji i checkpointu. Nie deklaruje wznowienia na podstawie samego odczytu. Przekazanie hold po przerwanym zadaniu i zaufane wznowienie pozostają późniejszym zakresem; fizyczny odbiór w #473.

## Granica gotowości kreatora (#463, 4B2)

Integracja źródłowa łączy dokładne potwierdzenie B1 z jednym instalatorem i istniejącymi dziennikami; bramka uruchomienia przerwanej aktualizacji pozostaje zamknięta. Przed aktywacją rozliczyć B3, pozostałe kontrakty bezpieczeństwa i uzgodniony odbiór #473. Wyniki compile-only nie stanowią publikacji APK ani dowodu fizycznej aktualizacji.

## Spójne dowody rekoncyliacji (#463, B3.1A)

B3.1A wzmacnia natywną rekoncyliację po instalacji: rozbieżne lub niepełne dowody Androida nie pozwalają zwolnić rezerwacji. Osierocona sesja lub sam zapis hold pozostają do jawnego uzgodnienia, bez automatycznego restartu instalatora. Ścieżka przerwanego zadania nadal jest wyłączona; brak fizycznego odbioru i kontraktu resume.

## Trwały zamiar sesji i recovery pre-commit (#463, B3.1B)

B3.1B dodaje trwały zamiar utworzenia sesji w istniejącym PendingHold oraz powiązanie sesji w PendingInstall przed zapisem APK. Odzyskiwanie niezatwierdzonej osieroconej sesji dotyczy wyłącznie dokładnie rozpoznanego nowego protokołu, nigdy wznowienia instalacji. Zapis legacy albo niejednoznaczny pozostaje zablokowany. Obie bramki przerwanej aktualizacji nadal wyłączone; odbiór Androida #473.

## Rekomendacje przydziałów (#400)

Polityka v2 porządkuje wyłącznie kandydatów z kompletem aktualnych dowodów. Znana blokada oznacza `unavailable`, brak wystarczających dowodów `unknown`; remis rekomendowanych kandydatów rozstrzyga Worker ID, nie szacowana wydajność. Odbiór kontraktu i adaptera nie uruchamia dispatchu, nie zmienia kolejki i nie integruje jeszcze widoku WWW ani schedulera.

## Migawka przydziałów (#400)

Adapter odczytowy łączy gotowość zgłoszoną w maszynowym protokole z aktualną zgodą i dokładnym admission. Ocenia kandydatów wyłącznie dla wskazanego modelu/strony pary o aktualnym priorytecie. Samo zgłoszenie gotowości albo obecność w rejestrze nie potwierdza pełnej konfiguracji wykonania. Koszt pamięci, limity, obsługiwany backend oraz opcjonalne zweryfikowane GGUF wymagają rzeczywistego zaufanego źródła; bez niego wynik jest unknown lub znaną blokadą. Nawet pozytywny wynik nie oznacza gotowości obu stron partii ani aktywnego dispatchu.

## Kontrakt lokalnego launchera Android (#506 / #582)

Istniejący launcher, Handoff, preflight i nadzorca pozostają jedyną ścieżką lokalnego ciężkiego builda. Handoff v2 dla data-v1 oraz jawnego legacy wiąże chroniony profil i tożsamość montowania z próbą; historyczny v1 nie autoryzuje nowej jednostki. Kontrola rezerwy systemowej obowiązuje w obu profilach niezależnie od urządzenia worktree; zachowane są dotychczasowe progi, agregacja budżetów i mechanizm HOLD do niezależnego rozliczenia. Brak operacyjnej authority i odbioru rzeczywistej przestrzeni montowania nadal blokuje aktywację. Kontrakt nie zmienia inferencji, przydziałów ani produkcji.

Aktualizacja decyzji właściciela (11.12.2026, #581 / #506): źródłowa bramka rezerwy systemowej stosuje dokładnie 10 000 000 000 bajtów (10 GB), zastępując w tej roli 11 GiB. Lokalny próg startu 10 GiB, budżety sesji i rezerwy współdzielone nadal obowiązują. / oraz /data współdzielą jedną fizyczną pulę; odrębność wymagana przez profil pozostaje niezakwalifikowana. Zmiana źródłowa nie aktualizuje uruchomionej konfiguracji VPS. Kwalifikacja wersjonowana i operacyjny HOLD pozostają obowiązkowe; bez ciężkich buildów.

## Kontrakt nadzorcy systemd i gotowości START (#584)

Zakres #584 rozszerza lokalne kontrakty nadzorcy (`runtime_supervisor*.py`, `runtime_systemd_backend.py`, `runtime_revocation_watchdog.py`, `runtime_artifact_handoff.py`) o bramkę gotowości `START` po recovery, weryfikację teardown cgroup oraz ograniczony postęp kopiowania i unieważnień. Zmiany nie uruchamiają nowych usług ani wdrożenia na VPS.

## Modernizacja toolchainu Workera (#508)

Kandydat w istniejącym PR #577 przypina wspólną aplikację do Tauri 2.13.0 (CLI i Rust; tauri-build 2.8.0) wraz z lockfile npm/Cargo. Dla Androida preflight weryfikuje rzeczywisty natywny toolchain, wymaga celu Rust aarch64-linux-android oraz co najmniej 10000000000 wolnych bajtów. NDK r30 i receptura llama.cpp zachowują ARM64 i native API 31; zmiana hasha receptury w estymatorze nie jest nowym dowodem RAM. Ciężkie buildy lokalne pozostają niedopuszczone. Izolacja CI nie nadaje gotowości do wykonania: synthetic, configure i wspólny cold/warm wymagają odrębnych odbiorów, a faktyczne APK, podpis, instalacja oraz test fizyczny pozostają osobnymi bramkami. Nie zmieniono kanału wydania ani wdrożenia.

## Podgląd gotowości i telemetrii Workerów w panelu (#649)

Panel `/remote-workers` prezentuje bieżący stan gotowości Workera (w tym wstrzymania aktualizacji, konserwację cache modelu, rezerwacje zasobów, blokady inicjalizacji dziennika i niezastosowane wyniki) wraz ze stanem termicznym (`thermal_status`), temperaturą baterii (`battery_temperature_c`), nagrzaniem (`thermal_headroom`), baterią, CPU/RAM, załadowanym modelem i ostatnimi zadaniami z `worker_task_metrics`. Projekcja panelu ma charakter wyłącznie informacyjny i nie zastępuje bramek `check_assignment` ani `assert_worker_eligible`.

## Admission przydziału i audyt wyniku (#638)

Zakres S03 obejmuje lokalnie zweryfikowane Admission V3 i J2: [cykl przydziału](workery-wspolne.md), [wybór artefaktu i finalizację](workery-inferencja.md) oraz [obserwacyjny recovery](workery-recovery.md). Odbiór syntetycznych SQLite i testowego HTTP nie oznacza odbioru produkcyjnej migracji, fizycznego STOP, pełnej izolacji ani aktywnego dispatchu. Integracja S04 (#639) i dalsze regresje HTTP (#373) pozostają odrębnymi etapami; kolejność #638, #639, #373 nie zmienia się.

## Diagnostyczny smoke test FEN z panelu (#664)

Operator może uruchomić z poziomu `/remote-workers` jednorazowy test inferencji FEN dla konkretnego workera przez `POST /api/remote-workers/smoke-test` (`remote_worker_smoke_test.py`). Test wykorzystuje wyłącznie bieżący, świeży `model_sha256` zgłoszony w `worker_inference_capabilities`, respektuje wszystkie blokady gotowości i nigdy nie modyfikuje stanu partii ani checkpointów turniejowych; po zakończeniu lub upływie timeoutu usuwa tymczasowe przypisanie `smoke_*`.


### Ograniczenie wykonawcze #638 — SECURITY HOLD

Opis wykonawczego smoke testu FEN powyżej dokumentuje historyczny kontrakt #664, nie aktywną funkcjonalność w kandydacie #638. Po walidacji wejścia funkcja `run_fen_smoke_test` bezwarunkowo odmawia wykonania (HTTP 409 `unavailable`), przed inicjalizacją delivery, przydziałem, rezerwacją lub sprzątaniem. Odczytowa diagnostyka gotowości pozostaje dostępna; brak nowej authority, automatycznego zwolnienia dzierżawy lub zmiany J2/STOP. Przywrócenie wykonania wymaga osobnego odbioru dokładnego selektora admission i niezależnej terminalności.

## Lokalny serwer silnika na Windows (#873)

Worker desktopowy ma moduł, który uruchamia silnik (na początek `llama-server`) jako osobny proces na `127.0.0.1`, przyjmuje tylko legalny ruch i kończy proces z potomnymi. Moduł nie jest jeszcze podłączony do aplikacji. Szczegóły: [Windows Worker](workery-windows.md#lokalny-serwer-silnika-873-krok-w1-z-868).

## Aktualizator Windows z podpisem minisign (#724, etap 1)

Desktopowy Worker ma wtyczkę `tauri-plugin-updater` 2.14.1, rejestrowaną tylko na Windows i tylko przy poprawnym kluczu publicznym minisign w `plugins.updater.pubkey`. Konfiguracja zawiera klucz publiczny właściciela (ID `FF40658E0BC01354`), więc sprawdzanie aktualizacji działa na Windows; nadal nic nie jest wydane. Komenda `check_windows_update` sprawdza manifest wydania; pobranie i instalacja (`install_windows_update`) startują dopiero po kliknięciu użytkownika i tylko dla wersji, którą zobaczył. Szczegóły i etapy: [Windows Worker](workery-windows.md#aktualizator-i-podpis-instalatora-724).

## Instalator NSIS Windows (#724, etap 2a)

CI Windows buduje niepodpisany instalator NSIS per-user i sprawdza go cichą instalacją i deinstalacją. Szczegóły: [Windows Worker](workery-windows.md#instalator-nsis-w-ci-724-etap-2a).

## Podpisywanie aktualizacji Windows (#724, etap 2b)

Ręczny, zaufany workflow podpisuje artefakt aktualizatora Windows kluczem właściciela (GitHub Secret) i weryfikuje go kluczem publicznym przed utworzeniem `latest.json`. Bez klucza publicznego odmawia. Nie publikuje wydania. Szczegóły: [Windows Worker](workery-windows.md#zaufany-workflow-podpisujący-aktualizacje-724-etap-2b).

## Wygląd GUI „Nocna arena” (#754)

GUI Workera używa tokenów kolorów panelu (#749) z trybem jasnym według systemu, fontów OFL pakowanych w `remote_worker_gui/public/fonts/`, znaku skoczka w nagłówku i dolnego paska sekcji na wąskich ekranach. ID, logika i CSP bez zmian. Szczegóły: [wspólne elementy Workera](workery-wspolne.md#wygląd-gui-nocna-arena-754).

## Ekrany zakładek Workera (#755)

Kroki połączenia, przycisk „Pokaż/Ukryj” dla tokenu (zmienia tylko typ pola), karta sprawdzonego wydania i wyraźniejszy podgląd zadania. Bramy aktualizatora i STOP bez zmian. Szczegóły: [wspólne elementy Workera](workery-wspolne.md#ekrany-zakładek-workera-755).

## Ikona skoczka Areny (#811)

Wszystkie ikony Workera pokazują logo skoczka Areny, tę samą grafikę co favicon panelu WWW (#809): ikona launchera Androida (`android-pawn.svg`, nazwa historyczna), ikony Windows (`icon.ico`) i Linux (PNG) oraz logo w nagłówku aplikacji (inline SVG). Szczegóły plików: `remote_worker_gui/ICONS.md`. Nowa ikona trafia do użytkowników dopiero z następnym wydaniem; zmiana nie jest wydaniem i nie zmienia RELEASE NO-GO.

## Opcjonalny silnik nord na Androidzie (#861)

APK Workera zawiera opcjonalny silnik nord dla modelu Qwen4-35B-A3B (#841). Jest domyślnie wyłączony: dopiero włączenie nord w sekcji „Silniki” (#864) pokazuje pobieranie pakietu (ok. 24 GB, tylko Wi-Fi) i lokalny test 5 ruchów. Silnik nie gra jeszcze w turniejach Areny; Worker nadal liczy ruchy przez llama.cpp. Szczegóły: [workery-android.md](workery-android.md).

Oficjalny Worker Android pobiera aktualizację z GitHuba, a gdy to się nie uda, z kopii na serwerze Areny (#917).

Osobna aplikacja „Worker Nord test” ma własne aktualizacje, czytane z jej własnego indeksu (#887). Oficjalny Worker z nich nie korzysta. Szczegóły są w rozdziale Workery Android.

## Wybór silnika w Workerze Android (#864)

Sekcja „Silniki” w zakładce Limity pokazuje silniki wbudowane w APK: `llama.cpp` (domyślnie włączony) i `nord` (domyślnie wyłączony). Naraz liczy tylko jeden, a wyboru nie można zmienić w trakcie zadania. Wyłączony `llama.cpp` nie zgłasza Arenie gotowości, więc telefon nie dostaje nowych zadań. Projekt i kolejne kroki: [#863](https://github.com/MarVinPL/ai-chess-arena/issues/863), szczegóły: [workery-android.md](workery-android.md).

## Zapis przerwanej partii po aktualizacji (#308, nieaktywny)

Telefon, któremu aktualizacja przerwała partię, będzie mógł pobrać swój zapis z Areny i sprawdzić go bajt po bajcie. Mechanizm jest wyłączony w kodzie po obu stronach, a samo pobranie niczego nie wznawia. Serwer ma już wyłączoną obsługę wznowienia: zadanie rusza dalej najwyżej raz i dopiero po podpisanym dowodzie z telefonu. Odtworzenie partii w silniku telefonu jest jeszcze do zrobienia (#309). Szczegóły: [odzyskiwanie](workery-recovery.md#pobranie-zapisu-po-aktualizacji-308-nieaktywne) i [Android](workery-android.md#odbiór-zapisu-przerwanej-partii-308-nieaktywny).

## Odzyskiwanie stanu idle po czystym restarcie serwera (#899)

Czysty restart usługi `ai-chess-arena.service` nie wymaga już ręcznego odblokowywania wcześniej bezczynnych telefonów po SSH: przy pierwszym uwierzytelnionym zgłoszeniu `ready` albo naciśnięciu „Pobierz” (`prepare_gguf`) koordynator zużywa jednorazowy bilet czystego restartu (`worker_clean_restart_recovery`, ważny 24 h) i przywraca `idle_confirmed`. W razie awarii lub niepewnego stanu nadal obowiązuje fail-closed `unknown` z awaryjną akcją Admina w `/remote-workers`. Wyjątkiem jest samo pobranie modelu: aplikacja może je wykonać po jednorazowym potwierdzeniu, że nic lokalnie nie trwa (#853), ale stan `unknown` pozostaje.

## Kanały aktualizacji Workera Windows

Od #724 Worker Windows korzysta z tej samej listy „Kanał aktualizacji” co Android (Latest albo Pre-release/Nord) i może sam sprawdzać oraz, po włączeniu trybu „Instaluj sama”, instalować podpisane wydania. Domyślnie tylko powiadamia. Szczegóły: [Windows Worker](workery-windows.md#kanały-i-automatyczne-aktualizacje-windows-724).
