import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from page_batch import Batch, extract


class PageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.page = Path(temp.name, 'example.html')
        self.page.write_text('<meta name="author" content="作者"><nav>菜单</nav><article><h1>公告</h1><time datetime="2026-12-25">今天</time><p>新闻正文</p><script>bad()</script></article>', encoding='utf8')
        self.db = self.page.with_suffix('.db')

    def test_fields(self):
        data = extract(self.page)
        self.assertEqual([data[k] for k in ('title','author','date','body')], ['公告','作者','2026-12-25','新闻正文'])

    def test_no_text(self):
        self.page.write_text('<script>bad()</script>')
        with self.assertRaises(ValueError):
            extract(self.page)

    def test_resume(self):
        batch = Batch(self.db)
        batch.enqueue([self.page, self.page])
        batch.db.close()
        batch = Batch(self.db)
        self.addCleanup(batch.db.close)
        self.assertEqual(len(batch.summary()), 1)
        for state in ('new', 'same', 'changed'):
            if state == 'changed':
                self.page.write_text('<main>updated</main>')
            batch.enqueue([self.page])
            batch.finish(batch.next_path(), extract(self.page))
            self.assertEqual(batch.summary()[0]['change'], state)
            self.assertIsNone(batch.next_path())

    def test_duplicate_export_and_failure(self):
        batch = Batch(self.db)
        self.addCleanup(batch.db.close)
        batch.enqueue([self.page, self.page.with_name('b.html'), self.page.with_name('c.html')])
        for _ in range(2):
            batch.finish(batch.next_path(), extract(self.page))
        batch.finish(batch.next_path(), None, 'missing')
        stream = io.StringIO()
        batch.export(stream)
        rows = json.loads(stream.getvalue())
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]['duplicate_of'], str(self.page))
