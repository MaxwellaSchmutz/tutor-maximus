"""Knowledge graph storage: typed nodes, typed edges, open issues and build history.

One graph per course in one SQLite file. Rows are upserted by id and never deleted:
a node or edge missing from a newer build of the same origin is marked 'retired', so
evidence recorded against it keeps its target. A build only ever retires or rewrites
rows of its own origin, so reviewed seed skills survive any extraction.
"""
import hashlib
import json
import sqlite3
import time

from .db import dumps, uid
from .registry import DIMENSIONS, EDGE_KINDS, NODE_KINDS, ORIGINS

NODE_STATUS = ("active", "uncertain", "unsupported", "missing_prerequisite", "retired")
EDGE_STATUS = ("active", "uncertain", "unsupported", "retired")
CONFIDENCE = ("reviewed", "machine", "machine_visual_unconfirmed")
# 'invalid' (bad enum) and 'dangling' (edge endpoint absent) are structural findings of validate().
ISSUE_KINDS = ("contradiction", "missing_prerequisite", "unsupported", "uncertain_extraction", "cycle", "duplicate",
               "invalid", "dangling")
# A prerequisite link is followed unless it is retired or has no supporting page (tutor.selector uses the same rule).
DEAD_EDGES = ("retired", "unsupported")
PRIVATE_KEYS = ("design",)
PRIVATE_PREFIX = "private_"

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS kg_nodes(
  id TEXT PRIMARY KEY, course_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  dimension TEXT NOT NULL,
  label TEXT NOT NULL, body TEXT NOT NULL DEFAULT '{}',
  sources TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'active',
  confidence TEXT NOT NULL DEFAULT 'reviewed',
  origin TEXT NOT NULL,
  position INTEGER NOT NULL DEFAULT 0, build_id TEXT, created REAL, updated REAL)""",
    """CREATE TABLE IF NOT EXISTS kg_edges(
  course_id TEXT NOT NULL, src TEXT NOT NULL, dst TEXT NOT NULL,
  kind TEXT NOT NULL,
  sources TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'active',
  origin TEXT NOT NULL, build_id TEXT, created REAL,
  PRIMARY KEY(course_id,src,dst,kind))""",
    """CREATE TABLE IF NOT EXISTS kg_issues(
  id TEXT PRIMARY KEY, course_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  node_ids TEXT NOT NULL, detail TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'open', build_id TEXT, created REAL)""",
    """CREATE TABLE IF NOT EXISTS kg_builds(
  id TEXT PRIMARY KEY, course_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
  model TEXT, status TEXT NOT NULL, summary TEXT NOT NULL, created REAL)""",
    "CREATE TABLE IF NOT EXISTS kg_merge_cache(hash TEXT PRIMARY KEY, body TEXT NOT NULL)",
)


def _ddl(c):
    for statement in SCHEMA:
        c.execute(statement)


def ensure_schema(db):
    """Additive only: creates the five kg_* tables when absent. db is a DbLike or an open connection."""
    if isinstance(db, sqlite3.Connection):
        return _ddl(db)
    with db.connect() as c:
        _ddl(c)


def _read(db, sql, args):
    try:
        if isinstance(db, sqlite3.Connection):
            return [tuple(r) for r in db.execute(sql, args).fetchall()]
        with db.connect() as c:
            return [tuple(r) for r in c.execute(sql, args).fetchall()]
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return []


NODE_COLUMNS = "id,course_id,kind,dimension,label,body,sources,status,confidence,origin,position,build_id,created,updated"


def _node(row):
    node = dict(zip(NODE_COLUMNS.split(","), row))
    node["body"], node["sources"] = json.loads(node["body"]), json.loads(node["sources"])
    return node


def graph(db, course_id, include_retired=False):
    """Load one course's graph. db is a DbLike or an open connection.

    Without include_retired: retired nodes, retired edges, edges touching a retired node
    and closed issues are left out. 'build' is the most recent build row or None.
    """
    every = [_node(r) for r in _read(db, f"SELECT {NODE_COLUMNS} FROM kg_nodes WHERE course_id=? ORDER BY position,id", (course_id,))]
    gone = {n["id"] for n in every if n["status"] == "retired"}
    nodes = {n["id"]: n for n in every if include_retired or n["id"] not in gone}
    edges = []
    for src, dst, kind, sources, status, origin, build_id, created in _read(
            db, "SELECT src,dst,kind,sources,status,origin,build_id,created FROM kg_edges WHERE course_id=? ORDER BY src,dst,kind", (course_id,)):
        if include_retired or (status != "retired" and src not in gone and dst not in gone):
            edges.append({"src": src, "dst": dst, "kind": kind, "sources": json.loads(sources), "status": status,
                          "origin": origin, "build_id": build_id, "created": created})
    issues = []
    for iid, kind, node_ids, detail, sources, status, build_id, created in _read(
            db, "SELECT id,kind,node_ids,detail,sources,status,build_id,created FROM kg_issues WHERE course_id=? ORDER BY created,id", (course_id,)):
        if include_retired or status == "open":
            issues.append({"id": iid, "kind": kind, "node_ids": json.loads(node_ids), "detail": detail,
                           "sources": json.loads(sources), "status": status, "build_id": build_id, "created": created})
    last = _read(db, "SELECT id,fingerprint,model,status,summary,created FROM kg_builds WHERE course_id=? ORDER BY created DESC, rowid DESC LIMIT 1", (course_id,))
    build = None
    if last:
        build = dict(zip(("id", "fingerprint", "model", "status", "summary", "created"), last[0]))
        build["summary"] = json.loads(build["summary"])
        build["origin"] = build["summary"].get("origin")
    return {"course_id": course_id, "nodes": nodes, "edges": edges, "issues": issues, "build": build}


def skills(g):
    """Assessable skill nodes in course order."""
    return sorted((n for n in g["nodes"].values() if n.get("kind") == "skill" and n.get("status") != "retired"),
                  key=lambda n: (n.get("position", 0), n["id"]))


def _walk(g, node_id, transitive, forward):
    near, far = ("src", "dst") if forward else ("dst", "src")
    links = {}
    for e in g["edges"]:
        if e.get("kind") == "prerequisite" and e.get("status", "active") not in DEAD_EDGES:
            links.setdefault(e[near], []).append(e[far])
    out, queue = [], list(links.get(node_id, ()))
    while queue:
        current = queue.pop(0)
        if current == node_id or current in out:
            continue
        out.append(current)
        if transitive:
            queue.extend(links.get(current, ()))
    return out


def prerequisites(g, node_id, transitive=False):
    """Ids node_id requires, nearest first. Retired and unsupported prerequisite edges are not followed."""
    return _walk(g, node_id, transitive, True)


def dependents(g, node_id, transitive=False):
    """Ids that require node_id, nearest first."""
    return _walk(g, node_id, transitive, False)


def _signature(label):
    from .reserved import signature  # deferred: reserved pulls in the PDF library
    return signature(label or "")


def _cycles(ids, links):
    """Strongly connected components with a cycle, as sorted id lists (iterative Tarjan)."""
    index, low, on, stack, found, count = {}, {}, set(), [], [], 0
    for root in sorted(ids):
        if root in index:
            continue
        work = [(root, iter(sorted(links.get(root, ()))))]
        index[root] = low[root] = count
        count += 1
        stack.append(root)
        on.add(root)
        while work:
            node, rest = work[-1]
            step = next(rest, None)
            if step is None:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    group = []
                    while True:
                        member = stack.pop()
                        on.discard(member)
                        group.append(member)
                        if member == node:
                            break
                    if len(group) > 1 or node in links.get(node, ()):
                        found.append(sorted(group))
            elif step not in index:
                index[step] = low[step] = count
                count += 1
                stack.append(step)
                on.add(step)
                work.append((step, iter(sorted(links.get(step, ())))))
            elif step in on:
                low[node] = min(low[node], index[step])
    return sorted(found)


def validate(g, page_ids=None):
    """Deterministic structural checks; no model call. Returns issue dicts, [] when clean.

    Each issue is {'kind', 'node_ids', 'detail', 'sources'} (edge findings add 'edge').
    g may be a stored graph or a candidate one not yet applied. page_ids, when given, is
    the set of real source page ids for the course. Reviewed seed rows need no page.
    """
    out = []

    def issue(kind, node_ids, detail, sources=(), edge=None):
        found = {"kind": kind, "node_ids": list(node_ids), "detail": detail, "sources": list(sources)}
        if edge:
            found["edge"] = [edge.get("src"), edge.get("dst"), edge.get("kind")]
        out.append(found)

    def unsupported(sources):
        if not sources:
            return "no source page"
        missing = [s for s in sources if page_ids is not None and s not in page_ids]
        return f"unknown source page {missing[0]}" if missing else ""

    nodes = {i: n for i, n in g["nodes"].items() if n.get("status") != "retired"}
    edges = [e for e in g["edges"] if e.get("status", "active") != "retired"]
    for node_id in sorted(nodes):
        node = nodes[node_id]
        for field, allowed in (("kind", NODE_KINDS), ("dimension", DIMENSIONS), ("status", NODE_STATUS),
                               ("confidence", CONFIDENCE), ("origin", ORIGINS)):
            if node.get(field, allowed[0]) not in allowed:
                issue("invalid", [node_id], f"{field} {node.get(field)!r} is not one of {', '.join(allowed)}")
        if node.get("origin") == "extracted" and node.get("status") != "missing_prerequisite":
            why = unsupported(node.get("sources") or [])
            if why:
                issue("unsupported", [node_id], f"extracted node has {why}", node.get("sources") or [])
    links = {}
    for e in sorted(edges, key=lambda e: (str(e.get("src")), str(e.get("dst")), str(e.get("kind")))):
        ends = [e.get("src"), e.get("dst")]
        if e.get("kind") not in EDGE_KINDS:
            issue("invalid", ends, f"edge kind {e.get('kind')!r} is not one of {', '.join(EDGE_KINDS)}", edge=e)
        if e.get("status", "active") not in EDGE_STATUS:
            issue("invalid", ends, f"edge status {e.get('status')!r} is not one of {', '.join(EDGE_STATUS)}", edge=e)
        absent = [end for end in ends if end not in nodes]
        if absent:
            issue("dangling", ends, f"edge endpoint {absent[0]} is not a current node", edge=e)
        elif e.get("kind") in ("prerequisite", "part_of"):
            links.setdefault(e["kind"], {}).setdefault(e["src"], set()).add(e["dst"])
        if e.get("origin") == "extracted":
            why = unsupported(e.get("sources") or [])
            if why:
                issue("unsupported", ends, f"extracted edge has {why}", e.get("sources") or [], edge=e)
    for kind in ("prerequisite", "part_of"):
        for group in _cycles(nodes, links.get(kind, {})):
            issue("cycle", group, f"{kind} cycle: " + " -> ".join(group + group[:1]))
    labels = {}
    for node_id in sorted(nodes):
        labels.setdefault(_signature(nodes[node_id].get("label")), []).append(node_id)
    for signature, group in sorted(labels.items()):
        if len(group) > 1:
            issue("duplicate", group, f"{len(group)} nodes share the label {nodes[group[0]].get('label')!r}",
                  sorted({s for i in group for s in nodes[i].get("sources") or []}))
    return out


def issue_id(course_id, kind, node_ids, detail):
    raw = dumps([course_id, kind, sorted(str(i) for i in node_ids), detail])
    return "kgi_" + hashlib.sha256(raw.encode()).hexdigest()[:20]


def apply_build(c, course_id, nodes, edges, issues, *, origin, fingerprint, model, now):
    """Persist one build on the caller's connection (commits with the caller's transaction).

    nodes: [{id, kind, dimension, label, body?, sources?, status?, confidence?, position?}]
    edges: [{src, dst, kind, sources?, status?}]
    issues: [{kind, node_ids, detail, sources?, id?, status?}]
    Nothing is deleted. Rows of this origin that the build no longer names become 'retired'
    (issues become 'resolved'); rows of the other origin are left exactly as they are, so a
    node id owned by a reviewed seed is not rewritten by an extraction (listed in 'kept').
    Returns {'build_id', 'added', 'changed', 'retired', 'kept', 'issues': {kind: n}}.
    """
    if origin not in ORIGINS:
        raise ValueError(f"unknown origin {origin!r}")
    now = time.time() if now is None else now
    _ddl(c)
    build_id = uid("kgb_")
    added = changed = retired = 0
    kept, named = [], set()
    confidence = "reviewed" if origin == "seed" else "machine"
    for node in nodes:
        for field, allowed in (("kind", NODE_KINDS), ("dimension", DIMENSIONS)):
            if node[field] not in allowed:
                raise ValueError(f"{field} {node[field]!r} on node {node['id']}")
        new = (node["kind"], node["dimension"], node["label"], dumps(node.get("body") or {}),
               dumps(list(node.get("sources") or [])), node.get("status", "active"),
               node.get("confidence", confidence), int(node.get("position", 0)))
        if new[5] not in NODE_STATUS or new[6] not in CONFIDENCE:
            raise ValueError(f"bad status or confidence on node {node['id']}")
        named.add(node["id"])
        old = c.execute("SELECT course_id,origin,kind,dimension,label,body,sources,status,confidence,position FROM kg_nodes WHERE id=?",
                        (node["id"],)).fetchone()
        if old is None:
            c.execute("INSERT INTO kg_nodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (node["id"], course_id, *new[:7], origin, new[7], build_id, now, now))
            added += 1
        elif old[0] != course_id:
            raise ValueError(f"node id {node['id']} already belongs to course {old[0]}")
        elif old[1] != origin:
            kept.append(node["id"])
        elif tuple(old[2:]) != new:
            c.execute("UPDATE kg_nodes SET kind=?,dimension=?,label=?,body=?,sources=?,status=?,confidence=?,position=?,build_id=?,updated=? WHERE id=?",
                      (*new, build_id, now, node["id"]))
            changed += 1
    for (node_id,) in c.execute("SELECT id FROM kg_nodes WHERE course_id=? AND origin=? AND status!='retired'", (course_id, origin)).fetchall():
        if node_id not in named:
            c.execute("UPDATE kg_nodes SET status='retired',build_id=?,updated=? WHERE id=?", (build_id, now, node_id))
            retired += 1
    linked = set()
    for edge in edges:
        if edge["kind"] not in EDGE_KINDS or edge.get("status", "active") not in EDGE_STATUS:
            raise ValueError(f"bad kind or status on edge {edge['src']} -> {edge['dst']}")
        key = (course_id, edge["src"], edge["dst"], edge["kind"])
        new = (dumps(list(edge.get("sources") or [])), edge.get("status", "active"))
        linked.add(key[1:])
        old = c.execute("SELECT origin,sources,status FROM kg_edges WHERE course_id=? AND src=? AND dst=? AND kind=?", key).fetchone()
        if old is None:
            c.execute("INSERT INTO kg_edges VALUES (?,?,?,?,?,?,?,?,?)", (*key, *new, origin, build_id, now))
        elif old[0] == origin and tuple(old[1:]) != new:
            c.execute("UPDATE kg_edges SET sources=?,status=?,build_id=? WHERE course_id=? AND src=? AND dst=? AND kind=?",
                      (*new, build_id, *key))
    for src, dst, kind in c.execute("SELECT src,dst,kind FROM kg_edges WHERE course_id=? AND origin=? AND status!='retired'", (course_id, origin)).fetchall():
        if (src, dst, kind) not in linked:
            c.execute("UPDATE kg_edges SET status='retired',build_id=? WHERE course_id=? AND src=? AND dst=? AND kind=?",
                      (build_id, course_id, src, dst, kind))
    counts, raised = {}, set()
    for found in issues:
        if found["kind"] not in ISSUE_KINDS:
            raise ValueError(f"unknown issue kind {found['kind']!r}")
        iid = found.get("id") or issue_id(course_id, found["kind"], found["node_ids"], found["detail"])
        raised.add(iid)
        counts[found["kind"]] = counts.get(found["kind"], 0) + 1
        c.execute("""INSERT INTO kg_issues VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            status=excluded.status,sources=excluded.sources,build_id=excluded.build_id""",
                  (iid, course_id, found["kind"], dumps(list(found["node_ids"])), found["detail"],
                   dumps(list(found.get("sources") or [])), found.get("status", "open"), build_id, now))
    # An open issue of an earlier build of this origin that the new build did not raise again is resolved.
    for iid, earlier in c.execute("""SELECT i.id,b.summary FROM kg_issues i JOIN kg_builds b ON b.id=i.build_id
            WHERE i.course_id=? AND i.status='open'""", (course_id,)).fetchall():
        if iid not in raised and json.loads(earlier).get("origin") == origin:
            c.execute("UPDATE kg_issues SET status='resolved' WHERE id=?", (iid,))
    summary = {"origin": origin, "added": added, "changed": changed, "retired": retired, "kept": kept, "issues": counts}
    c.execute("INSERT INTO kg_builds VALUES (?,?,?,?,?,?,?)", (build_id, course_id, fingerprint, model, "complete", dumps(summary), now))
    return {"build_id": build_id, **summary}


def _public(value):
    if isinstance(value, dict):
        return {k: _public(v) for k, v in value.items() if k not in PRIVATE_KEYS and not str(k).startswith(PRIVATE_PREFIX)}
    if isinstance(value, list):
        return [_public(v) for v in value]
    return value


def hide_pages(g, hidden):
    """g without whatever rests only on the given source pages. Pure; nothing is written.

    For material set aside after a build. An extracted node whose every source page is hidden
    is left out together with its links; one that also rests on other pages keeps those
    pages and loses its summary, which may have been worded from the hidden text. Extracted
    links and issues that cite a hidden page are left out. Seed rows are untouched. Taking
    the material back in restores the view at once, with no rebuild.
    """
    hidden = set(hidden or ())
    if not hidden:
        return g
    nodes = {}
    for nid, node in g["nodes"].items():
        sources = node.get("sources") or []
        if node.get("origin") == "extracted" and any(s in hidden for s in sources):
            left = [s for s in sources if s not in hidden]
            if not left:
                continue
            node = dict(node, sources=left, body={k: v for k, v in (node.get("body") or {}).items() if k != "summary"})
        nodes[nid] = node
    edges = []
    for edge in g["edges"]:
        if edge["src"] not in nodes or edge["dst"] not in nodes:
            continue
        sources = edge.get("sources") or []
        if edge.get("origin") == "extracted" and any(s in hidden for s in sources):
            left = [s for s in sources if s not in hidden]
            if not left:
                continue
            edge = dict(edge, sources=left)
        edges.append(edge)
    issues = [i for i in g.get("issues", []) if not any(s in hidden for s in i.get("sources") or [])
              and (not i.get("node_ids") or any(n in nodes for n in i["node_ids"]))]
    return dict(g, nodes=nodes, edges=edges, issues=issues)


def public_view(g, page_lookup=None):
    """The learner-visible graph: {'course_id', 'nodes': [...], 'edges', 'issues', 'build'}.

    Body keys 'design' and anything starting 'private_' are removed at every depth.
    page_lookup (a dict or callable from source page id to a public description) adds
    'pages' to each node, edge and issue; a page it does not know is dropped from
    'sources' too, so a page the caller may not show never appears.
    """
    def look(page_id):
        return page_lookup(page_id) if callable(page_lookup) else page_lookup.get(page_id)

    def cited(row):
        row = dict(row)
        if page_lookup is not None:
            pages = [(s, look(s)) for s in row.get("sources") or []]
            row["sources"] = [s for s, page in pages if page is not None]
            row["pages"] = [page for _, page in pages if page is not None]
        return row

    nodes = []
    for node in sorted(g["nodes"].values(), key=lambda n: (n.get("position", 0), n["id"])):
        node = cited(node)
        node["body"] = _public(node.get("body") or {})
        nodes.append(node)
    build = g.get("build")
    if build:
        build = {k: build.get(k) for k in ("id", "status", "origin", "created")}
    return {"course_id": g.get("course_id"), "nodes": nodes, "edges": [cited(e) for e in g["edges"]],
            "issues": [cited(i) for i in g.get("issues", [])], "build": build}
