import unittest

from tools.m0.caption_score import score


class Score(unittest.TestCase):
    def test_edits(self):
        self.assertEqual(score("A B C D E F", "A B B C D X F"), dict(
            reference=6, hypothesis=7, matches=5, substitutions=1, insertions=1, deletions=0, wer=2/6))

    def test_no_dedup_and_no_cap(self):
        self.assertEqual(score("hello", "Hello, hello! hello")["wer"], 2)
        self.assertEqual(score("I’m up.", "i'M UP")["wer"], 0)
        self.assertEqual(score("a b c", "")["deletions"], 3)
        with self.assertRaises(ValueError):
            score("", "extra")

    def test_missing_tail(self):
        self.assertEqual(score("Look down and keep speaking", "look down")["deletions"], 3)
