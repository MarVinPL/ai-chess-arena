"""Wire metadata for the Android Worker, backed by exact Arena admission."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from model_allowlist import AllowlistError, resolve_admitted_artifact

_SHA = re.compile(r'[0-9a-f]{64}')
# The native downloader currently supports one flat, ASCII GGUF filename.
_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,180}\.gguf')
_MAX_BYTES = 16 * 1024**3


class WorkerModelRegistryError(ValueError):
    pass


def resolve_approved_worker_gguf(db_path: str | Path, assigned_sha256: str) -> dict:
    """Resolve one exact tournament artifact; the caller still owns the lease."""
    if not isinstance(assigned_sha256, str) or not _SHA.fullmatch(assigned_sha256):
        raise WorkerModelRegistryError('Nieprawidłowy SHA-256 przydziału')
    uri = Path(db_path).resolve().as_uri() + '?mode=ro'
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            rows = db.execute('''SELECT v.id,v.model_id FROM model_versions v
                JOIN league_models m ON m.id=v.model_id
                JOIN model_admission_decisions d ON d.model_id=m.id
                WHERE v.sha256=? AND m.active=1 AND m.format='PURE_AI' AND d.status='admitted'
                LIMIT 2''', (assigned_sha256,)).fetchall()
            if len(rows) != 1:
                raise WorkerModelRegistryError('Brak jednoznacznej dopuszczonej wersji GGUF')
            version_id, model_id = rows[0]
            approval = resolve_admitted_artifact(
                db, model_id=model_id, version_id=version_id, scope='PURE_AI',
            )
    except AllowlistError as exc:
        raise WorkerModelRegistryError('Brak dokładnej decyzji dopuszczenia GGUF') from exc
    except (sqlite3.Error, OSError) as exc:
        raise WorkerModelRegistryError('Rejestr modeli Areny jest niedostępny') from exc

    name, size = approval['source_path'], approval['size_bytes']
    if not _NAME.fullmatch(name) or not 4 <= size <= _MAX_BYTES:
        raise WorkerModelRegistryError('Zatwierdzony plik wykracza poza kontrakt klienta Android')
    return {
        'model_id': model_id,
        'version_id': version_id,
        'sha256': approval['sha256'],
        'size_bytes': size,
        'source_url': f"https://huggingface.co/{approval['repo_id']}/resolve/{approval['revision']}/{name}",
    }
