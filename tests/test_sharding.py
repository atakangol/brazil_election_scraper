import unittest

from tse_scraper.models import SectionKey
from tse_scraper.sharding import (
    ShardFilter,
    parse_shard_spec,
    section_key,
    shard_label,
    shard_of,
)

# Fixed vectors: if any of these change, nodes running different code versions
# would disagree about who owns a section.
VECTORS = [
    # (key, crc32, shard N=2, shard N=3)
    ("sp-71072-0001-0123", 2162981121, 1, 0),
    ("ac-01392-0001-0710", 2516796002, 0, 2),
    ("zz-29539-0001-0001", 2867820729, 1, 0),
    ("rj-60011-0004-0567", 741165257, 1, 2),
    ("mg-41238-0012-0300", 2557603875, 1, 0),
]


class SectionKeyTest(unittest.TestCase):
    def test_normalizes_case_and_padding(self):
        self.assertEqual(section_key("SP", "71072", "1", "123"), "sp-71072-0001-0123")
        self.assertEqual(section_key("sp", 71072, 1, 123), "sp-71072-0001-0123")
        self.assertEqual(section_key(" Ac ", "1392", "0001", "0710"), "ac-01392-0001-0710")


class ShardOfTest(unittest.TestCase):
    def test_fixed_vectors(self):
        import zlib

        for key, crc, s2, s3 in VECTORS:
            with self.subTest(key=key):
                self.assertEqual(zlib.crc32(key.encode()), crc)
                self.assertEqual(shard_of(key, 2), s2)
                self.assertEqual(shard_of(key, 3), s3)
                self.assertEqual(shard_of(key, 1), 0)

    def test_rejects_bad_n(self):
        with self.assertRaises(ValueError):
            shard_of("sp-71072-0001-0123", 0)

    def test_filter_matches_shard_of(self):
        key = SectionKey("SP", "71072", "0001", "0123")
        self.assertTrue(ShardFilter(frozenset({0}), 3).owns(key))
        self.assertFalse(ShardFilter(frozenset({1, 2}), 3).owns(key))
        self.assertTrue(ShardFilter().owns(key))


class ParseShardSpecTest(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_shard_spec("0/1"), ({0}, 1))
        self.assertEqual(parse_shard_spec("1/3"), ({1}, 3))
        self.assertEqual(parse_shard_spec("0,2/3"), ({0, 2}, 3))
        self.assertEqual(parse_shard_spec(" 2, 0 / 3 "), ({0, 2}, 3))

    def test_invalid(self):
        for spec in ["", "3", "3/3", "0,3/3", "-1/3", "a/3", "0/0", "/3", "0/1/2", "1/x"]:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                parse_shard_spec(spec)

    def test_label(self):
        self.assertEqual(shard_label({0}, 3), "0of3")
        self.assertEqual(shard_label({2, 0}, 3), "0_2of3")


if __name__ == "__main__":
    unittest.main()
