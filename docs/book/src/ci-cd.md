# CI/CD i wydania

Status: dokumentacja robocza, nie potwierdza wdrożenia ani fizycznego odbioru.

Zakres: testy, kompilacja, cache, podpisywanie, wydania i rollback. Scalenie kodu nie oznacza wdrożenia.

## Kontrola dokumentacji

Workflow `docs-check.yml` używa standardowego runnera GitHub-hosted Linux, bez dostępu do VPS, uprawnień zapisu i sekretów. Uruchamia lekkie regresje, kontrolę generowanego fragmentu i analizę każdego PR. HTML i natywny widok wydruku buduje selektywnie przez akcję lokalną `build-docs` z przypiętą akcją Marketplace `taiki-e/install-action`. Nie instaluje przeglądarki ani generatora PDF. Wyniki walidacji są krótkotrwałym artefaktem CI (1 dzień), a nie publikacją Pages. Workflow nie uruchamia wdrożeń aplikacji ani wydania APK. Pakiet statyczny Pages jest walidowany także na PR, ale publikacja jest przygotowana wyłącznie dla main, po pomyślnej walidacji i osobnym włączeniu przez właściciela. Job publikacji nie wykonuje kodu z checkoutu i ma odrębne minimalne uprawnienia.

### Testy przeglądarkowe (#532)

Workflow `Browser E2E` uruchamia kontrolę sandboxa i istniejący smoke Playwright na standardowym GitHub-hosted Ubuntu 24.04, używając Chrome z obrazu runnera. Zależności npm są przypięte w istniejącym lockfile; nie pobieramy drugiej przeglądarki. PR wyłącznie dokumentacyjny pomija smoke, pozostałe zmiany są klasyfikowane konserwatywnie. Niespełnienie kryteriów sandboxa przerywa job, bez obejścia. Workflow integruje 11 regresji headless (w tym syntetyczne UI Android), oddzielny natywny zoom 200% w Xvfb z kontrolą rzeczywistego sandboxa, 36 skanów axe-core 4.14.1 (desktop/mobile, pięć widoków, podwidoki i stany dynamiczne) oraz negatywny test dostępności. Potwierdzone naruszenia axe blokują CI; wyniki incomplete wymagają oceny. Integracja nie oznacza odbioru pełnego WCAG, testu fizycznego ani wdrożenia.
