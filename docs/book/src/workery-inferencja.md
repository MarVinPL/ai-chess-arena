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

Natywny executor w istniejącym ownerze, ładowanie modelu i ręczny benchmark korzystają ze wspólnej bramki preferencji; przed inicjalizacją llama.cpp i generacją sprawdzają tę samą rewizję, istniejące uprawnienia oraz zasoby. Bez wiarygodnej estymacji dodatkowego szczytu pamięci zwracają odmowę przed load, bez sztucznych kosztów, bez pobierania lub benchmarku dla uzyskania estymacji. Zachowano legalne UCI, konfigurację mostu, join, cleanup, STOP/ACK, istniejący lease i brak aktywacji dispatchu/benchmarku/nadzorcy. Odrębny etap dostarczy estymator i applied evidence.
