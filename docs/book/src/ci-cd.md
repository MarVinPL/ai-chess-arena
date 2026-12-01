# CI/CD i wydania

Status: dokumentacja robocza, nie potwierdza wdrożenia ani fizycznego odbioru.

Zakres: testy, kompilacja, cache, podpisywanie, wydania i rollback. Scalenie kodu nie oznacza wdrożenia.

## Kontrola dokumentacji

Workflow `docs-check.yml` używa standardowego runnera GitHub-hosted Linux, bez dostępu do VPS, uprawnień zapisu i sekretów. Uruchamia lekkie regresje, kontrolę generowanego fragmentu i analizę każdego PR. HTML i PDF buduje selektywnie przez akcję lokalną `build-docs` z przypiętymi akcjami Marketplace. Wyniki walidacji są krótkotrwałym artefaktem CI (1 dzień), a nie publikacją Pages. Workflow nie uruchamia wdrożenia ani wydania APK.
