# Magazyn telemetrii Android Workera

Magazyn #397 używa bazy SQLite Areny. Transport #396 wywołuje
`WorkerTelemetryStore` z aktualnym tokenem Workera. Wersja 1 przyjmuje pola
`worker_id`, `consent_epoch`, `stream_kind`, `sequence`, `sample_id`,
`observed_at_ms` i `payload`. Wersję przekazuje `schema_version`. Token
i nonce próby HTTP są poza treścią agregowaną i skrótem zapisanego raportu.

| Strumień | Treść |
| --- | --- |
| `profile` | Dwie sekcje `declared` i `detected` z profilu #392. Odczyt zwraca ostatni profil bieżącej zgody. |
| `resources` | Pola próbki #393 po wyjęciu identyfikatora i czasu do nagłówka raportu. Opcjonalne `active` określa próg świeżości 15 s, bez niego próg wynosi 60 s. |

Stan początkowy to wyłączona zgoda z pustą epoką. Jawne włączenie wymaga
bieżącej epoki odczytanej przez uwierzytelnioną operację `consent`.
Włączenie i wyłączenie wymagają dokładnego CAS bieżącej epoki
(`expected_epoch`, również przy powtórzeniu tego samego stanu).
Zmiana stanu nadaje nową epokę. Wyłączenie natychmiast zamyka przyjmowanie
raportów z poprzedniej epoki. Parametr `purge` przy wyłączeniu usuwa
profil, próbki i agregaty tego Workera z tabel telemetrii tylko po zgodnym CAS.
Rzeczywista wymiana lub odwołanie tokenu zamyka aktywną epokę atomowo
z operacją na tokenie, bez kasowania historii pomiarów ani innych domen.
Nowy token nie przywraca zgody, a raport starej epoki pozostaje odrzucony.
Błąd zapisu unieważnienia wycofuje także operację na tokenie.

Najwyższy przyjęty numer sekwencji jest osobny dla każdego strumienia
i pozostaje zapisany po retencji próbek. Ponowienie identycznego raportu
w oknie potwierdzeń zwraca pierwotny czas serwera. Zapis próbki, aktualizacja
agregatu, kursor oraz potwierdzenie zatwierdzają się razem w SQLite.

Domyślne okna to 24 h dla próbek i 30 dni dla agregatów godzinowych, według
czasu odbioru przez Arenę. Godzinę uwzględnia się do końca jej okna.
Limity per Worker wynoszą 6000 próbek, 721 kubełków godzinowych i 128
potwierdzeń na aktywny strumień. Odczyty stosują retencję niezależnie od
fizycznego usunięcia. Proces Areny czyści przeterminowane rekordy
partiami co minutę, gdy zadania w tle są włączone.


## Transport HTTP v1 (#396)

Dwa dokładne POST w `worker_backend.py`:
`/api/remote-workers/telemetry-consent` (read, enable, disable) i
`/api/remote-workers/telemetry-report`. Każde żądanie zawiera
`schema_version=1`, `worker_id`, `token` i nonce 32 małe hex.
Włączenie/wyłączenie wymaga `expected_epoch`, wyłączenie także
jawnego logicznego `purge`. Pozostałe pola raportu są wymienione powyżej.
Odpowiedź 200 koreluje schemat, Worker ID i nonce; raport dodatkowo
epokę, strumień, sekwencję, sample_id i pierwotny received_at_ms.
Nie zawiera tokenu ani payloadu. Niepoprawny token: 401; raport bez
bieżącej zgody: 403; konflikt CAS lub tożsamości próbki/replay: 409.
Błędna koperta lub wartość domenowa: 400; ograniczenie parsera
i limitera zachowuje ich statusy, a błąd SQLite: 503.
Peer admission poprzedza parser; identity admission następuje po auth
i przed transakcyjną reautoryzacją. Limity 12/min na tożsamość dla
każdej nowej trasy. Nie rozszerzono sandboxa ani loopback. Zgoda
na telemetrię nie jest zgodą na inferencję ani stanem gotowości.

## Klient Android — zgoda i trwały outbox

Raportowanie jest domyślnie włączone (#1037): aplikacja sama prosi Arenę
o zgodę, gdy ma poświadczenie i nie ma dziennika, archiwum dziennika ani
pliku `worker-telemetry-v1.stop`. Każda wcześniejsza decyzja użytkownika
ma pierwszeństwo. Natywny dziennik w app-private
no-backup przechowuje jedną oczekującą próbkę (bez tokenu), jej epokę,
sekwencję i tożsamość oraz generację istniejącego CredentialVault.
Przed pierwszym raportem trwale zapisuje intencję włączenia i marker
sesji procesu. Każdy zapis wymaga atomowego replace, fsync pliku i
katalogu oraz zgodnego odczytu. Niepewny zapis blokuje dalsze wysyłki.
Po restarcie nowy proces pyta Arenę o stan zgody. Wznawia raportowanie
tylko z trwałego stanu ON, gdy powiązanie jest to samo, a Arena nadal
ma aktywną dokładnie tę samą epokę; oczekujący raport zachowuje
tożsamość. OFF na serwerze daje OFF lokalnie, inna epoka stan niepewny.
Brak łączności niczego nie zmienia i jest ponawiany w następnym cyklu.
Jawne uzgodnienie wyłącza aktualną zgodę przez CAS, a świeże włączenie
tworzy nową epokę. Nieznany/uszkodzony dziennik można przy jawnej
rekoncyliacji zachować w ograniczonym prywatnym archiwum; nie odtwarza
to zgody. Drugie uszkodzenie przy zajętym archiwum wymaga interwencji.

Wyłączenie najpierw zapisuje pusty plik `worker-telemetry-v1.stop`, więc
zamknięcie aplikacji w tej chwili nie przywróci zgody: następny proces
dokończy odwołanie. Plik znika po zapisaniu stanu w dzienniku.
Wyłączenie lokalne natychmiast blokuje nowe próby, a trwałe
revoke_pending zachowuje znaną epokę do potwierdzenia przez Arenę.
Odczyt może potwierdzić stan OFF po utraconym ACK; inna aktywna
epoka wymaga jawnego uzgodnienia, nie automatycznego odwołania.
Zmiana poświadczeń nie przenosi zgody; poprzednie nierozliczone
powiązanie jest sygnalizowane bez wysyłania do niego nowego tokenu.
Nie obiecuje się cofnięcia żądania już odebranego przez Arenę.

Profil i próbki korzystają z istniejących źródeł; ten sam kolektor
i cache próbek pozostają współdzielone z lokalnym panelem. Próbki
dynamiczne wymagają lokalnych pomiarów, a każdy raport jawnej zgody,
zgodnego binding i rzeczywistego pierwszego planu Androida. Nie ma
usługi tła. Przed każdą próbą sprawdza się bramki; klient wysyła
niezmienny raport ze świeżym nonce, maksymalnie trzy próby na cykl,
z ograniczonym backoff i Retry-After (delta-seconds do 60 s).
Po 24 h porzuca tożsamość oczekującej próbki bez ponownego użycia,
a nieprawidłowa odpowiedź, cofnięcie zegara lub konflikt zatrzymują
raportowanie do uzgodnienia. Potwierdzenie raportu nie oznacza
gotowości do zadań, zgody na instalację ani uruchomienia obliczeń.
