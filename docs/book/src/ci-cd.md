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

## Wspólny toolchain CI i VPS (#508)

Aktywne ścieżki kompilacji Workerów, testów Rust i Browser E2E oraz proof/warmup cache używają dokładnie Node.js 26.15.0 LTS, npm/npx 12.2.3 i (tam, gdzie wymagany jest Rust) Rust/Cargo 1.100.1. Instalacja npm na runnerze w prywatnym katalogu tymczasowym weryfikuje przypięty SHA-512 oficjalnego archiwum przed instalacją offline, bez lifecycle scripts i bez modyfikacji globalnego toolchainu VPS. Rust jest instalowany bezpośrednio przez rustup z dokładną wersją i bez self-update; wybór przez RUSTUP_TOOLCHAIN dotyczy tylko joba, bez dodatkowej zewnętrznej akcji lub zmian allowlisty. Wersje są sprawdzane przed właściwą pracą. Dla lokalnej sesji kompilacyjnej należy jawnie wybrać `RUSTUP_TOOLCHAIN=1.100.1` (target ARM64 już zainstalowany na VPS); nie zastępuje to preflight/admission #506.

Klucz cache Gradle v3 obejmuje faktyczne wersje Node/npm/Rust/Cargo/JDK, zweryfikowane metadane API 37.2, NDK/build-tools i dotychczasowe deklaracje oraz generator. Warmup i niezależny restore używają tego samego dokładnego checkoutu i kroków generowania co Android compile-only zamiast historycznego fixture API 36. Stary cache nie jest podszywany pod nowy; brak szerokiego fallbacku i zmiany limitu cache. Odbiór cold/warm, rzeczywistej kompilacji i fingerprintu dowodu pozostaje w #509/#342/#440. Zmiana toolchainu nie unieważnia historycznych dowodów na ich dokładnych SHA, ale nie może ich zastąpić na nowym HEAD. PR przygotowany bez ciężkiego CI, wymaga odrębnego odbioru.

Kontrakt zgodności v2/v3 (#508, C3.2): pomiar przed kompilacją akceptuje oba schematy klucza, zachowuje SHA-256 pełnego żądanego klucza w `materials.gradle_cache_key` i raportuje poza `materials` diagnostyczny obiekt `gradle_cache_request` z polami `schema` oraz `requested_key`. Nie zmienia to formatu fingerprintu #440 ani historycznych dowodów v2. Żądany klucz nie potwierdza exact HIT, pochodzenia przywróconych bajtów, seed ani rzeczywiście rozwiązanych artefaktów Gradle; seed v2 nie staje się exact HIT v3 i jego aktywacja pozostaje HOLD. Pomiar odbywa się po wygenerowaniu projektu, wyliczeniu klucza, restore i instalacji zasobów launchera, przed obowiązkowym buildem ARM64. Brak lub błąd pomiaru oznacza `BUILD`, nie REUSE. Pomiar dystrybucji Node nie zastępuje pomiaru faktycznie wybranego osobnego prefixu npm; brak jednoznacznej dystrybucji Gradle lub rozwiązanych zależności oznacza niepełne wejścia. Diagnostyczny pomiar Cargo po buildzie nie zastępuje autorytatywnego PRE-BUILD. Pełne pomiary rzeczywistych wejść, wiązanie dowodu z jobem i decyzja BUILD/REUSE pozostają w #440/#442; nie uruchamiamy ich ani nie zmieniamy workflow, retencji, uprawnień, seed lub polityki wydawniczej w tym etapie.

W zaufanym release helpery npm są pobierane z dokładnego SHA workflow, nie z dowolnego checkoutu źródła wydania. Nie zmieniono uprawnień, etapów reserve/attest/sign/publish/recovery, bramek podpisywania, wersji aplikacji ani historycznych wyłączonych ścieżek publikacji.


Etap 3A: cache npm v2 jest wyliczany po sprawdzeniu wersji z OS/arch, rzeczywistych Node/npm i SHA-256 lockfile; tylko runner-local _cacache, nie node_modules ani logi. Automatyczny cache setup-node jest wyłączony w zmienionych ścieżkach. Kompilacja Android i release przywracają wyłącznie dokładny klucz, bez zapisu npm; warmup zapisuje npm po poprawnej walidacji na main, a istniejący proof zapisuje wyłącznie syntetyczny fixture. Nie zmieniono retencji ani płatnych limitów. Oddzielny ręczny tryb toolchain_only w setup-node-source-cache wymaga expected_sha, uruchamia tylko macierz standardowych Linux/Windows, bez cache GitHub, uploadu, kompilacji, runnera VPS i dostępu do sekretów. Nie zastępuje wymaganego CI tests/docs ani APK. Przed dispatch należy zweryfikować ref i parametry, po dispatch rozliczyć rzeczywiste joby.

### LatestFirstV1 i GradleToolchainV1 (#508, C5)

C5.1B przypina Tauri CLI/Rust 2.13.0 i odtwarzalne lockfile, a C5.2B synchronizuje źródłowo Gradle 9.9.4 i AGP 9.5.3. Najnowsze stabilne wersje są kwalifikowane na podstawie oficjalnych rejestrów; build nie wybiera dynamicznego latest. Zatwierdzone wyjątki LE01–LE06 utrzymują deklarację zewnętrznego KGP 2.2.10, JDK 21, API 37.0, NDK 27.2.12479018, Build Tools 36.0.0 i Android CLI 22.0 do niezależnego odbioru. C5.2C aktualizuje dokładne przypięcia Node.js do 26.15.0 LTS; npm/npx 12.2.3 i Rust/Cargo 1.100.1 pozostają aktualne i niezmienione. Najnowszy zewnętrzny KGP nie ma pełnego oficjalnego wsparcia zestawu docelowego; migracja built-in Kotlin, pozostałe ostrzeżenia i AGP 10 wymagają oddzielnej kwalifikacji.

Wspólny helper gradle_toolchain.py i dokładnie zweryfikowany plik .github/gradle-cache/gradle-wrapper.properties synchronizują dystrybucję, jej oficjalny SHA-256, JAR i oba launchery wrappera oraz obie deklaracje AGP w wygenerowanym projekcie Tauri. Przed zmianą weryfikowane są oczekiwane wejścia i CLI z lockfile. Nieznany lub częściowo zmieniony szablon oznacza odmowę i czystą regenerację, nie swobodne zastępowanie wersji. Druga aplikacja nie zmienia bajtów. Przygotowanie jest przed fingerprintem v3 i kompilacją; schemat klucza v3 oraz diagnostyka v2/v3 pozostają bez zmian. W zaufanym release helper i pin pochodzą z dokładnego SHA workflow, bez zmiany etapu podpisu. Nowe ścieżki wejściowe należą do istniejących filtrów Android/warmup; nie ma nowego workflow ani aktywacji.

C5.2C obejmuje 11 przypięć Node w sześciu workflow, w tym wstrzymane joby Linux/Windows bez zmiany ich bramek. Helper npm nadal weryfikuje to samo oficjalne SHA-512 i używa osobnego prefixu. Klucze npm v2 i Gradle v3 zachowują algorytm i domenę; obserwowana wersja Node rozdziela stare i nowe wpisy, bez migracji lub szerokiego fallbacku. Runtime node24 lokalnej akcji GitHub pozostaje niezależny od Node projektu. Nie instalowano Node 26 na VPS ani nie uruchomiono builda; odbiór runnera pozostaje wymagany. Historyczne dowody Node 24.23.0 pozostają przypisane do poprzednich SHA.

C5.3A synchronizuje źródłowo compileSdk aplikacji 37.2 (rewizja 2, extension 24, bez preview), Build Tools 37.0.0, Android CLI 24.0 i Platform Tools 37.0.3. Oficjalne indeksy Google repository2-1/2/3 (08.12.2026) wskazują Platform Tools 37.0.4 na kanale Dev, a 37.0.3 na Stable; nie ma dynamicznego wyboru wersji podczas builda. Dokładne selektory package@version pozostają na kanale stable, a rozbieżność z odczytem source.properties oznacza odmowę. SDK 36 rev. 2 i Build Tools 36.0.0 pozostają jawnie przypiętymi wejściami zgodności biblioteki Tauri, która nadal kompiluje się na API 36. LE01 (KGP), LE02 (JDK 21) i LE04 (NDK 27.2.12479018) nie zmieniają się. LE03/LE05/LE06 mają przygotowane źródłowe aktualizacje, ale wyjątki nie są zamykane przed wykonawczą kwalifikacją.

GradleToolchainV1 zmienia tylko rozpoznaną deklarację compileSdk aplikacji na blok release(37) z minorApiLevel=2 i buildToolsVersion=37.0.0. Zachowuje targetSdk 37, wygenerowaną wartość minSdk, identyfikator, Kotlin/DSL flags, JNI i pozostałe transformacje. Nieznana lub częściowa transformacja jest odrzucana; faktyczna regeneracja i kompilacja z obecnym legacy DSL pozostają niepotwierdzone. Compile-only i warmup sprawdzają rewizje przed v3 fingerprintem; algorytm i pola v3 nie zmieniają się, zmieniają się wartości SDK oraz treść wygenerowanego Gradle. CLI i Platform Tools są dodatkowymi bramkami, nie pełnym fingerprintem zainstalowanych bajtów #629. Trusted release nadal pobiera helper i collector z dokładnego SHA workflow; zachowuje schemat dowodu v1. Attest/sign mają wyłącznie przypięte narzędzia z własnego workflow i nie uruchamiają kodu aplikacji. Brak zmian autoryzacji wydania, klucza, wersji lub bramek. Historyczny dowód API 37.0/Build Tools 36 pozostaje związany z pierwotnym SHA.

Cztery oficjalne archiwa sprawdzono do odczytu (315 916 967 B), bez rozpakowania/instalacji narzędzi. SHA-256 poniżej to własny pomiar bajtów zweryfikowanych SHA-1 wydawcy, nie nowe deklaracje wydawcy. CLI jest przyszłościowo weryfikowane obydwoma hashami przed rozpakowaniem. Dla pozostałych pakietów wykonanie nadal używa oficjalnego Android CLI i kontroli rewizji; nie jest to niezależna weryfikacja całego przyszłego zainstalowanego drzewa.

| Pakiet (Linux) | SHA-1 z Google | SHA-256 odczytanych bajtów |
|---|---|---|
| build-tools_r37_linux.zip | 70954e99f4c3d9d46ee70fa32624672fe7cd6ebe | 01af179347cbcd9c208b7f8171f7b21f6dd1d2f85bcd15e88caa51d5d7b86060 |
| commandlinetools-linux-17093898_latest.zip | 004febf4fc1c08a429c3a8bb9811ce5b48c69652 | c71a5ad028f8cd0ed744b0876beb0007f93d082a7ba3e215685bb2b6420da9d3 |
| platform-tools_r37.0.3-linux.zip | e1579b288a7ae4e9bc28dedec6a154d78b3c04ed | 214548146cadb2ca3508143d8a1d4be4c59de5bb837253e3ede89ed74cf450d1 |
| platform-37.2_r02.zip | d52b3062af96f7c4dfdca5a479cd1db33ae83762 | 17af98ec1427a1fed9ea278184aba71e53b87eca103655602f9fc64ef11ea4d3 |

Małe oficjalne pliki wrappera są przygotowane w prywatnym katalogu joba, bez repozytoryjnego artefaktu binarnego. Lokalny cold/warm przygotowuje je raz przed cold i używa tych samych zweryfikowanych bajtów offline w warm. Po buildzie kontrolowany jest rzeczywisty zapisany artefakt AGP; lista wersji Kotlin w cache jest tylko diagnostyką, nie dowodem efektywnego KGP. Przypięty SHA-256 dystrybucji chroni pobierany ZIP, nie stanowi niezależnej atestacji już rozpakowanego cache. Odbiór rzeczywistej dystrybucji, dwukrotnej regeneracji przez CLI, rozwiązanego grafu Gradle, budżetu 1 000 000 000 B, oraz cold/warm nadal wymaga odrębnej zgody. Zachować GC01–GC16, pomiary #629/#440/#442, politykę #630, wszystkie HOLD i rezerwę VPS 10 000 000 000 B. Poniższe wyniki Gradle 9.6.1 są historyczne i nie dowodzą gotowości nowego toolchainu.

### Kontrolowany odbiór Gradle cold/warm (#508, 3E)

Tryb ręczny `controlled_cold_warm` w istniejącym Gradle Warmup jest domyślnie wyłączony. Wymaga jawnego `expected_sha` zgodnego z checkoutem, gałęzi `feat/issue-508-ci-toolchain`, repozytorium i pierwszej próby. Dwa standardowe runnery Linux zachowują oddzielne zadania cold i restore; przed cold izolowany jest zastany cache Gradle, a kontrola lookup musi wykazać MISS. Klucz dowodowy zawiera SHA, run ID i pełny digest właściwego fingerprintu v3. Nie jest kluczem produkcyjnym ani dowodem BUILD/REUSE (#440). Wszystkie opcjonalne zapisy setup-node/setup-java/npm/wrapper są pomijane w tym trybie. Jedyny możliwy zapis to izolowane `modules-2` na referencji testowej, nie APK ani cache main; restore wymaga tego samego wygenerowanego fingerprintu i dokładnego HIT, negatywnego lookup zmienionego fingerprintu oraz rzeczywistego APK z Gradle offline. Nie ma publikacji, podpisu wydania ani aktywacji #576.

Bramka producenta używa funkcji inwentaryzacji i aktywnych runów wspólnego kontrolera #578 (PR #579), bez kopii kontrolera, DELETE, PAT ani rozszerzenia permissions. Weryfikuje tożsamość bieżącego runu, podwójny spójny odczyt inventory/usage, rzeczywisty limit administracyjny oraz brak innych potencjalnych writerów. Maksymalny dodatkowy budżet to 1 000 000 000 B; próg repozytorium to minimum z potwierdzonego limitu, konserwatywnych 10 GB i celu #578 7 GiB. Przed zapisem zatrzymuje daemony Gradle, sprawdza logiczny rozmiar i konserwatywny szacunek archiwum (odrzuca linki i pliki specjalne); po zapisie wymaga dokładnie jednego nowego wpisu, zgodnego scope, rozmiaru i delta usage. Niezależny restore sprawdza rzeczywisty wpis ponownie. Szacunek nie jest serwerowym twardym limitem uploadu: API nie oferuje atomowej rezerwacji przestrzeni ani wyłączności wobec wszystkich innych producentów. Niepewność, opóźnienie licznika, wyścig lub brak dostępu oznacza odmowę, nie automatyczny retry lub cleanup.

Odbiór źródłowy 3E nie upoważnia do uruchomienia. Warunki: wspólny kontroler #578 na aktualnej bazie, potwierdzony odczyt limitu (obecnie HTTP 402), odrębnie uzgodniony minimalny dostęp odczytowy tokena oraz koordynacja producentów przed rzeczywistą rezerwacją/zapisem. Obecne workflow nadal ma wyłącznie contents:read; nie zwiększać uprawnień samodzielnie. Pełny odbiór cold/warm i rzeczywisty APK z podpisem debug, SHA-256, ABI oraz regresje pozostają w #509; historyczny #342 nie jest otwierany ponownie. Ochrona dowodów #526, #576 oraz trusted release pozostaje bez zmian. Nie dodano harmonogramu ani aktywacji.

### Alternatywa cold/warm bez zdalnego cache (#508, 3E.2)

`local_cold_warm=true` (domyślnie false) jest wykluczający względem `controlled_cold_warm`; istniejące warmup/restore nie uruchamiają się w trybie lokalnym. Wymaga ręcznego dispatch dokładnego SHA gałęzi, attempt 1, standardowego ubuntu-24.04, `cache-mode: none` i rzeczywistego `ACTIONS_CACHE_MODE=none` w lokalnej akcji JavaScript po checkoucie, przed testami/setupem. `local_synthetic_only=true` jest domyślny: wyłącznie małe testy syntetyczne, bez setupu SDK, kompilacji, odczytu/zapisu GitHub Cache i artefaktów. Dopiero osobna zgoda na `local_synthetic_only=false` pozwala rozważyć rzeczywisty build. Dokumentacja GitHub opisuje scoped cache tokens dla cache-mode; w tej wersji workflow brak jeszcze dowodu jego obsługi na faktycznym runnerze. Brak zmiennej lub niezgodność oznacza odmowę.

Cold i warm mają dwa prywatne GRADLE_USER_HOME oraz dwa checkouty dokładnego SHA. Gradle 9.6.1 jest przypięty oficjalnym SHA-256 dystrybucji (jak w istniejącym wrapper warmup). Transfer ogranicza się do modules-2 i wrapper/dists, pomija locki i znaczniki GC, odrzuca linki i specjalne pliki, weryfikuje SHA-1 adresowanych artefaktów oraz manifest SHA-256 całej kopiowanej zawartości. Konserwatywnie suma dwóch logicznych kopii podczas transferu nie może przekroczyć 1 000 000 000 B; po weryfikacji cold home jest usuwany, a warm ponownie sprawdzany po zakończeniu. To kontrola snapshotu, nie twardy limit całego dysku ani limit rozrostu podczas kompilacji. Nie przechodziły żadne rzeczywiste zależności w odbiorze źródłowym. SHA-256 transferu i SHA-1 adresowania nie stanowią niezależnego audytu pochodzenia całego grafu Maven.

Warm regeneruje projekt w świeżym checkoutcie, npm i Cargo pracują offline na lokalnych zależnościach tego samego joba, biblioteki natywne z cold są przenoszone z weryfikacją SHA-256; fingerprint musi być identyczny. Gradle offline/rerunTasks z wyłączonym build cache, nowy APK, weryfikacja ABI/launcher/backup, podpis jednego debug certyfikatu (nie produkcyjny), wersja i SHA-256 w logu; brak uploadu i publikacji. Gradle offline nie oznacza systemowego odcięcia sieci wszystkim procesom. Nie jest to dowód niezależnego runnera GitHub Cache HIT; istniejący tryb 3E i wymagania #509 pozostają. Brak zależności od HTTP 402 i #578 dla lokalnego trybu bez zapisu. Brak zmian retencji, zaufanego release, uprawnień i harmonogramu.


Etap 3E.4: runner 2.338.2 przekazuje ACTIONS_CACHE_MODE tylko do handlerów NodeScriptActionHandler i ContainerActionHandler (upstream actions/runner #4538), nie do ScriptHandler zwykłego run:. Przed checkoutem sprawdzamy hosted/SHA osobnymi komunikatami; po checkoucie lokalna akcja Node24 weryfikuje prawdziwy tryb i tożsamość bez wypisywania wartości niezgodnych ani sekretów. Ciężki krok pozostaje wyłączony domyślnie; jeśli zostanie odrębnie zatwierdzony, ta sama akcja ponownie sprawdzi tożsamość i uruchomi skrypt Bash jako proces potomny z rzeczywistym środowiskiem runnera. Nie podstawiamy ACTIONS_CACHE_MODE, nie stosujemy fallbacku i nie dodajemy uprawnień. Checkout nie korzysta z GitHub Cache. Wynik hosted musi dotyczyć dokładnego SHA.

### Odbiór struktury zależności Gradle (3F.1)

Run 47351906982 na HEAD b2e3bf695a5e4f3e3469e9fb21b30a8cdffc8ee4 zaliczył cold APK 0.1.5 (podpis debug v2, wymagane biblioteki arm64-v8a, launcher, backup i SHA-256 e425df3e661859cb6d39095a1f98753c84704f67d779feb47211d1be0a6d3b1f); odmowa nastąpiła podczas inwentaryzacji przed transferem. Dokładna ścieżka błędnego wpisu nie została zapisana, więc nie przypisujemy definitywnie przyczyny temu konkretnemu wpisowi. Odczyt istniejącego lokalnego cache wykazał 718 artefaktów SHA-1, w tym 37 z nazwami katalogów krótszymi niż 40 znaków, wszystkie zgodne z pełnym hashem po uwzględnieniu zer wiodących. Kod i bytecode Gradle 9.6.1 potwierdzają SHA-1 i pełny zapis szesnastkowy; kompatybilny odczyt uwzględnia również zastany historyczny zapis kanoniczny bez zer wiodących. Nie mylić z base-36 toCompactString. Walidator wymaga dokładnego układu group/module/version/hash/file, małych znaków hex oraz pełnej zgodności SHA-1 (pełna albo kanoniczna skrócona reprezentacja tej samej wartości), bez akceptowania prefiksów/sufiksów i dowolnego częściowego paddingu. SHA-256 i SHA-1 liczone w jednym przebiegu, zachowujemy kontrolę tożsamości pliku, manifest, odmowę linków i limit dwóch kopii 1 000 000 000 B. Odmowa podaje bezpiecznie escapowaną, ograniczoną ścieżkę względną i przy przekroczeniu budżetu liczbę bajtów. Lokalny odczyt 1783 plików: 476214809 B, dwie kopie 952429618 B. Nie jest to pomiar runnera ani rzeczywisty warm proof. Brak zmian trybu CI, uprawnień, mechanizmu offline, publikacji i remote restore. Ponowny odbiór rzeczywisty wymaga odrębnej zgody; wcześniejszy cold APK pozostaje dowodem historycznym dokładnego SHA, nie dowodem APK nowego HEAD.
