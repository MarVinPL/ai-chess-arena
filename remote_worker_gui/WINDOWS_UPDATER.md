# Windows Worker — aktualizator Tauri z podpisem minisign (Issue #724)

Stan: **etapy 1, 2a i 2b scalone; etap 3 (instalacja na kliknięcie) w tym PR.**
Próbne podpisanie 20.12.2026 przeszło (przebieg 50645607514). Aktualizator
sprawdza, a po kliknięciu użytkownika pobiera, weryfikuje i instaluje nowszą
podpisaną wersję; bez klucza publicznego jest wyłączony. Nie ma jeszcze wydania
Windows (RELEASE NO-GO do decyzji właściciela).

## Jak to działa

1. `tauri.conf.json` → `plugins.updater` zawiera:
   - `pubkey` — publiczny klucz minisign (base64 całego pliku `.pub`);
     **na razie pusty**, więc aktualizator jest wyłączony;
   - `endpoints` — dokładnie dwa manifesty w tej kolejności; drugi jest pytany
     dopiero po błędzie pierwszego (#949):
     `https://github.com/MarVinPL/ai-chess-arena/releases/download/worker-windows-stable/latest.json`,
     `https://arena.148-113-182-137.sslip.io/aktualizacje/windows.json`;
   - `requireSignedVersion: true` — wersja w podpisie musi być równa wersji
     z manifestu (chroni przed podsunięciem starszego, poprawnie podpisanego
     wydania pod nowszym numerem);
   - `windows.installMode: passive` — na przyszły etap instalacji.
2. Przy starcie (`setup` w `lib.rs`) wtyczka `tauri-plugin-updater` 2.14.1 jest
   rejestrowana **tylko na Windows** i tylko gdy
   `desktop_update_policy::updater_state` uzna konfigurację za poprawną:
   prawidłowy klucz minisign, dokładnie te dwa endpointy,
   `requireSignedVersion=true` i brak opcji `dangerous*`/`allowDowngrades`.
   W każdym innym przypadku wtyczki nie ma, a komenda zwraca
   `not_configured`.
3. Komenda `check_windows_update` (przycisk „Sprawdź aktualizację Windows”)
   pyta wtyczkę o manifest i przepuszcza kandydata przez
   `desktop_update_policy::accept_candidate`:
   - tylko stabilne `X.Y.Z` wyższe od zainstalowanej wersji;
   - tylko platforma `windows-x86_64` (lub `windows-x86_64-nsis`);
   - URL dokładnie
     `https://github.com/MarVinPL/ai-chess-arena/releases/download/worker-windows-vX.Y.Z/AI.Chess.Arena.Worker_X.Y.Z_x64-setup.exe`
     (bez portu, query, fragmentu i danych logowania);
   - poprawny format podpisu minisign, notatki do 8 KiB bez znaków sterujących.
   Do JavaScript trafia tylko wersja i notatki — bez URL i podpisu.
   `install_enabled` jest `true` tylko dla zaakceptowanego kandydata.
4. Uprawnienia okna się nie zmieniają (`core:default`): komendy JS samej
   wtyczki (`plugin:updater|…`) są niedostępne z interfejsu.

5. Etap 3: po znalezieniu kandydata GUI pokazuje przycisk „Zainstaluj wersję
   X.Y.Z”. Dopiero kliknięcie wywołuje `install_windows_update` z samą wersją
   (bez URL i ścieżki). Komenda:
   - pozwala na jedną instalację naraz;
   - ponownie sprawdza manifest i przepuszcza go przez `accept_candidate`;
   - wymaga, by oferowana wersja była **dokładnie** tą, którą kliknął
     użytkownik (`install_matches_consent`), inaczej odmawia;
   - pobiera instalator przez wtyczkę, która weryfikuje podpis minisign
     kluczem z `tauri.conf.json` i wersję w zaufanym komentarzu;
   - odrzuca plik większy niż 256 MiB;
   - `install()` weryfikuje bajty jeszcze raz, uruchamia instalator NSIS
     w trybie `passive` (`/P /UPDATE`) i zamyka aplikację; instalator
     uruchamia ją ponownie.
   Worker Windows nie wykonuje zadań inferencji (tylko Android), więc nie ma
   zadania do przerwania. Wtyczka sama odrzuca downgrade.

## Instalator NSIS (etap 2a)

- `src-tauri/tauri.windows.conf.json` to nakładka konfiguracyjna Tauri używana
  **wyłącznie na Windows**: `bundle.active=true`, cel `nsis`, instalacja
  per-user (`currentUser`, bez UAC, katalog `%LOCALAPPDATA%\AI Chess Arena Worker`),
  `allowDowngrades=false`, `createUpdaterArtifacts=false`. Bazowy
  `tauri.conf.json` dalej ma `bundle.active=false`, więc Android i Linux bez zmian.
- Job `windows` w `worker-multiplatform.yml` po zbudowaniu EXE buduje
  `AI Chess Arena Worker_X.Y.Z_x64-setup.exe`, sprawdza nagłówek PE, brak
  podpisu Authenticode i brak plików `.sig`, instaluje go cicho (`/S`),
  sprawdza zainstalowany EXE (PE x64, wersja, rozmiar, brak podpisu), deinstaluje i sprawdza
  usunięcie. Na `main` instalator trafia do artefaktu `worker-windows-unsigned`
  jako `ai-chess-arena-worker-windows-setup.exe` z wpisem w `SHA256SUMS`.
- Job nie ma sekretów; obecność `TAURI_SIGNING_PRIVATE_KEY` przerywa krok.

## Zaufany workflow podpisujący (etap 2b)

Plik `.github/workflows/worker-windows-update-signing.yml`, tylko
`workflow_dispatch` (nigdy zdarzenia PR), tylko z `main` i tylko dla podanego
dokładnego SHA bieżącego `main`:

1. `guard` (Ubuntu): sprawdza gałąź i SHA oraz
   `scripts/windows_updater_manifest.py check-config` — **odmawia, dopóki w
   `tauri.conf.json` nie ma klucza publicznego**.
2. `sign` (Windows, environment `windows-update-signing` z akceptacją
   właściciela): jedyny job z sekretami `TAURI_SIGNING_PRIVATE_KEY` i
   `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`. Bez cache Cargo i bez zapisu cache.
   Buduje instalator NSIS z `createUpdaterArtifacts=true` (nadpisanie
   `--config` tylko tutaj) i plik `.sig`, bez podpisu Authenticode.
3. `manifest` (Ubuntu, bez sekretów): sprawdza SHA-256 z joba `sign`,
   weryfikuje podpis minisign kluczem **publicznym z repo** (tylko podpisy
   prehashed `ED`, zgodny identyfikator klucza, podpis globalny, wersja w
   zaufanym komentarzu), dopiero wtedy zapisuje `latest.json` i zmienia nazwę
   instalatora na nazwę zasobu GitHub (`AI.Chess.Arena.Worker_X.Y.Z_x64-setup.exe`).

Wynik to wyłącznie artefakt workflow `worker-windows-update-verified`
(7 dni). Domyślnie workflow **nie tworzy tagu ani wydania**.

4. `publish` (Ubuntu, tylko gdy przy uruchomieniu zaznaczono `publish=true`,
   environment `windows-update-signing`, `contents: write`, bez sekretów
   podpisu): pobiera zweryfikowany artefakt, ponownie sprawdza `SHA256SUMS`,
   odmawia, jeśli wydanie `worker-windows-vX.Y.Z` już istnieje, tworzy je
   z instalatorem i `SHA256SUMS`, tworzy w razie potrzeby wydanie
   `worker-windows-stable` i podmienia w nim `latest.json`. Oba wydania mają
   `--latest=false`, bo Worker Android 0.1.5 szuka APK w wydaniu oznaczonym
   jako Latest. Uruchomienie z `publish=true` to decyzja właściciela.

### Jak pobrać Workera Windows (po wydaniu)

Pierwsza instalacja: strona wydania `worker-windows-vX.Y.Z` →
`AI.Chess.Arena.Worker_X.Y.Z_x64-setup.exe`. Instalator nie ma podpisu
Authenticode, więc SmartScreen pokaże „System Windows ochronił ten komputer”:
„Więcej informacji” → „Uruchom mimo to”. Instalacja jest per-user, bez
uprawnień administratora. Kolejne wersje: w aplikacji „Sprawdź aktualizację
Windows” → „Zainstaluj wersję X.Y.Z”.

## Klucz podpisu — tylko właściciel, tylko GitHub Secret

Klucza prywatnego **nie ma w repo, w logach ani w czacie** i nie wolno go tam
umieszczać. Generuje go właściciel na własnym komputerze:

```bash
cd remote_worker_gui
npm ci
npx tauri signer generate -w ~/.tauri/ai-chess-arena-worker-windows.key
```

Następnie:

1. W GitHub → Settings → Environments utwórz environment
   `windows-update-signing` z wymaganą akceptacją właściciela i regułą
   „tylko `main`”.
2. Dodaj w nim sekrety `TAURI_SIGNING_PRIVATE_KEY` (zawartość pliku `.key`
   z `tauri signer generate` albo `base64 -w0` pliku `.key` z `minisign -G`)
   i `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`.
3. Zawartość pliku `.pub` zakoduj base64 (`base64 -w0 plik.pub`) i wpisz jako
   `plugins.updater.pubkey` w osobnym PR. Klucz publiczny jest jawny.
   Stan 20.12.2026: klucz właściciela (minisign, ID `FF40658E0BC01354`,
   wygenerowany `minisign -G` w Termuxie) jest w `tauri.conf.json`.
4. Zrób kopię zapasową klucza prywatnego offline. Utrata klucza = zainstalowane
   Workery nie przyjmą kolejnych aktualizacji bez ręcznej reinstalacji.

Sekrety nigdy nie są przekazywane do jobów `pull_request`.

## Etapy

| Etap | Zakres | Stan |
|---|---|---|
| 1 | Wtyczka, polityka, przycisk sprawdzania, testy, dokumentacja | scalony (PR #730); klucz publiczny właściciela dodany 20.12.2026 |
| 2a | Niepodpisany instalator NSIS w CI (`tauri.windows.conf.json`), kontrola PE, cicha instalacja i deinstalacja na runnerze | scalony (PR #731) |
| 2b | Zaufany workflow ręczny podpisujący artefakt aktualizatora (`createUpdaterArtifacts` tylko tam) i generujący `latest.json` | scalony (PR #759) |
| 3 | Pobranie + instalacja po kliknięciu użytkownika, związane z jedną wersją; wydanie tylko za zgodą właściciela. Pełne E2E aktualizacji wymaga dwóch podpisanych wydań (0.1.7 → następne) | w toku |
| 4 | Opcjonalny podpis instalatora własnym certyfikatem self-signed (bez kosztów) | decyzja właściciela 19.12.2026: model bez kosztów |

## Podpis instalatora (Authenticode) — opcje

Podpis minisign uwierzytelnia aktualizacje dla już zainstalowanego Workera, ale
**nie** usuwa ostrzeżenia SmartScreen przy pierwszej instalacji. Do tego
potrzebny jest podpis Authenticode. Polityka projektu: zero dodatkowych kosztów.
Decyzja właściciela (19.12.2026): model bez kosztów — własny klucz minisign
dla aktualizacji i ewentualnie certyfikat self-signed dla instalatora, ze
świadomością, że SmartScreen ostrzega przy pierwszej instalacji.

- **SignPath Foundation** — bezpłatny certyfikat dla projektów open source.
  Warunki (signpath.org/terms): licencja zatwierdzona przez OSI dla całego kodu,
  projekt aktywnie utrzymywany i już wydawany w podpisywanej postaci, brak
  komponentów zamkniętych, MFA dla zespołu, strona „Code signing policy” i
  informacja o prywatności. **Dziś repo nie ma pliku licencji** i nie ma wydania
  Windows, więc projekt się nie kwalifikuje. Wymaga to decyzji właściciela.
- **Azure Artifact Signing (dawniej Trusted Signing)** — płatny abonament
  miesięczny. Odpada przy polityce zero kosztów.
- **Certyfikat OV/EV od urzędu certyfikacji** — płatny. Odpada.
- **Własny certyfikat self-signed** — bezpłatny. Windows ufa mu tylko na
  komputerze, na którym ręcznie zaimportowano certyfikat; gdzie indziej
  SmartScreen nadal pokazuje „Nieznany wydawca”. Klucz prywatny (PFX) wyłącznie
  jako GitHub Secret w chronionym environment.
- **Bez podpisu Authenticode** — instalator działa, SmartScreen ostrzega
  („Nieznany wydawca”), a reputacja rośnie z liczbą pobrań. Aktualizacje nadal
  są chronione podpisem minisign.

## Testy

- Rust: `desktop_update_policy::tests` (klucz, konfiguracja, wersje, platforma,
  URL, podpis, notatki). Para testowa w `src-tauri/tests/fixtures/` pochodzi z
  jednorazowego klucza, którego prywatna część została zniszczona zaraz po
  podpisaniu; nie jest kluczem wydań i nie trafia do `tauri.conf.json`.
- Python: `tests/test_windows_updater_manifest.py` (weryfikacja minisign,
  kształt `latest.json` zgodny z polityką Rust, odmowa bez klucza),
  `tests/test_windows_update_signing_workflow.py` (tylko ręczne uruchomienie,
  sekrety tylko w jobie `sign`, brak publikacji), `tests/test_windows_updater_stage1.py` (pusty klucz = wyłączone,
  rejestracja tylko na Windows, instalacja tylko na kliknięcie wybranej wersji,
  brak sekretów w repo, uprawnienia okna bez zmian).

## Kanały i automatyczne aktualizacje (Windows)

Kanał wybiera wspólna lista „Kanał aktualizacji”:

| Kanał | Manifest | Co proponuje |
|---|---|---|
| Latest | `worker-windows-stable/latest.json` | tylko wydania oficjalne `X.Y.Z` |
| Pre-release (Nord) | `worker-windows-nord/latest.json` | wydania testowe i oficjalne |

Wersja testowa to wewnętrznie `X.Y.(Z+1)-test.N`, gdzie `X.Y.Z` to wersja
z `main`, z której powstała, a `N` to numer przebiegu workflow podpisu.
Aplikacja pokazuje ją jako `X.Y.Z.(2000000+N)`, np. `0.1.16.2000016`.
Kolejność wynika z semver: `0.1.16` < `0.1.17-test.N` < `0.1.17`, więc test
jest nowszy od bazy, a oficjalne 0.1.17 zastępuje testy. Przełączenie z Nord
na Latest nie cofa wersji.

Tryby w aplikacji (zapisane lokalnie): **Powiadom** (domyślnie), **Instaluj
sama**, **Wyłączone**. W dwóch pierwszych aplikacja sprawdza kanał 15 s po
starcie i co 6 godzin. „Instaluj sama” pobiera, weryfikuje podpis, zamyka
aplikację i uruchamia instalator; instaluje wyłącznie wersję, którą właśnie
zaakceptowała polityka.

Wydanie testowe: workflow podpisu z `channel=nord` i `publish=true` tworzy
`worker-windows-vX.Y.Z-test.N` (prerelease, nigdy Latest) i podmienia tylko
manifest Nord. Wydanie oficjalne (`channel=latest`) podmienia oba manifesty.
Retencja trzyma wydania testowe w osobnym oknie, więc nie wypierają
oficjalnych.

Kanał Latest ma też adres zapasowy na serwerze Areny (#949). Kanał Nord go nie ma, bo serwer kopiuje tylko wydania oficjalne.
