# Panel WWW

Status: dokumentacja robocza, zweryfikowana względem analizowanego kodu i testów; końcowy odbiór pozostaje w #498. Nie potwierdza wdrożenia ani fizycznego E2E.

Zakres: widoki, operacje, dostępność, stany oraz ograniczenia interfejsu.

## Nawigacja

Moduł `navigation.js` organizuje istniejące elementy DOM w pięciu widokach, zachowując ich identyfikatory i obsługę zdarzeń.

| Widok | Przeznaczenie |
| --- | --- |
| Na żywo | Plansza, przebieg bieżącej partii i sterowanie rozgrywką |
| Turnieje | Plan, tabela i drabinka |
| Modele | Rejestr, katalog Hugging Face, audyty, pobieranie, cache i historia |
| Historia | Zapisane partie oraz rankingi Elo |
| Ustawienia | Obszar ustawień i operacji administracyjnych |

Osobny widok `remote_workers.html` pokazuje zarejestrowane urządzenia oraz historię zadań. Nie jest to dowód, że konkretne urządzenie jest dostępne.

## Zasoby Workerów na żywo

Panel odczytuje ostatnią próbkę Androida z rejestru wyłącznie dla Workerów z aktywną zgodą na telemetrię. Obecność i świeżość próbki mają osobne etykiety. Obecność wynika z najnowszego uwierzytelnionego kontaktu telefonu: heartbeat, zgłoszenia gotowości (`ready`) albo odpytania o polecenia panelu (`last_signal_at`). Służy tylko do wyświetlania i nie wpływa na przydział zadań. Podczas długiego liczenia ruchu sygnał może być nieświeży; panel pokazuje wtedy, że Worker ma przydzielone zadanie. Brak próbki przy aktywnej zgodzie oznacza, że telefon nie przysłał pomiaru w ostatnich 24 godzinach, na przykład gdy pomiary lokalne w aplikacji są wyłączone. Czas próbki pochodzi z raportu urządzenia. CPU urządzenia i CPU procesu mają osobne jednostki odniesienia. Pamięć procesu jest wyświetlana jako PSS, a wartości pamięci, SWAP i wolnego miejsca aplikacji są podawane w MiB. Brak pomiaru jest widoczny jako „brak danych”, a zgłoszone zero pozostaje zerem.

## Etapy ruchu liczonego na telefonie (#359)

Gdy partię gra telefon, karta postępu podaje wykonawcę „telefon (Worker)” zamiast lokalnego VPS i pokazuje etap odczytany z trwałego stanu zadania:

| Etap | Co jest potwierdzone |
|---|---|
| Zadanie przydzielone — telefon jeszcze go nie odebrał | Arena zapisała przydział i lease |
| Telefon odebrał zadanie — czekam na wynik | uwierzytelniony telefon pobrał dokładnie to zadanie |
| Wynik odebrany — zapis niepotwierdzony | serwer przyjął ruch, checkpoint jeszcze nie powstał |
| Ruch zapisany (półruch N) | checkpoint i zwolnienie lease zapisane w jednej transakcji |
| Minął czas na odpowiedź telefonu | lease wygasł, zadanie wymaga rozliczenia |
| Etap nieznany | brak dowodu albo dowody są niespójne |

Telefon nie zgłasza rozpoczęcia obliczeń, więc panel nigdy nie twierdzi, że model już liczy. Osobno widać żądanie STOP, jego potwierdzenie i wstrzymanie zadania oraz czas ostatniego sygnału telefonu. Jeśli turniej się zatrzyma, a zadanie zostanie nierozliczone, karta mówi o tym wprost. Etap dotyczy tylko bieżącego turnieju i pary; zadanie z innej partii nie jest pokazywane. Widok jest wyłącznie odczytem. Po restarcie serwera kontekst zadania znika i wraca z następnym przydziałem. Powtarzane co 10 s potwierdzenie tego samego zadania odświeża czas, ale nie dopisuje kolejnych wpisów do dziennika zdarzeń.

## Izolowana prezentacja etapów zdalnej inferencji (#359)

Rozszerzenie dwóch istniejących kart postępu (#350) rozdziela etap wykonania, tożsamość zadania, lifecycle STOP/ACK/receipt/resume oraz świeżość obserwacji. Kontrakt jest obecnie sprawdzany na danych syntetycznych, nie na działającym zdalnym wykonawcy. `interpretRemoteExecutionProgress()` i jawny trzeci argument `renderExecutionProgress()` służą izolowanym testom. Zwykłe `refreshLive()` i odczyt `/api/live` nie przekazują tego argumentu; pola symulacji w odpowiedzi nie włączają prezentacji testowej.

Przydział ani gotowość nie potwierdzają rozpoczęcia inferencji; odebranie wyniku nie potwierdza zapisu checkpointu. Żądanie STOP nie potwierdza ACK, receipt nie zastępuje ACK, a potwierdzenie resume nie dowodzi aktywnej inferencji. Dane nieaktualne, niedostępne, nieznane lub sprzeczne nie są prezentowane jako bieżący etap; ostatnia potwierdzona obserwacja może być pokazana wyłącznie jako historyczna dla tego samego kontekstu. Nie oblicza się fikcyjnego procentu ani czasu inferencji. Świeżość wymaga jawnej polityki testowej; nie przyjęto produkcyjnego TTL. Identyfikatory i kolejność źródłowa w fixture nie stanowią poświadczenia runtime.

Renderer nie tworzy zdarzeń ani powiadomień, nie zmienia historii #352, stanu odczytu #357, przydziału ani checkpointu. Dane diagnostyczne spoza kontraktu i surowe poświadczenia nie są prezentowane w tych kartach. Autorytatywne źródła, rzeczywiste ponowienia, serwerowa deduplikacja oraz weryfikacja uprawnień sesji #314 pozostają odrębnymi warunkami integracji. Brak podłączenia fixture do produkcji nie jest dowodem poprawności rzeczywistej autoryzacji.

Testy lokalne korzystają z istniejących narzędzi:

```sh
python3 -B -m unittest discover -s tests -p test_execution_progress_ui.py -v
PLAYWRIGHT_CHROMIUM_EXECUTABLE=/usr/bin/google-chrome sh deploy/playwright-tools/run tests/e2e/panel-live-layout.cjs --remote-contract
PLAYWRIGHT_CHROMIUM_EXECUTABLE=/usr/bin/google-chrome sh deploy/playwright-tools/run tests/e2e/panel-live-layout.cjs --remote-acceptance
```

Tryby przeglądarkowe wykorzystują izolowane odpowiedzi GET i istniejące karty. Nie uruchamiają backendu, rzeczywistych Workerów ani operacji zapisu. Testy przyrostowe obejmują układy 360, 390, 430 i 1348 CSS px oraz landscape 844 × 390, geometrię treści obu kart, klawiaturę, fokus, semantykę statusu, niezależność etykiet od koloru i kontrast tekstu statusu. Odbiór syntetyczny nie zastępuje pełnego audytu WCAG 2.2 AA, skanu axe ani fizycznego testu czytnika ekranu. Nie oznacza wdrożenia. Integracja rzeczywistych danych, dispatch/handoff i fizyczne E2E pozostają poza tym zakresem.

## Szachownica i dostępność

Klasyfikacja turnieju (#303 A4) pozostaje pojedynczą tabelą w kolejności dostarczonej przez backend. W widoku kompaktowym wyświetla miejsce, zawodnika, punkty i partie, a natywne rozwijane szczegóły w wierszu pokazują wygrane, remisy i przegrane. Na szerokim ekranie wszystkie siedem kolumn pozostaje widocznych, z rezerwą szerokości kolumn liczbowych, aby długa nazwa zawodnika nie rozbijała wyniku na osobne cyfry. Przed pierwszym zapisanym wynikiem tabela nie przedstawia rankingu ani statystyk W/R/P. Rozwinięcie i fokus są odtwarzane wyłącznie dla jednoznacznego `model_id` przy odświeżeniu tego samego turnieju; zmiana turnieju nie przenosi tego stanu. Po zmianie pozycji fokusowany element jest przewijany do widocznego obszaru. Jeśli fokusowany wiersz zniknie, identyfikator stanie się niejednoznaczny lub tabela przestanie mieć szczegóły (brak klasyfikacji albo danych), fokus wraca do widocznej zakładki Tabela. Odświeżanie nie przejmuje fokusu spoza tabeli. `tests/e2e/panel-compact-standings.cjs` sprawdza dane syntetyczne, geometrię, dostępne rozwijanie, odświeżenie i zachowanie drabinki. Punktacja i kontrakty API pozostają bez zmian.

W układzie kompaktowym i przy głównym wskaźniku dotykowym (pointer: coarse) nawigacja, przyciski, zakładki, pola formularzy, rozwijane sekcje i samodzielne linki akcji mają cele co najmniej 44 × 44 CSS px. Natywne checkboxy zachowują wygląd; ich istniejące etykiety są powiększonym obszarem aktywacji. Filtry zdarzeń mają osobne wiersze z odstępem. Test `tests/e2e/panel-touch-targets.cjs` sprawdza widoczne cele, brak nakładania i poziomego overflow, dotykową nawigację, etykiety oraz fokus klawiatury na izolowanych danych. To przyjęty cel ergonomiczny, nie deklaracja pełnej zgodności WCAG ani wynik fizycznego E2E.

Widok „Na żywo” przedstawia stan partii turniejowej (na szerokim ekranie nad szachownicą): etap, aktualną lub ostatnią parę i model wykonujący ruch. Przy niedostępnym odczycie stan pary jest jawnie nieznany, bez sugerowania aktualności poprzedniego odczytu. Decyzja #751 zmienia kontrakt #303 A2 wyłącznie w układzie kompaktowym (orientacja pionowa lub szerokość ≤760 px): reguły, czarne, plansza, białe, stan partii i liczniki turnieju, sterowanie, zapis ruchów. Kolejność DOM odpowiada kolejności wizualnej; przy zmianie rozmiaru istniejące węzły są przenoszone bez klonowania, a fokus w przenoszonym bloku zostaje zachowany. Na szerokim ekranie pozostaje stan nad planszą. Reguły Szachów Eliminacyjnych i inwentarz pozostają widoczne. Nie zmieniono kontraktu API, sterowania ani źródeł statusu. Test `tests/e2e/panel-live-layout.cjs` używa izolowanych danych i sprawdza kolejność, zawijanie długich nazw, stany przejściowe i odzyskanie odczytu. Nie zastępuje testu fizycznego ani końcowego odbioru #303.

W panelu przewidziano operacje następnego ruchu, autoplay, stop i rozpoczęcia partii. Testy interfejsu obejmują etykiety dostępności szachownicy, współrzędne, warstwę analizy, responsywny układ i inwentarz figur wyliczany z FEN. Test nawigacji sprawdza zachowanie istniejących węzłów i łącz. Nie należy traktować tych testów jako pełnego audytu WCAG ani fizycznego testu mobilnego.

Źródła i testy: [index.html](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/index.html), [remote_workers.html](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/remote_workers.html), [web/js/navigation.js](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/web/js/navigation.js), [tests/test_five_view_navigation.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_five_view_navigation.py), [tests/test_board_ui.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_board_ui.py).

## Dostępność formularzy i szachownicy

Cztery pola wyboru formatu turnieju, formatu zawodnika, trybu rozumowania i zakresu uprawnienia modelu mają jednoznaczne polskie dostępne nazwy. Szachownica pozostaje pojedynczym obiektem graficznym (role=img); jej dostępna nazwa opisuje kolor, rodzaj i współrzędne wszystkich bierek na podstawie renderowanej pozycji, również przy braku bierek. Pola zachowują współrzędne w atrybutach data i wygląd, bez odrębnych nieprawidłowych nazw ARIA. Nie oznacza to pełnego odbioru WCAG ani testu fizycznego czytnika ekranu.

Karty zawodników i grupy akcji turniejowych zachowują dostępne nazwy oraz potomne treści i przyciski dzięki semantyce nazwanej grupy. Każdy symbol inwentarza ma alternatywę tekstową rodzaju i liczby bierek, również dla zera i króla; podgląd stylu opisuje aktualny styl oraz oba zestawy figur jako jedną grafikę. Dotyczy SVG, Unicode i fallbacku; wygląd, kontrast i działanie kontrolek nie zmieniają się.

## Status nadzorowanego zadania

GUI Workera rozróżnia oczekiwanie na nadzorcę od potwierdzonego uzgodnienia przekazania. Uzgodnienie dokładnej dzierżawy oznacza zwolnienie lokalnej blokady, nie gotowość Areny do instalacji, zatwierdzenie ruchu ani zmianę stanu turnieju. Brak dowodu pozostawia zadanie w stanie oczekiwania lub błędu; interfejs nie zastępuje decyzji koordynatora.

## Backend panelu (#314)

Obsługa sesji i Origin znajduje się w `web_panel_backend.py`, odczyty i eksporty w `web_panel_read_api.py`, operacje zapisu w `web_panel_write_api.py`. Pliki panelu są wydawane przez `web_panel_assets.py` z dotychczasową ścisłą allowlistą 8 CSS/JS i 48 SVG, bez interpolowania ścieżki wejściowej. Zachowano typy MIME, długości, no-store i nosniff, dotychczasową treść HTML i eksportów oraz stan turniejów i przycisków. Nie zmieniono HTML, CSS ani JS; regresje panelu i dostępności pozostają częścią odbioru zintegrowanego kodu.

## Karty live telemetrii i gotowości Workerów (#649)

Widok `/remote-workers` (`remote_workers.html`, `web/js/remote-workers.js`, `web/css/remote-workers.css`) wyświetla pasek podsumowania (`#worker-summary`) oraz kafelki telemetrii na żywo dla każdego Workera: załadowany model, `tok/s` (lub `—` przy braku pomiaru), CPU, RAM, baterię, temperaturę baterii w °C i nagrzanie (procent progu ograniczania wydajności) razem ze stanem termicznym (starsza aplikacja wysyła tylko stan termiczny), odznakę i szczegóły gotowości (`Gotowy` / `Zajęty` / `Niegotowy` z listą przyczyn), aktywny przydział oraz historię ostatnich zadań. Zachowano wszystkie dotychczasowe identyfikatory DOM, etykiety tekstowe oraz kolejność fokusu klawiatury.

## Tabela krzyżowa H2H oraz podgląd PGN i Lichess (#648)

W zakładce tabeli turnieju, w sekcji statystyk zawodników, panel renderuje przewijalną tabelę krzyżową Head-to-Head (`#tournament-h2h-matrix`) z bilansem W-D-L między modelami, odsetkiem nielegalnych ruchów oraz średnim czasem ruchu. W sekcji zapisanych partii oraz w terminarzu dodano podgląd wzbogaconego PGN z metadanymi AI (`#game-export-preview` / `#tournament-game-previews`), przyciski pobierania i kopiowania PGN oraz bezpośredni link „Analizuj na Lichess”.

## Tryb pełnoekranowy Stream / Kiosk (#653)

W widoku na żywo (`#view-live`) dodano przycisk `#kiosk-mode-toggle` (`aria-pressed`) w nagłówku karty stanu partii oraz dedykowane pliki `web/js/kiosk-mode.js` i `web/css/kiosk-mode.css`. Aktywacja trybu Kiosk ustawia klasę `body.kiosk-mode` i atrybut `data-kiosk-mode="true"`, ukrywa nawigację, panel powiadomień, kontrolki sterujące i sekcję diagnostyczną `#live-panel`, a jednocześnie powiększa szachownicę, nagłówki zawodników, liczniki turniejowe i zapis ruchów zarówno na desktopie, jak i na ekranach mobilnych. Tryb korzysta opcjonalnie z Fullscreen API z bezpiecznym fallbackiem CSS-only, obsługuje parametr `?kiosk=1` oraz pozwala wyjść klawiszem `Escape` lub pływającym przyciskiem `#kiosk-mode-exit` („Wyjdź z trybu Kiosk (Esc)”). Wszystkie istniejące identyfikatory DOM, selektory E2E i trasy nawigacji pozostały niezmienione.

## Pasek oceny materiałowej i wykres przewagi (#654)

W widoku na żywo obok szachownicy dodano pionowy pasek oceny materiałowej (`#arena-eval-bar`, `role="meter"`) oraz kompaktowy wykres przewagi materiałowej SVG (`#arena-eval-chart`) prezentujący bilans materiału w kolejnych półruchach wraz z oznaczaniem dużych zwrotów / błędów (`>= 3.0` piona). Moduł kliencki `web/js/eval-bar.js` (ze stylami `web/css/eval-bar.css`) synchronizuje się z rysowaniem szachownicy oraz renderuje analogiczny wykres przewagi w podglądzie powtórek zapisanych partii (`.eval-replay-card`), zachowując istniejące identyfikatory DOM i układ responsywny bez przepełnienia poziomego.

## Widok równoległy Multi-board (2–4 szachownice) (#660)

W nagłówku karty stanu partii widoku na żywo (`#view-live`) dodano przełącznik `#multi-board-switcher` z trybami „Wyłączony” (domyślny widok pojedynczej szachownicy), „2 szachownice” oraz „4 szachownice”, a także kontener `#multi-board-panel` (`hidden` w trybie domyślnym) obsługiwany przez dedykowane pliki `web/js/multi-board.js` i `web/css/multi-board.css`. Moduł wybiera do 2 lub 4 gier bez duplikatów (`selectMultiBoardGames`: bieżąca partia na żywo na pierwszym slocie oraz najnowsze partie z `/api/games`), bezpiecznie parsuje FEN na siatkę 8×8 z opisami dostępności (`parseFenToBoardGrid`) i renderuje responsywną siatkę kart (`renderMultiBoardGrid`) wyłącznie przez DOM API (`textContent`, bez `innerHTML`). Każda karta wyświetla nazwy modeli (Białe vs Czarne), status/wynik, liczbę ruchów, ostatni ruch oraz przycisk przejścia do pełnego podglądu na żywo lub powtórki PGN. Odświeżanie korzysta wyłącznie z odczytowych endpointów `/api/live` i `/api/games` z izolacją błędów sieci; w trybie Kiosk (`body.kiosk-mode`) kontrolki i panel Multi-board są ukryte.

## Alerty operacyjne panelu (#659)

Nad obszarem widoków dodano kompaktowe centrum alertów operacyjnych `#panel-alerts` (`web/js/panel-alerts.js`, `web/css/panel-alerts.css`) z obszarem live `role="status"` i `aria-live="polite"`, licznikiem aktywnych alertów (`#panel-alerts-count`), rozwijaną listą powiadomień (`#panel-alerts-list`), przyciskiem wyciszenia/włączenia (`#panel-alerts-mute`, zapisywanym w `localStorage`), czyszczeniem listy (`#panel-alerts-clear`) oraz pojedynczym zamykaniem wpisów. Silnik po stronie klienta wykrywa: (1) przejście aktywnego Remote Workera do stanu `offline`/`disconnected` lub jego zniknięcie z rejestru, (2) serię co najmniej N (domyślnie 3, konfigurowalne) kolejnych zdarzeń timeout/nielegalnego ruchu/fallbacku bez duplikowania tej samej serii oraz (3) przejście obserwowanego turnieju do stanu `completed`/`finished` (z nazwą mistrza, gdy jest znana). Wszystkie dotychczasowe identyfikatory DOM, trasy nawigacji, kontrakty ładowania oraz tryb Kiosk pozostały bez zmian.

## Powiadomienia przeglądarki (#915)

Przycisk „Włącz powiadomienia” jest na pasku alertów operacyjnych i na stronie Workery (`web/js/panel-notify.js`). Domyślnie powiadomienia są wyłączone. Kliknięcie prosi przeglądarkę o zgodę, a wybór zapisuje się tylko w tej przeglądarce (`localStorage`). Przycisk znika, gdy przeglądarka nie obsługuje powiadomień (wymagają HTTPS i service workera), a przy odmowie pokazuje „Powiadomienia zablokowane w przeglądarce”.

- **Akcje Admina na stronie Workery:** dodanie Workera, zmiana nazwy, ukrycie i ponowne pokazanie, nowy token, zwolnienie rezerwacji, potwierdzenie bezczynności i zgoda na aktualizację. Po sukcesie zawsze pojawia się krótki dymek w panelu, a przy włączonych powiadomieniach także powiadomienie. Treść to nazwa akcji i identyfikator Workera, bez tokenów i haseł.
- **Zgoda na aktualizację:** jedno powiadomienie jest podmieniane co sekundę i odlicza czas, a na końcu pokazuje „Okno aktualizacji wygasło”. Dźwięk jest tylko przy pierwszym. W tle przeglądarka może spowolnić odliczanie, dlatego treść zawiera też godzinę końca. Usunięte powiadomienie nie wraca.
- **Alerty operacyjne (#659):** rozłączenie Workera, seria błędów i koniec turnieju. „Wycisz alerty” wycisza też te powiadomienia. Przy włączonych powiadomieniach ukryta karta panelu odczytuje rejestr Workerów co 30 sekund.

Powiadomienia działają, dopóki karta panelu jest otwarta. Po jej zamknięciu nic nie przychodzi, a telefon może uśpić kartę w tle.

## Inspektor telemetrii per ruch w widoku na żywo i powtórce (#658)

W widoku na żywo (`#moves` w `#view-live`) oraz w podglądzie/powtórce zapisanej partii (`#game-export-preview` i `#tournament-game-previews` generowanych przez `renderGameExportPreview`) każdy ruch jest interaktywnym przyciskiem. Kliknięcie ruchu lub aktywacja klawiaturą (`Enter` / `Spacja`) otwiera albo aktualizuje zwięzły panel inspektora telemetrii (`.move-telemetry-inspector`) prezentujący numer półruchu, zapis SAN/UCI, stronę, nazwę modelu i workera, czas odpowiedzi (`ms`), liczbę nielegalnych prób / retry, prędkość inferencji (`tok/s`) oraz powód fallbacku (lub `brak`), z czytelnym symbolem zastępczym `—` dla brakujących pól w starszych rekordach. Panel można zamknąć przyciskiem „Zamknij” lub klawiszem `Escape` z przywróceniem fokusu na wybrany ruch, a cykliczne odświeżanie widoku na żywo zachowuje bieżącą selekcję.

## Gotowość w kontekście admission przydziału (#638)

Rozszerzenie `server.py` dotyczy wewnętrznego przygotowania zawodników dla jawnie włączanej inferencji telefonicznej: Arena przypina decyzję admission do modelu i wersji, a zapis przydziału ponownie ją sprawdza. Karta gotowości lub historia zadań w panelu nie zastępuje tej decyzji, nie jest zgodą na START ani dowodem zwolnienia dzierżawy. Na potrzeby szczegółowej projekcji gotowości rejestr odczytuje wyłącznie identyfikatory Workerów z wpisami dziennika w stanie `pending_application`, aby wykryć niezastosowany wynik. Ten odczyt nie prezentuje terminalnej historii J2; rozszerzenie nie dodaje prezentacji historii admission ani nowych kontrolek WWW. Regresja kart korzysta z rzeczywistego schematu dziennika w syntetycznej bazie, bez aktywacji inferencji.

## Jednoklikowy smoke test FEN w widoku Remote Workerów (#664)

Na każdej karcie urządzenia w `/remote-workers` (`web/js/remote-workers.js`, `web/css/remote-workers.css`) dodano sekcję „Smoke test FEN” z wyborem presetu pozycji (`Pozycja startowa`, `Mat w 1 (Re8#)`, `Mat szewski (Qxf7#)` lub `Własny FEN`), opcjonalnym polem własnego FEN oraz przyciskiem jednoklikowego uruchomienia testu. Wynik prezentuje na karcie odznakę statusu (`Legalny`, `Nielegalny` lub `Błąd`), zwrócony ruch UCI, zmierzone opóźnienie w milisekundach oraz ewentualny komunikat błędu; zachowano istniejące identyfikatory DOM, pojedynczy element `<li>` na kartę, kolejność fokusowania klawiaturą, minimalny rozmiar celów dotykowych `>= 44 px` oraz brak przepełnienia poziomego.

## Wykres historii rankingu Elo i porównywarka 1-na-1 (#675)

W widoku historii i rankingów (`#view-history`) dodano sekcję `#elo-history-panel` obsługiwaną przez czysto klienckie zasoby `web/js/elo-history.js` i `web/css/elo-history.css`. Moduł pasywnie odczytuje listę zakończonych partii z `/api/games` (przez `response.clone()`, bez ingerencji w `arena.js`), deterministycznie przelicza chronologiczną historię Elo modeli (`computeEloHistory`, domyślnie start `1500`, `K=32`, z wykluczeniem partii self-play i nierozstrzygniętych) oraz renderuje responsywny wykres SVG z osiami, linią bazową i legendą (`buildEloHistorySvg`). Poniżej wykresu dostępna jest porównywarka 1-na-1 (`#elo-h2h-comparator`) z dwoma selektorami modeli (`#elo-compare-a`, `#elo-compare-b`) i przyciskiem zamiany stron (`#elo-compare-swap`, wszystkie cele dotykowe ≥ 44 px), prezentująca bezpośredni bilans W-R-P, skuteczność procentową, podział na partie białymi i czarnymi, średnią liczbę półruchów, trend Elo oraz listę ostatnich bezpośrednich spotkań (`compareModelsHeadToHead`). W trybie pełnoekranowym Stream / Kiosk (`body.kiosk-mode`) sekcja jest ukryta.

## Eksport pełnej paczki turnieju (JSON) (#677)

W sekcji szczegółów wybranego turnieju dodano przycisk pobierania `#tournament-bundle-export` („Eksportuj paczkę turnieju (JSON)”) w kontenerze `#tournament-bundle-actions` (ukrytym przed wyborem turnieju), obsługiwany przez lekki moduł `web/js/tournament-bundle.js`. Po załadowaniu widoku turnieju (`/api/tournaments/<id>/view`) moduł aktualizuje docelowy adres pobierania na `/api/tournaments/<id>/bundle` z atrybutem `download="tournament-<id>-bundle.json"`. Kontrolka spełnia wymagania celów dotykowych (`min-height: 44px`, `min-width: 44px`) oraz kontrastu WCAG na widokach desktopowych i mobilnych bez modyfikacji istniejących zakładek i identyfikatorów DOM.


### Ograniczenie wykonawcze #638 — SECURITY HOLD

Opis wykonawczego smoke testu FEN powyżej dokumentuje historyczny kontrakt #664, nie aktywną funkcjonalność w kandydacie #638. Po walidacji wejścia funkcja `run_fen_smoke_test` bezwarunkowo odmawia wykonania (HTTP 409 `unavailable`), przed inicjalizacją delivery, przydziałem, rezerwacją lub sprzątaniem. Odczytowa diagnostyka gotowości pozostaje dostępna; brak nowej authority, automatycznego zwolnienia dzierżawy lub zmiany J2/STOP. Przywrócenie wykonania wymaga osobnego odbioru dokładnego selektora admission i niezależnej terminalności.

## Karta rozpoznawania debiutu ECO i podsumowania zwrotów (#676)

W widoku na żywo pod wykresem przewagi materiałowej dodano kompaktową kartę `#arena-eco-summary` (`.eco-summary-card`), a w podglądzie powtórki zapisanej partii (`renderGameExportPreview`) odpowiednik `.eco-summary-card--replay`, obsługiwane przez moduł `web/js/eco-openings.js` i arkusz `web/css/eco-openings.css`. Karta prezentuje kod i nazwę rozpoznanego debiutu z deterministycznej bazy ECO (A00–E99, najdłuższe dopasowanie prefiksu ruchów UCI/SAN), liczbę punktów zwrotnych/blunderów łącznie oraz osobno dla Białych i Czarnych, a także największy zwrot materiałowy z numerem półruchu, zachowując responsywność od 320 px i wysoki kontrast bez przepełnienia poziomego.

## Odtwarzacz powtórek partii z wyborem prędkości i suwakiem (#683)

W podglądzie zapisanej partii (`#game-export-preview` oraz `#tournament-game-previews` renderowanych przez `renderGameExportPreview`) dodano kliencki odtwarzacz powtórek (`web/js/replay-player.js`, `web/css/replay-player.css`). Pasek sterowania udostępnia przyciski `Start`, `Poprzedni`, `Odtwarzaj` / `Pauza`, `Następny`, `Koniec`, wybór prędkości (`0.5×`, `1×`, `2×`, `4×`), suwak półruchów z licznikiem `ply / total`, mini-szachownicę oraz podgląd aktualnej pozycji FEN z podświetleniem bieżącego ruchu na liście telemetrii. Odtwarzanie zatrzymuje się automatycznie po osiągnięciu ostatniego półruchu oraz natychmiast czyści timer po zamknięciu podglądu lub przełączeniu partii; wszystkie kontrolki zachowują minimalny cel dotykowy 44×44 px oraz bezprzepełnieniowy układ przy szerokości 320 px.

## Skróty klawiszowe szachownicy, obrót i szybkie kopiowanie FEN/PGN (#684)

W widoku na żywo (`#view-live`) dodano kompaktowy pasek szybkich akcji `#board-shortcuts-bar` (przyciski „Obróć (F)”, „Kopiuj FEN”, „Kopiuj PGN” i „Skróty (?)” o minimalnych celach dotykowych 44×44 px), obszar komunikatów `#board-shortcuts-status` (`role="status"`, `aria-live="polite"`) oraz rozwijaną kartę pomocy `#board-shortcuts-help`, obsługiwane przez zasoby `web/js/board-shortcuts.js` i `web/css/board-shortcuts.css`. Skróty klawiszowe (`F` — obrót szachownicy z kompensacją obrotu figur i współrzędnych, `?` — karta skrótów, `Escape` — zamknięcie karty, `ArrowLeft`/`ArrowRight`/`Home`/`End` — delegacja do aktywnego kontrolera powtórki bez przejmowania nawigacji w `[role="tablist"]`) są automatycznie ignorowane, gdy fokus znajduje się w polach formularza (`input`, `textarea`, `select`) lub elementach `contenteditable`. W trybie Kiosk (`body.kiosk-mode`) pasek szybkich akcji pozostaje ukryty, a wszystkie istniejące identyfikatory DOM i kontrakty layoutu są zachowane.

## Wyszukiwanie, sortowanie i kopiowanie Markdown tabeli wyników (#685)

Nad tabelą wyników turnieju (`#tournament-standings` w `#tournament-pane-standings`) dodano kompaktowy pasek narzędzi `#leaderboard-tools` obsługiwany przez czysto klienckie pliki `web/js/leaderboard-tools.js` i `web/css/leaderboard-tools.css`. Pasek udostępnia pole wyszukiwania `<input type="search">` (`#leaderboard-filter`, filtrowanie niewrażliwe na wielkość liter po nazwie i kwantyzacji modelu), selektor sortowania `<select>` (`#leaderboard-sort`: `Domyślna kolejność`, `Punkty ↓/↑`, `Rozegrane ↓/↑`, `Wygrane ↓`, `Remisy ↓`, `Porażki ↑`, `Nazwa A–Z/Z–A`) oraz przycisk `#leaderboard-copy-md` („Kopiuj Markdown”) z komunikatem potwierdzenia w `#leaderboard-tools-status` (`role="status"`). W stanie domyślnym (puste pole wyszukiwania i `Domyślna kolejność`) tabela `#tournament-standings` pozostaje w 100% nietknięta pod względem kolumn, kolejności i zawartości komórek, a wszystkie kontrolki zachowują minimalny rozmiar dotykowy 44×44 px oraz układ bez przepełnienia poziomego na szerokości 320 px.

## Dashboard grafu EPIC-ów i zadań `/graph` (#709)

Osobna strona `/graph` (plik `graph.html`, zasoby `arena-graph.css` i `arena-graph.js`) pokazuje model `AG03-MODEL-V1`: węzły Issues i PR, EPIC-i jako romby, krawędzie rodzic → dziecko (szare), blokowania (czerwone przerywane) i kolejek (fioletowe kropkowane). Filtry: rodzaj (Issue/PR/EPIC), stan GitHub, draft, HOLD, pokrycie blokady (tak/nie/nieznane), rodzaje krawędzi, kolejki i etykiety; między kategoriami AND, wewnątrz kategorii OR; domyślnie tylko otwarte, krawędzie rodzic i blokowanie. Liczniki widoku, szczegóły węzła z dowodami krawędzi oraz bezpieczne linki do GitHuba. Widok jest tylko do odczytu; stany `EMPTY` i `INVALID` pokazują komunikat zamiast grafu. Test Browser E2E `tests/e2e/arena-graph.cjs` sprawdza filtry, wybór węzła, brak żądań zewnętrznych i brak przepełnienia poziomego od 360 px, a od AG-06 (#710) także wrogie etykiety, znaczniki HOLD i dowody krawędzi pod tym samym CSP co serwer (widoczne dosłownie, nic się nie wykonuje). Węzeł z etykietą `HOLD` ma w szczegółach znacznik `LABEL HOLD`.

## Poprawki widoku `/graph`: układ 2D, dopasowanie, pinch-zoom (#727)

Po odbiorze na telefonie `/graph` dostał cztery zmiany, wyłącznie po stronie klienta (`graph.html`, `arena-graph.js`, `arena-graph.css`; model, endpointy i dane bez zmian). Pasek `.ag-tools` ma przyciski „Pokaż też zamknięte” (dodaje/usuwa `CLOSED` w filtrze Stan GitHub, zsynchronizowany z checkboxem), „Układ siłowy”, „Układ 2D (drzewo)” (drzewo po krawędziach rodzic → dziecko: głębokość w poziomie, od #843 jeden wiersz na węzeł, korzenie bez rodzica, EPIC-i pierwsze) i „Dopasuj widok”. Widok siłowy ma silniejszą grawitację, a automatyczne dopasowanie pomija 3% skrajnych węzłów, żeby odległy EPIC nie zmniejszał całości (przycisk „Dopasuj widok” pokazuje wszystko); w układzie drzewa skala dopasowuje się do szerokości, a lista zaczyna od góry. Ramka ma wysokość 52vh (300–560 px). Na ekranach dotykowych działa powiększanie dwoma palcami (pinch) obok przesuwania jednym; kółko myszy bez zmian. Test `tests/e2e/arena-graph.cjs` pokrywa przyciski, układ drzewa, dopasowanie, gest dwupunktowy i wysokość ramki.

## Tokeny designu „Nocna arena” i tryb jasny/ciemny (#749)

Pierwszy etap EPIC #756 (nowy design wybrany przez właściciela na podstawie mockupów). Wszystkie kolory powierzchni, tekstu i akcentów panelu pochodzą z jednego pliku `web/css/theme-tokens.css`: tła `--bg`, `--s1`–`--s3`, linie `--ln`, `--ln-2`, tekst `--tx`, `--tx-2`, `--mu`, akcent `--ac` (z `--acx` dla tekstu na akcencie, `--ac-fg`, `--ac-bg`, `--ac-ln`), ostrzeżenia `--am*`, błędy `--dn*`, sukces `--ok*`. Dotychczasowe zmienne `--arena-*` wskazują na te tokeny. Pola szachownicy, bierki, podgląd stylów bierek i pasek oceny zachowują własne kolory, bo oznaczają strony partii, a nie motyw. Twarde kolory w `eval-bar.js`, `elo-history.js` (tło i osie wykresu; kolory serii bez zmian) i `arena.js` zostały zastąpione tokenami.

Tryb ciemny jest domyślny. Jasny włącza się według `prefers-color-scheme` albo jawnie przez `html[data-theme="light"]`; `html[data-theme="dark"]` wymusza ciemny. Wybór zapisuje `web/js/theme.js` (ładowany w `<head>` przed arkuszami, żeby nie było mignięcia) w `localStorage` pod kluczem `arena-theme` i udostępnia `window.arenaTheme.set('light'|'dark'|'system')`; przycisk przełącznika dochodzi w #750. Wszystkie pary tokenów tekst/tło mają kontrast co najmniej 4,5:1 w obu trybach (`tests/test_theme_tokens.py`), a `panel-axe.cjs` daje 0 naruszeń w trybie jasnym i ciemnym. Przyciski mają wysokość co najmniej 44 px.

Fonty Inter (tekst), Space Grotesk (nagłówki) i JetBrains Mono (liczby) są na licencji SIL OFL 1.1, w wersjach zmiennych (latin i latin-ext dla polskich znaków), samohostowane w `web/vendor/fonts/` razem z plikami licencji `OFL-*.txt`. Panel nie łączy się z żadnym zewnętrznym hostem fontów; bez plików działa stos systemowy.

Karta Admina „Dodaj workera i wygeneruj token” na stronie Workery używa tych samych tokenów: pola i lista ważności mają tło `--bg`, obramowanie `--ln-2` i zaokrąglenie jak kontrolki smoke testu FEN, etykiety `--tx-2`, a jednorazowo pokazany token stoi w bursztynowym polu (`--am-bg`, `--am-ln`, `--am-fg`, czcionka mono). Wynik z przyciskami „Kopiuj token” i „Gotowe” ma tę samą szerokość co formularz (28rem). Puste komunikaty stanu nie zajmują miejsca. Te same reguły obejmują kartę „Zezwól na aktualizację teraz” (pola `.worker-admin-field`; odliczanie `#worker-window-status` jako wyróżnienie z lewą krawędzią `--ac` na tle `--ac-bg`) i sekcję „Historia aktualizacji” na kartach Workerów: wiersze `.worker-update-row` wyglądają jak „Ostatnie zadania”, a lewa krawędź pokazuje stan z `data-state` (zainstalowano `--ok`, w toku `--ac`, nieudana `--dn`, anulowana `--am`, nieznany `--ln-2`). Style dla klas, których jeszcze nie ma w main, nic nie zmieniają. Zmiana tylko w `web/css/remote-workers.css`.

## Konto, role i strona „Konta i role” (#692)

Przy włączonych rolach serwer wpisuje do `<html>` atrybuty `data-arena-role` i `data-arena-user`. Panel używa ich tylko do pokazania właściwych elementów; o dostępie zawsze decyduje serwer. Element z `data-min-role="OPERATOR"` lub `"ADMIN"` znika dla niższej roli, a z `data-owner-only` dla każdego poza kontem `arena` (reguły w `navigation.css`). Bez tych atrybutów, czyli przy jednym koncie V1, panel wygląda jak dotąd.

| Rola | Co widzi |
| --- | --- |
| Obserwator | Partie, turnieje, rankingi, nazwy modeli. Bez sterowania, Workerów i narzędzi modeli. |
| Operator | To samo oraz start i zatrzymanie turnieju, Workery, graf, zakładka „Audyty” i własne żądania uprawnień. |
| Administrator | Wszystko, w tym konta. |

Ustawienia mają sekcję „Konto i dostęp” z loginem i rolą. Admin przechodzi z niej na stronę `/users` (`users.html`, `web/js/web-accounts.js`): lista kont, dodanie konta, zmiana roli, nowe hasło, zakończenie sesji, wyłączenie i włączenie konta oraz 50 ostatnich zmian. Każda zmiana wymaga wpisania własnego hasła. Hasła są tylko w polach otwartego okna i znikają razem z nim.

`csrf-client.js` nie wysyła odczytów, na które rola nie pozwala: odpowiada lokalnie 403, żeby odświeżanie ukrytych sekcji nie pytało serwera co sekundę. Listy są porównywane z `arena_route_policy.py` w `tests/test_web_accounts.py`. Pełną ścieżkę trzech ról w przeglądarce sprawdza `tests/e2e/web-accounts.cjs`.

Odpowiedź 401 z tras `/api/admin/` nie przenosi już na stronę logowania, bo oznacza też źle wpisane hasło potwierdzające; formularz sam pokazuje komunikat.

## Klient CSRF dla RBAC V2 (#692)

`web/js/csrf-client.js` (ładowany przed pozostałymi skryptami na `index.html` i `remote_workers.html`) zapamiętuje w `localStorage` token CSRF zwrócony przy logowaniu V2 (`login.html`) i dodaje nagłówek `X-CSRF-Token` wyłącznie do mutacji (POST itp.) na ten sam origin; GET i obce originy go nie dostają, a po wylogowaniu token jest usuwany. Przy V1 serwer nie zwraca tokenu, więc moduł nic nie zmienia. Token jest wspólny dla wszystkich kart, tak jak cookie sesji (#907).

## Nagłówek, przełącznik motywu i dolny pasek nawigacji (#750)

Drugi etap EPIC #756. Nagłówek panelu ma znak marki (skoczek ♞ w zaokrąglonym kwadracie w kolorze akcentu, `.brand-mark`, ukryty dla czytników ekranu) obok niezmienionego tytułu `♟ Local AI Chess Arena`, a w `.top-actions` stan modelu, przycisk `#theme-toggle` i „Wyloguj”. Przycisk motywu przełącza po kolei: systemowy → jasny → ciemny → systemowy; podpis („Motyw: systemowy/jasny/ciemny”) i `aria-label` mówią, jaki tryb jest teraz i na jaki zmieni. Obsługuje go `web/js/theme.js` (każdy element z atrybutem `data-theme-toggle`), więc nie doszedł żaden nowy plik ani wpis na liście zasobów.

Główna nawigacja `#arena-nav` to na komputerze płaskie zakładki z podkreśleniem aktywnej w kolorze akcentu. W orientacji pionowej i do 760 px szerokości (ten sam próg co reszta panelu) staje się dolnym paskiem zakładek przypiętym do dołu ekranu (sześć pozycji z ikoną nad podpisem, każda co najmniej 44 px wysokości, odstęp na `safe-area-inset-bottom`), jak w aplikacji Worker. Strona dostaje dolny margines i `scroll-padding-bottom`, żeby pasek nie zasłaniał treści ani elementu z fokusem. W trybie kiosku pasek jest ukryty jak dotąd. Test `panel-touch-targets.cjs` nie liczy jako kolizji treści przewijanej pod przypiętym paskiem; kolizje między pozycjami paska i między elementami strony są dalej sprawdzane.

## Dodawanie workera i token (Admin)

Strona Workery pokazuje roli Admin kartę „Dodaj workera i wygeneruj token” (moduł `worker-credential-admin.js`). Identyfikator pochodzi z aplikacji Worker (pole „Identyfikator Workera”, generowane przez aplikację i edytowalne tam); w panelu wkleja się go dwukrotnie. Formularz wymaga identyfikatora (8–96 znaków `A-Za-z0-9_-`), jego powtórzenia, ważności (7, 30 lub 90 dni) i hasła zalogowanego konta (potwierdzenie). Wysyła `POST /api/admin/worker-credentials/create` z nagłówkiem CSRF; token wraca jednokrotnie w odpowiedzi 201, jest tylko w DOM (nie w storage ani adresie) i znika po „Gotowe”. Operator i Viewer karty nie widzą. Cofnięcie i rotacja tokenu nadal nie istnieją w panelu. Serwer wymaga `ARENA_WORKER_CREDENTIAL_ADMIN=1`, inaczej zwraca 503 `disabled`.

Strona Workery pokazuje roli Admin kartę „Dodaj workera i wygeneruj token” (moduł `worker-credential-admin.js`). Formularz wymaga identyfikatora (8–96 znaków `A-Za-z0-9_-`), jego powtórzenia, ważności (7, 30 lub 90 dni) i hasła zalogowanego konta (potwierdzenie). Wysyła `POST /api/admin/worker-credentials/create` z nagłówkiem CSRF; token wraca jednokrotnie w odpowiedzi 201, jest tylko w DOM (nie w storage ani adresie) i znika po „Gotowe”. Operator i Viewer karty nie widzą. Cofnięcie i rotacja tokenu nadal nie istnieją w panelu. Serwer wymaga `ARENA_WORKER_CREDENTIAL_ADMIN=1`, inaczej zwraca 503 `disabled`.

Druga karta Admina, „Zezwól na aktualizację teraz” (ten sam moduł), wymaga identyfikatora workera, jego powtórzenia i hasła. Wysyła `POST /api/admin/worker-update-window/open` i po sukcesie odlicza 30 sekund, w których w aplikacji Worker trzeba dotknąć „Zainstaluj aktualizację”. Błąd `not_idle` oznacza zadanie, rezerwację lub inny nierozliczony stan. Serwer wymaga `ARENA_WORKER_UPDATE_WINDOW_ADMIN=1`.

Karta Admina „Zwolnij rezerwację pobierania modelu” (#830) wymaga identyfikatora workera i jego powtórzenia. Wysyła `POST /api/admin/worker-preparation/release`. Służy tylko wtedy, gdy telefon zaczął pobierać model GGUF i nie zgłosił końca, a rezerwacja (15 minut) wygasła. Komunikaty: „Rezerwacja jeszcze trwa”, „Ten worker nie ma rezerwacji pobierania” i konflikt z innym otwartym stanem.

Karta Admina ma opcjonalne pole „Nazwa wyświetlana” (zapisywane po utworzeniu tokenu) i formularz „Zmień nazwę wyświetlaną workera”; strona Workery pokazuje nazwę w nagłówku karty (identyfikator w podpowiedzi), a bez nazwy identyfikator jak dotąd.

Admin ma też formularz „Ukryj workera na liście” (identyfikator i przyciski „Ukryj” oraz „Pokaż ponownie”) i listę ukrytych id; ukrycie usuwa workera tylko z widoku, bez kasowania czegokolwiek.

Pod formularzem nazwy Admin ma formularz „Wygeneruj nowy token dla istniejącego workera” (#691, rotacja): identyfikator, jego powtórzenie, ważność i hasło. Wysyła `POST /api/admin/worker-credentials/rotate`, pokazuje nowy token raz (tylko w DOM, nigdy w pamięci przeglądarki ani adresie), a poprzedni token przestaje działać od razu. Bez flagi serwera pokazuje komunikat o wyłączonej funkcji.

Od [#914](https://github.com/MarVinPL/ai-chess-arena/issues/914) akcje dotyczące jednego Workera (nazwa, zgoda na aktualizację, potwierdzenie bezczynności, zwolnienie rezerwacji, nowy token, ukrycie) nie są już osobnymi formularzami u góry strony. Admin rozwija je, dotykając statusu na karcie Workera (np. „Niegotowy ▾”), i otwiera w oknie dialogowym, z wpisanym identyfikatorem; zamknięcie okna usuwa token i hasło z DOM. U góry zostaje dodawanie Workera i lista ukrytych z przyciskiem „Pokaż ponownie”. Trasy, role i potwierdzenie hasłem się nie zmieniły. Token CSRF panel trzyma w `localStorage`, nie w `sessionStorage` ([#907](https://github.com/MarVinPL/ai-chess-arena/issues/907)): ciasteczko sesji działa we wszystkich kartach, więc nowa karta bez tokenu dostawała 403 na każdym POST, także przy wylogowaniu. „Wyloguj” w V2 nie wymaga tokenu CSRF, tylko dokładnego Origin: unieważnia sesję i usuwa ciasteczko także w przeglądarce, która token zgubiła. Raport z kodem wersji powyżej 2000000 panel pokazuje jako „Aplikacja testowa” i nie porównuje z wydaniami ([#913](https://github.com/MarVinPL/ai-chess-arena/issues/913)).

Każda karta urządzenia na stronie Workery ma sekcję „Historia aktualizacji” (#375) z odczytu `GET /api/remote-workers/update-history`: do pięciu ostatnich operacji z czasem, versionCode (poprzedni → docelowy), stanem i ostatnią fazą (z przyczyną błędu lub anulowania) oraz oznaczeniem „brak części zdarzeń”, gdy operacja ma lukę. „Zainstalowano” oznacza wyłącznie potwierdzenie po restarcie z obserwacją Package Manager. Gdy historii brak, karta mówi, że aplikacja wysyła ją od wersji 0.1.6. Błąd odczytu historii nie blokuje reszty karty.

Pole „Stan aktualności” (#375) porównuje zgłoszony kod wersji APK z najnowszym zweryfikowanym wydaniem w kanale wybranym przez Workera, odczytanym z feedu `GET /api/android-worker/release-candidates/v1` (ten sam, z którego korzysta aplikacja; kanał Pre-release porównywany tylko z wydaniami Pre-release). Wynik to „Aktualna” albo „Dostępna nowsza wersja” z nazwą i kodem wydania; nieświeży raport jest oznaczony. Brak zweryfikowanego feedu (wyłączony, wygasły lub błąd), brak raportu, kanału albo kodu z Package Managera daje „Nieznany” z powodem, nigdy „Aktualna”. Stan jest tylko informacją (atrybut `data-release-status` karty: `current`, `outdated`, `stale`, `unknown`) i nie uruchamia ani nie autoryzuje instalacji. Worker desktopowy (Windows, Linux, #822) zgłasza wersję tylko jako deklarację bez kodu APK: karta pokazuje wersję i kanał, a stan to „Nieznany: wersja zgłoszona przez aplikację, bez kodu APK do porównania”.

## Widok „Na żywo” w stylu „Nocna arena” (#751)

Trzeci etap EPIC #756, wygląd (`web/css/board-redesign.css`) i responsywna kolejność DOM (`web/js/navigation.js`). Pusty komunikat ligi `#league-message` nie zostawia już odstępu pod nawigacją (nadal jest regionem `role="status"`). Kafelki statystyk mają ramkę, podpisy wersalikami i liczby czcionką o stałej szerokości (JetBrains Mono, cyfry tabelaryczne), tak samo zapis ruchów i liczniki bierek. Paski graczy używają czcionki nagłówków. Przycisk „Stop” przy najechaniu wypełnia się kolorem błędu. Do 480 px szerokości nagłówek mieści stan modelu, przełącznik motywu i „Wyloguj” w jednym wierszu: podpis przełącznika jest wtedy ukryty wizualnie, ale zostaje `aria-label`. ID i kontrolki zachowane; komunikat ligi ma jawne `role="status"`. Mobilnie stan partii wraz z Multi-board/Kiosk oraz liczniki turnieju znajdują się pod białym paskiem gracza; źródła statusu, STOP i API pozostają bez zmian.

## Turnieje i ranking Elo w stylu „Nocna arena” (#752)

Czwarty etap EPIC #756, tylko wygląd (`web/css/arena.css`, sekcja #752). Kontenery list `.moves` w widokach Turnieje, Modele i Historia (w tym rankingi) używają czcionki tekstu zamiast stałej szerokości. Widok Na żywo zachowuje wcześniejszy rozmiar i interlinię list, w tym zasobów Workerów, aby nie wprowadzać niedostępnego przewijania. JetBrains Mono pozostaje m.in. dla zapisu szachowego i odpowiedzi modelu (`#moves`, `#live-fen`, `#live-legal`, `#live-response`, `#live-events`). Nagłówki tabel rankingu są wersalikami w kolorze pomocniczym, liczby w tabelach mają cyfry tabelaryczne, a wiersz pod kursorem jest podświetlony. Karta postępu wykonania ma ramkę z tokenu zamiast koloru tekstu, panele są płaskie (bez cienia), a podpis „Awans do draftu” jest wyrównany z polami. ID, role i JS bez zmian.

Druga część #752 uzupełnia brakujący zakres z makiety:

- **Filtr statusu turniejów.** Nad `#tournament-list` stoi grupa `#tournament-status-filter` (rola `group`) z przyciskami-chipami `aria-pressed`: Wszystkie, W toku (`running`), Zaplanowane (`planned`), Zakończone (`completed`) i Przerwane (`stopped` + `failed`), każdy z licznikiem. `applyTournamentFilter` w `arena.js` tylko ukrywa karty atrybutem `hidden`; nie przebudowuje ich, więc przyciski, diagnostyka i fokus zostają nienaruszone. `#tournament-filter-summary` (rola `status`) mówi, ile turniejów pokazano, albo że dla wybranego statusu nie ma żadnego. Wybór nie jest zapisywany i nie zmienia żadnego zapytania API.
- **Ranking Elo.** `renderEloRanking` zastępuje prostą tabelę w `#pure-ranking` i `#engine-ranking`. Nad tabelą są trzy kafelki: lider (pierwszy wiersz), największy wzrost od startu oraz udział remisów w lidze (suma partii i remisów z tabeli podzielona przez 2, bo każda partia liczy się u obu graczy). Tabela ma podpis dla czytników, kolumny „#”, Model, Elo, Zmiana, Partie oraz „Wygrane / remisy / porażki” z paskiem proporcji. Pasek i liczby `W / R / P` są ukryte przed czytnikami (`aria-hidden`), a pełny tekst („3 wygrane, 1 remis, 0 porażek”) jest w `.sr-only`; pod tabelą jest legenda kolorów. Zmiana ma strzałkę i znak liczby, więc nie zależy od koloru. Tabela jest w przewijalnym regionie z `tabindex="0"`, aby na wąskim ekranie dało się ją przewinąć klawiaturą.
- **Pole `elo_change` w `/api/league` i `/api/league/engine`.** `league.elo_ratings` zwraca dodatkowo zaokrągloną różnicę między bieżącym Elo a `INITIAL_ELO` (1200). To jedyne źródło kafelka „Największy wzrost” i kolumny Zmiana; ranking, kolejność i pozostałe pola bez zmian. Bez tego pola (np. starszy serwer) panel pokazuje „—”.
- **Historia Elo.** Każda seria na wykresie `elo-history.js` ma oprócz koloru własny wzór linii (`stroke-dasharray`, `SERIES_DASHES`), a legenda pokazuje odcinek linii w tym samym stylu zamiast kwadratu koloru.

## Widok `/graph` w stylu „Nocna arena” (#753)

Piąty etap EPIC #756. Kolory `/graph` pochodzą z tokenów panelu: otwarte węzły `--ok`, blokady `--dn`, krawędzie rodzic → dziecko `--mu`; kolory zamkniętych węzłów i kolejek mają własne wartości dla trybu jasnego i ciemnego. Strona słucha tego samego wyboru motywu co panel (`html[data-theme]` albo ustawienia systemu) i ma własny przycisk `#ag-theme` z atrybutem `data-theme-toggle`. Po zmianie motywu (przycisk lub system) `arena-graph.js` przerysowuje płótno; `theme.js` wysyła w tym celu zdarzenie `arena-theme-change`. Kafelki liczników, grupy filtrów i płótno mają tło i ramki z tokenów zamiast `currentColor`, liczby są w JetBrains Mono, a aktywny układ jest wyróżniony akcentem. CSP strony bez zmian (`font-src 'self'` z #749 wystarcza), model, endpointy i filtry bez zmian.

## Tytuły Issues i PR w `/graph` (#843)

Każdy węzeł ma etykietę `#<numer> <tytuł>` z tłem w kolorze płótna, czytelną w trybie jasnym i ciemnym. „Układ 2D (drzewo)” ma teraz jeden wiersz na węzeł i wcięcie na poziom, dzięki czemu tytuł ma wolne miejsce po prawej stronie węzła także na telefonie; tytuł dłuższy niż płótno kończy się wielokropkiem. W układzie siłowym węzły leżą gęsto, więc tytuł, który zasłoniłby inny węzeł lub etykietę, skraca się do samego `#<numer>` i pojawia się po powiększeniu widoku. Najechanie myszą na węzeł albo jego etykietę pokazuje pełny tytuł w dymku `#ag-tip`. Po wybraniu węzła (kliknięcie lub dotknięcie) panel `#ag-info` pokazuje jego pełny tytuł oraz tytuły wszystkich powiązanych węzłów na liście krawędzi.

Tytuły pochodzą z pliku modelu. Plik zbudowany przed #843 działa bez zmian, ale pokazuje same numery i komunikat „Ten plik modelu nie ma jeszcze tytułów”; tytuły pojawią się po nowym odczycie inventory, przebudowie modelu i skopiowaniu go do katalogu panelu. Na VPS te trzy kroki robi od 22.12.2026 `arena-graph-refresh.timer` (decyzja właściciela), o 05:00 i 17:00 UTC. Test `tests/e2e/arena-graph.cjs` sprawdza etykiety na płótnie, skracanie, dymek, listę powiązań i wrogi tytuł pokazany jako zwykły tekst.

## Ikona karty przeglądarki (#809)

Wszystkie strony panelu (`/`, `/login`, `/graph`, `/remote-workers`) mają w `<head>` odnośniki do ikony karty: `/favicon.ico` (16, 32 i 48 px), `/favicon.svg` i `/apple-touch-icon.png` (180 px, ikona skrótu na ekranie telefonu). Ikona to skoczek na turkusowym tle akcentu „Nocna arena”, ten sam znak co `.brand-mark` w nagłówku. Pliki leżą w `web/icons/`. Ten sam plik `/favicon.svg` jest logo w nagłówku panelu (`img.brand-mark`, wcześniej glif ♞ z fontu) i na stronie logowania (wcześniej glif ♟), a z nagłówka `h1` zniknął osobny glif ♟, więc wszędzie widać jeden znak.

## Analityka modeli w widoku Historii (#834)

W sekcji `#view-history` dodano zwijaną kartę `<details id="model-analytics-panel" class="panel history arena-view-section model-analytics-panel">` obsługiwaną wyłącznie po stronie przeglądarki przez moduły `web/js/model-analytics.js` i `web/css/model-analytics.css`. Karta jest pasywnie zasilana odczytami `GET /api/games` (przez `response.clone()`) bez modyfikacji backendu ani `arena.js`. Po wybraniu modelu z listy `<select id="model-analytics-select">` (cel dotykowy `>= 44px`, brak przepełnienia poziomego na `320px`) prezentuje bilans gry białymi vs czarnymi (W-R-P, wynik `%` i różnicę kolorów `B − C` w punktach procentowych), średnią długość partii w półruchach, odsetek partii rozstrzygniętych vs remisów, responsywny wykres słupkowy SVG rozkładu zakończeń (`checkmate`, `stalemate`, `repetition`, `move_limit`, `illegal_or_timeout`, `other`) oraz do 3 najczęstszych debiutów ECO. Karta używa tokenów z `theme-tokens.css` (kontrast WCAG AA w trybie ciemnym i jasnym) i jest ukrywana w trybie `body.kiosk-mode`.

## Interaktywny inspektor pozycji FEN / UCI (Sandbox) (#833)

W widoku „Na żywo” (`#view-live`) dodano domyślnie zwiniętą sekcję `#fen-sandbox-panel` (`details.fen-sandbox-panel`) obsługiwaną przez czysto klienckie zasoby `web/js/fen-sandbox.js` i `web/css/fen-sandbox.css` (oparte o tokeny `web/css/theme-tokens.css` dla trybu jasnego i ciemnego). Panel udostępnia pole wejściowe dla zapisu FEN lub sekwencji ruchów UCI, cztery presety („Pozycja startowa”, „Obrona Sycylijska”, „Mat szewski”, „Końcówka królowo-pionowa”), przyciski „Analizuj”, „Kopiuj FEN” i „Wyczyść”, podgląd mini-szachownicy 8×8 z opisem dostępności oraz kartę metadanych (znormalizowany FEN, strona na posunięciu, prawa roszady, pole bicia w przelocie, liczniki półruchów i ruchów, liczba bierek, bilans materiału z `ArenaEvalBar` lub lokalnego fallbacku oraz klasyfikacja debiutu ECO z `ArenaEcoOpenings` dla sekwencji UCI). Wszystkie kontrolki zachowują minimalny rozmiar celów dotykowych 44 × 44 px i układ bez przepełnienia poziomego od 320 px, a w trybie Stream / Kiosk (`body.kiosk-mode`) sekcja jest ukryta.

## Opcjonalne syntezowane dźwięki ruchów (#835)

W pasku szybkich akcji pod szachownicą (`#board-shortcuts-bar` w `#view-live`) dodano przycisk przełącznika `#sound-fx-toggle` („Dźwięk: wył.” / „Dźwięk: wł.”, `aria-pressed="false"`, minimalny cel dotykowy `44×44 px`, kolory z `theme-tokens.css`), obsługiwany przez czysto kliencki moduł `web/js/sound-fx.js` i arkusz `web/css/sound-fx.css`. Dźwięki są domyślnie wyciszone (`enabled: false`), stan przełącznika zapisywany jest w `localStorage` pod kluczem `arena_sound_fx_enabled`, a synteza odbywa się wyłącznie lokalnie przez Web Audio API (oscylatory bez zewnętrznych plików audio i bez połączeń sieciowych) w pięciu profilach (`move`, `capture`, `check`, `castle`, `gameEnd`). Przy pierwszym wczytaniu strony oraz powtarzających się migawkach `/api/live` dźwięk nie jest odtwarzany; przy braku wsparcia `AudioContext` moduł wykonuje bezpieczny no-op, a w trybie Kiosk (`body.kiosk-mode`) przycisk pozostaje ukryty.

## Awaryjne potwierdzenie bezczynności workera w `/remote-workers` (#899)

W sekcji administratora na stronie `/remote-workers` (`web/js/worker-credential-admin.js`, `buildConfirmIdle`) dodano formularz „Potwierdź bezczynność workera po restarcie” (`#worker-confirm-idle-form`), który wymaga powtórzenia identyfikatora workera i wysyła `POST /api/admin/worker-recovery/confirm-idle` (komunikaty stanu wyłącznie przez `textContent`, bez `innerHTML`). Służy do ręcznego odblokowania workera w stanie `unknown` po awarii; po czystym restarcie serwera stan wraca automatycznie.

## Sterowanie aplikacją Worker

Akcja „Steruj aplikacją” na karcie Workera (`web/js/worker-commands.js`, tylko Admin) wysyła „Sprawdź połączenie”, „Start”, „Stop po ruchu”, „Aktualizuj aplikację”, „Porównaj”, „Wstrzymaj porównanie”, „Pobierz Qwen4”, „Usuń Qwen4”, „Zmierz szybkość”, „Zatrzymaj pomiar” (ostatni wynik widać w „Szybkość modelu”, a aplikacja musi być na ekranie telefonu), „Włącz pomiary”, „Wyłącz pomiary” albo „Otwórz aplikację” (usunięcie panel potwierdza pytaniem; „Wykonane” przy pobieraniu znaczy, że ruszyło). Polecenie `compare_model` (bez przycisku w panelu; wysyła je Claude skryptem `claude_worker_command.py`) uruchamia porównanie w llama.cpp z wybranym pobranym modelem, w obu aplikacjach, bez zmiany modelu wybranego na telefonie. „Porównaj” bez modelu bierze pierwszy gotowy silnik z niedokończonym zapisem. Pod „Porównanie silników” widać postęp i wyniki przysłane przez telefon (z nazwą modelu, jeśli jest w katalogu Areny), z godziną ostatniego odczytu. „Aktualizuj aplikację” działa w aplikacji testowej, a od następnego wydania po 0.1.22 także w oficjalnej ([opis](workery-android.md#aktualizacja-oficjalnej-aplikacji-z-panelu)): po pobraniu APK instalację trzeba potwierdzić na telefonie, w oknie Androida albo z powiadomienia. Sekcja „Modele na telefonie” pokazuje dopuszczone modele z przyciskiem „Pobierz” albo „Usuń”. „Usuń nieużywane” kasuje po kolei pliki, których nie ma żaden turniej zaplanowany, trwający, zatrzymany ani nieudany, poza ostatnio wybranym modelem telefonu i paczką Qwen4; panel pyta o potwierdzenie, a usuwanie trwa, dopóki okno jest otwarte. Przełącznik „Pozwól Claude’owi wysyłać polecenia” jest domyślnie wyłączony. Okno pokazuje, czy telefon słucha, oraz historię: czeka, odebrane, wykonane, odmowa z powodem albo wygasło. Przyciski są nieaktywne, gdy na telefonie nie włączono „Pozwól sterować z panelu”. Gdy telefon zgłosił wyłączony llama.cpp (#1112), „Modele na telefonie” zaczynają się od informacji, że modele GGUF na nim nie zagrają i gdzie go włączyć; pobranie i usunięcie pliku nadal działa.

Gdy aplikacji nie ma na ekranie, a powiadomienia są skonfigurowane, przy czekającym poleceniu widać „powiadomienie wysłane” albo „powiadomienie nie wyszło”. „Wysłane” oznacza przyjęcie przez Google, nie wyświetlenie na telefonie.

## Strona `/aktualizacje` (#949)

Strona zapasowa do pobrania Workera, gdy aplikacja nie może sama znaleźć nowej wersji. Działa bez logowania. Część „Worker Nord test” z linkiem widzi tylko zalogowany administrator, a inni widzą prośbę o zalogowanie.

## Start turnieju czekający na telefony (#983)

Gdy start blokuje wyłącznie brak gotowego telefonu, „Uruchom turniej” i „Wznów turniej” pytają, czy czekać do 20 minut. Po zgodzie diagnostyka turnieju pokazuje godzinę końca czekania i przycisk „Anuluj czekanie”. Turniej rusza sam, gdy gotowość zgłosi telefon z modelem na ruchu. Drugi Worker może być wtedy uśpiony lub zamknięty, bo jest potrzebny dopiero przy swoim ruchu. Przy innych blokadach panel jak dotąd pokazuje ich powody. Etap „Oczekiwanie na gotowe telefony” oznacza, że serwer czeka na aplikację na telefonie, który ma teraz ruch.

Turniej przerwany restartem serwera rusza sam, gdy telefon z modelem na ruchu zgłosi gotowość (#1020). Do godziny widać etap „Oczekiwanie na gotowe telefony”, a „Anuluj czekanie” w diagnostyce turnieju to przerywa. Turnieju zatrzymanego przyciskiem serwer nie wznawia. Telefon musi mieć włączone „Pozwól sterować z panelu”, inaczej może wymagać naciśnięcia Start w aplikacji.

Ten sam etap widać, gdy telefon zamilknie w trakcie partii (#1040). Partia czeka na niego do godziny i zachowuje ruchy. Jeśli to nie pomoże, turniej jest wstrzymany z komunikatem o telefonie i można nacisnąć „Wznów”.

## Czyj jest ruch (#1049)

W widoku partii zawodnik, na którego ruch czeka Arena, ma podświetloną nazwę i dopisek „teraz ruch”. Gdy partia czeka na gotowy telefon, dopisek brzmi „czeka na telefon”. „Model wykonujący ruch” pokazuje tego samego zawodnika. Stronę wskazuje bieżąca pozycja, więc oznaczenie zmienia się od razu po ruchu.

## Podgląd na żywo pod linkiem (#1047)

Pod tajnym linkiem `/podglad/<turniej>-<kod>` każdy może bez logowania oglądać trwający turniej: szachownicę, ruchy, nazwy modeli i wyniki zakończonych partii. Strzałki i ramki na szachownicy pokazują ostatni ruch białych (turkusowe) i czarnych (pomarańczowe), tak jak w panelu (#1085). Pod szachownicą jest podpis tych dwóch ruchów: zapis, model i kolor bierek. Przy każdym modelu widać, ile zostało mu figur (razem z królem) i pionków, jakie bierki zbił oraz przewagę materiału w punktach (np. „+3”; hetman 9, wieża 5, goniec i skoczek po 3, pionek 1) (#1087). Strona odświeża się sama i nie ma żadnego sterowania. Nagłówek zaczyna się od numeru turnieju (ten sam co w linku), np. „Turniej #10”. Pod nim jest wynik turnieju, po jednej linijce na model. Nazwy modeli są skrócone (np. „Llama 3.2 3B”), chyba że dwa różne modele wyglądałyby wtedy tak samo. Każda zakończona partia ma osobne linijki na białe, czarne, wynik i liczbę półruchów.

Stały link `/podglad/najnowszy-<kod>` (#1070) zawsze pokazuje trwający turniej, a gdy żaden nie trwa, najnowszy. Kto go ma, widzi też wszystkie następne turnieje.

Gdy turniej nie trwa, ten sam link pokazuje „Teraz nie trwa żadna partia” i same wyniki. Otwarta strona sama wraca do szachownicy, gdy turniej ruszy. Link tworzy się na serwerze (rozdział CI/CD), panel nie ma do tego przycisku.
