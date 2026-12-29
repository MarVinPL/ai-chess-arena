# Architektura i komunikacja

## Biblioteki serializacji i zadań asynchronicznych (#434)

Aktualizacja serde_json 1.0.157, serde 1.0.230 oraz pin-project-lite 0.2.19 zachowuje kontrakty komunikacji, autoryzacji i STOP. Rodzina serde deklaruje Rust co najmniej 1.71; lokalna regresja używa Rust 1.100.1. Audyt lockfile nie dowodzi osiągalności wszystkich funkcji wskazanych w advisory, a graf normal/build dla targetu nie zastępuje natywnej kwalifikacji platformy.

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Podział odpowiedzialności

Worker jest aplikacją wykonawczą Tauri/Rust z GUI. Koordynator przydziela zadanie, przechowuje stan rozgrywki i zatwierdza wynik. Zadanie przekazuje tożsamość modelu, pozycję i limity inferencji; Worker proponuje ruch UCI, nie zapisuje samodzielnie autorytatywnego stanu partii. Wersje manifestów znajdują się w [rozdziale nadrzędnym](workery.md#aplikacja-i-kontrakt).

## Parowanie i poświadczenia

PairingRegistry obsługuje jednorazowe kody, jawne zatwierdzenie administratora, wygasające poświadczenia i odwołanie. Wywołanie approve wymaga wcześniejszej autoryzacji serwerowej. WorkerSessions wiąże sesję z zadaniami; testy obejmują powtórzenie przydziału, odwołanie sesji i nieuprawniony wynik. Wygaśnięcie nie dowodzi bezczynności. Regresje Tauri obejmują brak trwałego zapisu tokenu w plaintext przez onboarding i brak eksportu sekretu przez natywny magazyn.


Istniejące IPC stanu tokenu zachowuje saved/missing/unavailable; wynik bool nie jest dowodem braku wpisu. Androidowy, bezargumentowy CredentialDiagnosticV1 (#465) przekazuje odrębny, zamknięty kod historycznej obserwacji, maksymalnie 512 B kanonicznego JSON. Brak dowodu lub nieobsługiwana komenda oznacza UNKNOWN. Nie przekazuje tokenu, identyfikatorów powiązania ani danych dzienników; nie stanowi uprawnienia do rejestracji, transmisji, przydziału lub odzyskania. Zobacz [diagnostykę Android](workery-android.md#pasywna-diagnostyka-poświadczeń-465). Wskazanie GUI jest czyszczone przy zmianach rewizji oraz zakończeniu istniejących operacji poświadczeń, niezależnie od kolejności odpowiedzi IPC.

## Zasady przydziału

Protokół akceptuje określone pola i weryfikuje korelację wyniku oraz legalność UCI. Szczegóły wersji i limitu: [API](api.md). Odczyt gotowości nie jest przydziałem; właściwy przydział wymaga ponownej walidacji transakcyjnej. Zobacz [inferencję](workery-inferencja.md), [telemetrię](workery-telemetria.md) i [odzyskiwanie](workery-recovery.md).

Źródła kodu i testów (main): [remote_worker_protocol.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_protocol.py), [remote_worker_pairing.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_pairing.py), [remote_worker_sessions.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_sessions.py), [remote_worker_inference_delivery.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_inference_delivery.py), [remote_worker_gui/src-tauri/src/credential_vault.rs](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/src/credential_vault.rs), [tests/test_remote_worker_pairing.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_pairing.py), [tests/test_remote_worker_sessions.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_sessions.py), [tests/test_remote_worker_tauri.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_tauri.py).

## Granice zaufania nadzorowanego zadania (#291)

Przydział v4 może zostać trwale powiązany przez Arenę z konkretnym poprzednikiem checkpointu. Worker i niezależny obserwator mają odrębne granice zaufania; token Workera nie zastępuje podpisu obserwatora ani nie jest przekazywany do izolowanego executora. Nierozliczone przekazanie blokuje zwykłą zmianę poświadczeń i kolejną lokalną operację. Uwierzytelniony odczyt statusu dokładnej dzierżawy nie zatwierdza ruchu, nie zwalnia dzierżawy Areny i nie stanowi zgody na instalację. Zobacz [API](api.md#nadzorowana-inferencja-android-v4) i [recovery](workery-recovery.md#nadzorowany-stop-i-recovery-291).

Od #828 dostawca ruchów Areny (`ArenaPhonePoolProvider`) najpierw szuka telefonu, który zgłosił gotowość z protokołem 4 (natywny llama.cpp, #295), i wysyła mu zadanie v4 z `variant` oraz `lease_token` generowanym w transakcji `assign_from_arena`. Wynik musi mieć wersję 2 i ten sam `lease_token`. Telefony z protokołem 2/3 dostają zadania v2/v3 jak dotąd. Po przydziale nie ma przełączenia na inny telefon ani inną ścieżkę. Granie na telefonie nadal wymaga `ARENA_PHONE_INFERENCE_ENABLED=1`. Od #869 zawodnik z `runtime = nord` dostaje wyłącznie zadania v5 (`engine_id = nord`) i tylko od telefonu, który zgłosił gotowość v5 z silnikiem nord; bez `ARENA_NORD_DISPATCH_ENABLED=1` takiego zadania nie ma. Zawodnik llama.cpp nigdy nie trafia na telefon nord i odwrotnie.

## Granica koordynatora HTTP (#314)

`worker_backend.py` konsumuje 26 znanych operacji maszynowych i osobną operację podpisanego obserwatora STOP. Korzysta z dotychczasowego Handlera, parsera, limitera i autorytatywnej bazy oraz stanu koordynatora. Wspólne moduły domenowe nie są przenoszone do pakietów wykonawczych. Odmienne flagi Phone API, obserwatora, inferencji i informacyjnego feedu wydań pozostają niezależne. Refaktoryzacja #314 nie zmieniała klienta Android. #396 dodaje natywny transport telemetrii bez rozszerzenia izolowanych pakietów runtime.

### Powiązanie zgody z poświadczeniem

Transport #396 używa generacji CredentialVault razem z kanonicznym origin i Worker ID. Rzeczywista wymiana lub odwołanie tokenu zamyka aktywną epokę zgody w tej samej transakcji SQLite. Ponowna rejestracja identycznego tokenu zachowuje generację; nowa generacja nie przenosi lokalnej zgody. Brak zgodności nie zmienia gotowości, przydziałów ani recovery STOP. Zobacz [telemetrię](workery-telemetria.md#transport-i-zgoda-396).

## Lokalny kontrakt snapshotu runtime (#394)

Diagnostyka Androida rozszerza istniejące IPC, bez nowej trasy maszynowej i bez ingerencji w CredentialVault. Identyfikator sesji jest lokalny i losowy; gotowość koordynatora pozostaje nieznana w tym odczycie. Transport dowodów do Areny wymaga odrębnego uzgodnienia wersjonowanego kontraktu i zgody.

## Kontrakt lokalnych preferencji Android (#398)

Natywne IPC zwraca wersję, rewizję, żądane preferencje i jawne enforcement=not_verified/background_supported=false. Nie ma zdalnej zmiany ustawień, nie jest to potwierdzenie zastosowania limitów przez wykonawcę. Desktop zwraca brak obsługi; istniejąca ścieżka UI jest nietknięta do etapu B.

## Status preferencji w panelu (#398)

Edytor Android działa offline i pokazuje zapisany stan oraz niezweryfikowany applied. Zmiana preferencji nie modyfikuje zadań, autoryzacji ani egzekwowania #295. Dotychczasowe poglądowe suwaki pozostają wyłącznie w widoku innych platform.

## Natywne bramki zasobów (#295, etap A)

Zapisane limity #398 są konsumowane przez bramkę przygotowania, cache i natywnego wykonania. Niezależne źródła bezpieczeństwa nie wymagają zgody na raportowanie. Nie ma jeszcze pozytywnej autoryzacji pamięci ani applied revision; pozostają kolejne etapy. Istniejące kontrakty admission, rezerwacji i STOP/ACK są nadrzędne.

## Budżet pamięci przed wykonaniem (#295, etap B)

Dostępny jest częściowy odczyt payloadów z istniejącego zweryfikowanego pliku. Zawsze pozostaje unknown jako pełna estymacja szczytu RAM; pozytywna autoryzacja wymagałaby oddzielnych wiarygodnych dowodów kosztów. Natywne wykonanie i benchmark nadal odmawiane, bez zmiany legacy lub koordynatora.

## Autoryzacja transakcyjna G3A (#467)

G3A (#467): zachowano rozdzielenie zaufanych wywołań wewnętrznych od transportu sieciowego, aktualne sprawdzenie uprawnień i idempotencję receipt. Synchronizacja B7 nie rozszerza zakresu G3A ani nie zmienia produkcji.

## Wybór wydania i potwierdzenia (#463)

Przypięty wybór Androida ma opcjonalne candidate_details z version_code i size_bytes. Desktop nie dostaje tych danych ani możliwości instalacji APK przez natywne IPC Android. Ręczne odczytanie opisu i osobne potwierdzenia operacji nie zmieniają startup-only 24h na kanał ani polityki dystrybucji.

## Tożsamość jednej instalacji (#463, 4B2)

Dowód STOP i potwierdzenie B1 nie są zgodą instalacji ani wznowienia. Wyłączony wariant interrupted zachowuje jeden natywny wybór wydania i ścieżkę instalacji obu kanałów, nie ujawnia sekretów WebView i nie rozszerza gotowości desktop. Istniejące dzienniki idle pozostają zgodne bajtowo.

## Spójne dowody rekoncyliacji (#463, B3.1A)

Istniejąca ścieżka release wymaga niezmienionego PendingHold/PendingInstall, zgodności powiązania i generacji oraz ponownego spójnego odczytu dowodów bezpośrednio przed żądaniem. Trwały intent czyszczenia i idempotentne potwierdzenie serwera pozostają bez zmian. Nie dodano drugiego magazynu, nowej komendy instalacyjnej ani wznowienia; utrata odpowiedzi nie uprawnia do ponownej instalacji.

## Trwały zamiar sesji i recovery pre-commit (#463, B3.1B)

Nowy zapis PendingInstall wiąże cały dokładny hold wraz z zamiarem sesji również dla idle. Historyczny format bez nowych pól pozostaje identyczny. Zapis cancel_before_commit powstaje wyłącznie z trwałego nowego zamiaru i potwierdzonego braku zwykłego PendingInstall; nie autoryzuje zapisu APK ani commit. Po anulowaniu lub braku sesji i zgodnym niezmienionym stanie bazowym, istniejący update-release oraz durable release intent rozliczają tę samą rezerwację. Nie dodano magazynu, trasy HTTP ani zmiany CredentialVault.

## Rezerwacja, której serwer nigdy nie przyjął (#464)

Aplikacja zapisuje token rezerwacji, zanim wyśle prośbę do Areny. Gdy Arena odmówi albo prośba nie dotrze, telefon ma zapis bez odpowiednika na serwerze. Uwierzytelnione `update-release` z takim tokenem kończy się powodzeniem, jeśli Worker nie ma żadnej innej rezerwacji: serwer trwale wycofuje token (spóźniona prośba dostanie odmowę) i nie zmienia stanu Workera. Rezerwacja założona innym tokenem nadal daje odmowę. Telefon wywołuje zwolnienie dopiero po sprawdzeniu, że Android nie ma otwartej sesji instalacji.

## Dowody na potrzeby rekomendacji (#400)

Odczyt telemetrii dla polityki rekomendacji v2 wiąże pomiary bieżącej epoki zgody z aktualnym poświadczeniem i Worker ID, w tej samej transakcji odczytowej co pozostałe dowody koordynatora. Wygaśnięcie poświadczenia ogranicza ważność rekomendacji. Zgoda na pomiary nie jest dowodem gotowości ani zezwoleniem na przydział. Warstwa rekomendacji nie zastępuje walidacji `check_assignment` i nie tworzy rezerwacji; pozostałe dostępne dowody koordynatora są odczytywane w adapterze #400.

## Wspólny odczyt gotowości (#400)

Warstwa rekomendacji wywołuje istniejące `check_assignment` na tej samej transakcji, bez tworzenia instancji magazynów inicjalizujących schemat. Aktualna gotowość ogranicza deadline rekomendacji do końca okna 30 s; wymagana jest liveness związana z bieżącym poświadczeniem, nie sam heartbeat. Zgłoszenie digestu nie jest dowodem weryfikacji pliku. Zablokowany Worker nie otrzymuje rankingu nawet przy zgodnej syntetycznej ocenie zasobów; brak dowodów pełnej konfiguracji pozostaje niepotwierdzony.

## Przypięcia wspólnej aplikacji Worker (#508)

Manifest npm przypina @tauri-apps/cli do 2.13.1; Cargo.toml przypina tauri 2.13.1 i tauri-build 2.8.1. Odpowiadające lockfile są wersjonowaną częścią kandydata źródłowego dla wspólnego GUI i kodu Rust. Nie jest to zmiana kontraktu komunikacji, parowania, przydziału, tożsamości sesji lub STOP. Izolowana transformacja modułu Android nie modyfikuje rejestru Cargo ani jego cache. Rzeczywiste rozwiązywanie grafu i zgodność platformowa wymagają odbioru odpowiedniego builda; sam lockfile nie potwierdza działającego Workera.

## Obserwacyjna gotowość i karty telemetrii (#649)

Rozszerzona projekcja w `remote_worker_registry.py` agreguje w jednej transakcji odczytowej bieżące sygnały poświadczeń, obecności, stanu `worker_job_safety`, blokad operacyjnych, rozwiązanego modelu i ostatnich wpisów `worker_task_metrics`. Pola są opcjonalne i bezpiecznie pomijają brakujące tabele oraz nieobecne metryki, dzięki czemu panel działa spójnie niezależnie od etapu konfiguracji Workera.

## Wspólny cykl przydziału z admission V3 (#638)

Koordynator pozostaje jedynym właścicielem przydziału i checkpointu. Wewnętrzny selektor admission nie pochodzi z wiadomości Workera; dowód zapisany wraz z przydziałem jest sprawdzany przed ponownym wydaniem zadania i przed finalizacją. Brak lub konflikt dowodu blokuje te operacje, bez zmiany niezależnych ścieżek STOP i rejestracji już dostarczonego wyniku. Historia J2 służy wyłącznie do odczytu i audytu; nie jest nową authority ani lease. Dotychczasowe rezerwacje, maintenance, pause/resume i fencing pozostają obowiązujące.

## Sprzątanie i fail-closed w smoke teście FEN (#664)

Zadania diagnostyczne `smoke_*` w `remote_worker_smoke_test.py` przechodzą przez standardową walidację protokołu (`validate_job` / `validate_result`) oraz atomowy przydział `WorkerInferenceDelivery.assign_from_arena`. Po odebraniu ruchu lub przekroczeniu ograniczonego czasu oczekiwania (`0.5–15.0 s`) koordynator usuwa wyłącznie własne rekordy `worker_inference_assignments` i `worker_inference_results` dla tego `job_id`, przywracając `idle_confirmed` wyłącznie przy braku aktywnych barier (`update_hold`, `pause`, `resume`, `maintenance_hold`, `journal_init_fence`, `resource_reservation`); w razie wykrycia bariery bezpiecznie pozostawia stan `unknown`.


### Ograniczenie wykonawcze #638 — SECURITY HOLD

Opis wykonawczego smoke testu FEN powyżej dokumentuje historyczny kontrakt #664, nie aktywną funkcjonalność w kandydacie #638. Po walidacji wejścia funkcja `run_fen_smoke_test` bezwarunkowo odmawia wykonania (HTTP 409 `unavailable`), przed inicjalizacją delivery, przydziałem, rezerwacją lub sprzątaniem. Odczytowa diagnostyka gotowości pozostaje dostępna; brak nowej authority, automatycznego zwolnienia dzierżawy lub zmiany J2/STOP. Przywrócenie wykonania wymaga osobnego odbioru dokładnego selektora admission i niezależnej terminalności.

## Administracyjne tworzenie poświadczeń Workera — warstwa danych (#691)

`WorkerTokenStore.create_new` w `remote_worker_tokens.py` tworzy token wyłącznie dla identyfikatora Workera bez żadnego śladu w bazie: zwykły `INSERT` bez `UPSERT`, odmowa gdy istnieje wiersz w `worker_tokens` (także wygasły lub cofnięty) albo w jakiejkolwiek tabeli z kolumną `worker_id`, a brak tabeli `worker_tokens` lub nieczytelny schemat kończy się odmową (fail-closed). Potwierdzenie operacji (`operation_id`, aktor, parametry bez sekretów) jest zapisywane w tej samej transakcji co token, więc powtórzenie tej samej operacji zwraca historyczny wpis bez drugiego sekretu, a inne parametry dla tego samego `operation_id` kończą się konfliktem. Tabela potwierdzeń powstaje przy pierwszym wywołaniu, a ich liczba jest ograniczona do 10000. Funkcja nie jest podpięta do serwera ani panelu: autoryzacja Admin, step-up i CSRF należą do #692, a odwołanie i rotacja pozostają wstrzymane (HOLD).

## Polityka aktualizacji desktop (#724)

Moduł `desktop_update_policy.rs` jest wspólną, czystą polityką dla aktualizacji desktopowych: tylko stabilne `X.Y.Z` wyższe od zainstalowanej, tylko zasób NSIS wydania `worker-windows-vX.Y.Z` w tym repozytorium, poprawny format podpisu minisign i ograniczone notatki. Do interfejsu trafia tylko wersja i notatki, bez URL i podpisu. Uprawnienia okna pozostają `core:default`, więc komendy JavaScript samej wtyczki są niedostępne. Android nadal używa własnej ścieżki APK. Klucz publiczny właściciela (ID `FF40658E0BC01354`) jest w `tauri.conf.json`, a test Rust sprawdza, że ta konfiguracja daje stan `Configured`.

Etap 3: funkcja `install_matches_consent` wymaga, by przy ponownym sprawdzeniu tuż przed pobraniem wtyczka zaoferowała dokładnie tę wersję, którą użytkownik kliknął; inaczej instalacja jest odrzucana. Limit rozmiaru instalatora to 256 MiB. Android nie używa tej komendy.

## Zezwolenie Admina na aktualizację (#473)

Telefon bez zadań nie dostaje od Areny świeżego `idle_confirmed`, więc przycisk „Zainstaluj aktualizację” odmawia („Najpierw bezpiecznie przerwij zadanie Workera”). Admin może w panelu Workery użyć karty „Zezwól na aktualizację teraz”: Arena przez 30 sekund potwierdza bezczynność tak samo jak po zakończonym zadaniu. Działa to także dla Workerów, które już są na telefonach (np. 0.1.5), bo zmiana jest tylko po stronie serwera. Szczegóły i granice: [Bezpieczeństwo](bezpieczenstwo.md).

## Raport wersji aplikacji (#375, #822)

Po udanym sprawdzeniu połączenia Worker wysyła `POST /api/remote-workers/version-report` z wersją aplikacji i wybranym kanałem. Android dodaje kod wersji APK odczytany z Package Managera (`evidence_kind: package_manager`). Worker desktopowy (Windows, Linux) nie ma Package Managera, więc wysyła tylko zadeklarowaną wersję (`evidence_kind: declared`, bez kodu APK i bez wersji protokołu telefonu). Panel pokazuje wtedy wersję i kanał, a „Stan aktualności” zostaje „Nieznany”, bo porównanie dotyczy tylko wydań APK. Raport jest informacyjny i nie potwierdza instalacji.

## Historia operacji aktualizacji (#375)

Worker raportuje przebieg jednej operacji aktualizacji APK jako ciąg zdarzeń `WorkerUpdateEvent` powiązanych stabilnym `operation_id`. Arena przechowuje je w tej samej SQLite co raporty wersji, z retencją 90 dni liczoną od odbioru. Fazy w obrębie operacji muszą rosnąć, a znane pola tożsamości (poprzedni i docelowy versionCode, `release_identity`, kanał) nie mogą się zmienić. Powtórzenie zdarzenia jest idempotentne i nie odświeża stanu. Sukces oznacza wyłącznie `confirmed_after_restart` z obserwacją Package Manager docelowego versionCode; `install_submitted` to nadal operacja w toku. Brak zdarzeń przez 24 godziny daje stan `unknown`, a pominięte fazy są oznaczane jako `gap`. Historia jest obserwacyjna: nie autoryzuje instalacji, nie zwalnia hold, nie wznawia zadania i nie zastępuje PendingHold/PendingInstall. Szczegóły kontraktu: [API](api.md).

Etap natywny (Android): Worker wysyła zdarzenia `download_started`, `downloaded` (albo `failed`/`download_error`), `verified` (albo `failed`/`signature_mismatch`), po zatwierdzeniu sesji instalatora `awaiting_consent` i `install_submitted`, a po restarcie i zwolnieniu blokady koordynatora `confirmed_after_restart` (z obserwacją Package Manager) albo `cancelled`. `operation_id` to natywny losowy identyfikator wyboru wydania, użyty też jako korelacja zamiaru sesji przy pierwszej próbie instalacji, więc potwierdzenie po restarcie trafia do tej samej operacji; ponowna próba tego samego wyboru dostaje nową losową korelację. Wysyłanie odbywa się w jednej kolejce w tle, bez ponawiania: utracone zdarzenie jest luką (`gap`), nigdy błędem aktualizacji. Dziennik legacy bez zamiaru sesji (np. instalacja wykonana przez 0.1.5) nie ma identyfikatora operacji i nie wysyła potwierdzenia. Trwałe ponawianie i prezentacja w panelu to kolejne etapy #375.

## Wygląd GUI „Nocna arena” (#754)

Część EPIC #756. Wspólne GUI Workera (`remote_worker_gui/public/index.html`, Android, Windows, Linux) używa tych samych tokenów kolorów co panel (#749): `--bg`, `--s1`–`--s3`, `--ln*`, `--tx*`, `--mu`, akcent `--ac*`, `--am*`, `--dn*`, `--ok`. Tryb ciemny jest domyślny, jasny włącza się według ustawień systemu (`prefers-color-scheme`). Kolory szachownicy podglądu zadania się nie zmieniły. Fonty Inter i Space Grotesk (SIL OFL 1.1, pliki licencji `OFL-*.txt`) leżą w `remote_worker_gui/public/fonts/` i są pakowane z aplikacją; CSP okna (`default-src 'self'`) zostaje bez zmian, a GUI nie łączy się z żadnym hostem fontów.

Nagłówek ma znak skoczka ♞ w kwadracie akcentu, wersję (`#version`) i stan połączenia (`#status`). Do 680 px szerokości na dole ekranu jest pasek zakładek Połącz, Zadanie, Limity (z „Stanem urządzenia”) i Aktualizacje. Pasek przewija do sekcji i zaznacza tę, która jest na ekranie; żadna sekcja nie jest ukrywana, więc przepływy natywne, które odsłaniają panele (diagnostyka, aktualizator, profil sprzętu), działają jak dotąd. Wszystkie ID pól i przycisków, role i logika JS są bez zmian. Przyciski mają co najmniej 44 px, fokus jest widoczny, a przy `prefers-reduced-motion` przewijanie jest natychmiastowe.

## Ekrany zakładek Workera (#755)

Ciąg dalszy #754, wyłącznie wygląd. „Połącz” pokazuje numerowane kroki (adres, token, zapis i test HTTPS), pola mają 48 px wysokości, a komunikat połączenia jest w ramce w kolorze stanu. Przycisk `#toggleTokenVisibility` („Pokaż”/„Ukryj”, `aria-pressed`) przełącza tylko typ pola `#code`; zapis, magazyn kluczy i bramy czytają wartość jak dotąd, a po zapisaniu, usunięciu tokenu lub odłączeniu pole wraca do ukrytego. „Zadanie” ma szachownicę w ramce, liczby czcionką o stałej szerokości i wyróżniony postęp ruchu. „Aktualizacje” pokazują sprawdzone wydanie jako kartę, potwierdzenie kroku jako ostrzeżenie i opcję awaryjną w ramce. Bramy aktualizatora, STOP i wszystkie ID są bez zmian. Wskaźniki tok/s, temperatury i baterii oraz historia na ekranie dojdą dopiero, gdy aplikacja będzie miała te dane. Atrybut `hidden` zawsze ukrywa element, także gdy inna reguła CSS ustawia mu `display` (#943). Mocniejsze akcenty (nagłówek, krawędzie i tytuły kart, przyciski, pola, numery kroków, pasek zakładek) mają od #1066 kolor logo, a wypełnienia używają tokenów `--fill` i `--fill-tx`, takich samych w obu trybach.

## Nazwa wyświetlana Workera (#691)

Obok technicznego identyfikatora Worker ma opcjonalną nazwę wyświetlaną (do 40 znaków). Ustawia ją Admin w panelu albo sam Worker własnym tokenem przez `POST /internal/remote-worker/label`; token pozostaje jedynym uwierzytelnieniem, nazwa niczego nie autoryzuje. Aplikacja Worker nie wysyła jej jeszcze automatycznie.

## Identyfikator Workera z nazwy urządzenia (#691)

Przy pierwszym uruchomieniu aplikacja generuje identyfikator `android_` + 32 znaki hex. Jeśli WebView udostępnia model urządzenia (`navigator.userAgentData.getHighEntropyValues(['model'])`, minimum 2 znaki alfanumeryczne), ten świeżo wygenerowany identyfikator jest raz zastępowany nazwą w rodzaju `android_pixel8_1a2b3c4d`. Nie dotyczy to identyfikatora zapisanego wcześniej ani edytowanego ręcznie; pole pozostaje edytowalne, a ten sam identyfikator trzeba wkleić w panelu Admina przy tworzeniu tokenu.

Zakładka „Połącz” ma też opcjonalne pole „Nazwa urządzenia” z przyciskiem „Użyj w identyfikatorze”: po kliknięciu pole identyfikatora dostaje `android_<nazwa>_<8 hex>` (nazwa małymi literami, znaki spoza `a-z0-9` zamienione na `_`) i jest zapisywane jak ręczna zmiana. Nic nie zmienia się samoczynnie przy starcie.

## Nowy token dla istniejącego Workera (#691)

Gdy token Workera trzeba wymienić (wygasł, wyciekł lub aplikacja straciła magazyn poświadczeń), Admin w panelu generuje nowy token dla tego samego identyfikatora. Poprzedni token przestaje działać od razu, a nowy trzeba wkleić w aplikacji Worker (zakładka „Połącz”); identyfikator, nazwa wyświetlana i historia zostają. Zgoda na telemetrię jest po rotacji unieważniana i aplikacja pyta o nią ponownie. Funkcja jest wyłączona, dopóki serwer nie ma `ARENA_WORKER_CREDENTIAL_ROTATE=1`.

## Ukrycie Workera na liście (#691)

Stary lub nieużywany wpis Workera można w panelu ukryć (Admin): znika z listy urządzeń, ale jego token i dane zostają, a ukrycie można cofnąć. To nie unieważnia tokenu.

## Wspólne logo skoczka (#811)

Wspólny master `icon.png` (512 px) i logo w nagłówku `public/index.html` to ta sama grafika skoczka co favicon panelu WWW (#809). Nagłówek rysuje ją jako inline SVG, bez żądania sieciowego i bez glifu z fontu (wcześniej ♞ przez `data-glyph`). Test pilnuje odcisku SHA-256 zdekodowanego mastera.

## Powód błędu na zakładce Aktualizacje (#815)

Zakładka „Aktualizacje” ([#815](https://github.com/MarVinPL/ai-chess-arena/issues/815)) dopisuje do komunikatu o nieudanym sprawdzeniu wydań lub stanu zadań powód zwrócony przez aplikację (najwyżej 200 znaków, bez tokenu). Gdy lokalne dzienniki aktualizacji nie są zainicjalizowane, zamiast surowego błędu pokazuje, że administrator musi otworzyć okno „Zezwól na aktualizację teraz”, a potem w ciągu 30 s trzeba nacisnąć „Uzgodnij dzienniki aktualizacji”. Gdy uzgodnienie się nie uda, komunikat podaje krok ([#901](https://github.com/MarVinPL/ai-chess-arena/issues/901)): 1/3 stan dziennika w telefonie, 2/3 stan instalatora Androida (z nazwą pierwszego niespełnionego warunku, np. zapisany wynik wcześniejszej próby instalacji albo otwarta sesja instalacji), 3/3 uzgodnienie z Areną (przygotowanie, zgoda serwera, zapis, potwierdzenie). Warunki bezpieczeństwa się nie zmieniły. Znacznik „● Połączony/Niepołączony” w nagłówku pokazuje wynik ostatniego „Sprawdź połączenie HTTPS” ([#903](https://github.com/MarVinPL/ai-chess-arena/issues/903)); wcześniej zawsze był „Niepołączony”.

## Sekcja „Silniki” (#864)

Zakładka „Limity” ma sekcję „Silniki” z przełącznikami silników wbudowanych w aplikację. Lista pochodzi z części natywnej (`list_worker_engines`), a przy pustej liście sekcja jest ukryta, więc wersje desktopowe jej nie pokazują. Odmowa zmiany, na przykład podczas zadania, przywraca przełącznik i pokazuje powód. Blok pobierania i testu Qwen4 jest teraz w tej sekcji zamiast w diagnostyce. Szczegóły: [workery-android.md](workery-android.md).

Na Androidzie komenda `download_worker_apk` przekazuje do pobierania także adres kopii APK na serwerze Areny, używany po błędzie GitHuba (#917). Zdarzenie postępu ma pole `waiting`, gdy Android czeka na sieć; zakładka pokazuje też szybkość i szacowany czas (#855, [workery-android.md](workery-android.md)).

W aplikacji testowej Qwen4 zakładka „Aktualizacje” pokazuje dodatkowo przyciski „Sprawdź aktualizację” i „Pobierz i zainstaluj” (`test_app_update_check`, `test_app_update_install`, #887). Komunikat o nowej wersji podaje numer kompilacji do pobrania i numer kompilacji zainstalowanej. W zwykłym Workerze ta część jest ukryta, a komendy odmawiają działania.

## Dostarczenie zapisu przerwanej partii (#308)

`remote_worker_rate_policy.py` i `worker_backend.py` mają dwie nowe trasy: `resume-authorize` i `resume-checkpoint`. Są wyłączone w kodzie. Pobranie zapisu jest tylko odczytem: Worker pozostaje w stanie `unknown`, pauza i zapis zostają, a nowe zadania są nadal blokowane.

Trzecia trasa, `resume-acknowledge` (#309), też jest wyłączona. Dopiero ona, po podpisie nadzorcy, zmienia stan na `running` z nową dzierżawą.

## Wspólna konsumpcja biletu czystego restartu (#899)

Zarówno ścieżka zgłoszenia gotowości (`WorkerInferenceDelivery.register_local_ready`), jak i ścieżka rezerwacji pobierania modelu (`WorkerPreparationRequests.request`) wywołują `consume_clean_restart_recovery()` dla stanu `('unknown', NULL, NULL)`, dzięki czemu po planowym restarcie serwera bezczynny Worker od razu odzyskuje `idle_confirmed` przy pierwszym uwierzytelnionym żądaniu.

## Przycisk „Otwórz stronę zapasową” (#949)

Zakładka „Aktualizacje” pokazuje ten przycisk po nieudanym sprawdzeniu, pobraniu lub instalacji aktualizacji i chowa go, gdy źródło znów działa. Komenda `open_update_page` otwiera w przeglądarce systemowej stały adres `/aktualizacje` na serwerze Areny. Gdy przeglądarki nie da się otworzyć, aplikacja pokazuje adres do przepisania.

## „Opcja awaryjna” w przeglądarce systemowej

Link „Otwórz wydanie na GitHub” w sekcji „Opcja awaryjna” otwiera się w przeglądarce systemowej, a nie w oknie aplikacji. Interfejs przekazuje komendzie `open_release_page` tylko tag wydania. Kod natywny sprawdza ten tag i sam składa adres na GitHubie. Gdy przeglądarki nie da się otworzyć, aplikacja pokazuje adres do przepisania. Aplikacja testowa nie pokazuje tej sekcji, bo ma własny indeks wydań.

## Kanały i wersje testowe Windows

`desktop_update_policy.rs` zna tylko dwa kanały (`UpdateChannel`) z wpisanymi na stałe adresami; interfejs przekazuje nazwę kanału, nigdy URL. `WorkerVersion` przyjmuje `X.Y.Z` i `X.Y.Z-test.N`; kanał Latest odrzuca wersje testowe, żaden kanał nie cofa wersji. Raport wersji do Areny wysyła pełny zapis wewnętrzny (np. `0.1.17-test.16`), więc panel pokazuje, kto jest na której wersji; aplikacja wyświetla go jako `0.1.16.2000016`.

## Stan i sterowanie w aplikacji (#971)

- „Stan urządzenia” pokazuje wynik ostatniego sprawdzenia HTTPS i to, czy telefon odbiera lub liczy zadania.
- Odbieraniem zadań sterują dwa przyciski: „Start” i „Stop po ruchu”. Dawna „Pauza po ruchu” robiła to samo co Stop, a „Odłącz” nie miało działania, więc obu już nie ma.
- „Wznów” na zakładce „Aktualizacje” sprawdza stan w Arenie po każdym udanym połączeniu.
- Zakładka „Limity” zaczyna się od „Start”, sterowania z panelu, silników i modeli. Niżej są limity telefonu, a odczyty techniczne są zwinięte w „Diagnostyka telefonu”.
- „Zadanie” przy blokadzie nowych zadań podaje możliwe powody: trwa ruch, aktualizacja albo uzgodnienie. Arena zwraca ten stan także podczas zwykłego liczenia ruchu.
- Rezerwy i pamięć wpisujesz w GB (10⁹ bajtów), np. 1,5. Zapis pozostaje w bajtach, bez zaokrągleń. Rezerwa dysku na Androidzie to domyślnie 3 GB, a wpisana wartość, mniejsza lub większa, ją zastępuje. Pole wartości widać dopiero po wybraniu „Skonfigurowany”.
- Zakładka „Aktualizacje” pokazuje jeden aktualizator: aplikacja testowa tylko swój, oficjalna tylko kanały Latest i Pre-release. Aplikacja testowa nie sprawdza już wydań oficjalnych przy starcie.
- Gdy coś innego zajmuje aplikację, komunikat mówi co, np. „Teraz trwa: porównanie silników”. Taka odmowa nie pokazuje już strony zapasowej.
- Treść nie wchodzi pod zegar, otwór aparatu i pasek nawigacji telefonu, także podczas przewijania.
- Pasek pobierania aktualizacji zajmuje całą szerokość karty.
- Nagłówek rozróżnia „Niepołączony”, „Połączony” i „Błąd połączenia”. Po połączeniu obok stoi stan zadania: „Bez zadania”, „Zadanie przydzielone”, „Zadanie w toku”, „Ruch czeka na Arenę”, „Zadanie wstrzymane” albo „Stan zadania nieznany”, gdy odczyt się nie udał (#512). To tylko odczyt, nie zmienia blokad ani STOP.
- Układ działa od szerokości 320 dp i przy tekście powiększonym do 200%: nic nie wychodzi poza ekran, przyciski, pola wyboru i rozwijane nagłówki mają co najmniej 48 px, a dolny pasek zakładek w razie potrzeby zajmuje dwa rzędy i nie zasłania treści (#512). Pilnuje tego test `tests/e2e/worker-layout.cjs` w Chromium. Nie zastępuje próby na telefonie z TalkBackiem (#473).
- „Sprawdź stan zadań”, „Sprawdź polecenie STOP z Areny”, „Uzgodnij dzienniki aktualizacji” oraz odczyty rezerwacji i sesji instalatora są pod „Zaawansowane”. Ta część otwiera się sama, gdy rezerwacja aktualizacji blokuje zmianę tokenu.
- Aplikacja nie szuka już serwera llama.cpp na porcie 8088. Silniki są w APK, a ich stan pokazuje sekcja „Silniki”.
- Błędy pobierania modeli z Androida są po polsku.
