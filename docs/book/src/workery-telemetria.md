# Telemetria i zasoby

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Raport i magazyn

TelemetryReport.canonical sprawdza wersję schematu, identyfikatory, numer sekwencyjny, czas próbki oraz rodzaj strumienia. Profil i dane zasobów są walidowane odrębnie, po czym powstaje kanoniczna reprezentacja i digest. WorkerTelemetryStore rozdziela zgodę, rejestrowanie, retencję, agregację oraz snapshot. Snapshot do panelu jest przeznaczony dla zaufanego wywołującego po autoryzacji, bez materiału poświadczeń. Testy magazynu obejmują izolację Workerów, zgodę, idempotencję, retencję i wycofanie zmian przy błędzie.

## Ocena dopasowania modelu

assess_android_model ocenia dodatkowy koszt pamięci względem aktualnej próbki koordynatora oraz rezerw. Szacunek nie jest pomiarem rzeczywistego zużycia po załadowaniu. Digest cache musi pochodzić z weryfikacji dokładnego pliku. Nie podajemy stałych limitów jako aktualnie aktywnej konfiguracji urządzenia.

## Rezerwacje i ograniczenia

WorkerResourceReservations.validate wymaga ponownej autoryzacji przed transferem, publikacją lub startem; odmowa nie zwalnia rezerwacji. Rekonsyliacja jest zastrzeżona dla zaufanego koordynatora z niezależnym dowodem terminalnego cleanup. Raport Workera, samo wygaśnięcie lub zgodność tożsamości nie wystarczają. Testy obejmują wyścigi, restart, odmowę ponownej autoryzacji, brak resolvera i niezależną obserwację cleanup. Nie utożsamiamy telemetrii z dostępnością, idle ani fizycznym PASS.

Źródła kodu i testów (main): [worker_telemetry.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/worker_telemetry.py), [android_model_resource_policy.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/android_model_resource_policy.py), [remote_worker_resource_reservations.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_resource_reservations.py), [remote_worker_gui/src-tauri/src/android_resource_snapshot.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_resource_snapshot.rs), [tests/test_worker_telemetry.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_worker_telemetry.py), [tests/test_android_model_resource_policy.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_android_model_resource_policy.py), [tests/test_remote_worker_resource_reservations.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_resource_reservations.py).

## Blokada zasobów przy przekazaniu (#291)

Trwały dziennik przekazania do nadzorcy stanowi dodatkową bramkę otwarcia sesji GGUF i wyłącznej konserwacji. Ponowne otwarcie w recovery wymaga zgodności dokładnego dziennika i zachowania lokalnego permitu. Sam snapshot zasobów, zakończenie lokalnej sesji albo restart Workera nie potwierdza zakończenia pracy izolowanego executora i nie upoważnia do GC modelu. Nie zmieniono schematu raportów telemetrii.

## Transport i zgoda (#396)

Wersjonowany kontrakt HTTP v1 ma dwie [operacje maszynowe](api.md#transport-telemetrii-v1-396), niezależne od flag inferencji. Domyślnie OFF; włączenie/wyłączenie wymaga CAS epoki. Przy odwołaniu bez purge historia pozostaje, rotacja tokenu unieważnia aktywną epokę w transakcji. Raport wymaga bieżącej zgody; identyczny replay zwraca pierwotne potwierdzenie bez ponownej agregacji. Retencja potwierdzeń jest ograniczona do 128 na strumień i 24 h; brak potwierdzenia po retencji nie jest dowodem zapisu.

Natywny Android utrwala intencję włączenia, marker sesji oraz co najwyżej jeden oczekujący raport w prywatnym katalogu no-backup, bez tokenu. Zapis atomowy obejmuje fsync pliku, katalogu i kontrolę odczytu. Niepewny restart blokuje wznowienie; jawne uzgodnienie pozostawia stan OFF, a nowe włączenie wymaga zgody. Poprzednie nierozliczone powiązanie jest sygnalizowane bez przenoszenia sekretu. Klient ogranicza próby do trzech na cykl, zachowuje tożsamość raportu i zmienia nonce; po 24 h porzuca oczekujący raport bez ponownego użycia sekwencji. Konflikt, niezgodne ACK lub cofnięcie zegara blokują raportowanie. Nie ma usługi tła; istniejący kolektor zachowuje interwał 15 s aktywnie i 60 s bezczynnie. Nieznana aktywność jest null, a nie deklaracją idle. Zatrzymanie lokalne nie cofa żądania już odebranego przez serwer.

Źródła zweryfikowanej rekonstrukcji (nie dowód wdrożenia): [adapter HTTP](https://github.com/MarVinPL/ai-chess-arena/blob/a0b4539fc81f18298fdc734cf1358acdb7242f81/worker_telemetry_http.py), [magazyn](https://github.com/MarVinPL/ai-chess-arena/blob/a0b4539fc81f18298fdc734cf1358acdb7242f81/worker_telemetry.py), [rdzeń klienta](https://github.com/MarVinPL/ai-chess-arena/blob/a0b4539fc81f18298fdc734cf1358acdb7242f81/remote_worker_gui/src-tauri/src/android_telemetry.rs), [transport Androida](https://github.com/MarVinPL/ai-chess-arena/blob/a0b4539fc81f18298fdc734cf1358acdb7242f81/remote_worker_gui/src-tauri/src/android_telemetry/platform.rs), [regresje HTTP](https://github.com/MarVinPL/ai-chess-arena/blob/a0b4539fc81f18298fdc734cf1358acdb7242f81/tests/test_worker_telemetry_http.py). Odbiór rzeczywistego JNI/HTTPS, restartu Androida i pomiarów sprzętowych pozostaje w testach fizycznych #473. Zgoda w tle i pełne metryki natywnego runtime pozostają poza zakresem #396.

## Świeżość na potrzeby rekomendacji (#400, polityka v2)

Monitoring zachowuje dotychczasowe progi 15 s przy aktywności true oraz 60 s w pozostałych przypadkach. Rekomendacja stosuje 60 s wyłącznie dla jawnego false i 15 s dla true oraz nieznanego null/brak pola. Granica jest włącznie, liczona od wcześniejszego z observed_at_ms i received_at_ms; retry nie odświeża czasu przyjęcia. Nieznana aktywność nie jest dowodem idle. Dane odrzucone przez ostrzejszy próg nie są przekazywane jako bieżące do #399. Wymagany jest odczyt aktualnej epoki z bieżącym poświadczeniem, bez korzystania z historycznych pomiarów po re-enable. Ważność pozytywnej rekomendacji kończy najwcześniejsza granica kolejki, admission, gotowości, próbki (koniec włącznie + 1 ms) i poświadczenia. Wynik może utracić aktualność przed terminem wskutek zmiany stanu. Niezależnie od czasu każde nowe wyliczenie wymaga świeżej transakcji.

## Telemetria w migawce koordynatora (#400)

Epoka i próbka są odczytywane od nowa razem z kolejką, admission i bramką gotowości. Dodatkowe dowody kosztu pamięci, limitów i cache muszą należeć do dokładnego selektora wykonania, Worker ID, bieżącej epoki i próbki oraz mieścić się w swoim oknie ważności. Rekomendacja nie uznaje powtórnego odczytu tego samego zegara za dowód aktualności. Termin kończy się najwcześniej po 5 s albo przy wygaśnięciu któregokolwiek dowodu. Testowe wartości pełnej konfiguracji służą wyłącznie regresji adaptera; rzeczywiste źródło i pomiary pozostają do rozliczenia.
