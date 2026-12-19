import os
import unittest
from unittest.mock import Mock, patch

from scraper import TwitterScraper


class TwitterScraperTests(unittest.TestCase):
    def setUp(self):
        self.status = []
        self.scraper = TwitterScraper(self.status.append)
        self.scraper.session.get = self.get = Mock()
        self.addCleanup(self.scraper.session.close)

    @patch.dict(os.environ, {'BLIPBIRD_API_KEY': ' new ', 'TWITTER_API_IO_KEY': 'old'})
    @patch('scraper._load_scraper_config', side_effect=AssertionError)
    def test_paid_search_uses_separate_host_and_local_limit(self, _):
        self.get.return_value.json.return_value = {
            'tweets': [{'id': str(i), 'author': {'userName': 'demo'}, 'text': 'topic'}
                       for i in (1, 2)],
            'has_next_page': True, 'next_cursor': 'unused',
        }
        rows = self.scraper.scrape('berita', 'Jakarta', 1)
        self.assertEqual([row['url'] for row in rows], ['https://x.com/demo/status/1'])
        self.get.assert_called_once()
        url, = self.get.call_args.args
        opts = self.get.call_args.kwargs
        self.assertEqual(url, 'https://api.blipbird.com/twitter/tweet/advanced_search')
        self.assertEqual(opts['headers']['X-API-Key'], 'new')
        self.assertFalse(opts['allow_redirects'])
        self.assertEqual(opts['params'], {'query': 'berita Jakarta', 'queryType': 'Latest'})

    @patch.dict(os.environ, {'BLIPBIRD_API_KEY': ' ', 'TWITTER_API_IO_KEY': 'fallback'})
    @patch('scraper._load_scraper_config', return_value={'api_keys': {'twitter_api_io': 'old'}})
    def test_legacy_config_wins_over_legacy_env(self, _):
        self.get.return_value.json.return_value = {'tweets': []}
        self.scraper.scrape('berita')
        self.assertIn('api.twitterapi.io/', self.get.call_args.args[0])
        self.assertEqual(self.get.call_args.kwargs['headers']['X-API-Key'], 'old')

    @patch.dict(os.environ, {'BLIPBIRD_API_KEY': 'fake'})
    def test_error_is_not_reported_as_zero_matches(self):
        self.get.return_value.json.return_value = {'status': 'error', 'tweets': []}
        self.assertEqual(self.scraper.scrape('berita'), [])
        self.assertIn('tidak valid', self.status[-1])
        self.get.assert_called_once()
