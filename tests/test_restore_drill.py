from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import json
import stat
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from restore_drill import __main__ as cli


PROJECT = Path(__file__).resolve().parents[1]
BASELINE = PROJECT / "examples" / "baseline"
ALTERED = PROJECT / "examples" / "altered"


class RestoreDrillTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.manifest = self.temp / "manifest.json"

    def run_cli(self, command, directory, manifest=None):
        result = subprocess.run(
            [
                sys.executable, "-m", "restore_drill", command,
                str(directory), str(self.manifest if manifest is None else manifest),
            ],
            cwd=PROJECT,
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        self.assertEqual(result.stderr, "")
        return result.returncode, json.loads(result.stdout)

    def test_fixture_match_and_all_three_differences(self):
        code, output = self.run_cli("snapshot", BASELINE)
        self.assertEqual((code, output), (0, {"status": "created", "files": 3}))
        code, output = self.run_cli("verify", BASELINE)
        self.assertEqual(code, 0)
        self.assertEqual(output, {"status": "match", "missing": [], "changed": [], "unexpected": []})
        code, output = self.run_cli("verify", ALTERED)
        self.assertEqual(code, 1)
        self.assertEqual(output, {
            "status": "different",
            "missing": ["config/retention.conf"],
            "changed": ["config/service.conf"],
            "unexpected": ["notes/extra.txt"],
        })

    def test_exclusive_output_leaves_existing_bytes_untouched(self):
        self.manifest.write_bytes(b"existing")
        code, output = self.run_cli("snapshot", BASELINE)
        self.assertEqual((code, output["status"]), (2, "incomplete"))
        self.assertEqual(self.manifest.read_bytes(), b"existing")

    def test_snapshot_rejects_destination_inside_the_source(self):
        source = self.temp / "source"
        source.mkdir()
        (source / "sub").mkdir()
        intended_output = source / "sub" / "manifest.json"
        code, output = self.run_cli("snapshot", source, intended_output)
        self.assertEqual((code, output["status"]), (2, "incomplete"))
        self.assertFalse(intended_output.exists())

    def test_invalid_manifest_never_requests_paths_from_its_keys(self):
        for name in ("../outside.txt", "/outside.txt", "config/../outside.txt", "C:/outside.txt"):
            with self.subTest(name=name):
                self.manifest.write_text(json.dumps({
                    "version": 1, "algorithm": "sha256", "files": {name: "a" * 64},
                }), encoding="utf-8")
                code, output = self.run_cli("verify", BASELINE)
                self.assertEqual((code, output["status"]), (2, "incomplete"))
                self.assertIn("invalid file path", output["errors"][0]["reason"])

    def test_manifest_rejects_malformed_json_duplicate_keys_and_invalid_digest(self):
        for data in (
            b"{",
            b'{"version":1,"algorithm":"sha256","files":{},"files":{}}',
            b'{"version":1,"algorithm":"sha256","files":{"one.txt":"wrong"}}',
        ):
            with self.subTest(data=data):
                self.manifest.write_bytes(data)
                code, output = self.run_cli("verify", BASELINE)
                self.assertEqual((code, output["status"]), (2, "incomplete"))

    def test_symlinked_directory_is_skipped_without_a_manifest(self):
        source = self.temp / "source"
        source.mkdir()
        outside = self.temp / "outside"
        outside.mkdir()
        (outside / "fixture.txt").write_text("outside the chosen root", encoding="utf-8")
        try:
            (source / "linked").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Creating a symbolic link requires permission on this system.")

        code, output = self.run_cli("snapshot", source)
        self.assertEqual((code, output["status"]), (2, "incomplete"))
        self.assertEqual([error["path"] for error in output["errors"]], ["linked"])
        self.assertFalse(self.manifest.exists())

    def test_link_metadata_blocks_reads_even_if_creating_links_is_unavailable(self):
        source = self.temp / "source"
        source.mkdir()
        entry = source / "link"
        entry.write_text("unread fixture", encoding="utf-8")
        original_lstat = Path.lstat

        def stat_with_link(path):
            if path == entry:
                return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
            return original_lstat(path)

        with patch.object(Path, "lstat", stat_with_link), patch.object(cli, "read_regular") as read:
            files, errors = cli.inventory(source)
        read.assert_not_called()
        self.assertEqual(files, {})
        self.assertEqual([e["path"] for e in errors], ["link"])
        self.assertIn("Symbolic links", errors[0]["reason"])

    def test_windows_reparse_attribute_is_rejected_even_on_a_directory(self):
        info = SimpleNamespace(
            st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
        with patch.object(Path, "lstat", return_value=info):
            with self.assertRaisesRegex(cli.Incomplete, "reparse"):
                cli.plain_stat(Path("synthetic-junction"))

    def test_scan_limits_return_incomplete_without_a_manifest(self):
        source = self.temp / "limited"
        source.mkdir()
        (source / "sample.txt").write_bytes(b"12345")
        for limit, value in (("MAX_ENTRIES", 0), ("MAX_FILE_BYTES", 4), ("MAX_TOTAL_BYTES", 4)):
            with (
                self.subTest(limit=limit),
                patch.object(cli, limit, value),
                patch.object(sys, "argv", ["restore_drill", "snapshot", str(source), str(self.manifest)]),
                redirect_stdout(StringIO()) as stdout,
            ):
                self.assertEqual(cli.main(), 2)
                self.assertEqual(json.loads(stdout.getvalue())["status"], "incomplete")
                self.assertFalse(self.manifest.exists())

    def test_scan_including_no_regular_files_is_complete(self):
        source = self.temp / "empty"
        source.mkdir()
        (source / "empty-directory").mkdir()
        self.assertEqual(
            self.run_cli("snapshot", source),
            (0, {"status": "created", "files": 0}),
        )
        self.assertEqual(self.run_cli("verify", source)[0], 0)
