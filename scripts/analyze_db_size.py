"""Explain the size of the SQLite database: every page by table, index and free space, plus possible savings.

Read-only: the file is opened with mode=ro and hashed before and after. Python's SQLite has no dbstat table, so
pages are counted by walking the b-trees in the file (https://www.sqlite.org/fileformat2.html). A read
transaction is held meanwhile, so a running application cannot write for those seconds.

Usage: python scripts/analyze_db_size.py [database file]
"""
import hashlib
import mmap
import sqlite3
import sys
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

MB = 1_000_000
LOCK_BYTE = 1 << 30
WORKERS = 4


def varint(buf, pos: int) -> tuple[int, int]:
    value = 0
    for i in range(9):
        byte = buf[pos + i]
        if i == 8:
            return (value << 8) | byte, pos + 9
        value = (value << 7) | (byte & 0x7F)
        if byte < 0x80:
            return value, pos + i + 1
    raise AssertionError("unreachable")


def local_payload(size: int, usable: int, table: bool) -> int:
    """Bytes of a cell payload kept on the b-tree page; the rest goes to overflow pages."""
    limit = usable - 35 if table else (usable - 12) * 64 // 255 - 23
    if size <= limit:
        return size
    least = (usable - 12) * 32 // 255 - 23
    kept = least + (size - least) % (usable - 4)
    return kept if kept <= limit else least


def row_cost(size: int, usable: int) -> int:
    """Approximate file bytes for one table row: local part plus whole overflow pages."""
    local = local_payload(size, usable, True)
    return local + -(-(size - local) // (usable - 4)) * usable


class PageWalker:
    def __init__(self, buf):
        def u32(pos: int) -> int:
            return int.from_bytes(buf[pos:pos + 4], "big")

        self.buf, self.u32 = buf, u32
        size = int.from_bytes(buf[16:18], "big")
        self.page_size = 65536 if size == 1 else size
        self.usable = self.page_size - buf[20]
        self.page_count = len(buf) // self.page_size
        self.seen = bytearray(self.page_count + 1)

    def claim(self, page: int) -> int:
        if not 1 <= page <= self.page_count or self.seen[page]:
            raise ValueError(f"page {page} is out of range or used twice: the file changed or is damaged")
        self.seen[page] = 1
        return (page - 1) * self.page_size

    def walk(self, root: int) -> Counter:
        """Count b-tree pages, overflow pages and unused bytes below one root page."""
        buf, u32, total, todo = self.buf, self.u32, Counter(), [root]
        while todo:
            page = todo.pop()
            base = self.claim(page)
            head = base + (100 if page == 1 else 0)
            kind = buf[head]
            if kind not in (2, 5, 10, 13):
                raise ValueError(f"page {page} is not a b-tree page (type {kind})")
            interior, table = kind in (2, 5), kind in (5, 13)
            cells = int.from_bytes(buf[head + 3:head + 5], "big")
            pointers = head + (12 if interior else 8)
            content = int.from_bytes(buf[head + 5:head + 7], "big") or 65536
            unused = base + content - (pointers + 2 * cells) + buf[head + 7]
            block = int.from_bytes(buf[head + 1:head + 3], "big")
            while block:
                unused += int.from_bytes(buf[base + block + 2:base + block + 4], "big")
                block = int.from_bytes(buf[base + block:base + block + 2], "big")
            total["btree"] += 1
            total["btree_unused"] += unused
            if interior:
                todo.append(u32(head + 8))
            for i in range(cells):
                pos = base + int.from_bytes(buf[pointers + 2 * i:pointers + 2 * i + 2], "big")
                if interior:
                    todo.append(u32(pos))
                    pos += 4
                    if table:
                        continue
                size, pos = varint(buf, pos)
                if table:
                    _, pos = varint(buf, pos)
                local = local_payload(size, self.usable, table)
                left = size - local
                following = u32(pos + local) if left else 0
                while left > 0:
                    start = self.claim(following)
                    total["overflow"] += 1
                    total["overflow_unused"] += max(0, self.usable - 4 - left)
                    left -= self.usable - 4
                    following = u32(start)
        return total

    def freelist(self) -> int:
        count, trunk = 0, self.u32(32)
        while trunk:
            base = self.claim(trunk)
            leaves = self.u32(base + 4)
            for i in range(leaves):
                self.claim(self.u32(base + 8 + 4 * i))
            count += 1 + leaves
            trunk = self.u32(base)
        return count


def measure_pages(connection: sqlite3.Connection, buf) -> dict:
    """Account for every page. `unaccounted` must be 0."""
    walker = PageWalker(buf)
    objects = [("table", "sqlite_schema", "sqlite_schema", 1)] + connection.execute(
        "SELECT type, name, tbl_name, rootpage FROM sqlite_master WHERE rootpage > 0"
    ).fetchall()
    rows = []
    for kind, name, table, root in objects:
        total = walker.walk(root)
        rows.append({"kind": kind, "name": name, "table": table, "btree": total["btree"], "overflow": total["overflow"],
                     "bytes": (total["btree"] + total["overflow"]) * walker.page_size,
                     "btree_unused": total["btree_unused"], "overflow_unused": total["overflow_unused"]})
    free = walker.freelist()
    lock = int(len(buf) > LOCK_BYTE)
    used = sum(r["btree"] + r["overflow"] for r in rows)
    return {"page_size": walker.page_size, "usable": walker.usable, "page_count": walker.page_count, "free": free,
            "lock": lock, "unaccounted": walker.page_count - used - free - lock,
            "objects": sorted(rows, key=lambda r: -r["bytes"])}


def redundant_indexes(connection: sqlite3.Connection) -> list[tuple[str, str]]:
    """Plain indexes whose columns are the leading columns of another full index on the same table."""
    found = []
    for (table,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        indexes = {}
        for _, name, unique, _, partial in connection.execute(f'PRAGMA index_list("{table}")').fetchall():
            columns = tuple((c[2], c[3], c[4]) for c in connection.execute(f'PRAGMA index_xinfo("{name}")') if c[5])
            if not partial and all(c[0] is not None for c in columns):
                indexes[name] = (columns, unique)
        for name, (columns, unique) in indexes.items():
            for other, (wider, _) in indexes.items():
                if not unique and len(wider) > len(columns) and wider[:len(columns)] == columns:
                    found.append((name, other))
                    break
    return found


def measure_cache(connection: sqlite3.Connection, usable: int) -> dict:
    """Read each cached body once: size by host and type, repeated bodies, and real zlib results."""
    def inspect(row):
        url, ctype, day, body, other = row
        return url, ctype, day, other, len(body), len(zlib.compress(body, 6)), hashlib.sha256(body).digest()

    result = {"rows": 0, "body": 0, "zlib": 0, "cost": 0, "zlib_cost": 0, "repeat_rows": 0, "repeat_cost": 0,
              "both_cost": 0, "hosts": defaultdict(Counter), "types": defaultdict(Counter), "days": defaultdict(Counter)}
    seen: set[bytes] = set()
    cursor = connection.execute(
        "SELECT url, content_type, date(fetched_at), CAST(body AS BLOB),"
        " length(key) + length(CAST(url AS BLOB)) + length(coalesce(content_type, '')) + 40 FROM http_cache")
    with ThreadPoolExecutor(WORKERS) as pool:
        while batch := cursor.fetchmany(200):
            for url, ctype, day, other, size, packed, digest in pool.map(inspect, batch):
                cost, packed_cost = row_cost(size + other, usable), row_cost(packed + other, usable)
                result["rows"] += 1
                result["body"] += size
                result["zlib"] += packed
                result["cost"] += cost
                result["zlib_cost"] += packed_cost
                if digest in seen:
                    result["repeat_rows"] += 1
                    result["repeat_cost"] += cost - other
                    packed_cost = other
                seen.add(digest)
                result["both_cost"] += packed_cost
                kind = (ctype or "none").split(";")[0].strip().lower()
                host = (urlsplit(url).hostname or "?").removeprefix("www.")
                for group, key in (("hosts", host), ("types", kind), ("days", day)):
                    result[group][key].update(rows=1, bytes=size)
    return result


def file_hash(buf) -> str:
    return hashlib.sha256(buf).hexdigest()


def top(title: str, groups: dict, limit: int = 12) -> None:
    print(f"\n{title} ({len(groups)} in total)")
    for key, c in sorted(groups.items(), key=lambda kv: -kv[1]["bytes"])[:limit]:
        print(f"  {c['bytes'] / MB:9.2f} MB  {c['rows']:6d} rows  {key}")


def main(path: Path) -> None:
    if not path.is_file():
        sys.exit(f"No such database: {path}")
    with path.open("rb") as handle:
        if handle.read(20)[18:20] != b"\x01\x01":
            sys.exit("The database uses WAL mode (or is not SQLite); page counts from the file alone would be incomplete.")
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, isolation_level=None)) as db:
        db.execute("BEGIN")
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}  # takes the read lock
        with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            before, size = file_hash(buf), len(buf)
            pages = measure_pages(db, buf)
            page = pages["page_size"]
            print(f"{path.name}: {size:,} bytes, {pages['page_count']:,} pages of {page}")
            print(f"\n{'object':52}{'MB':>9}{'share':>8}{'btree':>8}{'overflow':>10}{'unused MB':>11}")
            small = [r for r in pages["objects"] if r["bytes"] == page]
            for r in pages["objects"][:len(pages["objects"]) - len(small)]:
                unused = (r["btree_unused"] + r["overflow_unused"]) / MB
                print(f"{r['kind'] + ' ' + r['name']:52}{r['bytes'] / MB:9.3f}{r['bytes'] / size:8.2%}"
                      f"{r['btree']:8d}{r['overflow']:10d}{unused:11.3f}")
            print(f"{f'{len(small)} tables and indexes of one page each':52}{len(small) * page / MB:9.3f}")
            by_kind = Counter()
            for r in pages["objects"]:
                by_kind[r["kind"]] += r["bytes"]
            print(f"\nTables {by_kind['table']:,} + indexes {by_kind['index']:,} + free pages {pages['free'] * page:,}"
                  f" + lock page {pages['lock'] * page:,} + unaccounted {pages['unaccounted'] * page:,} = {size:,} bytes")

            sizes = {r["name"]: r["bytes"] for r in pages["objects"]}
            slack = sum(r["btree_unused"] for r in pages["objects"])
            savings = [("VACUUM alone (upper bound: free pages and all b-tree slack)", pages["free"] * page + slack)]
            redundant = redundant_indexes(db)
            print("\nRedundant indexes (columns already lead another index)")
            for name, other in redundant:
                print(f"  {sizes[name] / MB:9.3f} MB  {name}, covered by {other}")
            savings.append(("Drop redundant indexes, then VACUUM", sum(sizes[n] for n, _ in redundant)))

            if "http_cache" in tables:
                cache = measure_cache(db, pages["usable"])
                print(f"\nHTTP cache: {cache['rows']} rows, {cache['body'] / MB:.1f} MB of bodies, {cache['zlib'] / MB:.1f} MB"
                      f" with zlib; row model {cache['cost'] / MB:.1f} MB against {sizes['http_cache'] / MB:.1f} MB measured;"
                      f" {cache['repeat_rows']} rows repeat an earlier body")
                top("Cache by content type", cache["types"])
                top("Cache by host", cache["hosts"])
                top("Cache by day fetched", cache["days"])
                savings += [("Compress cached bodies with zlib, then VACUUM", cache["cost"] - cache["zlib_cost"]),
                            ("Store repeated bodies once, then VACUUM", cache["repeat_cost"]),
                            ("Compress and store once, then VACUUM", cache["cost"] - cache["both_cost"])]
            if "research_evidence" in tables:
                key = "company_id, location_id, field_name, value_text, source_url, excerpt"
                groups, extra = db.execute(f"SELECT count(*), coalesce(sum(n - 1), 0) FROM (SELECT count(*) n FROM"
                                           f" research_evidence GROUP BY {key} HAVING n > 1)").fetchone()
                rows, chars = db.execute("SELECT count(*), sum(length(excerpt) + length(source_url)"
                                         " + coalesce(length(value_text), 0)) FROM research_evidence").fetchone()
                print(f"\nEvidence: {rows} rows, {(chars or 0) / MB:.1f} M characters of text;"
                      f" {extra} exact duplicate rows in {groups} groups")
            if "discovery_events" in tables:
                print("\nDiscovery events by run (run, rows, characters)")
                for row in db.execute("SELECT run_id, count(*), sum(length(message) + coalesce(length(data), 0))"
                                      " FROM discovery_events GROUP BY run_id"):
                    print("  ", *row)
            print("\nEstimated savings (overlapping, do not add up)")
            for label, amount in sorted(savings, key=lambda s: -s[1]):
                print(f"  {amount / MB:9.2f} MB  {amount / size:7.2%}  {label}")
            unchanged = before == file_hash(buf) and path.stat().st_size == size
    print(f"\nSHA-256 {before}\nDatabase unchanged: {unchanged}")
    if pages["unaccounted"] or not unchanged:
        sys.exit(1)


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "data/growth_os.db").resolve())
