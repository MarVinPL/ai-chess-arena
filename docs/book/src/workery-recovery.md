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

## Odczyt przerwanej aktualizacji (#463, 4A)

Istniejący odczyt resume_status sprawdza integralność zapisanych bajtów checkpointu oraz zgodność worker/job/request i fazy ACK w jednym snapshot z zadaniem oraz hold. Stan unknown bez aktywnego zadania, zgodny ACK i zachowany hold mogą dać waiting_update_reconciliation; niezgodność daje blocked. Brak hold przy zgodnych pozostałych dowodach daje awaiting_local_engine. Żaden wynik nie uruchamia zadania, nie konsumuje checkpointu ani nie przekazuje hold do instalatora. Brak checkpointu nie dowodzi sukcesu instalacji.

## Atomowa finalizacja nadzorowanego STOP (#463, 4B1)

Wewnętrzny kontrakt koordynatora `finalize_supervised_update` sprawdza aktualny token w transakcji BEGIN IMMEDIATE z synchronous=FULL. Wymaga dokładnego ACK protokołu v4, zgodnego handoff i STOP receipt oraz ponownie weryfikuje zapisany podpis niezależnego obserwatora (terminated albo completed z właściwym dowodem ruchu). Odtwarza i waliduje kanoniczny checkpoint z autorytatywnego poprzednika Areny; klient nie dostarcza checkpointu, flagi STOP ani funkcji weryfikującej. Współdzielona dotychczasowa finalizacja atomowo zapisuje checkpoint i hold, pozostawia pause, ustawia stan unknown i zapisuje potwierdzenie operacji w tej samej SQLite. Nie zmienia zasad rezerwacji zasobów, maintenance i journal-init.

Potwierdzenie wiąże worker/job/request, digest dzierżawy i checkpointu, kanoniczny origin z zaufanego koordynatora, identyfikator przypiętego wydania oraz SHA-256 wcześniej zapisanego po stronie klienta tokenu hold. Nie kopiuje sekretu ani treści checkpointu. Ponowienie wymaga aktualnego uwierzytelnienia i dokładnej pierwotnej tożsamości. Aktywny hold i dowody są ponownie weryfikowane; TTL 300 s nie jest odnawiany. Wygaśnięcie nie zwalnia rezerwacji. Po zwolnieniu historyczne potwierdzenie nie odtwarza hold ani stanu idle; nie narusza nowszych rezerwacji. Niezgodność lub przerwany zapis nie daje autoryzacji.

Kontrakt pozostaje wewnętrzny, bez nowej trasy HTTP, połączenia z instalatorem, nowych ustawień ani aktywacji. Identyfikator release jest tu wiązaniem operacji, nie niezależnym dowodem autentyczności APK. B2 musi rozliczyć trwały lokalny zapis dokładnej operacji, zaufany origin, aktualne powiązanie poświadczeń, ograniczony transport oraz ponowne sprawdzenie APK i lokalnego wykonawcy. Wynik zawsze ma install_allowed=false i resume_available=false. Wznowienie pozostaje w #308/#309.

## Dzienniki przerwanej instalacji (#463, 4B2)

Opcjonalne wersjonowane powiązanie w istniejącym PendingHold oraz digest w PendingInstall zachowują dokładny worker/origin/credential generation, job/request/lease/checkpoint, release i APK. Brak tych pól w historycznym zapisie idle zachowuje jego identyczną serializację, a mieszany lub zmieniony zapis jest odrzucany. Utrata odpowiedzi po rezerwacji pozwala wyłącznie sprawdzić istniejące potwierdzenie; restart lub awaria w oknie przed zapisem sesji pozostawia blokadę, nigdy automatyczny drugi installer. Istniejące rozliczenie po PackageManager wymaga zgodności obu dzienników i generacji przed zwolnieniem hold; dotychczasowy durable release intent pozostaje bez zmian. Nie dodano automatycznej rekoncyliacji osieroconej sesji, wznowienia ani usuwania checkpointu; B3 rozliczy pełne recovery i regresje, #308/#309 wznowienie.

## Spójne dowody rekoncyliacji (#463, B3.1A)

B3.1A: bez PendingInstall nie wolno zwrócić stanu no_pending_install, jeśli istnieje PendingHold lub widoczna/niejednoznaczna sesja Android. Historyczny callback bez obu dzienników i bez widocznej sesji nie tworzy operacji. Sam brak sesji nie dowodzi anulowania ani sukcesu. Nie adoptujemy i nie porzucamy osieroconej sesji bez trwałego powiązania z operacją; luka pomiędzy createSession a zapisem dziennika pozostaje do domknięcia w B3.1B. Nie usuwamy checkpointu, hold ani dzienników na podstawie niepewnego dowodu. #308/#309 i odbiór #473 pozostają osobne.

## Trwały zamiar sesji i recovery pre-commit (#463, B3.1B)

Awaria przed zapisem PendingInstall: tylko nowy trwały zamiar, aktualna generacja, niezmieniony podpisany stary pakiet/czas instalacji/callback i dokładna obserwacja OS pozwalają zapisać osobny rodzaj PendingInstall cancel_before_commit (ID sesji lub -1, gdy jej nie ma). Przed abandon zapis jest trwały; można anulować tylko jedną własną niezatwierdzoną sesję z dokładnym URN, nigdy zatwierdzoną, obcą lub niejednoznaczną. Po restarcie ten sam zapis pozwala rozliczyć brak sesji wraz z niezmienionym baseline i idempotentnym release. Sam brak sesji, upływ TTL, brak odpowiedzi, historyczny hold bez zamiaru lub niepewny zapis nie są podstawą release. Zwykły PendingInstall nadal wymaga terminalnych dowodów B3.1A; także awaria po jego zapisie bez callbacku pozostaje fail-closed, dopóki działa wersja starsza niż docelowa (#1031). Brak automatycznego retry instalacji i brak zmian checkpointu, lease, #308/#309.

## Zainstalowana wersja docelowa kończy aktualizację (#1031)

Android nie zawsze dostarcza aplikacji wynik „sukces”, gdy ta aplikacja podmienia samą siebie, a tę samą wersję można też zainstalować ręcznie. Dlatego uruchomiona wersja Workera równa docelowej lub nowsza, z właściwym pakietem i podpisem odczytanym z PackageManager, kończy aktualizację niezależnie od callbacku i widocznych sesji. Dotyczy to zwykłego PendingInstall, zapisu `cancel_before_commit` oraz samego PendingHold z zamiarem sesji. Pozostałą własną sesję o dokładnym ID z dziennika Worker próbuje porzucić. Rezerwację nadal zwalnia uwierzytelnione `update-release`, a stan Workera na serwerze po zwolnieniu to `unknown`. Gdy działa starsza wersja niż docelowa, wszystkie wcześniejsze warunki pozostają bez zmian.

Po rozliczeniu aktualizacji bezczynnego telefonu Arena trzyma jednorazowy znacznik `worker_idle_update_recovery`, który blokuje przydziały i rezerwacje. Zużywa go zgłoszenie gotowości albo uwierzytelniona prośba o model („Użyj tego modelu”, „Pobierz”), bo po aktualizacji telefon może nie mieć lokalnego zapisu sprawdzonego modelu i bez tej prośby nie zgłosi gotowości. Znacznik działa 24 godziny i tylko dla stanu `unknown` bez zadania. „Zezwól na aktualizację teraz” też go usuwa, bo potwierdza bezczynność.

Dopóki poprzednia aktualizacja nie jest rozliczona, Worker nie pobiera kolejnego APK. Próba pobrania ponawia rozliczenie, a jeśli Android nadal czeka na decyzję, aplikacja prosi o potwierdzenie albo anulowanie.

## Ograniczony postęp STOP/recovery i zachowanie nieudanych unieważnień (#584)

`runtime_revocation_watchdog.py` śledzi ograniczony postęp STOP oraz recovery i zachowuje nieudane unieważnienia do ponownego rozliczenia zamiast je gubić. Bramka `START` nadzorcy pozostaje zamknięta do potwierdzenia recovery; bez wdrożenia operacyjnego na VPS.

## Obserwacyjny recovery i historia J2 (#638)

`inspect_recovery_snapshot` czyta istniejącą bazę w trybie `mode=ro`, z `query_only=ON` i jednym snapshotem. Porównuje przydziały, wyniki, checkpointy, dziennik J2, dowody STOP/resume i hold; brakujące inwentarze, niespójne lub niepełne dowody pozostawiają HOLD. `COMMITTED_HISTORY` opisuje historyczny zapis, a nie aktualną gotowość, potwierdzenie fizycznego STOP ani zgodę na resume. Koperta J2 v1 (`admission_history_json`, do 16 KiB) zawiera tożsamość admission, stan `applied`, digest projekcji wyniku (`completion.result_sha256`) oraz powiązanie checkpointu z digestami poprzednika i następcy. Ruch UCI znajduje się w odrębnej kanonicznej projekcji `result_json` tego samego wiersza dziennika; odczyt historii weryfikuje powiązanie przez digest. Nie inicjalizuje się schematu podczas odczytu; brak automatycznej rekoncyliacji, zwolnienia Workera czy wznowienia.

## Marker cyklu życia istniejącej blokady koordynatora (#692 B1.1)

`CoordinatorLock.ownership_token` to wyłącznie lokalny marker tożsamości danego udanego nabycia tego samego flock; zmienia się przy ponownym nabyciu i znika przy close. Nie jest kluczem, lease ani nową authority; nie zmienia zachowania blokady POSIX, STOP, Worker recovery czy dispatch. Niewłączony fundament sesji WWW V2 wiąże epokę z markerem, aby nie zaakceptować starych sesji po zwolnieniu i ponownym zajęciu blokady nawet przy ponownym użyciu numeru deskryptora. Integracja z lifecycle HTTP i dowód wykluczenia hot-restore/writerów pozostają HOLD.

## Rekoncyliacja rezerwacji bez kasowania konfliktów (#639, S04)

`WorkerResourceReservations.reconcile` (przygotowanie GGUF i ręczny benchmark) przed konsumpcją zapieczętowanego dowodu cleanup sprawdza tę samą listę konfliktów co `release_model_maintenance`: blokadę i pauzę/wznowienie aktualizacji, idle recovery, przydział inferencji, fence inicjalizacji dziennika, blokadę konserwacji modelu oraz wynik w stanie `pending_application`. Wspólna funkcja `reconciliation_conflict` w `remote_worker_jobs.py` pomija wyłącznie tabelę rekoncyliowanej blokady. Konflikt oznacza odmowę i rollback: dowód pozostaje nieskonsumowany, rezerwacja i stan Workera bez zmian. Końcowe usunięcie rezerwacji jest dokładnym compare-and-delete (wszystkie pola wiersza, `rowcount == 1`). Brak cleanup przez HTTP, brak nadawania idle i brak kasowania stanów konfliktowych.

## Pobranie zapisu po aktualizacji (#308, nieaktywne)

Rezerwacja jest możliwa dopiero po zwolnieniu blokady aktualizacji, gdy Worker ma stan `unknown` bez zadania, a pauza v4 ma potwierdzony STOP dla tego samego zapisu. Po utracie odpowiedzi, przerwanym transferze lub restarcie aplikacji telefon powtarza całą wymianę: w czasie 300 s dostaje tę samą generację, później nową, a poprzednia przestaje działać. Żaden odczyt, błąd ani wygaśnięcie nie usuwa zapisu i nie wznawia partii. `reconcile_resume` nadal odmawia dla zadań v4; ich jedyną drogą jest Resume ACK poniżej.

## Resume ACK i świeża dzierżawa (#309, nieaktywne)

`ResumeAcknowledgement.acknowledge` wymaga jednocześnie aktualnego tokenu Workera, żywej rezerwacji z #308 i podpisu przypiętego nadzorcy. Podpis ma własną domenę, więc zdarzenie STOP go nie zastąpi. Wiąże Workera, zadanie, żądanie STOP, SHA-256 zapisu, SHA-256 GGUF, nową instancję wykonawcy i generację wznowienia. Pobranie zapisu ani obecność telefonu nie są dowodem.

Jedna transakcja zapisuje potwierdzenie, wstawia zarezerwowany żeton jako nową dzierżawę tego samego zadania, ustawia `running` z nowym terminem oraz usuwa zapis, pauzę i rezerwację. Błąd w dowolnym kroku cofa całość. Admission modelu jest sprawdzane ponownie. Po utracie odpowiedzi telefon powtarza żądanie i dostaje to samo potwierdzenie, także po restarcie; jedno żądanie STOP dopuszcza najwyżej jedno wznowienie. Stara dzierżawa pozostaje martwa.

Jeżeli model skończył ruch, ale STOP wyprzedził jego zastosowanie, Arena liczy ten ruch ponownie z zapisu. Niezastosowany wynik jest usuwany tylko wtedy, gdy zostaje jego kopia podpisana przez nadzorcę; bez niej wznowienie jest odrzucane.

Brakuje jeszcze części na telefonie: odtworzenia partii w silniku i podpisu nadzorcy. Do tego czasu trasa jest wyłączona w kodzie.

Regresja całego przebiegu (#310) jest w `tests/test_remote_worker_resume_lifecycle_failures.py`: utrata odpowiedzi i restart serwera po każdym kroku, zerwane pobieranie, ubity proces przed zatwierdzeniem potwierdzenia i po nim, anulowana instalacja, powtórzone stare potwierdzenie i obcy Worker. Restart serwera już po wznowieniu zostawia stan `unknown`: powtórzone potwierdzenie nie ożywia dzierżawy. Telefon i nadzorca są w tych testach symulowani.

## Automatyczne odzyskiwanie stanu idle po czystym restarcie i akcja Admina (#899)

Podczas czystego zamknięcia serwera (`SIGTERM`/`SIGINT` w `server.py`, po zatrzymaniu serwera HTTP) `WorkerJobRegistry.mark_clean_shutdown()` zapisuje w tabeli `worker_clean_restart_recovery` jednorazowy bilet (ważny 24 h) wyłącznie dla workerów, które w momencie zamknięcia miały `worker_job_safety = ('idle_confirmed', NULL, NULL)` i żadnego otwartego stanu w tabelach konfliktów (`worker_inference_assignments`, `worker_result_journal` w stanie `pending_application`, blokad aktualizacji, rezerwacji zasobów, holdów konserwacji i fence'ów dziennika). Przy starcie `recover_after_restart()` nadal bezwarunkowo przestawia wszystkie wiersze na `unknown` (fail-closed). Po ponownym uwierzytelnionym zgłoszeniu telefonu (`register_local_ready` lub rezerwacja pobierania `prepare_gguf`) funkcja `consume_clean_restart_recovery()` w transakcji `BEGIN IMMEDIATE` weryfikuje ważność biletu i brak konfliktów, przywraca `idle_confirmed` oraz usuwa jednorazowy bilet. W razie awarii (`SIGKILL`, brak czystego zamknięcia), aktywnego zadania lub konfliktu bilet nie istnieje i stan pozostaje `unknown`; dla takich przypadków Admin ma awaryjną akcję `POST /api/admin/worker-recovery/confirm-idle`.

## Telefon przerwany w trakcie ruchu przez restart serwera (#1020)

Bilet czystego restartu dostaje tylko bezczynny Worker. Dla pozostałych `recover_after_restart` zapisuje w tabeli `worker_restart_recovery`, do kiedy telefon mógł jeszcze liczyć: termin dzierżawy przerwanego ruchu, a dla telefonu bezczynnego w chwili awarii serwera 600 s od startu. Telefon jest zwalniany w dwóch krokach:

1. Po tym terminie telefon sam odpytuje o zadanie (`job-poll`) z ważnym tokenem. W jednej transakcji stary przydział i ewentualny niezastosowany wynik są usuwane, więc spóźniona odpowiedź zostaje odrzucona.
2. Powstaje jednorazowy bilet jak przy czystym restarcie, a następne `ready` zmienia stan na `idle_confirmed`. Aplikacja wysyła `ready` tylko wtedy, gdy nic nie liczy.

Sam upływ czasu nie zwalnia telefonu. Blokada lub pauza aktualizacji, oczekujące wznowienie, konserwacja, rezerwacja zasobów i przekazanie do nadzorcy STOP nadal go zatrzymują. Każda inna zmiana stanu Workera, w tym cofnięcie tokenu, unieważnia zapis. Checkpoint i ruchy pozostają nietknięte. Czysty restart nie kasuje już biletu Workera, który od poprzedniego restartu się nie zgłosił.

## Ruch, który nie przyszedł na czas (#1040)

Bez restartu serwera telefon, którego dzierżawa `running` wygasła, jest zwalniany w tych samych dwóch krokach i z tymi samymi blokadami. Pierwszy uwierzytelniony `job-poll` po terminie usuwa przydział i nieodebrany wynik, ustawia `unknown` i tworzy jednorazowy bilet. Następne `ready` przywraca `idle_confirmed`. Do tego czasu przydział zostaje. Dotyczy to też zadania porzuconego po zatrzymaniu turnieju, więc nie trzeba czyścić bazy ręcznie.

## Aktualizacja aplikacji w trakcie partii (#309)

Obecny Worker liczy ruch we własnym procesie, bez osobnej aplikacji nadzorcy. Partię prowadzi i zapisuje Arena, więc po podmianie aplikacji telefon nie musi niczego odtwarzać: następny przydział zawiera całą pozycję. Są dwa przypadki:

1. **Aktualizacja przyciskiem.** Aplikacja kończy liczony ruch, nie bierze następnego i dopiero wtedy rezerwuje aktualizację. W tym czasie Arena nie daje temu telefonowi ruchu, tylko czeka na niego do godziny. Po rozliczeniu instalacji i zgłoszeniu gotowości telefon dostaje ruch. Instalacja nie zużywa żadnej z trzech prób tej pozycji.
2. **Proces zabity w trakcie ruchu**, na przykład przez APK zainstalowany ręcznie. Do końca terminu nowy proces dostaje to samo zadanie. Po terminie obowiązuje „Ruch, który nie przyszedł na czas” powyżej.

Obie ścieżki po stronie serwera sprawdza `tests/test_phone_move_retry.py`; test aktualizacji w trakcie partii na telefonie: NOT VERIFIED.

Zapis przerwanego ruchu i Resume ACK (#308, #309) dotyczą wyłącznie pracy z osobną aplikacją nadzorcy STOP. Bez jej instalacji, przypiętego klucza i włączonych bramek Arena nie tworzy takiego zapisu.
