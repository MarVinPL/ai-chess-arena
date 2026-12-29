# RBAC V2: instalacja, włączenie i rollback (#692)

Stan: role są włączone na serwerze od 19.12.2026. Zarządzanie kontami ma osobną flagę i jest domyślnie wyłączone. Każdą zmianę na serwerze wykonuje się dopiero po wyraźnej zgodzie właściciela.

## Co się zmienia
- Dziś (V1): jedno konto `arena` z `ARENA_AUTH_USERNAME` / `ARENA_AUTH_PASSWORD_HASH`, podpisane cookie `arena_session`, brak ról.
- Po włączeniu (V2): konta i role Admin/Operator/Viewer w tej samej bazie SQLite, sesje po stronie serwera (cookie `__Host-arena_session_v2`, CSRF, 8 h), `arena` = Admin z **tym samym hasłem** (dokładny istniejący hash PBKDF2).
- Każde uruchomienie serwera losuje nową epokę: po restarcie trzeba zalogować się ponownie. Sesje V1 przestają działać w chwili włączenia.

## Kroki (każdy odwracalny do kroku 4)
1. **Kopia i próba (bez produkcji):** skopiować bazę, uruchomić `python arena_auth_v2_install.py --db <kopia>` (dry-run), potem z `--apply` na kopii; zalogować się przeciwko kopii.
2. **Okno zmiany:** zatrzymać serwer (instalator wymaga blokady koordynatora, więc odmówi przy działającym serwerze).
3. **Kopia zapasowa produkcyjnej bazy** (plik .sqlite3 po zatrzymaniu serwera).
4. **Instalacja:** `arena_auth_v2_install.py --db <produkcja> --apply` ze zmiennymi z istniejącego `auth.env` (nic nie zmienia hasła ani pliku env). Dodaje wyłącznie tabele `web_*_v2`.
5. **Włączenie:** ustawić `ARENA_AUTH_V2_ENABLED=1` i uruchomić serwer. Błąd V2 przerywa start (brak cichego powrotu do V1).

## Konta dla innych osób
1. Kopia zapasowa bazy i wdrożenie wersji z zarządzaniem kontami.
2. Ustawić `ARENA_WEB_ACCOUNT_ADMIN=1` obok `ARENA_AUTH_V2_ENABLED=1` i uruchomić serwer ponownie. Tabela `web_account_audit_v2` powstanie sama przy pierwszej zmianie.
3. Zalogować się jako `arena`, otworzyć Ustawienia, potem „Konta i role”, i dodać konto. Przekazać login i hasło bezpiecznym kanałem.

Cofnięcie: usunięcie flagi wyłącza zmianę kont, ale istniejące konta dalej mogą się logować. Dlatego przed cofnięciem trzeba wyłączyć niechciane konta w panelu. Powrót do V1 odcina wszystkie konta poza `arena`. Powrót do starszej wersji serwera z V2 zostawia konta, lecz bez ukrywania danych przed Obserwatorem, więc jego konto też trzeba wcześniej wyłączyć.

## Rollback
- Usunąć `ARENA_AUTH_V2_ENABLED` i uruchomić serwer ponownie: wraca V1 z niezmienionym hasłem; tabele `web_*_v2` zostają nieużywane i nieszkodliwe.
- Pełny powrót bazy: przywrócić kopię z kroku 3 (po zatrzymaniu serwera).
- Zablokowanie dostępu: V1 nie zależy od V2, więc usunięcie flagi wystarcza; dostęp do VPS pozostaje niezależną drogą.

## Czego to nie zmienia
Instalator nie zmienia hasła `arena` i nie tworzy innych kont. Trasy maszynowe Workerów działają jak dotąd.
