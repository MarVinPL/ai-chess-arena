# Infrastruktura

Status: dokumentacja robocza, zweryfikowana względem analizowanego kodu i testów; końcowy odbiór pozostaje w #498. Nie potwierdza wdrożenia ani fizycznego E2E.

Zakres: ogólna architektura wdrożenia, wymagania, konfiguracja z bezpiecznymi placeholderami i diagnostyka. Szczegóły operatorskie podlegają osobnemu przeglądowi przed publikacją.

## Wzorzec wdrożenia z repozytorium

Wersjonowane pliki `deploy/systemd/` opisują wydzieloną usługę Arena API i wzorce konfiguracji nadzorcy runtime; `deploy/caddy/` zawiera moduł routingu Arena. Są to pliki projektowe — nie odczytano bieżącej topologii hosta, konfiguracji systemd, certyfikatów ani danych produkcyjnych.

| Element | Funkcja |
| --- | --- |
| Usługa API | Uruchamianie koordynatora i obsługa cyklu życia usługi |
| Nadzorca runtime | Wersjonowane mechanizmy separacji i zarządzania procesami |
| Reverse proxy | Warstwa dostępu HTTP do usług; aktywacja wymaga kontroli operatora |
| SQLite | Trwałość rejestru, stanu i checkpointów |
| GitHub Pages | Osobny hosting statycznej dokumentacji, nie aplikacji Arena |

## Weryfikacja i utrzymanie

Dokumenty deploymentowe przewidują bramkę instalacji, walidację, rollback i kontrolę zapisywalności ścieżki SQLite. Testy jednostek systemd, ścieżki zapisu SQLite i modułu Caddy są źródłami regresji. Przed rzeczywistą zmianą wymagany jest osobny przegląd konfiguracji, kopii zapasowej, uprawnień i planu wycofania. Nie publikujemy wewnętrznych adresów, portów, kont usługowych ani konkretnych ścieżek produkcyjnych.

Źródła i testy: [deploy/systemd/README.md](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/deploy/systemd/README.md), [deploy/caddy/README.md](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/deploy/caddy/README.md), [tests/test_systemd_unit.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_systemd_unit.py), [tests/test_sqlite_systemd_write_path.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_sqlite_systemd_write_path.py), [tests/test_caddy_module.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_caddy_module.py).

## Izolowane środowisko testów WWW

Wspólny manifest i lockfile w `deploy/playwright-tools` przypinają Playwright 1.65.1 i axe-core 4.14.1 (MPL-2.0, bez dodatkowych zależności wykonawczych). Instalacja używa `npm ci --ignore-scripts` bez pobierania przeglądarki. GitHub-hosted CI wykorzystuje istniejący Chrome z obrazu Ubuntu 24.04 oraz Xvfb do natywnego zoomu. Testy korzystają z syntetycznych fixture i izolowanego backendu loopback; nie korzystają z produkcji. Konfiguracja działającego środowiska VPS nie jest zmieniana przez ten workflow.

## Granica wykonania nadzorowanego

Nie dodano usługi VPS, portu ani kontenera. Ścieżka v4 używa istniejącego HTTPS Areny i osobnego pakietu Android; wewnątrz urządzenia przekazywanie następuje przez Binder. Obserwator i Worker nie współdzielą UID ani prywatnych kluczy. Konfiguracja wdrożeniowa (nieobjęta bieżącym PR) musi wskazywać zaufane publiczne certyfikaty pakietów i przypiąć niezależny publiczny klucz obserwatora.
