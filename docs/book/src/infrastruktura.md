# Infrastruktura

Status: do opracowania i weryfikacji.

Zakres: ogólna architektura wdrożenia, wymagania, konfiguracja z bezpiecznymi placeholderami i diagnostyka. Szczegóły operatorskie podlegają osobnemu przeglądowi przed publikacją.


## Izolowane środowisko testów WWW

Wspólny manifest i lockfile w `deploy/playwright-tools` przypinają Playwright 1.65.1 i axe-core 4.14.1 (MPL-2.0, bez dodatkowych zależności wykonawczych). Instalacja używa `npm ci --ignore-scripts` bez pobierania przeglądarki. GitHub-hosted CI wykorzystuje istniejący Chrome z obrazu Ubuntu 24.04 oraz Xvfb do natywnego zoomu. Testy korzystają z syntetycznych fixture i izolowanego backendu loopback; nie korzystają z produkcji. Konfiguracja działającego środowiska VPS nie jest zmieniana przez ten workflow.
