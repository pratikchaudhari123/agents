import unittest

from btc_candle_intelligence import detect


class CandleDetectionTests(unittest.TestCase):
    def test_twenty_flat_minute_candles_have_no_patterns(self):
        candles = [
            dict(timestamp=i * 60, open=100, high=100, low=100, close=100, volume=0)
            for i in range(20)
        ]

        result = detect(candles)

        self.assertEqual(result["candles"], 20)
        self.assertEqual(result["events"], [])
