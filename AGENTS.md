# AGENTS.md

## Dokumentowanie etapów i postępu EPIC

Zasada właściciela z 16.12.2026 obowiązuje w całym projekcie AI Chess Arena. Źródło decyzji: [EPIC #307 — stała zasada dokumentowania](https://github.com/MarVinPL/ai-chess-arena/issues/307#issuecomment-7786146358).

- Po każdym zakończonym etapie zapisz w odpowiednim GitHub Issue zatwierdzone decyzje, wyniki, dowody (SHA, PR, run, attempt i job, jeśli istnieją), rzeczywiste blokery i HOLD oraz dokładny następny krok.
- Zaktualizuj postęp nadrzędnego EPIC: krótki status i odsyłacz do szczegółowego wpisu. Odhaczaj kryteria wyłącznie po udokumentowanym spełnieniu; nie zamykaj Issue bez dowodu.
- Przed zapisem odczytaj istniejące wpisy, wyklucz duplikaty, zachowaj historyczne dowody i stosuj stabilne identyfikatory etapów. Zweryfikuj zapis ponownym odczytem.
- Rozróżniaj projekt, implementację, odbiór i wdrożenie. Brak dowodu nie jest PASS. Kompresja czatu nie zastępuje dokumentacji na GitHub.
- Jeżeli etap wyklucza zapis (np. jest wyłącznie odczytowy), zachowaj wynik w raporcie i uzyskaj odrębną zgodę na publikację; nie obchodź ograniczeń operacji zapisu.
- Zasada nie jest zgodą na zmianę kodu, CI, merge, zamknięcie Issue, aktywację, wdrożenie lub dodatkowe koszty. Zachowaj wszystkie obowiązujące HOLD, osobne zgody, politykę zerowych dodatkowych kosztów i proces 1 implementacyjne Issue → 1 branch → 1 PR do main. Nie zmieniaj bezpośrednio main.
