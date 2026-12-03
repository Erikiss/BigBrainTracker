import datetime as dt
import unittest
from email.utils import format_datetime
from unittest import mock

import requests

from tracker import http


class RetryAfterTests(unittest.TestCase):
    def test_numeric_header_never_shortens_exponential_backoff(self):
        for header, expected in (("", 4), ("invalid", 4), ("1", 4), ("30", 30)):
            with self.subTest(header=header):
                response = requests.Response()
                response.headers["Retry-After"] = header
                self.assertEqual(http.retry_delay(response, attempt=2, backoff=1), expected)

    def test_http_date_converted_from_current_utc_time(self):
        response = requests.Response()
        now = dt.datetime(2026, 12, 3, 5, 30, tzinfo=dt.timezone.utc)
        retry_at = now + dt.timedelta(seconds=80)
        response.headers["Retry-After"] = format_datetime(retry_at, usegmt=True)
        with mock.patch.object(http.dt, "datetime", wraps=dt.datetime) as clock:
            clock.now.return_value = now
            self.assertEqual(http.retry_delay(response, attempt=1, backoff=1), 80)


if __name__ == "__main__":
    unittest.main()
