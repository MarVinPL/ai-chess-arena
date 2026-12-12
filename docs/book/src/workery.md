# Workery

Dokumentacja robocza, kod main z 02.12.2026 (`bf8bed2`). Nie jest dowodem instalacji, aktywacji ani fizycznego E2E. Odbiór końcowy: [#498](https://github.com/MarVinPL/ai-chess-arena/issues/498).

Zakres: macierz platform, instalacja, konfiguracja, inferencja, zasoby, telemetria, aktualizacje i diagnostyka.

## Aplikacja i kontrakt

Repozytorium zawiera aplikację Worker opartą na Tauri i Rust oraz moduły GUI. Manifesty opisują wersję projektu, nie zainstalowaną wersję APK ani aktualny kanał wydania.

<!-- BEGIN generated: worker-manifest-versions -->

| Manifest | Wersja w kodzie |
| --- | --- |
| package.json | 0.1.5 |
| Cargo.toml | 0.1.5 |
| tauri.conf.json | 0.1.5 |

<!-- END generated: worker-manifest-versions -->

Zadanie zawiera tożsamość modelu, pozycję i limity inferencji; wynik jest sprawdzany przez koordynatora zgodnie z [kontraktem API](api.md). Szczegóły: [architektura i komunikacja](workery-wspolne.md), [backend inferencji](workery-inferencja.md).

Pasywna diagnostyka poświadczeń Android (#465) pokazuje wyłącznie ostatnią zredagowaną obserwację istniejącego odczytu natywnego w bieżącym procesie. Nie wykonuje dodatkowego odczytu magazynu i nie potwierdza aktualnej autoryzacji ani gotowości Workera. Brak rozstrzygającej obserwacji oznacza UNKNOWN. Szczegóły: [Android Worker](workery-android.md). Wskazanie jest czyszczone po zakończeniu lokalnej zmiany poświadczeń, także gdy odczyt diagnostyczny wyprzedził jej zakończenie.

## Telemetria i platformy

Walidacja telemetrii i zasobów jest wspólna dla mechanizmów koordynatora; zobacz [telemetrię](workery-telemetria.md). Workflow multiplatform zawiera selektywną kompilację źródeł Workera, a oddzielny workflow testuje Rust. Status każdej platformy wymaga niezależnych dowodów: [macierz platform](workery-platformy.md).

## Podrozdziały

- [Architektura i komunikacja](workery-wspolne.md)
- [Android Worker](workery-android.md)
- [Windows Worker](workery-windows.md)
- [Linux Worker](workery-linux.md)
- [macOS Worker — Apple Silicon ARM64](workery-macos.md)
- [Backend inferencji i modele](workery-inferencja.md)
- [Telemetria i zasoby](workery-telemetria.md)
- [STOP, checkpoint i recovery](workery-recovery.md)
- [Macierz platform i dowodów](workery-platformy.md)


Źródła kodu i testów (main): [remote_worker_gui/package.json](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/package.json), [remote_worker_gui/src-tauri/Cargo.toml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/Cargo.toml), [remote_worker_gui/src-tauri/tauri.conf.json](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/remote_worker_gui/src-tauri/tauri.conf.json), [.github/workflows/worker-multiplatform.yml](https://github.com/MarVinPL/ai-chess-arena/blob/bf8bed264ccb903fc996f5253c32ca1200b75aa2/.github/workflows/worker-multiplatform.yml).

## Niezależny nadzorca Android

Kod przygotowuje oddzielny pakiet nadzorcy z izolowanym executorem oraz wzajemną weryfikacją bieżących certyfikatów i UID. Worker przekazuje tylko zweryfikowany deskryptor GGUF i identyfikatory przydziału. Dziennik utrwalony przed ofertą blokuje nowe wykonanie, zmianę poświadczeń i konserwację zasobów do uzyskania dokładnego dowodu zakończenia. Po restarcie można ponowić identyczną ofertę przed rejestracją albo odtworzyć zapisany podpisany dowód. Utrata dowodu przed jego trwałym zapisem pozostawia blokadę. Brak przypiętych certyfikatów i wyłączone bramki nie pozwalają uruchomić tej ścieżki domyślnie. Testy na fizycznym urządzeniu pozostają osobnym odbiorem.

## Dobrowolny transport telemetrii (#396)

Android ma odrębną zgodę na transmisję profilu i lokalnych pomiarów. Transport korzysta z istniejącego kolektora, trwałego outboxa oraz osobnych operacji Worker API. Nie uruchamia obliczeń i nie jest dowodem gotowości. [Kontrakt i ograniczenia telemetrii](workery-telemetria.md#transport-i-zgoda-396).

## Metryki istniejącego runtime (#394)

Lokalna diagnostyka Androida udostępnia spójny snapshot oraz ostatnią obserwację sesji, bez dodatkowego kolektora i transportu. Rzeczywista dostępność zasobów, limity operatora i koszt pamięci pozostają odrębnymi dowodami. Nie zmieniono przydziałów ani gotowości.

## Trwałe preferencje lokalne Android (#398)

Etap A udostępnia natywny magazyn żądanych limitów z wersjonowaniem i atomową aktualizacją CAS. Nie zmienia aktywacji Workerów, UI, zgody raportowania, gotowości ani egzekwowania limitów przez wykonawcę. Integracja panelu i zastosowanie limitów mają odrębne etapy.

## Panel lokalny preferencji (#398, etap B)

Używa istniejącego natywnego magazynu i jednego kolektora. Wyświetla rzeczywistą lokalną migawkę #394 oraz osobną historię pomiarów. Brak dowodu zastosowanych limitów pozostaje nieznany; #295 i transport dowodów do #400 są oddzielnymi zadaniami.

## Lokalne limity natywnego wykonawcy (#295)

Etap A egzekwuje jawne preferencje dysku i energii przy przygotowaniu oraz bramkuje natywne wykonanie, które pozostaje fail-closed bez estymacji RAM. Nie uruchamia dispatchu, benchmarku, publikacji ani nowych raportów. Rewizja preferencji nie jest jeszcze dowodem applied.

## Estymator pamięci Android (#295)

Ograniczona analiza metadanych pozwala rozliczyć nominalne payloady w wąskim podzbiorze GGUF. Nie jest estymatorem górnej granicy całego RAM i nie nadaje gotowości do wykonania. Żadna flaga wykonawcza nie jest aktywowana.

## Kontrakt lokalnego launchera Android (#506 / #582)

Istniejący launcher, Handoff, preflight i nadzorca pozostają jedyną ścieżką lokalnego ciężkiego builda. Handoff v2 dla data-v1 oraz jawnego legacy wiąże chroniony profil i tożsamość montowania z próbą; historyczny v1 nie autoryzuje nowej jednostki. Kontrola rezerwy systemowej obowiązuje w obu profilach niezależnie od urządzenia worktree; zachowane są dotychczasowe progi, agregacja budżetów i mechanizm HOLD do niezależnego rozliczenia. Brak operacyjnej authority i odbioru rzeczywistej przestrzeni montowania nadal blokuje aktywację. Kontrakt nie zmienia inferencji, przydziałów ani produkcji.

Aktualizacja decyzji właściciela (11.12.2026, #581 / #506): źródłowa bramka rezerwy systemowej stosuje dokładnie 10 000 000 000 bajtów (10 GB), zastępując w tej roli 11 GiB. Lokalny próg startu 10 GiB, budżety sesji i rezerwy współdzielone nadal obowiązują. / oraz /data współdzielą jedną fizyczną pulę; odrębność wymagana przez profil pozostaje niezakwalifikowana. Zmiana źródłowa nie aktualizuje uruchomionej konfiguracji VPS. Kwalifikacja wersjonowana i operacyjny HOLD pozostają obowiązkowe; bez ciężkich buildów.
