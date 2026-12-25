"""Bounded in-memory comparison of already collected results. No network or disk I/O."""
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import urlsplit
from collections import Counter, defaultdict, deque
import re
import unicodedata


def category_hint(categories):
    return categories[0] if len(categories) == 1 else None


def clean_results(rows):
    clean, skipped, bad_sizes = [], 0, 0
    for row in rows or ():
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                 for k in ('url', 'category')):
            skipped += 1
            continue
        item = dict(row, url=row['url'].strip(), category=row['category'].strip(),
                    label=str(row.get('label') or '').strip())
        try:
            size = int(row.get('size') or 0)
            if not 0 <= size < 2**63:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            size = 0
            bad_sizes += 1
        item['size'] = size
        clean.append(item)
    return clean, skipped, bad_sizes


def similar_titles(rows):
    """Bounded bigram index; hints only. Do not combine different editions or episodes."""
    buckets = defaultdict(lambda: deque(maxlen=24))
    indexed, seen, pairs = [], set(), []
    for index, row in enumerate(rows[:1000], 1):
        key = identity(row['url'])
        if key in seen:
            continue
        seen.add(key)
        label = row['label'][:160]
        title = ''.join(c for c in unicodedata.normalize('NFKC', label).casefold() if c.isalnum())
        if len(title) < 8:
            continue
        group = (row['category'], tuple(re.findall(r'\d+', title)))
        grams = set(zip(title, title[1:]))
        counts = Counter(i for gram in grams for i in buckets[group, gram])
        best, match = 0, None
        for i, overlap in counts.items():
            other, length, previous = indexed[i]
            score = 2 * overlap / (len(grams) + length)
            if score >= .82 and score > best:
                best, match = score, (other, previous)
        if match:
            pairs.append(f'{best:.0%}  #{match[0]} {match[1]}  ↔  #{index} {label}')
            if len(pairs) == 50:
                break
        for gram in grams:
            buckets[group, gram].append(len(indexed))
        indexed.append((index, len(grams), label))
    return pairs


def identity(url):
    # Preserve order, escaping, case of paths, queries and SPA fragments.
    try:
        parts = urlsplit(url)
        if parts.scheme in ('http', 'https') and parts.hostname and '@' not in parts.netloc:
            port = parts.port
            if port == {'http': 80, 'https': 443}[parts.scheme]:
                port = None
            return (parts.scheme, parts.hostname.lower(), port, parts.path or '/',
                    parts.query, parts.fragment)
    except ValueError:
        pass
    return (url,)


def digest(value):
    return sha256(repr(value).encode('utf-8', 'surrogatepass')).digest()


@dataclass(frozen=True)
class Delta:
    baseline: bool
    added: tuple
    changed: tuple
    missing: tuple
    same: int
    duplicates: int


class ScanHistory:
    def __init__(self, capacity=12):
        self.history = OrderedDict()
        self.capacity = capacity

    def record(self, task, rows):
        current = {}
        duplicates = 0
        for row in rows:
            url = str(row.get('url') or '').strip()
            if not url:
                continue
            key = digest(identity(url))
            label = ' '.join(str(row.get('label') or '').split())[:180]
            meta = (label, str(row.get('category') or ''),
                    str(row.get('ext') or '').lower(), str(row.get('size') or 0))
            if key in current:
                duplicates += 1
            # Prefer richer metadata; independent of thread completion order.
            quality = (sum(bool(v) for v in meta[:3]) + (meta[3] != '0'), meta)
            if key not in current or quality > current[key]:
                current[key] = quality
        if not current:
            return None  # Empty responses may represent transient failures.
        token = digest(task)
        old = self.history.pop(token, None)
        self.history[token] = current
        if len(self.history) > self.capacity:
            self.history.popitem(last=False)
        if old is None:
            return Delta(True, (), (), (), len(current), duplicates)

        def name(key, entry):
            label, category, ext, size = entry[1]
            return f'{label or category or ext or "—"} [{key.hex()[:10]}]'

        added = tuple(name(k, v) for k, v in current.items() if k not in old)
        missing = tuple(name(k, v) for k, v in old.items() if k not in current)
        changed = []
        for k, v in current.items():
            if k in old and v != old[k]:
                changes = [f'{field}: {a or "—"} → {b or "—"}'
                           for field, a, b in zip(('label', 'category', 'ext', 'size'), old[k][1], v[1]) if a != b]
                changed.append(name(k, v) + '  ' + '; '.join(changes))
        return Delta(False, added, tuple(changed), missing,
                     len(current) - len(added) - len(changed), duplicates)
