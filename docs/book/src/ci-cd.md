# CI/CD i wydania

Status: dokumentacja robocza, nie potwierdza wdrożenia ani fizycznego odbioru.

Zakres: testy, kompilacja, cache, podpisywanie, wydania i rollback. Scalenie kodu nie oznacza wdrożenia.

## Kontrola dokumentacji

Workflow `docs-check.yml` używa standardowego runnera GitHub-hosted Linux, bez dostępu do VPS, uprawnień zapisu i sekretów. Uruchamia lekkie regresje, kontrolę generowanego fragmentu i analizę każdego PR. HTML i natywny widok wydruku buduje selektywnie przez akcję lokalną `build-docs` z przypiętą akcją Marketplace `taiki-e/install-action`. Nie instaluje przeglądarki ani generatora PDF. Wyniki walidacji są krótkotrwałym artefaktem CI (1 dzień), a nie publikacją Pages. Workflow nie uruchamia wdrożeń aplikacji ani wydania APK. Pakiet statyczny Pages jest walidowany także na PR, ale publikacja jest przygotowana wyłącznie dla main, po pomyślnej walidacji i osobnym włączeniu przez właściciela. Job publikacji nie wykonuje kodu z checkoutu i ma odrębne minimalne uprawnienia.

## Walidacja nadzorcy STOP

Istniejąca selektywna kompilacja Android uruchamia kontrolę Java, DEX, manifestu, składni JNI ARM64 i wektorów podpisów dla niezależnego nadzorcy oraz klienta Binder Workera. Używa nieprodukcyjnej konfiguracji publicznej, bez kluczy podpisujących. Osobny build nadzorcy przygotowuje wyłącznie niepodpisany APK z tego samego przypiętego źródła llama.cpp. Podpisywanie, dystrybucja, instalacja oraz włączenie dispatchu nie należą do tej walidacji.
