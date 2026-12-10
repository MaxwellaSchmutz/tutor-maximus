"""Course-grounded concepts and proof practices; not a fixed question curriculum."""
import json
import time

from .db import dumps

MATH_TOPICS=[
    ("logic","Quantifiers & logical direction","foundation",[43,45,53,54,57],["quantifier","negation"],[]),
    ("sets","Sets, inclusions & counterexamples","foundation",[15,19,86,87,88],["subset","inclusion"],["logic"]),
    ("functions","Functions, domain & codomain","concept",[187,188,196,197],["function","codomain"],["sets"]),
    ("well_defined","Well-defined maps","concept",[182,188,192,193,214],["well-defined","representative"],["functions"]),
    ("injectivity","Injectivity: inputs and outputs","concept",[206,207,208],["injective","equal"],["functions","logic"]),
    ("surjectivity","Surjectivity: constructing preimages","concept",[210,211,212],["surjective","preimage"],["functions","logic"]),
    ("composition","Composition: track each input layer","concept",[215,216,218,219],["composition","injective"],["injectivity","surjectivity"]),
    ("proof_direct","Build a direct proof","proof",[63,64,65],["direct","assume"],["logic"]),
    ("proof_contrapositive","Choose and use a contrapositive","proof",[68,69,70],["contrapositive"],["logic","proof_direct"]),
    ("proof_contradiction","Set up a contradiction","proof",[82,83,84],["contradiction","negation"],["logic","proof_direct"]),
    ("proof_sets","Prove two directions or inclusions","proof",[87,88,89,90],["inclusion","equality"],["sets","proof_direct"]),
    ("proof_existence","Existence, uniqueness & counterexamples","proof",[91,92,94,95],["existence","unique"],["logic","proof_direct"]),
]


def init_curriculum(store):
    with store.connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS concepts(id TEXT PRIMARY KEY,course_id TEXT,label TEXT,kind TEXT,position INTEGER,
          prerequisites TEXT,settings TEXT);
        CREATE TABLE IF NOT EXISTS concept_state(topic_id TEXT PRIMARY KEY,color TEXT,reason TEXT,last_practice REAL,
          review_due REAL,updated REAL);
        CREATE TABLE IF NOT EXISTS study_sessions(id TEXT PRIMARY KEY,course_id TEXT,topic_id TEXT,mode TEXT,
          status TEXT,revision INTEGER,state TEXT,created REAL,updated REAL);
        CREATE TABLE IF NOT EXISTS study_events(session_id TEXT,event_id TEXT,hash TEXT,result TEXT,created REAL,
          PRIMARY KEY(session_id,event_id));
        CREATE TABLE IF NOT EXISTS study_attempts(id TEXT PRIMARY KEY,session_id TEXT,topic_id TEXT,question_id TEXT,
          family TEXT,kind TEXT,original TEXT,ink TEXT,snapshot_hash TEXT,reading TEXT,vision TEXT,status TEXT,
          verdict TEXT,assisted INTEGER,first_submission INTEGER,mode TEXT,actual_delay REAL,created REAL);
        CREATE TABLE IF NOT EXISTS comprehension_evidence(attempt_id TEXT PRIMARY KEY,topic_id TEXT,kind TEXT,
          outcome TEXT,complete INTEGER,independent INTEGER,unfamiliar INTEGER,family TEXT,actual_delay REAL,
          provisional INTEGER,created REAL);
        CREATE TABLE IF NOT EXISTS study_parking(id TEXT PRIMARY KEY,course_id TEXT,topic_id TEXT,body TEXT,reason TEXT,
          created REAL,resolved INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS study_checkpoints(session_id TEXT PRIMARY KEY,body TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS study_readings(id TEXT PRIMARY KEY,attempt_id TEXT,reading TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS study_photos(attempt_id TEXT PRIMARY KEY,photos TEXT);
        CREATE TABLE IF NOT EXISTS study_assessment_reviews(id TEXT PRIMARY KEY,attempt_id TEXT,verdict TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS study_questions(id TEXT PRIMARY KEY,session_id TEXT,topic_id TEXT,prompt TEXT,
          family TEXT,fingerprint TEXT,pack_id TEXT,exposed INTEGER DEFAULT 0);
        """)
        courses=[dict(r) for r in c.execute("SELECT * FROM courses")]
        for course in courses:
            if course["id"]=="math290":
                topics=[(f"math290.{key}",label,kind,n,[f"math290.{p}" for p in pre],{"source_pages":pages,"keywords":keywords,"scope":"Current Math 290 scope; proof methods applied to its problems"})
                        for n,(key,label,kind,pages,keywords,pre) in enumerate(MATH_TOPICS)]
            else:
                # A skill taken from the course map starts with the pages its node cites.
                from .kg_extract import node_pages
                cited=node_pages(c,course["id"])
                topics=[(s["id"],s["label"],"concept",s["position"],json.loads(s["prerequisites"]),{"source_pages":cited.get(s["id"],[]),"keywords":s["label"].lower().split(),"scope":course["scope"]})
                        for s in c.execute("SELECT * FROM skills WHERE course_id=?",(course["id"],))]
            for topic_id,label,kind,pos,pre,settings in topics:
                c.execute("INSERT OR IGNORE INTO concepts VALUES (?,?,?,?,?,?,?)",(topic_id,course["id"],label,kind,pos,dumps(pre),dumps(settings)))
                old=c.execute("SELECT COUNT(*) FROM evidence WHERE skill_id=? AND eligible=1 AND outcome='needs_work'",(topic_id,)).fetchone()[0]
                c.execute("INSERT OR IGNORE INTO concept_state VALUES (?,?,?,?,?,?)",(topic_id,"red" if old else "unassessed",
                    "Earlier independent practice showed difficulty; check current understanding." if old else "No explanation or generation has been assessed yet.",0,0,time.time()))


def topic_record(store,topic_id,course_id=None):
    topic=store.one("SELECT * FROM concepts WHERE id=?",(topic_id,))
    if not topic or (course_id and topic["course_id"]!=course_id):
        return None
    topic.update(json.loads(topic.pop("settings")))
    topic["prerequisites"]=json.loads(topic["prerequisites"])
    return topic
