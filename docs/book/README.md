# Budowa dokumentacji (etap 1)

Katalog `src/` zawiera wyłącznie rozdziały przeznaczone do przeglądu pod kątem ewentualnej publikacji. Nie kopiować automatycznie pozostałej zawartości `docs/`. Rozdziały robocze nie potwierdzają stanu wdrożenia ani wyników testów.

Przy lokalnie zainstalowanym mdBook:

```sh
mdbook build docs/book
mdbook serve docs/book --hostname 127.0.0.1
```

Wynik HTML: `docs/book/book/` (ignorowany przez Git). Polecenia nie publikują dokumentacji. Toolchain, PDF, CI, walidacja aktualności i Pages są kolejnymi etapami #530. Nie uruchamiać publikacji bez osobnej zgody.

## Przypięty toolchain (Linux x86_64)

Wersja, oficjalny adres archiwum i SHA-256 są zapisane w `toolchain.toml`. Na runnerze Linux x86_64 należy pobrać dokładnie ten artefakt, zweryfikować skrót przed rozpakowaniem i sprawdzić `mdbook --version`. Nie instalować globalnie, nie korzystać z nieprzypiętego latest. Przyszłe workflow może użyć gotowej akcji GitHub po przeglądzie jej źródła, przypięciu SHA i zapewnieniu tych samych kontroli integralności; nie wymaga to dodatkowej płatnej usługi.

Dowód etapu 1: na źródłach commita `2936c7c41d04b1839800c52ac82c10dbd48303f9` zweryfikowano SHA-256 oficjalnego archiwum, wersję mdBook v0.5.4 i kompilację HTML. Powstało 10 rozdziałów, indeks, wyszukiwarka oraz widok print.html. Usunięcie rozdziału w kopii tymczasowej spowodowało błąd kompilacji bez odtworzenia brakującego pliku. Pliki tymczasowe usunięto. Nie uruchomiono publikacji ani testów aplikacji.
