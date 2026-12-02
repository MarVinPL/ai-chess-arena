# API i protokoły

Status: dokumentacja robocza, zweryfikowana względem analizowanego kodu i testów; końcowy odbiór pozostaje w #498. Nie potwierdza wdrożenia ani fizycznego E2E.

Zakres: kontrakty, wersjonowanie, przydziały, checkpointy, obsługa błędów i odzyskiwanie.

## Parametr odczytywany z kodu

<!-- BEGIN generated: remote-worker-message-limit -->

Limit rozmiaru reprezentacji komunikatu w walidatorze protokołu: **16384 bajtów**.

<!-- END generated: remote-worker-message-limit -->

To parametr walidatora, a nie deklaracja limitu transportu HTTP ani potwierdzenie fizycznego odbioru.

## Kontrakt zadania i wyniku

Walidator `validate_job` akceptuje komunikat o dokładnym zestawie pól. Podstawowe dane to wersja, identyfikator zadania, FEN, SHA-256 modelu, budżet tokenów i timeout. Kolejne wersje rozszerzają kontrakt:

| Wersja zadania | Dodatkowe wymagania |
| --- | --- |
| 1 | Pola podstawowe |
| 2 | Kompletna, posortowana lista legalnych ruchów UCI |
| 3 | Jak v2 oraz wariant gry |
| 4 | Jak v3 oraz token dzierżawy (fencing) |

`validate_result` porównuje pozycję i wariant z przydziałem, identyfikator zadania i legalność UCI. Dla zadania v4 wymagany jest wynik v2 z pasującym fencing tokenem; dla wcześniejszych wersji wynik v1. Nieznane pola lub niepoprawne typy są odrzucane. To kontrakt walidatora, a nie deklaracja, które wersje są włączone w aktualnym wdrożeniu.

## Granica transportu i odzyskiwanie

`handle_phone_request` obsługuje rozpoznane trasy Workera po sprawdzeniu osobnej flagi przez wywołującego. Wymaga określonych pól i waliduje nonce; błędna struktura jest odrzucana. Walidator HTTP czyta jeden obiekt JSON UTF-8 i odrzuca niejednoznaczne ramowanie. Zadania STOP i recovery nie są równoznaczne z dowodem zakończenia fizycznego procesu; weryfikacja checkpointu i ścieżek odzyskiwania pozostaje częścią odbioru.

Nie publikujemy wartości tokenów, konfiguracji połączeń ani danych sesji.

Źródła i testy: [remote_worker_protocol.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_protocol.py), [remote_worker_phone_api.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_phone_api.py), [remote_worker_http_validation.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_http_validation.py), [tests/test_remote_worker_protocol.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_remote_worker_protocol.py), [tests/test_remote_worker_phone_atomic_checkpoint_http.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_remote_worker_phone_atomic_checkpoint_http.py).

## Nadzorowana inferencja Android v4

Kontrakt pozostaje wyłączony domyślnie. Worker oferuje dokładny przydział i dzierżawę przez `native-stop-handoff`; niezależny obserwator podpisuje rejestrację, wynik lub potwierdzenie śmierci izolowanego executora. `native-stop-handoff-status` zwraca uwierzytelniony, związany z nonce stan pending, registered lub terminated dla konkretnego job i skrótu dzierżawy. Sam status nie zatwierdza ruchu, nie zwalnia dzierżawy Areny i nie zezwala na instalację. STOP wymaga dowodu obserwatora, trwałego raportu Workera i transakcji checkpointu Areny. Osobny podpisany `stop_claim` obsługuje STOP po ofercie, ale przed rejestracją wykonawcy; nie zezwala na załadowanie modelu.

## Macierz routingu (#314)

Macierz audytowa obejmuje 79 pozycji WWW (43 GET i 36 POST), 24 maszynowe POST, jeden podpisany POST obserwatora STOP i jeden GET informacyjnego feedu wydań. Wzorce dynamiczne liczone są jednokrotnie. Dodatkowo cztery POST loopback i 16 pozycji izolowanego sandboxa (1 GET, 15 POST) dają 125 pozycji na trzech granicach nasłuchu; część tras sandboxa powtarza publiczne wzorce. Odrębne 56 zasobów statycznych jest podzbiorem reguły GET WWW. Dotychczasowe URI, metody, odpowiedzi, kolejność dopasowania, flagi i kontrakty danych zachowano. GET metrics, registry i versions wymagają sesji WWW mimo wspólnego prefiksu nazw. Nieznane POST nie wykonują operacji maszynowych; zachowana jest dotychczasowa ścieżka odrzucenia. Testy macierzy w `tests/test_issue_314_web_panel_backend.py`, `tests/test_issue_314_worker_backend.py` i `tests/test_issue_314_listener_matrix.py` kontrolują kompletność granic i odrzucenia; nie oznaczają sprawdzenia wszystkich możliwych poprawnych stanów biznesowych.
