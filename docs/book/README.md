# Budowa dokumentacji

Katalog `src/` zawiera wyłącznie rozdziały przeznaczone do przeglądu pod kątem ewentualnej publikacji. Nie kopiować automatycznie pozostałej zawartości `docs/`. Rozdziały robocze nie potwierdzają stanu wdrożenia ani wyników testów.

## Przypięty toolchain

Wersja mdBook 0.5.4 i sumy SHA-256 oficjalnych archiwów Linux x86_64 (GNU i musl) są zapisane w `toolchain.toml`. Akcja lokalna `.github/actions/build-docs` używa gotowej akcji Marketplace `taiki-e/install-action@43dc658ea8a4fa76c68a84c0acd17c34169b6e2a` (v2.90.12), z weryfikacją sumy i bez fallbacku. Wymaga Pythona >=3.11 i czystego checkoutu. Nie wymaga instalacji przeglądarki ani dodatkowych pakietów Python.

```sh
python3 docs/book/build.py
mdbook serve docs/book --hostname 127.0.0.1
```

Pierwsze polecenie buduje i waliduje HTML, wraz z SHA, datą i dokładnym czasem commita źródłowego (Git committer timestamp, `%cI`, sekundy i offset strefy `Europe/Warsaw`; nie czas wykonania CI) i statusem roboczym. Nie nadpisuje istniejącego katalogu wyniku; można użyć `--output` wskazując nowy katalog. Drugie pozwala obejrzeć lokalnie wersję roboczą źródeł (bez dodatkowej metadanej buildu). Wynik `docs/book/book/` jest ignorowany przez Git.

mdBook natywnie tworzy `index.html`, nawigację, wyszukiwarkę i `print.html` z pełną książką. Opcjonalny ręczny PDF: otworzyć `print.html`, wybrać drukowanie i zapis jako PDF w przeglądarce użytkownika. Nie generujemy pliku PDF w CI. Nie ma podwójnego źródła dokumentacji.

## Kontrola i publikacja

`docs-check.yml` na GitHub-hosted sprawdza regresje, wpływ zmian w PR i generowany fragment protokołu. Buduje HTML tylko przy zmianach książki, jej akcji lub workflow. Kontrola sprawdza lokalne odnośniki i kotwice, obecność wyszukiwania, rozdziałów w widoku wydruku oraz SHA i znacznika czasu commita źródłowego. Błąd nie pozostawia nowego katalogu wynikowego. Dostępność zewnętrznych linków i finalny przegląd publicznych treści pozostają elementami odbioru.

GitHub Pages jest aktywne po osobnej zgodzie właściciela (#530). Bramka publikacji pozostaje fail-closed, jeśli zmienna aktywacyjna nie ma wartości true lub warunki publikacji nie są spełnione. Końcowy odbiór #498 pozostaje po wymaganych testach fizycznych.

## Historia decyzji

Etap 1: mdBook v0.5.4 i SHA-256 archiwum zweryfikowane, 10 rozdziałów, indeks, wyszukiwarka i print.html; brak rozdziału powodował błąd. W etapie 2 sprawdzono również eksperymentalny automatyczny eksport PDF, następnie wycofany decyzją właściciela. Historyczne dowody w #530 pozostają ważne jako zapis prób, ale nie są bieżącym zakresem akceptacji. Nie zmieniano zabezpieczeń systemowych w celu obejścia problemu renderera.

## GitHub Pages — zasady publikacji i historyczna aktywacja

Workflow `docs-check.yml` buduje i waliduje książkę na GitHub-hosted, a oficjalna akcja `actions/upload-pages-artifact` (pełny SHA) pakuje wyłącznie `docs/book/book/`. Pakowanie nie jest publikacją. Repozytorium i wszystkie źródła poza jawną listą `public-scope.json` nie są częścią pakietu. Bramka `pages_gate.py` wymaga dokładnie `ARENA_DOCS_PAGES_ENABLED=true`, repozytorium MarVinPL/ai-chess-arena, main i zdarzenia push lub ręcznego workflow_dispatch. PR, tagi i inne gałęzie nie publikują. Job deploy wymaga powodzenia całego joba docs, identyfikatora pakietu oraz ponownej kontroli bramki i aktualnego SHA main; nie wykonuje checkoutu. Używa oficjalnego `actions/deploy-pages` z pełnym SHA, bez trybu preview, tylko z contents: read, pages: write i id-token: write. Nie konfiguruje samodzielnie Pages. Brak lub błąd walidacji nie uruchamia deploy. Przebiegi main są serializowane, bez anulowania aktywnej publikacji przez nowszy push. Odrzucony nieaktualny build można ponowić przez workflow_dispatch na bieżącym main.

Historyczna procedura pierwszej aktywacji (wykonana po zgodzie właściciela i scaleniu #531): sprawdzić ostateczny zakres publiczny, skonfigurować Settings → Pages → Source: GitHub Actions, środowisko github-pages z ograniczeniem wdrożeń wyłącznie do main, ustawić zmienną repozytorium ARENA_DOCS_PAGES_ENABLED na true i uruchomić workflow na main. Do czasu zgody zmienna nie jest tworzona, Pages i środowisko nie są konfigurowane. Wyłączenie zmiennej zatrzymuje nowe publikacje, nie usuwa już opublikowanej strony. Nie stosować automatycznego deploy z PR ani gh-pages branch. Linki zewnętrzne i kompletność treści nadal wymagają końcowego review #498.

## Generowane fragmenty (#538)

`python3 docs/book/generated_facts.py` sprawdza cztery jawnie dopuszczone bloki. `--patch` generuje diff bez zapisu, `--update` uzupełnia bloki bez nadpisywania otaczającej treści. CI przy niezgodności odrzuca PR i, o ile źródła i znaczniki są poprawne, udostępnia patch przez jeden dzień. Zastosować patch lub `--update` w tym samym branchu i przejrzeć zmiany; nie ma automatycznego commita, PR ani publikacji. Nie generować opisów semantycznych z nazw symboli. Wersje manifestów nie są wersjami zainstalowanych aplikacji. Main push obejmuje źródła wszystkich czterech fragmentów. GitHub Pages jest już włączone decyzją właściciela (#530); powyższe historyczne instrukcje aktywacji pozostają zapisem warunków pierwszej publikacji.

#542: dodatkowy blok `worker-ci-gates` w macierzy platform odczytuje wyłącznie rozpoznane warunki jobów z `worker-multiplatform.yml` i literalną stałą `NATIVE_DISPATCH_ENABLED`. Nie interpretuje dowolnego YAML/Rust, nie pobiera Issue ani metadanych wdrożenia. Nieznana składnia oznacza błąd bez propozycji patcha; zmiana rozpoznanej wartości daje patch tylko do recenzji. Wersje manifestów nadal mają jedno źródło w `workery.md`.

## Documentation Advisor (#546)

Po pobraniu aktualnego main: `python3 docs/book/advisor.py --ref $(git rev-parse refs/remotes/origin/main) --format summary`. Analiza regularnych blobów Git i jawnie recenzowanych domen, bez importowania aplikacji. Nieznane ścieżki są liczone bez ujawniania nazw. Opcjonalne `--history` przyjmuje znormalizowany lokalny fixture JSON: schema 1, complete true, issues z key/number/fingerprint/state/state_reason/decision. Nie poświadcza kompletności API; bez historii status candidate-history-unverified. Maksymalnie trzy would-propose; znane zamknięte/odrzucone karty blokują ponowne propozycje niezależnie od odcisku. Marker pokrycia `<!-- docs-advisor-covered: docs-advisor:v1:<domain> -->` dodawać wyłącznie po recenzji. Workflow ma osobny job odczytu (contents:read, issues:read) i warunkowy writer (contents:read, issues:write). `advisor_github.py` dwukrotnie sprawdza pełną, stronicowaną historię wszystkich stanów i etykiet, odrzuca PR, niejednoznaczne markery, konflikty i niepełny odczyt. Ręczne aliasy numerów w `advisor-issue-aliases.json` wymagają review; dokładny tytuł istniejącej karty też blokuje nową. Writer wymaga dokładnego repo/ref/event/workflow/SHA, aktualnego main, literalnego `ARENA_DOCS_ADVISOR_ISSUES_ENABLED=true` i istniejących etykiet `docs-proposal`, `docs-approved`, `docs-rejected`. Zmienna i etykiety pozostają nieutworzone do odrębnej akceptacji. Każdy POST poprzedza ponowna enumeracja i kontrola main; brak ślepych retry i maksymalnie trzy nowe karty na przebieg. Po niejednoznacznym zapisie przerwać, kolejny przebieg uzgadnia marker. Paginacja nie jest transakcją, ręczna równoległa zmiana może wymagać review. Żaden job nie zapisuje kodu, nie publikuje dokumentacji ani nie implementuje propozycji.

## Documentation Advisor — reorganizacja (#551, etap 2)

Niezależna kontrola tylko do odczytu: po pobraniu aktualnego main uruchomić `python3 docs/book/advisor_reorganization.py --ref $(git rev-parse refs/remotes/origin/main) --mdbook /ścieżka/do/zweryfikowanego/mdbook`. Wymaga przypiętego mdBook 0.5.4 (archiwum weryfikowane według toolchain.toml). Tworzy wyłącznie tymczasowy render zatwierdzonych publicznych źródeł z Git, czyta rzeczywiste kotwice i linki HTML oraz raportuje plan zależności SPLIT/MERGE/MOVE/REMOVE. Opcjonalny `--history` przyjmuje znormalizowany fixture v1, nie potwierdza pełnej historii API. Wyniki są review-only lub zablokowane; nawet kompletny plan nie dowodzi przyszłego renderu ani semantycznego zastąpienia treści. Brak automatycznego patcha, zapisów GitHub, zmian książki lub nowej aktywacji. Integracja writera i pełne uzgodnienie historii pozostają etapem 3. Etap 2.1: ograniczony skan wersjonowanych Markdown poza src (maks. 500 plików, 32 MB łącznie, 2 MB na plik) podaje wyłącznie liczby potencjalnie odsyłających plików dla znanych rozdziałów, także dla zakodowanych nazw, linków referencyjnych i surowego HTML. To inwentarz leksykalny, nie pełny parser ani dowód kompletności odsyłaczy; przykłady i historyczne linki mogą dawać trafienia. Pominięte pliki blokują ocenę, bez publikacji ich nazw lub treści. Zewnętrzne zakładki i nieobsługiwane formy odnośników wymagają review. Operacje usuwające/zastępujące wymagają aktualnych pinów również istniejących stron docelowych; zmiana targetu zmienia fingerprint. Zablokowane plany nie rezerwują zasobów, lecz nakładanie zakresów jest widoczne; istniejące otwarte propozycje oraz konkurujące poprawne plany nadal blokują konflikty.
