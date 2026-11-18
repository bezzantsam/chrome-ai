"""Make a verified private local copy of an existing application-data backup.

Choose an existing private destination volume independently. This tool does not
establish offsite durability, retention policy, database restore, or PITR.
It never connects to the database and refuses to overwrite an existing folder.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil

from .private_cloud_backup import TABLE_PK, verify_bundle


def retain(source: Path, destination: Path) -> dict:
    if source.is_symlink() or not source.is_dir():
        raise ValueError("Backup source must be a non-symlink directory")
    if not destination.parent.is_dir():
        raise ValueError("Destination parent must already exist")
    src = source.resolve()
    dest = destination.resolve()
    if dest == src or src in dest.parents:
        raise ValueError("Destination must be outside the backup source")
    names = ["manifest.json", "schema.json"] + [f"{table}.jsonl.gz" for table in TABLE_PK]
    for name in names:
        item = source / name
        if item.is_symlink() or not item.is_file():
            raise ValueError(f"Missing or symlinked backup file: {name}")
    verify_bundle(source)
    # Exclusive mkdir also refuses dangling symlinks and existing directories.
    os.mkdir(destination, 0o700)
    for name in names:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        src_fd = os.open(source / name, flags)
        try:
            out_fd = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(src_fd, "rb") as infile:
                src_fd = -1
                with os.fdopen(out_fd, "wb") as outfile:
                    shutil.copyfileobj(infile, outfile)
        finally:
            if src_fd != -1:
                os.close(src_fd)
    verified = verify_bundle(destination)
    digests = {}
    for name in names:
        with (source / name).open("rb") as original, (destination / name).open("rb") as copied:
            original_hash = hashlib.file_digest(original, "sha256").hexdigest()
            copied_hash = hashlib.file_digest(copied, "sha256").hexdigest()
        if original_hash != copied_hash:
            raise ValueError(f"Backup file changed during copy: {name}")
        digests[name] = copied_hash
    return {
        "status": "local_copy_verified",
        "manifest_sha256": digests["manifest.json"],
        "independent_durability": "not_verified",
        **verified,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(retain(args.source, args.destination), sort_keys=True))


if __name__ == "__main__":
    main()
