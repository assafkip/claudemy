import unittest


class NegativeSelfTest(unittest.TestCase):
    def test_must_fail(self):
        self.assertEqual(1, 2, "ASK-6800 negative self-test: required check must go red")
