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
