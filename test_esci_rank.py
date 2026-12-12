from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from esci_rank import FEATURE_COUNT, eligible, features, ranker_for, supported


class ESCIRankTests(TestCase):
    def test_ineligible_model_and_non_japanese_queries(self):
        for query, legacy in (("Sony MDR-7506 ヘッドホン", False), ("denim jacket", False),
                              ("本", False), ("エレキベース", True)):
            with self.subTest(query=query):
                self.assertFalse(eligible(query, legacy))
        self.assertTrue(eligible("デニムジャケット", False))

    def test_diagnostic_label_does_not_match_the_end_of_unrelated_words(self):
        self.assertFalse(supported("横断検証標本", None))
        self.assertTrue(supported("星空観察 参考書", None))
        self.assertFalse(supported("星空観察 参考書", "home"))

    def test_unavailable_or_bad_model_preserves_ties(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.json"
            path.write_text('{"feature_version":1,"classes":["C","E","I","S"]}')
            for value in ("", str(path), str(path.with_suffix(".missing"))):
                with patch.dict("os.environ", {"WAN_ESCI_RANK_MODEL": value}):
                    self.assertEqual(ranker_for("デニムジャケット", False)("デニムジャケット"), 0)

    def test_features_follow_app_search_normalization(self):
        self.assertEqual(len(features("カメラ", "カメラ")), FEATURE_COUNT)
        self.assertEqual(features("ＳＯＮＹ ＭＤＲ－７５０６", "ヘッドホン"),
                         features("sony mdr 7506", "ヘッドホン"))
