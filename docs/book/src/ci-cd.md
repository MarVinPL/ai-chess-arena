# CI/CD i wydania

Status: dokumentacja robocza, nie potwierdza wdrożenia ani fizycznego odbioru.

Zakres: testy, kompilacja, cache, podpisywanie, wydania i rollback. Scalenie kodu nie oznacza wdrożenia.

## Kontrola dokumentacji

Workflow `docs-check.yml` używa standardowego runnera GitHub-hosted Linux, bez dostępu do VPS i sekretów, z uprawnieniami tylko do odczytu w jobie walidacji. Uruchamia lekkie regresje, kontrolę generowanego fragmentu i analizę każdego PR. HTML i natywny widok wydruku buduje selektywnie przez akcję lokalną `build-docs` z przypiętą akcją Marketplace `taiki-e/install-action`. Nie instaluje przeglądarki ani generatora PDF. Wyniki walidacji są krótkotrwałym artefaktem CI (1 dzień), a nie publikacją Pages. Workflow nie uruchamia wdrożeń aplikacji ani wydania APK. Pakiet statyczny Pages jest walidowany także na PR, ale publikacja jest przygotowana wyłącznie dla main, po pomyślnej walidacji i osobnym włączeniu przez właściciela. Job publikacji nie wykonuje kodu z checkoutu i ma odrębne minimalne uprawnienia.

## Rozróżnienie przebiegów

| Workflow | Zakres widoczny w definicji |
| --- | --- |
| python-tests.yml | Testy Python; wybór dostępnego zaufanego runnera z możliwością GitHub-hosted |
| worker-rust-tests.yml | Testy Rust na GitHub-hosted, z przygotowaniem zależności hosta |
| worker-multiplatform.yml | Selektywne buildy po zmianach źródeł aplikacji Worker |
| docs-check.yml | Regresje dokumentacji, kontrola wpływu, statyczny build i odrębna publikacja Pages |

Samo zakończenie joba kompilacji nie dowodzi podpisania, udostępnienia APK ani fizycznego uruchomienia. Stan konkretnych platform i kanałów odczytuje się z ich zatwierdzonych przebiegów i rejestru wydania. Nie uruchamiamy workflow wydaniowego w ramach dokumentacji.

## Deterministyczne fragmenty

CI sprawdza limit reprezentacji komunikatu, wersję schematu checkpointu i wartości wersji trzech manifestów Workera. Przy rozbieżności kontrola docs kończy się błędem; osobny krok generuje propozycję patcha jako krótkotrwały artefakt, jeśli dane są poprawne. Runner nie ma uprawnień do commitowania ani tworzenia PR. Właściciel lub autor PR może zastosować aktualizację lokalnie i przejrzeć diff. Publikacja następuje wyłącznie po poprawnej walidacji zatwierdzonego main.

Źródła i testy: [.github/workflows/python-tests.yml](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/.github/workflows/python-tests.yml), [.github/workflows/worker-rust-tests.yml](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/.github/workflows/worker-rust-tests.yml), [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/.github/workflows/worker-multiplatform.yml), [.github/workflows/docs-check.yml](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/.github/workflows/docs-check.yml).
