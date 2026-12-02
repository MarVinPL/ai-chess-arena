# Współdzielone środowisko E2E na VPS

Zasób: użytkownik debian, /home/debian/.local/share/playwright-tools,
launcher /home/debian/.local/bin/playwright-run. Node.js 20.19.2,
Playwright 1.65.1, systemowy /usr/bin/chromium (zweryfikowano 156).
Bez serwisu sieciowego, dodatkowych przeglądarek i opłat licencyjnych.
Nie korzysta z instalacji Browser VPS.

## Odtworzenie

Z checkoutu repozytorium z zatwierdzonymi plikami:

    sh deploy/playwright-tools/install.sh
    "$HOME/.local/bin/playwright-run" "$HOME/.local/share/playwright-tools/smoke.cjs"

Wymagania: Node.js, npm, systemowy Chromium i działający sandbox.
Manifest oraz lockfile przypinają wersje; npm ci pomija skrypty instalacyjne.
Aktualizacje wersji wymagają PR, nowego lockfile i ponownego smoke testu.

## Użycie z innych projektów

    "$HOME/.local/bin/playwright-run" /ścieżka/do/testu.cjs

Skrypty CommonJS mogą używać require('playwright'). Launcher ustawia
NODE_PATH i PLAYWRIGHT_CHROMIUM_EXECUTABLE. Dla ESM należy importować
pakiet z jawnej ścieżki współdzielonego środowiska.
Uruchamiać chromium.launch z executablePath ze zmiennej środowiskowej,
headless:true i chromiumSandbox:true. Każdy test używa nowego BrowserContext,
a browser.close() wywołuje w finally. Testować na izolowanych danych,
nie na aktywnych turniejach. Nie zapisywać tokenów ani sesji do repozytorium.

## Porządkowanie

Screenshoty smoke testu są w pamięci. Testy projektowe mają usuwać własne
tymczasowe profile i artefakty po zakończeniu. Nie usuwać cache ani
instalacji innych projektów. Nie uruchamiać instalatora równocześnie
z testami korzystającymi ze wspólnego środowiska.

## GitHub-hosted CI (#532)

`Browser E2E` korzysta z istniejącego Chrome na Ubuntu 24.04, bez instalowania akcji Marketplace lub drugiej przeglądarki. `npm ci --ignore-scripts` w `deploy/playwright-tools` z `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1` zachowuje istniejący lockfile. Launcher dostaje `PLAYWRIGHT_TOOLS_HOME` i `PLAYWRIGHT_CHROMIUM_EXECUTABLE` z joba. `sandbox-check.cjs` sprawdza flagi uruchomieniowe oraz rzeczywisty raport `chrome://sandbox` (PID, network namespaces, seccomp); brak dowodu kończy job błędem. Nie zmieniamy konfiguracji VPS. Workflow integruje 11 regresji headless, test natywnego zoomu 200% w izolowanym Xvfb i 36 skanów axe-core 4.14.1 (MPL-2.0, brak dodatkowych zależności, przypięty SHA-512 w lockfile). Natywny zoom sprawdza sandbox tej samej instancji headed, DPR 2×, szerokość viewportu około 1/2 oraz niezmieniony CSS zoom i visualViewport.scale. Skanowanie WCAG A/AA raportuje violations i incomplete; potwierdzone naruszenia kończą test błędem, bez wyłączeń reguł. Wyniki incomplete wymagają oceny ręcznej. Negatywna regresja wymaga wykrycia nieetykietowanego przycisku. Zakres UI Android jest syntetyczny, nie jest fizycznym testem workera. Zmiany w manifestach dotyczą repozytorium i CI, a nie działającej instalacji VPS.

Lokalne odtworzenie w osobnym checkoutcie (nie zmienia wspólnej instalacji):
```sh
export PLAYWRIGHT_TOOLS_HOME="$PWD/deploy/playwright-tools"
export PLAYWRIGHT_CHROMIUM_EXECUTABLE=/usr/bin/chromium
(cd deploy/playwright-tools && PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --ignore-scripts)
python3 -m venv /tmp/arena-e2e-venv
/tmp/arena-e2e-venv/bin/python -m pip install -r requirements.txt
export PYTHON=/tmp/arena-e2e-venv/bin/python
sh deploy/playwright-tools/run tests/e2e/sandbox-check.cjs
bash tests/e2e/run-regressions.sh headless
bash tests/e2e/run-regressions.sh native
bash tests/e2e/run-regressions.sh axe
```
Każdy wynik musi zostać oceniony niezależnie; usuń własne środowisko tymczasowe po zakończeniu. W CI zmiany wyłącznie dokumentacyjne otrzymują NOT APPLICABLE.
