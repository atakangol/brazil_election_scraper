import sqlite3
import zipfile
import unittest
from pathlib import Path

from tse_scraper.pack import PackError, prepare_transfer_inputs, zip_data_dir
from tests.test_multinode import _TmpDirCase


class PackTest(_TmpDirCase):
    def test_zip_folds_the_database_and_skips_the_shm(self):
        data = self.tmp / "data_r2_shard0of3"
        db_path = data / "archive.sqlite3"
        db_path.parent.mkdir(parents=True)
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES ('node_id', 'A')")
        conn.commit()
        conn.close()
        (data / "archive.sqlite3-shm").write_bytes(b"shm")
        ballot = data / "raw" / "bu" / "ac" / "a-bu.dat"
        ballot.parent.mkdir(parents=True)
        ballot.write_bytes(b"\x00\x01ballot")
        (data / "raw" / "ea18" / "ac").mkdir(parents=True)
        (data / "raw" / "ea18" / "ac" / "0065.json").write_text("{}", encoding="utf-8")

        lines: list[str] = []
        dest = zip_data_dir(data, emit=lines.append)

        self.assertEqual(dest, self.tmp / "data_r2_shard0of3.zip")
        ready = [line for line in lines if line.startswith("Zip ready:")]
        self.assertEqual(ready, [f"Zip ready: {dest.resolve()} ({dest.stat().st_size / 1024**3:.1f} GB)"])
        with zipfile.ZipFile(dest) as archive:
            names = set(archive.namelist())
            self.assertIn("data_r2_shard0of3/archive.sqlite3", names)
            self.assertIn("data_r2_shard0of3/raw/ea18/ac/0065.json", names)
            self.assertIn("data_r2_shard0of3/raw/bu/ac/a-bu.dat", names)
            self.assertFalse(any(name.endswith("-shm") for name in names))
            self.assertFalse(any(name.endswith("-wal") for name in names))
            stored = archive.getinfo("data_r2_shard0of3/raw/bu/ac/a-bu.dat")
            self.assertEqual(stored.compress_type, zipfile.ZIP_STORED)
            compressed = archive.getinfo("data_r2_shard0of3/raw/ea18/ac/0065.json")
            self.assertEqual(compressed.compress_type, zipfile.ZIP_DEFLATED)
            raw_db = archive.read("data_r2_shard0of3/archive.sqlite3")

        extracted = self.tmp / "unpacked.sqlite3"
        extracted.write_bytes(raw_db)
        check = sqlite3.connect(extracted)
        try:
            self.assertEqual(
                check.execute("SELECT value FROM meta WHERE key='node_id'").fetchone()[0],
                "A",
            )
        finally:
            check.close()

        again = zip_data_dir(data, emit=lines.append)
        with zipfile.ZipFile(again) as archive:
            self.assertIn("data_r2_shard0of3/archive.sqlite3", archive.namelist())
        self.assertFalse((self.tmp / "data_r2_shard0of3.zip.partial").exists())

    def test_a_zip_opens_into_one_folder_and_an_existing_folder_stays(self):
        data = self.tmp / "data_r2_shard0of3"
        db_path = data / "archive.sqlite3"
        db_path.parent.mkdir(parents=True)
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES ('node_id', 'A')")
        conn.commit()
        conn.close()
        (data / "raw" / "ea16").mkdir(parents=True)
        (data / "raw" / "ea16" / "ac.json").write_text("{}", encoding="utf-8")
        zip_data_dir(data, emit=lambda _line: None)

        inbox = self.tmp / "inbox"
        inbox.mkdir()
        shipped = inbox / "data_r2_shard0of3.zip"
        shipped.write_bytes((self.tmp / "data_r2_shard0of3.zip").read_bytes())
        opened = Path(prepare_transfer_inputs([str(shipped)], emit=lambda _line: None)[0])
        self.assertEqual(opened, inbox / "data_r2_shard0of3")
        self.assertTrue((opened / "archive.sqlite3").is_file())
        self.assertTrue((opened / "raw" / "ea16" / "ac.json").is_file())

        marker = opened / "raw" / "ea16" / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        again = Path(prepare_transfer_inputs([str(shipped)], emit=lambda _line: None)[0])
        self.assertEqual(again, opened)
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_zip_entry_that_escapes_is_refused(self):
        bad = self.tmp / "bad.zip"
        with zipfile.ZipFile(bad, "w") as archive:
            archive.writestr("data_r2/archive.sqlite3", b"sqlite")
            archive.writestr("../outside.txt", "nope")
        with self.assertRaises(PackError):
            prepare_transfer_inputs([str(bad)], emit=lambda _line: None)
        self.assertFalse((self.tmp.parent / "outside.txt").exists())

    def test_empty_folder_is_refused(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        with self.assertRaises(PackError):
            zip_data_dir(empty, emit=lambda _line: None)


if __name__ == "__main__":
    unittest.main()
