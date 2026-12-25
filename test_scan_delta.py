import unittest
from scan_delta import ScanHistory, identity, category_hint, clean_results, similar_titles


class QualityTests(unittest.TestCase):
    def test_category(self):
        self.assertIsNone(category_hint(['novel', 'document']))
        self.assertIsNone(category_hint([]))
        self.assertEqual(category_hint(['document']), 'document')

    def test_dirty_rows(self):
        r = dict(category='document', url=' a ', size='42')
        rows, skipped, bad = clean_results([None, {}, dict(r, url=' '), r, dict(r, size='bad'), dict(r, size=-1)])
        self.assertEqual((skipped, bad), (3, 2))
        self.assertEqual([x['size'] for x in rows], [42, 0, 0])
        self.assertEqual(r['url'], ' a ')

    def test_titles(self):
        base = dict(category='document', label='Python 数据分析课程第12讲', url='a')
        rows = [base, dict(base, url='b', label='ＰＹＴＨＯＮ数据分析课程第12讲'),
                dict(base, url='c', label='Python 数据分析课程第13讲'),
                dict(base, url='d', category='video'), base]
        self.assertEqual(len(similar_titles(rows)), 1)

    def test_hint_limit(self):
        rows = [dict(url=str(i), category='document', label='年度报告公开资料汇总') for i in range(100)]
        self.assertEqual(len(similar_titles(rows)), 50)


class DeltaTests(unittest.TestCase):
    def setUp(self):
        self.h = ScanHistory(2)
        self.a = {'url': 'https://EXAMPLE.org:443/a', 'label': 'A', 'size': 5}
        self.b = {'url': 'https://example.org/b', 'label': 'B'}

    def test_diff(self):
        self.assertTrue(self.h.record('x', [self.a, self.b]).baseline)
        d = self.h.record('x', [dict(self.a, size=7), {'url': 'c'}])
        self.assertEqual((len(d.added), len(d.changed), len(d.missing), d.same), (1, 1, 1, 0))
        self.assertIn('5 → 7', d.changed[0])

    def test_order_and_duplicates(self):
        short = {'url': 'https://example.org/a'}
        self.h.record('x', [self.a, short])
        d = self.h.record('x', [short, self.a])
        self.assertEqual((d.same, d.duplicates), (1, 1))

    def test_keep_query_and_fragment(self):
        prefix = 'https://example.org/'
        self.assertEqual(len({identity(prefix + s) for s in ('?id=1', '?id=2', '#/1', '#/2', 'a', 'A')}), 6)

    def test_empty_does_not_replace(self):
        self.h.record('x', [self.a])
        self.assertIsNone(self.h.record('x', []))
        self.assertEqual(self.h.record('x', [self.a]).same, 1)

    def test_isolated_lru(self):
        for key in [('q', True), ('q', False)]:
            self.assertTrue(self.h.record(key, [self.a]).baseline)
        self.h.record(('q', True), [self.a])
        self.h.record('other', [self.b])
        self.assertTrue(self.h.record(('q', False), [self.a]).baseline)

    def test_no_raw_url_in_history(self):
        self.h.record('keyword', [self.a])
        self.assertNotIn('EXAMPLE.org', repr(self.h.history))
        self.assertNotIn('keyword', repr(self.h.history))
