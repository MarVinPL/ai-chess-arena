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

## Ważność dowodów rekomendacji (#400)

Brak aktualnego poświadczenia, zgody lub pomiarów bieżącej epoki nie daje pozytywnej rekomendacji. Zakończenie ważności tokenu ogranicza również ważność rekomendacji. Migawki odczytane przed rotacją albo odwołaniem nie mogą być używane do następnej oceny, nawet gdy zegar zwraca tę samą milisekundę. Odczyt w trwającej transakcji może widzieć wcześniejszy spójny stan; termin ważności nie gwarantuje jego niezmienności. Każdy rzeczywisty przydział nadal wymaga dotychczasowej autorytatywnej walidacji w transakcji zapisu. Sekret i jego digest nie należą do kontraktu rekomendacji.

## Granice odczytowej rekomendacji (#400)

Adapter nie zastępuje transakcji zapisu przydziału. Bramka `check_assignment` pozostaje bez zmian: idle, aktualne poświadczenie i readiness, zgodność digestu/protokołu, blokady rezerwacji zasobów, maintenance, inicjalizacji dziennika, aktualizacji, pause/resume, nierozliczonego wykonania i wyniku. Niepełny schemat tych autorytetów nie daje pozytywnego wyniku. Odwołanie zgody lub rotacja są widoczne w następnej transakcji nawet przy identycznym czasie. Odczyt w WAL może legalnie zakończyć się na wcześniejszym spójnym stanie. Rekomendacje mają dodatkowy górny limit 5 s i krótsze terminy dowodów; nie są lease. Nie zmieniono STOP/ACK, fencing, checkpointów ani flag wykonawczych.
