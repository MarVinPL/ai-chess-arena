# CI/CD i wydania

## Audyt zależności Rust (#434)

Zmiana lockfile podlega pełnemu cargo-audit i regresji cargo test --locked --lib. Ponowny audyt 20.12.2026 na main po aktualizacjach #768, #770, #772 i #774: 0 podatności, 0 unsound, 0 yanked. Rozliczone są wszystkie wcześniejsze advisory: cookie (0.18.3), chrono (usunięty po Tauri 2.13.1, #744), proc-macro-error (brak w lockfile) i glib (0.22.11). Pozostają 3 ostrzeżenia unmaintained (zvariant, zbus_names, zvariant_derive) z keyring 4.2 przez zbus 5, wyłącznie na Linuksie, nieobecne w grafach Android ARM64, Windows i macOS; ryzyko przyjęte do czasu wydania magazynu Secret Service na zbus 6, bez wyciszeń. Szczegóły: docs/issue-434-rustsec.md. Lokalny PASS nie zastępuje CI dokładnego HEAD ani odbioru Android ARM64.

Status: dokumentacja robocza, nie potwierdza wdrożenia ani fizycznego odbioru.

Zakres: testy, kompilacja, cache, podpisywanie, wydania i rollback. Scalenie kodu nie oznacza wdrożenia.

## Kontrola dokumentacji

Workflow `docs-check.yml` używa standardowego runnera GitHub-hosted Linux, bez dostępu do VPS i sekretów, z uprawnieniami tylko do odczytu w jobie walidacji. Uruchamia lekkie regresje, kontrolę generowanych fragmentów i analizę każdego PR. HTML i natywny widok wydruku buduje selektywnie przez akcję lokalną `build-docs` z przypiętą akcją Marketplace `taiki-e/install-action`. Nie instaluje przeglądarki ani generatora PDF. Wyniki walidacji są krótkotrwałym artefaktem CI (1 dzień), a nie publikacją Pages. Workflow nie uruchamia wdrożeń aplikacji ani wydania APK. Pakiet statyczny Pages jest walidowany także na PR, ale publikacja jest dozwolona wyłącznie dla main, po pomyślnej walidacji. Pages zostało włączone osobną decyzją właściciela (#530). Job publikacji nie wykonuje kodu z checkoutu i ma odrębne minimalne uprawnienia.

## Wymagana kontrola Python (#582 / #506)

PR #596 wykorzystuje istniejące rozwiązanie źródłowe #510: stały standardowy runner ubuntu-latest w publicznym repozytorium, bez selektora VPS i tokena statusu runnera. Job tests wykonuje `python -m pytest -q tests` w świeżym środowisku dev, z tym samym limitem 15 minut; nie zastępuje testów kontrolą syntetyczną. Usunięto opcjonalne wejścia cache pip akcji setup-python, bez kasowania istniejącego cache, zmiany limitu lub polityki #578. Ochrona main nadal wymaga tests i docs dla dokładnego HEAD; lokalny wynik nie zastępuje wymaganej kontroli GitHub. Ciężkie lokalne buildy i operacyjny admission #506 pozostają niedopuszczone. Ręczna walidacja gałęzi PR nie publikuje Pages ani nie aktywuje aplikacji. Zwykły merge może uruchomić istniejące workflow main, w tym publikację Pages, Advisor i provenance; ich rozliczenie wymaga osobnego odbioru.

### Przypięte zależności Python (#609)

Wspólny [bootstrap Python](https://github.com/MarVinPL/ai-chess-arena/blob/8f195530676a56c79355ce2ec40c140dc03da25f/tools/bootstrap_python.py) przygotowuje nowy venv bez ensurepip: profil dev dla pełnej regresji Python, runtime dla fixture Browser E2E. Przypięto pip 26.3.1, setuptools 84.2.1, wheel 0.48.0, packaging 26.4, cryptography 51.0.1, pytest 9.2.0, chess 2.0.0 oraz pozostałe zależności tych profili. Bootstrap weryfikuje SHA-256 wejść i instaluje z lokalnego wheelhouse. Jedynym wyjątkiem od gotowych wheel jest zweryfikowane źródło chess 2.0.0, budowane przez PEP 517 jako pure-Python wheel; brak natywnego fallbacku i automatycznego downgrade'u. Obowiązują pip check i zgodność kompletnego inwentarza z przypięciami. Wyłączenie indeksu podczas instalacji nie stanowi izolacji sieciowej systemu. Nie zmieniono zakresu regresji, STOP, bramek podglądu ani polityki wydań. Dowody kwalifikacji zależności nie są zgodą na wdrożenie.

## Rozróżnienie przebiegów

| Workflow | Zakres widoczny w definicji |
| --- | --- |
| python-tests.yml | Pełny zestaw testów Python na standardowym GitHub-hosted; limit joba 20 minut; bez selektora VPS i zdalnego cache pip |
| worker-rust-tests.yml | Testy Rust na GitHub-hosted, z przygotowaniem zależności hosta |
| worker-multiplatform.yml | Selektywne buildy po zmianach źródeł aplikacji Worker |
| docs-check.yml | Regresje dokumentacji, kontrola wpływu, statyczny build i odrębna publikacja Pages |
| auto-label.yml (#564, #720) | Addytywne etykiety tematyczne nowych Issue i PR do main oraz etykiety stanu HOLD/BLOCKED ze znaczników w treści; bez kompilacji i publikacji |

Samo zakończenie joba kompilacji nie dowodzi podpisania, udostępnienia APK ani fizycznego uruchomienia. Stan konkretnych platform i kanałów odczytuje się z ich zatwierdzonych przebiegów i rejestru wydania. Nie uruchamiamy workflow wydaniowego w ramach dokumentacji.

## Automatyczne etykietowanie GitHub (#564)

Projektowany workflow auto-label.yml uruchamia się wyłącznie dla zdarzeń otwarcia Issue i PR kierowanego do main. Dobiera etykiety tematyczne na podstawie tytułu, a dla PR także ścieżek plików odczytanych z API GitHub. EPIC jest rozpoznawany tylko po jawnym prefiksie tytułu Issue. Skrypt dodaje wyłącznie brakujące etykiety z listy dozwolonej; nie zastępuje istniejących oznaczeń. Priorytety, decyzje dokumentacyjne, odłożenie zadań, testy fizyczne oraz decyzje o bezpieczeństwie pozostają ręczne. Nierozpoznane tematy wymagają ręcznej klasyfikacji; błędy API i potencjalnie obcięta lista plików zatrzymują przebieg.

Workflow korzysta ze standardowego runnera GitHub-hosted Ubuntu 24.04, przypiętego pełnego SHA akcji checkout, biblioteki standardowej Python i dostępnego na runnerze CLI gh. Nie wymaga nowych sekretów ani rozszerzenia polityki Actions. Token ma uprawnienia contents: read, issues: write oraz pull-requests: write. Dla pull_request_target checkout wskazuje zaufany commit bazowy, nie HEAD PR/forka; tytuły i ścieżki są wyłącznie danymi, bez interpolacji do poleceń powłoki. Nie wykonuje się kodu z PR w kontekście zapisu. Brak cyklicznych uruchomień, automatycznego etykietowania przy edycjach i zmianach HEAD oraz zmian kolejności kolejki. Ręczne korekty są zachowywane przy późniejszych edycjach; ponowienie pierwotnego przebiegu może ponownie dodać usuniętą etykietę tematyczną.

Testy jednostkowe: python3 -m unittest discover -s tests -p test_github_labeler.py -v. Przed scaleniem definicja nowych zdarzeń nie jest aktywna na main. Rzeczywisty odbiór zdarzeń Issue i PR wymaga odrębnej weryfikacji po scaleniu. Etykietowanie nie zatwierdza ani nie scala PR, nie zamyka Issue, nie uruchamia buildów Workerów i nie publikuje APK. Obowiązuje dotychczasowy proces Issue → branch → PR.

### Etykiety stanu HOLD i BLOCKED (#720)

Ten sam workflow synchronizuje dwie etykiety stanu, `HOLD` (świadome wstrzymanie lub NO-GO właściciela) i `BLOCKED` (pozycja czeka na inną), według jawnych znaczników w treści Issue lub PR do main. Działa przy otwarciu, edycji treści i ponownym otwarciu, a po zamknięciu pozycji odświeża `BLOCKED` u pozycji, które na nią czekają. Etykiety tematyczne nadal dodaje się wyłącznie przy otwarciu.

Znacznikiem jest wyłącznie cała linia zaczynająca się od `Stan etykiet:` albo `Czeka na:` (wielkość liter dowolna, dopuszczalny punktor listy i pogrubienie, np. `**Stan etykiet:** HOLD`). Linie w blokach kodu i cytatach (`>`) są pomijane. Swobodny tekst, nagłówki `Status:`, wzmianki „wszystkie HOLD pozostają” czy „decyzja GO/NO-GO” niczego nie zmieniają.

| Znacznik w treści | Skutek |
|---|---|
| `Stan etykiet: HOLD` (także `DATA HOLD`, `NO-GO`) | dodaje `HOLD` |
| `Stan etykiet: BLOCKED` (lub `ZABLOKOWANE`) | dodaje `BLOCKED` |
| `Stan etykiet: HOLD, BLOCKED` | obie etykiety |
| `Stan etykiet:` bez tych słów, np. `brak` lub `aktywne` | zdejmuje `HOLD` i `BLOCKED` |
| `Czeka na: #12, #34` | `BLOCKED`, dopóki choć jedna z pozycji jest otwarta; gdy wszystkie zamknięte, `BLOCKED` znika |
| brak obu znaczników | nic się nie zmienia; ręcznie nadane etykiety stanu zostają |

Sama linia `Czeka na:` rządzi tylko `BLOCKED`, nigdy `HOLD`. `BLOCKED` jest ustawione, gdy `Stan etykiet` zawiera BLOCKED albo choć jedna pozycja z `Czeka na:` jest otwarta. Odwołanie do samej siebie i adresy URL są pomijane; liczą się tylko odnośniki `#N` w tym repozytorium. Negacja nie jest rozumiana („bez HOLD” też doda HOLD), więc po dwukropku wpisuje się tylko nazwy etykiet albo `brak`. Gdy znacznik istnieje, treść jest źródłem prawdy: ręcznie zdjęta etykieta wróci przy kolejnej edycji, jeśli znacznik dalej ją wskazuje.

Skrypt dodaje etykiety addytywnie (POST) i zdejmuje wyłącznie `HOLD` lub `BLOCKED` pojedynczym DELETE; nigdy nie zastępuje całego zestawu i nie dotyka etykiet tematycznych, `kolejka:`, priorytetów ani decyzji. Bieżące etykiety i stan pozycji z `Czeka na:` czyta z API. Ponad 20 odnośników w `Czeka na:` albo ponad 1000 wyników wyszukiwania zatrzymuje przebieg bez zgadywania. Po zamknięciu pozycji zależne są znajdowane wyszukiwarką GitHub (`"Czeka na"` w treści otwartych pozycji); jej indeks może się spóźniać o kilka minut, a wtedy wystarczy edycja treści zależnej pozycji. Przebiegi dla jednej pozycji są szeregowane (`concurrency`). Uprawnienia, runner i checkout zaufanego commitu bazowego bez zmian; treść jest wyłącznie danymi.

W dniu wprowadzenia żadna z otwartych pozycji nie miała znacznika, więc istniejące ręczne etykiety (30 × HOLD, 6 × BLOCKED, w tym celowo brak HOLD na #704 i #709) zostają nietknięte, dopóki ktoś nie doda znacznika.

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

Kontrakt offline wiąże pomiary z dokładnym checkoutem zweryfikowanym przez #439. Fingerprint obejmuje pełne drzewo Git, rzeczywiste parametry pakietu ARM64 release oraz digesty wygenerowanego projektu, manifestu, zawartości submodułów, akcji, środowiska, rozstrzygniętych zależności i faktycznych rewizji narzędzi. Klucz Gradle #342 jest jednym ze składników. Inny commit z identycznym drzewem i kompletem identycznych pomiarów daje ten sam fingerprint. Brak lub nieznane wejście daje `BUILD`.

Zaufane zebranie pomiarów, ich powiązanie z dowodem kompilacji i decyzja o pominięciu kompilacji pozostają etapem integracji #442. Kontrakt obsługuje Android PR w trybie release. Proces wydawniczy ma osobną politykę i wejścia.

## Decyzja BUILD/REUSE (#442)

Selektor offline wymaga uprawnionego PR i zgodnego fingerprintu w małym manifeście v2 z poprzedniej udanej kompilacji tego samego PR. Sprawdza archiwum, digest, dokładny job i TTL przez walidator #439. Push na main, niepełne pomiary, manifest v1 i błąd odczytu dają `BUILD`. Podłączenie do joba wymaga wiarygodnego pomiaru wejść i dostarczenia manifestu po weryfikacji APK.

## Android CI compile-only (#441 A)

Automatyczne joby android / apk (PR do main) i android_main / apk (push main) wykonują pełną kompilację ARM64 w wariancie release (zob. [wariant APK](workery-android.md#wariant-release-apk)), kontrolę niezależnego STOP supervisora, przypięty llama.cpp/JNI, zasoby launchera, backup, rzeczywisty versionName, podpis i SHA-256. APK pozostaje w efemerycznym workspace; wynik kontroli, wersja i digest pozostają w logu, bez upload-artifact, kopii dist ani manifestu do REUSE. Cache Rust jest restore-only (save-if false); automatyczny npm post-save wyłączono w tym reusable workflow. Zachowane są weryfikowane źródła akcji zapisywane przed buildem oraz restore wrappera i modules-2; oddzielne warmup zapisują tylko zależności/źródła akcji, nie workspace APK. Dwa konkretne pliki polityki Android CI uruchamiają również rzeczywisty build i testy Rust PR, bez szerokiego triggera YAML lub wznowienia desktopu. Compile-only nie uprawnia do prune Android (#206/#437); wcześniejsze artefakty zachowują własną retencję. Pełne dowody provenance/fingerprint i BUILD/REUSE pozostają późniejszym zakresem #439/#440/#442. Trusted Release #461 pozostaje osobnym autoryzowanym procesem z niezmienioną bramką sukcesu właściwego joba.

## Testy silnika desktopowego (#873)

Job `windows` po zbudowaniu instalatora uruchamia testy `desktop_engine_server` na `windows-2022` (#873): start, ruch i STOP lokalnego silnika na atrapie serwera. Zmiana w `remote_worker_gui/src-tauri/tests/**` uruchamia ten job.

## Przypięcie Rust Cache (#335, B1)

Aktywne ścieżki Android compile-only, Android Trusted Release i Windows przypinają swatinem/rust-cache do commita `d1527c8f67ef9af357290475d4af4b0fab8f12e0` (2.9.3). Zrezygnowano z dodatkowego submodułu i cache źródeł akcji: nie wykazano korzyści względem bezpośredniego SHA. B1 nie zmienia kluczy, ścieżek ani polityki zapisu Cargo; Android compile-only pozostaje restore-only. Linux pozostaje w pauzie, trzy historyczne workflow wydaniowe są wyłączone i niezmienione. Zmiany polityki Cargo, pomiary cold/warm, izolacja nowych przestrzeni cache i odbiór #528/#578 pozostają dalszym zakresem. Przypięcie nie jest dowodem BUILD/REUSE ani zgodą na wydanie.

## Polityka Cargo (#335, B2.1–B2.2)

Kontrakt arena-cargo-v1 umieszcza pełny SHA-256 tożsamości Cargo w prefix-key przypiętej akcji, także dla fallback. Rozdziela PR i main dla Androida i Windows oraz domeny Trusted Release Pre-release i Latest. Odczyt kwalifikuje dokładny checkout, rzeczywiste wersje i commity rustc/Cargo, host, target, profil, Cargo.lock, manifest i konfigurację Cargo; dla Androida również NDK/CMake/Ninja. Nieznana konfiguracja lub brak dowodu oznacza zimną kompilację, nie szerszy fallback. Na obecnym etapie obsługiwany jest brak niestandardowego pliku Cargo config; nieczytane konfiguracje i nadpisania środowiskowe blokują cache zamiast uwzględniać poświadczenia.

Android PR i Windows PR mogą tylko odczytywać kwalifikowane registry/git. Nie cache'ują bin/target, a incremental jest wyłączony. Android main pozostaje restore-only w kontrakcie; odczyt main Android/Windows i obu kanałów wydaniowych jest jednak zablokowany do niezależnego potwierdzenia granicy cache między wykonaniem otwartego PR a zaufanym main. Sam prefix lub main workflow ref nie potwierdza izolacji. Obecny krok Cargo Trusted Release jest wyłączony; podpisywanie i publikacja nie zmieniają się. Inne mechanizmy cache nie są objęte tym odbiorem.

Pre-release nigdy nie zapisuje Cargo cache. Windows main i Latest mogą uzyskać zgodę na zapis wyłącznie po niezależnej kwalifikacji pochodzenia źródła, zakresu cache i wiarygodnego sygnału budżetu #578/#579; brak danych nie blokuje kompilacji. Lokalny kolektor nie może przyznać tej zgody, nie tworzy drugiego monitora i nie wykonuje API cache. B2.3 (#528), odbiór lokalny całości, cold/warm, aktywacja, Linux i historyczne workflow pozostają poza tym etapem. Brak dowodu rzeczywistego HIT i brak zgody na wydanie.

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

Android i Linux używają nieblokującego inotify przez jawne odwołanie do już przypiętej biblioteki libc (od 20.12.2026 0.2.192, wcześniej 0.2.191). Podbicie libc zmienia tylko wersję i checksum w Cargo.lock, bez zmian źródeł i workflow. Syntetyczne testy sprawdzają także zapis o tej samej długości w tym samym oknie znaczników czasu, utratę watch, wyścig generacji i granice oryginalnego readbacku. Kontrola ARM64 pozostaje kompilacyjna; obsługa watch na fizycznym Androidzie do końcowego odbioru. Brak wsparcia lub uprawnień daje brak dowodu, nie obejście weryfikacji. Nie wprowadzono publikacji APK ani nowego kroku aktywacji.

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

Przed kompilacją job mierzy bajty lokalnych dystrybucji SDK, NDK, JDK, Rust i zależności npm. Dla Gradle wybiera pojedynczą instalację zgodną z dystrybucją wrappera. Wpisy niezmierzone pozostają nieznane przy ocenie REUSE.

3A (#586): regresje czystego modelu lekkiego development w tests/test_light_development_contract.py nie uruchamiają SDK, Rustup, kompilacji, systemd ani sond hosta. Testy sprawdzają zamkniętą listę operacji, wiązanie i odmowę na syntetycznych danych. Wynik nie jest operacyjną zgodą na sesję. Ciężkie admission #506 pozostaje odrębne.

3B (#586): tests/test_light_development_evidence.py używa wyłącznie fabrykowanych kluczy Ed25519, deklarowanych inwentarzy, grafów zależności, wyjść i czasów. Testuje podmianę klucza, podpisu, wejścia, treści i limitów bez rzeczywistego uruchamiania narzędzi. Zachowano model i testy 3A; weryfikacja offline nie zastępuje wymaganego CI ani odbioru rzeczywistego wykonawcy.

3C (#586): tests/test_light_development_lifecycle.py sprawdza syntetyczne podpisane przejścia, podmianę tożsamości procesu i cgroup2, członkostwo, bramki checkpointów, stop, replay, CAS/odczyt i trwały HOLD w modelu. Żaden test nie uruchamia narzędzi SDK/Rustup, nie wysyła sygnałów i nie tworzy operacyjnego rejestru. Zachowano wszystkie testy 3A/3B; rzeczywista trwałość i obserwacja wymagają dalszego odbioru.

3D (#586): tests/test_light_development_persistence.py wykonuje wyłącznie fault injection w pamięci, z fabrykowanymi podpisami i danymi. Rozlicza awarie przed/po zapisie archiwum, rejestru, CAS i potwierdzeniu, podmianę anchoru, brak pełnego readbacku, replay i trwały HOLD w modelu. Testy używają lokalnego izolowanego Python z cryptography 50.0.0 na /data; nie uruchamiają wykonawcy ani prawdziwego magazynu.

3G (#586): spec transportu Cloudflare/Python 3D w docs/deployment/light-anchor-wire-contract.md. Wyłącznie projekt, bez backendu; zachowane testy 3A–3D i zmiany Visual Preview. Następna bramka to offline parity dokładnych bajtów, podpisów, CAS, czasu i syntetycznych awarii, bez realnych danych.

3H (#586): tests/test_light_development_clock_bridge.py — syntetyczne podpisy v2, oddzielne zegary, jednorazowa akceptacja pending, odrzucenie zapisu przed odczytem CAS i zmiany aktualnego headu. Zachowano domeny i 585 wcześniejszych testów. Wyniki nie potwierdzają rzeczywistej trwałości, czasu ani parytetu backendu.

3I (#586): syntetyczne tests/test_light_development_recovery_bridge.py sprawdzają końcowy readback v2, oddzielną klasyfikację restartu i awarii oraz autoryzowany preflight zmiany wyłącznie mount ID po restarcie. Zachowano wszystkie 698 wcześniejszych testów. Brak rzeczywistego CAS, rebind, aktywacji i wdrożenia.

3J (#586): zamrożono bazę 797 testów i plan implementacji/odbioru A–G w docs/deployment/light-anchor-implementation-acceptance.md. Kolejny zakres to rzeczywisty ograniczony dekoder i parytet bajtów offline, nie kolejny rozbudowany model. Wymagany odbiór CI i każda aktywacja osobno.

#586 / PR #600, package A (VP1): executable bounded offline Python/JS
wire codecs with deterministic reference-byte and Ed25519 parity.
797 original source tests preserved, 10 new tests cover 509 golden
vectors, raw uint64/Unicode/boundary checks and 63 negative cases.
No remote CI dispatch in this draft stage; full required CI remains
the separately approved 3J gate. No production data or live keys.

#586 / PR #600 VP1.1: versioned proof and authenticated HOLD
transport, independent reference-review adapters and Python/JS
signature/byte parity. 836 tests (807 preserved, 29 new), original
509 golden vectors unchanged. The decoder does not grant execution
or persist HOLD; protected writer/controller and independent CAS
remain separate acceptance gates. Full required CI deferred to 3J.

## Selektywne kompilacje Workera

Po odbiorze #381 zmiany specyficzne dla Windows, w tym icon.ico, uruchomią kompilację Windows x64. Wspólne źródła mogą uruchomić również Androida. Zmiany dokumentacji i testów pomijają obie platformy. Zmiana worker-multiplatform.yml lub android-worker-apk.yml uruchamia kontrolę Android ARM64, a sam plik workflow nie uruchamia Windows. Linux i macOS pozostają wstrzymane.

Kontrolna kompilacja Windows wymaga osobnego zatwierdzenia. Job tworzy niepodpisany EXE i SHA-256. Wysyłanie artefaktu jest ograniczone do push na main. Podpisywanie Androida pozostaje odrębne.

Git dla Windows odrzuca nazwy niektórych jednostek systemd. Zadanie sprawdza SHA zdarzenia i eksportuje bezpośrednio drzewo remote_worker_gui. Osobno pobiera metadane oraz skrypty weryfikujące setup-node. Przed zapisaniem sumy SHA-256 sprawdza format PE x64, wersję i brak podpisu. Przebieg kontrolny #48930216883 potwierdził wersję 0.1.5 na 22555f93. Docelowy workflow wymaga osobnego odbioru.

## Optymalizacja i odblokowanie cache kompilacji Windows (#635)

Job `windows` w `.github/workflows/worker-multiplatform.yml` używa przypiętej akcji `swatinem/rust-cache` v2.9.3 z `cache-targets: true` dla `remote_worker_gui/src-tauri`. Na `push` do `refs/heads/main` skrypt `scripts/cargo_cache_policy.py` weryfikuje zakres `windows-main` oraz sprawdza read-only budżet GitHub Actions Cache (`actions: read`, limit ≤ 8 GB, fail-closed przy błędzie lub przekroczeniu). Joby `pull_request` przywracają ten sam prefiks `windows-main` w trybie read-only (`save-if: false`). Kompilacja używa `npx tauri build --no-bundle -- --bin ai-chess-arena-worker` (pomija zbędne cele `staticlib`/`cdylib` na Windows) oraz best-effort wykluczenia katalogu roboczego z Windows Defender. Zmiany `scripts/cargo_cache_policy.py` i `scripts/cargo_cache_key.py` uruchamiają selektywny job `windows`.

## Inwentaryzacja cache GitHub Actions (#578, etap 2D)

Kontroler `scripts/github_cache_maintenance.py` wykonuje wyłącznie GET i przygotowuje plan dry-run; odczytuje metadane, sprawdza paginację, ponownie stan PR i inwentarz oraz obserwuje potencjalnych writerów. Nowy workflow ma wyłącznie ręczny trigger, warunek main i uprawnienia odczytowe; nie uruchamiano go. Nie ma ścieżki DELETE, automatycznego cleanup, harmonogramu ani zatwierdzonego limitu administracyjnego. Limit 10 GiB w planie cache GitHub nie jest rezerwą dysku VPS (docelowo 10 000 000 000 B, jedna fizyczna pula). Po synchronizacji z main oba tryby Python CI zachowują GitHub-hosted, przypięty bootstrap profilu dev i pełne pytest z jego venv, bez zdalnego cache pip; bootstrap wymusza --no-cache-dir w obu trybach. Ręczne isolated nie wznawia cache i nie daje nowych uprawnień. Wszystkie istniejące HOLD dla cache, wykonania i wydania obowiązują.

Od 20.12.2026 workflow ma opcjonalny tryb usuwania (wejście `delete`, domyślnie wyłączone; decyzja właściciela). Job `audit` pozostaje tylko do odczytu. Osobny job `cleanup` z `actions: write` uruchamia się wyłącznie ręcznie z main i z `delete=true`, po zakończeniu audytu. Usuwa tylko kandydatów z planu, czyli cache zamkniętych PR (`refs/pull/N/merge`). Cache main, gałęzi, tagów i otwartych PR zostają. Każdy DELETE ma dokładną ścieżkę `actions/caches/<id>`. Usuwanie jest odmawiane przy innych aktywnych runach albo rozbieżności z `cache/usage`. Podsumowanie runu podaje liczbę usuniętych wpisów i zwolnione bajty. Harmonogramu nadal nie ma.

## Lokalny build Android i profil dysku (#506 / #582)

PR #510 zachowuje testy Python na standardowym runnerze GitHub-hosted, bez selektora VPS. Profil lokalnego dysku nie jest stosowany do GitHub-hosted ani zdalnego cache. Źródłowe bramki lokalnego launchera wiążą zatwierdzony profil data-v1 lub legacy z Handoff i rezerwacją; rezerwa systemowa i rzeczywista izolacja mountów obowiązują również przy rollbacku; brak właściwego montowania oznacza odmowę/HOLD. Wykonanie wymaga nadal operacyjnego odbioru admission, a nie tylko zielonych testów syntetycznych. Nie aktywowano usług ani rzeczywistych buildów.

Aktualizacja decyzji właściciela (11.12.2026, #581 / #506): źródłowa bramka rezerwy systemowej stosuje dokładnie 10 000 000 000 bajtów (10 GB), zastępując w tej roli 11 GiB. Lokalny próg startu 10 GiB, budżety sesji i rezerwy współdzielone nadal obowiązują. / oraz /data współdzielą jedną fizyczną pulę; odrębność wymagana przez profil pozostaje niezakwalifikowana. Zmiana źródłowa nie aktualizuje uruchomionej konfiguracji VPS. Kwalifikacja wersjonowana i operacyjny HOLD pozostają obowiązkowe; bez ciężkich buildów.

#584 etap 1: tools/systemd_effective_contract.py i tests/test_systemd_effective_contract.py porównują ograniczony zredagowany snapshot efektywnej konfiguracji systemd offline; zgodność z zaobserwowanym stanem legacy nie autoryzuje wdrożenia. Kontrakt docs/deployment/systemd-effective-contract.md.

#584 etap 2: tools/systemd_candidate_preflight.py i tests/test_systemd_candidate_preflight.py — jedna skonsolidowana implementacja, zablokowane szablony, runtime przypięty do pełnego SHA i manifestu #583, preflight mountów/pojemności. 157 testów offline, systemd-analyze verify na alternatywnym katalogu fixture. Brak instalacji, uruchomienia i CI.

#584 etap 3A: tools/systemd_observer_contract.py i tests/test_systemd_observer_contract.py — ograniczone kontrakty PID/start ticks/pidfd, cgroup2, namespace i dowodu STOP, niezależny obowiązek lokalnego STOP oraz rozdzielenie HOLD #600; 275 testów offline (157 zachowanych). Brak rzeczywistej obserwacji usług, sygnałów i CI.

#584 etap 3B: tools/systemd_owned_observer.py — ograniczony kolektor, przechowywanie pidfd własnego procesu potomnego, trwały marker uzbrojenia i lokalny watchdog; 300 testów (275 zachowanych). Testy własnych procesów i fixture, bez uruchamiania jednostek. Pełny handoff/PID1 i wyłączność #583 nadal niezakwalifikowane.

Aktualizacja decyzji właściciela (11.12.2026, #581 / #584): docelowa rezerwa systemowa wynosi dokładnie 10 000 000 000 B (10 GB). / oraz /data (bind mount) korzystają z jednej fizycznej puli; pojemności i inode nie sumuje się. Wcześniejsze 11 GiB i odrębność urządzeń opisują niezmienione historyczne bramki kodu. Profil light-development wymagający odrębności fizycznej nie jest zakwalifikowany w obecnej topologii. Nie zmieniono progów, chronionych pinów, budżetów, warunków START ani STOP. Wersjonowana kwalifikacja wspólnej pojemności i osobny odbiór operacyjny pozostają obowiązkowe. Bez zmian jednostek, montowań, produkcji i aktywacji; wszystkie HOLD zachowane.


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

### #640 — zasoby zwykłego manualnego compile-only (A7/B3)

Wyłącznie zwykły manualny ARM64 na standardowym bezpłatnym efemerycznym
runnerze GitHub ma odrębną politykę bez sztywnych rezerw 10 GB i 350000
inode. Nie zmieniono globalnego RESERVE, automatycznego PR/main, warmup,
trusted release, VPS ani #631. Native bootstrap zachowuje konserwatywny
próg wejścia 6 GB dla rzeczywistych pul SDK i temp; to nie maksymalna
alokacja całego buildu. Przed setup, SDK, native bootstrap, pracami Worker,
kompilacją i po nich istniejący helper obserwuje dostępne bajty/inode,
tożsamość obrazu, mounty, SHA/run/attempt/job; współdzielonych pul nie sumuje.
Brak wiarygodnego pomiaru, brak wolnych zasobów lub błąd kroku zatrzymuje
job, nie daje PASS częściowemu APK. Są to pomiary punktowe, nie fizyczne
limity alokacji, gwarancja finalizacji po ENOSPC ani dowód kosztów.
Helper rewaliduje istniejący exact-main guard; nie ustawia automatycznie
free_resources_confirmed i nie wprowadza samodzielnego resource-probe.
Osobna kwalifikacja bezpłatnego storage, rzeczywisty manualny build i
obserwacja kolejki nadal wymagają odrębnych zgód. RELEASE NO-GO,
52/58 I-PASS i wszystkie HOLD pozostają. Bez uploadu APK, zmian writera,
rezerwacji versionCode, podpisu wydawniczego, publikacji lub aktywacji.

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


## Wspólny toolchain CI i VPS (#508)

Aktywne ścieżki kompilacji Workerów, testów Rust i Browser E2E oraz proof/warmup cache używają dokładnie Node.js 26.15.1 LTS, npm/npx 12.2.3 i (tam, gdzie wymagany jest Rust) Rust/Cargo 1.100.1. Instalacja npm na runnerze w prywatnym katalogu tymczasowym weryfikuje przypięty SHA-512 oficjalnego archiwum przed instalacją offline, bez lifecycle scripts i bez modyfikacji globalnego toolchainu VPS. Rust jest instalowany bezpośrednio przez rustup z dokładną wersją i bez self-update; wybór przez RUSTUP_TOOLCHAIN dotyczy tylko joba, bez dodatkowej zewnętrznej akcji lub zmian allowlisty. Wersje są sprawdzane przed właściwą pracą. Dla lokalnej sesji kompilacyjnej należy jawnie wybrać `RUSTUP_TOOLCHAIN=1.100.1` (target ARM64 już zainstalowany na VPS); nie zastępuje to preflight/admission #506.

Klucz cache Gradle v3 obejmuje faktyczne wersje Node/npm/Rust/Cargo/JDK, zweryfikowane metadane API 37.2, NDK/build-tools i dotychczasowe deklaracje oraz generator. Warmup i niezależny restore używają tego samego dokładnego checkoutu i kroków generowania co Android compile-only zamiast historycznego fixture API 36. Stary cache nie jest podszywany pod nowy; brak szerokiego fallbacku i zmiany limitu cache. Odbiór cold/warm, rzeczywistej kompilacji i fingerprintu dowodu pozostaje w #509/#342/#440. Zmiana toolchainu nie unieważnia historycznych dowodów na ich dokładnych SHA, ale nie może ich zastąpić na nowym HEAD. PR przygotowany bez ciężkiego CI, wymaga odrębnego odbioru.

Kontrakt zgodności v2/v3 (#508, C3.2): pomiar przed kompilacją akceptuje oba schematy klucza, zachowuje SHA-256 pełnego żądanego klucza w `materials.gradle_cache_key` i raportuje poza `materials` diagnostyczny obiekt `gradle_cache_request` z polami `schema` oraz `requested_key`. Nie zmienia to formatu fingerprintu #440 ani historycznych dowodów v2. Żądany klucz nie potwierdza exact HIT, pochodzenia przywróconych bajtów, seed ani rzeczywiście rozwiązanych artefaktów Gradle; seed v2 nie staje się exact HIT v3 i jego aktywacja pozostaje HOLD. Pomiar odbywa się po wygenerowaniu projektu, wyliczeniu klucza, restore i instalacji zasobów launchera, przed obowiązkowym buildem ARM64. Brak lub błąd pomiaru oznacza `BUILD`, nie REUSE. Pomiar dystrybucji Node nie zastępuje pomiaru faktycznie wybranego osobnego prefixu npm; brak jednoznacznej dystrybucji Gradle lub rozwiązanych zależności oznacza niepełne wejścia. Diagnostyczny pomiar Cargo po buildzie nie zastępuje autorytatywnego PRE-BUILD. Pełne pomiary rzeczywistych wejść, wiązanie dowodu z jobem i decyzja BUILD/REUSE pozostają w #440/#442; nie uruchamiamy ich ani nie zmieniamy workflow, retencji, uprawnień, seed lub polityki wydawniczej w tym etapie.

W zaufanym release helpery npm są pobierane z dokładnego SHA workflow, nie z dowolnego checkoutu źródła wydania. Nie zmieniono uprawnień, etapów reserve/attest/sign/publish/recovery, bramek podpisywania, wersji aplikacji ani historycznych wyłączonych ścieżek publikacji.


Etap 3A: cache npm v2 jest wyliczany po sprawdzeniu wersji z OS/arch, rzeczywistych Node/npm i SHA-256 lockfile; tylko runner-local _cacache, nie node_modules ani logi. Automatyczny cache setup-node jest wyłączony w zmienionych ścieżkach. Kompilacja Android i release przywracają wyłącznie dokładny klucz, bez zapisu npm; warmup zapisuje npm po poprawnej walidacji na main, a istniejący proof zapisuje wyłącznie syntetyczny fixture. Nie zmieniono retencji ani płatnych limitów. Oddzielny ręczny tryb toolchain_only w setup-node-source-cache wymaga expected_sha, uruchamia tylko macierz standardowych Linux/Windows, bez cache GitHub, uploadu, kompilacji, runnera VPS i dostępu do sekretów. Nie zastępuje wymaganego CI tests/docs ani APK. Przed dispatch należy zweryfikować ref i parametry, po dispatch rozliczyć rzeczywiste joby.

### LatestFirstV1 i GradleToolchainV1 (#508, C5)

C5.1B przypina Tauri CLI/Rust 2.13.0 i odtwarzalne lockfile, a C5.2B synchronizuje źródłowo Gradle 9.9.4 i AGP 9.5.3. Najnowsze stabilne wersje są kwalifikowane na podstawie oficjalnych rejestrów; build nie wybiera dynamicznego latest. Zatwierdzone wyjątki LE01–LE06 utrzymują deklarację zewnętrznego KGP 2.2.10, JDK 21, API 37.0, NDK 27.2.12479018, Build Tools 36.0.0 i Android CLI 22.0 do niezależnego odbioru. C5.2C aktualizuje dokładne przypięcia Node.js do 26.15.0 LTS; npm/npx 12.2.3 i Rust/Cargo 1.100.1 pozostają aktualne i niezmienione. Najnowszy zewnętrzny KGP nie ma pełnego oficjalnego wsparcia zestawu docelowego; migracja built-in Kotlin, pozostałe ostrzeżenia i AGP 10 wymagają oddzielnej kwalifikacji.

Wspólny helper gradle_toolchain.py i dokładnie zweryfikowany plik .github/gradle-cache/gradle-wrapper.properties synchronizują dystrybucję, jej oficjalny SHA-256, JAR i oba launchery wrappera oraz obie deklaracje AGP w wygenerowanym projekcie Tauri. Przed zmianą weryfikowane są oczekiwane wejścia i CLI z lockfile. Nieznany lub częściowo zmieniony szablon oznacza odmowę i czystą regenerację, nie swobodne zastępowanie wersji. Druga aplikacja nie zmienia bajtów. Przygotowanie jest przed fingerprintem v3 i kompilacją; schemat klucza v3 oraz diagnostyka v2/v3 pozostają bez zmian. W zaufanym release helper i pin pochodzą z dokładnego SHA workflow, bez zmiany etapu podpisu. Nowe ścieżki wejściowe należą do istniejących filtrów Android/warmup; nie ma nowego workflow ani aktywacji.

C5.2C obejmuje 11 przypięć Node w sześciu workflow, w tym wstrzymane joby Linux/Windows bez zmiany ich bramek. Helper npm nadal weryfikuje to samo oficjalne SHA-512 i używa osobnego prefixu. Klucze npm v2 i Gradle v3 zachowują algorytm i domenę; obserwowana wersja Node rozdziela stare i nowe wpisy, bez migracji lub szerokiego fallbacku. Runtime node24 lokalnej akcji GitHub pozostaje niezależny od Node projektu. Nie instalowano Node 26 na VPS ani nie uruchomiono builda; odbiór runnera pozostaje wymagany. Historyczne dowody Node 24.23.0 pozostają przypisane do poprzednich SHA.

C5.3B przypina najnowszy stabilny Temurin 27.0.1.1+4 (Linux x64, wydanie 18.11.2026), a LE02 pozostaje otwarty do odbioru runtime. Osiem ścieżek (compile-only, trzy warmup/proof, wrapper warmup, build/attest/sign) używa dokładnego archiwum OpenJDK27U-jdk_x64_linux_hotspot_27.0.1.1_4.tar.gz o rozmiarze 142746421 B i SHA-256 005e57ee860978acfeeff1be2b30f770664fe2b941e9b803c61c76992086d107. Oficjalny digest wydania GitHub i wszystkie bajty archiwum zweryfikowano bez instalacji lub uruchomienia. Adoptium API zwróciło 403, użyto niezależnie publicznej strony oficjalnego wydania. Istniejąca akcja setup-java z przypiętego commitu d1374f8ac74474200d16ef8ecee22c7ae7a51880 obsługuje JEP 322 i jdkfile; trusted release przypina ten sam commit zamiast ruchomego v5. Każdy przyszły job najpierw sprawdzi rozmiar/SHA-256 archiwum, następnie użyje jdkfile z force-download i cache-jdk false, po czym zweryfikuje JAVA_HOME, java/javac/keytool i pełny build Temurin przed usunięciem archiwum. Tryb synthetic-only zachowuje wszystkie warunki pominięcia instalacji. Nie zmieniono cache wrappera, akcji cache, uprawnień, schematów v2/v3 ani dowodu release v1. Historyczny POC setup-java i wyłączone workflow wydawnicze pozostają bez zmian. Gradle 9.9.4 wspiera JVM 27, AGP 9.5 wymaga co najmniej JDK 17; zgodność efektywnego KGP i narzędzi Android/signing oraz rzeczywista kompilacja wciąż wymagają osobnego odbioru. Java/Kotlin JVM 1.8 i Supervisor --release 11 pozostają niezmienione; hostowe testy Supervisor są odrębne. Nie zmienia się JNI, NDK, minSdk, targetSdk ani autoryzacja wydania.

C5.3A synchronizuje źródłowo compileSdk aplikacji 37.2 (rewizja 2, extension 24, bez preview), Build Tools 37.0.0, Android CLI 24.0 i Platform Tools 37.0.3. Oficjalne indeksy Google repository2-1/2/3 (08.12.2026) wskazują Platform Tools 37.0.4 na kanale Dev, a 37.0.3 na Stable; nie ma dynamicznego wyboru wersji podczas builda. Dokładne selektory package@version pozostają na kanale stable, a rozbieżność z odczytem source.properties oznacza odmowę. SDK 36 rev. 2 i Build Tools 36.0.0 pozostają jawnie przypiętymi wejściami zgodności biblioteki Tauri, która nadal kompiluje się na API 36. LE01 (KGP), LE02 (JDK 21) i LE04 (NDK 27.2.12479018) nie zmieniają się. LE03/LE05/LE06 mają przygotowane źródłowe aktualizacje, ale wyjątki nie są zamykane przed wykonawczą kwalifikacją.

GradleToolchainV1 zmienia tylko rozpoznaną deklarację compileSdk aplikacji na blok release(37) z minorApiLevel=2 i buildToolsVersion=37.0.0. Zachowuje targetSdk 37, wygenerowaną wartość minSdk, identyfikator, Kotlin/DSL flags, JNI i pozostałe transformacje. Nieznana lub częściowa transformacja jest odrzucana; faktyczna regeneracja i kompilacja z obecnym legacy DSL pozostają niepotwierdzone. Compile-only i warmup sprawdzają rewizje przed v3 fingerprintem; algorytm i pola v3 nie zmieniają się, zmieniają się wartości SDK oraz treść wygenerowanego Gradle. CLI i Platform Tools są dodatkowymi bramkami, nie pełnym fingerprintem zainstalowanych bajtów #629. Trusted release nadal pobiera helper i collector z dokładnego SHA workflow; zachowuje schemat dowodu v1. Attest/sign mają wyłącznie przypięte narzędzia z własnego workflow i nie uruchamiają kodu aplikacji. Brak zmian autoryzacji wydania, klucza, wersji lub bramek. Historyczny dowód API 37.0/Build Tools 36 pozostaje związany z pierwotnym SHA.

Cztery oficjalne archiwa sprawdzono do odczytu (315 916 967 B), bez rozpakowania/instalacji narzędzi. SHA-256 poniżej to własny pomiar bajtów zweryfikowanych SHA-1 wydawcy, nie nowe deklaracje wydawcy. CLI jest przyszłościowo weryfikowane obydwoma hashami przed rozpakowaniem. Dla pozostałych pakietów wykonanie nadal używa oficjalnego Android CLI i kontroli rewizji; nie jest to niezależna weryfikacja całego przyszłego zainstalowanego drzewa.

| Pakiet (Linux) | SHA-1 z Google | SHA-256 odczytanych bajtów |
|---|---|---|
| build-tools_r37_linux.zip | 70954e99f4c3d9d46ee70fa32624672fe7cd6ebe | 01af179347cbcd9c208b7f8171f7b21f6dd1d2f85bcd15e88caa51d5d7b86060 |
| commandlinetools-linux-17093898_latest.zip | 004febf4fc1c08a429c3a8bb9811ce5b48c69652 | c71a5ad028f8cd0ed744b0876beb0007f93d082a7ba3e215685bb2b6420da9d3 |
| platform-tools_r37.0.3-linux.zip | e1579b288a7ae4e9bc28dedec6a154d78b3c04ed | 214548146cadb2ca3508143d8a1d4be4c59de5bb837253e3ede89ed74cf450d1 |
| platform-37.2_r02.zip | d52b3062af96f7c4dfdca5a479cd1db33ae83762 | 17af98ec1427a1fed9ea278184aba71e53b87eca103655602f9fc64ef11ea4d3 |

C5.3C.1 wprowadza IsolatedTauriAndroidV1 jako przygotowanie do BuiltInKotlinMigrationV1: zweryfikowany crate tauri 2.13.0 (351377 B, SHA-256 ad570590a6620bd7a767910958cdc581308bef2ccae4a2b794f0347aa5169b75) zawiera dokładnie 30 plików modułu mobile/android (75405 B). Helper pobiera przypięte archiwum do prywatnego stagingu joba, sprawdza jego tożsamość z Cargo.lock, indywidualne digesty i typy plików, zapisuje wyłącznie rozpoznane źródła w gen/android/arena-tauri-android. Nie edytuje cache Cargo, lockfile, oryginalnego crate ani flag Kotlin/DSL. Manifest arena-tauri-android.inputs.toml zawiera komplet wejść i jest generowany deterministycznie; ponowna preparacja zgodnych danych nic nie zapisuje. Nieznany szablon, moduł, deklaracja, dodatkowy plik, dowiązanie, niekompletna publikacja lub rozbieżność zawartości oznacza odmowę. Odzyskanie po częściowym przygotowaniu wymaga czystej regeneracji.

Główne settings.gradle sprawdza ścisłą postać odtwarzanych przez tauri-build plików tauri.settings.gradle oraz app/tauri.build.gradle.kts i używa stałego projectDir dla :tauri-android. Nie interpretuje generowanego settings jako kodu ani nie poprawia pliku, który Cargo może ponownie zapisać. Przed buildem dopuszcza się brak obu deklaracji, ale konfiguracja Gradle i odbiór po buildzie wymagają obu i dokładnego grafu :app + :tauri-android. Przypięty manifest TOML wchodzi do istniejącego algorytmu cache v3, aktywne CLI weryfikuje bajty przed emisją klucza. Historyczny algorytm i domena v3, obsługa v2 oraz pełny klucz pozostają niezmienione; surowe deklaracje generowane przez Tauri nadal są mierzone tak jak poprzednio. Różne bezwzględne ścieżki w tych deklaracjach mogą powodować różne klucze, nigdy fałszywy exact HIT. W pomiarze wygenerowanego projektu i zaufanym kolektorze release uwzględniono pełne źródła izolowanego modułu; release pobiera helper z SHA workflow i zachowuje schemat v1, a attest/sign nie wykonują kodu aplikacji. Katalog build modułu jest wyłącznie wyjściem, wyłączonym z inwentaryzacji źródeł po kompilacji. Lokalny cold/warm pobiera archiwum raz przed cold, warm przygotowuje tę samą kopię offline. Nie zmieniono transferu 1 000 000 000 B, GC01–GC16, ani polityki #629/#630; nadal brak dowodu REUSE lub pełnego zainstalowanego grafu.

Odbiór C5.3C.1 pozostaje źródłowy: testy na archiwum i symulacji regeneracji nie są wykonaniem Tauri CLI, konfiguracji Gradle ani builda. Pełny graf modułów, rzeczywiste powiązanie projectDir, zachowanie configuration cache, Kotlin, JNI, APK i wykonawcze BKT15–BKT16 nadal wymagają osobnej kwalifikacji. LE01–LE06 i wszystkie HOLD pozostają otwarte. C5.3C.2 ma dopiero zmienić integrację Kotlin i nowy DSL w izolowanym module.

C5.3C.2 rozszerza IsolatedTauriAndroidV1 o źródłową transformację BuiltInKotlinMigrationV1. Dla dokładnego AGP 9.5.3 usuwane są wyłącznie aplikacje org.jetbrains.kotlin.android w :app i izolowanym :tauri-android, zbędny root classpath KGP 2.2.10 oraz opt-out android.builtInKotlin=false i android.newDsl=false. Oba moduły używają już publicznego compilerOptions i zachowują JvmTarget.JVM_1_8, JavaVersion.VERSION_1_8, SDK/minSdk/targetSdk, wszystkie zależności, native packaging i konfigurację ProGuard. Nie zmieniono buildSrc, RustPlugin.kt ani BuildTask.kt; kwalifikacja sprawdza dokładną znormalizowaną tożsamość RustPlugin i cztery uporządkowane mapowania ABI/arch/target z cargo-mobile2 0.23.0. Nowy DSL jest kandydatem źródłowym; zależności od nazw zadań merge JNI, afterEvaluate, rzeczywiście rozwiązany KGP i configuration cache wymagają odbioru BKT15/16. Brak dowodu, że wszystkie ostrzeżenia legacy Variant API zniknęły. AGP10 i LE01 nadal HOLD.

Kopia pochodzi z niezmienionego archiwum Cargo; tylko build.gradle.kts biblioteki ma nową kwalifikowaną sumę SHA-256 9306f71a94473b2f6bc7e6aa3ba0a712fef189f99b5ad50ea2296fbdc0fc6e72. Pozostałe 29 źródeł są bajtowo identyczne. Root Gradle ma po transformacji SHA-256 a7c3dab3e02cf898e7ad25a321843b25c49794a7a01e71aa2472301956c13648, properties b1f435385a0129f8a5df18f1ad2ddb2137f9f2f407a3f2caa1b10ff070eacda0, znormalizowany app e41dd96426a9be9112cfcb5bb9916bc83af21e8c1a6d84c4431777c1577939ab. Rozpoznanie zmiennych pól wygenerowanego app i RustPlugin nie zmienia ich rzeczywistych bajtów. Rzeczywiste, nieznormalizowane pliki nadal wchodzą do fingerprintów; manifest opisuje osobno upstream i transformację. Pełne wejścia weryfikowane przed zapisami, po przerwaniu częściowy stan odrzucany; idempotencja na zgodnym wyniku. Skorygowano kontrakt końca skryptu app/tauri.build.gradle.kts (generator tauri-build 2.8.0 kończy na znaku klamry bez LF). GradleToolchainV1 rozpoznaje wyłącznie pełną parę kwalifikowanych root/properties; aktywne ścieżki nadal wymagają osobnego verify izolowanego modułu.

Źródłowe testy nie uruchamiają CLI/Gradle/Cargo ani nie potwierdzają kompilacji JVM 1.8 na JDK 27. KGP 2.2.10 to domyślna zależność AGP, nie udowodniona wersja efektywna. Historyczne dowody, Cargo.lock, cache Cargo, gitlinki, JNI, Supervisor --release 11, GC01–GC16, schemat v3/v1 i wszystkie HOLD pozostają. C5.3C.1 w poprzednim bundle nadal jest historycznym, niezmienionym dowodem; nowy manifest nie relabeluje starej kopii.

C5.3D.1 kwalifikuje NativeToolchainMigrationV1: NDK r30 30.0.16248370, CMake 4.5.1 i Ninja 1.13.2, wszystkie najnowsze stable w sprawdzonych oficjalnych rejestrach. Archiwa Linux x64 (łącznie 805 777 263 B) odczytano do końca bez instalacji lub wykonywania: NDK 738633529 B zgodny z SHA-1 Google 5107f898313790e449e87eee2183d9a20602dee9 i obserwowanym SHA-256 753611f410d002cfcd3f3dc2ef49aad532089d3180b436c060a90bf0fcb64df2; CMake 67009694 B SHA-256 83b71181fb62b4fe8f26067a9321448572e7a43bd04ff6c7f54a24c33698f16d; Ninja 134040 B SHA-256 5749cbc4e668273514150a80e387a957f933c6ed3f5f11e03fb30955e2bbead6. Ostatnie dwie sumy zgodne z oficjalnymi digestami wydania. Nie uruchomiono bootstrapu. Przyszłe, osobno autoryzowane hosted Linux x64 buildy sprawdzają rozmiar i SHA-256 wszystkich archiwów przed rozpakowaniem; NDK także SHA-1. Instalacja odmawia nadpisania istniejącego katalogu i wymaga zapasu 6 GB ponad rezerwę dokładnie 10000000000 B przed pobraniem, następnie zachowania rezerwy. Wykonawcze potwierdzenie rozpakowania i wykrycia ręcznie przypiętego NDK przez AGP pozostaje HOLD.

Aktualizacja 20.12.2026: CMake 4.5.2 (oficjalne archiwum Kitware linux-x86_64, 66999551 B, SHA-256 0a00a79ae6bf9f829d9b88a9b1a770db7a5d6fc188cc18cdec698916ec9c257a) zastępuje 4.5.1, a llama.cpp przechodzi z b1b770d90d94cad9e9ea5b993bdbc383a522fb28 (b12359) na 055a5ff6dc75d2d1bd8b98ea808ee3dac367a904 (b13527). NDK, Ninja, API 31, ABI i JNI bez zmian. Most kompiluje się z nowymi nagłówkami (początkowo używał przestarzałych llama_decode i llama_batch_get_one; od 22.12.2026 korzysta z llama_batch_ext i llama_process, więc kompiluje się bez ostrzeżeń). Historyczny rejestr static_staging_pins.json pozostaje bez zmian. Test na fizycznym telefonie jest wymagany przed kolejnym wydaniem APK.

Pięć ścieżek natywnych (APK, trzy Gradle warmup/restore/local proof, trusted build) wybiera wspólny NDK_HOME i ANDROID_NDK_HOME, jawny ndkVersion w :app i izolowanym :tauri-android, zweryfikowany PATH CMake/Ninja i Clang r574158c. App minSdk nie zmienia się; cargo-mobile2 nadal wybiera API linkera Rust według minSdk, a llama.cpp i Supervisor zachowują jawne API31/ARM64 i istniejące źródła JNI. CMake dostaje dokładny Ninja; zachowano C++17, STL, backend CPU i limit równoległości 2. Zmieniona receptura build_embedded_llama.sh ma nowy RECIPE_SHA w android_memory_estimate.rs, bez zmiany przypiętego commitu upstream lub polityki pamięci. Wykonawcza kwalifikacja nowej tożsamości bibliotek i estymacji pozostaje obowiązkowa; nie jest to dowód dla #295. Preflight wymaga dokładnego toolchainu zamiast pierwszego katalogu NDK i stosuje dziesiętną rezerwę.

Opcjonalny silnik nord (#861): build APK (`android-worker-apk.yml`) i zaufane wydanie (`worker-android-trusted-release.yml`) po `build_embedded_llama.sh` uruchamiają `android/build_nord_engine.sh`, który pobiera dokładny commit `off-grid-ai/qwen4-phone@1dab7b5` (bez gałęzi i tagów), kompiluje `libnord_engine.so` jako plik wykonywalny PIE z NDK r30 i dołącza `NOTICE-nord.txt`. Kroki weryfikacji APK wymagają `libnord_engine.so`, a `verify_android_native.py` dopuszcza interpreter `/system/bin/linker64` tylko dla tego jednego pliku. Warmup Gradle nie buduje nord (silnik nie dodaje zależności Gradle).

Job `apk` po weryfikacji podpisu uruchamia `scripts/report_apk_size.py --require-stripped` (#380): dopisuje do podsumowania skład APK i kończy się błędem, gdy biblioteka natywna ma dane debugowania. Limitu rozmiaru nie ma, a APK nadal nie opuszcza runnera. Szczegóły są w rozdziale [Worker Android](workery-android.md#wariant-release-apk).

Aktywna obserwacja v3 obejmuje wersje CMake/Ninja/Clang/LLD i digest wybranych rzeczywistych plików natywnych, a istniejący algorytm v3 pozostaje niezmieniony. Klucze Rust cache otrzymują oddzielną tożsamość narzędzi; nie zmieniono zasad zapisu ani nie deklaruje się REUSE. Release evidence v1 zachowuje schemat, algorytm i historyczny validator, dodając aktualny digest obserwacji w native_sources i osobną bramkę rekordu przed attest. To nie jest kompletna atestacja całego zainstalowanego drzewa. #629/#630, GC01–GC16 i wszystkie HOLD pozostają. Cold/warm korzystają z jednego narzędziowego wejścia; nie pobierają ponownie NDK podczas warm ani nie poszerzają snapshotu Gradle.

Każdy aktywny wynik Worker APK podlega zipalign -c -P 16 4 oraz odczytowi ELF jako danych: AArch64 ET_DYN, wszystkie PT_LOAD wyrównane do co najmniej 16384, obecność sześciu wymaganych bibliotek (w tym Rust), kontrola kompletności DT_NEEDED wobec bibliotek APK i systemowej listy API31 z NDK. Limit odczytu pliku APK i łącznych nieskompresowanych bibliotek wynosi 200 MiB; przekroczenie oznacza odmowę i ponowną kwalifikację, nie pominięcie kontroli. Kontrola ZIP dotyczy bibliotek nieskompresowanych; zachowano legacy packaging i ekstrakcję. Nie dowodzi to zgodności symboli z konkretnym API ani działania na urządzeniu 16 KB. Supervisor ma osobny wymagany zestaw i istniejące --release 11. Trusted attest/sign pobierają wyłącznie weryfikator z dokładnego SHA workflow, nie instalują NDK i nie wykonują kodu źródłowego aplikacji ani zawartości bibliotek. Wszystkie uprawnienia, warunki autoryzacji i kolejność sprawdzania przed podpisem pozostają. Wyłączone historyczne workflow bez zmian. C5.3D.1 jest wyłącznie odbiorem źródłowym; brak aktualnego builda, CI, APK, faktycznego runtime NDK/Clang, testu urządzenia oraz pełnej eliminacji W14. LE04 nadal HOLD wykonawczy.

C5.3E.1 realizuje wyłącznie W01/W12 kontraktu WarningResolutionV1 na podstawie C5.3D.1. Oficjalny szablon app/proguard-rules.pro (750 B, SHA-256 56fd960cf225f6ca40f982b13a5dbb0d8bc3dfde13ff76422825c6070d0a1890) i oryginalny consumer-rules.pro biblioteki (984 B, SHA-256 07ae2ffe37f0f484c46401f510ef003e1bbe9f708d1d2597546c729eb9956cca) pozostają identyczne. Zachowano publiczne API consumerProguardFiles i proguardFiles oraz pierwotny wybór fileTree z wykluczeniem build/**; konfiguracja release odmawia, gdy efektywny zbiór plików app nie jest dokładnie znanym plikiem. Helper sprawdza jego bajty, dodatkowe fizyczne reguły poza build, kompletne wejście modułu, nowy manifest i dokładne hashe wyjść. Nie podąża za linkami do generowanych zasobów podczas inwentaryzacji; rzeczywisty zbiór fileTree musi potwierdzić Gradle. Usunięto jedynie historyczny blok android.proguard.failOnMissingFiles=false wraz z komentarzem uzasadniającym stary workaround; nie zastępowano brakujących plików pustymi regułami ani nie wyłączano optymalizacji release. Nowe properties SHA-256 e2ebb80443420e1b25510aa8a6e515c8ab7a80a8aba0052c5f96e31c26bea554; app normalized SHA-256 b9ab466d4357f53b3126cda3b5371c9ceee85a50c27838e43c23ae7427f93f38.

W12 zmienia wyłącznie przypisanie superclass w izolowanym PluginHandle.kt na checkNotNull z jawnym komunikatem, nie zmienia kolejności pętli ani indeksowania metod, adnotacji, publicznego API, JNI i reguł refleksji. Oryginał SHA-256 8702cd161bae59c3ae253780cdd834a2a3da7c9726f13cef4dcaeb5b7af29171; lokalny wynik f0caf712351240a3455c882499068d081b748ed7709db383acb6194d4068f0e6. Nieoczekiwany null kończy indeksowanie błędem zamiast niepełnego indeksu; normalna hierarchia klas zachowuje semantykę. Oryginalny crate i Cargo.lock pozostają niezmienione. Manifest i rzeczywiste pliki wchodzą do dotychczasowych fingerprintów bez zmiany algorytmów v3/v1. W01/W12 nadal wymagają realnego odbioru Gradle/R8, KGP oraz testów refleksji, JNI i APK. W10/W11/W13, graf JNI, LE01–LE06 i wszystkie HOLD poza zakresem. Brak wyciszania ostrzeżeń i brak wykonania kompilacji.

C5.3E.2 kwalifikuje wyłącznie W10 w izolowanym AppPlugin.kt. Oryginał SHA-256 38087483770c76263ddea51a609fad1138670f1ae100bf1ff1d705821bc13ae7; wynik fa9153f2381ade52ff3e907caa174ae1e23a05eeada86e5a9d1dd96b3afc8b35. Jedyna zmiana zastępuje Activity.onBackPressed() bezpośrednim wywołaniem onBackPressedDispatcher.onBackPressed() na AppCompatActivity, do którego już rzutuje konstruktor przy rejestracji callbacku. Zachowano wyłączenie callbacku przed delegacją, updateCallback po pomyślnym powrocie, propagację wyjątku bez dodatkowego catch/finally, historię WebView, priorytet listenera back-button, payload canGoBack, rejestrację lifecycle i kolejność callbacków. Nie dodano nowego callbacku ani ponownej rejestracji. Nie zmieniono W11, W12, reguł ProGuard ani JNI.

Kwalifikacja źródłowa obejmuje zadeklarowaną bibliotekę AppCompat 1.6.0/Activity 1.6.0 oraz zadeklarowane przez aplikację AppCompat 1.7.1/Activity 1.10.1. Oficjalne archiwa źródeł zweryfikowano z SHA-256 wydawcy; ComponentActivity.onBackPressed deleguje do tego samego dispatchera. W 1.10.1 dispatcher najpierw obsługuje inProgressCallback i zeruje go przed wywołaniem, w przeciwnym razie wybiera ostatni włączony callback; obie ścieżki zachowują ten sam dispatcher i fallback AndroidX. Przypięte źródła MainActivity, TauriActivity i WryActivity nie nadpisują onBackPressed. Wry 0.58.2 ma osobne wywołanie legacy Back poza zakresem W10; nie modyfikowano go i nie uznano wszystkich ostrzeżeń Back za usunięte. Efektywny graf AndroidX, ewentualne dodatkowe override w rzeczywiście wygenerowanym projekcie, gest predictive Back, obsługa wyjątków i kolejność callbacków na urządzeniu wymagają osobnego odbioru wykonawczego WR16. Manifest izolowanego modułu wiąże upstream i nowy digest; historyczne dowody, Cargo.lock, cache Cargo, GC01–GC16 i wszystkie HOLD pozostają. Brak builda, instalacji lub uruchomienia Kotlin/Android.

Aktualizacja 22.12.2026 (#402): kontrakt WarningResolutionV1 obejmuje też W14 i W15. Ostrzeżenia znikają przez usunięcie przyczyny, bez filtrów i flag wyciszających.

- **W14:** w izolowanym `Plugin.kt` usunięto pięć przestarzałych, pustych zdarzeń bez argumentu (`onPause`, `onResume`, `onRestart`, `onStop`, `onDestroy`) i ich wywołania. Zdarzenia z argumentem `Activity` zostają bez zmian. Skrypt odmawia, gdy którykolwiek plugin w archiwum nadpisuje usunięte zdarzenie.
- **W15:** `:app` i `:tauri-android` kompilują Javę i Kotlin do wersji 17 zamiast 1.8, a `buildSrc` ma jawny cel 17 dla obu kompilatorów. `minSdk` się nie zmienia, bo D8 dostosowuje bajtkod do starszych Androidów.
- `apksigner` w buildzie APK i w zaufanym wydaniu dostaje `--enable-native-access=ALL-UNNAMED`. Java wymaga tej zgody dla biblioteki Conscrypt i w przyszłych wersjach bez niej ją zablokuje.
- Budowa llama.cpp ma `GGML_CCACHE=OFF`, bo CI nie używa ccache.
- Testy `LlamafileRuntime` zamykają wątek nadzorcy. Wcześniej zostawał do końca przebiegu i każdy późniejszy `fork()` w testach ostrzegał przed zakleszczeniem.

Ostrzeżenia spoza naszego kodu zostają widoczne:

| Ostrzeżenie | Kiedy zniknie |
| --- | --- |
| `onBackPressed` i `databaseEnabled` w plikach generowanych przez Wry 0.58.2 | poprawka w Wry (0.58.2 jest najnowsza) |
| „Deprecated Gradle features” (`Configuration.setVisible` w pluginie Kotlina dołączonym do AGP 9.5.3) | AGP dołączy nowszy plugin Kotlina albo podniesiemy go sami w osobnej zmianie |
| „Detected Java 27, but Gradle 9.9.4…” z Tauri CLI 2.13.1; Gradle 9.9.4 obsługuje Javę 27 | poprawka w Tauri CLI (2.13.1 jest najnowsze stabilne) |
| `Buffer()` w `actions/download-artifact@v8` | poprawka w tej akcji |
| podpowiedź gita o nazwie domyślnej gałęzi w `actions/checkout` | Git 3.0 |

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

#### C6.0B.2 — HostedDiskAdmissionV1 / HostedExecutionIsolationV1 (lokalny kandydat)

Dla repozytorium i gałęzi feat/issue-508-ci-toolchain oraz PR #577 joby nieobowiązkowe Browser E2E, Gradle warmup/restore, wrapper warmup, setup-node cache, Worker detect/Android caller i sam reusable APK oraz Rust tests mają odmowę wykonania. Dotychczasowy warunek selekcji Android zachowano: pominięty detect nie dopuszcza callerów, callee ma niezależną bramkę. Inne gałęzie i harmonogramy main zachowują dotychczasowe warunki. Wymagane tests i docs pozostają rzeczywistymi jobami; oba deklarują cache-mode:none (także dla innych zdarzeń tych dwóch jobów, które nie deklarowały remote cache). Docs na kontrolowanym zakresie nie uploaduje patcha, walidacji ani Pages package. Nie zmieniono bramki deploy ani branch protection. Pierwszy push wymaga osobnego odbioru rzeczywistych checks, nie zastępuje się ich pominiętym jobem lub dispatch.

Tryb hosted_mode domyślnie disabled. Do ręcznego odbioru na standardowym ubuntu-24.04 istnieją synthetic, configure i cold-warm. Stare flagi remote/local nie mogą samodzielnie uruchomić kontrolowanego odbioru; nie są traktowane jako autoryzacja. Weryfikacja obejmuje exact SHA checkoutu i workflow, repo, ref, run/attempt, rzeczywiste runner-provided ACTIONS_CACHE_MODE=none, OS/architekturę i tożsamość obrazu. Synthetic nie instaluje toolchainu, nie kompiluje i raportuje tylko stan. Configure ma dwie niezależne regeneracje i oddzielne homes, sprawdza realnie wygenerowane deklaracje (nie tworzy ich sztucznie), wykonuje zadania konfiguracji i dry-run grafu, nie wytwarza APK. Jeżeli generator nie dostarczy kompletnych deklaracji przed tym etapem, następuje odmowa; wymaga to odbioru wykonawczego. Cold-warm zachowuje jeden cold i jeden warm na tym samym runnerze, offline Gradle, istniejące fingerprinty, budżet dwóch kopii i weryfikację APK. Brak uploadu, remote cache i REUSE w trybach C6.

Helper hosted_disk_admission.py mierzy wolne bajty/inode, st_dev oraz mountinfo dla workspace, temp, SDK, toolcache i home; agreguje przewidywane jednoczesne alokacje per device, bez podwójnego liczenia bind mountów. Zachowano rezerwę 10000000000 B, bootstrap 16000000000 B oraz wspólny budżet snapshotu 1000000000 B. Dodatkowa kontrola kopii uwzględnia rozmiar bloków i inode, nie zastępuje manifestu snapshotu. Przed setup, bootstrap, configure, cold, snapshot, warm i przy checkpoint/final sprawdzane są właściwe bramki. Checkpoint nie jest twardą kwotą ani gwarancją braku chwilowego spadku rezerwy. Wersja lokalna ma pusty rejestr zatwierdzonych profili obrazu i limitów szczytowych, więc configure i cold-warm odmawiają przed instalacją. H03/H04: kandydaci do sprzątania mają zerowy kredyt, wyłącznie raport; nie ma implementacji usuwania katalogów obrazu. Wymagane są osobne dowody obrazu, rzeczywistych filesystemów, zależności i własności ścieżek, dokładnego zakresu bezpiecznego odzysku oraz szczytowych limitów przed dopuszczeniem usuwania lub ciężkiego trybu. Nie dopuszcza się dowolnego profilu z wejścia dispatch ani środowiska. H05–H10 i HE pozostają do odbioru na konkretnym runnerze, brak pomiaru szczytu, brak rzeczywistego CI; wszystkie HOLD zachowane. Brak zmian toolchainu, cache Cargo, release trust, ustawień repo lub produkcji.

#### C6.0B.5 — HostedSyntheticQualificationV1 / NdkPreinstalledQualificationV1

Wyłącznie tryb synthetic rozszerza istniejące inventory o pomiary drzewa obrazu i raport HS01–HS16/NQ01–NQ10. Bramka tożsamości repozytorium, ref, dokładnego SHA checkoutu i workflow, runnera, obrazu, pierwszej próby oraz faktycznego cache-mode:none pozostaje przed odczytem. Helper nie wykonuje narzędzi z obrazu, nie pobiera archiwów, nie instaluje, nie kopiuje, nie usuwa i nie wysyła artefaktów. Przy niespełnionej rezerwie początkowej zwraca raport HOLD bez skanowania drzew. Porównuje tożsamość filesystemów, mountpointów i rozmiar bloków przed/po. Brak stabilności lub rezerwy powoduje odmowę; obserwacja poniżej 16 GB nie jest kwalifikacją bootstrapu. Statusy HS14/HS15 opisują wyłącznie kontrakt źródłowy i zaobserwowany tryb cache; rzeczywiste skutki całego joba wymagają późniejszego odbioru.

Kandydaci .NET, Haskell, Swift i Julia oraz wersjonowane katalogi nieprzypiętych platform/NDK w kanonicznym Android SDK są tylko inwentaryzowani. Wymagane SDK36/37.2 oraz NDK r30 nie są kandydatami. Inwentaryzacja używa st_blocks*512 i deduplikacji st_dev/st_ino w obrębie pojedynczego drzewa, raportuje rozmiary logiczne, liczbę inode, właścicieli, hardlinki, symlinki i granice mountów. Nie podąża za symlinkami; nie przekracza zagnieżdżonych mountów, również bind na tym samym urządzeniu. Pomiary poszczególnych drzew nie sumują się do gwarantowanego odzysku; reflinki, linki zewnętrzne, zależności pakietów, własność i zmiany w trakcie odczytu wymagają dalszej kwalifikacji. Zawsze reclaim_credit=0, decision=HOLD. Nie ma implementacji usuwania. Metadane source.properties czytane są w ograniczonym zakresie, bez uruchamiania binariów. Brak wymaganej wersji lub odmowa odczytu jest jawna. Ścieżki programów z PATH mają status OBSERVED_PATH_ONLY, nie są pomiarami wersji ani integralności.

NDK r30 otrzymuje ograniczony, deterministyczny digest HS-tree-v1: uporządkowane rekordy JSON ścieżek względnych, typów, mode, rozmiarów plików, SHA-256 zawartości, tekstu symlinków i relacji hardlinków w drzewie. Dla niepełnego/niestabilnego odczytu digest nie jest publikowany jako kompletny. Linki klasyfikowane są leksykalnie, nie jest to dowód poprawności całego łańcucha. Raportuje się zgodność wybranych przypiętych plików NDK_INPUTS oraz obecność ścieżek Clang/LLD i wrapperów/sysroot API24/31. Nie powtarza się pobierania archiwum 738633529 B; dotychczasowe SHA-1/SHA-256 archiwum pozostają referencją, ale brakuje referencyjnego manifestu jego zawartości w tym samym schemacie. NQ04–NQ09 pozostają HOLD; nie ma prawa użycia, reinstalacji, nadpisywania ani integracji do fingerprintów na podstawie samego digestu drzewa.

Granice obserwacji (nie limity admission): wspólny deadline 420 s, do 600000 wpisów łącznie, do 200000 na drzewo, głębokość 64, do 12000000000 odczytanych bajtów hash, do 128 wpisów pakietów na rodzinę i 512000 B raportu. Przekroczenie, brak uprawnień, zmiana inode lub nieoczekiwany typ daje PARTIAL/HOLD zamiast fikcyjnego pomiaru. Nie jest to twarda kwota I/O ani dowód atomowego snapshotu. Raport wiąże run/attempt, źródło, obraz, przed/po, statusy HS/NQ i SHA-256 kanonicznego JSON bez pola report_sha256. Wyłącznie log: BEGIN, numerowane PART do 8000 znaków i END; pełne odtworzenie i ponowne przeliczenie digestu są wymagane. Niepełne logi nie są dowodem. Obserwacja nie gwarantuje szczytowej pojemności faz setup/configure/cold/warm. QUALIFIED_PROFILES nadal pusty, H03/H04/H08 i wszystkie HOLD zachowane. Rezerwa 10000000000 B, bootstrap 16000000000 B, budżet dwóch kopii snapshotu 1000000000 B bez zmian. Brak nowego wykonania hosted, builda, instalacji, CI, push i zmian produkcyjnych; tylko regresje syntetycznych fixture lokalnie.

## Korekta wymaganych checks C6.1R (#508)

Pierwszy zatwierdzony push kandydata #577 potwierdził pominięcie nieautoryzowanych jobów kompilacji i cache. Dwa joby tests zatrzymały się na imporcie yaml podczas kolekcji, a docs na bramce pięciu brakujących rozdziałów, przed buildem mdBook. Korekta źródłowa dodaje PyYAML 6.0.4 wyłącznie do requirements-test.txt, z hashami oficjalnych niewycofanych wheel, bez sdist; zachowuje dotychczasowe przypięcia i wheel-only bootstrap. Test dokładnej deklaracji profilu dev uwzględnia dodatkową zależność. Uzupełniono rozdziały rzeczywiście objęte zmianami oraz dokumentację profilu dev. Nie zmieniono wymaganych checks, impact gate, izolacji workflow, polityki cache ani QUALIFIED_PROFILES. Lokalna regresja nie zastępuje przyszłego odbioru CI; wszystkie HOLD poza zatwierdzonym zakresem pozostają.

## C6.2R.1 — przekazanie kontekstu cache-mode (#508)

Pierwszy synthetic run 48932599734 dla HEAD 9238a3f0b06ae7cd60fa1537647252bf9d4dd9ed potwierdził rzeczywisty cache-mode:none w akcji JavaScript, ale zatrzymał inventory i final w kroku run na braku ACTIONS_CACHE_MODE. Zgodnie z kontraktem GitHub zmienna ta jest dostępna dla akcji JavaScript i Docker, nie dla kroków run (także w composite). Korekta źródłowa dodaje do istniejącej akcji gradle-local-cache-gate dwie jawne fazy inventory/final, dopuszczalne tylko w trybie synthetic. Każda osobno sprawdza istniejący kontekst, SHA checkoutu i workflow oraz dodatni numeryczny identyfikator run; dopiero wtedy uruchamia python3 -I -B scripts/hosted_disk_admission.py z dokładnie wybraną fazą, jako proces potomny bez powłoki, z niezmienionym środowiskiem akcji i bez eksportowania zmiennej do innych kroków. Niezależna weryfikacja Python pozostaje bez zmian. Błąd startu, sygnał lub niezerowy status dziecka powoduje odmowę; znacznik sukcesu inventory powstaje dopiero po statusie 0. Final jest wykonywany warunkowo zawsze dla synthetic, bez zastępowania wcześniejszego błędu sukcesem.

Istniejące testy fixture pozostają przed inventory. Ścieżki inventory/final dla pozostałych trybów zachowują dotychczasowe wywołania run; naprawa ich przekazywania kontekstu nie jest częścią tego etapu. Setup, checkpoint, configure, cold-warm, kwalifikacja pojemności i NDK pozostają HOLD. QUALIFIED_PROFILES nadal pusty; nie zmieniono cache-mode:none, rezerwy 10000000000 B, bootstrapu 16000000000 B ani budżetu snapshotu 1000000000 B. Regresje sprawdzają rzeczywiste dziedziczenie syntetycznego środowiska w lokalnym procesie testowym i odmowę niezależnej bramki Python, nie uruchamiają inwentaryzacji hosta ani rzeczywistych buildów. Odbiór GitHub-hosted wymaga osobnego zatwierdzenia po przejściu wymaganych checks nowego HEAD. Nie dodano zdalnego cache, uploadu, zmian produkcyjnych ani mechanizmu odzyskiwania przestrzeni.

## C6.2R.4D — statyczny model rozliczeń stagingu (#508)

Kontroler źródłowy static_staging_controller.py i zamknięta lista static_staging_pins.json wiążą 16 przypiętych archiwów z hashami istniejących manifestów C6.2R.4C.1. Model weryfikuje tożsamość manifestu, typy, rozmiary, tryby, strukturę katalogów oraz wewnętrzne cele dowiązań bez dostępu do docelowych ścieżek systemu plików. Oddzielny ograniczony odczyt strumienia może zweryfikować dokładny rozmiar i SHA-256 archiwum. Model rozlicza przed planowanym zapisem każdy wpis, archiwum i budżet pomocniczy, w kolejności malejących rozmiarów archiwów; nie zwalnia modelowanego archiwum przed kompletnym drzewem. Odmowa zatrzaskuje błąd. Limity rozliczeniowe 6000000000 B i 65000 wpisów obejmują 100000000 B oraz 2000 wpisów pomocniczych; przy bloku 4096 B szczyt wynosi 4896821504 B i 59614 wpisów. Nie są to limity fizycznego systemu plików.

Moduł nie ma wykonawczego wejścia CLI, transportu sieciowego, adaptera zapisującego/rozpakowującego, publikacji SDK ani operacji sprzątania rzeczywistego środowiska. Zwraca MODEL_ONLY / HOLD; testy izolowane używają małych syntetycznych manifestów i strumieni. Przyjęte manifesty są dowodami statycznej zawartości archiwów, nie poświadczeniem instalacji. Brakuje niezależnej kwalifikacji fizycznej alokacji, narzutu metadanych i zapisów innych procesów oraz bezpiecznego adaptera kontrolowanych zapisów i finalizacji. Nie zmieniono istniejących workflow, profili, bramek, limitów 10/16/1 GB ani polityki cache-mode:none. QUALIFIED_PROFILES pozostaje pusty; setup-only, configure, cold/warm, ponowne użycie i wdrożenia pozostają HOLD.

## C6.2R.4E.1 — adapter testowy stagingu (#508)

Moduł static_staging_fixture_adapter.py ćwiczy kontrakt E1–E6 wyłącznie w pamięci, z małymi syntetycznymi przypięciami (maksymalnie 4 sztuczne archiwa, 64 wpisy, 65536 B danych). Wykorzystuje istniejący StaticStagingLedger bez zmiany jego kodu lub rejestru. Sztuczny format JSON zawiera bajty plików zapisane szesnastkowo; nie jest parserem ZIP/TAR ani adapterem zapisu do systemu plików. Wymaga pełnego hasha zawartości w manifestach fixture, zgodności rozmiarów i kolejności oraz rozliczenia przed kopią bajtów w pamięci. Brak lub niejednoznaczność trybu katalogu, nieoczekiwany wpis, dryf tożsamości i przerwany zapis powodują odmowę. Niepotwierdzone zwolnienie nie obniża rozliczenia; sprzątanie usuwa tylko dokładnie rozpoznane dane wirtualnego katalogu, bez zmiany terminalnego błędu. Końcowy wynik ma oznaczenie FIXTURE_ONLY, bez fizycznego receipt.

ET01–ET12 sprawdzają ścieżki pozytywne i negatywne na fixture. Obserwacje pojemności, inode, własności, urządzenia i mountu są symulowane; nie potwierdzają fizycznej izolacji, atomowości, trwałości po awarii ani ochrony dysku runnera. Operacyjna bramka zawsze odmawia, niezależnie od przekazanych dowodów. Brak wejścia CLI, transportu, rzeczywistych zapisów archiwum, instalacji lub wywołań procesów. Wszystkie HOLD, pusty QUALIFIED_PROFILES i limity 10/16/1 GB oraz model 6 GB/65000 wpisów zachowano. Fizyczne dopuszczenie i rzeczywisty adapter systemu plików nadal niezaimplementowane i wymagają osobnego odbioru.

## Fizyczna kwalifikacja stagingu SDK/NDK (#631)

Workflow `android-staging-qualification.yml` (pull_request ze zmianą skryptu, rejestru przypięć lub samego workflow oraz workflow_dispatch; tylko PR z tego repozytorium; `permissions: contents: read`, bez sekretów, cache i publikacji) uruchamia `scripts/hosted_physical_staging.py` (PhysicalStagingQualificationV1) na standardowym runnerze `ubuntu-24.04`, darmowym dla publicznego repozytorium. Skrypt pobiera 16 archiwów z `static_staging_pins.json` w kolejności kontrolera, weryfikuje rozmiar i SHA-256 (`verify_archive`), rozpakowuje je i porównuje liczbę katalogów, plików, dowiązań oraz bajty logiczne z przypięciami.

Granice są fizyczne, egzekwowane przez system plików, nie przez model:

- A = 6000000000 B: pula stagingu to w pełni prealokowany (`posix_fallocate`, sprawdzenie `st_blocks`) obraz ext4 montowany przez loop z `nosuid,nodev,noexec`; zapis ponad pulę kończy się ENOSPC i nie zajmuje dysku runnera.
- J = 65000 i-węzłów: `mkfs.ext4 -N` na puli (ext4 zaokrągla w górę do grupy).
- E = 64 MiB i K = 256 i-węzłów (+2 pliki obrazów na hoście): osobny obraz ext4 na dziennik zdarzeń.
- Admission przed alokacją na urządzeniu `RUNNER_TEMP`: `F >= max(16000000000, 10000000000 + A + E + 32 MiB sondy)` oraz wolne i-węzły > K.

Każda ścieżka zapisu jest sprawdzana: brak dowiązań w rodzicach, właściwe urządzenie montowania, brak dryfu mountu/urządzenia puli; archiwa zip i tar odrzucają ścieżki bezwzględne, `..` i dowiązania wychodzące poza drzewo. Sondy fail-closed na małej puli 32 MiB / 128 i-węzłów potwierdzają fizyczne ENOSPC dla bajtów i i-węzłów bez zmiany wolnego miejsca hosta, usunięcie częściowego pliku po SIGKILL procesu piszącego oraz odmowę zapisu poza pulą. Sprzątanie odmontowuje i usuwa wyłącznie obrazy utworzone przez dany run (sprawdzenie `losetup -j`) i weryfikuje powrót wolnego miejsca hosta (tolerancja 512 MiB na zapisy runnera, bez kredytu). Kredyt za sprzątanie obrazu runnera pozostaje zerowy.

Raport kanoniczny JSON wiąże repozytorium, SHA, workflow, run/attempt/job, `ImageOS`/`ImageVersion`, mounty, stan przed/po i szczyty zajętości puli; w logu jako `STAGING_QUALIFICATION_BEGIN`, numerowane `PART` do 8000 znaków i `END` z SHA-256, a także artefakt `staging-qualification-<run>-<attempt>` (7 dni). Wynik `PHYSICAL_EVIDENCE_PASS` daje jedynie `profile_candidate` ze statusem CANDIDATE_ONLY; `QUALIFIED_PROFILES` w `hosted_disk_admission.py` pozostaje pusty do osobnego odbioru właściciela. Każda luka (admission, granice puli, niepełny staging, niezgodność drzewa, sondy, sprzątanie, wyjątek) daje NO-GO i kod wyjścia 1.

### Zatwierdzony profil stagingu (#631, 21.12.2026)

Właściciel zatwierdził pierwszy wpis `QUALIFIED_PROFILES` na podstawie przebiegu PHYSICAL_EVIDENCE_PASS (PR #825, run 50781316716, attempt 1, `ImageVersion=20261129.29.1`, raport SHA-256 `06846802556d3ac2ef3cecc733083ef8249f9b1831f789aee2b95e140cc76449`). Wpis obejmuje wyłącznie ten obraz i fazy `setup` oraz `bootstrap` dla roli `sdk`, z granicą równą fizycznie egzekwowanej puli: 6000000000 B i 65000 i-węzłów (zmierzony szczyt 4797505536 B / 57643). Fazy configure, cold, snapshot i warm nie mają zmierzonej granicy, więc `profile_bounds()` nadal odmawia trybów configure i cold-warm jako niekompletnych (CAPACITY_HOLD). Inna wersja obrazu runnera daje odmowę „no approved image”; nowy obraz wymaga nowego przebiegu kwalifikacji i osobnej zgody. Wpis nie uruchamia żadnego builda, cache ani sprzątania obrazu.

## Poprawki regresji CI po #577 (#645)

Po scaleniu #577 (`npm 12.2.3`, Node 26.15.0, Rust 1.100.1) skorygowano trzy niezgodności na runnerach GitHub:

- `setup-node-source-cache.yml` na `windows-2022` eksportuje wyłącznie potrzebne skrypty i gitlink przez `git fetch`/`git show`/`git update-index` (jak `worker-multiplatform.yml`), omijając `git checkout` na plikach systemd w `deploy/` (`\x2d`).
- `scripts/native_android_toolchain.py` rozpoznaje preinstalowany na runnerze `ubuntu-24.04` katalog `$ANDROID_HOME/ndk/30.0.16248370`: bez nadpisywania uruchamia pełną weryfikację SHA-256 (`verify_ndk`) i w razie zgodności pomija pobieranie archiwum NDK, instalując wyłącznie `cmake` i `ninja` do `RUNNER_TEMP/arena-native-tools` (symlinki i niezgodne hashe nadal są odrzucane).
- `worker-multiplatform.yml` w jobie Windows wywołuje lokalne `.\node_modules\.bin\tauri.cmd build --no-bundle -- --bin ai-chess-arena-worker` bezpośrednio po `npm ci`, omijając obcinanie `--` przez `npx` z `npm 12.2.3`.
- `scripts/tauri_android_module.py` obsługuje ścieżkę `buildSrc/src/main/java/pl/marvin/aichessarena/worker/kotlin/RustPlugin.kt` generowaną przez `@tauri-apps/cli 2.13.0` oraz opcjonalny końcowy ukośnik w `rootDirRel = "../../../"`.
- `android-worker-apk.yml` (#652) w kroku `Verify signature and SHA-256` przechwytuje pełne wyjście `apksigner verify --print-certs` do zmiennej przed parsowaniem `Signer #1` lub `V2 Signer:` / `V3.* Signer:` (`certificate SHA-256 digest:`) przez `awk`, eliminując fałszywe błędy `SIGPIPE` (`pipefail`) po zamknięciu potoku przez `head -n 1` na Build Tools 37.0.0 / JDK 27.
- `worker-android-trusted-release.yml` (wydanie 0.1.6, 20.12.2026) w kroku `Independently verify original signature, version and provenance` czyta skrót certyfikatu tym samym `awk` co `android-worker-apk.yml`. Build Tools 37.0.0 wypisują `V3.0 Signer: certificate SHA-256 digest:` zamiast `Signer #1 certificate SHA-256 digest:`, więc stary `sed` dawał pusty wynik i job `sign` kończył się błędem po podpisaniu (run 50628059023, nic nie opublikowano). Rezerwacja 1007 została porzucona (`operator-cancelled`, run 50630895587), a tag `worker-v0.1.6` pozostaje zajęty w rejestrze, więc wydanie idzie jako 0.1.7. Wymagany certyfikat 3f0449… bez zmian. Zmiana tego workflow uruchamia teraz `android_main / apk` na `main` (filtr ścieżek `worker-multiplatform.yml`), bo bramka Latest wymaga tego joba na dokładnym commicie źródłowym.
- `scripts/gradle_local_verify_apk.sh` (#674) przechwytuje pełne wyjście `apksigner verify --print-certs` do zmiennej przed ścisłym parsowaniem `Signer #1` lub `V1/V2/V3.* Signer:` (`certificate SHA-256 digest:`) w `awk`, eliminując wyścig `SIGPIPE` pod `set -euo pipefail` przy zachowaniu dotychczasowych kontroli (odrzucenie `SourceStamp`, `public key`, błędnego kodu wyjścia, pustych/niepoprawnych skrótów, certyfikatu produkcyjnego oraz weryfikacji zgodności z `debug.keystore`).

## Arena Graph Adapter — AG-01.5 (#705 / #704)

Moduł `tools/arena_graph_offline.py` jest wyłącznie modelem fixture REST-only, zgodnym z zamrożonym kontraktem AG-01.4 (komentarz 7858109802). Zamknięty rejestr E01–E14 konstruuje tylko GET dla dokładnego repo MarVinPL/ai-chess-arena i HTTPS api.github.com, bez arbitralnych URL, body i poświadczeń. Parametry i Link są walidowane przed następnym wywołaniem mocka; przekroczenie limitów albo niejednoznaczność oznacza PARTIAL. Maksymalnie 100 stron, 3 próby na stronę (wyłącznie 429/5xx), 2 MB JSON na odpowiedź i 3000 plików PR; osiągnięcie limitu plików nie dowodzi kompletności. E05 jest tylko fixture. GraphQL jest OFF, brak rzeczywistego klienta HTTP i fallback.

Snapshot fixture przechowuje wyłącznie bezpieczne metadane kolekcji (operację, zakres, liczbę rekordów/stron, status i stałą diagnostykę), nie eksportuje surowych danych, tytułów, treści, nagłówków ani wyjątków; PARTIAL nie zastępuje ostatniego COMPLETE dla tego zakresu. COMPLETE dotyczy jedynie zakończenia syntetycznej kolekcji, nigdy kompletności grafu. Closing references pozostają PARTIAL/UNKNOWN; brak automatycznych krawędzi CLOSES. Nie zaimplementowano materializacji grafu, trwałego zapisu snapshotu, dashboardu, poświadczeń, systemd/egress ani połączeń live. Regresje E01–E14/N01–N20: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p test_arena_graph_offline.py`. N17 jest testem odmowy GraphQL OFF, N19/N20 tylko modelu offline; nie potwierdzają fizycznej izolacji. AG-04 DATA HOLD, wszystkie HOLD, G01, C17, kolejki #638→#639→#373 i #640→#641→#642, RELEASE NO-GO i rezerwa 10 GB/350000 inode pozostają. Bez zmiany CI/Pages czy konfiguracji runtime.

### AG-01.7 — korekta AG6-R1a/b (#705)

Walidator przenosi pierwszą poprawną deklarację ostatniej strony (rel="last") przez całą syntetyczną kolekcję; brak last w następnym nagłówku nie usuwa tej informacji. Sprzeczna nowa deklaracja (zarówno wzrost, jak i spadek), zakończenie przed znanym last oraz next poza znanym last powodują PARTIAL/LINK_DENIED, bez kolejnego wywołania mocka. Poprzedni COMPLETE pozostaje nienaruszony. Zachowano poprawne zakończenie bez deklaracji last i dojście do zgodnego last. Dowód nadal dotyczy wyłącznie fixture, nie rzeczywistej kompletności zmiennego repozytorium. Wszystkie ograniczenia AG-01.5 pozostają bez zmian.

### AG-01.9 — transport HTTPS tylko do odczytu (#705, projekt AG-02.7)

Moduł `tools/arena_graph_https.py` dodaje `HttpsTransport` dla zatwierdzonego rejestru E01–E14: wyłącznie GET po `verify`, jedno połączenie TLS (weryfikacja certyfikatu i nazwy hosta, min. TLS 1.2) na żądanie do `api.github.com:443`, bez przekierowań (3xx → REDIRECT_DENIED), bez proxy, timeout 10 s, odczyt ograniczony do 2 MB. Token (wzorzec `[A-Za-z0-9_.-]{20,1024}`, bo tokeny instalacji mają ~400 znaków z `.` i `-`) jest czytany tylko z `$CREDENTIALS_DIRECTORY/github-token` (systemd LoadCredential), nigdy z argv, zmiennych środowiskowych, logów ani wyjątków; błędy mają stałe kody. Tempo ≤ 4000 żądań/h i zatrzymanie przy `X-RateLimit-Remaining` < 200 (RATE_FLOOR → PARTIAL). `collect_pages` zwraca dowody per strona (próby, next/last, projekcje F04 bez tekstów). Lista `/issues` (E02) używa nieprzezroczystego kursora `after=`/`before=`; walidator Link przyjmuje go wyłącznie dla E02 i odtwarza żądanie. Testy są wyłącznie offline (fałszywe połączenie, syntetyczny token): `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_arena_graph_https`. Brak uruchomień live, systemd i tokenu w repo; SECURITY HOLD i INTEGRATION HOLD bez zmian. Jednorazowa kwalifikacja live: `python3 -m tools.arena_graph_https` (stały plan 11 scope, wyjście JSON bez rekordów) uruchamiana wyłącznie ręcznie przez usługę systemd z LoadCredential.

Poświadczenie samoodświeżające (decyzja właściciela 2026-12-19): preferowany jest GitHub App zamiast PAT. `AppTokenSource` podpisuje 9-minutowy JWT (RS256, `python3-jwt`/`python3-cryptography` z pakietów Debiana, import tylko przy użyciu) kluczem z `$CREDENTIALS_DIRECTORY/github-app-key` i wydaje token instalacji (1 h) przez jedyne żądanie POST w AG-01: `/app/installations/{id}/access_tokens`, zawężone do repo `ai-chess-arena` i uprawnień metadata/issues/pull_requests = read. Odpowiedź z innymi uprawnieniami lub repo jest odrzucana (CREDENTIAL_SCOPE); token odnawiany 5 min przed wygaśnięciem. App ID i Installation ID pochodzą ze zmiennych jednostki (`ARENA_GRAPH_APP_ID`, `ARENA_GRAPH_INSTALLATION_ID`), nie są sekretami.

Kwalifikacja live (2026-12-19) wykazała, że przy tokenach instalacji GitHub App nagłówek Link używa formy `/repositories/1455990629/...` zamiast `/repos/MarVinPL/ai-chess-arena/...`. Walidator przyjmuje wyłącznie ten przypięty identyfikator repozytorium i zawsze odtwarza żądanie w formie kanonicznej `/repos/...`; inny identyfikator lub ścieżka → LINK_DENIED.

## Arena Graph Adapter — AG-02.3 (#706 / #704)

Niezależny moduł `tools/arena_graph_inventory.py` implementuje wyłącznie model fixture zgodnie z kontraktem AG-02.2 (komentarz 7858470033, F01–F08/T201–T212). Przyjmuje kanoniczny JSON UTF-8 bytes manifestu i skończoną tuple kopert AG02-PAGE-V1, bez importu niezintegrowanego #705, klienta HTTP, tokenów, parsera URL/Link, retry wykonawczego, subprocess, zapisu plikowego ani integracji. Niezależny oracle fixture planuje strony, zakres i klucze z digestami rekordów; reducer sprawdza dowody oraz applicability E01–E14, uzgadnia korzenie E02/E03 po repo+number, deduplikuje rekordy per-scope, zachowuje dowody sprzeczności i nie tworzy brakujących krawędzi. NO_PARENT_FIXTURE tylko jawne syntetyczne potwierdzenie manifestu, nie mapowanie 404. Dwie obserwacje A/B, coverage i consistency osobno; porównywane są klucze i fingerprint projektowanych pól, nie surowe payloady. COMPLETE dotyczy jedynie uzgodnionego inventory fixture; pełny graf, closing refs, live E05, AG-04 i pozostałe HOLD pozostają PARTIAL/UNKNOWN lub HOLD. In-memory InventoryStore przechowuje niezmienne bajty COMPLETE i PARTIAL w oddzielnych slotach; brak trwałego snapshotu.

Profil AG02-BOUNDED-V1 (fixture only): A+B 4096 observation-scope, 8192 envelopes, 12000 deklarowanych prób, 50000 raw rekordów, 32 MB wejścia, manifest 8 MB i envelope 2 MB; tick 60 s i współpracujący deadline monotoniczny 20 s (kontrole pomiędzy ograniczonymi operacjami, nie systemowy timeout). Zachowane per_page 100, max 100 stron, 3 próby tylko 429/5xx oraz 3000 plików PR zawsze PARTIAL. Błąd/wyczerpanie budżetu oznacza PARTIAL albo odmowę niepoprawnego globalnego manifestu, nie nadpisanie COMPLETE. Syntetyczny format pól i wartości nie kwalifikuje rzeczywistych payloadów ani pojemności produkcji; brak atomowości i fizycznej izolacji. Regresje: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p test_arena_graph_inventory.py`. Bez zmian CI/Pages, wszystkich HOLD, kolejek, RELEASE NO-GO i rezerwy VPS.

AG-02.5: odwrotna kontrola source ID → number osobno dla issue-view i pull-view w każdej obserwacji blokuje fałszywy COMPLETE. Wynik zawiera SHA-256 manifestu oraz typowane dowody stron (next/last, próby, tick, licznik i klucze z digestami), niezależnie od porównania consistency rekordów. Deklarowane próby i rekordy strukturalnej koperty obciążają budżet przed bindingiem; przekroczenie zatrzymuje dalsze przetwarzanie. Nadal wyłącznie FIXTURE_ONLY, bez aktywacji live.

### AG-02.8 — inventory live, profil AG02-LIVE-V1 (#706)

Moduł `tools/arena_graph_live.py` (tryb `LIVE_READONLY`, odrębny od FIXTURE_ONLY; reducer fixture bez zmian) używa transportu AG-01 (`HttpsTransport`, GitHub App) i planuje odczyt z korzeni obserwacji A (`plan_source: ROOTS_A`): E01, E02 (kursor `after=`), E03 (`per_page=50`, bo 100 PR to ~1,8 MB przy limicie 2 MB) i E08. Zakresy per węzeł tylko tam, gdzie liczniki widoku Issue wskazują kolekcję: E10/E11/E12 przy `sub_issues_summary.total` / `issue_dependencies_summary` > 0 (liczba rekordów musi się zgadzać), E14 przy obecnym `parent_issue_url`, E13 dla każdego PR. Etykiety są osadzone w E02 i porównywane z E08. E05, E06 i E07 są OFF (decyzja właściciela). Próbki kontrolne co 25. numer: E04 zgodne z E02 oraz E14 = 404 dla Issue bez rodzica.

Kontrole samospójności: terminalność korzeni, tożsamość repo, poprawność rekordów, deduplikacja (identyczne powtórzenia liczone, sprzeczne → PARTIAL), E02↔E03 (zbiór i stan PR), przestrzeń numerów 1..max (luka tylko przy 301/410 z E04), relacje odwrotne (dzieci z `parent_issue_url` = E10 rodzica; blocked_by = odwrócone blocking). Obserwacja B to kontrola dryfu: ponowne E02/E03, węzły ze zmienionym `updated_at` czytane ponownie i sprawdzane wobec liczników z B; brak węzła w B → PARTIAL, nowe numery tylko raportowane. COMPLETE oznacza „terminalne i spójne w oknie obserwacji”, nie atomowy snapshot; E13 ≥ 3000 plików zawsze PARTIAL. Budżet kooperacyjny (sprawdzany między zakresami): 3000 żądań, okno 4 h, tempo ≤ 4000/h, stop przy `X-RateLimit-Remaining` < 200.

Wynik `AG02-LIVE-RESULT-V1` i zapisany inventory zawierają tylko numery, id, stany, znaczniki czasu, liczniki, id etykiet oraz jedną tablicę `label_table` id→nazwa (nazwy etykiet to metadane repozytorium; bez treści i nazw plików). Od 22.12.2026 (decyzja właściciela) na VPS działa dodatkowo `arena-graph-refresh.timer` co 12 godzin: skrypt `/usr/local/sbin/arena-graph-refresh` uruchamia kolejno jednostkę inventory i jednostkę modelu, sprawdza wynik loaderem panelu i dopiero wtedy podmienia plik w katalogu panelu; błąd dowolnego kroku zostawia poprzedni plik. Skrypt i jednostki timera są konfiguracją VPS, nie częścią repozytorium, a jednostki inventory i modelu pozostają bez `[Install]`. Od #843 węzeł inventory ma też oczyszczone pole `title` (tytuł z E02, bez dodatkowych żądań); dokument wypisywany na stdout nie zawiera tytułów. Zapis do `$STATE_DIRECTORY` w osobnych slotach `ag02-live-complete.json` / `ag02-live-partial.json` (tmp + fsync + rename, 0640); PARTIAL nie nadpisuje COMPLETE. Uruchamiany wyłącznie ręcznie przez jednostkę systemd bez [Install] i timera (`python3 -m tools.arena_graph_live`, kod 0 = COMPLETE, 3 = PARTIAL). Regresje offline L01–L23: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_arena_graph_live`. GraphQL OFF, closing references PARTIAL/UNKNOWN, wszystkie HOLD, kolejki, RELEASE NO-GO i rezerwa VPS bez zmian.

### AG-03 — model grafu ArenaGraphModelV1 (#707)

AG-03.2 rozszerza zapis AG02-LIVE-RESULT-V1 o dane potrzebne modelowi, bez zmiany profilu żądań: listy celów relacji (`edges.sub/blocked_by/blocking` jako numery w repozytorium plus licznik celów spoza repozytorium; relacja nieodczytana jest nieobecna, nie pusta), tablicę `label_table` id→nazwa z E08 oraz `hold` (wartość HOLD/NONE/UNKNOWN i znaczniki z zamkniętego słownika). Znaczniki HOLD są wyciągane wyłącznie z pierwszych 300 znaków sekcji `## Status` treści Issue (decyzja właściciela 2026-12-19, wariant A): treść jest czytana w pamięci adaptera i nigdy nie jest zwracana ani zapisywana, treść PR nie jest czytana, brak sekcji Status daje UNKNOWN (nie „brak HOLD”). To dowód heurystyczny: negacja w tekście nie jest rozumiana.

Moduł `tools/arena_graph_model.py` (AG-03.3) jest czystą funkcją wejścia: bez sieci, zegara i losowości; wyjście to kanoniczny JSON (SHA-256) z numerami, typowanymi tokenami, nazwami etykiet i znacznikami HOLD oraz opcjonalnym, oczyszczonym `title` (#843; brak pola w starszym inventory nie jest błędem), bez treści. Osie są niezależne: `state` (OPEN/CLOSED), `draft` (tylko PR), `hold` i `blocked` (YES/NO/UNKNOWN). Od AG-06 oś `hold` ma wartość HOLD także wtedy, gdy węzeł nosi etykietę stanu właściciela `HOLD` (znacznik `LABEL HOLD`, licznik `hold_label`); etykieta `BLOCKED` pozostaje zwykłą etykietą (filtr etykiet), bo oś `blocked` opisuje wyłącznie natywne zależności GitHub. EPIC to klasyfikacja Issue z etykietą `epic` (PR nigdy). Krawędzie: `PARENT_OF` (pole `parent_issue_url` i lista E10 muszą się zgadzać, cykl = sprzeczność), `BLOCKS` (E11 i E12 scalane w jedną krawędź z dowodem z obu kierunków; jeden kierunek przy odczytanej drugiej stronie = sprzeczność), `QUEUE_NEXT` (krawędź BLOCKS wewnątrz jednej etykiety `kolejka:`). Brak danych to UNKNOWN, nigdy „brak blokady”; zamknięty blokujący węzeł nie blokuje; krawędzie do węzłów spoza inventory trafiają do `unknowns`. Zamykające referencje (PR→Issue) pozostają PARTIAL/UNKNOWN i nie są modelowane. Regresje offline M01–M20: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_arena_graph_model`. Uruchomienie: ręczna jednostka systemd bez sieci (`python3 -m tools.arena_graph_model`, wejście `ag02-live-complete.json`, wyjście `ag03-model-{complete|partial}.json`; kod 0 = COMPLETE, 3 = PARTIAL). Wszystkie HOLD, G01, C17, kolejki i RELEASE NO-GO bez zmian.

## Zależność aktualizatora Windows (#724)

`Cargo.toml` Workera dodaje dla desktopu przypiętą `tauri-plugin-updater = "=2.14.1"` (bez domyślnych funkcji: `rustls-tls`, `zip`) oraz `base64 = "=0.23.1"` i `minisign-verify = "=0.3.2"`, już obecne w `Cargo.lock` przez wtyczkę. Zmiana lockfile zmienia klucz cache Cargo, więc pierwszy build Windows na PR może być wolniejszy. Workflow nie dostaje sekretów podpisu; zaufany workflow podpisujący artefakty aktualizatora to osobny etap 2 z environment wymagającym akceptacji właściciela.

Bramka `IsolatedTauriAndroidV1` (`scripts/tauri_android_module.py`) nadal odrzuca każdą wtyczkę `tauri-plugin-*` w `Cargo.lock`, z jednym wyjątkiem: `tauri-plugin-updater` 2.14.1 z przypiętym checksumem, zadeklarowana wyłącznie w sekcji celów innych niż Android/iOS. Wtyczka nie ma źródeł Androida i nie jest kompilowana do APK.

## Rejestr wydań Android: cykl, idempotencja i rekoncyliacja (#548)

Opis mechanizmu z `tools/android_release_registry.py` na `main`. Obecność kodu nie oznacza aktywacji: publikacja Android pozostaje OFF (RELEASE NO-GO), a ten rozdział nie jest zgodą na rezerwację, podpis ani publikację.

**Nośnik rejestru.** Każdy rekord to adnotowany tag w przestrzeni `refs/tags/android-release-code/`, tworzony wyłącznie operacją create-only i chroniony regułami repozytorium (blokada aktualizacji i usuwania oraz ograniczenie tworzenia do writera rejestru). Rekordów się nie nadpisuje ani nie kasuje. Tożsamość żądania (`release_identity`) to PR źródłowy, `source_sha`, `workflow_sha`, wersja, kanał i numer testowy; z niej wynika tag wydania (`worker-android-vX.Y.Z` dla Latest, `worker-android-vX.Y.Z-test.N` dla Pre-release; wersje przed 0.1.20 mają `worker-v`, #981). Latest wymaga, by `source_sha` był commitem `main`, z którego działa workflow. `release_operation_id` to SHA-256 z repozytorium, versionCode i pełnego żądania.

**Cykl jednej operacji.** RESERVED (rekord rezerwacji) → BUILT → VERIFIED → SIGNED (etapy lifecycle schema 2 z fingerprintem, `build_fingerprint` i SHA-256 niepodpisanego APK; SIGNED dodaje SHA-256 podpisanego APK, PROVENANCE i pochodzenie podpisu) → PUBLICATION_CLAIMED (claim z rozmiarem i SHA-256 każdego zasobu) → PUBLISHED (receipt z ID wydania i zasobów). Każdy etap musi mieć poprzednika, a fingerprint, `build_fingerprint` i SHA-256 niepodpisanego APK nie mogą się zmienić między etapami. Stan końcowy alternatywny to ABANDONED z jednym z powodów `artifact-unrecoverable`, `evidence-conflict`, `operator-cancelled`; porzucenie jest niedozwolone po claimie lub gdy tag wydania już istnieje.

**Rezerwacja versionCode.** Latest i Pre-release dzielą jeden licznik: nowy kod to maksimum zarezerwowanych +1 (limit 999 999 999), począwszy od zatwierdzonej bazy historycznej. Nowa rezerwacja jest odrzucana, gdy poprzednia nie jest opublikowana ani porzucona, gdy istnieje nierozliczony claim albo gdy tag wydania jest już zarezerwowany dla innych wejść. Równoległe próby rywalizują o jeden ref, więc wygrywa dokładnie jedna. Ponowienie z identycznym żądaniem zwraca istniejący kod bez nowego rekordu. Ponowne użycie kodu jest możliwe tylko dla operacji z dziennika alokacji, porzuconej, wyższej niż ostatnia publikacja i z zatwierdzonym dowodem wycofania (`docs/release-withdrawals/<operation_id>.json`, dystrybucja `none`) oraz rozliczonymi runami podpisu.

**Idempotencja i utrata odpowiedzi.** Jeśli odpowiedź na utworzenie rekordu zaginie, zapis jest uznany wyłącznie po dokładnym odczycie: ref musi istnieć, wskazywać ten sam commit i zawierać identyczną treść; inaczej zwracany jest pierwotny błąd. Ponowienie etapu z identycznymi dowodami jest idempotentne, a zmiana dowodu daje błąd. Po każdym zapisie etapu rejestr jest odczytywany ponownie: równoległe porzucenie lub claim zatrzymuje dalsze prace. Claim publikacji nie korzysta z tej ścieżki: zaginiona odpowiedź na claim nigdy nie upoważnia do ponownej publikacji.

**Rekoncyliacja niepewnego wyniku.** `recovery_status` zwraca dla operacji stan i dozwoloną akcję: `exact-retry` dla RESERVED/BUILT/VERIFIED, `recover-original-signed-artifact` dla SIGNED (wznowienie tylko z oryginalnych przypiętych bajtów, bez ponownego podpisu), `reconcile-only` dla PUBLICATION_CLAIMED i PUBLISHED oraz `none` dla ABANDONED. Rekoncyliacja publikacji odczytuje wydanie po tagu, wymaga zgodnego znacznika `prerelease` z kanałem, dokładnego zestawu zasobów w stanie `uploaded` o rozmiarze i SHA-256 z claimu, a dopiero potem zapisuje receipt. Istniejący receipt musi być identyczny z odczytem; różnica oznacza błąd, nie nadpisanie. Tag lub wydanie Worker nieobecne w rejestrze blokuje dalsze operacje.

**Powiązanie dowodów z kanałem.** Kanał jest częścią `release_identity`, więc wchodzi do tagu, nazwy APK (sufiks `-testN` tylko dla Pre-release), fingerprintu i `release_operation_id`. Inny kanał lub tag to nowa operacja i nowy versionCode. Projekcja `release_candidates` (feed `/api/android-worker/release-candidates/v1`) obejmuje tylko operacje z pełnym claimem schema 2 i zgodnym receiptem, a każdy wpis niesie kanał, versionCode, ID wydania i zasobu, SHA-256 APK, certyfikat, pakiet, ABI i pochodzenie runu. Dowód kompilacji PR (BUILD/REUSE) nie zastępuje builda wydawniczego i nie upoważnia do podpisu.

## Instalator NSIS w jobie Windows (#724, etap 2a)

Job `windows` w `worker-multiplatform.yml` po kompilacji EXE buduje niepodpisany instalator NSIS (`tauri build --bundles nsis`), sprawdza PE, brak podpisu Authenticode i brak plików `.sig`, a następnie wykonuje cichą instalację per-user i deinstalację na runnerze. Zmiana `remote_worker_gui/src-tauri/tauri.windows.conf.json` uruchamia wyłącznie job Windows. Na `main` instalator i jego SHA-256 trafiają do artefaktu `worker-windows-unsigned`. Job nadal nie ma sekretów ani uprawnień zapisu.

## Zaufane podpisywanie aktualizacji Windows (#724, etap 2b)

`worker-windows-update-signing.yml` uruchamia się wyłącznie ręcznie (`workflow_dispatch`) z `main` i dla dokładnego SHA. Job `guard` odmawia bez klucza publicznego w `tauri.conf.json` (`scripts/windows_updater_manifest.py check-config`); od 20.12.2026 klucz właściciela (ID `FF40658E0BC01354`) jest w repo, więc `guard` przechodzi. Job `sign` nie robi pełnego `actions/checkout` (Windows nie potrafi utworzyć ścieżek `deploy/` z ukośnikiem wstecznym), tylko jak job CI `windows` pobiera dokładny SHA i rozpakowuje `git archive` katalogu `remote_worker_gui` (poprawka po nieudanym przebiegu 20.12.2026). Nadpisanie `createUpdaterArtifacts=true` trafia do `tauri build` jako plik JSON w `RUNNER_TEMP`, bo PowerShell gubi cudzysłowy w JSON podanym w linii poleceń (drugi nieudany przebieg 20.12.2026). Job `sign` działa w environment `windows-update-signing` (akceptacja właściciela) i jako jedyny dostaje sekrety `TAURI_SIGNING_PRIVATE_KEY` oraz hasło; nie używa cache Cargo i nie zapisuje cache. Job `manifest` bez sekretów weryfikuje SHA-256 i podpis minisign kluczem publicznym z repo, a dopiero potem zapisuje `latest.json`. Workflow tworzy tylko artefakt (`worker-windows-update-verified`), bez tagu i wydania.

Pierwszy udany przebieg próbny: 20.12.2026, run 50645607514 na `main` 3c00054 (wersja 0.1.7, `UPDATER_MANIFEST_OK`). Etap 3 dodaje do workflow opcjonalny job `publish` (wejście `publish=true`, domyślnie `false`, environment `windows-update-signing`, `contents: write`, bez sekretów podpisu): po ponownym sprawdzeniu `SHA256SUMS` tworzy wydanie `worker-windows-vX.Y.Z` (odmawia, jeśli istnieje) i podmienia `latest.json` w wydaniu `worker-windows-stable`; oba z `--latest=false`, żeby nie przejąć oznaczenia Latest, z którego Worker Android 0.1.5 pobiera APK. Instalacja na kliknięcie działa po stronie aplikacji, a testy Pythona i Rust w CI sprawdzają, że komenda instalacji jest związana z wybraną wersją i że weryfikację podpisu robi wtyczka.

## Indeksy wydań Workera (#856, #878)

Każda aplikacja ma jeden własny indeks. Serwer Areny czyta dodatkowo pełną listę kandydatów Androida (#917):

| Aplikacja | Indeks | Kto go zapisuje |
| --- | --- | --- |
| Worker Android | `index.json` w wydaniu `worker-index` | `worker-release-index.yml` |
| Feed Androida w Arenie | `android-candidates.json` w wydaniu `worker-index` | `worker-release-index.yml` |
| Worker Windows | `latest.json` w wydaniu `worker-windows-stable` | `worker-windows-update-signing.yml` |
| Worker Nord test | `index.json` na VPS pod losowym adresem | `scripts/qwen4_test_receiver.py` (następna sekcja) |

`worker-release-index.yml` składa indeks Androida z oboma kanałami (`latest`, `prerelease`; `null` znaczy brak wydania). Robi to `scripts/release_index.py` na podstawie sprawdzonego rejestru wydań (`tools/android_release_registry.py`). Każdy wpis ma wersję, adres pliku, rozmiar, SHA-256, dane podpisu i opis. Niezgodność danych przerywa generowanie i zostawia poprzedni plik.

Workflow działa tylko z `main`: po udanym wydaniu Androida, raz dziennie (żeby zniknęły wydania skasowane ręcznie) oraz ręcznie, gdzie domyślnie tylko pokazuje plik (`publish=false`). Nie ma sekretów podpisu. Plik trafia do wydania `worker-index` (pre-release, nigdy Latest). Indeks tylko wskazuje pliki: aplikacja nadal sama sprawdza swój pakiet, klucz podpisu, wersję i SHA-256.

Ten sam przebieg zapisuje `android-candidates.json`: komplet rekordów z `release_candidates`, po sprawdzeniu ochrony tagów rejestru (oba rulesety). Feed Areny (`android_release_feed.py`) pobiera go jak zwykły plik, więc nie zużywa limitu API GitHuba (60 zapytań na godzinę bez tokenu, a jedno odświeżenie potrzebowało ok. 52). Każdy rekord sprawdza ponownie. Gdy GitHub nie odpowiada lub plik jest zły, czyta kopię `/var/www/arena-releases/android-candidates.json`. Bez obu plików odpowiada `unknown`. Format odpowiedzi dla aplikacji się nie zmienił. Skasowane ręcznie wydanie znika z listy po najbliższym przebiegu workflow.

**Kolejność przy wdrożeniu:** po scaleniu uruchomić `worker-release-index.yml` z `publish=true`, a serwer wdrożyć dopiero, gdy `android-candidates.json` jest w wydaniu `worker-index`.

## Zapasowe kopie wydań na VPS (#917)

`scripts/worker_release_mirror.py` co 15 minut (`deploy/systemd/worker-release-mirror.timer`) kopiuje najnowsze wydania Androida i Windowsa do `/var/www/arena-releases/<tag>/`. Czyta tylko `android-candidates.json` i `latest.json`, bez API i bez sekretów. Każdy plik trafia na miejsce dopiero po sprawdzeniu rozmiaru (Android) i SHA-256, a kopia listy na końcu. Błąd jednej aplikacji nie zatrzymuje drugiej i niczego jej nie usuwa.

Zostają 3 najnowsze wydania każdej aplikacji oraz najnowsze w każdym kanale; starsze kopie skrypt usuwa. Inne katalogi pomija. Poniżej ok. 2,2 GB wolnego miejsca nie pobiera niczego.

Caddy podaje pliki pod `https://apk.148-113-182-137.sslip.io/releases/<tag>/<plik>`. Worker Android używa tego adresu tylko po nieudanym pobraniu z GitHuba (rozdział Workery Android). Worker Windows używa kopii przez `/aktualizacje/windows.json` (#949, niżej).

Instalacja na VPS (ręczna, za zgodą właściciela): użytkownik systemowy `worker-mirror` bez powłoki jako właściciel `/var/www/arena-releases`, skrypt w `/usr/local/lib/worker-release-mirror/` (właściciel root), oba pliki jednostek w `/etc/systemd/system/`, potem `systemctl enable --now worker-release-mirror.timer`. Po zmianie skryptu w repo kopię na VPS trzeba podmienić. Wycofanie: `systemctl disable --now worker-release-mirror.timer`; kopie zostają.

## Strona zapasowa `/aktualizacje` (#949)

`worker_release_page.py` podaje na serwerze Areny publiczną stronę `https://arena.148-113-182-137.sslip.io/aktualizacje`. Buduje ją wyłącznie z kopii w `/var/www/arena-releases`, więc działa bez GitHuba. Pokazuje najnowsze wydanie Androida w każdym kanale (starsze Pre-release niż Latest pomija) i Windows: wersję, rozmiar, SHA-256 i link do kopii.

`/aktualizacje/windows.json` to drugi adres aktualizatora Windows. Skrypt kopii zapisuje opublikowany `latest.json` jako `windows-latest.json`, dopiero gdy instalator jest już na dysku i ma zgodne SHA-256. Serwer podmienia w nim tylko adres pliku na kopię. Bez kopii odpowiada 503.

Wdrożenie (za zgodą właściciela): serwer oraz nowa kopia `worker_release_mirror.py` w `/usr/local/lib/worker-release-mirror/`. Zmienna `ARENA_QWEN4_TEST_INDEX` z pełną ścieżką testowego `index.json` na VPS włącza na stronie część aplikacji testowej; bez niej strona o tej aplikacji nie wspomina. Po zmianie katalogu testowego trzeba zmienić zmienną.

## Testowe APK Qwen4 z osobnym indeksem (#856, #876)

`worker-qwen4-test-apk.yml` buduje osobną aplikację testową „Worker Nord test” (pakiet `pl.marvin.aichessarena.worker.nord`, pełny Worker z sekcją „Silniki”, bez `ARENA_EXPERIMENTAL_NORD` od #869). Uruchamia się tylko ręcznie z `main`. Nie tworzy tagu, wydania GitHub ani wpisu w rejestrze Androida i nie dotyka oficjalnego `index.json`.

- Job `build` kompiluje wskazany commit (domyślnie bieżący `main`) bez żadnych sekretów. `scripts/qwen4_test_apk.py` ustawia `versionCode` = 2 000 000 + numer przebiegu, a po kontrolach narzędzi zmienia tylko `applicationId` i nazwę aplikacji. Przed instalacją ikon zmienia też tło skoczka z turkusowego na pomarańczowe (#928), żeby odróżnić obie aplikacje na ekranie telefonu. To samo polecenie zmienia w tym buildzie kolor akcentu i logo na ekranie aplikacji na pomarańczowe, w jasnym i ciemnym motywie (#939). Dopisuje też na końcu stylów strony blok `PAGE_ACCENTS`: pomarańczowy nagłówek, krawędzie kart, tytuły, przyciski, pola i pasek zakładek. Ostrzeżenia, błędy i szachownice zachowują własne kolory (#1066). Plik `index.html` w repozytorium, a więc i oficjalny Worker, się nie zmienia. Z `publish=false` (domyślnie) na tym się kończy.
- Job `publish` (tylko `publish=true`, environment `qwen4-test-apk` ograniczone do `main`) używa skryptów z `main`. Dopisuje do APK plik `assets/qwen4-test-index.json` z adresem indeksu, podpisuje kluczem testowym `2bb4991b…658e37`, sprawdza pakiet, wersję, ABI i certyfikat, a potem wysyła plik na VPS przez SSH.
- Jedyny sekret, `QWEN4_TEST_BUNDLE`, to jedna linia base64 z JSON: klucz testowy z hasłem, klucz SSH do wysyłania, klucz hosta, adres wysyłki i adres indeksu.

Na VPS działa `scripts/qwen4_test_receiver.py` jako wymuszona komenda klucza SSH (`restrict,command="…"` w `authorized_keys` osobnego użytkownika), więc klucz nie daje powłoki. Program przyjmuje tylko wyższy `versionCode`, sprawdza rozmiar i SHA-256, publikuje APK, na końcu podmienia indeks i zostawia 3 najnowsze pliki. Błąd zostawia poprzedni indeks. Pliki i indeks leżą pod losowym adresem, którego nie zapisujemy w repozytorium. To utrudnia przypadkowe znalezienie, ale nie jest logowaniem: adres jest w każdym testowym APK. Aplikacja sama sprawdza pakiet, certyfikat, wyższy `versionCode` i SHA-256, zanim odda plik Androidowi (opis w rozdziale Workery Android, #887).

## Usuwanie starych wydań Workera (#856)

Na GitHubie zostają 2 najnowsze wydania każdej aplikacji Worker, a dla Androida także najnowsze w każdym kanale. Wydanie skasowane, także ręcznie, jest pomijane: rejestr Androida (`release_candidates`) i indeks pokazują w kanale poprzednie wydanie albo `null`. Wydanie istniejące, ale zmienione, nadal blokuje rejestr. Tagi Git zostają jako historia rejestru.

`worker-release-retention.yml` działa tylko ręcznie z `main`. Bez parametru wypisuje listę, a usuwa wyłącznie wtedy, gdy `confirm_tags` zawiera dokładnie te same tagi (`scripts/worker_release_retention.py`). Nie rusza `worker-index`, `worker-windows-stable` ani wydań spoza Workera. Usunięcia wydania nie da się cofnąć. Przed pierwszym usunięciem serwer Areny musi mieć wdrożoną tę wersję rejestru, bo starsza przestaje podawać feed aktualizacji Androida.

Aktualizacja akcji 20.12.2026: actions/setup-node 7.2.0 (8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce, także submoduł `.github/actions/setup-node` i manifest w `scripts/verify_cached_setup_node.py`: 153 pliki, 8121581 B), actions/cache 6.1.0 (55cc8345863c7cc4c66a329aec7e433d2d1c52a9, major), actions/upload-pages-artifact 5.0.1 (184611a949513b20f61dfa428290541c8711cfdf) i taiki-e/install-action 2.91.5 (8ec25d6ca4de8cb6c8261af8377a9b9bab4fa112). W workflow podpisu aktualizacji Windows actions/download-artifact v4 zastąpiono v8, tak jak w pozostałych workflow. Wersje mdBook, Node, Java, NDK i uprawnienia jobów bez zmian.

## Wydania testowe Windows (Nord)

`worker-windows-update-signing.yml` ma wejście `channel` (`latest` domyślnie albo `nord`). Job `guard` wylicza wersję (`scripts/windows_updater_manifest.py check-config --channel ... --run-number ...`) i przekazuje ją dalej przez `env`. Dla Nord job `sign` nadpisuje wersję w konfiguracji Tauri i ustawia `ARENA_WORKER_BUILD_VERSION`, a `publish` tworzy wydanie z `--prerelease --latest=false` i podmienia tylko `worker-windows-nord/latest.json`. Wydanie oficjalne podmienia oba manifesty. Zgoda właściciela i environment `windows-update-signing` obowiązują jak dotąd.

## Link do publicznego podglądu (#1047)

Jednorazowo, za zgodą właściciela: jako użytkownik usługi utwórz klucz przez `scripts/public_view_link.py --key-file PLIK --create-key`, ustaw `ARENA_PUBLIC_VIEW_KEY_FILE=PLIK` w usłudze i uruchom ją ponownie. Zachowaj tę zmienną w następnych wdrożeniach.

Link do turnieju wypisuje `scripts/public_view_link.py --key-file PLIK --origin https://ADRES_ARENY NUMER`. Unieważnienie wszystkich linków: usuń plik i utwórz nowy klucz, bez restartu. Wyłączenie podglądu: usuń plik.
