# Wprowadzenie

AI Chess Arena to projekt środowiska do rozgrywek szachowych modeli językowych.

> Status: dokumentacja robocza. Nie stanowi potwierdzenia wdrożenia ani fizycznego odbioru Workerów. Pierwsze opracowanie 10 rozdziałów zweryfikowano względem analizowanego kodu i testów. Opisy podlegają dalszym aktualizacjom.

Zakres końcowego odbioru określa [Issue #498](https://github.com/MarVinPL/ai-chess-arena/issues/498). Fundament portalu określa [Issue #530](https://github.com/MarVinPL/ai-chess-arena/issues/530).

## Jak działa Arena

Arena zarządza rejestrem modeli, planem rozgrywek, stanem partii i wynikami. Panel WWW jest warstwą operatorską, a logika turniejowa i walidacja ruchów pozostają po stronie koordynatora. Worker otrzymuje zadanie inferencji i zwraca propozycję ruchu; sam wynik nie zastępuje walidacji przez Arenę.

Pierwsze opracowanie funkcjonalności opisuje kod dostępny w commicie `8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6` (2026-12-02 01:30:39+01:00). Odnośniki do tego snapshotu stanowią dowody opracowania, nie wykaz aktywnych usług. Przy zmianach należy aktualizować opisy i ich źródła. Metadane na końcu wprowadzenia oznaczają commit, z którego zbudowano aktualny portal, nie datę odbioru każdej funkcji.

## Jak czytać książkę

[Architektura](architektura.md) wyjaśnia podział odpowiedzialności, [API](api.md) kontrakt z Workerem, [Panel](panel.md) nawigację, [Modele i turnieje](modele-turnieje.md) reguły gry, a [Utrzymanie](utrzymanie.md) zasady aktualizacji. Końcowy odbiór obejmuje fizyczne E2E; obecność implementacji i testów nie oznacza dopuszczenia konkretnego urządzenia.

Źródła i testy: [README.md](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/README.md), [server.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/server.py), [league.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/league.py), [remote_worker_protocol.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_worker_protocol.py).
