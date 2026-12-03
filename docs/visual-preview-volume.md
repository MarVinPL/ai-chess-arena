# Visual Preview — dedykowany wolumen VPS (#569, 6P.3B)

Wyłącznie kod i szablony. Nie zainstalowano konta, pliku, wolumenu,
montowania, usług ani harmonogramu. Realny capture nadal zależy od
vps-admin-tools#8/#13/#14 i nie jest dostępny. Publisher GitHub OFF.
Historyczne dowody v1 pozostają bez zmian.

## Rozdzielenie danych i kodu

| Lokalizacja | Przeznaczenie |
|---|---|
| /opt/arena-visual-preview/releases/<pełny SHA> | root-owned kod bez zapisu dla usługi |
| /opt/arena-visual-preview/current | root-owned wskaźnik zweryfikowanego release |
| /etc/arena-visual-preview/volume.json | zatwierdzona konfiguracja tożsamości |
| /data/arena-visual-preview-volume/store.ext4 | prealokowany backing file dokładnie 1 GiB |
| /var/lib/arena-visual-preview | osobne montowanie ext4 loop |
| /var/lib/arena-visual-preview/store | prywatny root magazynu (0700) |

Konto arena-visual-preview: statyczne, nologin, bez sudo, bez dodatkowych
grup, z własną grupą. Backing directory root:root 0711, backing file
root:root 0600, pojedynczy regularny plik. Mountpoint i root filesystemu
root-owned, bez zapisu przez konto usługi, root magazynu 0700 owned
przez usługę. Kod i konfiguracja root-owned, config odczytywalny
przez usługę (np. 0644), bez group/other write. Nie montować istniejącej
partycji inaczej ani nie modyfikować /data/development. Bez dodatkowych
pakietów quota. Przy osobno zatwierdzonym tworzeniu pliku: pełna alokacja,
format ext4 bez discard, inode count np. 4096, UUID niezależnie zapisany,
sprawdzenie st_size/st_blocks po formatowaniu. Nie używać sparse file,
autogrow ani automatycznego formatowania. Narzut metadanych ext4 zmniejsza
użyteczne miejsce poniżej 1 GiB, narzut alokacji na /data rozliczyć
osobno. Twardy limit wynika z pojemności obrazu, nie z project quota.
Nie ma skryptu provisionującego ani polecenia wykonującego mount w tym PR.

## Kontrakt tożsamości i resource gate

tools/visual_preview_volume.py: DedicatedVolume jest jawną polityką
dla docelowego magazynu; domyślny Store dla izolowanych fixtures
zachowuje poprzednie wymagania. Weryfikacja przed operacją i ponownie
przy admission/rezerwie metadanych, bez możliwości wyboru alternatywnej
ścieżki z CLI. Konfiguracja schema 1 (bez sekretów) wymaga dokładnie:
schema, backing_inode (dodatni), data_device (major:minor),
filesystem_uuid (pełny UUID ustalony przy odbiorze), filesystem_fsid
(niezależny odczyt os.statvfs(...).f_fsid przy odbiorze). Nie ma
domyślnych wartości ani przykładowego aktywnego config.

Weryfikacja runtime: fdinfo mnt_id i /proc/self/mountinfo, dokładne
mountpointy /, /data i /var/lib/arena-visual-preview, ext4, odrębne
urządzenia, root montowania "/", właściwe opcje nodev/nosuid/noexec,
loop source; pinned fd magazynu musi wskazywać ten sam inode i mount ID
co oczekiwany store. Weryfikacja /sys/dev/block/.../loop/backing_file,
offset=0, limit 0 (pełny plik) lub 1 GiB, size dokładnie 1 GiB,
root-owned backing file na /data, pin inode, rozmiar i prealokacja;
fsid musi zgadzać się z zatwierdzonym config. Read-only mount namespace
jest dozwolony dla audytu. Brak któregokolwiek dowodu -> odmowa.
Zaufany root i brak nieautoryzowanych zmian mount/config są granicą
modelu. Pełny UUID w config jest dowodem provisioningu, nie udajemy
odczytu UUID z /dev w sandboxie PrivateDevices. Przed aktywacją
administrator musi niezależnie zweryfikować pełny UUID, fsid, inode,
backing i rzeczywiste powiązanie loop; po zmianie/reformatowaniu
wymagany nowy odbiór. Nie zmieniać pinu automatycznie.
Należy jeszcze potwierdzić dostępność sysfs i dokładne mountinfo
w rzeczywistym sandboxie usługi, w tym po restarcie VPS.

Rezerwy niezależne:
- / i /data: każdy co najmniej 11 GiB i 350000 wolnych inode;
  backing jest już prealokowany, więc nie doliczamy jego 1 GiB drugi raz.
- Dedykowany FS: maks. 1 GiB rozmiaru fizycznego i 65536 inode,
  odpowiedni f_bavail/f_favail dla 48 MiB/32 inode transakcji oraz
  dodatkowych metadanych, 1 GiB limit aplikacyjny (logical/allocated
  bytes), 512 wpisów, 5 fizycznych serii/platformę, 7 dni.
- Resource gate nie zastępuje niezależnego limitu całego VPS ani
  zarządzania współbieżną ciężką pracą. Brak miejsca, brak mount,
  nieznana seria, niekompletna transakcja, expiry lub niezgodność
  dowodów => fail-closed. Brak rotacji/usuwania w tym etapie.

## CLI i jednostki źródłowe

python3 -B -m tools.visual_preview_local_audit --dry-run (wyłącznie
w przyszłym zweryfikowanym release i zainstalowanej konfiguracji).
Nie przyjmuje root path, nie tworzy katalogu, nie inicjalizuje,
nie wykonuje recovery ani DELETE. Otwiera istniejący lock O_RDONLY,
uzyskuje ten sam flock; brak locka blokuje. Raport JSON nie autoryzuje
capture ani usuwania, a physical_retention_enforced=false. Błędy
wejściowe i niespójny inwentarz kończą się kodem niezerowym; fizycznie
pełny magazyn jest raportowany jako capacity_available=false.

deploy/visual-preview/systemd zawiera:
- var-lib-arena\x2dvisual\x2dpreview.mount (osobne montowanie, Requires
  i After data.mount, warunek mountpoint /data; bez [Install]);
- arena-visual-preview-audit.service (oneshot, Requisite istniejących
  montowań, nie montuje automatycznie; bez RW ścieżek, ProtectSystem=strict,
  ProtectHome, PrivateTmp/Devices/Network, bez capabilities, AF_UNIX,
  256 MiB/25% CPU/32 tasks, timeout 120 s);
- arena-visual-preview-audit.timer (co 5 minut, Persistent=true,
  wyłącznie raport). Nie włączać ani uruchamiać teraz.

Nie istnieje jednostka rzeczywistej retencji ani reader HTTP. Nadal
wymagany osobny plan prywatnego serving z walidacją TTL po stronie
serwera; bez publicznego ingressu, zmian Caddy, dostępu do .state/.staging.
Retencja fizyczna wymaga odrębnej zgody i crash-safe maintenance journal.
Timer nie jest gwarancją fizycznego usunięcia przy awarii zasilania.

## Odbiór

Testy offline: syntetyczne fdinfo/mountinfo/sysfs/statvfs, niezgodne
urządzenia, brak mount, bind subdir, niewłaściwy backing/inode/size/
alokacja/fsid, niezależne niedobory zasobów, CLI i szablony jednostek;
regresje magazynu i historycznego adaptera. systemd-analyze verify
z lokalną fixture data.mount (nie uruchamia usług). Następny etap:
review i CI, osobna zgoda na merge oraz dopiero po nim przygotowanie
izolowanego wolumenu i odbiór faktycznych mount flags, pełnego UUID,
ENOSPC/inode, restart, braku fallback, braku uprawnień zapisu audytu
i limitów cgroup. Bez rzeczywistych testów przeglądarki do 6R.
