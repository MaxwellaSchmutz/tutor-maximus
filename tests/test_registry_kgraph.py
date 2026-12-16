"""Course registry, knowledge graph storage and the two seeded courses."""
import sqlite3

import pytest

from tutor import course_math290, course_python, kgraph, registry
from tutor.coredb import CoreDB
from tutor.db import Store
from tutor.goals290 import GOALS, REQUIREMENTS
from tutor.registry import CourseSpec, SkillSpec

GUIDE = {d: d for d in registry.DIMENSIONS}


@pytest.fixture(params=["coredb", "store"])
def db(request, tmp_path):
    return CoreDB(tmp_path / "core" / "core.sqlite3") if request.param == "coredb" else Store(tmp_path / "workspace")


def dump(db):
    return {t: db.rows(f"SELECT * FROM {t} ORDER BY 1,2,3") for t in ("course_profiles", "kg_nodes", "kg_edges", "kg_issues", "kg_builds")}


def node(node_id, label=None, **extra):
    return {"id": node_id, "kind": "concept", "dimension": "conceptual", "label": label or node_id, **extra}


def build(db, course_id, nodes, edges=(), issues=(), origin="extracted", now=10.0):
    with db.transaction() as c:
        return kgraph.apply_build(c, course_id, list(nodes), list(edges), list(issues), origin=origin,
                                  fingerprint=f"fp-{now}", model="demo-fake", now=now)


def candidate(nodes, edges=()):
    return {"nodes": {n["id"]: n for n in nodes}, "edges": list(edges)}


def kinds(issues):
    return sorted(i["kind"] for i in issues)


# --- install -----------------------------------------------------------------

@pytest.mark.parametrize("spec", [course_math290.SPEC, course_python.SPEC], ids=["math290", "python"])
def test_installing_twice_is_a_no_op(db, spec):
    first = registry.install(db, spec, now=100.0)
    assert first == {"added": len(spec.skills), "updated": 0, "retired": 0}
    before = dump(db)
    assert registry.install(db, spec, now=999.0) == {"added": 0, "updated": 0, "retired": 0}
    assert dump(db) == before
    assert len(before["kg_builds"]) == 1 and all(n["updated"] == 100.0 for n in before["kg_nodes"])


def test_install_never_changes_a_node_id_and_retires_instead_of_deleting(db):
    def spec(version, ids, label="Second"):
        skills = tuple(SkillSpec(id=i, label=label if i == "c.b" else i, dimension="conceptual", position=n,
                                 prerequisites=("c.a",) if i != "c.a" else ()) for n, i in enumerate(ids))
        return CourseSpec(id="c", title="C", domain="general", version=version, contract="general", skills=skills, dimension_guide=GUIDE)

    registry.install(db, spec(1, ["c.a", "c.b", "c.c"]), now=1.0)
    assert registry.install(db, spec(2, ["c.a", "c.b"], label="Second, reworded"), now=2.0) == {"added": 0, "updated": 1, "retired": 1}
    rows = {r["id"]: r for r in db.rows("SELECT * FROM kg_nodes")}
    assert set(rows) == {"c.a", "c.b", "c.c"}
    assert rows["c.c"]["status"] == "retired" and rows["c.b"]["label"] == "Second, reworded"
    assert rows["c.a"]["updated"] == 1.0 and rows["c.b"]["created"] == 1.0 and rows["c.b"]["updated"] == 2.0
    g = kgraph.graph(db, "c")
    assert set(g["nodes"]) == {"c.a", "c.b"} and [(e["src"], e["dst"]) for e in g["edges"]] == [("c.b", "c.a")]
    full = kgraph.graph(db, "c", include_retired=True)
    assert set(full["nodes"]) == {"c.a", "c.b", "c.c"}
    assert {(e["src"], e["status"]) for e in full["edges"]} == {("c.b", "active"), ("c.c", "retired")}
    # A skill that returns is the same row again, not a new id.
    assert registry.install(db, spec(3, ["c.a", "c.b", "c.c"], label="Second, reworded"), now=3.0) == {"added": 0, "updated": 1, "retired": 0}
    assert kgraph.graph(db, "c")["nodes"]["c.c"]["created"] == 1.0
    assert db.one("SELECT version FROM course_profiles WHERE course_id='c'") == {"version": 3}


def test_a_spec_with_a_bad_enum_or_unknown_prerequisite_is_rejected(db):
    def spec(**skill):
        base = {"id": "x.a", "label": "A", "dimension": "conceptual"}
        return CourseSpec(id="x", title="X", domain="general", version=1, contract="general",
                          skills=(SkillSpec(**{**base, **skill}),), dimension_guide=GUIDE)

    for bad in (spec(dimension="vibes"), spec(kind="topic"), spec(prerequisites=("x.missing",))):
        with pytest.raises(ValueError):
            registry.install(db, bad)
    with pytest.raises(ValueError):
        registry.register(CourseSpec(id="x", title="X", domain="proofs", version=1, contract="general", skills=(), dimension_guide=GUIDE))
    assert registry.seeded("x") is None


# --- seeded courses ------------------------------------------------------------

def test_math290_graph_has_35_acyclic_skills_and_every_goal_prerequisite_as_an_edge(db):
    registry.install(db, course_math290.SPEC)
    g = kgraph.graph(db, "math290")
    skills = kgraph.skills(g)
    assert len(GOALS) == 35 and [s["id"] for s in skills] == ["m290." + goal[0] for goal in GOALS]
    assert kgraph.validate(g) == []
    edges = {(e["src"], e["dst"], e["kind"]) for e in g["edges"]}
    expected = {("m290." + slug, "m290." + p, "prerequisite") for slug, *_rest, pre, _variations in GOALS for p in pre}
    assert expected and expected <= edges
    for slug, _section, target, topic, _pages, refs, pre, variations in GOALS:
        n = g["nodes"]["m290." + slug]
        assert n["label"] == target and n["origin"] == "seed" and n["confidence"] == "reviewed" and n["status"] == "active"
        assert n["body"]["requirements"] == REQUIREMENTS[slug] and n["body"]["variations"] == variations and n["body"]["exercises"] == refs
        assert n["body"]["budget"]["responses"] == 14 and n["body"]["design"]
        assert ("m290." + slug, "math290." + topic, "part_of") in edges
        assert kgraph.prerequisites(g, n["id"]) == sorted("m290." + p for p in pre)
    concepts = [n for n in g["nodes"].values() if n["kind"] == "concept"]
    assert len(concepts) == 12 and len(g["nodes"]) == 47
    assert {n["id"] for n in concepts if n["dimension"] == "procedural"} == {
        "math290.proof_direct", "math290.proof_contrapositive", "math290.proof_contradiction", "math290.proof_sets", "math290.proof_existence"}
    assert g["nodes"]["m290.image_set_operations"]["dimension"] == "procedural"  # part of a proof topic
    assert g["nodes"]["m290.injectivity_proofs"]["dimension"] == "conceptual"
    assert ("math290.composition", "math290.injectivity", "prerequisite") in edges


def test_math290_walks_follow_prerequisite_direction(db):
    registry.install(db, course_math290.SPEC)
    g = kgraph.graph(db, "math290")
    assert kgraph.prerequisites(g, "m290.inverse_relations") == ["m290.typed_function_checks"]
    assert kgraph.prerequisites(g, "m290.inverse_relations", transitive=True) == ["m290.typed_function_checks", "m290.relation_diagrams"]
    assert kgraph.prerequisites(g, "m290.relation_diagrams", transitive=True) == []
    direct = kgraph.dependents(g, "m290.inverse_relations")
    assert set(direct) == {"m290.image_preimage_computation", "m290.injective_inverse_relation", "m290.finite_iterates"}
    reach = kgraph.dependents(g, "m290.relation_diagrams", transitive=True)
    assert len(reach) == 34 and "m290.relation_diagrams" not in reach and len(set(reach)) == 34
    assert kgraph.prerequisites(g, "m290.no_such_goal") == []


def test_math290_profile_words_the_four_dimensions_for_proofs(db):
    registry.install(db, course_math290.SPEC)
    p = registry.profile(db, "math290")
    assert (p["domain"], p["origin"], p["version"], p["contract"]) == ("proof", "seed", 1, "math290_proof")
    assert set(p["dimension_guide"]) == set(registry.DIMENSIONS)
    assert "definitions" in p["dimension_guide"]["conceptual"] and "valid inferences" in p["dimension_guide"]["procedural"]
    assert "declared with their domains" in p["dimension_guide"]["notation"] and "conclusion" in p["dimension_guide"]["communication"]
    assert p["scope_label"].startswith("Doud")


def test_python_course_has_six_skills_prerequisites_and_the_entrance_tasks(db):
    registry.install(db, course_python.SPEC)
    g = kgraph.graph(db, course_python.COURSE_ID)
    skills = kgraph.skills(g)
    assert [s["id"] for s in skills] == ["py.algorithm", "py.syntax", "py.types", "py.iteration", "py.object_state", "py.recursion"]
    assert [s["label"] for s in skills] == list(course_python.FACTORS)
    assert {s["id"]: s["dimension"] for s in skills} == {
        "py.algorithm": "conceptual", "py.syntax": "notation", "py.types": "procedural",
        "py.iteration": "procedural", "py.object_state": "procedural", "py.recursion": "procedural"}
    assert {(e["src"], e["dst"]) for e in g["edges"]} == {("py.recursion", "py.iteration"), ("py.object_state", "py.types"), ("py.iteration", "py.types")}
    assert all(e["kind"] == "prerequisite" for e in g["edges"])
    assert kgraph.prerequisites(g, "py.recursion", transitive=True) == ["py.iteration", "py.types"]
    assert set(kgraph.dependents(g, "py.types", transitive=True)) == {"py.iteration", "py.object_state", "py.recursion"}
    assert kgraph.validate(g) == []
    p = registry.profile(db, course_python.COURSE_ID)
    assert p["domain"] == "code" and "syntax" in p["dimension_guide"]["notation"]
    assert len(p["diagnostic"]) == 10 == len(course_python.TASKS) == len(course_python.PRIMARY)
    assert all(main in indices for main, (_, _, indices) in zip(course_python.PRIMARY, course_python.TASKS))
    assert all(set(unit["skills"]) <= set(course_python.FACTORS) for unit in course_python.UNITS)
    for n, (task, (title, prompt, indices)) in enumerate(zip(p["diagnostic"], course_python.TASKS)):
        assert (task["id"], task["title"], task["prompt"]) == (f"task:{n}", title, prompt)
        assert task["skills"] == [course_python.IDS[i] for i in indices] and task["factors"] == [course_python.FACTORS[i] for i in indices]
    assert p["diagnostic"][3]["skills"] == ["py.algorithm", "py.syntax", "py.iteration", "py.recursion"]


def test_seeded_lookup_and_general_profile_for_an_unknown_course(db):
    assert registry.seeded("math290") is course_math290.SPEC and registry.seeded("python") is course_python.SPEC
    assert registry.seeded("stats101") is None
    p = registry.profile(db, "stats101")  # tables not even created yet
    assert (p["course_id"], p["domain"], p["contract"], p["version"], p["origin"], p["scope_label"]) == ("stats101", "general", "general", 0, "default", "")
    assert p["dimension_guide"] == registry.GENERAL_GUIDE and set(p["dimension_guide"]) == set(registry.DIMENSIONS)
    registry.ensure_schema(db)
    assert registry.profile(db, "stats101") == p
    # A seeded course that is not installed in this file still reads its reviewed wording.
    assert registry.profile(db, "math290")["domain"] == "proof"
    with db.transaction() as c:
        assert registry.put_profile(c, "stats101", domain="general", contract="general", version=2, origin="extracted",
                                    body={"scope_label": "Chapters 1-3", "dimension_guide": {"notation": "symbols as the notes write them"}}, now=5.0)
        assert not registry.put_profile(c, "stats101", domain="general", contract="general", version=2, origin="extracted",
                                        body={"scope_label": "Chapters 1-3", "dimension_guide": {"notation": "symbols as the notes write them"}}, now=6.0)
        assert registry.profile(c, "stats101")["origin"] == "extracted"
    saved = registry.profile(db, "stats101")
    assert saved["scope_label"] == "Chapters 1-3" and saved["dimension_guide"]["notation"] == "symbols as the notes write them"
    assert saved["dimension_guide"]["conceptual"] == registry.GENERAL_GUIDE["conceptual"]
    assert db.one("SELECT updated FROM course_profiles WHERE course_id='stats101'") == {"updated": 5.0}


# --- validate ------------------------------------------------------------------

def test_validate_accepts_a_clean_candidate_graph():
    g = candidate([node("a", "Mean", origin="extracted", sources=["p1"]), node("b", "Variance", origin="extracted", sources=["p2"])],
                  [{"src": "b", "dst": "a", "kind": "prerequisite", "origin": "extracted", "sources": ["p2"]}])
    assert kgraph.validate(g) == [] and kgraph.validate(g, page_ids={"p1", "p2"}) == []


def test_validate_flags_an_injected_cycle(db):
    registry.install(db, course_python.SPEC)
    g = kgraph.graph(db, "python")
    g["edges"].append({"src": "py.types", "dst": "py.recursion", "kind": "prerequisite", "status": "active", "origin": "seed", "sources": []})
    found = kgraph.validate(g)
    assert kinds(found) == ["cycle"] and found[0]["node_ids"] == ["py.iteration", "py.recursion", "py.types"]
    assert kgraph.prerequisites(g, "py.types", transitive=True) == ["py.recursion", "py.iteration"]  # walk terminates
    loop = candidate([node("a")], [{"src": "a", "dst": "a", "kind": "prerequisite"}])
    assert kinds(kgraph.validate(loop)) == ["cycle"]
    # A retired edge is not part of the graph any more.
    g["edges"][-1]["status"] = "retired"
    assert kgraph.validate(g) == []


def test_validate_flags_a_dangling_edge():
    g = candidate([node("a", "Mean")], [{"src": "a", "dst": "ghost", "kind": "prerequisite"}])
    found = kgraph.validate(g)
    assert kinds(found) == ["dangling"] and found[0]["node_ids"] == ["a", "ghost"] and found[0]["edge"] == ["a", "ghost", "prerequisite"]
    retired = candidate([node("a", "Mean"), node("b", "Median", status="retired")], [{"src": "a", "dst": "b", "kind": "prerequisite"}])
    assert kinds(kgraph.validate(retired)) == ["dangling"]


def test_validate_flags_bad_enums():
    g = candidate([node("a", "Mean", kind="topic"), node("b", "Median", dimension="vibes"), node("c", "Mode", status="maybe"),
                   node("d", "Range", confidence="sure"), node("e", "Spread", origin="guessed")],
                  [{"src": "a", "dst": "b", "kind": "resembles"}])
    found = kgraph.validate(g)
    assert kinds(found) == ["invalid"] * 6
    assert [i["node_ids"] for i in found] == [["a"], ["b"], ["c"], ["d"], ["e"], ["a", "b"]]
    assert "'topic'" in found[0]["detail"] and "'resembles'" in found[5]["detail"]


def test_validate_flags_extracted_rows_without_a_real_source_page():
    nodes = [node("a", "Mean", origin="extracted", sources=[]), node("b", "Median", origin="extracted", sources=["p1"]),
             node("c", "Mode", origin="extracted", sources=["p9"]), node("d", "Range", origin="seed", sources=[]),
             node("e", "Skew", origin="extracted", sources=[], status="missing_prerequisite")]
    edges = [{"src": "b", "dst": "c", "kind": "prerequisite", "origin": "extracted", "sources": []},
             {"src": "b", "dst": "d", "kind": "part_of", "origin": "seed", "sources": []}]
    found = kgraph.validate(candidate(nodes, edges), page_ids={"p1"})
    assert kinds(found) == ["unsupported"] * 3
    assert [(i["node_ids"], i.get("edge")) for i in found] == [(["a"], None), (["c"], None), (["b", "c"], ["b", "c", "prerequisite"])]
    assert "p9" in found[1]["detail"] and found[1]["sources"] == ["p9"]
    # Without the page set only a missing reference can be judged.
    assert [i["node_ids"] for i in kgraph.validate(candidate(nodes, edges))] == [["a"], ["b", "c"]]


def test_validate_flags_a_duplicate_label():
    g = candidate([node("a", "Standard deviation", sources=["p1"]), node("b", "standard   DEVIATION", sources=["p2"]),
                   node("c", "Variance"), node("d", "Standard deviation", status="retired")])
    found = kgraph.validate(g)
    assert kinds(found) == ["duplicate"] and found[0]["node_ids"] == ["a", "b"] and found[0]["sources"] == ["p1", "p2"]


# --- apply_build ---------------------------------------------------------------

def test_apply_build_retires_nodes_and_never_deletes_them(db):
    kgraph.ensure_schema(db)
    first = build(db, "stats", [node("s.mean", "Mean", sources=["p1"]), node("s.var", "Variance", sources=["p2"]), node("s.sd", "Standard deviation", sources=["p2"])],
                  [{"src": "s.var", "dst": "s.mean", "kind": "prerequisite", "sources": ["p2"]},
                   {"src": "s.sd", "dst": "s.var", "kind": "prerequisite", "sources": ["p2"]}], now=10.0)
    assert (first["added"], first["changed"], first["retired"]) == (3, 0, 0)
    second = build(db, "stats", [node("s.mean", "Mean", sources=["p1"]), node("s.var", "Variance", sources=["p2", "p3"])],
                   [{"src": "s.var", "dst": "s.mean", "kind": "prerequisite", "sources": ["p2"]}], now=20.0)
    assert (second["added"], second["changed"], second["retired"]) == (0, 1, 1) and second["build_id"] != first["build_id"]
    rows = {r["id"]: r for r in db.rows("SELECT * FROM kg_nodes")}
    assert set(rows) == {"s.mean", "s.var", "s.sd"} and rows["s.sd"]["status"] == "retired" and rows["s.sd"]["label"] == "Standard deviation"
    assert rows["s.mean"]["updated"] == 10.0 and rows["s.mean"]["build_id"] == first["build_id"]
    assert rows["s.var"]["created"] == 10.0 and rows["s.var"]["updated"] == 20.0
    assert db.one("SELECT COUNT(*) n FROM kg_edges") == {"n": 2}
    assert db.one("SELECT status FROM kg_edges WHERE src='s.sd'") == {"status": "retired"}
    g = kgraph.graph(db, "stats")
    assert set(g["nodes"]) == {"s.mean", "s.var"} and len(g["edges"]) == 1 and g["nodes"]["s.var"]["sources"] == ["p2", "p3"]
    assert g["build"]["id"] == second["build_id"] and g["build"]["origin"] == "extracted" and g["build"]["fingerprint"] == "fp-20.0"
    assert set(kgraph.graph(db, "stats", include_retired=True)["nodes"]) == {"s.mean", "s.var", "s.sd"}
    # A retired node named again comes back under the same id.
    third = build(db, "stats", [node("s.mean", "Mean", sources=["p1"]), node("s.var", "Variance", sources=["p2", "p3"]), node("s.sd", "Standard deviation", sources=["p2"])], now=30.0)
    assert (third["added"], third["changed"], third["retired"]) == (0, 1, 0)
    assert db.one("SELECT status,created FROM kg_nodes WHERE id='s.sd'") == {"status": "active", "created": 10.0}
    assert db.one("SELECT COUNT(*) n FROM kg_builds") == {"n": 3}


def test_an_extracted_build_leaves_seed_rows_alone_and_the_reverse(db):
    registry.install(db, course_python.SPEC, now=1.0)
    seeded = db.rows("SELECT * FROM kg_nodes ORDER BY id")
    done = build(db, "python", [node("py.recursion", "Recursion, rewritten by a model", sources=["p1"]),
                                node("x.base_case", "Base case", sources=["p1"], kind="definition")],
                 [{"src": "x.base_case", "dst": "py.recursion", "kind": "part_of", "sources": ["p1"]}], now=2.0)
    assert (done["added"], done["changed"], done["retired"], done["kept"]) == (1, 0, 0, ["py.recursion"])
    assert [r for r in db.rows("SELECT * FROM kg_nodes ORDER BY id") if r["origin"] == "seed"] == seeded
    g = kgraph.graph(db, "python")
    assert len(kgraph.skills(g)) == 6 and g["nodes"]["x.base_case"]["confidence"] == "machine" and len(g["edges"]) == 4
    # A later extraction without that node retires it; the seed skills and edges stay active.
    assert build(db, "python", [], now=3.0)["retired"] == 1
    g = kgraph.graph(db, "python")
    assert len(g["nodes"]) == 6 and len(g["edges"]) == 3 and all(n["status"] == "active" for n in g["nodes"].values())
    # Reinstalling the seed does not retire extracted rows either.
    build(db, "python", [node("x.base_case", "Base case", sources=["p1"], kind="definition")], now=4.0)
    assert registry.install(db, course_python.SPEC, now=5.0) == {"added": 0, "updated": 0, "retired": 0}
    assert kgraph.graph(db, "python")["nodes"]["x.base_case"]["status"] == "active"


def test_apply_build_rejects_bad_rows_and_rolls_back(db):
    kgraph.ensure_schema(db)
    for nodes, edges, issues in (
            ([node("a", kind="topic")], [], []),
            ([node("a", dimension="vibes")], [], []),
            ([node("a", status="maybe")], [], []),
            ([node("a")], [{"src": "a", "dst": "a", "kind": "resembles"}], []),
            ([node("a")], [], [{"kind": "typo", "node_ids": ["a"], "detail": "x"}])):
        with pytest.raises(ValueError):
            build(db, "stats", nodes, edges, issues)
    with pytest.raises(ValueError):
        build(db, "stats", [node("a")], origin="imagined")
    with pytest.raises(ValueError):  # the good node before the bad one is rolled back with it
        build(db, "stats", [node("good"), node("a", kind="topic")])
    for table in ("kg_nodes", "kg_edges", "kg_issues", "kg_builds"):
        assert db.rows(f"SELECT * FROM {table}") == []
    build(db, "stats", [node("shared")])
    with pytest.raises(ValueError):
        build(db, "other", [node("shared")])
    assert db.one("SELECT course_id FROM kg_nodes WHERE id='shared'") == {"course_id": "stats"}


def test_issues_are_stored_listed_and_resolved_when_not_raised_again(db):
    kgraph.ensure_schema(db)
    nodes = [node("s.a", "Median", sources=["p1"]), node("s.b", "Median (alt)", sources=["p2"])]
    clash = {"kind": "contradiction", "node_ids": ["s.a", "s.b"], "detail": "two definitions disagree", "sources": ["p1", "p2"]}
    first = build(db, "stats", nodes, issues=[clash], now=10.0)
    assert first["issues"] == {"contradiction": 1}
    g = kgraph.graph(db, "stats")
    assert [(i["kind"], i["node_ids"], i["sources"], i["status"]) for i in g["issues"]] == [("contradiction", ["s.a", "s.b"], ["p1", "p2"], "open")]
    build(db, "stats", nodes, issues=[clash], now=20.0)  # raised again: still one row
    assert db.one("SELECT COUNT(*) n FROM kg_issues") == {"n": 1} and len(kgraph.graph(db, "stats")["issues"]) == 1
    registry.install(db, CourseSpec(id="stats", title="S", domain="general", version=1, contract="general", dimension_guide=GUIDE,
                                    skills=(SkillSpec(id="s.skill", label="Summaries", dimension="conceptual"),)), now=25.0)
    assert len(kgraph.graph(db, "stats")["issues"]) == 1  # a seed install does not close extraction issues
    build(db, "stats", nodes, now=30.0)
    assert kgraph.graph(db, "stats")["issues"] == []
    closed = kgraph.graph(db, "stats", include_retired=True)["issues"]
    assert [(i["id"], i["status"]) for i in closed] == [(kgraph.issue_id("stats", "contradiction", ["s.b", "s.a"], "two definitions disagree"), "resolved")]


def test_graph_reads_through_an_open_connection_and_an_empty_file(tmp_path):
    db = CoreDB(tmp_path / "empty.sqlite3")
    assert kgraph.graph(db, "nothing") == {"course_id": "nothing", "nodes": {}, "edges": [], "issues": [], "build": None}
    with db.transaction() as c:
        kgraph.apply_build(c, "stats", [node("s.a", "Mean", sources=["p1"])], [], [], origin="extracted", fingerprint="f", model=None, now=1.0)
        assert isinstance(c, sqlite3.Connection) and set(kgraph.graph(c, "stats")["nodes"]) == {"s.a"}
    assert set(kgraph.graph(db, "stats")["nodes"]) == {"s.a"}


def test_ensure_schema_accepts_a_connection_and_changes_nothing_that_exists(tmp_path):
    store = Store(tmp_path / "workspace")
    before = {r["name"]: r["sql"] for r in store.rows("SELECT name, sql FROM sqlite_master")}
    with store.transaction() as c:
        kgraph.ensure_schema(c)
        registry.ensure_schema(c)
    kgraph.ensure_schema(store)
    after = {r["name"]: r["sql"] for r in store.rows("SELECT name, sql FROM sqlite_master")}
    assert {k: after[k] for k in before} == before                           # every earlier table is untouched
    added = {name for name in set(after) - set(before) if not name.startswith("sqlite_autoindex")}
    assert added == {"kg_nodes", "kg_edges", "kg_issues", "kg_builds", "kg_merge_cache", "course_profiles"}


def test_walks_follow_uncertain_links_but_not_unsupported_or_retired_ones():
    def edge(src, dst, status):
        return {"src": src, "dst": dst, "kind": "prerequisite", "status": status}

    g = candidate([node(i) for i in "abcde"], [edge("b", "a", "active"), edge("c", "a", "uncertain"),
                                                edge("d", "a", "unsupported"), edge("e", "a", "retired"),
                                                {"src": "e", "dst": "b", "kind": "part_of", "status": "active"}])
    assert kgraph.dependents(g, "a") == ["b", "c"]
    assert kgraph.prerequisites(g, "c") == ["a"] and kgraph.prerequisites(g, "d") == [] and kgraph.prerequisites(g, "e") == []


# --- public_view ---------------------------------------------------------------

def test_public_view_omits_design_and_private_keys(db):
    registry.install(db, course_math290.SPEC)
    g = kgraph.graph(db, "math290")
    view = kgraph.public_view(g)
    assert set(view) == {"course_id", "nodes", "edges", "issues", "build"} and len(view["nodes"]) == 47
    assert [n["id"] for n in view["nodes"][:2]] == ["m290.relation_diagrams", "m290.relation_domain_proofs"]
    for n in view["nodes"]:
        assert "design" not in n["body"]
    private = [n["body"]["design"] for n in g["nodes"].values() if n["kind"] == "skill"]
    assert len(private) == 35 and all(private)
    text = repr(view)
    assert not any(design in text for design in private)
    assert view["nodes"][0]["body"]["requirements"] == REQUIREMENTS["relation_diagrams"]
    assert g["nodes"]["m290.relation_diagrams"]["body"]["design"]  # the stored graph is not mutated
    assert view["build"]["origin"] == "seed" and "fingerprint" not in view["build"]


def test_public_view_strips_nested_private_keys_and_pages_the_caller_cannot_show():
    g = candidate([node("a", "Mean", sources=["p1", "key7"], position=1,
                        body={"summary": "average", "private_answer": "SECRET-A", "design": "SECRET-B",
                              "parts": [{"text": "shown", "private_note": "SECRET-C"}], "nested": {"design": "SECRET-D", "ok": 1}})],
                  [{"src": "a", "dst": "a2", "kind": "example_of", "sources": ["key7"]}])
    g["issues"] = [{"id": "i1", "kind": "unsupported", "node_ids": ["a"], "detail": "no page", "sources": ["key7", "p1"], "status": "open"}]
    plain = kgraph.public_view(g)
    assert plain["nodes"][0]["body"] == {"summary": "average", "parts": [{"text": "shown"}], "nested": {"ok": 1}}
    assert "SECRET" not in repr(plain) and plain["nodes"][0]["sources"] == ["p1", "key7"] and "pages" not in plain["nodes"][0]
    assert plain["build"] is None
    pages = {"p1": {"id": "p1", "name": "notes.txt", "page": 1}}
    for lookup in (pages, pages.get):
        shown = kgraph.public_view(g, lookup)
        assert shown["nodes"][0]["sources"] == ["p1"] and shown["nodes"][0]["pages"] == [pages["p1"]]
        assert shown["edges"][0]["sources"] == [] and shown["edges"][0]["pages"] == []
        assert shown["issues"][0]["sources"] == ["p1"] and "key7" not in repr(shown)
    assert g["nodes"]["a"]["sources"] == ["p1", "key7"] and "private_answer" in g["nodes"]["a"]["body"]
