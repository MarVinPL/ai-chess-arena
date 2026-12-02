# Modele i turnieje

Status: dokumentacja robocza, zweryfikowana względem analizowanego kodu i testów; końcowy odbiór pozostaje w #498. Nie potwierdza wdrożenia ani fizycznego E2E.

Zakres: katalog i dopuszczenie modeli, integralność artefaktów, cache, reguły gry, harmonogramy i wyniki.

## Rejestr, dopuszczanie i artefakty

Rejestr odróżnia model od wersji i konkretnego artefaktu. `model_admission.apply_decision` operuje na dokładnym artefakcie i zaufanym dowodzie decyzji; katalog nie stanowi sam w sobie zgody na dopuszczenie. Uprawnienia operacyjne są oddzielne od dopuszczenia turniejowego: testy obejmują brak domyślnych uprawnień, powiązanie zgody z dokładną rewizją, zależność EVALUATION od TEST_ONLY i brak przyznawania TOURNAMENT przez rejestr uprawnień operacyjnych.

## Plan turnieju

`create_round_robin` wymaga co najmniej dwóch aktywnych wpisów po wykluczeniach i procentu awansu 75–90. Dla każdej pary tworzy dwa spotkania z zamienionymi kolorami, więc przy N uczestnikach plan ligi zawiera N × (N − 1) partii. Domyślny procent w tej funkcji wynosi 80. Plan uwzględnia brakującą wersję modelu jako przeszkodę wykonania, zamiast ukrywać uczestnika. W tabelach są także dane dotyczące późnych przyjęć i ich rozstrzygnięć; pełne warunki wykonania wymagają dalszego review.

## Warianty i inferencja

Standardowy wariant używa zwykłej planszy szachowej. `EliminationBoard` stosuje ruchy figur z możliwością zbicia króla przeciwnika; szach i mat nie ograniczają legalnych ruchów, a zbicie króla kończy wariant. Testy obejmują zbicie króla obu kolorów, możliwość ruchu mimo szacha i odtworzenie końcowej pozycji. Nie utożsamiamy tej implementacji z inną, planowaną odmianą reguł.

`normalize_inference_config` dopuszcza pola thinking, temperature i max_tokens; sprawdza typy oraz zakresy. Budżet konfiguracji modelu i bardziej restrykcyjne limity protokołu Workera to różne granice. Zapis checkpointu umożliwia kontrolowane odtworzenie stanu, ale nie jest dowodem poprawnego wznowienia na każdym urządzeniu.

Źródła i testy: [model_admission.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/model_admission.py), [model_permissions.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/model_permissions.py), [league.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/league.py), [elimination_chess.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/elimination_chess.py), [tests/test_model_permissions.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_model_permissions.py), [tests/test_elimination_chess.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_elimination_chess.py), [tests/test_model_admission.py](https://github.com/MarVinPL/ai-chess-arena/blob/8a43e20ea3bd1220bfbed67b271b21a0c82d8ce6/tests/test_model_admission.py).

## Kolejność rekomendacji (#400)

Odczyt respektuje priorytet checkpointu, następnie pierwszą oczekującą parę ligi, następnie oczekujący mecz istniejącej ostatniej rundy draft. Nie tworzy rozstawień ani nowych rund. Nie wskazuje późniejszej pary jako gotowej do wykonania. Turniej zatrzymany lub blokada wznowienia wykluczają rekomendację; checkpoint pozostaje priorytetem, ale do chwili osobnej autorytatywnej rekoncyliacji nie ma pozytywnej rekomendacji nowego przydziału. Obaj zawodnicy muszą mieć dokładnie dopuszczone przypięte wersje; wybrany model dodatkowo musi przejść jednoznaczne źródło Android #295. Nie dopasowuje się wersji po samym digest. Obecna ocena zasobów dotyczy jednego GGUF, więc konfiguracja wybranego modelu z artefaktem towarzyszącym draft pozostaje niepotwierdzona.
