"""Safe, opt-in GGUF storage for Local AI Chess Arena.

Downloads require an HTTPS source, a pinned SHA-256, a declared size, and an
explicitly verified free-use license. Only files inside MANAGED_DIR are arena
owned; shared model directories are never cleanup targets.
"""
from __future__ import annotations
import hashlib, json, os, re, shutil, sqlite3, stat, threading, time, urllib.request
from pathlib import Path
import league
import model_allowlist
from model_exclusions import is_excluded_model_identity

ROOT = Path(__file__).resolve().parent
MANAGED_DIR = ROOT / 'managed-models'
MIN_FREE_MARGIN = 512 * 1024 * 1024
CHUNK = 1024 * 1024
# Serializes model downloads and destructive cleanup against tournament model use.
MODEL_LIFECYCLE_LOCK = threading.RLock()


def _safe_filename(name: str) -> str:
    if not name or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,180}\.gguf', name):
        raise ValueError('Nieprawidłowa nazwa pliku GGUF')
    return name


def _progress_reporter(callback, total):
    # Reporting is best effort and rate limited; it must not affect integrity checks.
    last = None
    def report(received, force=False):
        nonlocal last
        now = time.monotonic()
        if callback is None or (not force and last is not None and now - last < 1):
            return
        last = now
        try:
            callback(received, total)
        except Exception:
            pass
    return report


def _pinned_approval(connection, version):
    decision = connection.execute(
        'SELECT status FROM model_admission_decisions WHERE model_id=?',
        (version['model_id'],),
    ).fetchone()
    if decision is not None and decision['status'] == 'revoked':
        raise ValueError('Dopuszczenie modelu zostało cofnięte')
    if model_allowlist.declared_artifact_version(connection, version['model_id']) is None:
        raise ValueError('Brak dokładnego przypięcia GGUF')
    return model_allowlist.resolve_admitted_artifact(
        connection, model_id=version['model_id'], version_id=version['id'], scope=version['model_format'],
    )


def _download_approval(connection, version, url, digest, size):
    approval = _pinned_approval(connection, version)
    metadata = json.loads(version['metadata_json'])
    if (approval['sha256'], approval['size_bytes'], metadata.get('download_url')) != (
        digest.lower(), size, url,
    ):
        raise ValueError('Pobranie nie odpowiada zatwierdzonemu artefaktowi GGUF')
    return approval


def _download_version_record(connection, version_id):
    return connection.execute('''SELECT v.*,m.name,m.active,m.format AS model_format
        FROM model_versions v JOIN league_models m ON m.id=v.model_id WHERE v.id=?''',
        (version_id,)).fetchone()


def read_version_admission(version_id):
    """Read an exact approval for managed-file use, if catalogued with a pin."""
    with league.connect() as connection:
        connection.execute('BEGIN')
        version = _download_version_record(connection, version_id)
        if version is None:
            raise ValueError('Nieznana wersja modelu')
        return _pinned_approval(connection, version)


def _download_version_locked(version_id: int, url: str, filename: str, expected_sha256: str,
                              expected_size: int, license_verified: bool = False, *, on_progress=None) -> dict:
    """Download a catalogued model only after explicit provenance/license checks."""
    filename = _safe_filename(filename)
    if not license_verified:
        raise ValueError('Pobieranie zablokowane: licencja nie została jawnie zweryfikowana')
    if not url.startswith('https://'):
        raise ValueError('Źródło musi używać HTTPS')
    if not re.fullmatch(r'[0-9a-fA-F]{64}', expected_sha256 or ''):
        raise ValueError('Wymagany poprawny SHA-256')
    if type(expected_size) is not int or expected_size <= 0:
        raise ValueError('Wymagany dodatni, znany rozmiar pliku')
    with league.connect() as c:
        c.execute('BEGIN')
        row = _download_version_record(c, version_id)
        if row is None or not row['active']:
            raise ValueError('Nieznana lub nieaktywna wersja modelu')
        if is_excluded_model_identity(name=row['name'], source=row['source'], metadata=row['metadata_json']):
            raise ValueError('Pobieranie zablokowane: model jest trwale wyłączony z AI Chess Arena (Issue #71)')
        if row['license_verified'] != 1:
            raise ValueError('Licencja nie jest zatwierdzona w rejestrze')
        if row['source'] and row['source'] != url:
            trusted_hf_file = row['source'].startswith('https://huggingface.co/') and url.startswith(row['source'].rstrip('/') + '/resolve/')
            if not trusted_hf_file:
                raise ValueError('URL nie zgadza się ze źródłem zapisanym w rejestrze')
        if row['license'] == '':
            raise ValueError('Brak nazwy licencji w rejestrze')
        approval = _download_approval(c, row, url, expected_sha256, expected_size)
    MANAGED_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = MANAGED_DIR / filename
    part = MANAGED_DIR / (filename + '.part')
    if target.exists() or part.exists():
        raise FileExistsError('Plik docelowy lub niedokończony już istnieje; bez nadpisywania')
    usage = shutil.disk_usage(MANAGED_DIR)
    if usage.free < expected_size + MIN_FREE_MARGIN:
        raise OSError('Za mało wolnego miejsca z marginesem bezpieczeństwa 512 MiB')
    digest = hashlib.sha256()
    received = 0
    report = _progress_reporter(on_progress, expected_size)
    report(0, force=True)
    req = urllib.request.Request(url, headers={'User-Agent': 'LocalAIChessArena/0.1'})
    published = False
    try:
        with urllib.request.urlopen(req, timeout=30) as response, part.open('xb') as out:
            final_url = response.geturl()
            if not final_url.startswith('https://'):
                raise ValueError('Przekierowanie poza HTTPS zablokowane')
            while True:
                block = response.read(CHUNK)
                if not block:
                    break
                received += len(block)
                if received > expected_size:
                    raise ValueError('Pobrany plik przekracza zadeklarowany rozmiar')
                digest.update(block); out.write(block)
                report(received)
            out.flush(); os.fsync(out.fileno())
        if received != expected_size:
            raise ValueError(f'Rozmiar niezgodny: {received} != {expected_size}')
        actual = digest.hexdigest()
        if actual.lower() != expected_sha256.lower():
            raise ValueError('SHA-256 nie zgadza się; plik nie został aktywowany')
        report(received, force=True)
        os.chmod(part, 0o600)
        with league.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            current = _download_version_record(c, version_id)
            if (not current or current['active'] != 1 or current['license_verified'] != 1 or
                    _download_approval(c, current, url, actual, received) != approval):
                raise ValueError('Decyzja dopuszczenia zmieniła się podczas pobierania')
            # Publish exclusively and retain the temporary inode through the SQL
            # commit so a failed transaction can remove only its own copy.
            os.link(part, target)
            published = True
            c.execute("UPDATE model_versions SET filename=?,status='downloaded',managed_copy=1 WHERE id=?",
                      (filename, version_id))
        published = False
        part.unlink()
        return {'version_id': version_id, 'filename': filename, 'sha256': actual,
                'size_bytes': received, 'managed_copy': True, 'path': str(target)}
    except Exception:
        if published:
            try:
                if os.path.samestat(part.stat(), target.lstat()):
                    target.unlink()
            except FileNotFoundError:
                pass
        try: part.unlink()
        except FileNotFoundError: pass
        raise


def download_version(version_id: int, url: str, filename: str, expected_sha256: str,
                    expected_size: int, license_verified: bool = False, *, on_progress=None) -> dict:
    with MODEL_LIFECYCLE_LOCK:
        return _download_version_locked(version_id, url, filename, expected_sha256,
                                        expected_size, license_verified, on_progress=on_progress)


def _draft_approval(connection, row, url, filename, digest, size):
    from urllib.parse import quote
    if row is None:
        raise ValueError('Nieznana wersja modelu')
    approval = _pinned_approval(connection, row)
    path = row['draft_source_path']
    if (not isinstance(path, str) or not path.lower().endswith('.gguf')
            or any(part in ('', '.', '..') for part in path.split('/'))
            or chr(92) in path or any(ord(char) < 32 or ord(char) == 127 for char in path)):
        raise ValueError('Nieprawidłowa ścieżka źródłowa draft')
    canonical = f"https://huggingface.co/{approval['repo_id']}/resolve/{approval['revision']}/{quote(path, safe='/')}"
    if ((row['draft_filename'], row['draft_sha256'], row['draft_size_bytes'], row['draft_download_url'])
            != (filename, digest, size, url) or url != canonical):
        raise ValueError('Manifest draft nie zgadza się z przypiętą konfiguracją zawodnika')
    return approval, path, filename, digest, size, url


def read_version_assets_admission(version_id):
    """Snapshot target authority and companion manifest in one SQLite read."""
    with league.connect() as c:
        c.execute('BEGIN')
        row = _download_version_record(c, version_id)
        if row is None:
            raise ValueError('Nieznana wersja modelu')
        approval = _pinned_approval(c, row)
        draft = None
        if row['draft_filename']:
            draft = _draft_approval(c, row, row['draft_download_url'], row['draft_filename'],
                                    row['draft_sha256'], row['draft_size_bytes'])
        return approval, draft


def download_draft_version(version_id: int, url: str, filename: str, expected_sha256: str,
                           expected_size: int, license_verified: bool = False, *, on_progress=None) -> dict:
    """Download a companion only while its exact target approval remains current."""
    filename = _safe_filename(filename)
    if not license_verified or not url.startswith('https://'):
        raise ValueError('Pobieranie draft wymaga zatwierdzonej licencji i HTTPS')
    if not re.fullmatch(r'[0-9a-f]{64}', expected_sha256 or '') or type(expected_size) is not int or expected_size < 4:
        raise ValueError('Niekompletny manifest SHA-256/rozmiaru pliku draft')
    with MODEL_LIFECYCLE_LOCK:
        with league.connect() as c:
            c.execute('BEGIN')
            approval = _draft_approval(c, _download_version_record(c, version_id),
                                       url, filename, expected_sha256, expected_size)
        MANAGED_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = MANAGED_DIR / filename
        part = MANAGED_DIR / (filename + '.part')
        if target.exists() or part.exists():
            raise FileExistsError('Plik draft już istnieje; odmowa nadpisania')
        if shutil.disk_usage(MANAGED_DIR).free < expected_size + MIN_FREE_MARGIN:
            raise OSError('Za mało wolnego miejsca na plik draft z marginesem bezpieczeństwa')
        digest = hashlib.sha256(); received = 0
        report = _progress_reporter(on_progress, expected_size)
        report(0, force=True)
        req = urllib.request.Request(url, headers={'User-Agent': 'LocalAIChessArena/0.1'})
        published = False
        owned_part = False
        try:
            with urllib.request.urlopen(req, timeout=30) as response, part.open('xb') as out:
                owned_part = True
                if not response.geturl().startswith('https://'):
                    raise ValueError('Przekierowanie draft poza HTTPS zablokowane')
                while True:
                    block = response.read(CHUNK)
                    if not block: break
                    received += len(block)
                    if received > expected_size: raise ValueError('Draft przekracza zadeklarowany rozmiar')
                    digest.update(block); out.write(block)
                    report(received)
                out.flush(); os.fsync(out.fileno())
            actual = digest.hexdigest()
            if received != expected_size or actual != expected_sha256:
                raise ValueError('Rozmiar lub SHA-256 pliku draft nie zgadza się z manifestem')
            report(received, force=True)
            os.chmod(part, 0o600)
            with league.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                if _draft_approval(c, _download_version_record(c, version_id),
                                   url, filename, actual, received) != approval:
                    raise ValueError('Decyzja lub manifest draft zmieniły się podczas pobierania')
                os.link(part, target)
                published = True
                c.execute("UPDATE model_versions SET draft_status='downloaded',draft_managed_copy=1 WHERE id=?",
                          (version_id,))
            published = False
            part.unlink()
            return {'version_id': version_id, 'filename': filename, 'sha256': actual,
                    'size_bytes': received, 'managed_copy': True, 'path': str(target)}
        except Exception:
            if published:
                try:
                    if os.path.samestat(part.stat(), target.lstat()):
                        target.unlink()
                except FileNotFoundError:
                    pass
            if owned_part:
                try: part.unlink()
                except FileNotFoundError: pass
            raise


def _open_by_process(path: Path) -> tuple[list[int], bool]:
    """Scan processes that can access the private 0700 Arena model directory.

    The VPS exposes host/root processes through /proc but hides their FD tables
    from the unprivileged Arena account. The directory is deliberately private;
    same-UID processes are the only non-privileged processes able to open its
    files. If the ownership/permissions invariant or a same-UID scan is unclear,
    cleanup fails closed.
    """
    users = []
    uncertain = False
    try:
        directory_stat = MANAGED_DIR.stat()
        owner_uid = directory_stat.st_uid
        if stat.S_IMODE(directory_stat.st_mode) & 0o077:
            return users, True
        if path.resolve().parent != MANAGED_DIR.resolve():
            return users, True
    except OSError:
        return users, True

    proc = Path('/proc')
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            status = (entry / 'status').read_text()
            uid_line = next(line for line in status.splitlines() if line.startswith('Uid:'))
            effective_uid = int(uid_line.split()[2])
        except FileNotFoundError:
            continue
        except (PermissionError, OSError, StopIteration, ValueError):
            uncertain = True
            continue
        # Other unprivileged UIDs cannot traverse a mode-0700 directory.
        # Privileged host processes are outside this account's /proc visibility;
        # the private directory is the isolation boundary for them.
        if effective_uid != owner_uid:
            continue
        try:
            command_line = (entry / 'cmdline').read_bytes()
        except FileNotFoundError:
            continue
        except (PermissionError, OSError):
            command_line = None
        target_bytes = str(path.resolve()).encode()
        if command_line is not None and (target_bytes in command_line or path.name.encode() in command_line):
            users.append(int(entry.name))
            continue
        fd_dir = entry / 'fd'
        try:
            fds = list(fd_dir.iterdir())
        except FileNotFoundError:
            continue
        except (PermissionError, OSError):
            # Hidden system/session processes are not allowed to traverse the
            # 0700 directory; if their visible command line names this model,
            # the check above already fails closed. Unknown command lines remain
            # uncertain rather than being treated as safe.
            if command_line is None:
                uncertain = True
            elif b'llamafile' in command_line and b'.gguf' in command_line:
                uncertain = True
            continue
        for fd in fds:
            try:
                if fd.resolve() == path.resolve():
                    users.append(int(entry.name))
                    break
            except FileNotFoundError:
                continue
            except (PermissionError, OSError):
                uncertain = True
    return users, uncertain


def cleanup_version(version_id: int) -> dict:
    """Remove target and optional draft caches only after proving neither is open."""
    with MODEL_LIFECYCLE_LOCK, league.connect() as c:
        row = c.execute('SELECT * FROM model_versions WHERE id=?', (version_id,)).fetchone()
        if row is None:
            raise ValueError('Nieznana wersja modelu')
        assets = []
        if row['managed_copy'] == 1 and row['filename']:
            assets.append(('target', row['filename']))
        if row['draft_managed_copy'] == 1 and row['draft_filename']:
            assets.append(('draft', row['draft_filename']))
        if not assets:
            raise PermissionError('Brak plików oznaczonych jako kopie zarządzane przez arenę')
        removed = []
        for role, filename in assets:
            path = (MANAGED_DIR / filename).resolve()
            if path.parent != MANAGED_DIR.resolve() or not path.is_file() and path.exists():
                raise PermissionError(f'Nieprawidłowa ścieżka kopii {role}')
            if not path.exists():
                continue
            users, uncertain = _open_by_process(path)
            if users or uncertain:
                raise RuntimeError(f'Nie można bezpiecznie usunąć {role}; procesy={users}, niepewność={uncertain}')
        for role, filename in assets:
            path = MANAGED_DIR / filename
            if path.exists():
                path.unlink(); removed.append(role)
        c.execute("UPDATE model_versions SET status='catalogued',managed_copy=0,draft_status='catalogued',draft_managed_copy=0 WHERE id=?", (version_id,))
    return {'version_id': version_id, 'removed': bool(removed), 'removed_assets': removed,
            'already_absent': not removed, 'metadata_retained': True}
