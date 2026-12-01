# Infrastruktura

Status: do opracowania i weryfikacji.

Zakres: ogólna architektura wdrożenia, wymagania, konfiguracja z bezpiecznymi placeholderami i diagnostyka. Szczegóły operatorskie podlegają osobnemu przeglądowi przed publikacją.

## Granica wykonania nadzorowanego

Nie dodano usługi VPS, portu ani kontenera. Ścieżka v4 używa istniejącego HTTPS Areny i osobnego pakietu Android; wewnątrz urządzenia przekazywanie następuje przez Binder. Obserwator i Worker nie współdzielą UID ani prywatnych kluczy. Konfiguracja wdrożeniowa (nieobjęta bieżącym PR) musi wskazywać zaufane publiczne certyfikaty pakietów i przypiąć niezależny publiczny klucz obserwatora.
