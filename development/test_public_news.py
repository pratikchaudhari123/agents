import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from research import _NEWS_MAX_BYTES, _PUBLIC_NEWS, _read_public_feed, public_news_snapshot


def rss(*rows):
    return ('<?xml version="1.0"?><rss version="2.0"><channel>' +
            ''.join('<item><title>{}</title><link>{}</link><pubDate>{}</pubDate></item>'.format(*r)
                    for r in rows) + '</channel></rss>').encode()


class OfficialNewsTest(unittest.TestCase):
    NOW = datetime(2026, 12, 5, 10, tzinfo=timezone.utc)

    def test_current_and_stale_evidence_are_distinguished(self):
        fed, rbi = (row[2] for row in _PUBLIC_NEWS[:2])
        fixtures = {
            fed: rss(('Stale statement', 'https://www.federalreserve.gov/old',
                      'Fri, 16 Oct 2026 10:00:00 GMT')),
            rbi: rss(
                ('Today', 'https://rbi.org.in/press/1', 'Sat, 05 Dec 2026 10:00:00 GMT'),
                ('Future', 'https://rbi.org.in/press/2', 'Sat, 05 Dec 2026 10:00:01 GMT'),
                ('Other site', 'https://example.com/3', 'Sat, 05 Dec 2026 09:00:00 GMT'),
                ('No timezone', 'https://rbi.org.in/press/4', 'Sat, 05 Dec 2026 09:00:00'),
                ('Duplicate', 'https://rbi.org.in/press/1', 'Fri, 04 Dec 2026 10:00:00 GMT'),
            ),
        }
        result = public_news_snapshot(now=self.NOW, fetch=lambda url: fixtures.get(url,rss()))
        self.assertEqual(result['status'], 'partial')
        self.assertEqual([row['status'] for row in result['sources']], ['stale', 'current', 'unavailable'])
        self.assertEqual(result['sources'][1]['items'], [
            {'title': 'Today', 'url': 'https://rbi.org.in/press/1',
             'published_at': '2026-12-05T10:00:00+00:00', 'status': 'current'}])

    def test_unavailable_never_invents_evidence(self):
        for fixture in (b'<html>not a feed</html>', b'x' * (_NEWS_MAX_BYTES + 1),
                        b'<!DOCTYPE rss><rss><channel/></rss>', rss()):
            with self.subTest(size=len(fixture)):
                out = public_news_snapshot(now=self.NOW, fetch=lambda _: fixture)
                self.assertEqual(out['status'], 'unavailable')
                self.assertTrue(all(not r['items'] and r['newest_published_at'] is None
                                    and r['reason'] for r in out['sources']))

    @patch('subprocess.run')
    def test_transport_only_accepts_fixed_feeds_and_caps_time(self, run):
        with self.assertRaises(ValueError):
            _read_public_feed('https://example.com/')
        run.assert_not_called()
        run.return_value.stdout = b'<rss/>'
        self.assertEqual(_read_public_feed(_PUBLIC_NEWS[0][2]), b'<rss/>')
        args, kwargs = run.call_args
        self.assertIn('--max-time', args[0])
        self.assertIn('--max-filesize', args[0])
        self.assertNotIn('--location', args[0])
        self.assertEqual(kwargs['timeout'], 4)

    def test_rbi_date_only_does_not_become_an_intraday_timestamp(self):
        from research import assess_news_context, nifty_news_context
        fed, rbi = (row[2] for row in _PUBLIC_NEWS[:2])
        fixtures = {fed: rss(), rbi: rss(
            ('Monetary policy', 'https://rbi.org.in/press/1', 'Fri, 04 Dec 2026 17:00:00'),
            ('Future', 'https://rbi.org.in/press/2', 'Sun, 06 Dec 2026 10:00:00'),
            ('Off host', 'https://example.com/a', 'Fri, 04 Dec 2026 10:00:00'))}
        result = public_news_snapshot(now=self.NOW, fetch=lambda url: fixtures.get(url,rss()))
        self.assertEqual(result['sources'][1]['date_only_items'], [
            dict(title='Monetary policy', url='https://rbi.org.in/press/1', published_date='2026-12-04')])
        self.assertEqual(result['sources'][1]['items'], [])
        self.assertEqual(assess_news_context('monetary policy', result)['status'], 'unavailable')
        view = nifty_news_context(result)
        self.assertEqual(view['reviewed'][0]['published_date'], '2026-12-04')
        self.assertNotIn('published_at', view['reviewed'][0])
        self.assertTrue(view['upcoming'])
        self.assertFalse(nifty_news_context({**result, 'checked_at': '2026-12-10T10:00:00+00:00'})['upcoming'])
        self.assertFalse(nifty_news_context({**result, 'checked_at': '2026-12-20T10:00:00+00:00'})['reviewed'])
        self.assertFalse(nifty_news_context({**result, 'checked_at': '2026-12-03T10:00:00+00:00'})['reviewed'])

    def test_network_error_is_explicit(self):
        def fail(_):
            raise OSError('fixture')
        out = public_news_snapshot(now=self.NOW, fetch=fail)
        self.assertEqual(out['status'], 'unavailable')
        self.assertNotIn('fixture', str(out))


class NewsContextTest(unittest.TestCase):
    def test_baseline_then_one_relevant_update_then_unchanged(self):
        from research import assess_news_context
        fed = _PUBLIC_NEWS[0][2]
        old = ('Monetary policy statement', 'https://www.federalreserve.gov/old',
               'Sat, 05 Dec 2026 08:00:00 GMT')
        new = ('Policy meeting on monetary decisions', 'https://www.federalreserve.gov/new',
               'Sat, 05 Dec 2026 09:20:00 GMT')
        other = ('Bank notice', 'https://www.federalreserve.gov/other',
                 'Sat, 05 Dec 2026 09:30:00 GMT')
        def capture(hour, *items):
            return public_news_snapshot(now=datetime(2026,12,5,hour,tzinfo=timezone.utc),
                fetch=lambda url: rss(*items) if url == fed else rss(
                    ('Monetary Policy', 'https://rbi.org.in/nozone', 'Sat, 05 Dec 2026 09:30:00')))
        baseline = assess_news_context('monetary policy', capture(9, old))
        self.assertEqual(baseline['status'], 'baseline')
        self.assertFalse(baseline['new_releases'])
        update = assess_news_context('Monetary Policy', capture(10, old, new, other), baseline)
        self.assertEqual(update['status'], 'updated')
        self.assertEqual([r['url'] for r in update['new_releases']], [new[1]])
        self.assertEqual(update['available_sources'], ['fed-monetary'])
        same = assess_news_context('monetary policy', capture(11, old, new, other), update)
        self.assertEqual(same['status'], 'unchanged')
        self.assertFalse(same['new_releases'])
        stale = assess_news_context('monetary policy', capture(12, (
            'Monetary Policy', 'https://www.federalreserve.gov/stale', 'Tue, 04 Aug 2026 08:00:00 GMT')), same)
        missing = assess_news_context('monetary policy', capture(13), stale)
        for case in (stale,missing):
            self.assertEqual(case['status'], 'unavailable')
            self.assertEqual(case['watermarks'], same['watermarks'])
            self.assertFalse(case['new_releases'])


class MarketReactionTest(unittest.TestCase):
    def test_exact_time_and_same_session_quote_pair(self):
        import tempfile,sqlite3
        from pathlib import Path
        from research import nifty_news_reactions
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"paper.db"
            with sqlite3.connect(p) as c:
                c.execute("CREATE TABLE index_option_observations (code,expiry,exchange_at,session_date,spot)")
                t=datetime(2026,12,4,5,0,tzinfo=timezone.utc).timestamp()
                c.executemany("INSERT INTO index_option_observations VALUES('nifty',?,?,?,?)",
                              [('08DEC2026',t-60,'2026-12-04',25600),('15DEC2026',t+300,'2026-12-04',25900),
                               ('08DEC2026',t+306,'2026-12-04',25620),('08DEC2026',t+1021,'2026-12-04',25650)])
            items=[dict(title='Repo rate decision',url='https://rbi.org.in/a',published_at='2026-12-04T05:00:00Z')]
            dates=[dict(title='Inflation release',url='https://rbi.org.in/b',published_date='2026-12-04')]
            x=nifty_news_reactions(dict(checked_at='2026-12-04T05:20:00Z',sources=[dict(items=items,date_only_items=dates)]),p)
            a=next(i for i in x if 'published_at' in i); b=next(i for i in x if 'published_date' in i)
            self.assertEqual(a['windows'][0]['points'],20)
            self.assertEqual(a['windows'][1]['state'],'Unscored: missing before/after quote')
            self.assertEqual(a['windows'][2]['state'],'Awaiting target')
            self.assertEqual(b['state'],'Publication time not verified')
            self.assertFalse(b['windows'])

if __name__ == '__main__':
    unittest.main()
