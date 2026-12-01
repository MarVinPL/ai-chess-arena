"""Local Arena operator confirmation for an observed native STOP."""
import argparse
import os
from pathlib import Path
import sqlite3

from remote_worker_update_pause import WorkerUpdatePause


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path, help="existing Arena SQLite database")
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--lease-sha256", required=True)
    parser.add_argument(
        "--observed-generation-stop", required=True, action="store_true",
        help="confirm that the operator verified this exact native generation has stopped",
    )
    args = parser.parse_args()
    try:
        path = args.db.resolve(strict=True)
        if not path.is_file():
            raise ValueError("Arena database must be an existing file")
        WorkerUpdatePause(path).acknowledge_native_stop_from_arena(
            args.worker_id, args.job_id, args.request_id,
            lease_token_sha256=args.lease_sha256,
            worker_stopped_verified=args.observed_generation_stop,
            operator_uid=os.geteuid(),
        )
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"STOP acknowledgment refused: {error}\n")
    print("STOP acknowledgment recorded; checkpoint and lease await coordinator finalization.")


if __name__ == "__main__":
    main()
