# Bezpieczeństwo

Status: dokumentacja robocza, zweryfikowana względem analizowanego kodu i testów; końcowy odbiór pozostaje w #498. Nie potwierdza wdrożenia ani fizycznego E2E.

Zakres: granice zaufania, autoryzacja, integralność, ograniczenia i procedury odzyskiwania. Nie umieszczać sekretów ani szczegółów wewnętrznej konfiguracji.

## Granice zaufania

Panel i Worker mają odrębne granice uwierzytelnienia. W `arena_auth.py` hasła są hashowane z solą za pomocą PBKDF2-HMAC-SHA256; porównania używają compare_digest. Sesja ma podpis HMAC i kontrolę czasu, a funkcja origin_allowed porównuje origin z konfiguracją. Testy obejmują błędne dane logowania, manipulację podpisem, wygaśnięcie sesji, ograniczenie prób i flagi cookie.

## Integralność wejścia i wyników

Koordynator nie akceptuje dowolnego polecenia w protokole inferencji: waliduje dokładne pola, typy, hash modelu, pozycję, wynik UCI i fencing token (v4). Warstwa HTTP odrzuca niejednoznaczne ramowanie i nie zwraca treści nieufnego żądania w błędzie walidacji. W rejestrze decyzji modelowych konieczny jest aktor z zaufanej granicy oraz dokładne powiązanie artefaktu; zgłoszenie przeglądu nie jest zgodą na dopuszczenie.

## Zakres publiczny dokumentacji

Nie kopiować sekretów, wartości środowiskowych, danych urządzeń ani surowych audytów. Jawna lista źródeł mdBook i walidacja public_scope ograniczają publikację, ale nie zastępują ręcznego przeglądu. Opis mechanizmów nie jest certyfikatem bezpieczeństwa ani dowodem ich aktywacji na produkcji.

Źródła i testy: [arena_auth.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/arena_auth.py), [remote_worker_protocol.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_protocol.py), [remote_worker_http_validation.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_http_validation.py), [model_admission.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/model_admission.py), [tests/test_arena_auth.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_arena_auth.py), [tests/test_remote_worker_protocol.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_remote_worker_protocol.py), [docs/book/public_scope.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/docs/book/public_scope.py).

## Rozdzielenie autoryzacji (#314)

Rozpoznane operacje maszynowe i niezależnie podpisany obserwator STOP są obsługiwane przed kontrolą sesji panelu. Token Workera nie uprawnia do WWW; sesja WWW i Origin nie zastępują poświadczeń maszyny. Login/logout zachowują własne bramki, pozostałe mutacje WWW wymagają sesji i sprawdzenia Origin. Publiczny feed wydań jest wyłącznie informacyjny i nie jest zgodą na instalację. Zachowano wspólny ścisły parser i rate policy, reautoryzację, fencing i checkpointy; loopback nie jest częścią publicznej tablicy tras. Refaktoryzacja nie włącza dispatchu, nie zmienia kluczy ani konfiguracji produkcyjnej.

## Zgoda i odwołanie telemetrii (#396)

Po admission peer i ścisłym parserze następuje uwierzytelnienie maszyny, limit tożsamości i ponowna autoryzacja w transakcji. Sesja WWW nie zastępuje tokenu. Zgoda ma losową epokę, CAS blokuje nieaktualne zmiany, a replay identycznego raportu nie odświeża czasu przyjęcia. Rotacja tokenu i odwołanie zamykają aktywną epokę bez automatycznego kasowania historii. Klient Android nie zapisuje tokenu w dzienniku telemetrii ani nie zwraca go przez IPC; wiąże zgody z origin, Worker ID i generacją poświadczenia. Niepewny zapis, restart lub konflikt oznaczają brak automatycznego wznowienia. Wyłączenie lokalne nie gwarantuje natychmiastowego odwołania na serwerze bez łączności.

## Pasywne metryki nie są autoryzacją (#394)

Odczyt diagnostyczny nie mintuje readiness, lease, dowodu STOP/ACK, integralności zdalnego cache ani potwierdzenia checkpointu. Weryfikacja GGUF pozostaje w istniejącym lifecycle. Czytnik zwraca unknown przy niespójnym właścicielu, bez kopiowania ścieżek, sekretów, promptów lub danych urządzenia. Obserwacja join nie jest dowodem quiescence. Odczyt mostu używa atomowej rewizji, odczyt rejestru diagnostycznego try_lock; brak blokowania engine_mutex przez czytnik. Nie zmieniono transportu ani egzekwowania blokad.

Rejestracja i odczyt używają try_lock; finalizacja pojedynczego wcześniej przypisanego rekordu jest jednokrotna i nie pobiera mutexu rejestru. Timingi właściciela i stan join są atomowe; nawet ścieżka wczesnego STOP nie czeka na czytnika diagnostyki. Brak możliwości rejestracji nie blokuje wykonania ani STOP.

## Atomowe preferencje operatora (#398)

Natywny magazyn app-private ogranicza dokument do 4096 B, waliduje zamknięty schemat i wartości, używa losowej rewizji CAS (32 lowercase hex z OS RNG) oraz serializacji operacji IPC w jednym procesie aplikacji. Zapis tworzy trwały marker intent i prywatny plik next (0600), synchronizuje plik i katalog, atomowo zmienia nazwę, sprawdza odczyt zwrotny, dopiero potem usuwa marker i synchronizuje katalog. Pozostały marker/staging, korupcja, nieznana wersja lub niepewny zapis blokują odczyt/zapis zamiast odtwarzać deklaracje. Po przerwaniu przed utworzeniem intent stary rekord może pozostać poprawny; po trwałym zapisie i usunięciu intent restart może odczytać nowy rekord. Nie ma automatycznego nadpisania niepewnego stanu. Brak dostępu nie jest zgodą na wykonanie; nie zmieniono STOP/ACK, CredentialVault, dziennika zgody, lease ani flag. Brak współdzielenia sekretów.

## Bramka opt-in lokalnego monitoringu (#398)

Włączenie istniejącego kolektora przez IPC wymaga exact revision trwałych preferencji, local_monitoring=true i natywnego foreground. Brak rewizji, zły CAS lub niepewny magazyn nie zezwala na włączenie. Wyłączenie nie wymaga rewizji, sieci ani zgody Areny. Zapis nowej rewizji serializuje się z autoryzacją monitoringu i najpierw wyłącza próbkowanie, także przed potencjalną awarią zapisu. UI jawnie odróżnia niepotwierdzoną zmianę od potwierdzonego wyłączenia. Nie zmienia to autorytatywnych ścieżek STOP/ACK, zgody zdalnej ani bramek wykonawczych.

## Rewizja preferencji i bramka operacji (#295)

Typowany snapshot jest odczytywany z tego samego trwałego magazynu przy trzymanym istniejącym permit operacji. Zapis preferencji unieważnia generację autoryzacji przed trwałym zapisem; konkurencyjna lub niepewna zmiana powoduje odmowę kolejnej kontroli. Krótka kontrola używa try_lock, wymuszone granice również odczytują durable record. Nie przetrzymujemy mutexa preferencji przez sieć, transfer, engine lub await; decyzja jest linearyzowana przez ostatnią kontrolę rewizji. Zapis po autoryzacji rozpoczętej operacji nie jest automatycznym STOP; następna kontrola może odmówić, a operacja pozostaje pod dotychczasowym ownerem i join. W szczególności po wyścigu z publikacją nie potwierdzamy lokalnego sukcesu bez ponownej kontroli; nie usuwamy gotowego pliku ani hold na podstawie takiej odmowy. STOP/ACK nie bierze blokady preferencji. Lokalny wynik nie jest niezależnym dowodem cleanup ani zgodą koordynatora na release. Brak zasobu lub estymacji powoduje fail-closed, nie aktywację.

## Ograniczenia parsera GGUF (#295)

Analiza po pełnym istniejącym readback używa tego samego deskryptora i sprawdza jego metadane przed/po; zmiana podczas odczytu odmawia potwierdzenia przygotowania. To nie jest niezależny dowód cleanup ani dowód ważności cache przy późniejszym odczycie. Parser v3 ma limit odczytu metadanych 16 MiB, 8192 tensorów, 4096 kluczy, 1 mln elementów tablic łącznie, 1 MiB na pomijaną wartość tekstową i 256 B na klucz/nazwę tensora. Odrzuca duplikaty, nieobsługiwane typy i niejednoznaczne metadane, sprawdza długości, wyrównanie, iloczyny i sumy z checked arithmetic. Nie alokuje wg zadeklarowanego rozmiaru tensora. Nie ujawnia ścieżek, URL źródła, nazw tensorów lub treści tokenizera; wyłącznie związany z artefaktem lokalny wynik. Nie inicjuje silnika, nie poszerza uprawnień, nie zmienia STOP/ACK, lease, flags ani prawa do zwolnienia hold.

## Ograniczony walidator metadanych (#295, B3a)

Ścisły podzbiór korzysta z istniejącego strumieniowego parsera (16 MiB metadanych, 8192 tensorów, 4096 kluczy, 1M elementów tablic). Dodatkowe limity słownika są granicami obsługi; deduplikacja, walidacja UTF-8, kontrola długości i zgodności typów/ID, sprawdzane działania arytmetyczne i porównanie pełnej żądanej polityki źródłowej nie pozwalają na dodatnią autoryzację alokacji. Nie uruchamiamy llama.cpp, no_alloc, tokenizacji ani planera na modelu. Alokacje mapowania/repack, grafu, CPU workspace, metadanych, tokenizera, alokatora i wątków pozostają poza pełnym dowodem. Bez zmian STOP/ACK, zgody, cache, executora i flag.

## Granice planera GGML (#295, B3b)

Statyczne rozmiary metadanych są jedynym dopuszczonym zakresem. ggml_init i ggml_gallocr_reserve_n_size także przy no_alloc wykonują alokacje metadanych, a niektóre błędy prowadzą do GGML_ASSERT/abort. ggml_graph_plan zależy od wybranych dodatkowych typów buforów i operacji. Nadzorca isolatedProcess nie dowodzi limitu pamięci, czasu ani bezpiecznego planowania; jego istniejąca odpowiedzialność STOP/ACK pozostaje niezmieniona. Nie uruchamiamy modelu, grafu, backendu, no_alloc runtime ani planowania CPU. Bez udowodnionej pełnej izolacji i granic pozostawiamy unknown i odmowę wykonania. Nie interpretujemy wyniku syntetycznego adaptera jako dowodu pojemności realnego grafu, pamięci dodatkowej ani gotowości.

## Unieważnianie lokalnego dowodu cache (#295, C1)

Zanim istniejący ExclusiveUpdateGate zezwoli na przygotowanie/publikację, konserwację, retire/GC lub aktualizację, zerowany jest lokalny dowód i zwiększana generacja. Rust TransferGuard (w tym reconcile stale partial) i pomocniczy staging także mają zakres invalidation, a Kotlin QUIC pracuje w dotychczasowym wyłącznym oknie Rust. Zagnieżdżone zakresy nie mogą wystawić dowodu, dopóki transfer nie zakończy się i nie pozostanie jedno okno. Każda próba końcowej weryfikacji odgradza starszych kandydatów; kandydat jest związany z konkretnym oknem i generacją. Reader odmawia przy aktywnej mutacji, a po stat ponownie sprawdza generację i konkretny wpis. Przepełnienie generacji (limit bezpiecznych liczb JSON 2^53-1) i zatrucie mutexa trwale wyłączają dodatni dowód w procesie. Mutex przechowuje tylko krótkie przejścia stanu i nieblokującą kontrolę kolejki zdarzeń, bez hash/stat/network/await; nie jest używany przez STOP/ACK, drop ModelSession lub ścieżkę sterowania silnikiem.
Wewnętrzne porównanie deskryptora, katalogu i ścieżki obejmuje dev/inode, rozmiar, tryb, właściciela, liczbę linków oraz mtime/ctime (bez atime), zakazuje symlinków i wielokrotnych hardlinków. Niespójność, wymiana pliku/katalogu, zmiana metadanych, brak pliku lub niepewny zegar unieważnia dowód. Samo porównanie metadanych nie wykrywa niektórych natychmiastowych zapisów tej samej długości (potwierdzona regresja C1). Przed SHA uruchamiamy pojedynczy nieblokujący inotify FD, dwa watches IN_ONESHOT na prywatny katalog i rzeczywisty inode przez /proc/self/fd. Każde zdarzenie, utrata watch, przepełnienie kolejki lub wynik read inny niż EAGAIN odmawia dowodu; brak wsparcia/odmowa uprawnień również oznacza unknown. Odczyt sprawdza zdarzenia przed i po stat pod krótką blokadą; nigdy nie odtwarza watch ani nie konsumuje zdarzeń z zachowaniem dowodu. Jednorazowe watches ograniczają liczbę zdarzeń nawet gdy wpis nie jest odczytywany; bez nowego wątku, okresowego kolektora, trwałego magazynu. Linux/Android only, libc już przypięta w lockfile (0.2.191). To obserwacja app-private w punkcie czasu, nie ochrona przed złośliwym procesem tego samego UID (np. zmianą przez mmap poza semantyką inotify) ani dowód niezmienności po odczycie. Nie pozwala usuwać plików, zwalniać rezerwacji lub pomijać reautoryzacji; brak zaufanego dowodu oznacza pełny koszt pobrania w przyszłym #400.

## Sprawdzenie rewizji bez ingerencji w STOP (#295, C2)

Próba przygotowania pod istniejącym lokalnym permit zwiększa atomowy epoch rejestru diagnostycznego przed pobraniem rezerwacji. Nieudana, rzeczywiście anulowana lub niezakończona próba nie publikuje dodatniego dowodu; stary epoch nie może przywrócić checked_revision. Samo porzucenie oczekującej future nie oznacza STOP zadania blokującego: zachowuje ono istniejące permit i może zakończyć rzeczywistą operację zgodnie z jej dotychczasową reautoryzacją. Rejestr używa try_lock, a stan wyczerpanego licznika nie publikuje nowych dowodów. Odczyt porównuje epoch po odczycie historii oraz sprawdza try_lock Store i jego generację. Nie utrzymuje blokad przez transport, hash, STOP/ACK, join ani wykonanie. Stan Store przy równoległym lub niepewnym zapisie odmawia powiązania checked z desired. Pole applied_revision jest zawsze null; brak dodatniego konstruktora, bez nowej bramki wykonawczej. Bez zmian STOP/ACK, hold/lease, cache C1, flag i autoryzacji runtime. Niedostępna diagnostyka nie uprawnia do obejścia istniejącej odmowy.

## Fail-closed prezentacja lokalnych dowodów (#295, C3)

Native używa jednego odczytu istniejącego readera cache z jego watch/generacją/stat i zegarem monotonicznym. Ponowne sprawdzenie oryginalnego czasu przed dołączeniem odrzuca dowód przeterminowany w trakcie budowania migawki. UI sprawdza schemat i scope, czas obserwacji, oryginalną granicę 15 s, dokładne formaty identyfikatorów i arytmetykę limitów dysku/energii; nie akceptuje dodatniego applied_revision w aktualnym kontrakcie. Renderowanie używa wyłącznie textContent, bez HTML z dowodu. Niewiarygodny lub niedostępny dowód daje brak potwierdzenia (nie dowód braku pliku). Czas ważności jest górną granicą, nie gwarancją integralności po odczycie. Brak ingerencji w STOP/ACK, reautoryzację, wykonanie, cache mutation lub pomiary.

## Kwalifikacja treningu LoRA (#450)

Mock nie wydaje rzeczywistych zezwoleń. Oba limity ZeroGPU, zakres konta i koszt 0 USD podlegają zasadzie fail-closed. Brak lub stary dowód, nieznany backend, brak limitu per-call albo overquota oznaczają HOLD. STOP jest niezależny od preflight; ACK nie stanowi dowodu zwolnienia zasobów. Symulowana tożsamość obiektu nie jest mechanizmem autoryzacji produkcyjnej. #451 musi dostarczyć trwałe, niezależnie uwierzytelnione dowody i fencing.
