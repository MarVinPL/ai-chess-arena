# STOP, checkpoint i recovery

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Wstrzymanie wykonania

WorkerUpdatePause.request trwale zapisuje żądanie pauzy, nie zmienia zadania na zatrzymane i nie fabrykuje ACK. Odczyt instrukcji jest tylko do odczytu; może wielokrotnie zwracać ten sam identyfikator żądania. Dla v4 koordynator musi dopasować dzierżawę wykonania. ACK jest dowodem rozliczanym przez zaufany kod, nie automatycznym przejściem do idle.

## Checkpoint i wznowienie

choose_interrupted_game_checkpoint wybiera ostatni zweryfikowany snapshot ukończonego ruchu lub restart; wymaga wcześniej odgrodzonej/odwołanej starej dzierżawy i wykluczenia równoległego wykonania. Funkcja wybiera dane, nie wydaje polecenia STOP ani zgody instalacji. finalize_verified_pause łączy zapis stanu z blokadą przydziału; sam hash checkpointu nie potwierdza legalności ruchów. resume_status jest odczytem statusu, a reconcile_resume wymaga zaufanego dowodu przyjęcia dokładnego checkpointu. Mechanizm CAS ma zapobiegać podwójnemu przydzieleniu.

## Granice gwarancji

finalize_arena_result zapisuje autorytatywny checkpoint i zwalnia dzierżawę w jednej transakcji; awaria przed commit pozostawia poprzedni stan. recover_after_restart unieważnia utrwalone deklaracje idle/running do czasu jawnej rekonsyliacji. Wygaśnięcie blokady aktualizacji nie zwalnia jej automatycznie. Testy obejmują restart, nieaktualny checkpoint, odrzucenie fałszywego ACK, rollback i wyścig przydziału. Obecność kontraktów i testów nie oznacza, że STOP, join i wznowienie działają na każdym fizycznym urządzeniu; finalna regresja pozostaje w [#473](https://github.com/MarVinPL/ai-chess-arena/issues/473) i odpowiednich odbiorach platform.

Źródła kodu i testów (main): [remote_worker_update_pause.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_update_pause.py), [remote_worker_checkpoint_verifier.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_checkpoint_verifier.py), [remote_worker_inference_delivery.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_inference_delivery.py), [remote_worker_jobs.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_jobs.py), [tournament_checkpoint.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tournament_checkpoint.py), [remote_worker_gui/src-tauri/src/android_native_stop_outbox.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/android_native_stop_outbox.rs), [tests/test_remote_worker_update_pause.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_update_pause.py), [tests/test_remote_worker_phone_atomic_checkpoint_http.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_phone_atomic_checkpoint_http.py), [tests/test_remote_worker_recovery_checkpoint_conflict.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_recovery_checkpoint_conflict.py), [tests/test_tournament_checkpoint.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_tournament_checkpoint.py).

## Nadzorowany STOP i recovery (#291)

Trwała oferta przypina dokładny przydział i dzierżawę, a niezależny obserwator podpisuje rejestrację, ukończenie albo zakończenie izolowanego executora. Dla przydziału powiązanego ze stanem Areny ACK wymaga zaufanego dowodu i zgodności kanonicznego checkpointu; sam STOP2 receipt nie jest ACK. Podpisane ukończenie dostarczone po STOP może zostać zapisane jako dowód wyłącznie dla STOP, bez zapisu wyniku inferencji; ponowienia po restarcie i utracie odpowiedzi są idempotentne. Brak dowodu lub niezgodność dzierżawy, podpisu albo checkpointu pozostawia blokadę. Fizyczny odbiór i aktywacja pozostają odrębnymi etapami.

## Obserwacja lokalnego join (#394)

Rejestr diagnostyczny wiąże pomiary z właścicielem sesji i zachowuje ostatni wynik po join. Wynik błędu/anulowania nie zawiera wymyślonych pomiarów. To nie jest nowy dowód STOP, quiescence ani potwierdzenie zastosowania ruchu: dotychczasowe bramki i trwały outbox STOP są niezależne i niezmienione.

Wynik lokalny odróżnia sukces pomiaru, znaną odmowę, znane anulowanie/przekroczenie czasu i błąd; dla wymuszonego join bez rozpoznanej przyczyny pozostaje interrupted_cause_unknown. Nie klasyfikuje przyczyny przez analizę tekstu błędu ani nie opisuje potwierdzenia ruchu/STOP przez serwer.

## Zmiana preferencji a odzyskiwanie (#295)

Odmowa bramki zasobów lub zmiana rewizji preferencji nie oznacza potwierdzenia STOP, idle, ACK checkpointu ani zwolnienia hold. Zachowano dotychczasowe ścieżki join, cleanup, fencing i recovery, w tym odrębne odzyskiwanie istniejącego nadzorcy. Nowa transmisja modelu do nadzorcy nie omija bramki.

## Analiza GGUF podczas końcowego readback (#295)

Częściowy wynik pamięci nie zmienia istniejącej tożsamości local cleanup evidence. Gdy deskryptor zmieni się podczas odczytu, przygotowanie nie jest potwierdzane. Nie zwalniamy hold ani lease, nie odtwarzamy zadań na podstawie estymacji.

## CacheObservation po restarcie i cleanup (#295, C1)

Stan dowodu nie jest zapisywany na dysku. Restart oznacza pusty wpis i nowy losowy identyfikator sesji przy następnej weryfikacji; odzyskana ścieżka, inventory, zapisany partial ani stary cleanup receipt nie przywracają dowodu. Reconcile i konserwacja unieważniają stan przed mutacją. Częściowy dowód nie potwierdza STOP, ACK, idle, gotowości nadzorcy ani niezależnego zakończenia operacji. Bez zmian mechanizmu hold/recovery i właściciela sesji.

## Diagnostyka po invalidation (#295, C3)

Po restarcie, mutacji lub braku zaufanego dowodu cache_observation jest null; kolejne ręczne odczytanie usuwa poprzedni widok. Poprawne historyczne sprawdzenie przygotowania może pozostać odrębnym dowodem z oryginalnym czasem, lecz nie odtwarza cache, applied revision, readiness, lease ani uprawnień do cleanup. Fizyczna obsługa watch Android nadal wymaga testów końcowych.
