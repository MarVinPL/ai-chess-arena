# CI/CD i wydania

Status: dokumentacja robocza, nie potwierdza wdrożenia ani fizycznego odbioru.

Zakres: testy, kompilacja, cache, podpisywanie, wydania i rollback. Scalenie kodu nie oznacza wdrożenia.

## Kontrola dokumentacji

Workflow `docs-check.yml` używa standardowego runnera GitHub-hosted Linux, bez dostępu do VPS i sekretów, z uprawnieniami tylko do odczytu w jobie walidacji. Uruchamia lekkie regresje, kontrolę generowanych fragmentów i analizę każdego PR. HTML i natywny widok wydruku buduje selektywnie przez akcję lokalną `build-docs` z przypiętą akcją Marketplace `taiki-e/install-action`. Nie instaluje przeglądarki ani generatora PDF. Wyniki walidacji są krótkotrwałym artefaktem CI (1 dzień), a nie publikacją Pages. Workflow nie uruchamia wdrożeń aplikacji ani wydania APK. Pakiet statyczny Pages jest walidowany także na PR, ale publikacja jest dozwolona wyłącznie dla main, po pomyślnej walidacji. Pages zostało włączone osobną decyzją właściciela (#530). Job publikacji nie wykonuje kodu z checkoutu i ma odrębne minimalne uprawnienia.

## Wymagana kontrola Python (#582 / #506)

PR #596 wykorzystuje istniejące rozwiązanie źródłowe #510: stały standardowy runner ubuntu-latest w publicznym repozytorium, bez selektora VPS i tokena statusu runnera. Job tests wykonuje `python -m pytest -q tests` w świeżym środowisku dev, z tym samym limitem 15 minut; nie zastępuje testów kontrolą syntetyczną. Usunięto opcjonalne wejścia cache pip akcji setup-python, bez kasowania istniejącego cache, zmiany limitu lub polityki #578. Ochrona main nadal wymaga tests i docs dla dokładnego HEAD; lokalny wynik nie zastępuje wymaganej kontroli GitHub. Ciężkie lokalne buildy i operacyjny admission #506 pozostają niedopuszczone. Ręczna walidacja gałęzi PR nie publikuje Pages ani nie aktywuje aplikacji. Zwykły merge może uruchomić istniejące workflow main, w tym publikację Pages, Advisor i provenance; ich rozliczenie wymaga osobnego odbioru.

### Przypięte zależności Python (#609)

Wspólny [bootstrap Python](https://github.com/MarVinPL/ai-chess-arena/blob/8f195530676a56c79355ce2ec40c140dc03da25f/tools/bootstrap_python.py) przygotowuje nowy venv bez ensurepip: profil dev dla pełnej regresji Python, runtime dla fixture Browser E2E. Przypięto pip 26.3, setuptools 84.2.1, wheel 0.48.0, packaging 26.4, cryptography 51.0.1, pytest 9.2.0, chess 1.11.2 i python-chess 1.999 oraz pozostałe zależności tych profili. Bootstrap weryfikuje SHA-256 wejść i instaluje z lokalnego wheelhouse. Jedynym wyjątkiem od gotowych wheel jest zweryfikowane źródło chess 1.11.2, budowane przez PEP 517 jako pure-Python wheel; brak natywnego fallbacku i automatycznego downgrade'u. Obowiązują pip check i zgodność kompletnego inwentarza z przypięciami. Wyłączenie indeksu podczas instalacji nie stanowi izolacji sieciowej systemu. Nie zmieniono zakresu regresji, STOP, bramek podglądu ani polityki wydań. Dowody kwalifikacji zależności nie są zgodą na wdrożenie.

## Rozróżnienie przebiegów

| Workflow | Zakres widoczny w definicji |
| --- | --- |
| python-tests.yml | Pełny zestaw testów Python na standardowym GitHub-hosted; bez selektora VPS i zdalnego cache pip |
| worker-rust-tests.yml | Testy Rust na GitHub-hosted, z przygotowaniem zależności hosta |
| worker-multiplatform.yml | Selektywne buildy po zmianach źródeł aplikacji Worker |
| docs-check.yml | Regresje dokumentacji, kontrola wpływu, statyczny build i odrębna publikacja Pages |
| auto-label.yml (#564) | Addytywne etykietowanie nowych Issue i PR do main; bez kompilacji i publikacji |

Samo zakończenie joba kompilacji nie dowodzi podpisania, udostępnienia APK ani fizycznego uruchomienia. Stan konkretnych platform i kanałów odczytuje się z ich zatwierdzonych przebiegów i rejestru wydania. Nie uruchamiamy workflow wydaniowego w ramach dokumentacji.

## Automatyczne etykietowanie GitHub (#564)

Projektowany workflow auto-label.yml uruchamia się wyłącznie dla zdarzeń otwarcia Issue i PR kierowanego do main. Dobiera etykiety tematyczne na podstawie tytułu, a dla PR także ścieżek plików odczytanych z API GitHub. EPIC jest rozpoznawany tylko po jawnym prefiksie tytułu Issue. Skrypt dodaje wyłącznie brakujące etykiety z listy dozwolonej; nie zastępuje istniejących oznaczeń. Priorytety, decyzje dokumentacyjne, odłożenie zadań, testy fizyczne oraz decyzje o bezpieczeństwie pozostają ręczne. Nierozpoznane tematy wymagają ręcznej klasyfikacji; błędy API i potencjalnie obcięta lista plików zatrzymują przebieg.

Workflow korzysta ze standardowego runnera GitHub-hosted Ubuntu 24.04, przypiętego pełnego SHA akcji checkout, biblioteki standardowej Python i dostępnego na runnerze CLI gh. Nie wymaga nowych sekretów ani rozszerzenia polityki Actions. Token ma uprawnienia contents: read, issues: write oraz pull-requests: write. Dla pull_request_target checkout wskazuje zaufany commit bazowy, nie HEAD PR/forka; tytuły i ścieżki są wyłącznie danymi, bez interpolacji do poleceń powłoki. Nie wykonuje się kodu z PR w kontekście zapisu. Brak cyklicznych uruchomień, automatycznego etykietowania przy edycjach i zmianach HEAD oraz zmian kolejności kolejki. Ręczne korekty są zachowywane przy późniejszych edycjach; ponowienie pierwotnego przebiegu może ponownie dodać usuniętą etykietę tematyczną.

Testy jednostkowe: python3 -m unittest discover -s tests -p test_github_labeler.py -v. Przed scaleniem definicja nowych zdarzeń nie jest aktywna na main. Rzeczywisty odbiór zdarzeń Issue i PR wymaga odrębnej weryfikacji po scaleniu. Etykietowanie nie zatwierdza ani nie scala PR, nie zamyka Issue, nie uruchamia buildów Workerów i nie publikuje APK. Obowiązuje dotychczasowy proces Issue → branch → PR.

## Deterministyczne fragmenty

CI sprawdza limit reprezentacji komunikatu, wersję schematu checkpointu i wartości wersji trzech manifestów Workera. Przy rozbieżności kontrola docs kończy się błędem; osobny krok generuje propozycję patcha jako krótkotrwały artefakt, jeśli dane są poprawne. Runner nie ma uprawnień do commitowania ani tworzenia PR. Właściciel lub autor PR może zastosować aktualizację lokalnie i przejrzeć diff. Publikacja następuje wyłącznie po poprawnej walidacji zatwierdzonego main.

Źródła i testy: [.github/workflows/python-tests.yml](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/.github/workflows/python-tests.yml), [.github/workflows/worker-rust-tests.yml](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/.github/workflows/worker-rust-tests.yml), [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/.github/workflows/worker-multiplatform.yml), [.github/workflows/docs-check.yml](https://github.com/MarVinPL/ai-chess-arena/blob/24be3b3a0e81d4b78a912e91f4d17c5d89cf66b2/.github/workflows/docs-check.yml).

Implementacja generatora i regresje: [docs/book/generated_facts.py](https://github.com/MarVinPL/ai-chess-arena/blob/24be3b3a0e81d4b78a912e91f4d17c5d89cf66b2/docs/book/generated_facts.py), [docs/book/test_generated_facts.py](https://github.com/MarVinPL/ai-chess-arena/blob/24be3b3a0e81d4b78a912e91f4d17c5d89cf66b2/docs/book/test_generated_facts.py).

## Testy przeglądarkowe (#532)

Workflow `Browser E2E` uruchamia kontrolę sandboxa i istniejący smoke Playwright na standardowym GitHub-hosted Ubuntu 24.04, używając Chrome z obrazu runnera. Zależności npm są przypięte w istniejącym lockfile; nie pobieramy drugiej przeglądarki. PR wyłącznie dokumentacyjny pomija testy przeglądarkowe (NOT APPLICABLE), pozostałe zmiany są klasyfikowane konserwatywnie; lekkie testy routingu i walidacji dowodów sandboxa są zawsze uruchamiane. Niespełnienie kryteriów sandboxa przerywa job, bez obejścia. Workflow integruje 11 regresji headless (w tym syntetyczne UI Android), oddzielny natywny zoom 200% w Xvfb z kontrolą rzeczywistego sandboxa, 36 skanów axe-core 4.14.1 (desktop/mobile, pięć widoków, podwidoki i stany dynamiczne) oraz negatywny test dostępności. Potwierdzone naruszenia axe blokują CI; wyniki incomplete wymagają oceny. Integracja nie oznacza odbioru pełnego WCAG, testu fizycznego ani wdrożenia.

Izolowane fixture Python używają profilu runtime ze wspólnego bootstrapu opisanego w sekcji przypięć #609; nie zmienia to sandboxa przeglądarki ani bramki publikacji podglądów.

Generator dokumentacji sprawdza także jawnie obsługiwane warunki jobów Workerów i literalną stałą natywnego dispatchu ([macierz platform](workery-platformy.md#bramki-z-kodu)). Nie wykonuje wyrażeń CI; nierozpoznana składnia blokuje odbiór do czasu przeglądu generatora. Zmiany obu źródeł wyzwalają kontrolę dokumentacji na main; nie zmienia to filtrów kompilacji Workerów.

## Documentation Advisor (dry-run)

Oddzielny workflow `docs-advisor.yml` analizuje tylko zatwierdzony snapshot main. Sprawdza recenzowany katalog domen i symbole kodu/testów, istniejące rozdziały i mapę wpływu. Raport nie dowodzi działania funkcji. Tryb dry-run odczytuje wszystkie strony historii otwartych i zamkniętych Issue, sprawdza stabilne identyfikatory oraz odrzucone propozycje, nie tworzy ani nie zmienia kart. Osobny job tworzenia propozycji działa wyłącznie na aktualnym main po odrębnej aktywacji przez właściciela; domyślnie jest wyłączony. Wymaga przygotowanych etykiet, minimalnych uprawnień i ponownej kontroli historii oraz SHA przed zapisem. Maksymalnie trzy karty na przebieg; błędy API zatrzymują działanie bez ślepego ponowienia. Akceptacja nie uruchamia automatycznej implementacji. Propozycje wymagają akceptacji i osobnego PR. Bez uruchamiania aplikacji, buildów Workerów, publikacji i płatnego AI.

Rozszerzenie Advisor o SPLIT/MERGE/MOVE/REMOVE analizuje zależności wyrenderowanego mdBook oraz historię v1/v2. Osobna bramka reorganizacji wymaga jawnego włączenia razem z istniejącą bramką; samo scalenie kodu nie włącza nowych propozycji. Wspólny limit trzech kart, kontrola otwartych rezerwacji i odrzuconych propozycji obowiązują przed zapisem. Nie wykonuje zmian rozdziałów; migracje adresów, kotwic, mapy i generatorów wymagają osobnego PR i review.

## Walidacja nadzorcy STOP

Istniejąca selektywna kompilacja Android uruchamia kontrolę Java, DEX, manifestu, składni JNI ARM64 i wektorów podpisów dla niezależnego nadzorcy oraz klienta Binder Workera. Używa nieprodukcyjnej konfiguracji publicznej, bez kluczy podpisujących. Osobny build nadzorcy przygotowuje wyłącznie niepodpisany APK z tego samego przypiętego źródła llama.cpp. Podpisywanie, dystrybucja, instalacja oraz włączenie dispatchu nie należą do tej walidacji.

## Walidacja dowodu kompilacji PR (#439)

Walidator offline przyjmuje niezależnie ustalone metadane od adaptera odczytu. Sprawdza dokładne repozytorium, PR, run, attempt, job, checkout, workflow, sukces kompilacji i ważność dowodu. Digest SHA-256 musi odpowiadać bajtom archiwum zawierającego wyłącznie mały, kanoniczny manifest. Brak lub błąd dowodu zwraca `BUILD`. Zgodność wejść kompilacji wymaga odrębnego fingerprintu #440 przed integracją #442.

## Fingerprint kompilacji Android PR (#440)

Kontrakt offline wiąże pomiary z dokładnym checkoutem zweryfikowanym przez #439. Fingerprint obejmuje pełne drzewo Git, rzeczywiste parametry pakietu ARM64 debug oraz digesty wygenerowanego projektu, manifestu, zawartości submodułów, akcji, środowiska, rozstrzygniętych zależności i faktycznych rewizji narzędzi. Klucz Gradle #342 jest jednym ze składników. Inny commit z identycznym drzewem i kompletem identycznych pomiarów daje ten sam fingerprint. Brak lub nieznane wejście daje `BUILD`.

Zaufane zebranie pomiarów, ich powiązanie z dowodem kompilacji i decyzja o pominięciu kompilacji pozostają etapem integracji #442. Kontrakt obsługuje Android PR w trybie debug. Proces wydawniczy ma osobną politykę i wejścia.

## Decyzja BUILD/REUSE (#442)

Selektor offline wymaga uprawnionego PR i zgodnego fingerprintu w małym manifeście v2 z poprzedniej udanej kompilacji tego samego PR. Sprawdza archiwum, digest, dokładny job i TTL przez walidator #439. Push na main, niepełne pomiary, manifest v1 i błąd odczytu dają `BUILD`. Podłączenie do joba wymaga wiarygodnego pomiaru wejść i dostarczenia manifestu po weryfikacji APK.

## Android CI compile-only (#441 A)

Automatyczne joby android / apk (PR do main) i android_main / apk (push main) wykonują pełną kompilację ARM64 debug, kontrolę niezależnego STOP supervisora, przypięty llama.cpp/JNI, zasoby launchera, backup, rzeczywisty versionName, podpis i SHA-256. APK pozostaje w efemerycznym workspace; wynik kontroli, wersja i digest pozostają w logu, bez upload-artifact, kopii dist ani manifestu do REUSE. Cache Rust jest restore-only (save-if false); automatyczny npm post-save wyłączono w tym reusable workflow. Zachowane są weryfikowane źródła akcji zapisywane przed buildem oraz restore wrappera i modules-2; oddzielne warmup zapisują tylko zależności/źródła akcji, nie workspace APK. Dwa konkretne pliki polityki Android CI uruchamiają również rzeczywisty build i testy Rust PR, bez szerokiego triggera YAML lub wznowienia desktopu. Compile-only nie uprawnia do prune Android (#206/#437); wcześniejsze artefakty zachowują własną retencję. Pełne dowody provenance/fingerprint i BUILD/REUSE pozostają późniejszym zakresem #439/#440/#442. Trusted Release #461 pozostaje osobnym autoryzowanym procesem z niezmienioną bramką sukcesu właściwego joba.

## Kontrakt Visual Preview (#565 / #566)

Walidator v1 przyjmuje niezależnie zweryfikowaną tożsamość źródła i kontekstu przechwytywania. Obsługuje WWW i Android ARM64, sprawdza manifest, SHA-256 pakietu i PNG, strukturę PNG, ścieżki oraz retencję do siedmiu dni. APK compile-only może być użyty wyłącznie w tym samym jobie, bez publikacji; alternatywą jest istniejące zweryfikowane wydanie z rejestru. Brak dowodu lub pakietu oznacza niedostępność podglądu, nie zlecenie ponownej kompilacji. Galeria może walidować przechwycone dowody na podstawie niezależnie przypiętego digestu manifestu, bez pobierania APK.

Ten kontrakt nie uruchamia emulatora, panelu WWW, kompilacji ani uploadu, nie zastępuje walidatora BUILD/REUSE (#223/#439–442) i sam nie potwierdza autentyczności pochodzenia lub redakcji obrazów. Integracja rzeczywistych zrzutów i ustawienia retencji artefaktów pozostają w #567–569; Windows, Linux, macOS i iOS pozostają poza aktywnym zakresem. Szczegóły kontraktu i testów syntetycznych: pliki repozytorium tools/visual_preview.py, tests/test_visual_preview.py i docs/visual-preview-contract.md. Bez zmian polityki wydań i fizycznego odbioru.

### Podgląd WWW (#567)

Istniejący job Browser E2E może przechwycić rzeczywisty frontend panelu z dokładnego checkoutu w sześciu widokach, po jednym PNG desktop 1348 × 926 i mobile 390 × 844 na widok. Dane API są deterministyczne i syntetyczne; sandbox Chromium pozostaje obowiązkowy, żądania spoza jawnej listy są blokowane, a proces przechwytywania nie otrzymuje tokena GitHub ani poświadczeń aplikacji. Pierwotne podglądy PR pozostają dowodami historycznymi. W migracji #569/6D.2 nowe podglądy są przygotowane wyłącznie na jawne żądanie z chronionego main, po oddzielnej aktywacji; zwykłe PR zachowują regresje bez capture/upload. Zwalidowana seria zawiera 12 PNG, manifest v1 i SHA256SUMS; kandydat w GitHub Actions wygasa po maksymalnie siedmiu dniach. Identyfikator artefaktu i digests są w podsumowaniu joba. Limit pięciu kompletnych serii na platformę i rotacja galerii pozostają w #569; podgląd nie zastępuje testów fizycznych i nie wdraża aplikacji.

### Galeria podglądów (#569)

Konsument lokalny Visual Preview v1 przyjmuje istniejący ZIP i niezależnie zweryfikowane receipt (tożsamość CI, hash ZIP i manifestu); bezpiecznie rozpakowuje wyłącznie dozwolone PNG/manifest/SHA256SUMS. Przenośna galeria HTML filtruje platformę, ekran, motyw i wersję oraz porównuje zgodne widoki z wybranych serii. Android pozostaje odroczony do #568; końcowy odbiór #570 nadal wymaga rzeczywistych PNG obu platform. Lokalny dry-run wybiera maksymalnie pięć kompletnych zweryfikowanych serii per platforma, ważnych nie dłużej niż siedem dni i rzeczywista retencja artefaktu. Nie usuwa artefaktów, nie przedłuża TTL, nie uruchamia capture ani nie zmienia uprawnień. Zaufana integracja GitHub i egzekwowanie rotacji storage to osobne etapy #569.

#### Integracja galerii z GitHub (#569, 6C)

Adapter odczytowy przyjmuje niezależnie zatwierdzony katalog capture/source i pin SHA-256 manifestu, weryfikuje pełną listę artefaktów, dokładne run/attempt/job, poprawny checkout i pochodzenie workflow w zaufanej historii main, logi capture/upload/receipt oraz bajty pobranego ZIP. Wygasłe, niedostępne i niezatwierdzone serie są jawnie raportowane, nie pobierane; sprzeczność lub zmiana inwentarza blokuje eksport. Lokalny HTML zawiera odnośniki do oryginalnych artefaktów oraz receipt, bez dodatkowego hostingu, uploadu, uprawnień zapisu lub nowego capture. Katalog zaufania nie może pochodzić z samego ZIP. Egzekwowanie limitu storage pozostaje w 6D; #568 nadal jest obowiązkowe dla końcowego odbioru.

#### Retencja storage Visual Preview (#569, 6D)

Odczytowa bramka retencji wykorzystuje pełny uwierzytelniony inwentarz 6C, przelicza limit pięciu serii na platformę, respektuje wcześniejszy termin wygaśnięcia i chroni wskazane dowody oraz artefakty źródłowe. Pod lokalnym flock ponawia weryfikację każdego kandydata i całego kontekstu; dry-run nie uprawnia do uploadu ani DELETE. Przy pięciu seriach lub niekompletnym inwentarzu odmawia dopuszczenia kolejnego uploadu. Fizyczne egzekwowanie wymaga osobnego podłączenia wszystkich publisherów do wspólnej zaufanej bramki GitHub i potwierdzenia braku równoległych starszych writerów. Obecny prune Worker pozostaje niezależny, uprawnienia PR nie rosną; w 6D.1 nie wykonano kasowania, capture ani zmian workflow. Szczegóły granicy aktywacji: docs/visual-preview-gallery.md.


#### Wspólna bramka publikacji Visual Preview (#569, 6D.2)

Proponowana konfiguracja Browser E2E serializuje wszystkie nowe żądania publikacji w grupie visual-preview-storage-v1 bez anulowania aktywnego publishera. Publikacja wyłącznie z chronionego aktualnego main, pierwsza próba jawnego workflow_dispatch, domyślnie wyłączona (visual_preview=false, osobna zmienna ARENA_VISUAL_PREVIEW_STORAGE_ENABLED). Przed uploadem wymagane są dwie zgodne uwierzytelnione obserwacje storage, wolny slot WWW, brak innych aktywnych przebiegów Browser E2E i ponowna walidacja kompletu lokalnych PNG oraz dokładnego kontekstu CI. Zachowano contents:read/actions:read, istniejący upload z retencją 7 dni i ochronę dowodów; nie dodano DELETE. Stare reruny i inne writery nie podlegają nowej blokadzie, dlatego odrębna kontrola migracji i wyłączność publishera są warunkami aktywacji. Bez rzeczywistego capture i publikacji przy odbiorze tego PR; przy braku potwierdzenia wyłączności pozostawić aktywację wyłączoną.

#### Następca Browser E2E (#569, 6J)

Nowa ścieżka browser-e2e-v2.yml zachowuje regresje, sandbox i wspólną bramkę publikacji; poprzednia ścieżka jest wyłącznie markerem wycofania. Historyczny ID 437666506 musi zostać osobno wyłączony w GitHub po opróżnieniu kolejki. Odczyt zaakceptowanej historycznej serii pozostaje możliwy przy disabled_manually, z niezmienionym manifestem v1, ID/run/job i digestami. Nowy publisher wymaga odrębnie zatwierdzonego ID w katalogu zaufania i zmiennej ARENA_VISUAL_PREVIEW_WORKFLOW_ID, zgodności rejestru oraz wyłączenia starego ID przed capture i uploadem. Zmienna aktywacji pozostaje nieutworzona; nie uruchamiamy capture, nie kasujemy dowodów, nie rozszerzamy uprawnień. Zachować zmiany toolchain #577 podczas synchronizacji. Szczegóły migracji/rollback: docs/visual-preview-gallery.md.

#### Visual Preview — magazyn lokalny VPS (#569, 6P.1)

Przygotowany kontrakt lokalny schema 2, niezależny receipt, zapis pod flock, walidacja PNG/SHA256, atomowe zatwierdzenie serii i współdzielony renderer. Dane wyłącznie syntetyczne; limit 5 serii/platformę, 7 dni od capture, budżet aplikacyjny 1 GiB i rezerwa 11 GiB/350000 inode. Niespójność ledger/indeksu lub unknown blokuje operacje; brak fizycznego DELETE i usług. GitHub v1 historyczny bez zmian. Rzeczywisty producent zablokowany do odbioru vps-admin-tools#8/#13/#14; nie uruchamiać Agent Browser i nie dublować runtime. Szczegóły: docs/visual-preview-local-store.md.

6P.2: lokalny write-ahead journal i jawne recover_synthetic() dokańczają tylko wcześniej zatwierdzony, kompletny i nadal ważny zapis. Weryfikacja całego drzewa, niezależnych receipt i obu wersji metadanych, fsync, stabilny flock przez dirfd oraz ponowna kontrola zasobów. Częściowe dane, brak journal, tamper lub niezgodność blokują dalsze operacje. Bez usuwania serii, realnego capture i usług; rezerwa transakcji 48 MiB, limit 1 GiB pozostaje aplikacyjny.

6P.3B: magazyn lokalny otrzymuje jawną politykę dedykowanego wolumenu ext4 loop 1 GiB na /data. Oddzielna rezerwa 11 GiB/350000 inode na każdym z / i /data, kontrola rzeczywistego mount ID, backing file i fsid, własna rezerwa transakcji w wolumenie. CLI i źródłowe mount/audit/timer są wyłącznie dry-run, bez bezpośredniego pull-in przez audit, bez zapisu i DELETE. Pełny UUID i rzeczywiste limity/sandbox wymagają osobnego odbioru. Szczegóły: docs/visual-preview-volume.md. Agent Browser nadal BLOCKED.

6P.3G: naprawa grafu boot/audit po odbiorze 6P.3E. Źródłowy mount WantedBy=multi-user.target zamiast starego linku local-fs.target.wants; audit zachowuje Requisite/After i dodaje AssertPathIsMountPoint dla obu mountów. Model grafu sprawdza brak ścieżki pull-in dedykowanego wolumenu przez audit/timer, także przy triggerze audytu; wykrywa stary link. Globalny data.mount pozostaje poza zakresem. Migracja/rollback i test rzeczywistej transakcji po osobnej zgodzie; timer OFF. Szczegóły: docs/visual-preview-volume.md.

6P.4B: prywatny reader Visual Preview wyłącznie przez aktywowany systemd AF_UNIX socket, peer UID i root-owned pin operatora. Pełny inwentarz/receipt/PNG/TTL przy każdym GET/HEAD, zweryfikowany renderer w pamięci, brak zapisu i DELETE. Testy parsera, UID, zegara, transmisji, linków, współbieżności, sandbox i grafu źródłowego; rzeczywisty SSH/UID, izolacja od innych socketów i procesów writera, limity maksymalnych danych oraz zaufany zegar po restarcie są osobnymi bramkami. Szczegóły: docs/visual-preview-reader.md.

6P.4D.3 / #591: strumieniowa walidacja PNG (64 KiB compressed/512 KiB decoded) i ograniczony process-local cache pozytywnego dowodu struktury, klucz aktualny SHA256/size/dimensions. Każde żądanie nadal hashuje bieżące bajty wszystkich PNG i weryfikuje pełny inventory, receipt, lock i TTL; writer/recovery/dry-run bez cache. Regresje parsera, stale cache i nowych serii. Opt-in benchmark na /data z 120 unikalnymi PNG, cold/warm 3x dla obu endpointów, 12/12 <=20s przy 256 MiB/25% CPU/32 tasks, max 16.092s. Bez zmiany 30s deadline lub workflow, bez capture. #592–594 i rzeczywisty odbiór readera nadal wymagane. Szczegóły: docs/visual-preview-reader.md.

6P.4D.4 / #592: exact writer-owned named reader POSIX ACL, separate UID/GID and root-owned access pin. Reader/audit reject missing/mismatched policy; opened inode ACL checked before/after stored reads, including warm cache. No changes to hashes, parser, TTL or transaction order. Synthetic migration/rollback and distinct numeric UID DAC probes, 4/4 split benchmark <=20s under existing limits. #593/#594 and actual migration/combined acceptance remain required. See docs/visual-preview-access.md.

6P.4D.5 / #593: fixed SSH command and dedicated restricted login executable, no arbitrary forwarding or shell/SFTP. AF_UNIX relay authenticates local operator and systemd listener credentials, one request/EOF and bounded stream under global lock, local loopback client verifies host key and exact reader headers. Isolated/composed sshd parser checks, ssh -G, real socketpair/pipe/flock and negative tests; no actual sshd session or service activation. #594 and combined acceptance remain required. See docs/visual-preview-ssh.md.

6P.4D.6 / #594: source-only root-owned durable boot-bound lease (<=300s, attested UTC uncertainty <=2s), fsync pending fence before active grant, no overlap or implicit seed/recovery. Lower/upper qualified time for inventory/TTL; read-only kernel TIME_OK/maxerror query, per-chunk lease/TTL deadline and fail-closed reboot/rollback/expiry. Synthetic interruption/restart/reboot tests and real disposable root-owned DAC fixture on /data. No changes to host time, installed services, resource limits or retention. Combined operational acceptance still required; docs/visual-preview-clock.md.

#601 / 6P.4E.2C: single historical WWW artifact 15655962430,
independently pinned original v1 receipt, original bytes and TTL
2026-12-09T21:29:01Z. Bounded GET-only qualification and synthetic
tests, no real ZIP download/import or capture workflow change.
Separate historical ledger with stable-lock journal transition
from validated empty store, qualified UTC and root-approved
60s same-lease provider handoff. See docs/visual-preview-historical.md.
Actual import and refreshed deployment package require separate approval.

6P.4E.5A.2 / #603: purpose-bound schema 2 time state, one durable
reservation sequence for historical-import and private-serving. Strict
scope and generation gates on importer/handoff, reader and audit;
synthetic cross-purpose, reboot, recovery and transmission regressions.
No historical download, real lease or service activation in CI.

#583 etap 1: tools/release_retention.py i tests/test_release_retention.py — odczyt ograniczonych metadanych i dry-run retencji wydań 3–5, bez rezerwacji i usuwania. Kontrakt docs/deployment/release-retention-contract.md; odbiór rzeczywistych slotów i CI w kolejnych etapach.

#583 etap 2: tools/release_slots.py i tests/test_release_slots.py — chroniona blokada flock, trwały append/fsync/readback rezerwacji i preflight mountu/przestrzeni/inode; testy współbieżności oraz przerwania procesu wyłącznie w fixture. 86 wcześniejszych testów zachowano. Brak materializacji, usuwania i operacyjnego odbioru.

#583 etap 3: tools/release_lifecycle.py, tests/test_release_lifecycle.py — źródłowy rejestr v2, rzeczywiste hashowanie ograniczonych drzew, kontrola chronionych konsumentów, jawne potwierdzenia faz oraz ponowna walidacja dry-run pod wspólną blokadą. Bez fizycznej retencji; rzeczywiste dowody #584/#585 i CI w odbiorze.

#583 etap 4A: usunięto F1 (drugi nierozliczony zamiar wycofania) i F2 (brak powiązania zgody z dokładnym dry-run); 215 testów, w tym 204 zachowane. F3 wymaga rzeczywistej wyłączności writerów przez #584. Odbiór GitHub CI nadal osobno.

## Regresja CacheObservation C1 (#295)

Android i Linux używają nieblokującego inotify przez jawne odwołanie do już przypiętej pośrednio biblioteki libc 0.2.191. W Cargo.lock dodano wyłącznie krawędź zależności Workera, bez zmiany wersji, checksum, źródeł lub workflow. Syntetyczne testy sprawdzają także zapis o tej samej długości w tym samym oknie znaczników czasu, utratę watch, wyścig generacji i granice oryginalnego readbacku. Kontrola ARM64 pozostaje kompilacyjna; obsługa watch na fizycznym Androidzie do końcowego odbioru. Brak wsparcia lub uprawnień daje brak dowodu, nie obejście weryfikacji. Nie wprowadzono publikacji APK ani nowego kroku aktywacji.

## Walidacja datasetu UCI (#449)

Generator scripts/build_uci_format_dataset.py i testy
tests/test_issue_190_uci_dataset.py korzystają z istniejącego przypięcia
chess 1.11.2 i reguł EliminationBoard. Regresja sprawdza zapisane 600 rekordów,
kompletność legal_moves, format UCI, rozdzielenie pozycji i grup, odtwarzalność
bajtową manifestu/danych, trzy konfiguracje oraz szczególny przypadek en passant.
Nie są wymagane GPU, pobranie wag ani zmiana grafu zależności. Mapa wpływu
obejmuje konfiguracje eksperymentu, a lokalny wynik nie zastępuje wymaganych
kontroli GitHub. Publikacja HF pozostaje wyłączona; osobny odbiór musi
potwierdzić przypięty oficjalny SDK/CLI, zaufany publisher OIDC z main,
allowlistę danych, niezmienną wersję i odczyt SHA-256 po publikacji oraz
bezpłatność. Nie dodano workflow publikacji ani HF Jobs.


## Android Trusted Release: migracja czytników (#623 D1)

Wewnętrzny dziennik alokacji obsługuje odczyt schema 1/2/3. Schema 3 wiąże
rodzaj źródła i wersję polityki z dokładną tożsamością repozytorium, PR,
SHA źródła i workflow oraz run/attempt/job. To walidacja strukturalna,
nie dowód sukcesu CI ani zgoda na wydanie. Publiczny kontrakt V1 oraz
algorytm operation ID pozostają niezmienione.

Kolejność readers-first/writer-last: przed aktywacją należy zatrzymać nowe
operacje wydawnicze, rozliczyć istniejące, zinwentaryzować i odebrać wszystkie
aktywne czytniki oraz odciąć niezgodnych pisarzy. Dopiero wtedy osobno
zatwierdzić dokładny SHA zaufanego workflow writera, bez poszerzania OIDC.
Obecny writer odmawia schema 3. Po pierwszym trwałym wpisie schema 3
nie wolno przywracać niezgodnych czytników ani resetować licznika; zachować
całą historię i zablokować nowe alokacje. Przed tym wpisem rollback wymaga
rozliczenia operacji i potwierdzenia nieobecności schema 3. Nieznany wynik
publikacji pozostaje reconcile-only. D2/D3, rzeczywiste przełączenie i
publikacja nadal HOLD. Szczegóły: docs/worker-android-release-metadata-v1.md.


### #623 D2 — ręczna kwalifikacja compile-only

Istniejący caller Worker otrzymuje ręczne wejście exact-main z pełnym SHA i
jawnym potwierdzeniem darmowych zasobów. Guard porównuje repozytorium, event,
ref, SHA workflow, checkout i aktualny main przed dopuszczeniem, po wejściu
do joba oraz bezpośrednio przed kompilacją. Ręczna ścieżka używa istniejącego
reusable ARM64; desktop, PR Android i prune są pomijane. Automatyczne
filtry push/PR, limity, cache i istniejące narzędzia pozostają bez zmian.

Ręczne przebiegi mają odrębne grupy workflow. Wspólna kolejka joba ARM64
dla SHA ma cancel-in-progress=false i queue=max (maksymalnie 100
oczekujących; nadmiar może zostać anulowany). To kontrakt źródłowy, nie
potwierdzenie rzeczywistej współbieżności schedulera. Potwierdzenie darmowych
zasobów przed dispatch, dokładny odbiór run/attempt/job, integracja obu
bramek CI, D3 i odbiór operacyjny pozostają wymagane. Nie uruchomiono
ręcznej kompilacji, nie aktywowano writera ani wydania.

### #623 D2-B — wspólna bramka dowodów CI

Rezerwacja i preflight buildu korzystają z jednego weryfikatora rejestru.
Preflight pobiera kod z dokładnego zaufanego SHA workflow i wywołuje
wyłącznie verify-ci; nie uzyskuje możliwości zapisu. Dotychczasowe zestawy
wymaganych jobów dla Pre-release PR oraz Latest pozostają bez zmian.

Nowa, na razie wyłącznie odczytowa kwalifikacja merged-main Pre-release
wymaga trzech workflow dispatch na tym samym SHA main: Python, Rust i
Android. Weryfikuje tożsamość workflow, repozytorium i runu, najnowszy
run oraz jego dokładny attempt, job, runner i wymagane zakończone kroki.
Brak pełnych danych, nowszy nieudany run, pominięta kompilacja, niespójny
attempt lub aktywny desktop/prune oznaczają odmowę. D3 dopiero zintegruje
ten wynik z autoryzacją release i TR08-B. Nie włączono trybu wydawniczego.

### #623 D3-A — kwalifikacja źródła i model TR08-B

Odczytowa kwalifikacja merged-main Pre-release sprawdza rzeczywisty PR
z tego repozytorium i jego merge SHA oraz aktualny ref main przed
i po kwalifikacji CI. Nie nadaje autoryzacji wydawniczej. Zmiana main
przed claim oznacza STOP; niepewny wynik claim oznacza RECONCILE.
Potwierdzony claim z niezmiennym snapshotem pozwala modelowi rozróżnić
późniejszą zmianę main od zmiany tożsamości. Odwołana autoryzacja nadal
oznacza STOP. To izolowany model odczytowy, a nie aktywna ścieżka zapisu.
Obserwacja ref i zapis claim nie są atomowe. Integracja rzeczywistego
ACK claim, autoryzacji i lifecycle oraz writer pozostają nieodebrane.

### #623 D3-B — inspekcja pochodzenia lifecycle

Odczytowa operacja inspect-manual-lifecycle wiąże rezerwację schema 3
z zapisanym pochodzeniem workflow oraz dokładnym run/attempt/job.
Sprawdza rzeczywiste kroki niezależnego builda, atestacji i podpisu,
powiązany sign-intent oraz tożsamość dostępnego artefaktu. Powtarza
odczyt rejestru i main przed końcem inspekcji. Wcześniejszy lub
współbieżny claim wymaga RECONCILE; poprawna inspekcja nadal zwraca HOLD.
Metadane Actions i trwała historia nie dowodzą bieżącej zgody właściciela
ani otrzymania ACK claim przez ten sam proces. Oba tryby writera są
odrzucane przez tę operację; bez zmian przypięcia OIDC i produkcji.

### #623 D3-C — izolowany zapis lifecycle i ACK claim

Plany zapisu schema 3 są odczytowe i weryfikują aktualną rezerwację,
kolejność etapów, sign-intent, niezmienne digests oraz aktualny main.
Izolowany adapter testowy zapisuje wyłącznie w FakeGitHub; osobny
syntetyczny magazyn zgód wiąże operację, etap, wykonawcę i dokładną
treść rekordu. Przed utworzeniem referencji claim ponownie sprawdza
zgodę i main. Po potwierdzeniu odpowiedzi oraz zgodnego readback model
może zwrócić PINNED SNAPSHOT. Utrata lub błędna odpowiedź wymaga
RECONCILE; odwołanie zgody wymaga STOP. Nie ma ścieżki publikacji.
Odczyt main i utworzenie referencji nie są atomowe.

### #623 D3-D — trwała koordynacja w izolacji

Testowy magazyn zgód i prób claim korzysta z osobnych połączeń SQLite
w katalogu tymczasowym. BEGIN IMMEDIATE, synchronous=FULL i unikalny
klucz operacji zapobiegają ponowieniu próby po restarcie i konkurencji
procesów. Utrwalony ACK ma znaczenie audytowe; nowy wykonawca nie
odzyskuje prawa publikacji. Alokacja i receipt mają osobne zgody
związane z dokładną treścią rekordu. Receipt wymaga obserwacji
istniejącego wydania, tagu i wszystkich assetów. Produkcyjny writer,
rzeczywiste OIDC i wydawanie pozostają nieaktywne.

### #623 APK-5B — wspólna bramka CI i zakres zmian

Bramki rezerwacji i builda korzystają z jednego kwalifikatora CI.
Tryb diagnostyczny merged-main Pre-release wymaga exact-SHA oraz
bieżącego main; faza build dodatkowo sprawdza aktualną alokację schema 3
przed i po kwalifikacji. Scope pochodzi z porównania dokładnego commita
z pierwszym rodzicem, bez deklaracji operatora. Niepełna lista zmian
blokuje kwalifikację. Docs są wymagane zawsze, Browser E2E można
pominąć tylko dla udowodnionej zmiany wyłącznie dokumentacji Markdown;
niejednoznaczny squash/rebase wymaga Browser E2E. Wszystkie wymagane
joby i kroki muszą rzeczywiście zakończyć się sukcesem, z recheck
run/attempt. Dotychczasowy Latest pozostaje bez zmian.
Nowe fazy są odczytowe i nie uruchamiają writera ani wydania.


### #623 APK-5C — admission i oddzielna autoryzacja w izolacji

Odczytowy plan admission wiąże aktywną rezerwację schema 3,
jej oryginalny run/attempt/job, dokładne CI i aktualny main przed
buildem. Testowy adapter używa istniejącego weryfikatora RS256,
jednorazowego klucza testowego i oddzielnych trwałych zgód dla
builda, atestacji, podpisanego dowodu i recovery. Zmiana main,
CI lub cofnięcie zgody przed callbackiem zatrzymuje build.
Dowody builda i podpisanych bajtów są sprawdzane niezależnie
w syntetycznym środowisku. To nie jest rzeczywisty build APK,
autoryzacja GitHub OIDC ani uruchomienie produkcyjnego writera.


### #623 APK-5C.2 — recovery claim i receipt w izolacji

Odczytowe plany wymagają przygotowanego tagu pierwotnego źródła,
oryginalnego zestawu plików, podpisanego dowodu i nowego SHA workflow.
Testowy adapter zapisuje wyłącznie w FakeGitHub, stosując odrębne
autoryzacje claim i receipt oraz wspólną trwałą blokadę próby.
Przed zapisem referencji ponownie sprawdza dowody i autoryzację.
Brak ACK oznacza RECONCILE; poprawny ACK nie daje nowej sesji
prawa publikacji. Receipt dotyczy wyłącznie zaobserwowanego
wydania z dokładnymi assetami i nie jest operacją wydawniczą.


### #623 APK-5D — readers-first i fencing (kontrakt izolowany)

Kontrakt odczytowy wymaga kompletnej inwentaryzacji ról czytników
i writerów, zgodnej projekcji V1, dokładnego SHA czytnika, zamkniętego
admission oraz dowodu wyłączenia writerów. Przed przygotowaniem
kandydata schema 3 i przed rollbackiem do starego czytnika wymaga
rozliczenia operacji i niepewnych prób. W modelu SQLite generacja
fence rośnie przy każdym zatwierdzonym przejściu, a stara generacja
jest odrzucana także po restarcie i rollbacku. Żadna decyzja nie
uruchamia writera; writer_sha pozostaje null. Dowody aktywnych
usług i rzeczywista migracja wymagają oddzielnego odbioru.
