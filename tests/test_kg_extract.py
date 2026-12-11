"""Knowledge extraction from saved source maps: every check the application owns.

All material here is synthetic. The model is tutor.demo_provider.DemoProvider with
scripted answers; nothing touches the network or the operator's data.
"""
import hashlib
import importlib.util
import json
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tutor import demo_provider, goals290, kgraph, ledger, registry
from tutor.context_upload import ContextUploads, create_context_router
from tutor.curriculum import init_curriculum, topic_record
from tutor.db import Store, dumps
from tutor.demo_provider import DemoProvider
from tutor.kg_extract import EXTRACT_VERSION, KnowledgeBuilder, node_id
from tutor.learning import Learning
from tutor.registry import CourseSpec, SkillSpec
from tutor.source_digest import SourceDigests
from tutor.sources import Sources

COURSE = "stats"
KEY_CANARY = "KEYCANARY-the-answer-is-forty-two"
WORK_CANARY = "WORKCANARY-my-own-attempt"
ASIDE_CANARY = "ASIDECANARY-set-aside"


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path)
    Sources(store)
    uploads = ContextUploads(store)
    idle = DemoProvider()
    digests = SourceDigests(store, idle, idle)
    uploads.digests = digests
    store.execute("INSERT INTO courses(id,title,goal,scope,deadline,minutes,created) VALUES (?,?,?,?,?,?,?)",
                  (COURSE, "Intro Statistics", "Describe data", "Chapters 1-2", "", 30, 0))
    yield store, uploads, digests
    digests.close()


def add_source(store, source_id, role, pages, deferred=False, course=COURSE):
    """Save one synthetic source with its pages and index units. pages: [{'text', 'topics', 'definitions', 'visual'}]."""
    with store.transaction() as c:
        c.execute("INSERT INTO course_sources VALUES (?,?,?,?,?,?,?,?,?)",
                  (source_id, course, source_id + ".txt", role, source_id + ".txt", "hash-" + source_id, len(pages),
                   dumps({"title": source_id, "authors": "", "kind": "text", "context_upload": True, "scanned_pages": [], "deferred": deferred}), 1.0))
        for n, page in enumerate(pages, 1):
            page_id, text = f"{source_id}:{n}", page.get("text", "")
            c.execute("INSERT INTO source_pages VALUES (?,?,?,?,?,?,?)", (page_id, source_id, n, str(n), "", text, 0))
            part = page_id + ("@visual" if page.get("visual") else "@0")
            body = {"id": part, "page_id": page_id, "summary": text[:200],
                    "reading_status": "machine_visual_unconfirmed" if page.get("visual") else "extracted_text",
                    "topics": page.get("topics", []), "definitions": page.get("definitions", []), "exercise_refs": [], "uncertainties": []}
            mark = hashlib.sha256(dumps(body).encode()).hexdigest()
            c.execute("INSERT INTO source_digest_units VALUES (?,?,?,?,?)", (source_id, part, mark, page_id, dumps(body)))
            c.execute("INSERT INTO source_digest_parts VALUES (?,?,?)", (source_id, part, mark))


def proposer(extra=None):
    """A scripted kg_consolidate: one node per topic of each unit, citing that unit's page. extra(node) may edit it."""
    def answer(context):
        nodes = []
        for unit in context["units"]:
            for topic in unit["topics"]:
                kind, _, label = topic.rpartition("|")
                node = {"label": label, "kind": kind or "concept", "dimension": "conceptual",
                        "summary": (unit["definitions"] or [unit["summary"]])[0], "sources": [unit["page_id"]], "requires": []}
                if extra:
                    extra(node)
                nodes.append(node)
        return {"nodes": nodes, "expectations": []}
    return answer


def builder(env, **script):
    store, _, digests = env
    ai = DemoProvider({"kg_consolidate": proposer(), **script})
    return KnowledgeBuilder(store, ai, digests), ai


def by_label(g):
    return {n["label"]: n for n in g["nodes"].values()}


def purposes(ai):
    return [purpose for purpose, _ in ai.calls]


TWO_MEDIANS = (
    ("notes_a", [{"text": "The median is the middle value of the sorted data.", "topics": ["definition|Median"],
                  "definitions": ["The median is the middle value of the sorted data."]}]),
    ("notes_b", [{"text": "The median is the most frequent value in the data.", "topics": ["definition|Median"],
                  "definitions": ["The median is the most frequent value in the data."]}]),
)


# --- (g) contradictory extraction -------------------------------------------------------------

def test_contradictory_definitions_open_a_contradiction_issue_and_both_pages_stay_citable(env):
    store = env[0]
    for source_id, pages in TWO_MEDIANS:
        add_source(store, source_id, "notes", pages)
    seen = []

    def check(context):
        seen.append(context)
        return {"verdict": "conflict", "quotes": ["middle value of the sorted data", "most frequent value in the data",
                                                  "a passage that appears in neither source"]}

    build, ai = builder(env, kg_conflict_check=check)
    done = build.build(COURSE)
    assert done["status"] == "complete" and done["issues"] == {"contradiction": 1}
    assert len(seen) == 1 and {s["page_id"] for s in seen[0]["statements"]} == {"notes_a:1", "notes_b:1"}
    g = kgraph.graph(store, COURSE)
    median = by_label(g)["Median"]
    assert median["sources"] == ["notes_a:1", "notes_b:1"] and median["origin"] == "extracted"
    (issue,) = g["issues"]
    assert issue["kind"] == "contradiction" and issue["status"] == "open" and issue["node_ids"] == [median["id"]]
    assert sorted(issue["sources"]) == ["notes_a:1", "notes_b:1"]
    assert "middle value of the sorted data" in issue["detail"] and "most frequent value in the data" in issue["detail"]
    assert "appears in neither source" not in issue["detail"]  # a quote that is not literal is dropped
    excerpts = {r["id"]: r["text"] for r in store.rows("SELECT id,text FROM source_pages")}
    view = kgraph.public_view(g, excerpts)
    assert view["issues"][0]["pages"] == [excerpts["notes_a:1"], excerpts["notes_b:1"]]
    assert next(n for n in view["nodes"] if n["label"] == "Median")["pages"] == [excerpts["notes_a:1"], excerpts["notes_b:1"]]


@pytest.mark.parametrize("answer,expected", [
    ({"verdict": "consistent", "quotes": []}, {}),
    ({"verdict": "uncertain", "quotes": []}, {"uncertain_extraction": 1}),
    ({"verdict": "definitely fine"}, {"uncertain_extraction": 1}),
    ("not an object", {"uncertain_extraction": 1}),
])
def test_conflict_check_answers_other_than_consistent_stay_open(env, answer, expected):
    for source_id, pages in TWO_MEDIANS:
        add_source(env[0], source_id, "notes", pages)
    build, _ = builder(env, kg_conflict_check=lambda context: answer)
    assert build.build(COURSE)["issues"] == expected
    assert [i["status"] for i in kgraph.graph(env[0], COURSE)["issues"]] == ["open"] * len(expected)


def test_conflict_check_fails_closed_when_the_model_is_unavailable(env):
    store, _, digests = env
    for source_id, pages in TWO_MEDIANS:
        add_source(store, source_id, "notes", pages)
    ai = DemoProvider({"kg_consolidate": proposer()}, fail={"kg_conflict_check"})
    done = KnowledgeBuilder(store, ai, digests).build(COURSE)
    assert done["status"] == "complete" and done["issues"] == {"uncertain_extraction": 1}
    (issue,) = kgraph.graph(store, COURSE)["issues"]
    assert issue["kind"] == "uncertain_extraction" and sorted(issue["sources"]) == ["notes_a:1", "notes_b:1"]


def test_one_source_alone_needs_no_conflict_check(env):
    add_source(env[0], *TWO_MEDIANS[0][:1], "notes", TWO_MEDIANS[0][1])
    build, ai = builder(env)
    assert build.build(COURSE)["issues"] == {}
    assert purposes(ai) == ["kg_consolidate"]


# --- page references --------------------------------------------------------------------------

def test_a_prerequisite_claim_without_a_page_reference_is_unsupported_and_not_followed(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "Mean of a sample.", "topics": ["skill|Mean"]},
                                       {"text": "Variance uses the mean.", "topics": ["skill|Variance"]},
                                       {"text": "Standard deviation is the root of the variance.", "topics": ["skill|Standard deviation"]}])

    def claims(node):
        if node["label"] == "Variance":
            node["requires"] = [{"label": "Mean", "sources": []}]  # asserted with no page behind it
        if node["label"] == "Standard deviation":
            node["requires"] = ["Variance"]  # drawn from the unit the node cites

    build, _ = builder(env, kg_consolidate=proposer(claims))
    done = build.build(COURSE)
    g = kgraph.graph(store, COURSE)
    ids = {label: n["id"] for label, n in by_label(g).items()}
    edges = {(e["src"], e["dst"]): e for e in g["edges"]}
    bare, cited = edges[(ids["Variance"], ids["Mean"])], edges[(ids["Standard deviation"], ids["Variance"])]
    assert bare["status"] == "unsupported" and bare["sources"] == [] and bare["kind"] == "prerequisite"
    assert cited["status"] == "active" and cited["sources"] == ["book:3"]
    assert done["issues"] == {"unsupported": 1}
    (issue,) = g["issues"]
    assert issue["kind"] == "unsupported" and issue["node_ids"] == [ids["Variance"], ids["Mean"]]
    assert kgraph.prerequisites(g, ids["Variance"]) == []
    assert kgraph.prerequisites(g, ids["Standard deviation"]) == [ids["Variance"]]
    assert all(n["status"] == "active" for n in g["nodes"].values())


def test_a_node_citing_a_page_that_is_not_in_the_course_is_unsupported(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "Mean of a sample.", "topics": ["concept|Mean", "concept|Mode", "concept|Range"]}])
    add_source(store, "other", "notes", [{"text": "Another course.", "topics": []}], course="elsewhere")

    def cite(node):
        if node["label"] == "Mode":
            node["sources"] = ["book:99"]
        if node["label"] == "Range":
            node["sources"] = ["book:1", "other:1"]

    build, _ = builder(env, kg_consolidate=proposer(cite))
    done = build.build(COURSE)
    nodes = by_label(kgraph.graph(store, COURSE))
    assert nodes["Mean"]["status"] == "active" and nodes["Mean"]["sources"] == ["book:1"]
    assert nodes["Mode"]["status"] == "unsupported" and nodes["Mode"]["sources"] == []
    assert nodes["Range"]["status"] == "unsupported" and nodes["Range"]["sources"] == ["book:1"]  # the foreign page is not stored
    assert done["issues"] == {"unsupported": 2}


def test_an_unknown_prerequisite_becomes_a_missing_prerequisite_stub_with_an_issue(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "Regression fits a line.", "topics": ["skill|Linear regression"]}])

    def claims(node):
        node["requires"] = ["Matrix algebra"]

    build, _ = builder(env, kg_consolidate=proposer(claims))
    done = build.build(COURSE)
    g = kgraph.graph(store, COURSE)
    nodes = by_label(g)
    stub, regression = nodes["Matrix algebra"], nodes["Linear regression"]
    assert stub["status"] == "missing_prerequisite" and stub["sources"] == [] and stub["kind"] == "concept"
    assert done["issues"] == {"missing_prerequisite": 1}
    (issue,) = g["issues"]
    assert issue["kind"] == "missing_prerequisite" and issue["node_ids"] == [regression["id"], stub["id"]]
    assert issue["sources"] == ["book:1"] and "Matrix algebra" in issue["detail"]
    assert kgraph.prerequisites(g, regression["id"]) == [stub["id"]]
    assert [n["id"] for n in kgraph.skills(g)] == [regression["id"]]  # the stub is not an assessable skill


def test_a_visual_only_node_is_uncertain_and_a_node_with_read_text_is_not(env):
    store = env[0]
    add_source(store, "scan", "notes", [{"text": "", "topics": ["concept|Histogram", "concept|Box plot"], "visual": True},
                                        {"text": "A box plot shows quartiles.", "topics": ["concept|Box plot"]}])
    build, _ = builder(env)
    build.build(COURSE)
    nodes = by_label(kgraph.graph(store, COURSE))
    assert nodes["Histogram"]["status"] == "uncertain" and nodes["Histogram"]["confidence"] == "machine_visual_unconfirmed"
    assert nodes["Box plot"]["status"] == "active" and nodes["Box plot"]["confidence"] == "machine"
    assert nodes["Box plot"]["sources"] == ["scan:1", "scan:2"]


def test_a_value_outside_the_enums_is_left_out_and_reported(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "Mean.", "topics": ["concept|Mean", "gadget|Widget", "concept|Mode"]}])

    def bad(node):
        if node["label"] == "Mode":
            node["dimension"] = "vibes"

    build, _ = builder(env, kg_consolidate=proposer(bad))
    done = build.build(COURSE)
    g = kgraph.graph(store, COURSE)
    assert list(by_label(g)) == ["Mean"] and done["issues"] == {"invalid": 2}
    assert sorted(i["kind"] for i in g["issues"]) == ["invalid", "invalid"]


# --- structure --------------------------------------------------------------------------------

def test_a_prerequisite_cycle_is_rejected(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "A.", "topics": ["skill|Sampling"]}, {"text": "B.", "topics": ["skill|Estimation"]},
                                       {"text": "C.", "topics": ["skill|Testing"]}])
    needs = {"Sampling": ["Estimation"], "Estimation": ["Sampling"], "Testing": ["Estimation"]}

    def claims(node):
        node["requires"] = needs[node["label"]]

    build, _ = builder(env, kg_consolidate=proposer(claims))
    done = build.build(COURSE)
    g = kgraph.graph(store, COURSE)
    ids = {label: n["id"] for label, n in by_label(g).items()}
    assert done["issues"] == {"cycle": 1}
    assert [(e["src"], e["dst"]) for e in g["edges"]] == [(ids["Testing"], ids["Estimation"])]  # the acyclic claim is kept
    (issue,) = g["issues"]
    assert issue["kind"] == "cycle" and sorted(issue["node_ids"]) == sorted([ids["Sampling"], ids["Estimation"]])
    assert not [f for f in kgraph.validate(g) if f["kind"] == "cycle"]
    assert kgraph.prerequisites(g, ids["Sampling"], transitive=True) == []
    assert len(g["nodes"]) == 3  # the nodes themselves are kept


def test_an_extracted_claim_that_closes_a_cycle_through_seed_links_is_rejected(env):
    store = env[0]
    guide = {d: d for d in registry.DIMENSIONS}
    spec = CourseSpec(id=COURSE, title="S", domain="general", version=1, contract="general", dimension_guide=guide, skills=(
        SkillSpec(id="stats.first", label="First idea", dimension="conceptual"),
        SkillSpec(id="stats.second", label="Second idea", dimension="conceptual", prerequisites=("stats.first",), position=1)))
    registry.install(store, spec, now=1.0)
    before = store.rows("SELECT * FROM kg_nodes ORDER BY id")
    add_source(store, "book", "book", [{"text": "First idea builds on the second idea.", "topics": ["concept|First idea", "concept|Spread"]}])

    def claims(node):
        if node["label"] == "First idea":
            node["requires"] = ["Second idea"]

    build, _ = builder(env, kg_consolidate=proposer(claims))
    done = build.build(COURSE)
    assert done["kept"] == ["stats.first"] and done["added"] == 1 and done["issues"] == {"cycle": 1}
    assert [r for r in store.rows("SELECT * FROM kg_nodes ORDER BY id") if r["origin"] == "seed"] == before  # seed rows are not rewritten
    g = kgraph.graph(store, COURSE)
    assert [(e["src"], e["dst"], e["origin"]) for e in g["edges"]] == [("stats.second", "stats.first", "seed")]
    assert by_label(g)["Spread"]["origin"] == "extracted"
    assert registry.profile(store, COURSE)["origin"] == "seed"


def test_an_uploaded_course_gets_a_general_extracted_profile(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "Mean.", "topics": ["concept|Mean"]}])
    assert registry.profile(store, COURSE)["origin"] == "default"
    builder(env)[0].build(COURSE)
    profile = registry.profile(store, COURSE)
    assert (profile["origin"], profile["domain"], profile["contract"]) == ("extracted", "general", "general")
    assert profile["title"] == "Intro Statistics" and profile["scope_label"] == "Chapters 1-2"
    assert kgraph.graph(store, COURSE)["build"]["origin"] == "extracted"


# --- rebuilds ---------------------------------------------------------------------------------

def observe(store, skill_id):
    ledger.ensure_schema(store)
    with store.transaction() as c:
        assert ledger.record(c, ledger.Observation(
            obs_id="", course_id=COURSE, skill_id=skill_id, dimension="overall", facet="", source="demo", source_id="t1",
            family="f1", outcome="success", condition="independent_unfamiliar", phase=None, level="standard",
            grader="deterministic", grader_model=None, rubric_version="test", quote="", reason="", detail=None, created=5.0), now=5.0)


def test_a_rebuild_keeps_node_ids_and_ledger_rows(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "Mean of a sample.", "topics": ["skill|Mean", "concept|Sample"]}])
    build, ai = builder(env)
    first = build.build(COURSE)
    before = {n["label"]: n["id"] for n in kgraph.graph(store, COURSE)["nodes"].values()}
    assert before["Mean"] == node_id(COURSE, "Mean") and before["Mean"].startswith("stats.kg_mean_")
    observe(store, before["Mean"])
    rows = store.rows("SELECT * FROM lm_observations")
    add_source(store, "notes", "notes", [{"text": "The mean again, and the mode.", "topics": ["skill|mean", "concept|Mode"]}])
    second = KnowledgeBuilder(store, DemoProvider({"kg_consolidate": proposer()}), env[2]).build(COURSE)  # a model that reuses no id
    assert second["status"] == "complete" and second["build_id"] != first["build_id"]
    assert (second["added"], second["changed"], second["retired"]) == (1, 1, 0)
    after = by_label(kgraph.graph(store, COURSE))
    assert {label: after[label]["id"] for label in before} == before
    assert after["Mean"]["sources"] == ["book:1", "notes:1"] and after["Mean"]["label"] == "Mean"
    assert store.rows("SELECT * FROM lm_observations") == rows
    assert [o.skill_id for o in ledger.observations(store, COURSE)] == [before["Mean"]]
    assert store.one("SELECT COUNT(*) n FROM kg_builds WHERE course_id=?", (COURSE,))["n"] == 2


def test_an_unchanged_fingerprint_makes_no_model_call(env):
    store = env[0]
    for source_id, pages in TWO_MEDIANS:
        add_source(store, source_id, "notes", pages)
    build, ai = builder(env, kg_conflict_check=lambda context: {"verdict": "conflict", "quotes": []})
    first = build.build(COURSE)
    assert purposes(ai) == ["kg_consolidate", "kg_consolidate", "kg_conflict_check"]
    mark = build.fingerprint(COURSE)
    assert mark.startswith("kg:") and kgraph.graph(store, COURSE)["build"]["fingerprint"] == mark
    snapshot = {t: store.rows(f"SELECT * FROM {t} ORDER BY 1,2,3") for t in ("kg_nodes", "kg_edges", "kg_issues", "kg_builds")}
    calls = len(ai.calls)
    again = build.build(COURSE)
    assert again == {"build_id": first["build_id"], "status": "unchanged", "added": 0, "changed": 0, "retired": 0,
                     "kept": [], "issues": {"contradiction": 1}}
    silent = DemoProvider({})  # any call would raise: no purpose is scripted beyond the defaults
    silent.fail = {"*"}
    assert KnowledgeBuilder(store, silent, env[2]).build(COURSE)["status"] == "unchanged"
    assert len(ai.calls) == calls and silent.calls == []
    assert snapshot == {t: store.rows(f"SELECT * FROM {t} ORDER BY 1,2,3") for t in snapshot}


def test_changed_material_rebuilds_but_cached_batches_are_not_sent_again(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "Mean.", "topics": ["concept|Mean"]}])
    build, ai = builder(env)
    build.build(COURSE)
    old = build.fingerprint(COURSE)
    add_source(store, "notes", "notes", [{"text": "Mode.", "topics": ["concept|Mode"]}])
    assert build.fingerprint(COURSE) != old
    fresh = DemoProvider({"kg_consolidate": proposer()})
    assert KnowledgeBuilder(store, fresh, env[2]).build(COURSE)["status"] == "complete"
    assert [[u["page_id"] for u in context["units"]] for _, context in fresh.calls] == [["notes:1"]]
    assert sorted(by_label(kgraph.graph(store, COURSE))) == ["Mean", "Mode"]


def test_batches_hold_at_most_sixteen_units_and_never_mix_sources(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": f"Page {n}.", "topics": [f"concept|Topic number {n}"]} for n in range(1, 36)])
    add_source(store, "notes", "notes", [{"text": "Notes.", "topics": ["concept|Notes topic"]}])
    build, ai = builder(env)
    assert build.build(COURSE)["added"] == 36
    sizes = [(len(c["units"]), {u["source"] for u in c["units"]}) for _, c in ai.calls]
    assert sizes == [(16, {"book.txt"}), (16, {"book.txt"}), (3, {"book.txt"}), (1, {"notes.txt"})]
    assert all(len(dumps(c["units"])) <= 22000 + 200 for _, c in ai.calls)
    assert ai.calls[-1][1]["existing"] and all(set(e) == {"id", "label", "kind"} for e in ai.calls[-1][1]["existing"])


def test_a_malformed_consolidation_is_not_stored_and_can_be_retried(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "Mean.", "topics": ["concept|Mean"]}])
    from tutor.ai import AIUnavailable
    with pytest.raises(AIUnavailable):
        KnowledgeBuilder(store, DemoProvider({"kg_consolidate": {"nodes": "none"}}), env[2]).build(COURSE)
    with pytest.raises(AIUnavailable):
        KnowledgeBuilder(store, DemoProvider(fail={"kg_consolidate"}), env[2]).build(COURSE)
    assert store.rows("SELECT * FROM kg_builds") == [] and store.rows("SELECT * FROM kg_nodes") == []
    assert builder(env)[0].build(COURSE)["added"] == 1


def test_a_course_with_no_readable_material_builds_nothing(env):
    build, ai = builder(env)
    assert build.build(COURSE) == {"build_id": None, "status": "empty", "added": 0, "changed": 0, "retired": 0, "kept": [], "issues": {}}
    assert ai.calls == [] and store_counts(env[0]) == (0, 0)
    with pytest.raises(ValueError):
        build.build("no-such-course")


def store_counts(store):
    return (store.one("SELECT COUNT(*) n FROM kg_nodes")["n"], store.one("SELECT COUNT(*) n FROM kg_builds")["n"])


# --- deleted material -------------------------------------------------------------------------

def test_a_deleted_source_retires_its_nodes_and_does_not_delete_them(env):
    store, uploads, _ = env
    add_source(store, "src_keep", "book", [{"text": "Mean.", "topics": ["skill|Mean", "concept|Sample"]}])
    add_source(store, "src_gone", "notes", [{"text": "Mode and the mean.", "topics": ["skill|Mode", "skill|Mean"]}])

    def claims(node):
        if node["label"] == "Mode":
            node["requires"] = ["Mean"]

    build, _ = builder(env, kg_consolidate=proposer(claims))
    build.build(COURSE)
    ids = {label: n["id"] for label, n in by_label(kgraph.graph(store, COURSE)).items()}
    observe(store, ids["Mode"])
    store.execute("INSERT INTO context_uploads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("gone", COURSE, "gone.txt", 5, "notes", 5, "ready", "complete", 1, 1, 0, "", "src_gone", "gone.txt", 1.0, 1.0))
    assert uploads.delete(COURSE, "gone") is True
    assert store.rows("SELECT id FROM source_pages WHERE source_id='src_gone'") == []
    rows = {r["id"]: r for r in store.rows("SELECT id,status,sources FROM kg_nodes")}
    assert len(rows) == 3  # nothing was deleted
    assert rows[ids["Mode"]]["status"] == "retired" and json.loads(rows[ids["Mode"]]["sources"]) == ["src_gone:1"]
    assert rows[ids["Mean"]]["status"] == "active" and json.loads(rows[ids["Mean"]]["sources"]) == ["src_keep:1"]
    assert rows[ids["Sample"]]["status"] == "active"
    g = kgraph.graph(store, COURSE)
    assert sorted(by_label(g)) == ["Mean", "Sample"] and g["edges"] == []
    assert by_label(kgraph.graph(store, COURSE, include_retired=True))["Mode"]["status"] == "retired"
    # The next build reads the remaining material only; the retired row is still there afterwards.
    done = KnowledgeBuilder(store, DemoProvider({"kg_consolidate": proposer(claims)}), env[2]).build(COURSE)
    assert done["status"] == "complete" and done["added"] == 0
    after = {r["id"]: r["status"] for r in store.rows("SELECT id,status FROM kg_nodes")}
    assert after == {ids["Mode"]: "retired", ids["Mean"]: "active", ids["Sample"]: "active"}
    assert [o.skill_id for o in ledger.observations(store, COURSE)] == [ids["Mode"]]  # evidence keeps its target


def test_deleting_material_leaves_seed_nodes_and_other_courses_alone(env):
    store, uploads, _ = env
    guide = {d: d for d in registry.DIMENSIONS}
    registry.install(store, CourseSpec(id="seeded", title="S", domain="general", version=1, contract="general", dimension_guide=guide,
                                       skills=(SkillSpec(id="seeded.a", label="A", dimension="conceptual", sources=("src_gone:1",)),)), now=1.0)
    add_source(store, "src_gone", "notes", [{"text": "Mode.", "topics": ["concept|Mode"]}])
    builder(env)[0].build(COURSE)
    store.execute("INSERT INTO context_uploads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("gone", COURSE, "gone.txt", 5, "notes", 5, "ready", "complete", 1, 1, 0, "", "src_gone", "gone.txt", 1.0, 1.0))
    uploads.delete(COURSE, "gone")
    assert store.one("SELECT status,sources FROM kg_nodes WHERE id='seeded.a'") == {"status": "active", "sources": '["src_gone:1"]'}
    assert store.one("SELECT status FROM kg_nodes WHERE course_id=?", (COURSE,))["status"] == "retired"


def test_deleting_an_upload_works_before_any_graph_exists(tmp_path):
    store = Store(tmp_path)
    Sources(store)
    uploads = ContextUploads(store)
    store.execute("INSERT INTO courses(id,title,goal,scope,deadline,minutes,created) VALUES ('c','C','','','',30,0)")
    store.execute("INSERT INTO context_uploads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("u", "c", "u.txt", 5, "notes", 5, "ready", "complete", 1, 1, 0, "", "src_u", "u.txt", 1.0, 1.0))
    assert uploads.delete("c", "u") is True  # no kg_* table yet


# --- privacy ----------------------------------------------------------------------------------

def test_key_learner_work_and_set_aside_text_never_reach_the_model_or_the_public_view(env):
    store = env[0]
    add_source(store, "notes", "notes", [{"text": "The mean is the sum divided by the count.", "topics": ["concept|Mean"],
                                          "definitions": ["The mean is the sum divided by the count."]}])
    add_source(store, "key", "key", [{"text": KEY_CANARY, "topics": ["concept|" + KEY_CANARY], "definitions": [KEY_CANARY]}])
    add_source(store, "work", "learner_work", [{"text": WORK_CANARY, "topics": ["concept|" + WORK_CANARY]}])
    add_source(store, "aside", "notes", [{"text": ASIDE_CANARY, "topics": ["concept|" + ASIDE_CANARY]}], deferred=True)

    def echo(context):
        """A model that repeats everything it was given, and guesses the private page ids."""
        answer = proposer()(context)
        answer["nodes"].append({"label": "Everything I saw", "kind": "concept", "dimension": "conceptual",
                                "summary": json.dumps(context)[:500], "sources": ["notes:1", "key:1"], "requires": []})
        answer["nodes"].append({"label": "Guessed", "kind": "concept", "dimension": "conceptual", "summary": "",
                                "sources": ["key:1", "work:1", "aside:1"], "requires": [{"label": "Mean", "sources": ["key:1"]}]})
        return answer

    build, ai = builder(env, kg_consolidate=echo)
    build.build(COURSE)
    sent = json.dumps([context for _, context in ai.calls])
    stored = json.dumps({t: store.rows(f"SELECT * FROM {t}") for t in ("kg_nodes", "kg_edges", "kg_issues", "kg_builds", "kg_merge_cache")})
    g = kgraph.graph(store, COURSE, include_retired=True)
    view = json.dumps(kgraph.public_view(g, lambda page_id: None if page_id.startswith("key") else {"id": page_id}))
    for canary in (KEY_CANARY, WORK_CANARY, ASIDE_CANARY):
        assert canary not in sent and canary not in stored and canary not in view
    graph_rows = json.dumps({t: store.rows(f"SELECT * FROM {t}") for t in ("kg_nodes", "kg_edges", "kg_issues")})
    for private in ("key:1", "work:1", "aside:1"):  # the model's guessed ids survive only in its own cached answer
        assert private not in graph_rows and private not in view
    nodes = by_label(g)
    assert sorted(nodes) == ["Everything I saw", "Guessed", "Mean"]
    assert nodes["Everything I saw"]["status"] == "unsupported" and nodes["Everything I saw"]["sources"] == ["notes:1"]
    assert nodes["Guessed"]["status"] == "unsupported" and nodes["Guessed"]["sources"] == []
    (edge,) = g["edges"]
    assert edge["status"] == "unsupported" and edge["sources"] == []
    assert [u["page_id"] for u in ai.calls[0][1]["units"]] == ["notes:1"]


# --- course preparation -----------------------------------------------------------------------

def pack_for_required(context):
    pack = demo_provider.course_preparation(context)
    slugs = [s["slug"] for s in context["required_skills"]]
    for n, item in enumerate(pack["items"]):
        item["skill_slug"] = slugs[n % len(slugs)]
    return pack


def prepared(store, ai):
    init_curriculum(store)
    goals290.initialize(store)
    job = store.job("prepare", COURSE)
    Learning(store, ai).prepare(COURSE, job, True)
    return store.one("SELECT status,result FROM jobs WHERE id=?", (job,))


def test_preparation_takes_skills_and_goals_from_the_graph_when_a_build_exists(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "Compute the mean of a sample.", "topics": ["skill|Mean"]},
                                       {"text": "Compute the variance from the mean.", "topics": ["skill|Variance", "concept|Spread"]},
                                       {"text": "", "topics": ["skill|Read a histogram"], "visual": True}])

    def claims(node):
        if node["label"] == "Variance":
            node["requires"] = ["Mean", "Measure theory"]

    builder(env, kg_consolidate=proposer(claims))[0].build(COURSE)
    g = kgraph.graph(store, COURSE)
    ids = {label: n["id"] for label, n in by_label(g).items()}
    ai = DemoProvider({"course_preparation": pack_for_required})
    job = prepared(store, ai)
    assert job["status"] == "done" and json.loads(job["result"])["skills_from"] == "knowledge_graph"
    context = next(c for p, c in ai.calls if p == "course_preparation")
    assert [s["label"] for s in context["required_skills"]] == ["Mean", "Variance", "Read a histogram"]
    skills = {r["id"]: r for r in store.rows("SELECT * FROM skills WHERE course_id=?", (COURSE,))}
    assert set(skills) == {ids["Mean"], ids["Variance"], ids["Read a histogram"]}  # skill nodes only; no stub, no concept
    assert json.loads(skills[ids["Variance"]]["prerequisites"]) == [ids["Mean"]]
    goals = {g["id"]: g for g in goals290.goals(store, COURSE)}
    assert set(goals) == set(skills)
    variance = goals[ids["Variance"]]
    assert variance["target"] == "Variance" and variance["prerequisites"] == [ids["Mean"]] and variance["topic_id"] == ids["Variance"]
    assert variance["budget"] == {"responses": 14, "minutes": 20, "failed_approaches": 2}
    assert variance["source_pages"] == [2] and variance["source_page_ids"] == ["book:2"] and variance["origin"] == "extracted"
    models = store.rows("SELECT goal_id,status,retention,review_due FROM goal_model ORDER BY goal_id")
    assert models == [{"goal_id": i, "status": "unassessed", "retention": "unknown", "review_due": 0} for i in sorted(skills)]
    assert {r["skill_id"] for r in store.rows("SELECT skill_id FROM items WHERE course_id=?", (COURSE,))} <= set(skills)
    # New concepts start with the pages their node cites.
    init_curriculum(store)
    assert topic_record(store, ids["Variance"], COURSE)["source_pages"] == [2]
    assert topic_record(store, ids["Mean"], COURSE)["source_pages"] == [1]
    # Preparing again adds nothing and changes no goal.
    before = store.rows("SELECT * FROM performance_goals ORDER BY id"), store.rows("SELECT * FROM goal_model ORDER BY goal_id")
    store.execute("UPDATE goal_model SET status='developing' WHERE goal_id=?", (ids["Mean"],))
    assert prepared(store, DemoProvider({"course_preparation": pack_for_required}))["status"] == "done"
    assert store.rows("SELECT * FROM performance_goals ORDER BY id") == before[0]
    assert store.one("SELECT status FROM goal_model WHERE goal_id=?", (ids["Mean"],))["status"] == "developing"


def test_preparation_without_a_build_falls_back_to_the_model_skill_map(env):
    store = env[0]
    ai = DemoProvider()
    job = prepared(store, ai)
    assert job["status"] == "done" and json.loads(job["result"])["skills_from"] == "course_preparation"
    context = next(c for p, c in ai.calls if p == "course_preparation")
    assert "required_skills" not in context
    assert [r["id"] for r in store.rows("SELECT id FROM skills WHERE course_id=? ORDER BY position", (COURSE,))] == ["stats.core", "stats.application"]
    assert goals290.goals(store, COURSE) == []


def test_a_pack_that_ignores_the_graph_skills_is_rejected(env):
    store = env[0]
    add_source(store, "book", "book", [{"text": "Compute the mean of a sample.", "topics": ["skill|Mean"]}])
    builder(env)[0].build(COURSE)
    # A pack that names its own two skills, as a model that ignored required_skills would.
    ignoring = lambda context: demo_provider.course_preparation({k: v for k, v in context.items() if k != "required_skills"})
    job = prepared(store, DemoProvider({"course_preparation": ignoring}))
    assert job["status"] == "failed" and json.loads(job["result"])["stage"] == "structure_validation"
    assert store.rows("SELECT id FROM skills WHERE course_id=?", (COURSE,)) == [] and goals290.goals(store, COURSE) == []


def test_a_seeded_course_keeps_its_reviewed_goals(tmp_path):
    store = Store(tmp_path)
    Sources(store)
    store.execute("INSERT INTO courses(id,title,goal,scope,deadline,minutes,created) VALUES ('math290','Math 290','','','',30,0)")
    goals290.initialize(store)
    before = store.rows("SELECT * FROM performance_goals ORDER BY id")
    assert len(before) == 35
    with store.transaction() as c:
        kgraph.apply_build(c, "math290", [{"id": "math290.kg_extra_00000000", "kind": "skill", "dimension": "conceptual", "label": "Extra",
                                           "sources": ["p:1"]}], [], [], origin="extracted", fingerprint="kg:x", model=None, now=1.0)
    learning = Learning(store, DemoProvider())
    assert learning.graph_skills("math290") == []
    assert store.rows("SELECT * FROM performance_goals ORDER BY id") == before


# --- uploads and source maps ------------------------------------------------------------------

def test_python_files_are_accepted_as_text_sources(env):
    store, uploads, _ = env
    app = FastAPI()
    app.include_router(create_context_router(store, uploads=uploads))
    data = b"def mean(values):\n    return sum(values) / len(values)\n"
    with TestClient(app) as client:
        root = f"/api/courses/{COURSE}/context-uploads"
        assert client.post(root, json={"name": "tool.exe", "size": 4, "role": "notes"}).status_code == 422
        made = client.post(root, json={"name": "mean.py", "size": len(data), "role": "notes"})
        assert made.status_code == 200, made.text
        upload_id = made.json()["upload"]["id"]
        assert client.put(f"{root}/{upload_id}", content=data, headers={
            "Upload-Offset": "0", "X-Chunk-SHA256": hashlib.sha256(data).hexdigest()}).status_code == 200
        assert client.post(f"{root}/{upload_id}/complete").status_code == 200
        row = client.get(f"{root}/{upload_id}").json()["upload"]
    assert row["status"] == "ready" and row["total_units"] == 1
    assert store.one("SELECT text FROM source_pages WHERE source_id=?", (row["source_id"],))["text"] == data.decode()
    assert json.loads(store.one("SELECT metadata FROM course_sources WHERE id=?", (row["source_id"],))["metadata"])["kind"] == "text"


def wait_for(check, seconds=20.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return check()


def test_source_maps_interrupted_by_a_restart_are_queued_again_on_startup(env):
    store, _, first = env
    for source_id, deferred in (("resume", False), ("aside", True)):
        add_source(store, source_id, "notes", [{"text": "Quartiles split sorted data into four parts.", "topics": []}], deferred=deferred)
        store.execute("DELETE FROM source_digest_units WHERE source_id=?", (source_id,))
        store.execute("INSERT INTO source_digests VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (source_id, COURSE, "stale", "running", "flash", 0, 1, 0, "", "{}", 1.0))
    ai = DemoProvider()
    restarted = SourceDigests(store, ai, ai)
    try:
        assert wait_for(lambda: store.one("SELECT status FROM source_digests WHERE source_id='resume'")["status"] == "ready")
        assert store.one("SELECT COUNT(*) n FROM source_digest_units WHERE source_id='resume'")["n"] == 1
        assert {p for p, _ in ai.calls} == {"source_digest_flash", "source_digest_pro"}
        # Material the learner set aside is not mapped behind their back.
        assert store.one("SELECT status FROM source_digests WHERE source_id='aside'")["status"] == "interrupted"
        assert restarted.status(COURSE)["ready"] == 1
    finally:
        restarted.close()


def test_a_fresh_store_starts_no_background_work(tmp_path):
    store = Store(tmp_path)
    Sources(store)
    ai = DemoProvider()
    digests = SourceDigests(store, ai, ai)
    digests.close()
    assert ai.calls == [] and not digests.running


# --- operator script --------------------------------------------------------------------------

def load_script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "ingest_course.py"
    spec = importlib.util.spec_from_file_location("ingest_course", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ingest_script_indexes_maps_and_builds_a_folder_and_a_rerun_changes_nothing(tmp_path, capsys):
    ingest = load_script()
    folder, data = tmp_path / "material", tmp_path / "data"
    (folder / "week1").mkdir(parents=True)
    (folder / "week1" / "notes.md").write_text("Quartiles split sorted values into four equal groups.", encoding="utf-8")
    (folder / "lab.py").write_text("def quartiles(values):\n    return sorted(values)\n", encoding="utf-8")
    (folder / "answers.txt").write_text(KEY_CANARY, encoding="utf-8")
    (folder / "ignored.bin").write_bytes(b"\x00\x01")
    (tmp_path / "roles.json").write_text(json.dumps({"answers.txt": "key", "week1/notes.md": "book"}), encoding="utf-8")
    ai = DemoProvider()
    report = ingest.run(data, "intro-stats", folder, ingest.load_roles(tmp_path / "roles.json"), ai=ai, title="Intro Statistics", poll=0.05)
    assert report["uploads"] == {"ready": 3} and report["problems"] == []
    assert report["digests"]["waiting"] is False and report["digests"]["ready"] == 3
    assert report["build"]["status"] == "complete" and report["build"]["added"] > 0
    store = Store(data)
    assert store.one("SELECT title FROM courses WHERE id='intro-stats'")["title"] == "Intro Statistics"
    assert {r["name"]: r["role"] for r in store.rows("SELECT name,role FROM course_sources")} == {
        "week1 - notes.md": "book", "lab.py": "notes", "answers.txt": "key"}
    g = kgraph.graph(store, "intro-stats")
    assert g["build"]["origin"] == "extracted" and g["nodes"]
    assert all(n["origin"] == "extracted" and n["sources"] for n in g["nodes"].values())
    assert KEY_CANARY not in json.dumps(kgraph.public_view(g)) and KEY_CANARY not in json.dumps(report)
    assert KEY_CANARY not in json.dumps([c for p, c in ai.calls if p.startswith("kg_")])
    assert not [f for f in kgraph.validate(g, {r["id"] for r in store.rows("SELECT id FROM source_pages")}) if f["kind"] != "duplicate"]
    nodes, calls = store.rows("SELECT * FROM kg_nodes ORDER BY id"), len(ai.calls)
    again = ingest.run(data, "intro-stats", folder, ingest.load_roles(tmp_path / "roles.json"), ai=ai, poll=0.05)
    assert again["uploads"] == {"ready": 3} and again["build"]["status"] == "unchanged"
    assert len(ai.calls) == calls and store.rows("SELECT * FROM kg_nodes ORDER BY id") == nodes
    assert store.one("SELECT COUNT(*) n FROM course_sources")["n"] == 3 and store.one("SELECT COUNT(*) n FROM kg_builds")["n"] == 1
    # Bad input is reported, not raised, by the command line entry point.
    assert ingest.main(["--data", str(data), "--course", "intro-stats", "--folder", str(tmp_path / "missing")]) == 2
    (tmp_path / "bad.json").write_text(json.dumps({"lab.py": "teacher"}), encoding="utf-8")
    assert ingest.main(["--data", str(data), "--course", "intro-stats", "--folder", str(folder), "--roles", str(tmp_path / "bad.json")]) == 2
    assert KEY_CANARY not in capsys.readouterr().out


def test_extract_version_is_part_of_the_contract():
    assert EXTRACT_VERSION == "kg-1"


def test_ingest_script_stops_on_a_manifest_entry_that_matches_no_file(tmp_path, capsys):
    ingest = load_script()
    folder, data = tmp_path / "material", tmp_path / "data"
    folder.mkdir()
    (folder / "week1.md").write_text("Quartiles split sorted values into four equal groups.", encoding="utf-8")
    (folder / "midterm_solutions.txt").write_text(KEY_CANARY, encoding="utf-8")
    (tmp_path / "roles.json").write_text(json.dumps({"midterm-solutions.txt": "key"}), encoding="utf-8")     # hyphen for underscore
    with pytest.raises(ValueError, match="midterm-solutions.txt"):
        ingest.run(data, "intro-stats", folder, ingest.load_roles(tmp_path / "roles.json"), ai=DemoProvider(), poll=0.05)
    assert ingest.main(["--data", str(data), "--course", "intro-stats", "--folder", str(folder), "--roles", str(tmp_path / "roles.json")]) == 2
    assert not (data / "workspace.sqlite3").exists()                           # nothing was saved: the answers were never filed as notes
    assert KEY_CANARY not in capsys.readouterr().out


def test_ingest_script_refuses_to_add_a_second_copy_of_a_file_under_another_type(tmp_path, capsys):
    ingest = load_script()
    folder, data = tmp_path / "material", tmp_path / "data"
    folder.mkdir()
    (folder / "week1.md").write_text("Quartiles split sorted values into four equal groups.", encoding="utf-8")
    (folder / "midterm_solutions.txt").write_text(KEY_CANARY, encoding="utf-8")
    ai = DemoProvider()
    first = ingest.run(data, "intro-stats", folder, {}, ai=ai, poll=0.05)      # no manifest: the documented default files everything as notes
    assert first["uploads"] == {"ready": 2} and first["build"]["status"] == "complete"
    store = Store(data)
    sources = lambda: sorted((r["name"], r["role"]) for r in store.rows("SELECT name,role FROM course_sources"))
    assert sources() == [("midterm_solutions.txt", "notes"), ("week1.md", "notes")]
    before = (len(ai.calls), store.rows("SELECT * FROM kg_nodes ORDER BY id"), store.one("SELECT COUNT(*) n FROM kg_builds")["n"])
    # Correcting the type must not leave the earlier copy live beside a new one while the report says all is well.
    (tmp_path / "roles.json").write_text(json.dumps({"midterm_solutions.txt": "key"}), encoding="utf-8")
    again = ingest.run(data, "intro-stats", folder, ingest.load_roles(tmp_path / "roles.json"), ai=ai, poll=0.05)
    assert [(p["name"], p["status"]) for p in again["problems"]] == [("midterm_solutions.txt", "role_conflict")]
    assert "Already saved as notes" in again["problems"][0]["error"] and again["build"]["status"] == "not_run" and again["uploads"] == {}
    assert sources() == [("midterm_solutions.txt", "notes"), ("week1.md", "notes")]         # exactly one row for the file, and it is named in the report
    assert (len(ai.calls), store.rows("SELECT * FROM kg_nodes ORDER BY id"), store.one("SELECT COUNT(*) n FROM kg_builds")["n"]) == before
    assert ingest.main(["--data", str(data), "--course", "intro-stats", "--folder", str(folder), "--roles", str(tmp_path / "roles.json")]) == 2
    out = capsys.readouterr().out
    assert "role_conflict" in out and KEY_CANARY not in out
    # After the operator removes the earlier copy, the corrected run files it as a key and its text leaves the graph.
    uploads = ContextUploads(store, recover=False)
    wrong = store.one("SELECT u.id FROM context_uploads u JOIN course_sources s ON s.id=u.source_id WHERE s.name='midterm_solutions.txt'")["id"]
    uploads.delete("intro-stats", wrong)
    fixed = ingest.run(data, "intro-stats", folder, ingest.load_roles(tmp_path / "roles.json"), ai=ai, poll=0.05)
    assert fixed["problems"] == [] and sources() == [("midterm_solutions.txt", "key"), ("week1.md", "notes")]
    assert KEY_CANARY not in json.dumps(kgraph.public_view(kgraph.graph(store, "intro-stats")))


def test_operator_tools_do_not_run_the_servers_crash_recovery_or_map_other_courses(tmp_path):
    ingest = load_script()
    data = tmp_path / "data"
    for course in ("course-y", "course-x"):
        (tmp_path / course).mkdir()
        (tmp_path / course / "notes.md").write_text("Synthetic notes for %s: a median is the middle value." % course, encoding="utf-8")
    assert ingest.run(data, "course-y", tmp_path / "course-y", {}, ai=DemoProvider(), poll=0.05)["build"]["status"] == "complete"
    store = Store(data)
    source = store.one("SELECT id FROM course_sources WHERE course_id='course-y'")["id"]
    upload = store.one("SELECT id FROM context_uploads WHERE course_id='course-y'")["id"]
    # The state a running server leaves while it works on course Y: a job, a map and an upload in progress.
    store.execute("INSERT INTO jobs VALUES ('job-y','prepare','course-y','','running','{}',?,?)", (time.time(), time.time()))
    store.execute("UPDATE source_digests SET status='running' WHERE source_id=?", (source,))
    store.execute("DELETE FROM source_digest_units WHERE source_id=?", (source,))
    store.execute("DELETE FROM source_digest_merges WHERE source_id=?", (source,))
    store.execute("UPDATE context_uploads SET status='indexing' WHERE id=?", (upload,))
    ai = DemoProvider()
    report = ingest.run(data, "course-x", tmp_path / "course-x", {}, ai=ai, poll=0.05)
    assert report["build"]["status"] == "complete"
    assert store.one("SELECT status FROM jobs WHERE id='job-y'")["status"] == "running"
    assert store.one("SELECT status FROM source_digests WHERE source_id=?", (source,))["status"] == "running"
    assert store.one("SELECT status FROM context_uploads WHERE id=?", (upload,))["status"] == "indexing"
    mapped = {json.dumps(c) for p, c in ai.calls if p.startswith("source_digest")}
    assert mapped and not any("course-y" in text for text in mapped)            # only its own course was mapped
    # The server itself, starting after a crash, still recovers all three.
    recovered = Store(data)
    ContextUploads(recovered)
    digests = SourceDigests(recovered, DemoProvider(), DemoProvider())
    try:
        assert recovered.one("SELECT status FROM jobs WHERE id='job-y'")["status"] == "interrupted"
        assert recovered.one("SELECT status FROM context_uploads WHERE id=?", (upload,))["status"] == "failed"
    finally:
        digests.close()


# --- text of removed or set-aside material does not stay behind -------------------------------

def test_deleting_a_source_takes_its_quoted_text_out_of_issues_summaries_and_cached_answers(env):
    store, uploads, digests = env
    for source_id, pages in TWO_MEDIANS:
        add_source(store, source_id, "notes", pages)
    conflict = lambda context: {"verdict": "conflict", "quotes": ["middle value of the sorted data", "most frequent value in the data"]}
    builder(env, kg_conflict_check=conflict)[0].build(COURSE)
    (issue,) = kgraph.graph(store, COURSE)["issues"]
    assert "most frequent value in the data" in issue["detail"] and store.one("SELECT COUNT(*) n FROM kg_merge_cache")["n"] >= 2
    store.execute("INSERT INTO context_uploads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("gone", COURSE, "notes_b.txt", 5, "notes", 5, "ready", "complete", 1, 1, 0, "", "notes_b", "notes_b.txt", 1.0, 1.0))
    assert uploads.delete(COURSE, "gone") is True
    excerpts = {r["id"]: r["text"] for r in store.rows("SELECT id,text FROM source_pages")}
    view = kgraph.public_view(kgraph.graph(store, COURSE), excerpts)
    assert view["issues"] == [] and "most frequent" not in json.dumps(view)
    (kept,) = store.rows("SELECT * FROM kg_issues")                             # updated, not deleted
    assert kept["id"] == issue["id"] and kept["status"] == "resolved" and json.loads(kept["sources"]) == ["notes_a:1"]
    assert kept["detail"] == "A contradiction issue was closed because material it cited was removed."
    stored = json.dumps(store.rows("SELECT * FROM kg_nodes") + store.rows("SELECT * FROM kg_issues") + store.rows("SELECT * FROM kg_merge_cache"))
    assert "most frequent value" not in stored and "notes_b:1" not in json.dumps(store.rows("SELECT * FROM kg_merge_cache"))
    median = by_label(kgraph.graph(store, COURSE))["Median"]
    assert (median["status"], median["sources"], median["body"]) == ("active", ["notes_a:1"], {})
    # The next build words the summary again from what remains and has nothing to disagree about.
    done = KnowledgeBuilder(store, DemoProvider({"kg_consolidate": proposer(), "kg_conflict_check": conflict}), digests).build(COURSE)
    g = kgraph.graph(store, COURSE)
    assert done["status"] == "complete" and g["issues"] == []
    assert by_label(g)["Median"]["body"] == {"summary": "The median is the middle value of the sorted data."}


def test_hide_pages_leaves_out_what_rests_only_on_the_hidden_pages_and_writes_nothing(env):
    store = env[0]
    for source_id, pages in TWO_MEDIANS:
        add_source(store, source_id, "notes", pages)
    add_source(store, "notes_c", "notes", [{"text": "The mode is the most frequent value.", "topics": ["skill|Mode", "skill|Spread"]}])

    def claims(node):
        if node["label"] == "Spread":
            node["requires"] = ["Mode"]

    conflict = lambda context: {"verdict": "conflict", "quotes": ["middle value of the sorted data", "most frequent value in the data"]}
    builder(env, kg_consolidate=proposer(claims), kg_conflict_check=conflict)[0].build(COURSE)
    g = kgraph.graph(store, COURSE)
    before = json.dumps(g, sort_keys=True)
    assert sorted(by_label(g)) == ["Median", "Mode", "Spread"] and len(g["edges"]) == 1 and len(g["issues"]) == 1
    assert kgraph.hide_pages(g, []) is g
    one = kgraph.hide_pages(g, ["notes_b:1"])                                   # one of the two sources of Median
    assert by_label(one)["Median"]["sources"] == ["notes_a:1"] and by_label(one)["Median"]["body"] == {} and one["issues"] == []
    assert sorted(by_label(one)) == ["Median", "Mode", "Spread"] and len(one["edges"]) == 1
    both = kgraph.hide_pages(g, ["notes_c:1", "notes_b:1"])                     # everything Mode and Spread rest on
    assert sorted(by_label(both)) == ["Median"] and both["edges"] == []
    assert "most frequent" not in json.dumps(both)
    assert json.dumps(g, sort_keys=True) == before and json.dumps(kgraph.graph(store, COURSE), sort_keys=True) == before      # pure
    # A seed node is never hidden, whatever pages it cites.
    seeded = dict(g, nodes={**g["nodes"], "seed.a": {"id": "seed.a", "origin": "seed", "sources": ["notes_c:1"], "body": {"summary": "kept"}, "kind": "skill"}})
    assert kgraph.hide_pages(seeded, ["notes_c:1"])["nodes"]["seed.a"]["body"] == {"summary": "kept"}
