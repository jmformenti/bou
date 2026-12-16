"""Search over text/, notes/ and wiki/: full text (SQLite FTS5) and, optionally, by meaning. index.db is disposable."""
import json
import re
import sqlite3
import textwrap
import unicodedata
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from . import semantic
from .config import BouError, Config, tilde

SCHEMA_VERSION = 4
WIKI_SKIP = ("AGENTS.md", "log.md")  # rules and log: nothing to search for
CHUNK = 1500  # approximate characters per chunk
PARTIAL_PENALTY = 0.75
WIKI_BOOST = 1.5  # a summary should come before the conversations it sums up
LONG_WORD = 8
DEPTH = 40  # results of each search that get merged
SCHEMA = """
CREATE TABLE docs(id INTEGER PRIMARY KEY, file TEXT UNIQUE, sig TEXT, ref TEXT, title TEXT,
                  agent TEXT, date TEXT, updated TEXT, project TEXT, partial INTEGER, source TEXT);
CREATE TABLE chunks(id INTEGER PRIMARY KEY, doc INTEGER, line INTEGER);
CREATE INDEX chunks_doc ON chunks(doc);
CREATE VIRTUAL TABLE fts USING fts5(title, project, body, tokenize='unicode61 remove_diacritics 2');
"""
STOPWORDS = set(
    "a al als amb aquest aquesta com d de del dels el els em en ens era es esta estava fa fer ha hem hi ho i jo l la les li m "
    "me meu mes meva n no o on pel per perque que quan quin quina s se sense ser si son t te tinc un una uns va vaig van vam "
    "y con como cual cuando del donde el ella eso este esta fue hay las lo los mi muy para pero por porque que se sin su sus "
    "un una unos ya an and are as at be but by did do does for from had has have how i in is it its me my not of on or our "
    "so that the their then there this to was we were what when where which why with you".split()
)


@dataclass
class Hit:
    id: str
    title: str
    agent: str
    date: str
    updated: str  # last message
    project: str
    partial: bool
    line: int
    snippet: str
    file: str
    source: str = ""


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def _front_matter(text: str) -> tuple[dict[str, str], int]:
    """Metadata and the number of lines it takes."""
    lines = text.split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        return {}, 0
    end = lines.index("---", 1)
    meta = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(":")
        if not sep:
            continue
        value = value.strip()
        try:
            value = json.loads(value) if value.startswith('"') else value
        except json.JSONDecodeError:
            pass
        meta[key.strip()] = str(value)
    return meta, end + 1


def chunks(text: str, skip: int) -> list[tuple[int, str]]:
    """Chunks of ~CHUNK characters starting at a heading or paragraph: (line, text)."""
    out: list[tuple[int, str]] = []
    start, buf, size = skip + 1, [], 0
    for n, line in enumerate(text.split("\n")[skip:], skip + 1):
        boundary = line.startswith("## ") or not line.strip()
        if buf and ((boundary and size >= CHUNK) or size >= 2 * CHUNK):
            out.append((start, "\n".join(buf)))
            start, buf, size = n, [], 0
        buf.append(line)
        size += len(line) + 1
    if "".join(buf).strip():
        out.append((start, "\n".join(buf)))
    return out


def _files(cfg: Config) -> dict[str, Path]:
    found = {}
    for base in (cfg.text, cfg.notes, cfg.wiki):
        for f in base.rglob("*.md"):
            if base == cfg.wiki and f.name in WIKI_SKIP:
                continue
            if not any(p.startswith(".") for p in f.relative_to(cfg.home).parts):
                found[str(f.relative_to(cfg.home))] = f
    return found


def update(cfg: Config) -> int:
    """Bring the index up to date. Returns how many documents were (re)indexed."""
    with closing(_connect(cfg.db)) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            db.close()
            cfg.db.unlink()
            db = _connect(cfg.db)
            db.executescript(SCHEMA + f"PRAGMA user_version = {SCHEMA_VERSION};")
        with closing(db), db:
            known = {r["file"]: (r["id"], r["sig"]) for r in db.execute("SELECT id, file, sig FROM docs")}
            files, done = _files(cfg), 0

            def drop(doc: int) -> None:
                db.execute("DELETE FROM fts WHERE rowid IN (SELECT id FROM chunks WHERE doc = ?)", (doc,))
                db.execute("DELETE FROM chunks WHERE doc = ?", (doc,))
                db.execute("DELETE FROM docs WHERE id = ?", (doc,))

            for name in known.keys() - files.keys():
                drop(known[name][0])
            for name, f in files.items():
                st = f.stat()
                sig = f"{st.st_size}:{st.st_mtime_ns}"
                if name in known:
                    if known[name][1] == sig:
                        continue
                    drop(known[name][0])
                text = f.read_text(encoding="utf-8", errors="replace")
                meta, skip = _front_matter(text)
                own = name.split("/")[0] if name.startswith(("notes/", "wiki/")) else ""
                heading = re.search(r"^# (.+)$", text, re.M)
                title = meta.get("title") or (heading[1] if heading else f.stem)
                date = meta.get("date") or datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
                ref = name.removesuffix(".md") if own else meta.get("session_id", f.stem)[-8:]
                # wiki/<project>/page.md
                project = name.split("/")[1] if own == "wiki" and name.count("/") > 1 else meta.get("project", "")
                doc = db.execute(
                    "INSERT INTO docs(file, sig, ref, title, agent, date, updated, project, partial, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (name, sig, ref, title, own or meta.get("agent", ""), date,
                     meta.get("updated") or date,
                     project, meta.get("partial") == "true", meta.get("source", "")),
                ).lastrowid
                for line, body in chunks(text, skip):
                    cid = db.execute("INSERT INTO chunks(doc, line) VALUES (?,?)", (doc, line)).lastrowid
                    db.execute("INSERT INTO fts(rowid, title, project, body) VALUES (?,?,?,?)",
                               (cid, title, project, body))
                done += 1
            return done


def _plain(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", word.lower()) if not unicodedata.combining(c))


def parse_query(query: str) -> tuple[list[str], list[str]]:
    """(required exact phrases, loose prefix words), in FTS5 syntax."""
    phrases = [p for p in re.findall(r'"([^"]+)"', query) if re.search(r"\w", p)]
    words = re.findall(r"\w+", re.sub(r'"[^"]*"', " ", query))
    useful = [w for w in words if _plain(w) not in STOPWORDS and (len(w) > 1 or w.isdigit())] or ([] if phrases else words)
    terms = []
    # Endings change with number, gender and language: "detecció", "detección" and "detect" share "detec"
    for w in dict.fromkeys(_plain(w) for w in useful):
        stem = w[:-3] if len(w) >= LONG_WORD and w.isalpha() else w[:-1] if len(w) > 4 and w.endswith("s") else w
        terms.append(f'"{stem}"*' if len(stem) > 2 else f'"{stem}"')
    return [f'"{p}"' for p in phrases], terms


def in_project(cfg: Config, project: str, path: str, title: str, file: str) -> bool:
    """Any part of the path or file name or, if the project is in [projects], whole names only:
    a folder called like the project or one of its aliases, or the project's name as a word in the title."""
    project = project.lower()
    if project not in cfg.projects:
        return project in f"{path} {file}".lower()
    folders = path.lower().split("/")
    return (project in folders or any(a in folders for a in cfg.projects[project])
            or mentions(project, f"{title} {file.split('/')[-1]}"))


def mentions(name: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I) is not None


def connect(cfg: Config) -> sqlite3.Connection:
    if not cfg.db.exists():
        raise BouError("There is no index yet. Run: bou build")
    db = _connect(cfg.db)
    db.create_function("in_project", 4, lambda *a: in_project(cfg, *a), deterministic=True)
    return db


def _hit(r: sqlite3.Row, line: int, snippet: str) -> Hit:
    return Hit(r["ref"], r["title"], r["agent"], r["date"], r["updated"], r["project"], bool(r["partial"]), line, snippet, r["file"], r["source"])


def _source(cfg: Config, source: str) -> str:
    """The source as it is saved: the shell may have expanded ~. A wrong one is an error, not an empty result."""
    with closing(connect(cfg)) as db:
        known = sorted(r[0] for r in db.execute("SELECT DISTINCT source FROM docs WHERE source != ''"))
    for s in (source.rstrip("/"), tilde(source)):
        if s in known:
            return s
    raise BouError(f"No conversations from {source}. Sources: {', '.join(known) or 'none'}")


def search(cfg: Config, query: str, project: str = "", agent: str = "", since: str = "", limit: int = 10,
           source: str = "") -> list[Hit]:
    """Best matches first. Without a query, every conversation and note that passes the filters, latest first."""
    listing = not query.strip()
    phrases, terms = parse_query(query)
    if not listing and not phrases and not terms:
        return []
    anything = " OR ".join(terms + phrases)
    match = f"({' AND '.join(phrases)}) AND ({anything})" if phrases else anything
    where, args = ["d.agent != 'wiki'" if listing and not agent else "1"], []
    if project:
        where.append("in_project(?, d.project, d.title, d.file)")
        args.append(project)
    if agent:
        where.append("instr(d.agent, lower(?)) > 0")
        args.append(agent)
    if source:
        where.append("d.source = ?")
        args.append(_source(cfg, source))
    if since:
        where.append("d.updated >= ?")  # also the ones that started earlier and went on
        args.append(since)
    if listing:
        with closing(connect(cfg)) as db:
            return [_hit(r, 1, "") for r in db.execute(
                f"SELECT d.* FROM docs d WHERE {' AND '.join(where)} ORDER BY d.updated DESC, d.file LIMIT ?", (*args, limit))]
    sql = f"""SELECT d.*, c.id AS chunk, c.line, bm25(fts, 3.0, 2.0, 1.0) AS score,
                     snippet(fts, 2, '«', '»', '…', 40) AS snip
              FROM fts JOIN chunks c ON c.id = fts.rowid JOIN docs d ON d.id = c.doc
              WHERE fts MATCH ? AND {' AND '.join(where)}"""
    best: dict[int, tuple[float, sqlite3.Row]] = {}
    with closing(connect(cfg)) as db:
        # A chunk with every word beats one that repeats a single word
        matched = Counter(r[0] for t in terms for r in db.execute("SELECT rowid FROM fts WHERE fts MATCH ?", (t,)))
        for r in db.execute(sql, (match, *args)):
            score = r["score"] * (PARTIAL_PENALTY if r["partial"] else 1)  # bm25: the more negative, the better
            if r["agent"] == "wiki":
                score *= WIKI_BOOST
            if terms:
                score *= matched[r["chunk"]] / len(terms)
            if r["id"] not in best or score < best[r["id"]][0]:
                best[r["id"]] = (score, r)
        depth = max(limit, DEPTH)
        rows = [r for _, r in sorted(best.values(), key=lambda x: (x[0], x[1]["file"]))[:depth]]
        hits = [_hit(r, r["line"], re.sub(r"\s+", " ", r["snip"]).strip()) for r in rows]
        if phrases:  # quotes ask for the literal text
            return hits[:limit]
        near = []
        for r in semantic.rank(cfg, db, query, " AND ".join(where), args, depth):
            doc = db.execute("SELECT * FROM docs WHERE id = ?", (r["doc"],)).fetchone()
            near.append(_hit(doc, r["line"], textwrap.shorten(r["body"], 240, placeholder="…")))
    return merge(hits, near)[:limit]


def merge(hits: list[Hit], near: list[Hit]) -> list[Hit]:
    """Reciprocal rank fusion. Each document keeps the snippet of the search that ranked it higher."""
    score, best = Counter(), {}
    for found in (hits, near):
        for i, h in enumerate(found):
            score[h.file] += 1 / (60 + i)
            if h.file not in best or i < best[h.file][0]:
                best[h.file] = (i, h)
    return [best[file][1] for file, _ in score.most_common()]


def find(cfg: Config, ref: str) -> Path:
    """File for an id: the 8 characters, the full session id or a note name."""
    ref = ref.strip().removesuffix(".md")
    if ref in {f"wiki/{n.removesuffix('.md')}" for n in WIKI_SKIP} and (cfg.home / f"{ref}.md").exists():
        return cfg.home / f"{ref}.md"  # not searchable, but whoever edits the wiki needs them
    with closing(connect(cfg)) as db:
        files = [r["file"] for r in db.execute(
            "SELECT file FROM docs WHERE ref = ?1 OR file = ?1 || '.md' OR (length(?1) > 8 AND agent NOT IN ('notes', 'wiki') AND ref = substr(?1, -8))", (ref,))]
    if not files:
        raise BouError(f"No document with id {ref}")
    if len(files) > 1:
        raise BouError("Ambiguous id. Pick one: " + ", ".join(files))
    return cfg.home / files[0]


def show(cfg: Config, ref: str, start: int = 1, lines: int = 0) -> str:
    path = find(cfg, ref)
    if not path.exists():
        raise BouError(f"{path} no longer exists. Run: bou build")
    content = path.read_text(encoding="utf-8").rstrip("\n").split("\n")
    start = max(start, 1)
    end = min(len(content), start - 1 + lines) if lines else len(content)
    out = "\n".join(content[start - 1 : end])
    if end < len(content):
        out += f"\n\n[lines {start}-{end} of {len(content)}; continues at line {end + 1}]"
    return out


def stale_warning(cfg: Config) -> str:
    """Warning when the memory is out of date or the search is limited, shown as the first line of every search."""
    state = cfg.load_state()
    ok = state.get("import_ok_at")
    if errors := state.get("import", {}).get("errors", []) + state.get("build", {}).get("errors", []):
        return f"⚠ The last sync failed ({len(errors)} errors; see: bou status). Last successful import: {ok or 'never'}."
    if not ok or datetime.now() - datetime.fromisoformat(ok) > timedelta(hours=24):
        return f"⚠ The memory has not been updated since {ok or 'never'}. Run: bou sync"
    saved = state.get("backup_ok_at")
    if cfg.backup and (not saved or datetime.now() - datetime.fromisoformat(saved) > timedelta(hours=72)):
        return f"⚠ No backup since {saved or 'ever'}. Run: bou backup"
    return semantic.warning(cfg)


def format_hits(cfg: Config, hits: list[Hit], listing_limit: int = 0) -> str:
    out = [w] if (w := stale_warning(cfg)) else []
    if not hits:
        out.append("No results.")
    for h in hits:
        extra = " · prompts only" if h.partial else ""
        agent = h.agent + (f" ({h.source})" if h.source else "")
        days = h.date[:10] + (f" → {h.updated[:10]}" if h.updated[:10] > h.date[:10] else "")
        where = f" · line {h.line}\n  {h.snippet}" if h.snippet else ""
        out.append(f"[{h.id}] {h.title}\n  {days} · {agent} · {h.project or h.file}{extra}{where}")
    if listing_limit and len(hits) >= listing_limit:
        out.append(f"[first {listing_limit} only: there may be more; raise limit]")
    return "\n\n".join(out)


def as_json(cfg: Config, hits: list[Hit]) -> str:
    return json.dumps({"warning": stale_warning(cfg) or None, "results": [asdict(h) for h in hits]}, ensure_ascii=False, indent=1)
