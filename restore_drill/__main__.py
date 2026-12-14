"""Create and compare a bounded inventory of regular files."""

import argparse
from collections.abc import Callable
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys


MAX_ENTRIES = 20_000
MAX_DEPTH = 32
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
HASH_PATTERN = re.compile(r"[0-9a-f]{64}")
OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
)


class Incomplete(ValueError):
    """The result could not cover the full directory or manifest."""


def plain_stat(path: Path) -> os.stat_result:
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise Incomplete("Symbolic links and reparse points are skipped.")
    return info


def same_file(first: os.stat_result, second: os.stat_result) -> bool:
    return (
        os.path.samestat(first, second)
        and first.st_size == second.st_size
        and first.st_mtime_ns == second.st_mtime_ns
        # On Windows, descriptor and path stats can report different ctime meanings.
        and (os.name == "nt" or first.st_ctime_ns == second.st_ctime_ns)
    )


def read_regular(
    path: Path, expected: os.stat_result, limit: int, consume: Callable[[bytes], object]
) -> None:
    if not stat.S_ISREG(expected.st_mode):
        raise Incomplete("Only regular files can be read.")
    if expected.st_size > limit:
        raise Incomplete("File exceeds the byte limit.")

    with os.fdopen(os.open(path, OPEN_FLAGS), "rb") as file:
        opened = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(opened.st_mode)
            or not same_file(expected, opened)
            or not same_file(opened, plain_stat(path))
        ):
            raise Incomplete("File changed before it could be read.")

        remaining = expected.st_size
        while remaining:
            chunk = file.read(min(remaining, CHUNK_BYTES))
            if not chunk:
                raise Incomplete("File shrank while being read.")
            consume(chunk)
            remaining -= len(chunk)

        if (
            file.read(1)
            or not same_file(opened, os.fstat(file.fileno()))
            or not same_file(opened, plain_stat(path))
        ):
            raise Incomplete("File changed while being read.")


def valid_name(name: str) -> bool:
    if "\\" in name or ":" in name or "\0" in name:
        return False
    parts = name.split("/")
    return len(parts) <= MAX_DEPTH + 1 and all(
        part not in {"", ".", ".."} for part in parts
    )


def directory_root(path: Path) -> Path:
    if not stat.S_ISDIR(plain_stat(path).st_mode):
        raise Incomplete("Expected a directory.")
    return path.resolve(strict=True)


def inventory(root: Path) -> tuple[dict[str, str], list[dict[str, str]]]:
    files: dict[str, str] = {}
    errors: list[dict[str, str]] = []
    pending = [(root, 0, plain_stat(root))]
    entry_count = 0
    total_bytes = 0

    while pending:
        directory, depth, expected = pending.pop()
        try:
            if not same_file(expected, plain_stat(directory)):
                raise Incomplete("Directory changed before it could be scanned.")
            with os.scandir(directory) as entries:
                if not same_file(expected, plain_stat(directory)):
                    raise Incomplete("Directory changed before it could be scanned.")
                for entry in entries:
                    path = directory / entry.name
                    relative = path.relative_to(root).as_posix()
                    entry_count += 1
                    if entry_count > MAX_ENTRIES:
                        errors.append({"path": ".", "reason": "Directory entry limit exceeded."})
                        return files, errors
                    try:
                        if not valid_name(relative):
                            raise Incomplete("Path is not supported in a portable manifest.")
                        info = plain_stat(path)
                        if stat.S_ISDIR(info.st_mode):
                            if depth == MAX_DEPTH:
                                raise Incomplete("Directory depth limit exceeded.")
                            pending.append((path, depth + 1, info))
                            continue
                        if not stat.S_ISREG(info.st_mode):
                            raise Incomplete("Entry is not a regular file.")
                        if info.st_size > MAX_FILE_BYTES:
                            raise Incomplete("File exceeds the byte limit.")
                        if total_bytes + info.st_size > MAX_TOTAL_BYTES:
                            errors.append({"path": ".", "reason": "Total byte limit exceeded."})
                            return files, errors
                        total_bytes += info.st_size
                        digest = sha256()
                        read_regular(path, info, MAX_FILE_BYTES, digest.update)
                        files[relative] = digest.hexdigest()
                    except (Incomplete, OSError) as error:
                        reason = error.strerror if isinstance(error, OSError) else str(error)
                        errors.append({"path": relative, "reason": reason or "File access failed."})
            if not same_file(expected, plain_stat(directory)):
                raise Incomplete("Directory changed while it was scanned.")
        except (Incomplete, OSError) as error:
            reason = error.strerror if isinstance(error, OSError) else str(error)
            errors.append(
                {"path": directory.relative_to(root).as_posix(), "reason": reason or "Scan failed."}
            )
    return files, errors


def without_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise Incomplete("Manifest contains a duplicate JSON key.")
        result[key] = value
    return result


def read_manifest(path: Path) -> dict[str, str]:
    raw = bytearray()
    read_regular(path, plain_stat(path), MAX_MANIFEST_BYTES, raw.extend)
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=without_duplicate_keys)
    except (ValueError, RecursionError) as error:
        if isinstance(error, Incomplete):
            raise
        raise Incomplete("Manifest is not valid UTF-8 JSON.") from error

    if (
        not isinstance(document, dict)
        or set(document) != {"version", "algorithm", "files"}
        or type(document["version"]) is not int
        or document["version"] != 1
        or document["algorithm"] != "sha256"
        or not isinstance(document["files"], dict)
        or len(document["files"]) > MAX_ENTRIES
    ):
        raise Incomplete("Manifest must use the supported SHA-256 format.")
    files = document["files"]
    for name, digest in files.items():
        if not valid_name(name) or not isinstance(digest, str) or not HASH_PATTERN.fullmatch(digest):
            raise Incomplete("Manifest contains an invalid file path or SHA-256 digest.")
    return files


def write_manifest(root: Path, path: Path, files: dict[str, str]) -> None:
    destination = path.parent.resolve(strict=True) / path.name
    if destination.is_relative_to(root):
        raise Incomplete("Manifest output must be outside the source tree.")
    data = (
        json.dumps({"version": 1, "algorithm": "sha256", "files": files}, indent=2, sort_keys=True)
        + "\n"
    ).encode("utf-8")
    if len(data) > MAX_MANIFEST_BYTES:
        raise Incomplete("Manifest would exceed the byte limit.")

    # A successful exclusive open means this invocation owns the output.
    opened_info = None
    try:
        with destination.open("xb") as output:
            opened_info = os.fstat(output.fileno())
            output.write(data)
    except OSError:
        if opened_info is not None:
            try:
                if os.path.samestat(opened_info, destination.lstat()):
                    destination.unlink()
            except OSError:
                pass
        raise


def report(status: str, **details) -> None:
    print(json.dumps({"status": status, **details}, indent=2, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("snapshot", "verify"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()

    try:
        root = directory_root(args.directory)
        expected = read_manifest(args.manifest) if args.command == "verify" else {}
        actual, errors = inventory(root)
        if errors:
            report("incomplete", errors=sorted(errors, key=lambda entry: entry["path"]))
            return 2
        if args.command == "snapshot":
            write_manifest(root, args.manifest, actual)
            report("created", files=len(actual))
            return 0
    except (Incomplete, OSError) as error:
        reason = error.strerror if isinstance(error, OSError) else str(error)
        report("incomplete", errors=[{"path": ".", "reason": reason or "Operation failed."}])
        return 2

    missing = sorted(expected.keys() - actual.keys())
    changed = sorted(name for name in expected.keys() & actual.keys() if expected[name] != actual[name])
    unexpected = sorted(actual.keys() - expected.keys())
    differs = bool(missing or changed or unexpected)
    report("different" if differs else "match", missing=missing, changed=changed, unexpected=unexpected)
    return 1 if differs else 0


if __name__ == "__main__":
    sys.exit(main())
