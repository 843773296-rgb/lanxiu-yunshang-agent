"""发布、回滚所见修订条件。无需数据库或网络。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "api" / "app"))
from release import 环境修订相符


class BindingRevisionTest(unittest.TestCase):
    def test_empty_slot_is_a_precondition(self):
        for expected in (0, "0"):
            self.assertTrue(环境修订相符(expected, None))
            self.assertFalse(环境修订相符(expected, {"revision": 1}))
            self.assertFalse(环境修订相符(expected, {"revision": 0}))

    def test_snapshot_does_not_survive_a_change_or_removal(self):
        for expected in (7, "7"):
            self.assertTrue(环境修订相符(expected, {"revision": 7, "id": "a"}, "a"))
            self.assertFalse(环境修订相符(expected, {"revision": 7, "id": "b"}, "a"))
            self.assertFalse(环境修订相符(expected, {"revision": 7, "id": "a"}))
            self.assertFalse(环境修订相符(expected, {"revision": 8, "id": "a"}, "a"))
            self.assertFalse(环境修订相符(expected, {"revision": 8}))
            self.assertFalse(环境修订相符(expected, None))
            self.assertFalse(环境修订相符(expected, {"revision": None}))

    def test_bad_input_is_not_a_wildcard(self):
        for expected in (False, True, -1, 1.0, "01", "", "*", [], {}):
            self.assertFalse(环境修订相符(expected, None))
            self.assertFalse(环境修订相符(expected, {"revision": 1}))

    def test_legacy_omission_cannot_overwrite(self):
        self.assertFalse(环境修订相符(None, None))
        self.assertFalse(环境修订相符(None, {"revision": 2}))


if __name__ == "__main__":
    unittest.main()
