import datetime as dt
import json
import os
import traceback
import unittest
from unittest import mock

import requests

from tracker import google


QUERY = '"Yoshua Bengio" site:arxiv.org'
LINK = 'https://arxiv.org/abs/2612.04113'
SECRET = 'unit-test-not-a-key'


def response(payload=None, status=200, **headers):
    result = requests.Response()
    result.status_code = status
    result.headers.update(headers)
    result._content = json.dumps(payload).encode()
    return result


class GoogleSearchTests(unittest.TestCase):
    def setUp(self):
        keys = mock.patch.dict(os.environ, {'SERPAPI_API_KEY': SECRET, 'SEARCHAPI_API_KEY': SECRET})
        keys.start()
        self.addCleanup(keys.stop)
        self.sleep = self.enter_patch(google.time, 'sleep')

    def enter_patch(self, obj, attr, **kwargs):
        patcher = mock.patch.object(obj, attr, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def client(self, name, sequence, budget=20, retries=2):
        api = google.GoogleSearch(name, budget, retries)
        request = self.enter_patch(api._session, 'request', side_effect=sequence)
        return api, request

    def test_serpapi_follows_actual_offset_on_fixed_endpoint(self):
        api, request = self.client('serpapi', [response({
            'organic_results': [{'link': LINK, 'title': 'Paper', 'date': '9 hours ago'}],
            'top_stories': [{'link': 'https://news.example/'}],
            'ai_overview': {'text_blocks': [{'snippet': 'unverified'}]},
            'serpapi_pagination': {'next': 'https://untrusted.example/?q=changed&start=7'},
        }), response({'organic_results': []})])
        first = api.search(QUERY, api.first_cursor)
        self.assertEqual(first.results, [{'link': LINK, 'title': 'Paper', 'date': '9 hours ago'}])
        self.assertEqual(first.next_cursor, 7)
        second = api.search(QUERY, first.next_cursor)
        self.assertIsNone(second.next_cursor)
        self.assertEqual(second.results, [])
        for call, offset in zip(request.call_args_list, [0, 7]):
            self.assertEqual(call.args, ('GET', 'https://serpapi.com/search.json'))
            self.assertEqual(call.kwargs['params'], dict(engine='google', q=QUERY, start=offset,
                                                         api_key=SECRET, tbs='qdr:d'))
            self.assertFalse(call.kwargs['allow_redirects'])
        self.assertEqual(api.calls, 2)

    def test_searchapi_uses_pages_and_bearer_only(self):
        api, request = self.client('searchapi', [response({
            'organic_results': [{'link': LINK}], 'pagination': {'current': 1, 'next': 'https://google.com/?start=10'},
        }), response({'search_metadata': {'status': 'Success'}, 'ai_overview': {'irrelevant': True}})])
        first = api.search(QUERY, api.first_cursor)
        self.assertEqual(first.next_cursor, 2)
        self.assertEqual(api.search(QUERY, first.next_cursor).results, [])
        self.assertEqual(api._session.headers['Authorization'], f'Bearer {SECRET}')
        for call, page in zip(request.call_args_list, [1, 2]):
            self.assertEqual(call.args, ('GET', 'https://www.searchapi.io/api/v1/search'))
            self.assertEqual(call.kwargs['params'], dict(engine='google', q=QUERY, page=page, time_period='last_day'))

    def test_serpapi_successful_fully_empty_with_error(self):
        api, _ = self.client('serpapi', [response({
            'search_metadata': {'status': 'Success'},
            'search_information': {'organic_results_state': 'Fully empty'},
            'error': "Google hasn't returned any results for this query.",
        })])
        self.assertEqual(api.search(QUERY, 0), google.SearchPage([], None))

    def test_serpapi_non_advancing_cursor_is_api_error(self):
        api, _ = self.client('serpapi', [response({'organic_results': [], 'serpapi_pagination': {'next': '?start=0'}})])
        with self.assertRaises(google.SearchError):
            api.search(QUERY, 0)

    def test_unrecognized_response_and_provider_failures_stay_open(self):
        for payload in ({}, {'error': SECRET}, {'search_metadata': {'status': 'Processing'}}, {'organic_results': 'bad'}):
            with self.subTest(payload=payload):
                api, _ = self.client('serpapi', [response(payload)])
                with self.assertRaises(google.SearchError) as caught:
                    api.search(QUERY, 0)
                self.assertNotIn(SECRET, str(caught.exception))

    def test_historical_dates(self):
        for name, filters in [('serpapi', {'tbs': 'cdr:1,cd_min:12/01/2026,cd_max:12/15/2026'}),
                              ('searchapi', {'time_period_min': '12/01/2026', 'time_period_max': '12/15/2026'})]:
            with self.subTest(provider=name):
                api, request = self.client(name, [response({'organic_results': []})])
                api.search(QUERY, api.first_cursor, start_date=dt.date(2026, 12, 1), end_date=dt.date(2026, 12, 15))
                params = request.call_args.kwargs['params']
                self.assertTrue(filters.items() <= params.items())
                self.assertNotIn('time_period', params)
                self.assertNotIn('verbatim', params)

    def test_retries_obey_retry_after_backoff_and_budget(self):
        for name in ('serpapi', 'searchapi'):
            with self.subTest(provider=name):
                api, request = self.client(name, [response(status=429, **{'Retry-After': '8'}),
                                                  requests.Timeout(SECRET), response({'organic_results': []})], budget=3)
                self.assertEqual(api.search(QUERY, api.first_cursor).results, [])
                self.assertEqual(self.sleep.call_args_list, [mock.call(8), mock.call(2)])
                self.sleep.reset_mock()
                with self.assertRaises(google.BudgetExhausted):
                    api.search(QUERY, api.first_cursor)
                self.assertEqual(api.calls, request.call_count)
                self.assertEqual(api.calls, 3)

    def test_timeout_limit_and_secret_redaction(self):
        api, request = self.client('serpapi', [requests.Timeout('https://serpapi.com/?api_key=' + SECRET)] * 2, retries=1)
        try:
            api.search(QUERY, 0)
        except google.SearchError:
            self.assertNotIn(SECRET, traceback.format_exc())
        else:
            self.fail('expected a retryable page failure')
        self.assertEqual(request.call_count, 2)

    def test_rate_limit_with_long_retry_after_and_invalid_credentials_pause(self):
        for status in (429, 403, 401):
            with self.subTest(status=status):
                api, _ = self.client('searchapi', [response(status=status, **{'Retry-After': '3600'})])
                with self.assertRaises(google.ProviderPaused):
                    api.search(QUERY, 1)
                self.assertEqual(api.calls, 1)
                self.sleep.assert_not_called()

    def test_selected_provider_never_uses_alternate_secret(self):
        with mock.patch.dict(os.environ, {'SERPAPI_API_KEY': ''}):
            api, request = self.client('serpapi', [])
            with self.assertRaisesRegex(google.ProviderPaused, 'SERPAPI_API_KEY'):
                api.search(QUERY, 0)
            request.assert_not_called()
            self.assertEqual(api.calls, 0)

    def test_searchapi_resolves_only_tokens_and_polls_pending_rows(self):
        wrapper = 'https://www.google.com/goto?url=encrypted'
        api, request = self.client('searchapi', [response({'organic_results': [
            {'link': LINK}, {'link': wrapper, 'link_token': 'a'}, {'link': wrapper, 'link_token': 'b'},
            {'link': wrapper, 'link_token': 'c'}, {'link': wrapper},
        ]}), response({'results': [{'link': 'https://example.org/a'}, {'link_token': 'b'},
                                   {'link_token': 'c', 'error': 'cannot resolve'}], 'retry_after': 3}),
            response({'results': [{'link': 'https://example.org/b'}]})])
        page = api.search(QUERY, 1)
        self.assertIsNone(page.page_error)
        rows = page.results
        self.assertEqual([row.get('link') for row in rows], [LINK, 'https://example.org/a', 'https://example.org/b', wrapper, wrapper])
        self.assertEqual(rows[1]['original_link'], wrapper)
        self.assertTrue(all('resolution_error' in row for row in rows[3:]))
        self.assertTrue(all('link_token' not in row for row in rows))
        self.assertEqual(api.calls, 3)
        self.sleep.assert_called_once_with(3)
        for call, tokens in zip(request.call_args_list[1:], [('a', 'b', 'c'), ('b',)]):
            self.assertEqual(call.args, ('POST', 'https://www.searchapi.io/api/v1/search'))
            self.assertEqual(call.kwargs['json'], {'engine': 'google_resolve', 'results': [{'link_token': t} for t in tokens]})

    def test_redirect_budget_preserves_direct_and_unresolved_results(self):
        wrapper = 'https://www.google.com/goto?url=encrypted'
        api, request = self.client('searchapi', [response({'organic_results': [
            {'link': LINK}, {'link': wrapper, 'link_token': 'a'},
        ]})], budget=1)
        page = api.search(QUERY, 1)
        self.assertIsInstance(page.page_error, google.BudgetExhausted)
        rows = page.results
        self.assertEqual(rows[0], {'link': LINK})
        self.assertIn('Budget', rows[1]['resolution_error'])
        request.assert_called_once()

    def test_temporary_resolve_failures_expose_page_error_and_preserve_rows(self):
        wrapper = 'https://www.google.com/goto?url=encrypted'
        page_response = response({'organic_results': [{'link': LINK}, {'link': wrapper, 'link_token': 'a'}]})
        for problem, error_type in [(requests.Timeout(SECRET), google.SearchError),
                                    (response(status=429), google.ProviderPaused),
                                    (response({'results': [{'link_token': 'a'}]}), google.SearchError),
                                    (response({'results': []}), google.SearchError)]:
            with self.subTest(error_type=error_type):
                api, _ = self.client('searchapi', [page_response, problem], retries=0)
                page = api.search(QUERY, 1)
                self.assertIs(type(page.page_error), error_type)
                self.assertEqual(page.results[0], {'link': LINK})
                self.assertIn('resolution_error', page.results[1])
                self.assertNotIn(SECRET, str(page.page_error))
