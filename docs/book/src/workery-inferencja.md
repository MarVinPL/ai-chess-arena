# Backend inferencji i modele

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Model i dopuszczenie

Koordynator rozróżnia model od wersji i dokładnego artefaktu. Resolver resolve_approved_worker_gguf jest przeznaczony dla zaufanego wywołującego z autoryzowanym selektorem. Testy rejestru obejmują odrzucanie niezatwierdzonych, niejednoznacznych i zmienionych metadanych, kontrolę rewizji admission oraz niezależność metadanych przesyłanych do Workera od lokalnej nazwy pliku. Zobacz [Modele i turnieje](modele-turnieje.md).

## Gotowość i wynik

register_local_ready wymaga uwierzytelnionego, bezczynnego klienta bez aktywnych blokad. Alias modelu to wskazówka routingu, a nie kryptograficzny dowód zawartości GGUF. find_ready_worker zwraca wskazówkę; assign_from_arena ponownie sprawdza dowody przy zapisie dzierżawy i zadania w jednej transakcji. Polling przydziału jest tylko do odczytu. Zgłoszenie wyniku zapisuje propozycję UCI, a koordynator zatwierdza ruch i checkpoint w osobnym zaufanym kroku.

## Runtime, cache i zasoby

Fabryka runtime Areny wybiera llamafile domyślnie, a jawnie wybrany upstream llama-server wymaga dodatkowego opt-in — to mechanizm serwera, nie deklaracja backendu desktopowego. Android ma kod lokalnej inferencji, cyklu życia, preflight, pobierania i cache, ze źródłową bramką opisaną w [generowanej macierzy](workery-platformy.md#bramki-z-kodu). Stan platform opisano osobno. Trwała blokada maintenance nie dowodzi zamknięcia deskryptorów GGUF ani nie daje automatycznej zgody na usunięcie modelu. Zwolnienie wymaga zaufanej rekonsyliacji. Worker-only i bezpośrednia dystrybucja artefaktów do aktywnych Workerów pozostają docelową architekturą [#500](https://github.com/MarVinPL/ai-chess-arena/issues/500), nie stanem produkcji.

Źródła kodu i testów (main): [remote_worker_model_registry.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_model_registry.py), [remote_worker_inference_delivery.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_inference_delivery.py), [remote_worker_jobs.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_jobs.py), [runtime_factory.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/runtime_factory.py), [remote_worker_gui/src-tauri/src/android_model_lifecycle.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_model_lifecycle.rs), [remote_worker_gui/src-tauri/src/android_model_cache.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_model_cache.rs), [tests/test_remote_worker_model_registry.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_model_registry.py), [tests/test_remote_worker_phone_atomic_checkpoint_http.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_phone_atomic_checkpoint_http.py), [tests/test_remote_worker_jobs.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_jobs.py).

## Przekazanie zweryfikowanego modelu (#291)

Most C++ współdzieli cykl życia modelu i pętlę generowania dla otwarcia ścieżki oraz odczytowego deskryptora GGUF. Ścieżka nadzorowana ponownie waliduje admission i dokładną tożsamość modelu przed ofertą; izolowany executor otrzymuje deskryptor zamiast ścieżki do prywatnego cache. Zwalnianie lokalnej sesji po przekazaniu nie usuwa trwałej blokady generacji. Podpisany wynik obserwatora nie zastępuje walidacji ruchu ani atomowego zatwierdzenia stanu przez Arenę. Nadzorowany kontrakt v4 dotyczy standardowych szachów i pozostaje wyłączony.

## Obserwacja istniejącej sesji llama.cpp (#394)

Most zachowuje ABI dziewięciu liczników i czasów nanosekundowych. Dodatkowy odczyt v1 (9 u64, odrębny od ABI pomiarowego) zawiera fazę, flagę obserwacji kontekstu, rzeczywiste wartości n_ctx, n_batch, n_ubatch, n_threads, n_threads_batch, pierwotny czas getterów i atomową rewizję. Atomowa rewizja daje spójny odczyt lub unknown przy wyścigu, bez oczekiwania na engine_mutex. Właściciel odczytuje gettery po utworzeniu kontekstu; ostatnie wartości tego kontekstu pozostają obserwacją, nie żywym deskryptorem, i są czyszczone przy kolejnej generacji, ładowaniu i zamknięciu. Build identity łączy dokładną rewizję upstream i SHA-256 wejść kompilacji mostu (źródła, skrypt i cztery biblioteki); prototyp bez metadanych zwraca null. Nie jest to niezależna weryfikacja zdalnych bajtów. W kopercie pomiarowej dotychczasowe stałe runtime oznaczono jako configured_defaults, a rzeczywisty odczyt zapisano osobno. Wynik lokalny publikowany dopiero po zaobserwowanym join nie oznacza zatwierdzonego ruchu.

Czas ostatnich getterów nie jest odświeżany przez kolejne odczyty. Snapshot ma własny identyfikator obserwacji, identyfikator procesu i źródła configured CPU/effective context/local verified owner; nie jest dowodem aktywnego backendu innego procesu.

## Lokalna prezentacja runtime (#398)

Istniejąca ręczna diagnostyka wyświetla snapshot #394: fazę w chwili odczytu, identyfikator obserwacji, generację konfiguracji, rewizję mostu, politykę builda, czas rzeczywistych getterów, kontekst/batch/wątki i lokalnie zweryfikowane powiązanie modelu. Ostatni wynik i kompletny pomiar historyczny pozostają osobne (tożsamość sesji, liczniki, czasy faz). Nie ma nowego cyklu próbkowania runtime, pobrania modelu, inferencji, benchmarku ani autoryzacji przydziału. Snapshot procesu aplikacji nie dowodzi zastosowania preferencji operatora lub gotowości Areny.

## Admission zasobów przed natywnym wykonaniem (#295, etap A)

Natywny executor w istniejącym ownerze, ładowanie modelu i ręczny benchmark korzystają ze wspólnej bramki preferencji; przed inicjalizacją llama.cpp i generacją sprawdzają tę samą rewizję, istniejące uprawnienia oraz zasoby. Od 21.12.2026 zamiast pełnej estymacji szczytu pamięci stosują praktyczne sprawdzenie wolnej RAM przed startem (sekcja niżej); bez pobierania lub benchmarku dla uzyskania estymacji. Zachowano legalne UCI, konfigurację mostu, join, cleanup, STOP/ACK, istniejący lease i brak aktywacji dispatchu/benchmarku/nadzorcy. Odrębny etap dostarczy estymator i applied evidence.

## Praktyczne sprawdzenie RAM przed startem (#295, 21.12.2026)

Decyzja właściciela z 21.12.2026: zamiast pełnego dowodu granicy pamięci (F3B NO-GO) Worker Android uruchamia tylko małe modele i sprawdza wolną RAM tuż przed załadowaniem. `android_resource_gate::check_memory` dopuszcza Load/Inference/Benchmark, gdy:

- plik GGUF ma najwyżej 16 GiB (`MAX_SMALL_MODEL_BYTES` = limit pamięci modeli telefonu, #905; wcześniej 3 GiB), inaczej błąd `model_too_large`; o tym, czy model się zmieści, decyduje wolna RAM poniżej;
- szacunek = rozmiar pliku + 512 MiB + 1/8 rozmiaru (kontekst 2048, KV, bufory) mieści się w `max_execution_ram_bytes`, jeśli operator go ustawił;
- `ActivityManager.MemoryInfo` podaje `availMem` co najmniej szacunek + rezerwa RAM operatora (minimum 512 MiB) i `lowMemory=false`; za mało RAM daje `insufficient_memory`, brak odczytu `memory_unknown`.

Błąd kończy zadanie przed otwarciem modelu. Po udanym `arena_llama_model_open` ta sama sesja nie liczy modelu ponownie (mmap). To sprawdzenie przed startem, nie twardy limit pamięci ani MemoryEstimate. Od decyzji z 21.12.2026 `NATIVE_DISPATCH_ENABLED` jest włączone (wykonanie w procesie aplikacji); `SUPERVISOR_HANDOFF_ENABLED` i ręczny benchmark pozostają wyłączone.

### Warianty CPU llama.cpp na Androidzie

APK zawiera cztery biblioteki CPU zbudowane z tego samego przypiętego commitu llama.cpp: `android_armv8.0_1` (bazowa), `android_armv8.2_1` (dotprod), `android_armv8.2_2` (dotprod i fp16) oraz `android_armv8.6_1` (dodatkowo i8mm). Przed pierwszym otwarciem modelu most wybiera najlepszą, którą obsługuje procesor telefonu. Szuka ich wyłącznie w prywatnym katalogu bibliotek aplikacji, w którym leży sam most. Gdy żadna się nie załaduje, `arena_llama_model_open` zwraca `-5` i zadanie kończy się błędem, bez próby liczenia.

Warianty SVE i SME nie są budowane. Na procesorach z dotprod llama.cpp przepakowuje część wag do zwykłej pamięci RAM zamiast czytać je z pliku przez mmap. Powyższy szacunek przed startem i tak zakłada cały rozmiar pliku z zapasem, więc jego progi się nie zmieniają. Przyspieszenie zależy od modelu i telefonu; nie jest tu deklarowane bez pomiaru.

## Źródła i ograniczenia estymatora pamięci (#295, etap B)

Przypięte llama.cpp 055a5ff6dc75d2d1bd8b98ea808ee3dac367a904: ggml.c oraz ggml-common.h określają rozmiar bloków typów, gguf.cpp wymaga kolejnych wyrównanych offsetów i sprawdza długość danych. llama-model-loader.cpp i llama-model.cpp pokazują zależne od backendu ścieżki mapowania, buforów i kopii. llama-context.cpp ustawia F16 K/V, jedną sekwencję i wyrównuje kontekst do 256; llama-hparams.cpp i llama-kv-cache.cpp wyznaczają szerokość GQA oraz osobne tensory K i V. Przy stałej polityce mostu CPU, n_ctx=2048, n_batch/n_ubatch=1024, n_threads/n_threads_batch=4 (2 przy niższym limicie wątków) nominalny payload KV dla obsługiwanego gęstego Llama = warstwy * 2048 * głowy KV * (wymiar K + wymiar V) * 2 bajty. Tensor payload jest sumą rzeczywistych rozmiarów bloków tensorów opisanych w zweryfikowanym pliku, bez paddingu. Obie liczby są rozłączne, ale nie są upper bound RAM. Nie twierdzimy, że wszystkie zapisane tensory będą użyte lub że rzeczywista konfiguracja została już zastosowana.

Wynik wersjonowany zawiera przypięty commit i dokładne SHA-256 zreviewowanego źródła mostu i przepisu builda. Zmiana któregokolwiek wejścia -> unknown, bez payloadów. To identyfikacja polityki źródłowej (m.in. load/lazy/flash auto), nie rzeczywista tożsamość zbudowanej biblioteki ani getterów runtime. Loader może mapować plik lub tworzyć realne bufory i kopie; kontekst rezerwuje grafy przez ggml_backend_sched_reserve(_size), wraz z zależnymi od grafu scratch, strukturami i tokenizerem. Nie ma zweryfikowanej górnej granicy całego dodatkowego szczytu RAM nad konkretną próbką. Dlatego `weights_bytes`, `kv_cache_bytes`, `runtime_overhead_bytes`, `additional_peak_bytes`, build_identity i resource_sample_id pozostają null. Nigdy nie podstawiamy rozmiaru GGUF, arbitralnego mnożnika, SWAP ani zera za nieznany koszt. Load/inference/benchmark nadal fail-closed na bramce A; #400 nie otrzymuje pozytywnego dopasowania. Brak fizycznych pomiarów.

## Rozliczenie nominalnych alokacji Llama (#295, B3a)

Przypięty upstream src/models/llama.cpp i create_tensor_qkv określają kształty macierzy. Dla E=embedding, H=heads, G=KV heads, D=E/H i F=FFN wymagamy jawnych embedding/output [E,V], norm [E], na warstwę Q/O [E,E], K/V [E,G*D], gate/up [E,F], down [F,E] i dwie normy. Surowe bajty F32/F16 = iloczyn wymiarów razy 4/2; GGUF padding do 32 B jest osobnym rozmiarem pliku, nie alokacją backendu. Dla pojedynczego strumienia, F16 K/V i 2048 komórek nominalne KV = 2*L*2048*G*(D+D); llama-kv-cache.cpp rezerwuje 2*(1+n_stream)*L slotów ggml_tensor_overhead na kontekst danego typu bufora (4L dla jednego strumienia). To liczba slotów, nie rozmiar hostowej struktury ani całego KV. output_reserve w llama-context.cpp: logiczna zawartość logits F32 dla maksymalnie 1024 wyjść to 4*V*1024; nie obejmuje innych wyjść, buforów samplera, grafu, CPU workspace, wyrównania, przealokowań ani narzutów. Wszystkie obliczenia są sprawdzane na przepełnienie. Dowód dotyczy żądanej polityki źródłowej, nie obserwowanego builda. Pełny dodatkowy szczyt RAM pozostaje unknown, bramka wykonania nadal odmawia.

## Statyczny adapter rozmiarów metadanych GGML (#295, B3b)

Most C++ udostępnia arena_llama_planner_metadata_v1 wyłącznie jako ograniczony sizing syntetyczny: dwa dodatnie liczniki 1..8192, cztery u64 wyniku, 1 oznacza częściowy wynik (nie zgodę na wykonanie), -1 odmowę. Dla poprawnego bufora błędne dane zerują cztery pola; niepoprawny wskaźnik null lub długość nie powoduje zapisu. Wywołujący odpowiada za ważny wyrównany bufor 32 B. Z przypiętego upstream odczytujemy ggml_tensor_overhead i ggml_graph_overhead_custom(capacity,false), bez tworzenia grafu lub kontekstu, oraz sprawdzamy mnożenie i dodawanie. Wynik to rozmiar pojedynczego slotu, żądana przestrzeń slotów, żądana przestrzeń obiektu grafu i suma. Nie jest to całkowity narzut metadanych, alokacja faktyczna ani górna granica modelu. Limit 8192 jest kwotą syntetycznego interfejsu, nie maksymalną liczbą węzłów rzeczywistej Llama. Weryfikacja ARM64 konkretnej zachowanej biblioteki i nowego mostu: 48 B ramki stosu adaptera, funkcje sizing bez alokacji, maksymalnie sześć iteracji wyszukiwania w 32-elementowej tabeli. Wynik 32 B należy do wywołującego. Nie dowodzi to budżetu całego procesu ani twardego czasu ściennego Android. Nie ma wywołania adaptera w executorze, Rust IPC lub UI.

## Powiązanie dowodu cache z rzeczywistą weryfikacją (#295, C1)

CacheObservation dotyczy dokładnego ApprovedGguf po readbacku z istniejącej ścieżki przygotowania. Dopasowanie wymaga model/version/decision/digest/size, nie tylko nazwy modelu lub digestu. Odmowa lub anulowanie końcowej autoryzacji nie publikuje kandydata. Nie zmieniono istniejącego ponownego pełnego SHA przed otwarciem modelu. Nie dowodzi to załadowania modelu, rezydencji wag, applied revision ani pamięci RAM; MemoryEstimate nadal unknown, wszystkie pełne składniki null; Load/Inference/Benchmark przechodzą wyłącznie przez praktyczne sprawdzenie wolnej RAM przed startem (sekcja niżej). Nie zmieniono statycznego planera B.

## Zakres sprawdzonych limitów (#295, C2)

last_preparation_check zachowuje rewizję sprawdzoną przez Gate, policy_version=1, rodzaj sprawdzanej operacji prepare/reuse, owner_kind=preparation_operation i znaczniki czasu końcowego sprawdzenia, dysku i energii. Dla aktywnych limitów baterii/termiki/ładowania zapisuje rzeczywiście odczytane wartości; not_configured lub not_required bez wartości observed. RAM reserve, max execution RAM, max context i threads oznaczają not_applicable w prepare/reuse, nawet gdy zapisano preferencje. Prepare/reuse nie mierzy RAM i nie stosuje limitu; Load/Inference/Benchmark wymagają praktycznego sprawdzenia wolnej RAM przed startem (sekcja niżej), nie kompletnego MemoryEstimate. Historyczny dowód przygotowania nie przypisuje się do current_session, verified_digest, efektywnych getterów lub last_complete_measurement silnika. applied_revision pozostaje null nawet gdy istnieją historyczne pomiary runtime, ponieważ nie ma dowodu wykonania z zatwierdzonymi limitami i pełną autoryzacją pamięci.

## Odrębne obserwacje przygotowania i silnika (#295, C3)

Zakończony prepare/reuse może pozostawić historyczny dowód dysku i energii oraz zweryfikowany plik cache. UI nie wiąże tych danych z current_session ani verified_digest silnika; nie wnioskuje o rezydencji modelu, ready, wykonaniu lub kompletnym RAM. Oryginalne znaczniki czasu, rewizja, identyfikator przygotowania i weryfikacji pozostają odrębne. Pole applied_revision nadal null; RAM, kontekst i wątki z prepare/reuse to not_applicable. Brak dowodu nie zastępuje niezależnego cleanup observera ani nie zezwala na zwolnienie hold.

## Kontrakt błędów transportu UNIX (#537)

`unix_request` opakowuje `OSError` z `connect`, `sendall`, `makefile` i
`readline` w `BridgeError`, zachowując pierwotny wyjątek jako przyczynę.
Strumień odpowiedzi jest zamykany również przy błędzie. Błędy programistyczne
(np. `TypeError`) nie są maskowane. Nie oznacza to automatycznego ponawiania
żądania ani dopuszczenia odrzuconego UID do backendu.

Regresje w `tests/test_runtime_unix_bridge.py` wymuszają EPIPE bez zależności
od kolejności wątków, sprawdzają propagację błędów programistycznych oraz brak
wywołania upstream dla niewłaściwego UID. Testy rzeczywistego gniazda wymagają
katalogu tymczasowego mieszczącego ścieżkę gniazda w limicie systemu AF_UNIX.

## Autoryzacja transakcyjna G3A (#467)

G3A (#467): powiązanie odczytu przydziału i dzierżawy oraz zapisu receipt z aktualną autoryzacją. Nie zmieniono stosowania checkpointów, przejść idle ani dispatchu. G3B/G3C/G4 nadal poza zakresem.

## Nadzorca systemd, cgroup teardown i bramka START (#584)

Zmiany w `runtime_supervisor*.py`, `runtime_systemd_backend.py`, `runtime_artifact_handoff.py` i `runtime_revocation_watchdog.py` wiążą jednostki runtime ze stanem nadzorcy, weryfikują dokładny teardown cgroup, raportują ograniczony postęp kopiowania artefaktów oraz wstrzymują `START` do potwierdzenia recovery i sprawdzenia oczekujących dzierżaw. Zakres źródłowy i testy lokalne; bez aktywacji ani wdrożenia na VPS.

## Aktualizacja receptury Android bez zmiany llama.cpp (#508)

Receptura build_embedded_llama.sh zachowuje upstream 055a5ff6dc75d2d1bd8b98ea808ee3dac367a904, ARM64, native API 31 i C++17. Wymaga NDK 30.0.16248370 oraz zweryfikowanych CMake 4.5.2 i Ninja 1.13.2; weryfikuje natywny toolchain i zgodność ścieżek NDK przed budowaniem. CMake dostaje jawnie wybrane Ninja, a most zachowuje statyczne powiązanie biblioteki standardowej C++ i dodaje wymaganie linkera max-page-size=16384. Zaktualizowany hash receptury jest składnikiem identyfikacji polityki i build ID, nie dowodem obserwowanego runtime. Pełne ELF/PT_LOAD, pakowanie APK, rzeczywiste 16 KB oraz JNI wymagają niezależnego odbioru. Nie zmieniono modelu kosztu GGUF ani nie uzyskano dowodu szczytu pamięci; #295 pozostaje HOLD.

## Wspólny loader mostu llama.cpp (#734, krok 3a #504)

Po audycie #503 (llama-cpp-2 NO-GO, własny most C ABI zostaje) jedyne miejsce ładowania bibliotek natywnych to `native_bridge_loader.rs`: deklaracje `dlopen`/`dlsym`/`dlclose`, flagi `RTLD_NOW | RTLD_LOCAL`, uchwyt zamykany w `Drop` i walidacja pakietowego pliku (plik regularny, nie symlink, co najmniej 64 bajty). `android_embedded_llama.rs` i `android_llama_runtime.rs` nie mają już własnych kopii. Każde wywołanie zachowuje dotychczasowe komunikaty błędów, kolejność sprawdzeń i liczbę wywołań `dlopen`; ABI mostu, lifecycle modelu, sticky STOP i quiescence są bez zmian. Loader nie wybiera biblioteki (tylko `nativeLibraryDir` Androida) i nie autoryzuje modelu ani inferencji. Dispatch, benchmark i handoff nadal OFF.

## Admission V3 przydziału oraz finalizacja J2 (#638)

W istniejącym `BEGIN IMMEDIATE` koordynator sprawdza bramki przydziału i dokładną decyzję `PURE_AI`, zapisując kanoniczny dowód wraz z zadaniem i lease. Poll i odczyt źródła modelu porównują dowód z autorytetem; legacy bez dowodu nie pozwala na ponowne wydanie zadania. `finalize_arena_result` ponownie waliduje przydział, wynik i checkpoint, zachowuje fencing v4, a następnie atomowo zapisuje checkpoint i historię J2 oraz rozlicza aktywny przydział i wynik. Powtórzenie nie odtwarza ruchu; konflikt istniejącego ID dziennika blokuje ponowne użycie. Nie jest to zgoda na rzeczywistą inferencję ani migrację.

## Powrót do gotowości po czystym restarcie koordynatora (#899)

W `WorkerInferenceDelivery.register_local_ready` dla wiersza `('unknown', NULL, NULL)` po sprawdzeniu biletu po aktualizacji (`worker_idle_update_recovery`) sprawdzany jest dodatkowo jednorazowy bilet czystego restartu (`consume_clean_restart_recovery`). Brak ważnego biletu lub dowolny konflikt nadal zwraca `blocked`.
