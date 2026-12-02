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
