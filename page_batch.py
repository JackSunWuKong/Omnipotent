"""Offline processing of explicitly selected HTML files; no browser or network."""
import hashlib
import json
import sqlite3
from pathlib import Path


def extract(path):
    from bs4 import BeautifulSoup
    path = Path(path)
    if path.suffix.lower() not in ('.html', '.htm') or not path.is_file():
        raise ValueError('请选择存在的 HTML 文件')
    limit = 4 * 1024 * 1024
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('单页超过 4 MiB')
    try:
        html = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        html = raw.decode('gb18030')
    soup = BeautifulSoup(html, 'html.parser')
    for tag in soup.select('script, style, nav, footer, aside, template, noscript, [hidden], [aria-hidden="true"]'):
        tag.decompose()

    def text(node):
        return ' '.join(node.stripped_strings) if node else ''

    def meta(selector):
        node = soup.select_one(selector)
        return (node.get('content') or '').strip() if node else ''

    root = soup.select_one('article') or soup.select_one('main, [role="main"], .post-content, .article-content') or soup.body or soup
    title = text(root.h1) or meta('meta[property="og:title"]') or text(soup.h1) or text(soup.title)
    stamp = root.find('time') or soup.find('time')
    date = meta('meta[property="article:published_time"], meta[name="date"]') or (stamp.get('datetime') or text(stamp) if stamp else '')
    author = meta('meta[name="author"]') or text(root.select_one('[rel="author"], .author'))
    for tag in root.select('h1, time, [rel="author"], .author, head'):
        tag.decompose()
    body = '\n'.join(' '.join(line.split()) for line in root.stripped_strings if line.strip())
    if not body:
        raise ValueError('未提取到正文，可能是空页或需要动态渲染')
    fingerprint = hashlib.sha256(''.join(body.split()).encode()).hexdigest()
    return dict(title=title or path.stem, date=date, author=author, body=body, fingerprint=fingerprint)


class Batch:
    def __init__(self, database):
        self.db = sqlite3.connect(database, timeout=2)
        self.db.row_factory = sqlite3.Row
        self.db.execute('''CREATE TABLE IF NOT EXISTS pages(
            path TEXT PRIMARY KEY, state TEXT NOT NULL, result TEXT, error TEXT,
            signature TEXT, change TEXT, updated TEXT)''')
        self.db.execute('CREATE INDEX IF NOT EXISTS pending ON pages(state)')

    def enqueue(self, paths):
        with self.db:
            self.db.executemany("""INSERT INTO pages(path,state) VALUES (?, 'pending')
                ON CONFLICT(path) DO UPDATE SET state='pending',error=NULL""",
                [(str(Path(p).absolute()),) for p in paths])

    def next_path(self):
        row = self.db.execute("SELECT path FROM pages WHERE state='pending' ORDER BY rowid LIMIT 1").fetchone()
        return row[0] if row else None

    def finish(self, path, data, error=''):
        with self.db:
            if error:
                self.db.execute("UPDATE pages SET state='failed',error=? WHERE path=?", (error, path))
                return
            encoded = json.dumps(data, ensure_ascii=False, sort_keys=True)
            sig = hashlib.sha256(encoded.encode()).hexdigest()
            self.db.execute("""UPDATE pages SET state='done',result=?,error=NULL,
                change=CASE WHEN signature IS NULL THEN 'new' WHEN signature=? THEN 'same' ELSE 'changed' END,
                signature=?,updated=datetime('now') WHERE path=?""", (encoded, sig, sig, path))

    def summary(self):
        return list(self.db.execute('SELECT path,state,change,error FROM pages ORDER BY rowid'))

    def preview(self, path):
        row = self.db.execute('SELECT result FROM pages WHERE path=?', (path,)).fetchone()
        return json.loads(row[0]) if row and row[0] else {}

    def export(self, stream):
        seen = {}
        stream.write('[\n')
        for i, row in enumerate(self.db.execute("SELECT * FROM pages WHERE state='done' ORDER BY rowid")):
            data = json.loads(row['result'])
            original = seen.setdefault(data['fingerprint'], row['path'])
            data.update(path=row['path'], updated_utc=row['updated'], change=row['change'],
                        duplicate_of=original if original != row['path'] else None)
            if i:
                stream.write(',\n')
            json.dump(data, stream, ensure_ascii=False)
        stream.write('\n]\n')
