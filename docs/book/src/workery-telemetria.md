# Telemetria i zasoby

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Raport i magazyn

TelemetryReport.canonical sprawdza wersję schematu, identyfikatory, numer sekwencyjny, czas próbki oraz rodzaj strumienia. Profil i dane zasobów są walidowane odrębnie, po czym powstaje kanoniczna reprezentacja i digest. WorkerTelemetryStore rozdziela zgodę, rejestrowanie, retencję, agregację oraz snapshot. Snapshot do panelu jest przeznaczony dla zaufanego wywołującego po autoryzacji, bez materiału poświadczeń. Testy magazynu obejmują izolację Workerów, zgodę, idempotencję, retencję i wycofanie zmian przy błędzie.

## Ocena dopasowania modelu

assess_android_model ocenia dodatkowy koszt pamięci względem aktualnej próbki koordynatora oraz rezerw. Szacunek nie jest pomiarem rzeczywistego zużycia po załadowaniu. Digest cache musi pochodzić z weryfikacji dokładnego pliku. Nie podajemy stałych limitów jako aktualnie aktywnej konfiguracji urządzenia.

## Rezerwacje i ograniczenia

WorkerResourceReservations.validate wymaga ponownej autoryzacji przed transferem, publikacją lub startem; odmowa nie zwalnia rezerwacji. Rekonsyliacja jest zastrzeżona dla zaufanego koordynatora z niezależnym dowodem terminalnego cleanup. Raport Workera, samo wygaśnięcie lub zgodność tożsamości nie wystarczają. Wyjątek praktycznej ścieżki #830: rezerwację `prepare_gguf` utworzoną przez telefon (`resource-request`) zwalnia jego własny raport `resource-complete`, zapisywany osobno jako raport Workera, nie jako dowód cleanup (zob. [Bezpieczeństwo](bezpieczenstwo.md)). Testy obejmują wyścigi, restart, odmowę ponownej autoryzacji, brak resolvera i niezależną obserwację cleanup. Nie utożsamiamy telemetrii z dostępnością, idle ani fizycznym PASS.

Źródła kodu i testów (main): [worker_telemetry.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/worker_telemetry.py), [android_model_resource_policy.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/android_model_resource_policy.py), [remote_worker_resource_reservations.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_resource_reservations.py), [remote_worker_gui/src-tauri/src/android_resource_snapshot.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_resource_snapshot.rs), [tests/test_worker_telemetry.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_worker_telemetry.py), [tests/test_android_model_resource_policy.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_android_model_resource_policy.py), [tests/test_remote_worker_resource_reservations.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_resource_reservations.py).

## Blokada zasobów przy przekazaniu (#291)

Trwały dziennik przekazania do nadzorcy stanowi dodatkową bramkę otwarcia sesji GGUF i wyłącznej konserwacji. Ponowne otwarcie w recovery wymaga zgodności dokładnego dziennika i zachowania lokalnego permitu. Sam snapshot zasobów, zakończenie lokalnej sesji albo restart Workera nie potwierdza zakończenia pracy izolowanego executora i nie upoważnia do GC modelu. Nie zmieniono schematu raportów telemetrii.

## Transport i zgoda (#396)

Wersjonowany kontrakt HTTP v1 ma dwie [operacje maszynowe](api.md#transport-telemetrii-v1-396), niezależne od flag inferencji. Serwer domyślnie OFF; aplikacja Android od #1037 sama włącza zgodę po połączeniu, jeśli na telefonie nie ma żadnej wcześniejszej decyzji; włączenie/wyłączenie wymaga CAS epoki. Przy odwołaniu bez purge historia pozostaje, rotacja tokenu unieważnia aktywną epokę w transakcji. Raport wymaga bieżącej zgody; identyczny replay zwraca pierwotne potwierdzenie bez ponownej agregacji. Retencja potwierdzeń jest ograniczona do 128 na strumień i 24 h; brak potwierdzenia po retencji nie jest dowodem zapisu.

Natywny Android utrwala intencję włączenia, marker sesji oraz co najwyżej jeden oczekujący raport w prywatnym katalogu no-backup, bez tokenu. Zapis atomowy obejmuje fsync pliku, katalogu i kontrolę odczytu. Po restarcie nowy proces wznawia raportowanie tylko z trwałego stanu ON, gdy Arena potwierdzi tę samą aktywną epokę dla tego samego powiązania; zamiar wyłączenia jest zapisywany przed oczekiwaniem na trwające operacje i blokuje wznowienie. Każdy niepewny stan nadal blokuje wznowienie; jawne uzgodnienie pozostawia stan OFF, a nowe włączenie wymaga zgody. Poprzednie nierozliczone powiązanie jest sygnalizowane bez przenoszenia sekretu. Klient ogranicza próby do trzech na cykl, zachowuje tożsamość raportu i zmienia nonce; po 24 h porzuca oczekujący raport bez ponownego użycia sekwencji. Konflikt, niezgodne ACK lub cofnięcie zegara blokują raportowanie. Nie ma usługi tła; istniejący kolektor zachowuje interwał 15 s aktywnie i 60 s bezczynnie. Nieznana aktywność jest null, a nie deklaracją idle. Zatrzymanie lokalne nie cofa żądania już odebranego przez serwer.

Źródła zweryfikowanej rekonstrukcji (nie dowód wdrożenia): [adapter HTTP](https://github.com/MarVinPL/ai-chess-arena/blob/a0b4539fc81f18298fdc734cf1358acdb7242f81/worker_telemetry_http.py), [magazyn](https://github.com/MarVinPL/ai-chess-arena/blob/a0b4539fc81f18298fdc734cf1358acdb7242f81/worker_telemetry.py), [rdzeń klienta](https://github.com/MarVinPL/ai-chess-arena/blob/a0b4539fc81f18298fdc734cf1358acdb7242f81/remote_worker_gui/src-tauri/src/android_telemetry.rs), [transport Androida](https://github.com/MarVinPL/ai-chess-arena/blob/a0b4539fc81f18298fdc734cf1358acdb7242f81/remote_worker_gui/src-tauri/src/android_telemetry/platform.rs), [regresje HTTP](https://github.com/MarVinPL/ai-chess-arena/blob/a0b4539fc81f18298fdc734cf1358acdb7242f81/tests/test_worker_telemetry_http.py). Odbiór rzeczywistego JNI/HTTPS, restartu Androida i pomiarów sprzętowych pozostaje w testach fizycznych #473. Zgoda w tle i pełne metryki natywnego runtime pozostają poza zakresem #396.

### Temperatura baterii i nagrzanie

Próbka zasobów ma opcjonalne pole `battery_temperature_c`: temperaturę baterii w stopniach Celsjusza z ostatniego komunikatu systemu `ACTION_BATTERY_CHANGED`. To nie jest temperatura procesora. Ogólny stan termiczny telefonu nadal opisuje `thermal_status` (0–6), a limity Workera korzystają tylko z niego. Aplikacja i serwer przyjmują zakres od -40 do 120 °C; brak odczytu lub wartość spoza zakresu aplikacja wysyła jako null.

Pole `thermal_headroom` to wynik `PowerManager.getThermalHeadroom(0)` (Android 11 i nowszy): 1,0 oznacza próg mocnego ograniczania wydajności, a wartości powyżej 1,0 telefon przegrzany. Panel i aplikacja pokazują je jako procent progu. To nie są stopnie ani temperatura procesora, a wartości z różnych modeli telefonów nie są wprost porównywalne. Przyjmowany zakres to 0–10; gdy telefon nie obsługuje odczytu, aplikacja wysyła null. Android zaleca odczyt nie częściej niż co 10 s, a kolektor robi to najwyżej co 15 s.

Oba pola trafiają do agregatów godzinowych tak jak inne liczby.

Serwer odrzuca nieznane pola, a odrzucony raport zatrzymuje udostępnianie na telefonie do ręcznego uzgodnienia. Serwer z obsługą tych pól musi więc działać przed instalacją aplikacji, która je wysyła, i nie można go potem cofnąć do starszej wersji, dopóki takie aplikacje działają.

## Lokalne obserwacje runtime (#394)

Pasywny snapshot v1 współdzieli MeasurementSession, NativeMeasurements i OwnerObservations. Ma losowy identyfikator procesu i właściciela sesji, generację konfiguracji powiązaną z sesją oraz aktualny model/digest wyłącznie przy spójnym odczycie załadowanego właściciela. Ostatni wynik lokalny po join zawiera powiązaną tożsamość model/version/decision, czasy i liczniki; przy nieudanej lub anulowanej sesji brak niezmierzonych danych pozostaje null. Nie przechowuje kopii zasobów z kolektora, promptu ani ruchu. Stan ograniczony do aktywnego właściciela, ostatniego wyniku oraz ostatniego kompletnego pomiaru w RAM; ostatnia poprawna próbka nie znika po błędzie, odmowie lub anulowaniu. Są to osobne rekordy z własną tożsamością. Restart ich nie odtwarza. Etap 1 nie zmienia transportu #396, zgody, SQLite ani retencji; nie powstaje producent kompletnego runtime fit dla #400. Estymacja pamięci, limity i zdalne powiązanie dowodów pozostają w oddzielnych zatwierdzanych etapach.

`last_outcome` i `last_complete_measurement` oznaczają ostatni zaobserwowany wynik i ostatnią kompletną próbkę pomiarową (opcjonalne dane mogą pozostać null). Nie są bieżącym dowodem gotowości. Brak rejestracji właściciela z powodu zajętego rejestru lub braku identyfikatora zwiększa observation_gaps. Niedostępny rejestr daje history_available=false; nie oznacza potwierdzonego braku historii.

## Preferencje lokalne a dowody dopasowania (#398)

Magazyn preferencji #398 jest lokalny, nie jest drugą SQLite Areny ani drugim kolektorem. Nowa rewizja przy każdym zatwierdzonym zapisie odróżnia desired od później egzekwowanej konfiguracji; zapis preferencji sam nie tworzy dowodu applied ani readiness. Rezerwy wymagają jawnego potwierdzenia przed użyciem w #400, a unknown opcjonalnego limitu nie wolno utożsamiać z not_configured. Background pozostaje unsupported/OFF. Istniejący dziennik #396 jest jedynym autorytetem zgody, epoki i outboxu; etap A nie zmienia transportu i nie włącza monitoringu lub udostępniania. Egzekwowanie przez #295 i zdalne raportowanie dowodów pozostają osobne.

## Monitoring lokalny po integracji #398

Pomiary lokalne są domyślnie włączone i można je wyłączyć w aplikacji. UI uruchamia je tylko po trwałym odczycie zapisanego ustawienia i dokładnej rewizji. Nie włącza to wysyłania do Areny. Natywna bramka sprawdza aktualny zapis w tym samym mutexie co CAS; zapis nowej rewizji wcześniej rozbraja dotychczasowe próbkowanie. Błąd nie daje potwierdzenia nowego ustawienia. Wstrzymanie i odczyt preferencji nie wymagają sieci. Widoczność WebView i istniejące natywne sprawdzenie foreground obowiązują nadal. Wspólna pętla 15 s, jeden kolektor i jego 15/60 s cache: aktywny pomiar starszy niż 15 s lub nieaktywny/nieznany starszy niż 60 s jest odrzucany z lokalnego widoku, a nieznana aktywność jest jawnie oznaczona. To lokalna polityka prezentacji, nie bardziej rygorystyczna bramka rekomendacji #400. Tworzenie nowych próbek zasobów wymaga włączonego lokalnego monitoringu. Wyłączenie monitoringu nie odwołuje zgody #396: przy aktywnej zgodzie profil i wcześniej przygotowany, nieprzeterminowany raport mogą nadal być wysyłane lub ponawiane. Osobna akcja „Wyłącz udostępnianie” zatrzymuje nowe raporty i retry lokalnie, usuwa oczekujący raport z dziennika po trwałym zapisie i inicjuje odwołanie zgody; potwierdzenie serwera może oczekiwać na połączenie. Nie cofa to żądania już odebranego przez serwer. Nie zmieniono dziennika zgody, retry/epoch/rotation, SQLite ani transportu.

## Lokalne odczyty bezpieczeństwa (#295, etap A)

Ten sam kod odczytu baterii, ładowania i termiki jest współdzielony z istniejącym kolektorem #393. Wyraźnie autoryzowana operacja lokalna może wykonać ograniczony odczyt na pierwszym planie niezależnie od opt-in monitoringu i raportowania. Ładowanie modelu i liczenie ruchu mogą go wykonać także przy zgaszonym ekranie, gdy działa usługa „Działaj w tle” (#1039); zwykłe próbki pomiarów nadal powstają tylko na pierwszym planie. Odczyt bezpieczeństwa nie tworzy raportowanej próbki, nie zmienia cache kolektora, jego zgody, epoki lub interwału. Transfer korzysta z istniejących kontroli lokalnych i ponownej autoryzacji: rewizja jest sprawdzana przy każdym callbacku, trwały rekord i aktualne dane energetyczne na granicach force, odczyt energii poza nimi najwyżej raz na 2 s. Brak wymaganych pomiarów odmawia operacji. To sprawdzenia na granicach, nie ciągła gwarancja termiczna, limit pamięci ani dowód applied. Background nadal OFF.

## Częściowy dowód rozmiaru tensorów a RAM (#295)

Lokalny wynik estymatora jest osobny od próbek kolektora i historycznych metryk #394. `partial_payloads` opisuje zapisane tensory i nominalne tensory KV przy zreviewowanej polityce źródłowej. Pełny koszt dodatkowego szczytu, źródło próbki, rzeczywisty build i zastosowana konfiguracja nie są potwierdzone. Nie wolno przenosić częściowych liczb do `AndroidMemoryEstimate` #399 jako kosztów RAM. Nie zmieniono zgody #396, SQLite, outboxa, limitów wire ani kolektora.

## Częściowy dowód struktury Llama (#295, B3a)

W istniejącym lokalnym wyniku analizy metadanych po sprawdzeniu deskryptora może pojawić się dense_spm_topology z licznością słownika, tekstu, tensorów i nominalnymi żądaniami. Nie przechowuje treści słownika ani tokenów. Nie jest dowodem RAM, applied revision ani zmianą zakresu zgody. Pola weights_bytes, kv_cache_bytes, runtime_overhead_bytes, additional_peak_bytes i resource_sample_id pozostają null. Brak zmian transportu #396/#397 i bramki #399/#400.

## Brak nowego dowodu RAM (#295, B3b)

Częściowy sizing metadanych grafu nie jest publikowany w telemetrii ani podłączony do MemoryEstimate v1. Wszystkie pola pełnej granicy RAM i resource_sample_id pozostają null. Bez nowego odczytu zasobów, cache, zgody, HTTP i zapisu SQLite.

## CacheObservation v1 — ograniczona ważność (#295, C1)

Jeden nietrwały wpis na proces, bez dodatkowej bazy, okresowego skanowania czy pliku. Zawiera schema_version, state=verified_local, scope=app_process_cache_observation, verification_method=sha256_size_gguf_magic, verification_id (nonce), process_session_id (nonce procesu), cache_generation, model_id/version_id/decision_id/SHA-256/size_bytes, verified_at_ms i valid_until_ms. Nie ma ścieżki, inode, URL źródła, sekretów ani tokenów. 15 s to konserwatywny maksymalny okres także przy bezczynności; obowiązują jednocześnie oryginalny czas ścienny i monotoniczny (granica wyłączna, czas cofnięty/nieznany odmawia). Odczyt nie zmienia czasów i nie odświeża dowodu. Natywny wewnętrzny reader dla C3 sprawdza zdarzenia nieblokującego jednorazowego watch, metadane prywatnego katalogu/pliku oraz ponownie generację, zdarzenia i sesję dowodu; nie otwiera modelu do odczytu treści i nie hashuje. Brak, przeterminowanie, niepewność, zmiana lub zajęty stan daje brak dowodu, a nie zweryfikowaną nieobecność modelu. Nie podłączono jeszcze readera do IPC/UI, transportu #396/#397 ani #400. CacheObservation nie jest zdalną atestacją, potwierdzeniem gotowości ani dowodem pamięci.

## Lokalna projekcja rewizji zasobów (#295, C2)

Zachowujemy najwyżej jeden ostatni udany last_preparation_check w istniejącym ObservationStore #394. To lokalna historia i oddzielna obserwacja, a nie aktualny zasób do przydziału. Rewizja w historii nie jest przepisywana po zapisie preferencji. Pole checked_revision pojawia się wyłącznie, gdy rewizja, wewnętrzna generacja i wszystkie limity są identyczne z aktualnym trwałym odczytem, ostatnia próba przygotowania jest tą samą próbą, a oryginalne czasy (dysk/energia/koniec) nie są starsze niż 15 s według zegara ściennego i monotonicznego (granica wyłączna). Brak, czas przyszły/cofnięty, niepewny zapis, nowsza nieudana próba lub zajęty rejestr nie potwierdzają bieżącej zgodności. Historia pozostaje odrębna, bez odnawiania czasu. Odczyt nie uruchamia kolektora, nie mierzy energii ani dysku i nie wpływa na zgodę #396/#397. UI i łączenie z CacheObservation pozostają w C3; brak zmian raportu HTTP i bazy.

## Projekcja lokalna C3

CacheObservation jest odczytywany raz w istniejącej ręcznej diagnostyce, z własnym cache_observed_at_ms; resource_revisions ma odrębny observed_at_ms. Po odczycie rejestru native sprawdza jeszcze oryginalną granicę czasu ściennego cache, a UI odrzuca błędne wersje, zakresy, identyfikatory, przyszłe czasy, wygasłe dowody i niespójny checked_revision. UI zachowuje poprawną historyczną kontrolę przy utracie bieżącej zgodności, nie odnawia żadnego czasu. Pokazuje stany i czasy w chwili ręcznego odczytu, nie bieżącą gwarancję ważności między odczytami; brak automatycznego odświeżania lub ponownego hashowania. To nie jest wspólna atomowa migawka trzech rejestrów. Żadne z tych pól nie jest dodane do transportu #396/#397 ani #400, nie ma nowych zgód, raportów, outboxa lub bazy danych.

## Świeżość na potrzeby rekomendacji (#400, polityka v2)

Monitoring zachowuje dotychczasowe progi 15 s przy aktywności true oraz 60 s w pozostałych przypadkach. Rekomendacja stosuje 60 s wyłącznie dla jawnego false i 15 s dla true oraz nieznanego null/brak pola. Granica jest włącznie, liczona od wcześniejszego z observed_at_ms i received_at_ms; retry nie odświeża czasu przyjęcia. Nieznana aktywność nie jest dowodem idle. Dane odrzucone przez ostrzejszy próg nie są przekazywane jako bieżące do #399. Wymagany jest odczyt aktualnej epoki z bieżącym poświadczeniem, bez korzystania z historycznych pomiarów po re-enable. Ważność pozytywnej rekomendacji kończy najwcześniejsza granica kolejki, admission, gotowości, próbki (koniec włącznie + 1 ms) i poświadczenia. Wynik może utracić aktualność przed terminem wskutek zmiany stanu. Niezależnie od czasu każde nowe wyliczenie wymaga świeżej transakcji.

## Telemetria w migawce koordynatora (#400)

Epoka i próbka są odczytywane od nowa razem z kolejką, admission i bramką gotowości. Dodatkowe dowody kosztu pamięci, limitów i cache muszą należeć do dokładnego selektora wykonania, Worker ID, bieżącej epoki i próbki oraz mieścić się w swoim oknie ważności. Rekomendacja nie uznaje powtórnego odczytu tego samego zegara za dowód aktualności. Termin kończy się najwcześniej po 5 s albo przy wygaśnięciu któregokolwiek dowodu. Testowe wartości pełnej konfiguracji służą wyłącznie regresji adaptera; rzeczywiste źródło i pomiary pozostają do rozliczenia.

## Zmiana tożsamości receptury a dowody zasobów (#508)

Aktualizacja RECIPE_SHA w android_memory_estimate.rs identyfikuje nową recepturę toolchainu, nie nowy pomiar zasobów. Zachowane częściowe payloady i nominalne wielkości nie dowodzą rezydencji modelu ani całkowitej alokacji. Nie zmieniono schematu telemetrii, transportu, źródła próbek, opt-in ani reguł powiązania dowodu z konkretną sesją. Pełny koszt dodatkowego szczytu RAM oraz resource_sample_id pozostają niepotwierdzone; nie wolno przenosić wyników poprzedniego binarnego runtime na kandydata z nowym NDK. Inwentaryzacja dysku hosted CI jest odrębnym dowodem zasobów budowania, nie telemetrią Workera ani zgodą na inferencję.

## Dziennik uśpienia (#1083)

Przy włączonym „Działaj w tle” i udostępnianiu telemetrii Android wysyła także dziennik uśpienia. W odróżnieniu od próbek zasobów powstaje on także przy zgaszonym ekranie. Ma osobną trasę, tabelę i 30 dni przechowywania; opis jest w rozdziale [Worker Android](workery-android.md).
