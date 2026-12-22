import json
import unittest

from app.core.cache import Cache
from app.core.http import HttpClient, HttpError, RawResponse, TransportError


class FakeTransport:
    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def send(self, method, url, params, headers, timeout):
        self.calls.append((method, url, params, headers, timeout))
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        pass


def ok(text="{}"):
    return RawResponse(200, {}, text)


def status(code, **headers):
    return RawResponse(code, headers, "")


class Clock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s

    def __call__(self):
        return self.now


def client(*script, **kw):
    clock = Clock()
    t = FakeTransport(*script)
    kw.setdefault("intervals", {})
    c = HttpClient(transport=t, sleep=clock.sleep, clock=clock, **kw)
    return c, t, clock


class HttpClientTest(unittest.TestCase):
    def test_success_and_user_agent(self):
        c, t, _ = client(ok('{"a": 1}'))
        self.assertEqual(c.get_json("https://x.test/a"), {"a": 1})
        self.assertIn("Utabako/", t.calls[0][3]["User-Agent"])

    def test_retries_503_then_succeeds_with_exponential_backoff(self):
        c, t, clock = client(status(503), status(503), ok("hi"), backoff=1.0)
        self.assertEqual(c.get_text("https://x.test"), "hi")
        self.assertEqual(len(t.calls), 3)
        self.assertEqual(clock.sleeps, [1.0, 2.0])

    def test_gives_up_after_retries(self):
        c, t, _ = client(status(500), retries=2)
        with self.assertRaises(HttpError) as cm:
            c.get("https://x.test")
        self.assertEqual(cm.exception.status, 500)
        self.assertEqual(len(t.calls), 3)

    def test_404_is_not_retried(self):
        c, t, _ = client(status(404))
        with self.assertRaises(HttpError) as cm:
            c.get("https://x.test")
        self.assertEqual(cm.exception.status, 404)
        self.assertEqual(len(t.calls), 1)

    def test_none_on_404(self):
        c, _, _ = client(status(404))
        self.assertIsNone(c.get_json("https://x.test", none_on_404=True))

    def test_retry_after_header_is_honoured_and_capped(self):
        c, _, clock = client(status(429, **{"retry-after": "7"}), ok(), backoff=0.1)
        c.get("https://x.test")
        self.assertEqual(clock.sleeps, [7.0])
        c2, _, clock2 = client(status(429, **{"Retry-After": "999"}), ok(), max_wait=30)
        c2.get("https://x.test")
        self.assertEqual(clock2.sleeps, [30])

    def test_transport_errors_are_retried_then_reported(self):
        c, t, _ = client(TransportError("timeout"), ok("fine"))
        self.assertEqual(c.get_text("https://x.test"), "fine")
        c2, _, _ = client(TransportError("down"), retries=1)
        with self.assertRaises(HttpError) as cm:
            c2.get("https://x.test")
        self.assertEqual(cm.exception.status, 0)

    def test_invalid_json_raises_http_error(self):
        c, _, _ = client(ok("<html>"))
        with self.assertRaises(HttpError):
            c.get_json("https://x.test")

    def test_cache_hit_skips_network(self):
        cache = Cache(":memory:")
        c, t, _ = client(ok('{"n": 1}'), cache=cache)
        first = c.get("https://x.test/a", params={"q": "千本桜"}, ttl=60)
        second = c.get("https://x.test/a", params={"q": "千本桜"}, ttl=60)
        self.assertFalse(first.from_cache)
        self.assertTrue(second.from_cache)
        self.assertEqual(second.json(), {"n": 1})
        self.assertEqual(len(t.calls), 1)

    def test_different_params_are_different_cache_entries(self):
        c, t, _ = client(ok("{}"), cache=Cache(":memory:"))
        c.get("https://x.test/a", params={"q": "a"}, ttl=60)
        c.get("https://x.test/a", params={"q": "b"}, ttl=60)
        self.assertEqual(len(t.calls), 2)

    def test_no_ttl_means_no_caching(self):
        c, t, _ = client(ok(), cache=Cache(":memory:"))
        c.get("https://x.test")
        c.get("https://x.test")
        self.assertEqual(len(t.calls), 2)

    def test_errors_are_never_cached(self):
        cache = Cache(":memory:")
        c, t, _ = client(status(404), ok("later"), cache=cache)
        with self.assertRaises(HttpError):
            c.get("https://x.test", ttl=60)
        self.assertEqual(c.get_text("https://x.test", ttl=60), "later")

    def test_per_host_rate_limit(self):
        c, _, clock = client(ok(), intervals={"x.test": 1.0})
        c.get("https://x.test/1")
        c.get("https://x.test/2")
        c.get("https://other.test/3")
        self.assertEqual(clock.sleeps, [1.0])

    def test_defaults_come_from_settings(self):
        from app.core.settings import Settings

        c = HttpClient.from_settings(Settings(http_timeout=9, http_retries=1), transport=FakeTransport(ok()))
        self.assertEqual((c.timeout, c.retries), (9, 1))


if __name__ == "__main__":
    unittest.main()
