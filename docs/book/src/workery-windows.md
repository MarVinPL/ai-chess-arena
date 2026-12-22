# Windows Worker

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

[Workery — przegląd](workery.md).

## Status

Aktualny warunek joba Windows: [generowana macierz](workery-platformy.md#bramki-z-kodu). Wznowienie kompilacji to odrębne zadanie [#381](https://github.com/MarVinPL/ai-chess-arena/issues/381) (kontrola 4 na 22555f93, kontrola 5 otwarta). [PR #533](https://github.com/MarVinPL/ai-chess-arena/pull/533) jest niescalonym projektem zmiany; nie jest częścią main ani dowodem aktywacji.

## Kod i wymagania

Wspólne manifesty Tauri/Rust określają aplikację, wersję i konfigurację ikon; workflow definiuje runner Windows i oczekuje EXE. Testy ikon weryfikują routing i strukturę ICO. Testy scaffold Tauri sprawdzają ograniczenia zdalnych poleceń, most statusu i magazyn poświadczeń. Są to dowody obecności kodu i testów, nie aktualnej kompilacji Windows. Nie podajemy niepotwierdzonych minimalnych wymagań sprzętowych ani komendy instalacji nieistniejącego wydania.

## Instalacja, runtime i LoRA

[Przebieg 48930216883](https://github.com/MarVinPL/ai-chess-arena/actions/runs/48930216883) z 12.12.2026 potwierdził niepodpisany EXE x64 0.1.5 z sześcioma ikonami (12 574 720 bajtów, SHA-256 `7217be0f2cbae18ad36143e8c74de94f762c5106804120a814cfa64e62dfe387`). Kontrolny workflow eksportował drzewo Workera bez katalogu deploy. Docelowe zadanie osobno weryfikuje lokalną akcję setup-node. Uruchomienie aplikacji, instalator i odbiór docelowego zadania pozostają otwarte.

Konfiguracja rejestracji, protokół i zasoby korzystają ze wspólnych kontraktów: [architektura](workery-wspolne.md), [inferencja](workery-inferencja.md), [telemetria](workery-telemetria.md). Nie twierdzimy, że zostały odebrane na Windows. Lokalny trening LoRA jest odrębnym zakresem [#190](https://github.com/MarVinPL/ai-chess-arena/issues/190) i wymaga właściwej bramki Windows oraz zgód. Warunkowy chmurowy LoRA nie stanowi dowodu wsparcia desktopu.

Źródła kodu i testów (main): [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/.github/workflows/worker-multiplatform.yml), [remote_worker_gui/src-tauri/Cargo.toml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/Cargo.toml), [remote_worker_gui/src-tauri/tauri.conf.json](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/tauri.conf.json), [remote_worker_gui/src-tauri/icons/icon.ico](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/icons/icon.ico), [tests/test_worker_platform_icons.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_worker_platform_icons.py), [tests/test_remote_worker_tauri.py](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/tests/test_remote_worker_tauri.py).

## Cache i szybkość kompilacji CI (#635)

Kompilacja Windows na `windows-2022` korzysta z cache Cargo/target (`swatinem/rust-cache` v2.9.3, `cache-targets: true`) zapisywanego wyłącznie na `main` przy zużyciu cache repozytorium ≤ 8 GB i odczytywanego read-only przez PR. Budowana jest wyłącznie binarka `ai-chess-arena-worker` (`-- --bin ai-chess-arena-worker`) z best-effort wykluczeniem katalogu roboczego z Windows Defender; weryfikacja PE x64, wersji, braku podpisu i SHA-256 pozostaje bez zmian.

## Aktualizator i podpis instalatora (#724)

Etap 1 ([#724](https://github.com/MarVinPL/ai-chess-arena/issues/724)) dodaje wtyczkę `tauri-plugin-updater` 2.14.1 z podpisem minisign, rejestrowaną wyłącznie na Windows i tylko przy poprawnym publicznym kluczu w `plugins.updater.pubkey`. Od 20.12.2026 w konfiguracji jest klucz publiczny właściciela (minisign, ID `FF40658E0BC01354`), więc na Windows aktualizator jest włączony w trybie tylko do sprawdzania; bez poprawnego klucza pozostaje wyłączony (fail-closed). Przycisk „Sprawdź aktualizację Windows” jest widoczny tylko w aplikacji na Windows (na Androidzie i innych systemach blok jest ukryty) i sprawdza manifest `worker-windows-stable/latest.json`; akceptowane są wyłącznie stabilne, wyższe wersje z zasobu NSIS wydania `worker-windows-vX.Y.Z`, z `requireSignedVersion`. Etap 3: po znalezieniu nowszej wersji pojawia się przycisk „Zainstaluj wersję X.Y.Z”; dopiero kliknięcie pobiera instalator, wtyczka weryfikuje podpis minisign i wersję, po czym uruchamia instalator NSIS (`passive`) i zamyka aplikację. Instalacja jest związana z dokładnie tą wersją, którą zobaczył użytkownik. Wydanie (job `publish` workflow podpisu, `publish=true`) wymaga zgody właściciela (RELEASE NO-GO). Po wydaniu instalator pobiera się ze strony wydania `worker-windows-vX.Y.Z`; brak podpisu Authenticode oznacza ostrzeżenie SmartScreen („Więcej informacji” → „Uruchom mimo to”). Klucz prywatny istnieje tylko jako GitHub Secret. Podpis Authenticode: wyłącznie opcje bez kosztów (SignPath Foundation wymaga licencji OSI, której repo jeszcze nie ma). Szczegóły: `remote_worker_gui/WINDOWS_UPDATER.md`.

### Instalator NSIS w CI (#724, etap 2a)

Nakładka `tauri.windows.conf.json` włącza bundling tylko na Windows: niepodpisany instalator NSIS per-user (bez UAC), bez artefaktów aktualizatora. Job `windows` buduje go po EXE, sprawdza PE i brak podpisu, wykonuje cichą instalację i deinstalację na runnerze oraz sprawdza zainstalowany EXE (PE x64, wersja, rozmiar, brak podpisu). Na `main` instalator trafia do artefaktu `worker-windows-unsigned`. Job nie ma sekretów. Podpisywanie aktualizacji (etap 2b) wymaga klucza właściciela i osobnego, zaufanego workflow.

### Zaufany workflow podpisujący aktualizacje (#724, etap 2b)

Ręczny workflow `worker-windows-update-signing.yml` (tylko `workflow_dispatch` z dokładnym SHA `main`) buduje instalator z artefaktem aktualizatora w chronionym environment `windows-update-signing`, a osobny job bez sekretów weryfikuje podpis minisign kluczem publicznym z repo i dopiero wtedy tworzy `latest.json`. Wynikiem jest tylko artefakt workflow; tag i wydanie nie powstają. Do czasu dodania klucza publicznego workflow odmawia już w pierwszym jobie.

## Ikona skoczka (#811)

`icon.ico` ma nadal sześć warstw PNG (32, 16, 24, 48, 64, 256 px), teraz z logo skoczka Areny w zaokrąglonym kwadracie. Testy sprawdzają strukturę ICO i barwy logo w warstwach od 24 px. Budowy Windows pozostają wstrzymane jak dotąd.

## Lokalny serwer silnika (#873, krok W1 z #868)

Moduł `desktop_engine_server.rs` uruchamia silnik szachowy jako osobny proces z API zgodnym z OpenAI. Każdy silnik ma krótki profil: argumenty, zmienną z kluczem i ścieżkę gotowości. Pierwszy i na razie jedyny profil to `llama-server` z llama.cpp.

- **Sieć:** silnik dostaje adres `127.0.0.1`, wolny port i losowy klucz na sesję. Klucz idzie przez zmienną środowiskową, więc nie widać go na liście procesów. Silnik nie dziedziczy środowiska Workera poza kilkoma zmiennymi systemowymi.
- **Gotowość:** Worker czeka, aż silnik wczyta model, i sprawdza nazwę modelu (SHA-256 podany przy starcie). To kontrola zgodności, a nie dowód zawartości pliku.
- **Ruch:** przyjmowany jest tylko ruch z listy legalnych ruchów. Błąd nie przełącza na inny silnik.
- **STOP:** na Windows silnik i jego procesy potomne należą do jednego Job Object. STOP kończy je wszystkie i czeka na potwierdzenie systemu, także w trakcie liczenia. Zamknięcie lub awaria Workera też kończy silnik. Bez potwierdzenia Worker nie uruchomi kolejnego silnika do czasu restartu.

**Stan:** kod i testy, bez działania w aplikacji. Nic go jeszcze nie wywołuje: nie ma pobierania silnika, ekranu ani zadań Areny (kolejne kroki [#868](https://github.com/MarVinPL/ai-chess-arena/issues/868)). Job `windows` uruchamia testy modułu na prawdziwym Windows z atrapą serwera.

## Zapasowy adres aktualizacji (#949)

Aktualizator ma dwa stałe adresy: `latest.json` na GitHubie, a po jego błędzie `/aktualizacje/windows.json` na serwerze Areny. Drugi manifest wskazuje kopię instalatora na tym serwerze. Podpis minisign, wersja i zgoda użytkownika są sprawdzane tak samo. Zainstalowane wcześniej wersje znają tylko pierwszy adres.

## Kanały i automatyczne aktualizacje Windows (#724)

Worker Windows ma kanał Latest (oficjalny) i Pre-release, czyli Nord (testowy), każdy z własnym manifestem i tym samym kluczem. Testowa wersja wyświetla się jako `0.1.16.2000016`: baza i numer testu. Automatyczne aktualizacje mają tryby Powiadom (domyślnie), Instaluj sama i Wyłączone; sprawdzanie odbywa się po starcie i co 6 godzin. Szczegóły: `remote_worker_gui/WINDOWS_UPDATER.md`.
