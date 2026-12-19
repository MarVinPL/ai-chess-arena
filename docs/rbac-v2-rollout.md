# RBAC V2: instalacja, włączenie i rollback (#692)

Stan: kod gotowy, **nic nie jest włączone**. Ten dokument opisuje procedurę, którą wykonuje się dopiero po osobnej, wyraźnej zgodzie właściciela.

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

## Rollback
- Usunąć `ARENA_AUTH_V2_ENABLED` i uruchomić serwer ponownie: wraca V1 z niezmienionym hasłem; tabele `web_*_v2` zostają nieużywane i nieszkodliwe.
- Pełny powrót bazy: przywrócić kopię z kroku 3 (po zatrzymaniu serwera).
- Zablokowanie dostępu: V1 nie zależy od V2, więc usunięcie flagi wystarcza; dostęp do VPS pozostaje niezależną drogą.

## Czego ten etap nie robi
Nie zmienia hasła, nie tworzy innych kont, nie zmienia tras maszynowych, nie wdraża na VPS. Klient WWW musi wysyłać `X-CSRF-Token` przy mutacjach (osobny etap UI).
