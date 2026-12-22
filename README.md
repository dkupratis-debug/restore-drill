# Restore Drill

[![CI](https://github.com/dkupratis-debug/restore-drill/actions/workflows/ci.yml/badge.svg)](https://github.com/dkupratis-debug/restore-drill/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Three files went into the backup. Three came back. Would you sign off?**

In the fictional restore, the count is right but the contents are wrong. This Python command compares a directory against a SHA-256 manifest and reports changed, missing and unexpected files separately.

[Sample report](examples/report.json) · [Tests](tests/) · [Security](SECURITY.md) · [Follow Dave on GitHub](https://github.com/dkupratis-debug)

## Demo

![Terminal recording of restore-drill snapshotting examples/baseline, verifying the matching baseline restore, then verifying examples/altered and reporting a changed, missing, and unexpected file](assets/demo.gif)

Recorded run of the sample commands: snapshot `examples/baseline` (3 files), verify that baseline as a match, then verify `examples/altered`. The last comparison reports `config/service.conf` as changed, `config/retention.conf` as missing, and `notes/extra.txt` as unexpected, and `echo $?` prints `1`.

## Try the restore

Run these commands from the repository root with Python 3.12 or newer. The example uses only the standard library.

```sh
python -m restore_drill snapshot examples/baseline manifest.json
python -m restore_drill verify examples/baseline manifest.json
python -m restore_drill verify examples/altered manifest.json
```

The first command creates a new file. To repeat the demo with the same baseline, run the two verification commands again. Use a fresh output path for a new snapshot.

| Result | What happened in the sample |
| --- | --- |
| Changed | [service.conf](examples/altered/config/service.conf) switched from `read_only=true` to `read_only=false`. |
| Missing | [retention.conf](examples/baseline/config/retention.conf) was absent from the restored directory. |
| Unexpected | [extra.txt](examples/altered/notes/extra.txt) appeared in the restore. |

The baseline verification returns **0**. The altered restore deliberately returns **1**. A reviewer should reconcile all three differences before accepting the copy. A failed or incomplete comparison returns **2** so a partial scan cannot pass as a match.

## Handling data

Manifests contain relative paths and file hashes. Reports can reveal file names. Keep both private when working with real data.

## How it works

`snapshot` hashes regular files and creates a versioned JSON manifest at a new path outside the source tree. The destination directory must already exist. To repeat a snapshot, use a new output filename. Keep the manifest in a trusted location separate from the backup.

`verify` enumerates the restore independently and compares its inventory with the manifest. Manifest path strings are comparison keys. The scanner opens files discovered under the chosen directory and never opens a path supplied as a manifest key. It does not write to the source or restore trees.

The scanner skips symbolic links, Windows junctions and other reparse points, and special files. A skipped entry, an unreadable file, a detected mid-scan change, or a limit breach produces an incomplete result. Limits are 20,000 directory entries, 32 subdirectory levels, 64 MiB per file, 512 MiB total, and an 8 MiB manifest. Portable manifest names use relative paths and forward slashes.

The comparison covers regular file contents and relative names. Permissions, timestamps, empty directories, application recovery, and manifest authenticity are outside its scope. Run it against a stopped or otherwise stable file tree. The included sample files are fictional.

## Tests

```sh
python -m unittest discover -s tests -v
```

Tests cover the full command, sample report, exclusive file creation, malformed manifests, unsafe paths, scan limits and incomplete scans. CI runs on Ubuntu and Windows with read-only repository access.

[MIT license](LICENSE) · [Project notes](https://dkupratis-debug.github.io/dave/)
