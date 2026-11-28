"""Inventory authorized archive folders and import reviewed ChatGPT exports."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from zipfile import BadZipFile, ZipFile

from chatgpt_archive import MAX_BYTES, export_rows

DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SOURCE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
PROTECTED = re.compile(r"^\.|credential|secret|password|private.?key|auth[.]|token", re.I)
MAX_ENTRIES = 50_000
MAX_DEPTH = 24
MAX_BATCH_BYTES = 2 * MAX_BYTES


@contextmanager
def root_directory(path):
    path = Path(os.path.abspath(path))
    if (path == Path("/") or PROTECTED.search(path.name) or
            any(PROTECTED.search(part) and part != ".jarvis" for part in path.parts[1:-1])):
        raise ValueError("Choose a specific archive folder with no protected path components")
    cwd = Path.cwd()
    if path.is_relative_to(cwd):
        anchor, parts = ".", path.relative_to(cwd).parts
    else:
        anchor, parts = "/", path.parts[1:]
    fd = os.open(anchor, DIRECTORY)
    try:
        for part in parts:
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield path, fd
    finally:
        os.close(fd)


@contextmanager
def source_file(directory, name, links=1):
    fd = os.open(name, SOURCE, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != links:
            raise ValueError("Archive file has an unexpected type or links outside the reviewed selection")
        yield stream, info


def kind_for(name):
    name = name.casefold()
    if re.fullmatch(r"conversations(?:[-_]?\d+)?\.json", name) or name.endswith(".zip"):
        return "chatgpt"
    if name.endswith((".db", ".sqlite", ".sqlite3", ".dump", ".backup", ".sql")):
        return "database"
    return None


def chatgpt_parts(stream, name, size):
    if size > MAX_BYTES:
        raise ValueError("Archive exceeds the 128 MiB file limit")
    if not name.casefold().endswith(".zip"):
        yield "", stream.read(MAX_BYTES + 1)
        return
    with ZipFile(stream) as archive:
        matches = [
            item for item in archive.infolist()
            if not item.is_dir()
            and not stat.S_ISLNK(item.external_attr >> 16)
            and not item.filename.startswith("/")
            and ".." not in item.filename.split("/")
            and all(not PROTECTED.search(part) for part in item.filename.split("/"))
            and re.fullmatch(r"conversations(?:[-_]?\d+)?\.json",
                             item.filename.rsplit("/", 1)[-1], re.I)
        ]
        if (sum(item.file_size for item in matches) > MAX_BYTES or
                len({item.filename for item in matches}) != len(matches)):
            raise ValueError("ZIP conversation members exceed the size limit or contain duplicate names")
        for item in matches:
            with archive.open(item) as member:
                yield item.filename, member.read(MAX_BYTES + 1)


def date_range(rows):
    timestamps = []
    for _, _, updated, messages in rows:
        timestamps.append(updated)
        timestamps.extend(message["created"] for message in json.loads(messages))
    valid = [value for value in timestamps if type(value) in (int, float)
             and -62135596800 <= value < 253402300800]
    return [datetime.fromtimestamp(value, timezone.utc).isoformat()
            for value in (min(valid), max(valid))] if valid else None


def inspect_export(directory, name, path, budget):
    with source_file(directory, name) as (stream, info):
        for member, raw in chatgpt_parts(stream, name, info.st_size):
            budget[0] -= len(raw)
            if budget[0] < 0:
                raise ValueError("Conversation data exceeds the 256 MiB batch limit")
            rows = export_rows(raw)
            yield {
                "path": str(path), "member": member or None,
                "conversations": len({row[0] for row in rows}),
                "date_range_utc": date_range(rows),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }, rows


def discover(roots):
    report = {"exports": [], "database_candidates": [], "issues": []}
    entries = 0
    budget = [MAX_BATCH_BYTES]

    def scan(directory, path, depth):
        nonlocal entries
        with os.scandir(directory) as listing:
            for entry in listing:
                entries += 1
                if entries > MAX_ENTRIES:
                    raise OverflowError("Discovery reached its 50,000-entry limit")
                name = entry.name
                if PROTECTED.search(name):
                    continue
                location = path / name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if depth == MAX_DEPTH:
                            report["issues"].append({"path": str(location), "error": "Depth limit reached"})
                            continue
                        child = os.open(name, DIRECTORY, dir_fd=directory)
                        try:
                            scan(child, location, depth + 1)
                        finally:
                            os.close(child)
                    elif entry.is_file(follow_symlinks=False):
                        kind = kind_for(name)
                        if kind == "chatgpt":
                            for item, _ in inspect_export(directory, name, location, budget):
                                report["exports"].append(item)
                        elif kind == "database":
                            with source_file(directory, name) as (stream, _):
                                header = stream.read(16)
                            if header.startswith((b"SQLite format 3\x00", b"PGDMP")) or re.search(
                                r"second[ _-]*brain", str(location), re.I
                            ):
                                report["database_candidates"].append({
                                    "path": str(location),
                                    "format": "SQLite" if header.startswith(b"SQLite format 3\x00")
                                    else "PostgreSQL dump" if header.startswith(b"PGDMP")
                                    else "unverified",
                                })
                except (OSError, ValueError, AttributeError, TypeError, BadZipFile, RuntimeError) as error:
                    report["issues"].append({"path": str(location), "error": type(error).__name__})

    for root in roots:
        try:
            with root_directory(root) as (path, directory):
                scan(directory, path, 0)
        except (OSError, ValueError, OverflowError) as error:
            report["issues"].append({"path": str(root), "error": str(error)})
            if isinstance(error, OverflowError):
                break
    for items in report.values():
        items.sort(key=lambda item: (item["path"], item.get("member") or ""))
    return report


def review(root, filenames):
    reports, rows = [], []
    budget = [MAX_BATCH_BYTES]
    for filename in sorted(set(filenames)):
        relative = Path(filename)
        if (relative.is_absolute() or not relative.parts
                or any(part == ".." or PROTECTED.search(part) for part in relative.parts)
                or kind_for(relative.name) != "chatgpt"):
            raise ValueError("Select a ChatGPT export using a safe path relative to the authorized root")
        with root_directory(Path(root) / relative.parent) as (directory, fd):
            selected = list(inspect_export(fd, relative.name, directory / relative.name, budget))
            if not selected:
                raise ValueError("Selected ZIP contains no ChatGPT conversation files")
            for report, records in selected:
                reports.append(report)
                rows.extend(records)
    digest = hashlib.sha256(json.dumps(reports, sort_keys=True).encode()).hexdigest()
    return {
        "exports": reports,
        "unique_conversations": len({row[0] for row in rows}),
        "date_range_utc": date_range(rows),
        "approval_digest": digest,
    }, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("discover")
    inventory.add_argument("roots", nargs="+", type=Path)
    for name in ("preview", "import"):
        command = commands.add_parser(name)
        command.add_argument("root", type=Path)
        command.add_argument("exports", nargs="+")
        if name == "import":
            command.add_argument("--approve", required=True, metavar="PREVIEW_DIGEST")
    args = parser.parse_args()
    try:
        if args.command == "discover":
            report = discover(args.roots)
        else:
            report, rows = review(args.root, args.exports)
            if args.command == "import":
                if args.approve != report["approval_digest"]:
                    parser.error("Approval digest differs from this batch. Preview again before importing.")
                from brain import Brain

                brain = Brain(Path(__file__).resolve().parent / ".jarvis" / "memory.env")
                try:
                    report["inserted_or_updated"] = brain.import_archive(rows)
                except Exception as error:
                    parser.exit(1, f"PostgreSQL archive import failed ({type(error).__name__}).\n")
        print(json.dumps(report, indent=2))
    except (OSError, ValueError, TypeError, AttributeError, BadZipFile, RuntimeError) as error:
        parser.exit(1, f"Archive operation failed ({type(error).__name__}).\n")


if __name__ == "__main__":
    main()


def discovered_manifest(root):
    """Preview JSON shards without parsing conversations, dropping byte-identical copies."""
    manifest, candidates = [], {}
    seen = set()
    with root_directory(root) as (_, root_fd):
        folders = [Path(".")]
        with os.scandir(root_fd) as entries:
            folders.extend(Path(x.name) for x in entries if x.is_dir(follow_symlinks=False)
                           and not PROTECTED.search(x.name))
        for folder in sorted(folders):
            with root_directory(root / folder) as (_, fd), os.scandir(fd) as entries:
                for x in entries:
                    if not x.is_file(follow_symlinks=False) or not re.fullmatch(
                        r"conversations(?:[-_]?\d+)?\.json", x.name, re.I
                    ):
                        continue
                    info = x.stat(follow_symlinks=False)
                    candidates.setdefault((info.st_dev, info.st_ino), []).append(folder / x.name)
        for inode, paths in sorted(candidates.items(), key=lambda entry: min(entry[1])):
            relative = min(paths)
            with root_directory(root / relative.parent) as (_, fd):
                listed = os.stat(relative.name, dir_fd=fd, follow_symlinks=False)
                if listed.st_nlink != len(paths):
                    continue
                with source_file(fd, relative.name, len(paths)) as (stream, info):
                    if (info.st_dev, info.st_ino) != inode or info.st_size > MAX_BYTES:
                        raise ValueError(f"Archive shard changed or exceeds size limit: {relative}")
                    checksum = hashlib.sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        checksum.update(block)
                    digest = checksum.hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            manifest.append({"file": str(relative), "aliases": [str(path) for path in sorted(paths)],
                             "bytes": info.st_size, "sha256": digest})
            if len(manifest) > 250:
                raise ValueError("More than 250 distinct shards. Select smaller batches.")
    if not manifest:
        raise ValueError("No ChatGPT JSON export shards were found in Downloads.")
    return manifest


def manifest_rows(root, manifest, progress):
    """Yield checked shards inside the caller's single database transaction."""
    for index, item in enumerate(manifest, 1):
        relative = Path(item["file"])
        if (relative.is_absolute() or ".." in relative.parts or any(PROTECTED.search(part) for part in relative.parts)
                or not re.fullmatch(r"conversations(?:[-_]?\d+)?\.json", relative.name, re.I)):
            raise ValueError("Invalid archive shard in reviewed manifest")
        aliases = item.get("aliases", [str(relative)])
        with root_directory(root / relative.parent) as (_, fd), source_file(fd, relative.name, len(aliases)) as (stream, info):
            for alias in aliases:
                path = Path(alias)
                if path.is_absolute() or ".." in path.parts:
                    raise ValueError("Invalid reviewed archive alias")
                with root_directory(root / path.parent) as (_, alias_fd):
                    actual = os.stat(path.name, dir_fd=alias_fd, follow_symlinks=False)
                if (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino):
                    raise ValueError("An archive alias changed after approval.")
            if info.st_size != item["bytes"] or info.st_size > MAX_BYTES:
                raise ValueError("An archive shard changed after approval. No changes were committed.")
            raw = stream.read(MAX_BYTES + 1)
        if hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError("An archive shard changed after approval. No changes were committed.")
        try:
            rows = export_rows(raw)
        except ValueError as error:
            if str(error) != "No text conversations found in the active branches":
                raise
        else:
            yield from rows
        progress(index, len(manifest))
