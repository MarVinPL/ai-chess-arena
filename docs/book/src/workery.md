# Workery

Status: do opracowania i weryfikacji. Nie deklaruje wsparcia żadnej platformy ani wyniku fizycznych testów.

Zakres: macierz platform, instalacja, konfiguracja, inferencja, zasoby, telemetria, aktualizacje i diagnostyka.

## Niezależny nadzorca Android

Kod przygotowuje oddzielny pakiet nadzorcy z izolowanym executorem oraz wzajemną weryfikacją bieżących certyfikatów i UID. Worker przekazuje tylko zweryfikowany deskryptor GGUF i identyfikatory przydziału. Dziennik utrwalony przed ofertą blokuje nowe wykonanie, zmianę poświadczeń i konserwację zasobów do uzyskania dokładnego dowodu zakończenia. Po restarcie można ponowić identyczną ofertę przed rejestracją albo odtworzyć zapisany podpisany dowód. Utrata dowodu przed jego trwałym zapisem pozostawia blokadę. Brak przypiętych certyfikatów i wyłączone bramki nie pozwalają uruchomić tej ścieżki domyślnie. Testy na fizycznym urządzeniu pozostają osobnym odbiorem.
