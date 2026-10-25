import unittest

from tse_scraper.http import AdaptiveLimiter, _parse_retry_after


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class AdaptiveLimiterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.lim = AdaptiveLimiter(60.0, clock=self.clock)

    def test_starts_at_target_and_caps_at_98(self):
        self.assertEqual(self.lim.rate, 60.0)
        self.assertEqual(AdaptiveLimiter(150.0, clock=self.clock).rate, 98.0)

    def test_halves_with_cooldown_and_floor(self):
        self.lim.on_throttle()
        self.assertEqual(self.lim.rate, 30.0)
        # Burst of errors within the cooldown: only one halving.
        self.lim.on_throttle()
        self.lim.on_throttle()
        self.assertEqual(self.lim.rate, 30.0)
        for _ in range(10):
            self.clock.t += 2.1
            self.lim.on_throttle()
        self.assertEqual(self.lim.rate, 5.0)
        self.assertEqual(self.lim.bucket.rate, 5.0)
        self.assertLessEqual(self.lim.bucket.capacity, 5.0)

    def test_recovers_two_per_clean_window_up_to_target(self):
        self.lim.on_throttle()
        self.assertEqual(self.lim.rate, 30.0)
        self.clock.t += 29.0
        self.lim.tick()
        self.assertEqual(self.lim.rate, 30.0)
        self.clock.t += 1.0
        self.lim.tick()
        self.assertEqual(self.lim.rate, 32.0)
        # An error resets the window and halves again.
        self.clock.t += 10.0
        self.lim.on_throttle()
        self.assertEqual(self.lim.rate, 16.0)
        self.clock.t += 29.0
        self.lim.tick()
        self.assertEqual(self.lim.rate, 16.0)
        for _ in range(100):
            self.clock.t += 30.0
            self.lim.tick()
        self.assertEqual(self.lim.rate, 60.0)

    def test_retry_after_pauses(self):
        self.lim.on_throttle(retry_after=7.0)
        self.assertAlmostEqual(self.lim.pause_until, self.clock.t + 7.0)
        self.lim.on_throttle(retry_after=10_000.0)
        self.assertAlmostEqual(self.lim.pause_until, self.clock.t + 120.0)

    def test_parse_retry_after(self):
        self.assertEqual(_parse_retry_after("5"), 5.0)
        self.assertIsNone(_parse_retry_after(None))
        self.assertIsNone(_parse_retry_after("soon"))
        self.assertEqual(_parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT"), 0.0)


class ClientStormTest(unittest.IsolatedAsyncioTestCase):
    async def test_429_storm_slows_down_and_reports_transient(self):
        import httpx

        from tse_scraper import http as http_mod

        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            if calls["n"] <= 7:
                return httpx.Response(429, headers={"Date": "Sun, 25 Oct 2026 21:00:00 GMT"})
            return httpx.Response(200, content=b"{}", headers={"Date": "Sun, 25 Oct 2026 21:00:01 GMT"})

        client = http_mod.RateLimitedClient(
            rate=60.0, user_agent="test", transport=httpx.MockTransport(handler)
        )
        old_cap = http_mod.BACKOFF_CAP_S
        http_mod.BACKOFF_CAP_S = 0.0
        try:
            client.limiter.decrease_cooldown_s = 0.0
            first = await client.get("https://example.invalid/a")
            self.assertTrue(first.transient)
            self.assertEqual(first.status, 429)
            self.assertIsNone(first.content)
            self.assertEqual(client.requests_total, 5)  # retries count against the limiter
            self.assertEqual(client.current_rate_limit, 5.0)
            second = await client.get("https://example.invalid/b")
            self.assertFalse(second.transient)
            self.assertEqual(second.status, 200)
            self.assertEqual(second.date_header, "Sun, 25 Oct 2026 21:00:01 GMT")
            self.assertEqual(client.requests_total, 8)
            self.assertIsNotNone(client.last_success_utc)
            self.assertEqual(client.errors_in_last(300), 7)
        finally:
            http_mod.BACKOFF_CAP_S = old_cap
            await client.aclose()

    async def test_404_is_not_retried(self):
        import httpx

        from tse_scraper.http import RateLimitedClient

        client = RateLimitedClient(
            rate=60.0,
            user_agent="test",
            transport=httpx.MockTransport(lambda r: httpx.Response(404)),
        )
        try:
            res = await client.get("https://example.invalid/missing")
            self.assertEqual(res.status, 404)
            self.assertFalse(res.transient)
            self.assertEqual(client.requests_total, 1)
        finally:
            await client.aclose()


if __name__ == "__main__":
    unittest.main()
