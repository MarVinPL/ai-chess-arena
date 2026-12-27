# Modele i turnieje

Status: dokumentacja robocza, zweryfikowana względem analizowanego kodu i testów; końcowy odbiór pozostaje w #498. Nie potwierdza wdrożenia ani fizycznego E2E.

Zakres: katalog i dopuszczenie modeli, integralność artefaktów, cache, reguły gry, harmonogramy i wyniki.

## Rejestr, dopuszczanie i artefakty

Kolejka recenzji Areny i Hugging Face współdzieli schemat SQLite. Przy pierwszym odczycie lub migracji samodzielne połączenie rezerwuje zapis przed ponownym sprawdzeniem schematu. Równoległe odczyty gotowej kolejki nie rezerwują zapisu. Migracja w otwartej transakcji pozostaje pod kontrolą wywołującego i zachowuje zgłoszenia oraz historię recenzji. Zapis recenzji nie zmienia dopuszczenia modelu.

Rejestr odróżnia model od wersji i konkretnego artefaktu. `model_admission.apply_decision` operuje na dokładnym artefakcie i zaufanym dowodzie decyzji; katalog nie stanowi sam w sobie zgody na dopuszczenie. Uprawnienia operacyjne są oddzielne od dopuszczenia turniejowego: testy obejmują brak domyślnych uprawnień, powiązanie zgody z dokładną rewizją, zależność EVALUATION od TEST_ONLY i brak przyznawania TOURNAMENT przez rejestr uprawnień operacyjnych.

### Katalog plików GGUF na serwerze (#891)

Własne kopie GGUF Areny leżą w `managed-models` obok rzeczywistego pliku bazy danych; dowiązanie do bazy jest rozwijane. Katalog wydania może więc być tylko do odczytu i nie potrzebuje dowiązania `managed-models`. Inną ścieżkę bezwzględną ustawia `ARENA_MANAGED_MODELS_DIR`. Bez zmiennych środowiskowych i bez dowiązania ścieżka jest taka jak dawniej: `managed-models` w katalogu aplikacji.

### Pakiet nord jako osobny zawodnik (#869)

Qwen4-35B-A3B w silniku nord to pakiet jedenastu plików, a nie jeden GGUF. Jego tożsamością jest SHA-256 kanonicznego manifestu (`nord_pack_manifest.py`: repozytorium, przypięta rewizja oraz nazwa, rozmiar i SHA-256 każdego pliku). Wersja w rejestrze ma `runtime = nord`; dopuszczenie (`resolve_admitted_artifact`) sprawdza ją względem manifestu wkompilowanego w kod, więc baza danych może go tylko wskazać, a nie zmienić. Tak samo stan zawodnika turnieju (`tournament_entry_status`) uznaje manifest za kompletny tylko wtedy, gdy SHA, rozmiar, rewizja i repozytorium zgadzają się z manifestem w kodzie. Allowlista nie wymaga od pakietu adresu pobierania jednego pliku GGUF, a test Passkey (który działa na runtime VPS) jest pomijany dla nord oraz dla każdego zawodnika, gdy partie liczą telefony (`ARENA_PHONE_INFERENCE_ENABLED=1`); ruchy i tak są sprawdzane w każdym zadaniu. Pakiet nie jest oferowany do pobrania przez „Pobierz” ani na VPS; na VPS (bez trybu telefonów) preflight blokuje go z komunikatem o silniku tylko dla telefonu. Elo liczy się po nazwie, więc nord jest osobnym zawodnikiem („Qwen4-35B-A3B (nord)”). Wpis tworzy `nord_model_registration.py --confirm` na VPS, tylko za zgodą właściciela. Zadania dla nord to v5 z `engine_id = nord` i trafiają wyłącznie do telefonu, który zgłosił ten silnik; wysyłanie włącza osobna zmienna `ARENA_NORD_DISPATCH_ENABLED=1` (domyślnie wyłączona).

## Plan turnieju

`create_round_robin` wymaga co najmniej dwóch aktywnych wpisów po wykluczeniach i procentu awansu 75–90. Dla każdej pary tworzy dwa spotkania z zamienionymi kolorami, więc przy N uczestnikach plan ligi zawiera N × (N − 1) partii. Domyślny procent w tej funkcji wynosi 80. Plan uwzględnia brakującą wersję modelu jako przeszkodę wykonania, zamiast ukrywać uczestnika. W tabelach są także dane dotyczące późnych przyjęć i ich rozstrzygnięć; pełne warunki wykonania wymagają dalszego review.

## Warianty i inferencja

Standardowy wariant używa zwykłej planszy szachowej. `EliminationBoard` stosuje ruchy figur z możliwością zbicia króla przeciwnika; szach i mat nie ograniczają legalnych ruchów, a zbicie króla kończy wariant. Testy obejmują zbicie króla obu kolorów, możliwość ruchu mimo szacha i odtworzenie końcowej pozycji. Nie utożsamiamy tej implementacji z inną, planowaną odmianą reguł.

`normalize_inference_config` dopuszcza pola thinking, temperature i max_tokens; sprawdza typy oraz zakresy. Budżet konfiguracji modelu i bardziej restrykcyjne limity protokołu Workera to różne granice. Zapis checkpointu umożliwia kontrolowane odtworzenie stanu, ale nie jest dowodem poprawnego wznowienia na każdym urządzeniu. Domyślny FEN pozycji eliminacyjnej zachowuje pole en passant także wtedy, gdy bicie zostawia własnego króla pod biciem (dozwolone w wariancie), więc pozycja odtworzona z FEN ma ten sam zbiór legalnych ruchów (#690).

Źródła i testy: [model_admission.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/model_admission.py), [model_permissions.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/model_permissions.py), [league.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/league.py), [elimination_chess.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/elimination_chess.py), [tests/test_model_permissions.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_model_permissions.py), [tests/test_elimination_chess.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_elimination_chess.py), [tests/test_model_admission.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_model_admission.py).

## Eksperyment formatu UCI (#190 / #449)

Dataset uci-format-only-v2 zawiera 500/50/50 przykładów CC0-1.0 opartych na
autorytatywnym EliminationBoard. Pełny FEN zachowuje pole en passant, listy ruchów
są zgodne z wariantem, a globalna deduplikacja układu figur i strony na ruch
oddziela pozycje między splitami. Ziarna i grupy rozgrywek są deterministyczne.
Etykieta jest losowanym legalnym ruchem, nie oceną strategii ani Elo.
Manifest wiąże wersję, rozmiar, SHA-256, kod generatora i reguły oraz poprzednią
wersję v1. Trzy konfiguracje osobnych adapterów wiążą dokładny dataset i format
promptu; niezmienne rewizje modelu/tokenizera, licencje, długość sekwencji
i wykonalność backendu wymagają odrębnego preflight. Brak treningu i publikacji;
nie zmienia to katalogu, dopuszczania modeli ani zasad turnieju. Szczegóły:
docs/model-audit/issue-190-uci-lora-experiment.md.

## Kontrakt treningu LoRA (#450)

TrainingBackend v1 jest wyłącznie kontraktem offline. Profil P1 ma status DRAFT i training_enabled=false; konfiguracje #449 pozostają niezmienione. ZeroGPU wymaga dwóch niezależnych liczników, świeżości, limitu pojedynczego przydziału i dowodu kosztów. SDK nie zachowuje runs, ale oficjalny OpenAPI opisuje oba liczniki; adapter C1B normalizuje odpowiedź wyłącznie w mockach. Live HOLD. Grant i Windows nieaktywne, HF Jobs OFF. #451 jest właścicielem trwałej kolejki, checkpointu i fencing; #452 wyłącznie sterowania i prezentacji. #453 HOLD.

B2.1: wspólne żądanie wiąże identyfikatory konta i zasobu, niezmienny profil, model, tokenizer, dataset oraz rozłączne plany ZeroGPU/Windows CUDA lub CPU/grantu. Tylko syntetyczny profil fixture jest kwalifikowalny; prawdziwy P1 pozostaje DRAFT/OFF. Arytmetyka planu może obejmować wiele przydziałów, lecz jedno zezwolenie dopuszcza tylko jeden syntetyczny przydział. Wznowienie wiąże najnowszą zatrzymaną próbę, ostatni potwierdzony checkpoint i limit kroków. Po próbie bez nowego checkpointu można odzyskać ostatni potwierdzony postęp wyłącznie po rozliczeniu tej próby; zakończony trening nie jest wznawiany. Brak checkpointu nie upoważnia do automatycznego startu od zera; wymaga odrębnej decyzji o nowym zadaniu. Profile są niezmienne, w tym budżet planu; zmiana parametrów nie stanowi wznowienia w tym kontrakcie.

C3B (#618): wersjonowany kandydat P1 v2 w configs/issue-618 zachowuje DRAFT/OFF; profil v1 niezmieniony. Przypięta rewizja oryginalnego SmolLM2 i tokenizera, deklarowana licencja i oczekiwany LFS SHA-256 to metadane, nie dowód weryfikacji wag ani kompletnej licencji danych bazowych. Deterministyczne trzy rekordy train z różnych grup datasetu UCI v2, seed 618, q_proj/v_proj, AdamW i learning rate 0.0002 są kandydatami. Sprawdzenie wybranych zakresów zależności nie jest solverem ani pełnym lockiem. runtime_lock pozostaje obowiązkowym polem z wartością null; C3C.1 odrzuca brakujące i dodatkowe pola oraz niezgodne typy profilu. Zgodność obrazu, CUDA/ABI, importów, tokenizacji, limity RAM/VRAM/dysku/czasu i koszt wymagają odrębnego odbioru. Bez aktywacji #616, P1, HF Jobs i #453.

B1 (#451, arena-training-lifecycle-v1): izolowany rejestr SQLite zachowuje tożsamość zadania/próby, idempotencję i rezerwacje przed syntetycznym dispatch claim. Obowiązuje limit polityki checkpointów 2 000 000 000 B łącznie z historią i stagingiem; faktyczne rozliczanie bajtów i checkpoint CAS należą do B3. Nie zmieniono wcześniejszego manifestu #618. Brak adaptera live, resume, schedulerów i treningu.

B1.1 (#451): niepewny zapis obserwacji quota lub cofnięcie zegara po błędzie transakcji nie kwalifikuje poprzedniego permitu. Odtworzenie izolowanej bazy nie ponawia dispatch ani nie zwalnia rezerwacji; polityka 2 000 000 000 B pozostaje bez zmian.

B1.2C (#451): źródło fixture jest wywoływane dopiero po trwałym przyjęciu ticketu, pod wspólną blokadą admission; brak starego publicznego API z gotową parą quota/cost. Nowsza przyjęta obserwacja blokuje stary permit, a nieprzyjęta próba odczytu nie tworzy nowej obserwacji. Brak HF, live dispatch, resume i zmian polityki 2 000 000 000 B.

B2C (#451): syntetyczny STOP działa bez ważnego permitu i bez zegara admission. Niezużyta próba może stać się STOPPED z lokalnym dowodem braku dispatch; zużyta przechodzi do STOPPING i zachowuje blokady i niepewne rozliczenie obu budżetów. Recovery zużytego claim przechodzi do UNKNOWN, bez ponowienia dispatch. Lokalny release nie zwraca quota ani nie przywraca użytej obserwacji. Zewnętrzna obserwacja terminalna B2D, checkpointy/resume B3 i integracja B4 pozostają niewykonane; P1 oraz HF Jobs OFF.

B2D (#451): kwalifikowany syntetyczny terminal T3 rozdziela zakończenie wykonania i zwolnienie zasobu od rozliczenia budżetów. Przyjęcie wymaga niezależnie podpisanej obserwacji dokładnej inkarnacji, świeżości, monotonicznej sekwencji, zakończenia i fencing ponownego START. STOP dominuje nad późnym COMPLETED, historyczny receipt nie zwalnia nowszej generacji. Zużyte sekundy i run pozostają w trwałym stanie UNCERTAIN; brak automatycznego zwrotu lub następnego przydziału na niepewnym koncie. P1/HF Jobs OFF, B3/B4 poza zakresem.

B3C (#451): checkpoint jest kwalifikowany wyłącznie w syntetycznym magazynie i pełnym stanie modelowym, nie uruchamia treningu. Rezerwacja pojemności przed zapisem, niezależny readback i atomowy CAS zachowują poprzedni poprawny wskaźnik przy awarii. Osierocone kopie i nierozliczone usunięcia nadal obciążają limit 2 000 000 000 bajtów; dwie ostatnie poprawne wersje oraz piny są chronione. STOP i terminal nie zależą od magazynu. Checkpoint nie zwalnia rezerwacji obliczeniowej, nie rozlicza quota UNCERTAIN i nie przyznaje resume. B3D wymaga osobnego odbioru settlement i świeżego admission; P1/HF Jobs OFF.

B3D (#451): kwalifikowane syntetyczne rozliczenie obu budżetów (sekundy quota i runs) zmienia UNCERTAIN na SETTLED bez refundacji. Nowy ticket quota/cost po rozliczeniu i świeży preflight są obowiązkowe dla następnej próby, również przez alias konta. Resume zachowuje zadanie i lineage, wiąże najnowszy checkpoint i dokładnego STOPPED poprzednika, tworzy nową próbę, generację, lease oraz pin i rezerwacje w tym samym CAS. T1 i T2 ponownie odczytują wszystkie bajty checkpointu pod storage lock; bez rzeczywistego odtwarzania lub treningu. Piny chronią aktywne/niepewne próby, kwalifikowany terminal lub lokalny dowód braku dispatch kończą ochronę. Historyczne receipt pozostają; recovery nie uruchamia wykonania. P1/HF Jobs OFF, B4 i rzeczywista integracja poza zakresem.

B4C (#451): wspólna własność zasobu w wersjonowanym syntetycznym SQLite 8, obejmująca trening ZeroGPU i wyłącznie syntetyczne zajęcia lokalne (LOCAL_TRAINING_PROBE, inferencja, benchmark, prepare GGUF, update i maintenance). Kanoniczne aliasy konkurują o ten sam klucz; chmura i niezależne lokalne urządzenia nie dzielą właściciela. T1/T2/resume, STOP, terminal i recovery wiążą dokładne receipt z jedną generacją i wspólnym CAS. CP cap 2 000 000 000 B i quota/settlement zachowane; brak automatycznego replay, refundacji i praw do rzeczywistego wykonania. Produkcyjne writery i transfer #608/#526 pozostają zakresem B4D; live OFF, P1/HF Jobs OFF.

B4C.1: lokalny claim/terminal kwalifikuje czas w writerze z trwałym watermarkiem kanonicznego zasobu; STOP niezależny od tego zegara. Lokalna ścieżka hot rollback nie czyta chmurowej quota/settlement. Rozłączne koperty SR/CP w niezmienionych 8 MiB bazowych oraz 4 MiB na każdy historyczny checkpoint chronią rezerwę przyszłych receipt. Maksymalnie trzy historyczne próby treningu w syntetycznym fixture; rzeczywisty scheduler, fizyczne wykonanie i B4D poza zakresem.

B4C.2: deterministyczne odrzucenie lokalnego claim/terminal po kwalifikacji czasu zachowuje watermark, wycofując domenową mutację przez savepoint przed journal PENDING; nie zmienia niejednoznacznych wyników COMMIT. W przyjętym logicznym modelu per-ticket 4 MiB obejmuje przyszłe metadane i przejściowe wolne strony CP (128+128 stron z mnożnikiem 4), bez zmiany rozłącznych baz CP/SR, cap 2 000 000 000 B ani historycznych opłat. HOLD nadmiarowego/nieznanego narzutu i niezależny STOP pozostają obowiązkowe. R2 bez zmian; B4D i rzeczywisty runtime wyłączone.

B4D.1: nowa izolowana tożsamość (namespace, worker_id) i niezależnie przypięty P-256 observer, bez zmiany protokołu, mapy zasobów ani generacji ownera. Rotacja/revocation używa istniejącego lokalnego dziennika i stałej historii maks. ośmiu credential generations. Oddzielna koperta 4 MiB identity nie finansuje się z CP/SR. Autoryzacja w snapshot jest obserwacją fixture, nie grantem ani prawem dispatch. Pełne writery #608/#526, transfer INFERENCE/UPDATE/UPDATE_RECOVERY/resume, rzeczywiste wykonanie oraz B4E pozostają wyłączone.

B4D.1A: autoryzacja izolowanego Worker identity zapisuje lokalny watermark w caller-owned BEGIN IMMEDIATE także przy odczycie poll, w jednym snapshot z operacją domenową. Znane odrzucenie po próbce utrwala sam watermark przez savepoint, bez zmiany ownera; SQL/COMMIT failure nie kwalifikuje obserwacji. Wygasły token nie odzyskuje ważności po cofnięciu kwalifikowanego czasu. Bez zmian limitu CP, koperty identity i niezależnego STOP; pełna integracja #608/#526 nadal nieaktywna.

B4D.2: izolowana inferencja v4 standard, scoped readiness i atomowe GRANT+CLAIM z payload w jednej domenie SQLite. #608 auth+poll/result w tym samym writerze i z kwalifikowanym czasem; dokładny legalny receipt, predecessor CAS i zachowanie ownera do niezależnego terminalu. Pending result i niepełny dziennik blokują zwolnienie, niezależny STOP/T6 zachowane. Profil fixture: 4KiB job, 8KiB checkpoint, 512B result; 2 retained sloty po 512KiB za domenowy grant w dotychczasowym lokalnym cap, bez pożyczania CP/SR/identity. Pozostałe klasy writerów, pełny schemat i transfer #526 nadal nieaktywne.

B4D.2A.2: 32 maks. przypiętych turniejów w izolowanym magazynie, niezależne Tournament Chain Anchor v1 chronią historyczne powiązania zasobów i kolejność ASSIGN/RESULT/APPLY nawet przy utracie projekcji SQL. Jeden SQLite owner i jeden COMMIT, dwa fsynced potwierdzenia, lock order tournament->sorted resources->writer. Poprawna kontynuacja pozycji wymaga exact tip i wcześniejszego terminalu, pending result/niepełny journal pozostają HOLD; niezależny STOP/UNKNOWN i niezwiązane turnieje zachowane. Koperty bez zmian, brak nowych tabel, produkcyjnego dispatch, dynamicznej rejestracji ani dalszych writerów.

B4D.2A.6 (TC06-R2/TC08-R2): kompletne istniejące pary COMMITTED lub ROLLED_BACK podlegają świeżej kwalifikacji trwałości i dokładnej projekcji przed kolejnym niezależnie autoryzowanym żądaniem. Błędne wywołanie nie zwraca sukcesu; nierozstrzygnięte PENDING pozostaje HOLD. Historyczny rollback wiąże zasób dowodowo bez przyznania ownera. Brak automatycznej rekonsyliacji, ponownego wykonania, nowych kopert i tabel. Fizyczna trwałość nośnika poza zakresem fixture.

B4D.3B.1: fundament odrębnego profilu D (schema 9) jest wyłącznie syntetyczny i nie dopuszcza rezerwacji grupy D. Używa istniejącego resolvera #460 na tym samym SQLite snapshotcie, statycznych przypiętych danych i rezerwy 4 z 64 slotów. Stary profil schema 8 pozostaje bez zmian; idle, cleanup i właściwa integracja D wymagają dalszego odbioru.

B4D.3B.2: wyłącznie schema-9 fixture D — podpisane idle/liveness i dokładne admission, atomowy GRANT+CLAIM z dwukierunkową projekcją historii, odczyt tylko syntetyczny, rezerwa 8192 B na przyszły seal chroniona przez każdy writer zasobu. D generic reserve/claim/terminal nadal niedozwolone; STOP/T6 zachowują ownera, seal/consume i fizyczne wykonanie pozostają wyłączone. Schema 8 i wcześniejsze koperty bez zmian.

B4D.3B.3: wyłącznie schema-9 fixture D — niezależnie podpisany cleanup, jeden niezmienny seal zakotwiczony w dzienniku i jednokrotny consume w dokładnym CAS SQLite. STOP/T6 pozostają niezależne od dziennika; po zmianie rewizji lub wygaśnięciu dowodu wymagany nowy dowód, nie nadpisanie seal. Zwolnienie nie wytwarza idle; kolejna inferencja wymaga gotowości o sekwencji po seal i czasie nie wcześniejszym niż terminal. Nie ma produkcyjnych writerów E/F, migracji ani fizycznego wykonania.

B4D.4B.1: jawny, świeży profil schema-10 zawiera D i statyczny fundament E (dwie tabele dowodowe, 16 guardów, przypięty niezależny producent P-256 na zasób, 4 dodatkowe ważone sloty statyczne). W tej fazie każde E history/baseline oraz generic UPDATE jest niekwalifikowane i powoduje HOLD; brak API transferu, resume i journal-init. Kontrole przyszłych rezerw są wyłącznie kalkulacją pojemności, bez grantu. Schema 8/9, podpisane koperty i niezależny STOP/T6 dotychczasowych właścicieli bez zmian.

B4D.4B.2: schema-10 fixture E — niezależnie podpisany baseline (dokładny nonce i poświadczenie), fresh idle, atomowe GRANT+CLAIM dla idle update i journal-init, jeden właściciel, stałe sloty i rezerwa dwóch przyszłych par dziennika. Niezależny STOP/T6 journal-init wykonuje dokładny CAS UPDATE i zapisuje niezmieniony format receipt. Completion/consume, transfery i resume pozostają wyłączone. Brak uprawnień do fizycznych operacji.

B4D.4B.3: wyłącznie schema-10 fixture E — niezależny dowód recovery/completion i jeden niezmienny seal w istniejącym dzienniku; terminalny consume w jednej transakcji SQL, dokładny CAS właściciela, bez automatycznego retry. Journal-init completion wymaga aktualnego poświadczenia z grantu; terminal po seal jest niezależny od późniejszego revoke. Nowe idle/readiness musi być po seal i terminal. Interrupted-update, transfer i resume nieaktywne.

B4D.4B.4A: wyłącznie schema-10, jawny opt-in E_ASSIGN do istniejącego fixture v4. Intent zawiera trzy odrębne skróty pozycji i checkpointu resume, bez dodatkowego payloadu. Dwa przyszłe numery generacji i cztery ważone sloty są rezerwowane przed przydziałem; niewykorzystane sloty pozostają rozliczone. E_ASSIGN jest zakotwiczony w obu dziennikach; chronione przyszłe pary obejmują cały cykl i zapas rollback. Zwykły RESULT/APPLY może wygrać; bez wyniku terminal nie zwalnia właściciela, STOP/T6 pozostają niezależne. E_TRANSFER/E_RECOVERY/E_RESUME nadal OFF.

B4D.4B.4B: izolowany E_TRANSFER po dokładnym STOP (request ID) i niezależnym podpisie P-256 E oraz podpisie źródłowym terminated. W jednym FULL COMMIT terminal starego inference i GRANT+CLAIM UPDATE z nową generacją/lease; oba ACK, bez zatwierdzonego FREE. Blokada turnieju trwa poprzez powiązaną historię UPDATE. Dwa z czterech przyszłych ważonych slotów zostają zmaterializowane, kolejna para obu dzienników zużywa rezerwę. STOP/T6 pozostają niezależne, E_RECOVERY/E_RESUME nieaktywne.

B4D.4B.4C: schema-10 fixture E — niezależny dowód recovery w niezmiennym slocie bez zmiany właściciela, świeży podpisany resume z aktualnym poświadczeniem i modelem, nowy v4 INFERENCE z dokładnie tą samą pozycją. Terminal UPDATE i GRANT+CLAIM następcy w jednym SQL COMMIT i dual ACK; nie powstaje zwykły wpis readiness. Po zakończeniu wznowionego właściciela zwykły przydział wymaga nowej gotowości. Brak fizycznej aktualizacji lub wdrożenia.

B4D.4B.5A: rezerwa E jest kwalifikowana z dokładnego stanu przed i po zdarzeniu w tej samej transakcji i pod tymi samymi blokadami. Wyłącznie nowy, jednoznaczny wpis projekcji turnieju może zużyć zarezerwowaną parę; ostatnie APPLY (q=1→0) nadal wymaga bieżącej i awaryjnej pary obu dzienników. Rollback nie zmniejsza q, pozostałe writery zachowują rezerwy, a STOP/T6 pozostają niezależne.

B4D.5B.1: izolowany model FObservationV1 schema-10 jest wyłącznie migawką diagnostyczną dla czytelnika koordynatora. Kwalifikuje przypięty graf i dzienniki zasobu oraz historyczne uczestnictwo turniejowe, w tym rollback. OWNER_RETAINED / NO_OWNER_OBSERVED / HOLD nie uprawniają do przydziału ani zwolnienia. Odczyty kolejnych anchorów nie są jedną globalną migawką; brak dowodu uczestnictwa lub zmiana obserwowanego zasobu oznaczają HOLD. Brak danych lease, tokenu, zadania lub checkpointu w odpowiedzi. Q2 pozostaje HOLD; STOP/T6, profile, koperty, limity i produkcja bez zmian.

B4D.5B.2: czytelnik koordynatora może jawnie podać od 1 do 8 skonfigurowanych zakresów, po jednym na zasób kanoniczny, do inventory_fixture po istniejącym startup/T6. Walidacja wszystkich zakresów poprzedza I/O; wynik to uporządkowana krotka niezależnych FObservationV1 (także zredagowany HOLD), nie globalna migawka ani pozwolenie. Nie ma nowego writera recovery, automatycznego wywołania diagnostyki przy starcie, wymogu sprawnego anchor dla STOP/T6 ani integracji legacy. Q2 pozostaje HOLD.

## Kolejność rekomendacji (#400)

Odczyt respektuje priorytet checkpointu, następnie pierwszą oczekującą parę ligi, następnie oczekujący mecz istniejącej ostatniej rundy draft. Nie tworzy rozstawień ani nowych rund. Nie wskazuje późniejszej pary jako gotowej do wykonania. Turniej zatrzymany lub blokada wznowienia wykluczają rekomendację; checkpoint pozostaje priorytetem, ale do chwili osobnej autorytatywnej rekoncyliacji nie ma pozytywnej rekomendacji nowego przydziału. Obaj zawodnicy muszą mieć dokładnie dopuszczone przypięte wersje; wybrany model dodatkowo musi przejść jednoznaczne źródło Android #295. Nie dopasowuje się wersji po samym digest. Obecna ocena zasobów dotyczy jednego GGUF, więc konfiguracja wybranego modelu z artefaktem towarzyszącym draft pozostaje niepotwierdzona.
## Statystyki Head-to-Head i wskaźnik nielegalnych ruchów (#648)

`tournament_statistics.read_statistics` agreguje dla wybranej fazy (`league` lub `draft`) symetryczną macierz W/D/L oraz nieudanych partii pomiędzy wszystkimi uczestnikami turnieju na podstawie powiązanych rekordów `tournament_pairings` i `games`. Odsetek nielegalnych ruchów (`illegal_move_rate`) wyliczany jest z obserwacji prób (`budget_observations` z `valid_move=False`, z rezerwowym odczytem pól `illegal_attempts`/`retries`) przy deduplikacji numerów półruchów (`ply`), obok średniego czasu ruchu (`avg_move_seconds`).

## Zmiana Elo od startu w rankingu ligi (#752)

`league.elo_ratings` (trasy `/api/league` i `/api/league/engine`) zwraca dla każdego modelu dodatkowe pole `elo_change`: zaokrągloną różnicę między bieżącym Elo a `INITIAL_ELO` (1200). Wylicza je ta sama pętla co `elo`, po tych samych partiach (bez self-play, tylko wyniki `1-0`, `0-1`, `1/2-1/2`), więc kolejność rankingu, współczynnik K i pozostałe pola są bez zmian. Panel używa go w kolumnie „Zmiana” i w kafelku „Największy wzrost” (opis w rozdziale o panelu). Uwaga: kliencki wykres historii Elo (#675) symuluje ranking od 1500, więc jego „delta” nie jest tym samym co `elo_change`.

## Niezmienniki harmonogramu, drabinki pucharowej i eksportu PGN (#836)

`league.next_draft_match` uruchamia rundę wstępną play-in (`round_no = 0`) wyłącznie wtedy, gdy liczba zakwalifikowanych `n` nie jest potęgą dwójki (`n < size`); dla dokładnych potęg dwójki (`n == size`, np. 2, 4, 8) pierwsza runda startuje bezpośrednio jako `round_no = 1` w kolejności `_seed_order(size)`, co usuwa błąd `KeyError` po finale dla `n = 2` oraz zbędną rundę `round_no = 0`. `league.draft_champion` traktuje `round_no = 0` wyłącznie jako rundę wstępną i zwraca `None`, dopóki nie zakończy się pojedynczy finał w rundzie `round_no >= 1`. Deterministyczny zestaw `tests/test_tournament_schedule_invariants.py` weryfikuje niezmienniki harmonogramu ligowego (`N = 2..9`, równowaga kolorów, brak samogry, determinizm i rozszerzenia składu), drabinki pucharowej (`n = 2..10`, rozstawienie, obsługa bye i propagacja zwycięzców) oraz rundę eksportu PGN z metadanymi AI (`chess.pgn.read_game`, zachowanie ruchów UCI, nagłówków i bezpieczne escapowanie nawiasów klamrowych).

## Wznowienie po restarcie serwera (#1020)

Turniej z checkpointem, który działał w chwili restartu, rusza sam od ostatniego zapisanego ruchu. Harmonogram, kolory i wyniki pozostają bez zmian. Zatrzymany ręcznie czeka na „Wznów”. Szczegóły: rozdział o architekturze.

Telefon, który milknie w trakcie partii (#1040), nie kończy jej wynikiem `failed`. Partia czeka na niego, a po wyczerpaniu prób turniej jest wstrzymany z zachowanymi ruchami.
