# Visual Preview — prywatny reader (#569, 6P.4B)

Kod i szablony źródłowe, bez instalacji lub uruchomienia. Nie jest to
odbiór prywatnego ingressu. Magazyn pozostaje synthetic-only; realny
capture, fizyczny TTL i importer historycznego ZIP są poza zakresem.

## Transport i tożsamość

Istniejący OpenSSH na VPS (odczyt 6P.4A: 10.0p2); nie zmieniać
Caddy ani globalnej konfiguracji SSH. Stare ai-chess-preview.caddy
kieruje na 127.0.0.1:8788, nie jest zakwalifikowaną ścieżką prywatną.
Admin MCP Gateway działa jako debian; nie przyznajemy temu UID ani
caddy uprawnienia readera, nie współdzielimy sekretów aplikacji/OAuth.
Jeden nowy komponent Python stdlib, bez dodatkowego runtime.

Planowane konto arena-preview-operator, osobna grupa o tej samej
nazwie, bez sudo, dodatkowych grup, danych aplikacji i shell/SFTP.
Publiczny klucz dostarcza właściciel w osobnym etapie; żadnych
prywatnych kluczy w repozytorium lub logach. Root-owned plik kluczy
i oddzielny, zatwierdzony fragment sshd_config.d. Projekt ograniczeń
Match User arena-preview-operator (nie gotowa konfiguracja instalacyjna):
AuthenticationMethods publickey, PasswordAuthentication no,
KbdInteractiveAuthentication no, MaxSessions 0, AllowTcpForwarding no,
AllowStreamLocalForwarding local, GatewayPorts no, PermitTTY no,
AllowAgentForwarding no, X11Forwarding no, PermitTunnel no. Sprawdzić
PAM/account lock i dokładną efektywną konfigurację przez sshd -t oraz
sshd -T -C dla operatora i istniejących kont; zapewnić istniejący
kanał administracyjny i osobno zatwierdzony rollback przed reloadem.
Nie zmieniać autoryzacji innych kont. PermitOpen dotyczy TCP, nie
ogranicza ścieżek UDS. Odbiór musi potwierdzić odmowę dostępu do
wszystkich innych wrażliwych socketów (w tym publicznie dostępnych
lokalnych UDS); jeśli nie da się tego zapewnić, NO-GO. Nie wystarczy
samo MaxSessions=0. Bez automatycznego rozszerzania uprawnień.

Źródła: arena-visual-preview-reader.socket/service w deploy/visual-preview/systemd,
tmpfiles.d/arena-visual-preview-reader.conf. Socket AF_UNIX
/run/arena-visual-preview-reader/gallery.sock, root:arena-preview-operator
0660. Parent root:arena-preview-operator 0751 (zmiana wobec 0750 w
6P.4A: reader potrzebuje tylko traverse do sprawdzenia metadanych
socketu, bez dodatkowej grupy i bez listowania przez innych; sam
socket pozostaje 0660). Tworzenie parent po boot przez dedykowany
tmpfiles template, dopiero po utworzeniu konta/grupy. Nie polegać
na automatycznym utworzeniu parent z niewłaściwą grupą.
Root-owned /etc/arena-visual-preview/reader.json 0644: dokładnie
schema=1, operator_uid i operator_gid (dodatnie rzeczywiste wartości
ustalone i zatwierdzone po utworzeniu tożsamości). Brak domyślnych
pinów. Reader sprawdza istniejące konto/grupę, parent i socket mode,
odrzuca root, własny UID, debian/caddy. Socket systemd przekazuje
dokładnie jeden listening FD (LISTEN_PID/FDS i AF_UNIX/STREAM/
SO_ACCEPTCONN/getsockname). Reader nie binduje ani nie tworzy listenera.
Każdy accept weryfikuje SO_PEERCRED pid/uid przed odczytem żądania.
Nie ufa nagłówkom proxy. Operator UID uzyskany z faktycznego
połączenia sshd wymaga testu integracyjnego. Nie akceptować root
lub debian jako obejścia.

Docelowy lokalny origin klienta: http://127.0.0.1:18790 (wybrany
port klienta, jeszcze nie zarezerwowany; brak TCP listenera na VPS).
Po osobnym odbiorze operator używa lokalnego forwardu SSH z bind
127.0.0.1 i docelowym UDS; nie używać -g ani wildcard. SSH zapewnia
szyfrowanie transportu, HTTP na lokalnym loopback jest granicą
zaufanego urządzenia klienta, nie izoluje innych procesów tego OS.
Nie udostępniać publicznego DNS/ACME, adresu HTTP na VPS ani portu
18790 przez Caddy. Revocation: usunąć uprawnienie do klucza po zgodzie,
zamknąć aktywne tunelowane sesje, zatrzymać reader i socket na żądanie;
usunięcie klucza nie zamyka automatycznie aktywnego SSH.

## Reader

tools/visual_preview_reader.py, reuse istniejących Store._locked
(read_only=True), _inventory, DedicatedVolume.verify i render_html.
Brak nowego formatu, kopii PNG, mutacji, recovery lub DELETE. Przez
root-owned systemd code, ProtectSystem=strict, ProtectHome, PrivateTmp,
PrivateDevices, PrivateNetwork, AF_UNIX, NoNewPrivileges, puste
capabilities, ProtectProc=invisible, RestrictNamespaces, LockPersonality;
256 MiB/25% CPU/32 tasks, 120s start, 5s stop. Service Requisite/After
i AssertPathIsMountPoint dla obu mountów, bez pull-in dedykowanego
mount, socket graph test (w tym activation edge). Nie zmieniać timera.

Istniejąca własność 0700/0600 wymaga readera jako arena-visual-preview.
Ten sam UID nie jest izolacją od innych procesów tego UID. ProtectProc
nie chroni przed wszystkimi atakami przez /proc/<same UID pid>/root
lub ptrace. Przed aktywacją zweryfikować brak współbieżnego procesu z
zapisywalnym namespace i brak obejścia sandboxa; nie uruchamiać
przyszłego writera w tym samym czasie bez osobno odebranej granicy
procesowej (np. oddzielny UID/ACL kontrakt lub niezależna ochrona
writera przed ptrace i /proc). Nie osłabiać obecnego safe_stat.
Jeśli nie można wykazać izolacji, NO-GO. Root pozostaje zaufany.

HTTP/1.1 tylko GET/HEAD, exact Host 127.0.0.1:18790, brak obcego
Origin lub cross-site/same-site fetch. SO_PEERCRED jest autoryzacją,
Host/Origin jedynie dodatkową ochroną. Ścisła allowlista /, /index.html
i series/{www,android}/{v4 UUID}/{zatwierdzony plik PNG|manifest.json|
SHA256SUMS}; bez directory listing, receipt, .state, .staging,
dowolnych ścieżek, query/fragment/percent encoding, Range, upgrade,
proxy headers i request body. Jedno żądanie na połączenie, bez
keep-alive. 8 KiB headers, 32 fields, 3s header deadline, 30s całe
żądanie (alarm w głównym procesie), 5s send deadline, backlog 4,
jeden serialny request. Odpowiedź do 8 MiB PNG / 64 KiB manifest /
1 MiB HTML, bez trwałego cache, no-store, CSP z pinem script,
frame-ancestors none, nosniff, Referrer-Policy no-referrer. Bez
CORS, WebSocket lub service workers.

Każde żądanie pod istniejącym stabilnym O_RDONLY flock: sprawdzenie
mount identity, kompletnego inwentarza, ledger, index pin, wszystkich
receipt/PNG/hash/TTL oraz stanu transakcji. Render aktualnego HTML
w pamięci z wyłącznie niewygasłych serii; nie zwracać index.html z
dysku. Dla pliku odczyt przez dirfd/NOFOLLOW, ponowny hash dokładnych
bajtów z niezależnego pinu (SHA256SUMS rekonstruowany z pinów manifestu
i PNG), ograniczona długość; zwolnić lock przed I/O. Reader nie używa
żadnego stale cache. TTL sprawdzany przed odpowiedzią i przed każdym
64 KiB chunkiem, monotonic deadline ograniczony pozostałym TTL.
Przerwana transmisja może mieć niepełny body; nie wznawiać przez Range.
Odmowa błędnego UID bez HTTP, 400/405 dla błędnego protokołu, 404 dla
nieznanej/wygasłej ścieżki, 503 lub zamknięcie połączenia przy
niespójności/timeout. Bez treści błędów wewnętrznych lub sekretów.

Zegar: ledger observed_at jako trwała dolna granica, monotoniczny
anchor z 2s tolerancją slew i high-water wall clock w ramach życia
procesu. Reader po socket activation pozostaje bezczynny zamiast
kończyć się po każdym żądaniu; nie ma trwałego zapisu zegara. Nie
gwarantujemy wykrycia rollbacku między restartami powyżej ledger
observed_at; odbiór wymaga zaufanego, zsynchronizowanego czasu VPS,
bez ręcznych zmian wstecz. Przy zmianie zegara zatrzymać dostęp i
ponownie zakwalifikować aktualny czas przed startem. Nie obiecujemy
odebrania wcześniej pobranych pikseli; TTL dotyczy kolejnych żądań
i rozpoczętych transmisji w granicach timeout. Wygasła chroniona seria
pozostaje fizycznie w magazynie, ale nie jest udostępniana.

## Odbiór i rollback

Testy offline: prawdziwe socketpair SO_PEERCRED, ścisły parser i
negatywne ścieżki, TTL boundary/rollback/transfer, hash tamper,
unknown staging, lock contention, links, max 5+5 syntetycznych serii,
read-only snapshot, źródłowy graf, startup pin. systemd-analyze verify
z istniejącą generated data.mount. To nie jest realna aktywacja.
Przed odbiorem potrzebny pomiar maksymalnego realnego rozmiaru PNG/
decoded data przy 25% CPU, rzeczywistego zużycia RAM i limitów
parsera, no-store i odmów; 30s budget może odmówić przy dużym zbiorze.
Nie usuwać pełnej walidacji na rzecz wydajności bez dowodu.
Kolejno: review/merge; osobno zgoda na instalację minimalnych modułów
i plików, utworzenie operatora i rejestrację jego publicznego klucza,
sshd preflight/reload; test SSH i socket permissions/SO_PEERCRED,
negatywne testy innych UID i UDS, braku shell/SFTP/TCP/remote forwarding,
test stop własnego mount/no auto-mount/no fallback (bez globalnych
targetów), read-only sandbox/cgroup i brak zapisu przez /proc.
Na razie timer i Agent Browser OFF, żadnych rzeczywistych PNG.

Rollback po osobnej zgodzie: zatrzymać wyłącznie reader.socket/service,
zamknąć aktywne sesje operatora, odłączyć wyłącznie utworzone własne
unity/tmpfiles/SSH fragment i klucz, zweryfikować sshd -t przed
kontrolowanym reloadem i zachować działający kanał administracyjny.
Przywrócić dokładne poprzednie pliki/current, bez kasowania danych
magazynu, zmiany Caddy/fstab, innych kont lub usług. Nie uruchamiać
timera. Wszelkie niezgodności zatrzymują odbiór.

## #591 / 6P.4D.3 — wydajność bez osłabienia integralności

Parser PNG zachowuje wspólny kontrakt v1/v2 (CRC, ścisły IHDR/IDAT/IEND,
limity wymiarów i decoded, zlib EOF/unused/unconsumed, dokładny rozmiar
scanline i filtr 0–4). Używa memoryview do wejścia, inkrementalnego CRC,
bloków compressed do 64 KiB i decoded do 512 KiB, z kontrolą granic
scanline i jednego dodatkowego bajtu. Nie rozszerza dopuszczalnych typów
PNG. Zmiana dotyczy także pełnej walidacji admission/recovery i GitHub v1.

Reader ma ograniczony do 120 wpisów LRU pozytywnych dowodów STRUKTURY
PNG, wyłącznie w pamięci pojedynczej instancji/kodu procesu.
Klucz: aktualnie policzony SHA-256, rozmiar i wymagane wymiary, dopiero
po porównaniu digest/size z niezależnym pinem. Po miss wykonywana
jest pełna walidacja PNG; cache nie przechowuje błędów, bytes PNG,
receipt, TTL, inventory, ścieżek, mtime lub decyzji dostępowych.
Każdy request nadal sprawdza aktualne bajty wszystkich PNG i pełny
inventory pod istniejącym lock, łącznie z chronioną i wygasłą serią.
Reader nie ufa stat/mtime jako dowodowi hash. Restart/nowy release
oznacza pusty cache; admission/writer/recovery/dry-run nie dostają cache.
Żądany plik nadal jest odczytywany i hashowany ponownie przed wysyłką.
Zachowane deadline 30s i limity 256 MiB/25% CPU/32 tasks.

### Powtarzalny benchmark źródłowy

Opt-in tests/benchmarks/visual_preview_reader_bench.py (nie domyślne CI).
Fixture 5+5, po 12 PNG, 120 unikalnych digestów, każda seria ponad 98%
limitu 32 MiB, WWW wymiary rzeczywiste, Android synthetic RGBA
4096x2047 blisko 32 MiB decoded na obraz. Nie reprezentuje wszystkich
możliwych rozkładów chunków ani stanu dysku cold page-cache.

Przed testem: osobna zgoda, exact /data mount UUID, rezerwa 11 GiB i
350000 inode dla obu dysków, budżet scratch maks. 1 GiB i jeden
benchmark naraz. Checkout i prywatne fixture/test-tmp w
/data/development/arena-visual-preview-bench/6p4d3.<unikalny-id>.
Nie używać rzeczywistego store. Skrypt wymaga osobnego pustego
katalogu fixture należącego do istniejącego testowego UID i jawnego
SHA bazowego dla syntetycznego manifestu. Uruchamiać Python bez -O.
Tryb build: tylko fixture i test-tmp writable, 256 MiB/100% CPU/32 tasks,
RuntimeMaxSec=100s; pełny Store.dry_run kwalifikuje dane.
Tryby html/png: osobna przejściowa jednostka --collect, read-only
ProtectSystem=strict, PrivateNetwork/Devices/Tmp, ProtectHome, AF_UNIX,
NoNewPrivileges, puste capabilities, pozostałe zabezpieczenia readera,
InaccessiblePaths=/var/lib/arena-visual-preview, 256 MiB/25% CPU/32 tasks,
RuntimeMaxSec=70s; TMPDIR per-test na /data. Harness weryfikuje
cgroup i read-only filesystem, używa prawdziwego socketpair,
serve_connection, limitu 30s i nowego Reader dla każdej pary cold/warm.
Nie uruchamia produkcyjnego socket/service ani żadnego capture.
Trzy osobne pary na endpoint, 20s maks. per kompletne 200,
10 sekcji HTML lub pełny pinned SHA256 największego PNG, zero błędów.
Cold = pusty cache struktury, nie opróżniany globalny cache dysku.
Dowody porównania hashów fixture przed/po i logi zredagować,
zachować w Issue, potem usunąć tylko dokładny scratch.

Odbiór 6P.4D.3: 120 unikalnych PNG, 331893564 B PNG,
2201747760 B decoded, 332316672 B allocated. Cold/warm HTML
14.696/6.288, 14.496/6.303, 15.701/6.983 s; PNG
14.790/6.795, 15.708/7.079, 16.092/6.800 s.
12/12 kompletne 200 i cel 20s, PNG 6/6 SHA256, maks. cgroup
memory.peak 62844928 B (~59.9 MiB), zero OOM, limit CPU bez zmian.
Benchmark harness nie dowodzi rzeczywistego DedicatedVolume,
systemd socket activation ani izolacji SSH. Pozostałe bramki:
#592 odrębne UID, #593 ograniczony SSH, #594 trwała ochrona TTL.
NO-GO aktywacji readera do ich osobnego odbioru.

## #592 — split reader/writer identity

The prior shared-UID limitation is superseded in source by the exact
named POSIX ACL contract in [visual-preview-access.md](visual-preview-access.md).
New reader startup requires the root-owned access pin and its own
UID/GID; writer keeps ownership and explicit ACL creation throughout
staging/recovery. Reader has read-only DAC independently of systemd.
Operator must never become reader UID. Actual migration and rollback
remain separately approved; no change to deployed release or timer.

## #593 — fixed SSH relay (source only)

The earlier direct StreamLocalForwarding proposal is superseded by
[visual-preview-ssh.md](visual-preview-ssh.md). Dedicated root-owned
restricted login executable + ForceCommand, no arbitrary SSH
forwarding, one canonical GET/HEAD per session to the fixed gallery
UDS, reverse kernel peer check and stable one-relay lock; local
loopback client with strict host key verification. Operator remains
separate from writer and reader, no raw store access. Actual account,
SSH config, login/peer credential/Android client and revocation
acceptance remain separate. No runtime activation or changes to TTL,
store, renderer or retention.

## #594 — durable clock qualification (source only)

Dedicated reader startup and all successful responses now require
the bounded, root-owned boot-bound time lease in
[visual-preview-clock.md](visual-preview-clock.md). Lower UTC is used
for inventory admission and conservative upper UTC for TTL. Durable
pending reservation before active grant, no overlap or fallback;
boot change, lost qualification, interrupted/missing state and expiry
refuse access. Reader stays read-only and checks lease/TTL per send
chunk. Existing SSH buffer limits remain; delivered bytes cannot be
recalled. Real first-use seed/issuer, time-source qualification,
sandbox, renewal/rollback and common acceptance remain separate.

## #601: historical WWW evidence

The [restricted historical adapter](visual-preview-historical.md)
preserves original v1 manifest/PNG/checksums and expiry. Reader
qualifies UTC for all historical data and verifies stored expired
evidence without serving it. Dynamic HTML labels actual historical
WWW (offline synthetic data), reports expiry, and never serves raw
receipt or ledger. No change to SSH, socket or resource limits;
actual deployment and historical path acceptance remain gated.

## Purpose-bound lease (#603)

Production reader accepts only private-serving, at startup and for
all successful responses including empty HTML, HEAD and every chunk.
A historical-import lease is refused regardless of socket availability,
peer identity or warm content cache. A response remains pinned to one
complete reservation; a new generation or changed purpose cannot
continue it. Actual private transport acceptance is separately gated.
