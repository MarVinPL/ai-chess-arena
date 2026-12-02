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
