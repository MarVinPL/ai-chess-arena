# Budowa dokumentacji

Katalog `src/` zawiera wyłącznie rozdziały przeznaczone do przeglądu pod kątem ewentualnej publikacji. Nie kopiować automatycznie pozostałej zawartości `docs/`. Rozdziały robocze nie potwierdzają stanu wdrożenia ani wyników testów.

Przy lokalnie zainstalowanym mdBook:

```sh
mdbook build docs/book
mdbook serve docs/book --hostname 127.0.0.1
```

Wynik HTML: `docs/book/book/` (ignorowany przez Git). Polecenia nie publikują dokumentacji. To polecenie buduje tylko HTML. Wspólny HTML/PDF opisano poniżej; integracja workflow, walidacja aktualności i Pages pozostają kolejnymi etapami #530. Nie uruchamiać publikacji bez osobnej zgody.

## Przypięty toolchain (Linux x86_64)

Wersja, oficjalny adres archiwum i SHA-256 są zapisane w `toolchain.toml`. Na runnerze Linux x86_64 należy pobrać dokładnie ten artefakt, zweryfikować skrót przed rozpakowaniem i sprawdzić `mdbook --version`. Nie instalować globalnie, nie korzystać z nieprzypiętego latest. Przyszłe workflow może użyć gotowej akcji GitHub po przeglądzie jej źródła, przypięciu SHA i zapewnieniu tych samych kontroli integralności; nie wymaga to dodatkowej płatnej usługi.

Dowód etapu 1: na źródłach commita `2936c7c41d04b1839800c52ac82c10dbd48303f9` zweryfikowano SHA-256 oficjalnego archiwum, wersję mdBook v0.5.4 i kompilację HTML. Powstało 10 rozdziałów, indeks, wyszukiwarka oraz widok print.html. Usunięcie rozdziału w kopii tymczasowej spowodowało błąd kompilacji bez odtworzenia brakującego pliku. Pliki tymczasowe usunięto. Nie uruchomiono publikacji ani testów aplikacji.

## Wspólny build HTML i PDF (etap 2)

Gotowa akcja lokalna `.github/actions/build-docs` składa się z gotowych akcji Marketplace:
- `taiki-e/install-action@43dc658ea8a4fa76c68a84c0acd17c34169b6e2a` (v2.90.12): mdBook 0.5.4, checksum włączony, fallback wyłączony. Manifest akcji dla Linux x86_64 musl ma ten sam SHA-256 co oficjalne wydanie.
- `browser-actions/setup-chrome@48ad923757ca74d66703209fe939badbdf80f2f4` (v2.2.0): Chrome for Testing 158.0.8127.91, bez sudo, instalacji zależności systemowych i ChromeDrivera. Wersję sprawdza również skrypt budowy. Instalacja przeglądarki korzysta z mechanizmu dystrybucji akcji; brak niezależnie przypiętej sumy archiwum Chrome.

Akcja wymaga czystego checkoutu repozytorium i standardowego runnera Linux x86_64 z Pythonem >=3.11. Nie ma wyzwalacza, uprawnień publikacji ani kroku deploy. Uruchomienie jej z workflow, sprawdzenie allowlisty akcji oraz pełny odbiór na GitHub-hosted są zakresem etapu 3.

Lokalnie, po przygotowaniu dokładnych wersji mdBook i Chrome oraz instalacji `requirements-pdf.txt` z weryfikacją hashy w odizolowanym środowisku:

```sh
python3 docs/book/build.py --chrome /sciezka/do/chrome
```

Skrypt nie nadpisuje istniejącego katalogu wyniku. Można wskazać nowy katalog przez `--output`. Generuje HTML i jeden PDF ze źródeł `src/`, podaje SHA i datę commita (nie datę fizycznego odbioru), status roboczy, spis treści PDF i odnośnik pobrania. Sprawdza lokalne linki, kotwice, wersje narzędzi, treść i odnośniki PDF. Błąd nie zostawia nowego katalogu wynikowego. Odtwarzalność procesu nie oznacza identycznych bitowo PDF (metadane renderera mogą się zmieniać). Publikacja wymaga osobnego zatwierdzenia.

Dowody techniczne etapu 2 (izolowany katalog na VPS, bez zmian systemowych): mdBook 0.5.4 musl i Chrome for Testing 158.0.8127.91, pypdf 7.2.0 z SHA-256; HTML/PDF PASS (11 stron, 10 nagłówków, 21 wewnętrznych i 2 zewnętrzne odnośniki w PDF); dodatkowa kopia z lokalnym SVG i linkiem między rozdziałami PASS (22 wewnętrzne odnośniki); brakujący link FAIL-CLOSED PASS. Usunięto pliki tymczasowe. Nie wykonano przebiegu GitHub Actions ani publikacji. Kontrola dostępności zewnętrznych linków, kompletny przegląd publicznych treści i wizualny odbiór finalnych rozdziałów pozostają do wykonania.

Na GitHub-hosted Ubuntu 24.04 Chrome for Testing korzysta z istniejącego root-owned helpera sandboxa systemowego Chrome (jeżeli jest dostępny i ma tryb 4755). Nie wyłączamy sandboxa, nie zmieniamy AppArmor ani sysctl, nie instalujemy helpera z uprawnieniami root. Mechanizm opisuje [dokumentacja Chromium](https://chromium.googlesource.com/chromium/src/+/main/docs/security/apparmor-userns-restrictions.md). Błąd renderera zachowuje tryb fail-closed i udostępnia ograniczony, escapowany stderr w logach. Nie jest to dowód, że konkretny runner ma zgodny helper — potwierdza to CI.
