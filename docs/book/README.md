# Budowa dokumentacji

Katalog `src/` zawiera wyłącznie rozdziały przeznaczone do przeglądu pod kątem ewentualnej publikacji. Nie kopiować automatycznie pozostałej zawartości `docs/`. Rozdziały robocze nie potwierdzają stanu wdrożenia ani wyników testów.

## Przypięty toolchain

Wersja mdBook 0.5.4 i sumy SHA-256 oficjalnych archiwów Linux x86_64 (GNU i musl) są zapisane w `toolchain.toml`. Akcja lokalna `.github/actions/build-docs` używa gotowej akcji Marketplace `taiki-e/install-action@43dc658ea8a4fa76c68a84c0acd17c34169b6e2a` (v2.90.12), z weryfikacją sumy i bez fallbacku. Wymaga Pythona >=3.11 i czystego checkoutu. Nie wymaga instalacji przeglądarki ani dodatkowych pakietów Python.

```sh
python3 docs/book/build.py
mdbook serve docs/book --hostname 127.0.0.1
```

Pierwsze polecenie buduje i waliduje HTML, wraz z SHA, datą commita źródłowego i statusem roboczym. Nie nadpisuje istniejącego katalogu wyniku; można użyć `--output` wskazując nowy katalog. Drugie pozwala obejrzeć lokalnie wersję roboczą źródeł (bez dodatkowej metadanej buildu). Wynik `docs/book/book/` jest ignorowany przez Git.

mdBook natywnie tworzy `index.html`, nawigację, wyszukiwarkę i `print.html` z pełną książką. Opcjonalny ręczny PDF: otworzyć `print.html`, wybrać drukowanie i zapis jako PDF w przeglądarce użytkownika. Nie generujemy pliku PDF w CI. Nie ma podwójnego źródła dokumentacji.

## Kontrola i publikacja

`docs-check.yml` na GitHub-hosted sprawdza regresje, wpływ zmian w PR i generowany fragment protokołu. Buduje HTML tylko przy zmianach książki, jej akcji lub workflow. Kontrola sprawdza lokalne odnośniki i kotwice, obecność wyszukiwania, rozdziałów w widoku wydruku oraz SHA źródłowego. Błąd nie pozostawia nowego katalogu wynikowego. Dostępność zewnętrznych linków i finalny przegląd publicznych treści pozostają elementami odbioru.

Nie ma kroku publikacji. Pierwsze uruchomienie GitHub Pages i zakres publiczny wymagają osobnej zgody właściciela. Końcowy odbiór #498 pozostaje po wymaganych testach fizycznych.

## Historia decyzji

Etap 1: mdBook v0.5.4 i SHA-256 archiwum zweryfikowane, 10 rozdziałów, indeks, wyszukiwarka i print.html; brak rozdziału powodował błąd. W etapie 2 sprawdzono również eksperymentalny automatyczny eksport PDF, następnie wycofany decyzją właściciela. Historyczne dowody w #530 pozostają ważne jako zapis prób, ale nie są bieżącym zakresem akceptacji. Nie zmieniano zabezpieczeń systemowych w celu obejścia problemu renderera.
