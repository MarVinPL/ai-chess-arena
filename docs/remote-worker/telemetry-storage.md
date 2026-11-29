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
Zmiana stanu nadaje nową epokę. Wyłączenie natychmiast zamyka przyjmowanie
raportów z poprzedniej epoki. Parametr `purge` przy wyłączeniu usuwa
profil, próbki i agregaty tego Workera z tabel telemetrii.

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

## Transport HTTP v1

Worker wysyła żądania metodą POST z JSON UTF-8, limitem 2048 B i świeżym
`nonce` (32 małe znaki szesnastkowe). Wspólne pola to `schema_version`,
`worker_id`, `token` i `nonce`.

- `/api/remote-workers/telemetry-consent` przyjmuje `action=read`,
  `action=enable` z `expected_epoch` albo `action=disable` z flagą `purge`.
  Odpowiedź zawiera stan `enabled` i aktualną `consent_epoch`.
- `/api/remote-workers/telemetry-report` przyjmuje pola raportu opisane wyżej.
  Odpowiedź wiąże `consent_epoch`, `stream_kind`, `sequence`, `sample_id`
  i pierwotny czas `received_at_ms` z `worker_id` i nonce bieżącej próby.

Serwer zwraca 401 po odrzuceniu poświadczenia, 403 dla braku bieżącej zgody,
409 przy sprzecznej tożsamości próbki lub epoki oraz 429 po osiągnięciu
limitu. Klient przekazuje ten sam raport przy ponowieniu i generuje nowy
nonce dla każdej próby.

Android zapisuje oczekujący raport przed wysyłką w katalogu aplikacji
wyłączonym z kopii zapasowych. Dziennik jest powiązany z kanonicznym
adresem HTTPS i ID Workera. Przechowuje epokę zgody, ostatni numer sekwencji
oraz raport, który czeka na dokładnie dopasowane potwierdzenie. W oknie
24 h ponowienie utrzymuje identyczną treść i nowy nonce. Po upływie okna
kolejna próba używa bieżącej obserwacji i wyższego numeru sekwencji.

Udostępnianie wymaga osobnego włączenia w aplikacji. Profil jest wysyłany
raz na epokę, a pomiary wymagają też włączonego lokalnego próbkowania.
Aplikacja sprawdza stan pierwszoplanowy przed każdą próbą wysłania.
Wyłączenie najpierw zatrzymuje lokalne raporty i zapisuje zamiar odwołania
zgody. Po powrocie łączności aplikacja uzgadnia go z Areną. Potwierdzenie
po stronie Areny może nadejść później, gdy telefon pozostaje offline.
