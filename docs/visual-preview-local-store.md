# Visual Preview — lokalny magazyn VPS (#569, 6P.1)

Status: źródłowy prototyp **wyłącznie syntetyczny**, nie wdrożony.
Agent Browser jest zależnością blokującą rzeczywiste capture
([vps-admin-tools#8](https://github.com/MarVinPL/vps-admin-tools/issues/8),
[#13](https://github.com/MarVinPL/vps-admin-tools/issues/13),
[#14](https://github.com/MarVinPL/vps-admin-tools/issues/14)).
Nie instalujemy dodatkowej przeglądarki. Dotychczasowy publisher GitHub OFF.
Historyczny kontrakt v1 i adapter odczytowy nadal obowiązują dla dowodów Actions.

## Kontrakt lokalny

tools/visual_preview_local.py definiuje oddzielną kopertę schema 2,
origin=vps, evidence_class=synthetic-test, runtime=synthetic-fixture.
Zawiera capture_id i execution_id (UUID v4), dokładny source/build SHA,
input/runtime release SHA256, wersję, profil danych, UTC capture/expiry.
Limit siedmiu dni od oryginalnego capture, 32 MiB PNG/serię,
8 MiB/PNG, maks. 12 obrazów. Reuse ścisłego parsera PNG, bounded read,
SHA-256 i kwalifikacji nazw z v1. WWW wymaga całego zestawu ekranów.
Android w tym module to wyłącznie fixture do testu izolacji magazynu;
nie jest kwalifikacją #568. Prawdziwy runtime, origin GitHub, fikcyjne
run/job i nieznane pola są odrzucane.

Niezależnie zaufany caller przekazuje receipt (schema, capture, manifest
SHA-256, protected). Nie obliczać autoryzacji z niezaufanego manifestu.
Na tym etapie niezależność receipt jest kontraktem wywołującego,
nie istnieje jeszcze produkcyjny mechanizm jego wystawiania.
Ledger zaufanego writera i kopia receipt w serii muszą być zgodne.
Atak z uprawnieniami writera/root pozostaje poza granicą tej biblioteki.
Przyszły adapter musi dostarczyć zweryfikowane rzeczywiste pochodzenie,
izolowany handoff i źródłowy/runtime fingerprint; nie zmieniać etykiety
syntetycznej na rzeczywistą bez kwalifikacji.

## Magazyn

tools/visual_preview_local_store.py udostępnia wyłącznie bibliotekę:
Store(root, clock=...), initialize_synthetic(), commit_synthetic(),
dry_run(). Bez CLI produkcyjnego, systemd, połączeń z siecią, GitHub
upload/download, capture ani transportu DELETE. Caller zapewnia pusty
prywatny scratch root oraz kontrolowanego właściciela i nadrzędną
ścieżkę; wszystkie operacje realizuje jedna zaufana tożsamość.
Planowana docelowa ścieżka /var/lib/arena-visual-preview nie jest tworzona.

- series/{www,android}/{capture_id}/: PNG, manifest.json, SHA256SUMS,
  receipt.json. Bez dodatkowego ZIP.
- .staging/: jedna prywatna transakcja na tym samym filesystemie.
- .state/: stabilny lock flock, ledger.json z receipt i pinem indeksu.
- index.html: współdzielony renderer galerii (CSP, filtry, porównanie),
  wyraźnie oznaczone dane syntetyczne, względne ścieżki bez kopii PNG.

Każdy odczyt i zapis pod wspólną blokadą. Inwentarz jest wyliczany z całego
drzewa i uzgadniany z ledgerem, nie z HTML. Katalogi 0700, pliki 0600,
dirfd, NOFOLLOW, jeden właściciel i filesystem, zakaz hardlinków,
specjalnych plików i nieznanych wpisów. Założenie: zaufany pojedynczy writer,
brak dostępu innych procesów do zapisu root/parent; check+rename chroniony
tym lockiem, nie jest ochroną przed równoległym złośliwym procesem tego UID.

Zapis: admission przed staging; walidacja źródła i niezależnego receipt,
kopiowanie tylko oczekiwanych ograniczonych bajtów, ponowna walidacja
staging, fsync, rename katalogu na tym samym filesystemie, fsync
katalogów, atomowa podmiana ledger i indeksu. Atomowość dotyczy serii
i pojedynczych plików, nie globalnej transakcji wieloplikowej.
Awaria może pozostawić staging, osieroconą serię, .next lub rozbieżny
indeks. Następna operacja odmawia; brak automatycznego kasowania,
rollbacku i rekoncyliacji w 6P.1. Przed serwowaniem przyszła usługa musi
sprawdzać spójność pod blokadą, także po restarcie. Sam statyczny HTML
nie gwarantuje fizycznego TTL ani poprawności po awarii; nie udostępniać
go bez zaufanego gate. Automatyczna rekoncyliacja jest etapem 6P.2.

## Limity i retencja

Maks. 5 fizycznie obecnych kompletnych serii na platformę; przy pełnym
magazynie odmowa przed staging, bez rotacji na podstawie zamiaru
przechwycenia. Wygasłe serie są raportowane, wyłączane z widoku przez
istniejący mechanizm expiry i blokują admission do osobnego maintenance.
Dry-run zwraca jedynie kandydatów wygasłych; przy konflikcie chronionego
dowodu nie zwraca żadnego. Przy nieznanych plikach/niekompletnym stanie
nie generuje pozytywnego planu. deletion_authorized=false,
real_capture_authorized=false zawsze. Brak fizycznego kasowania;
systemd timer i polityka usuwania wymagają oddzielnej zgody.

Budżet aplikacyjny 1 GiB łącznie, logical i allocated bytes wszystkich
plików/katalogów, maksymalnie 512 wpisów, bounded depth. Wstępnie 40 MiB
na najgorszą dodatkową transakcję, potem ponowny check przy staging
przed rename i metadanymi. Rezerwa 11 GiB i 350000 inode pozostaje
zgodna z Agent Browser. Nie jest to hard quota: równoległe zadania
systemowe mogą zmienić wolną przestrzeń, a awaria może wymagać
administracyjnej rekoncyliacji. Twarde limity filesystemu, fizyczny TTL,
systemd i dostęp read-only do galerii są warunkami późniejszego odbioru.

## Testy i granica wdrożenia

tests/test_visual_preview_local_store.py — izolowane tymczasowe katalogi,
syntetyczne PNG, kontrolowany zegar i statvfs: 0–5, szósta odmowa,
izolacja platform, wygaśnięcie, dowody chronione, zmiana receipt/hash,
odrzucanie rzeczywistego producenta, unknown, symlink/hardlink,
konkurencja, duplikaty, zasoby, awaria commit, zegar, index, pełny WWW.
Testy nie wymagają Chrome, Agent Browser, API ani rzeczywistych danych.
Etap 6P.2 rozszerzy dowody crash/recovery, współbieżności i budżetu,
rozliczy CI. 6P.3 — osobno zatwierdzane usługi/katalogi i dry-run.
6R — realny producent dopiero po odbiorze istniejącej instalacji.
Nie importować istniejącego GitHub artefaktu, nie zmieniać jego TTL,
nie wznawiać starego publishera. Android i pozostałe platformy nadal TODO.
