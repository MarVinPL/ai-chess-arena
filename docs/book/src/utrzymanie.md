# Utrzymanie dokumentacji

Zmiana funkcjonalności, kontraktu, konfiguracji lub procedury powinna uwzględniać odpowiedni rozdział dokumentacji albo uzasadnienie braku wpływu w PR. Zgodność opisu z kodem wymaga przeglądu; sama zmiana pliku Markdown nie jest dowodem aktualności.

## Kontrola wpływu zmian

Workflow `docs-check.yml` analizuje różnicę między wspólnym przodkiem bazy PR i jego HEAD a HEAD. Uwzględnia obie ścieżki zmiany nazwy, usunięcia oraz nowe pliki. Mapa `docs/book/impact-map.json` wskazuje rozdziały; zmiana mapy nie usuwa obowiązku wynikającego z poprzedniej mapy. Historyczne materiały w `docs/` i testy są jawnie wyłączone, ale reguły domenowe mają pierwszeństwo. Tylko rzeczywista zmiana właściwego rozdziału lub dokładne uzasadnienie spełnia kontrolę mechaniczną.

Przykłady wpisów w opisie PR:

```text
Docs-no-impact: panel.md | Zmieniono wyłącznie formatowanie kodu, bez zmiany zachowania interfejsu.
Docs-unclassified: new_tool.py | Narzędzie pomocnicze do testów nie wpływa na udokumentowane zachowanie.
```

Uzasadnienia dotyczą dokładnie jednego rozdziału lub ścieżki i wymagają przeglądu. Dla nowego obszaru preferować rozbudowę mapy. Nie używać ogólnych wyłączeń. Wynik automatyczny nie stanowi dowodu aktualności semantycznej ani zgody recenzenta.

Fragment limitu komunikatu w API jest porównywany z kodem źródłowym bez uruchamiania aplikacji. Po zmianie parametru wykonać `python3 docs/book/contracts.py --update`, przejrzeć różnicę i odpowiednio zaktualizować pozostałe rozdziały.

HTML i natywny widok wydruku całej książki powstają z tych samych zatwierdzonych źródeł. PDF jest opcjonalny: można zapisać go ręcznie z funkcji drukowania przeglądarki; CI nie generuje plików PDF. Cięższa kompilacja jest uruchamiana tylko przy zmianach infrastruktury dokumentacji lub książki. Publikacja wymaga zgody właściciela na zakres publiczny i konfigurację Pages.

## Zakres publiczny

Lista `public-scope.json` jawnie określa pliki źródłowe portalu. Nowe rozdziały lub zasoby wymagają przeglądu i aktualizacji polityki; obecny zakres obejmuje tylko Markdown. Nie kopiować dokumentacji operatorskiej ani dowodów audytowych do książki automatycznie. Kontrola wykrywa niejawne dołączenia plików, wybrane wzorce poświadczeń i niebezpieczne elementy; nie zastępuje ręcznego review treści przed publikacją ani oceny danych prywatnych.
