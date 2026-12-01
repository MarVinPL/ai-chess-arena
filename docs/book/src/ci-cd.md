# CI/CD i wydania

Status: dokumentacja robocza, nie potwierdza wdrożenia ani fizycznego odbioru.

Zakres: testy, kompilacja, cache, podpisywanie, wydania i rollback. Scalenie kodu nie oznacza wdrożenia.

## Kontrola dokumentacji

Workflow `docs-check.yml` używa standardowego runnera GitHub-hosted Linux, bez dostępu do VPS, uprawnień zapisu i sekretów. Uruchamia lekkie regresje, kontrolę generowanego fragmentu i analizę każdego PR. HTML i natywny widok wydruku buduje selektywnie przez akcję lokalną `build-docs` z przypiętą akcją Marketplace `taiki-e/install-action`. Nie instaluje przeglądarki ani generatora PDF. Wyniki walidacji są krótkotrwałym artefaktem CI (1 dzień), a nie publikacją Pages. Workflow nie uruchamia wdrożeń aplikacji ani wydania APK. Pakiet statyczny Pages jest walidowany także na PR, ale publikacja jest przygotowana wyłącznie dla main, po pomyślnej walidacji i osobnym włączeniu przez właściciela. Job publikacji nie wykonuje kodu z checkoutu i ma odrębne minimalne uprawnienia.

## Selektywne kompilacje Workera

Po odbiorze #381 kompilacja Windows x64 będzie selektywna: zmiany wyłącznie Windows (w tym icon.ico) uruchamiają Windows, zmiany współdzielonych źródeł mogą uruchamiać Windows i Android, zmiany wyłącznie Androida nie uruchamiają Windows. Linux i macOS pozostają wstrzymane. Same zmiany dokumentacji, testów lub workflow nie uruchamiają kompilacji aplikacji. Windows EXE jest niepodpisanym artefaktem CI; nie stanowi wydania, wdrożenia ani potwierdzenia inferencji. Dotychczasowy proces podpisywania Androida pozostaje odrębny. Kontrolny build Windows wymaga osobnego zatwierdzenia; aktualny wynik nie jest jeszcze potwierdzony.
