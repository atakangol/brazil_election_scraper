"""Shard assignment and poll staggering."""

from __future__ import annotations

import unittest

from rik_scraper.sharding import (
    ShardFilter, default_data_dir_name, next_slot, parse_shard_spec, phase_offset, shard_label, shard_of, station_key,
)


class ShardingTest(unittest.TestCase):
    def test_station_key_is_normalised(self):
        self.assertEqual(station_key(" 70092 ", "1 "), "70092/1")

    def test_shard_of_is_stable_crc32(self):
        # crc32 values are fixed; hash() would change between processes.
        self.assertEqual(shard_of("70092/1", 3), shard_of("70092/1", 3))
        self.assertIn(shard_of("70092/1", 6), range(6))
        with self.assertRaises(ValueError):
            shard_of("x", 0)

    def test_parse_shard_spec(self):
        self.assertEqual(parse_shard_spec("1/3"), ({1}, 3))
        self.assertEqual(parse_shard_spec("0,2/3"), ({0, 2}, 3))
        for bad in ("3/3", "1", "a/3", "/3", "0/0", "-1/3"):
            with self.assertRaises(ValueError, msg=bad):
                parse_shard_spec(bad)

    def test_shards_partition_8400_stations(self):
        keys = [station_key(70000 + m, b) for m in range(200) for b in range(1, 43)]
        for n in (1, 2, 3, 6):
            owners = [[ShardFilter(frozenset({k}), n).owns_key(key) for k in range(n)] for key in keys]
            self.assertTrue(all(sum(o) == 1 for o in owners), n)
            if n > 1:
                sizes = [sum(o[k] for o in owners) for k in range(n)]
                self.assertLess(max(sizes) - min(sizes), len(keys) * 0.05)

    def test_folder_names_match_brazil(self):
        self.assertEqual(default_data_dir_name(1, {0}, 1), "data_r1")
        self.assertEqual(default_data_dir_name(2, {0}, 6), "data_r2_shard0of6")
        self.assertEqual(shard_label({0, 2}, 3), "0_2of3")

    def test_phase_offsets_interleave(self):
        self.assertEqual([phase_offset({k}, 3, 30.0) for k in range(3)], [0.0, 10.0, 20.0])
        self.assertEqual(phase_offset({0}, 1, 30.0), 0.0)
        slots = sorted(next_slot(1000.0 + k * 0.0, 30.0, phase_offset({k}, 3, 30.0)) for k in range(3))
        gaps = {round(b - a, 6) for a, b in zip(slots, slots[1:])}
        self.assertEqual(gaps, {10.0})

    def test_next_slot(self):
        self.assertEqual(next_slot(1000.0, 30.0, 10.0), 1000.0)   # 1000 = 10 + 33*30
        self.assertEqual(next_slot(1000.5, 30.0, 10.0), 1030.0)
        self.assertEqual(next_slot(999.0, 30.0, 0.0), 1020.0)


if __name__ == "__main__":
    unittest.main()
