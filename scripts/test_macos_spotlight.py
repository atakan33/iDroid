# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the Mac guest Spotlight helper, without requiring a Mac or Office."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import macos_spotlight as spotlight


def exchange(a, b):
    # Stand in for Darwin RENAME_SWAP when testing on Linux.
    tmp = a.with_name("tmp")
    a.rename(tmp)
    b.rename(a)
    tmp.rename(b)


class SpotlightTest(unittest.TestCase):
    def test_all_clients_and_retries(self):
        def event(pid, name, message):
            return json.dumps(dict(processID=pid, processImagePath="/Applications/" + name,
                                   subsystem="com.apple.corespotlight", eventMessage=message))

        submit = "Submitting donation: <private> (3316601 bytes with 0 enqueued)"
        events = [event(42, "Microsoft Word", submit),
                  event(42, "Microsoft Word", "### " + spotlight.ERROR),
                  event(42, "Microsoft Word", submit),
                  event(43, "Some App", spotlight.ERROR),
                  event(44, "Some App", "Submitting donation: <private>"),
                  '{"count":5,"finished":1}']
        self.assertEqual(spotlight.summarize(events), {
            (42, "Microsoft Word"): [1, 2, 6633202],
            (43, "Some App"): [1, 0, 0],
            (44, "Some App"): [0, 1, 0],
        })

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.cache = root / "spotlightindexer"
        self.cache.mkdir()
        self.index = self.cache / "AggregatedMRUSpotlightIndexedData.json"
        self.index.write_bytes(b"[]")
        self.backup = root / "spotlightindexer.idroid-backup"
        if sys.platform != "darwin":
            mocked = patch.object(spotlight, "swap", exchange)
            mocked.start()
            self.addCleanup(mocked.stop)

    @patch.object(spotlight, "change_cache")
    def test_running_app_and_enabled_service(self, change_cache):
        with patch.object(subprocess, "check_output", return_value="/Apps/Microsoft Word\n"):
            with self.assertRaisesRegex(RuntimeError, "quit Microsoft Word"):
                spotlight.change("Word", False)
        with patch.object(subprocess, "check_output", return_value="/Apps/Other"), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, "Indexing enabled.")):
            with self.assertRaisesRegex(RuntimeError, "Spotlight server"):
                spotlight.change("Word", False)
            spotlight.change("PowerPoint", True)
        change_cache.assert_called_once()
        path, restore = change_cache.call_args[0]
        self.assertTrue(restore)
        self.assertIn("com.microsoft.Powerpoint", path.parts)

    def test_pause_restore(self):
        spotlight.change_cache(self.cache, False)
        self.assertEqual(self.cache.read_bytes(), spotlight.MARKER)
        self.assertEqual((self.backup / self.index.name).read_bytes(), b"[]")
        with self.assertRaises(RuntimeError):
            spotlight.change_cache(self.cache, False)
        spotlight.change_cache(self.cache, True)
        self.assertEqual(self.index.read_bytes(), b"[]")
        self.assertFalse(self.backup.exists())

    def test_existing_backup(self):
        self.backup.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            spotlight.change_cache(self.cache, False)
        self.assertEqual(self.backup.read_bytes(), b"keep")
        self.assertTrue(self.index.exists())

    def test_missing_tracker(self):
        self.index.unlink()
        with self.assertRaises(RuntimeError):
            spotlight.change_cache(self.cache, False)
        self.assertFalse(self.backup.exists())

    def test_symlink(self):
        real = self.cache.with_name("other")
        self.cache.rename(real)
        self.cache.symlink_to(real)
        with self.assertRaises(RuntimeError):
            spotlight.change_cache(self.cache, False)
        self.assertTrue(self.cache.is_symlink())

    def test_changed_marker(self):
        spotlight.change_cache(self.cache, False)
        self.cache.write_bytes(b"keep")
        with self.assertRaises(RuntimeError):
            spotlight.change_cache(self.cache, True)
        self.assertEqual(self.cache.read_bytes(), b"keep")
        self.assertTrue(self.backup.is_dir())

    def test_swap_error(self):
        with patch.object(spotlight, "swap", side_effect=OSError):
            with self.assertRaises(OSError):
                spotlight.change_cache(self.cache, False)
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.index.read_bytes(), b"[]")


if __name__ == "__main__":
    unittest.main()
