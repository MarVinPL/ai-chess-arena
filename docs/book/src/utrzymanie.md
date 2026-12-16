# Utrzymanie dokumentacji

Zmiana funkcjonalności, kontraktu, konfiguracji lub procedury powinna uwzględniać odpowiedni rozdział dokumentacji albo uzasadnienie braku wpływu w PR. Zgodność opisu z kodem wymaga przeglądu; sama zmiana pliku Markdown nie jest dowodem aktualności.

## Dokumentowanie etapów

Plik `AGENTS.md` określa obowiązek zapisywania decyzji, wyników, dowodów, blokerów, HOLD i następnego kroku w odpowiednim GitHub Issue oraz aktualizacji nadrzędnego EPIC po każdym zakończonym etapie. Zapis należy zweryfikować ponownym odczytem; nie zastępuje on dowodów odbioru ani odrębnych zgód na operacje. Zmiany tego pliku podlegają kontroli wpływu na niniejszy rozdział.

## Kontrola wpływu zmian

Workflow `docs-check.yml` analizuje różnicę między wspólnym przodkiem bazy PR i jego HEAD a HEAD. Uwzględnia obie ścieżki zmiany nazwy, usunięcia oraz nowe pliki. Mapa `docs/book/impact-map.json` wskazuje rozdziały; zmiana mapy nie usuwa obowiązku wynikającego z poprzedniej mapy. Historyczne materiały w `docs/` i testy są jawnie wyłączone, ale reguły domenowe mają pierwszeństwo. Tylko rzeczywista zmiana właściwego rozdziału lub dokładne uzasadnienie spełnia kontrolę mechaniczną.

Przykłady wpisów w opisie PR:

```text
Docs-no-impact: panel.md | Zmieniono wyłącznie formatowanie kodu, bez zmiany zachowania interfejsu.
Docs-unclassified: new_tool.py | Narzędzie pomocnicze do testów nie wpływa na udokumentowane zachowanie.
```

Uzasadnienia dotyczą dokładnie jednego rozdziału lub ścieżki i wymagają przeglądu. Dla nowego obszaru preferować rozbudowę mapy. Nie używać ogólnych wyłączeń. Wynik automatyczny nie stanowi dowodu aktualności semantycznej ani zgody recenzenta.

Fragmenty deterministyczne są porównywane z kodem bez uruchamiania aplikacji. Procedura aktualizacji znajduje się poniżej.

HTML i natywny widok wydruku całej książki powstają z tych samych zatwierdzonych źródeł. PDF jest opcjonalny: można zapisać go ręcznie z funkcji drukowania przeglądarki; CI nie generuje plików PDF. Na PR kompilacja jest selektywna; na main i przy ręcznym uruchomieniu workflow wykonywana jest po poprawnej walidacji. Pages zostało aktywowane decyzją właściciela (#530). Publikacja następuje po poprawnej walidacji main; rozszerzenie zakresu publicznego wymaga przeglądu.

## Zakres publiczny

Lista `public-scope.json` jawnie określa pliki źródłowe portalu. Nowe rozdziały lub zasoby wymagają przeglądu i aktualizacji polityki; obecny zakres obejmuje tylko Markdown. Nie kopiować dokumentacji operatorskiej ani dowodów audytowych do książki automatycznie. Kontrola wykrywa niejawne dołączenia plików, wybrane wzorce poświadczeń i niebezpieczne elementy; nie zastępuje ręcznego review treści przed publikacją ani oceny danych prywatnych.

## Aktualizacja fragmentów i przegląd

Polecenia lokalne (Python 3.11 lub nowszy, bez dodatkowych pakietów):

```sh
python3 docs/book/generated_facts.py
python3 docs/book/generated_facts.py --patch
python3 docs/book/generated_facts.py --update
python3 -m unittest discover -s docs/book -p 'test_*.py' -v
```

Pierwsze sprawdza zgodność; drugie wypisuje patch bez modyfikowania plików, trzecie aktualizuje tylko oznaczone bloki. Niepoprawny znacznik, niedozwolona wartość lub niespójny format źródła powodują błąd. CI przy rozbieżności proponuje patch, lecz nie omija review. Pozostałe akapity nie są automatycznie przepisywane. Zmiany funkcjonalne należy opisać razem ze zmianą kodu i testów w PR.

## Inwentaryzacja i odbiór

Etap Bootstrap używa statycznej inwentaryzacji z pełnego SHA; skrypt nie importuje aplikacji. Inwentaryzacja jest materiałem pomocniczym poza publikowanym src. Analiza statyczna pozwala wskazać źródła, ale nie potwierdza aktywnych ustawień, dostępności usług ani fizycznych E2E. Przy końcowym odbiorze należy porównać opisy z aktualnym main, aktualnymi wynikami CI, fizycznymi testami, linkami, wydrukiem i zakresem publicznym.

Źródła i testy: [docs/book/impact.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/docs/book/impact.py), [docs/book/impact-map.json](https://github.com/MarVinPL/ai-chess-arena/blob/24be3b3a0e81d4b78a912e91f4d17c5d89cf66b2/docs/book/impact-map.json), [docs/book/public_scope.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/docs/book/public_scope.py), [docs/book/contracts.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/docs/book/contracts.py).

Implementacja: [docs/book/generated_facts.py](https://github.com/MarVinPL/ai-chess-arena/blob/24be3b3a0e81d4b78a912e91f4d17c5d89cf66b2/docs/book/generated_facts.py), [docs/book/bootstrap_inventory.py](https://github.com/MarVinPL/ai-chess-arena/blob/24be3b3a0e81d4b78a912e91f4d17c5d89cf66b2/docs/book/bootstrap_inventory.py).
