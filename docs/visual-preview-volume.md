# Visual Preview — dedykowany wolumen VPS (#569, 6P.3G)

W 6P.3D/E przygotowano wolumen i zainstalowano wcześniejszy release
f7902df5c75c79c61ecbd4f664e35662e3749977; jednorazowy audyt PASS.
6P.3G zmienia wyłącznie źródła, bez aktualizacji konfiguracji VPS.
Timer pozostaje disabled/inactive. Realny capture nadal zależy od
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
  i After data.mount, warunek mountpoint /data; [Install]
  WantedBy=multi-user.target);
- arena-visual-preview-audit.service (oneshot, Requisite istniejących
  montowań, AssertPathIsMountPoint dla /data i dedykowanego mountu;
  brak bezpośredniego pull-in; patrz migracja grafu poniżej;
  bez RW ścieżek, ProtectSystem=strict,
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

## 6P.3G — rozdzielenie boot i audytu

Dowód 6P.3E/F: przy starym linku local-fs.target.wants uruchomienie
audit.service po odmontowaniu wznowiło montowanie przez Requires=sysinit.target
-> Wants=local-fs.target -> Wants=dedykowany mount. Requisite nie jest
samodzielną krawędzią aktywacji; assertion i After również nie są.
Timer z domyślnymi zależnościami ma analogiczną drogę. Brak fallback
na dysk systemowy został potwierdzony niezależnie.

Źródła teraz deklarują [Install] WantedBy=multi-user.target. Standardowy
graphical.target obejmuje multi-user.target; zachowane domyślne zależności
mount (w tym ordering względem local-fs.target). Nie dodawać After=basic.target
ani After=multi-user.target do mount. Audyt zachowuje Requisite i After,
dwa AssertPathIsMountPoint oraz pełne runtime DedicatedVolume.verify.
Nie dodawać pull-in dedykowanego mount do audit/timer. Nie wyłączać
DefaultDependencies ani nie tworzyć .automount. Model testowy odtwarza
krawędzie zaobserwowane na VPS; nie jest pełnym symulatorem systemd.
W szczególności globalny data.mount pozostaje w local-fs.target:
nie obiecujemy braku jego pośredniej aktywacji. Nie zmieniamy fstab.

### Migracja — tylko po merge i osobnej zgodzie na VPS

1. Zweryfikować dokładny main, integralność zainstalowanego release i unitów,
   UUID/fsid/backing inode, oba dyski i rezerwy; brak writera, timer
   disabled/inactive, audit inactive. Ustalić nazwę dedykowanego mount przez
   systemd-escape --path --suffix=mount /var/lib/arena-visual-preview.
   Potwierdzić dokładny stary symlink w local-fs.target.wants, jego cel
   /etc/systemd/system/<mount>, brak obcego nowego symlinku. Zapisać
   SHA256 źródeł, unitów, ledger/index, inwentarz oraz kopię tylko
   własnych unitów i informacji o linkach do root-owned katalogu dowodów.
2. Zainstalować wyłącznie zweryfikowane nowe unity z zatwierdzonego
   commita (atomic replacement, root:root 0644). Kod Python w 6P.3G nie
   zmienia się; jeśli wymagany nowy release, skopiować z dokładnego SHA
   bez dodatkowego runtime, sprawdzić hashe i atomowo zmienić current.
   Nie zmieniać volume.json, backing, UUID, danych ani uprawnień.
   systemd-analyze verify ze ścieżką rzeczywistego generatora data.mount.
3. systemctl daemon-reload; systemctl enable <mount> (bez --now).
   Sprawdzić nowy link multi-user.target.wants/<mount> i dokładnie ten
   sam cel. Dopiero wtedy usunąć wyłącznie wcześniej zweryfikowany stary
   link local-fs.target.wants/<mount>; nie usuwać katalogu ani innych linków.
   daemon-reload. Nie używać disable/reenable jako skrótu, nie uruchamiać
   targetów ani nie wykonywać isolate. Sprawdzić, że tylko nowy link
   aktywuje dedykowany mount, timer nadal disabled/inactive, brak nowych
   automountów; live graph audit i timer (także po triggerze audytu)
   nie osiągają mount przez Requires/Wants/BindsTo/Upholds.
4. Przy pustym magazynie i braku writera zatrzymać wyłącznie dedykowany
   mount. Sprawdzić brak store na systemowym / i brak mount start w
   journal. Bezpośredni CLI musi zwrócić niezero. systemctl start audit
   ma odmówić i nie zamontować wolumenu. Kontrolować mount state,
   journal i brak fallback przed/po obu próbach. Nie zatrzymywać /data,
   systemowych targetów ani innych usług. Następnie jawnie uruchomić
   dedykowany mount, sprawdzić pełny UUID, fsid, inode, backing size,
   opcje mount, brak fallback, hashe ledger/index i pełny inwentarz.
   Jednorazowy audit exit 0, cgroup i read-only sandbox bez regresji.
   Timer pozostaje wyłączony. Brak rebootu; odbiór po rzeczywistym
   restarcie wymaga osobnej zgody.
5. Rollback przy błędzie: zatrzymać dalsze kroki, zachować logi i dane.
   Jeśli mount nieaktywny, po weryfikacji istniejącego obrazu jawnie
   przywrócić go (bez mkfs). Przywrócić zapisane stare unity i current
   (jeśli zmienione), odtworzyć dokładny stary link local-fs.target.wants,
   usunąć wyłącznie nowy link należący do tej migracji, daemon-reload.
   Zweryfikować stare hashe, UUID/fsid, audit/timer i rezerwy. Nie
   uruchamiać audytu przy braku mount w wycofanej konfiguracji — znane
   zachowanie auto-mount powraca. Brak automatycznej zmiany całego VPS.
   Wszelka rozbieżność lub nieznany stan -> NO-GO i raport.

Testy źródłowe test_visual_preview_systemd_graph.py sprawdzają boot,
audit/timer, zachowanie starego linku jako regresji, negatywne bramki
i sandbox. Pełny odbiór live graph, brak auto-mount oraz reboot
pozostają osobnymi bramkami; aktywacja timera i fizyczne TTL nie są
częścią migracji. Real capture, reader i Agent Browser bez zmian.

## 6P.4B — źródłowy prywatny reader

Kontrakt w [visual-preview-reader.md](visual-preview-reader.md).
Magazyn i audit bez zmian; dodano źródłowy AF_UNIX socket/reader
i tmpfiles template, bez instalacji. Oddzielny operator SSH,
SO_PEERCRED, read-only gate i TTL przed każdą odpowiedzią.
Nie wiązać odbioru z istniejącą publiczną konfiguracją Caddy.
