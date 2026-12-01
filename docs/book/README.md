# Budowa dokumentacji (etap 1)

Katalog `src/` zawiera wyłącznie rozdziały przeznaczone do przeglądu pod kątem ewentualnej publikacji. Nie kopiować automatycznie pozostałej zawartości `docs/`. Rozdziały robocze nie potwierdzają stanu wdrożenia ani wyników testów.

Przy lokalnie zainstalowanym mdBook:

```sh
mdbook build docs/book
mdbook serve docs/book --hostname 127.0.0.1
```

Wynik HTML: `docs/book/book/` (ignorowany przez Git). Polecenia nie publikują dokumentacji. Toolchain, PDF, CI, walidacja aktualności i Pages są kolejnymi etapami #530. Nie uruchamiać publikacji bez osobnej zgody.
