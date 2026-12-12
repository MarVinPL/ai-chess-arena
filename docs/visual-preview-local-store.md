# Visual Preview — lokalny magazyn VPS (#569, 6P.2)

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
dry_run(), recover_synthetic(). Bez CLI produkcyjnego, systemd, połączeń z siecią, GitHub
upload/download, capture ani transportu DELETE. Caller zapewnia pusty
prywatny scratch root oraz kontrolowanego właściciela i nadrzędną
ścieżkę; wszystkie operacje realizuje jedna zaufana tożsamość.
Planowana docelowa ścieżka /var/lib/arena-visual-preview nie jest tworzona.

- series/{www,android}/{capture_id}/: PNG, manifest.json, SHA256SUMS,
  receipt.json. Bez dodatkowego ZIP.
- .staging/: jedna prywatna transakcja na tym samym filesystemie.
- .state/: stabilny lock flock, ledger.json z receipt i pinem indeksu, transaction.json podczas zapisu.
- index.html: współdzielony renderer galerii (CSP, filtry, porównanie),
  wyraźnie oznaczone dane syntetyczne, względne ścieżki bez kopii PNG.

Każdy odczyt i zapis pod wspólną blokadą. Inwentarz jest wyliczany z całego
drzewa i uzgadniany z ledgerem, nie z HTML. Katalogi 0700, pliki 0600,
dirfd, NOFOLLOW, jeden właściciel i filesystem, zakaz hardlinków,
specjalnych plików i nieznanych wpisów. Założenie: zaufany pojedynczy writer,
brak dostępu innych procesów do zapisu root/parent; check+rename chroniony
tym lockiem, nie jest ochroną przed równoległym złośliwym procesem tego UID.

Zapis: admission przed staging; walidacja źródła i niezależnego receipt,
trwały write-ahead journal (poprzedni i proponowany ledger, dokładny
capture_id, piny indeksów i niezależne receipt), fsync journal i katalogu
przed staging. Kopiowanie tylko oczekiwanych ograniczonych bajtów, ponowna
walidacja staging, fsync, rename katalogu na tym samym filesystemie, fsync
katalogów, atomowa podmiana ledger i indeksu. Atomowość dotyczy serii
i pojedynczych plików, nie globalnej transakcji wieloplikowej.
Journal usuwany dopiero po pełnej weryfikacji i fsync stanu końcowego.

## Rekoncyliacja 6P.2

Jawne recover_synthetic() pod tym samym stabilnym flock (otwierany
przez przypięty dirfd, bez odtwarzania brakującego locka) pozwala
dokończyć dokładnie jedną wcześniej zapisaną i zatwierdzoną transakcję.
Sprawdza cały inwentarz, wszystkie istniejące receipt, PNG, TTL,
niezmienione protected, poprzedni/proponowany ledger i deterministyczne
piny indeksów. Dopuszcza wyłącznie osiągalne stany transakcji:
kompletny staging, seria po rename, ledger po rename, indeks po rename;
dokładne .next można wznowić, niekompletne/zmienione .next blokują.
Ponownie sprawdza dysk, inode i zegar, synchronizuje pliki i katalogi
przed wznowieniem rename. Nie zmienia daty capture ani expiry.
Brak journal, brak pełnych danych, brakujące/nieznane serie, częściowy
journal, uszkodzone bajty, wygasłe dowody lub niedostateczne zasoby
oznaczają odmowę i zachowanie wszystkich danych do ręcznego odbioru.
Nie odzyskuje niezatwierdzonej serii na podstawie jej własnego receipt.
Nie usuwa żadnych PNG/serii; usuwany jest tylko zweryfikowany marker
zakończonej transakcji. Wywołanie na czystym magazynie jest idempotentne.
Nie ma automatycznego wywołania przy starcie usługi w tym PR.

Przed serwowaniem przyszła usługa musi sprawdzać spójność pod blokadą,
także po restarcie. Sam statyczny HTML nie gwarantuje fizycznego TTL
ani poprawności po awarii; nie udostępniać go bez zaufanego gate.
Gwarancja dotyczy pojedynczego zaufanego writera, nie złośliwego procesu
o jego UID ani dowolnej utraty danych na poziomie dysku. Testy obejmują
przerwanie procesu, nie rzeczywisty zanik zasilania.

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
plików/katalogów, maksymalnie 512 wpisów, bounded depth. Wstępnie 48 MiB
na dodatkową transakcję (w tym journal i metadane), potem ponowny check przy staging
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
6P.2: 31 testów magazynu, rzeczywiste osobne procesy flock i wymuszone
zakończenie procesu podczas commit, wznowienie pełnego staging/rename/
ledger/index, odrzucenie częściowych danych, nieznanych wpisów, tamper,
przekroczenia limitu, braku zasobów i expiry. 6P.3 — osobno zatwierdzane usługi/katalogi i dry-run.
6R — realny producent dopiero po odbiorze istniejącej instalacji.
Nie importować istniejącego GitHub artefaktu, nie zmieniać jego TTL,
nie wznawiać starego publishera. Android i pozostałe platformy nadal TODO.

### Dedykowany wolumen — etap 6P.3B

Tryb docelowy ma osobną politykę DedicatedVolume: weryfikacja faktycznego
loop mount i pinów backing/fsid oraz niezależnych rezerw / i /data.
Dotychczasowe testowe Store bez tej polityki nie zmienia zachowania.
Dry-run używa istniejącego flock przez O_RDONLY; jednostki pozostają
szablonami. Zobacz [plan i kontrakt wolumenu](visual-preview-volume.md).
Nie ma fizycznej retencji, readera HTTP ani instalacji w tym PR.

## #601: one historical WWW import (source only)

See [visual-preview-historical.md](visual-preview-historical.md).
The separate exact schema3 receipt and historical ledger mode
authorize only the reviewed original artifact, after a fresh
root-controlled handoff and qualified time. Transition only from
an empty validated synthetic store through the existing durable
journal; no reinit, mixed series, new producer, deletion or
synthetic recovery/ACL downgrade. Actual provisioning/import
remain separate approvals.

## Purpose-bound historical admission (#603)

Historical preparation, commit and explicit recovery require the
historical-import scope of the shared durable clock. The root handoff
schema 2 also binds generation and purpose; no stale approval reuse.
Read-only historical audit accepts either valid scope with the same
reservation throughout, never authorizing publication or deletion.
Receipt, ledger, journal and ACL semantics remain unchanged.
