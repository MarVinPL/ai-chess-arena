# API i protokoły

Status: do opracowania i weryfikacji.

Zakres: kontrakty, wersjonowanie, przydziały, checkpointy, obsługa błędów i odzyskiwanie.

## Parametr odczytywany z kodu

<!-- BEGIN generated: remote-worker-message-limit -->

Limit rozmiaru reprezentacji komunikatu w walidatorze protokołu: **16384 bajtów**.

<!-- END generated: remote-worker-message-limit -->

To parametr walidatora, a nie deklaracja limitu transportu HTTP ani potwierdzenie fizycznego odbioru.

## Nadzorowana inferencja Android v4

Kontrakt pozostaje wyłączony domyślnie. Worker oferuje dokładny przydział i dzierżawę przez `native-stop-handoff`; niezależny obserwator podpisuje rejestrację, wynik lub potwierdzenie śmierci izolowanego executora. `native-stop-handoff-status` zwraca uwierzytelniony, związany z nonce stan pending, registered lub terminated dla konkretnego job i skrótu dzierżawy. Sam status nie zatwierdza ruchu, nie zwalnia dzierżawy Areny i nie zezwala na instalację. STOP wymaga dowodu obserwatora, trwałego raportu Workera i transakcji checkpointu Areny. Osobny podpisany `stop_claim` obsługuje STOP po ofercie, ale przed rejestracją wykonawcy; nie zezwala na załadowanie modelu.
