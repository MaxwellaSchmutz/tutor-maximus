"""Assessment controller. Each event commits once against durable authoritative state."""
import json
import random
import re
import time

from fastapi import HTTPException

from learning_reference import Probe, prerequisite_status, round_status
from . import math_evidence
from .ai import AIUnavailable
from .config import ROOT
from .db import digest, dumps, uid
from .materials_state import incomplete_materials

SIZES = {"recognition": 5, "problem_frq": 2, "definition_frq": 3}
POLICY_PATH = ROOT / "policy.json"
PUBLISHED_POLICY_HASH = "a52d56d7dac8f0a4e51ef7797ac0081f7e85aa873e68bf44052b05f0e2d5c0fc"


def policy():
    try:
        value = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
        assert digest(value) == PUBLISHED_POLICY_HASH
        assert value["improvement_round_sizes"] == SIZES
        assert value["version"] == "1.2"
        assert value["default_hint_limit_per_family"] == 2
        assert all(p in value["phase_actions"] for p in ["diagnostic", "repair", "independent_check", "mock", "review", "paused"])
        return value
    except (ValueError, KeyError, AssertionError, OSError):
        raise HTTPException(503, "The study policy is unavailable. Your work is preserved.") from None


class Engine:
    def __init__(self, store, ai):
        self.store, self.ai = store, ai

    def assignment(self, assignment_id, course_id=None, c=None):
        row = c.execute("SELECT * FROM assignments WHERE id=?", (assignment_id,)).fetchone() if c else self.store.one("SELECT * FROM assignments WHERE id=?", (assignment_id,))
        if not row or (course_id and row["course_id"] != course_id):
            raise HTTPException(404, "This session does not belong to this subject.")
        row = dict(row)
        pinned = json.loads(row["policy"])
        if digest(pinned) != row["policy_hash"] or digest(policy()) != row["policy_hash"]:
            raise HTTPException(503, "The pinned study policy cannot be verified. Your work is preserved.")
        row["slots"] = json.loads(row["slots"])
        row["settings"] = json.loads(row["settings"])
        if not row["closed"] and row["kind"] == "mock" and row["settings"].get("minutes", 0) and time.time() >= row["created"] + row["settings"]["minutes"]*60:
            for slot in row["slots"]:
                if slot["status"] == "open":
                    slot["status"] = "skipped"
            row.update({"closed": 1, "phase": "review", "ended": time.time(), "cursor": len(row["slots"]), "revision": row["revision"]+1})
            row["settings"]["timed_out"] = True
            sql = "UPDATE assignments SET closed=1,phase='review',ended=?,cursor=?,revision=?,slots=?,settings=? WHERE id=? AND closed=0"
            args = (row["ended"], row["cursor"], row["revision"], dumps(row["slots"]), dumps(row["settings"]), row["id"])
            if c:
                c.execute(sql, args)
                c.execute("DELETE FROM reservations WHERE assignment_id=?", (row["id"],))
            else:
                with self.store.transaction() as tx:
                    tx.execute(sql, args)
                    tx.execute("DELETE FROM reservations WHERE assignment_id=?", (row["id"],))
        return row

    def start(self, course_id, kind, mode="repair", target=None, retention=False, minutes=0):
        pinned = policy()
        if kind not in (*SIZES, "diagnostic", "mock", "probe") or mode not in ("repair", "independent_check"):
            raise HTTPException(422, "Choose a valid study round.")
        if not self.store.one("SELECT id FROM courses WHERE id=?", (course_id,)):
            raise HTTPException(404, "Subject not found.")
        phase = kind if kind in ("diagnostic", "mock") else ("independent_check" if kind == "probe" else mode)
        a_id = uid("a_")
        with self.store.transaction() as c:
            existing = c.execute("SELECT id FROM assignments WHERE course_id=? AND closed=0", (course_id,)).fetchone()
            if existing:
                return {"id": existing[0], "resumed": True}
            if c.execute("SELECT id FROM assignments WHERE closed=0").fetchone():
                raise HTTPException(409, "Finish or end the current round before starting another subject. Its question and work are saved.")
            # One global sealed run prevents cross-course teaching during an assessment.
            if c.execute("SELECT id FROM assignments WHERE closed=0 AND (phase IN ('diagnostic','mock','independent_check') OR (phase='paused' AND previous_phase IN ('diagnostic','mock','independent_check')))").fetchone():
                raise HTTPException(409, "Finish or abandon the current independent assessment before starting another subject.")
            course = c.execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
            sql = "SELECT i.* FROM items i WHERE course_id=? AND NOT EXISTS (SELECT 1 FROM reservations r WHERE r.family=i.family)"
            args = [course_id]
            if phase != "repair" or retention:
                sql += " AND verified=1 AND NOT EXISTS (SELECT 1 FROM exposure e WHERE e.family=i.family) AND NOT EXISTS (SELECT 1 FROM presentations p WHERE p.family=i.family)"
            if target:
                if not c.execute("SELECT id FROM skills WHERE id=? AND course_id=?", (target, course_id)).fetchone():
                    raise HTTPException(422, "Select a skill from this subject.")
            items = [dict(x) for x in c.execute(sql, args)]
            if kind != "mock":
                held = {r[0] for r in c.execute("SELECT i.family FROM heldout h JOIN items i ON i.id=h.item_id")}
                items = [i for i in items if i["family"] not in held]
            due_skills = set()
            if retention:
                due_skills = {r[0] for r in c.execute("SELECT DISTINCT e.skill_id FROM evidence e WHERE e.course_id=? AND e.eligible=1 AND e.outcome='correct' AND e.due<=? AND NOT EXISTS (SELECT 1 FROM evidence n WHERE n.skill_id=e.skill_id AND n.eligible=1 AND n.outcome='correct' AND n.created>e.created)", (course_id, time.time()))}
                if not due_skills:
                    raise HTTPException(409, "The delayed check is not due yet. You can continue ordinary practice.")
            random.SystemRandom().shuffle(items)
            # Weakest skills and due work lead; neighboring concepts are interleaved.
            scores = {r["skill_id"]: r["n"] for r in c.execute("SELECT skill_id,COUNT(*) n FROM evidence WHERE course_id=? AND eligible=1 AND outcome='correct' GROUP BY skill_id", (course_id,))}
            seen = {r[0] for r in c.execute("SELECT family FROM presentations")}
            exposed = {r[0] for r in c.execute("SELECT family FROM exposure")}
            items.sort(key=lambda i: (i["family"] in seen or i["family"] in exposed, i["skill_id"] != target if target else False, scores.get(i["skill_id"], 0)))
            if due_skills:
                items.sort(key=lambda i: i["skill_id"] not in due_skills)
            if kind in SIZES:
                candidates = [i for i in items if i["kind"] == kind]
                count = SIZES[kind]
            elif kind == "probe":
                candidates, count = [i for i in items if i["kind"] == "recognition" and i["skill_id"] == target], 2
            elif kind == "diagnostic":
                candidates, count = [i for i in items if i["kind"] == "recognition"], 6
            else:
                # The mock uses a frozen mixed blueprint, independent of current guesses.
                candidates, count = [], 8
                for form, limit in [("recognition", 4), ("problem_frq", 2), ("definition_frq", 2)]:
                    candidates += [i for i in items if i["kind"] == form][:limit]
                if course_id == "math290":
                    inventory = {i["id"]: i for i in items}
                    candidates = []
                    for blueprint in c.execute("SELECT items FROM blueprints WHERE course_id=? ORDER BY id", (course_id,)):
                        ids = json.loads(blueprint[0])
                        if all(item_id in inventory for item_id in ids):
                            candidates = [inventory[item_id] for item_id in ids]
                            break
            selected, families, truth_counts = [], set(), {}
            for item in candidates:
                if item["family"] in families:
                    continue
                if kind == "diagnostic" and any(x["skill_id"] == item["skill_id"] for x in selected):
                    continue
                if kind == "recognition" and json.loads(item["choices"]) == ["True", "False"]:
                    # Selection happens before the form is frozen, never in response
                    # to a learner's guesses. Do not publish the hidden truth counts.
                    key = self.store.key(item["id"])
                    answer = key["answer"] if key else None
                    if answer not in ("True", "False") or truth_counts.get(answer, 0) >= 3:
                        continue
                    truth_counts[answer] = truth_counts.get(answer, 0)+1
                selected.append(item)
                families.add(item["family"])
                if len(selected) == count:
                    break
            if len(selected) != count:
                raise HTTPException(409, "There are not enough eligible fresh items for this full round. Choose practice, another format, or prepare new material.")
            if retention and not any(i["skill_id"] in due_skills for i in selected):
                raise HTTPException(409, "No fresh question is available for the due skills. Prepare more material or continue another practice round.")
            slots = [{"item_id": i["id"], "status": "open", "assisted": False} for i in selected]
            settings = {"hint_limit": 2, "release": "retire_after_close", "retention": retention,
                        "retention_delay": 86400, "target": target, "minutes": minutes,
                        "scope": course["scope"], "deadline": course["deadline"]}
            # Record the state when these questions become visible. Restoring a
            # deferred source later cannot retroactively prove this round fresh.
            settings['materials_unavailable_at_start'] = bool(incomplete_materials(c, course_id))
            settings["goal"] = course["goal"]
            settings["retention_skills"] = sorted(due_skills)
            c.execute("INSERT INTO assignments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (a_id, course_id, kind, phase, phase, 0, dumps(slots), 0, 0,
                 dumps(pinned), digest(pinned), dumps(settings), time.time(), None, course["plan_version"]))
            for item in selected:
                c.execute("INSERT INTO reservations VALUES (?,?)", (item["family"], a_id))
            self._present(c, a_id, selected[0])
        return {"id": a_id, "resumed": False}

    def _present(self, c, a_id, item):
        c.execute("INSERT OR IGNORE INTO presentations VALUES (?,?,?)", (item["family"], a_id, time.time()))

    def view(self, a_id, course_id=None):
        a = self.assignment(a_id, course_id)
        slots = a["slots"]
        result = {k: a[k] for k in ("id", "course_id", "kind", "phase", "revision", "cursor", "closed", "created", "ended", "settings", "plan_version")}
        result["total"] = len(slots)
        # During sealed runs even slot indicators carry no correctness information.
        result["slots"] = [{"status": ("recorded" if s["status"] != "open" else "open") if not a["closed"] else s["status"]} for s in slots]
        result["policy_version"] = "1.2"
        result["item"] = None
        if a["cursor"] < len(slots):
            item = self.store.one("SELECT * FROM items WHERE id=? AND course_id=?", (slots[a["cursor"]]["item_id"], a["course_id"]))
            if not item:
                raise HTTPException(503, "The frozen question is unavailable. Your session is saved.")
            result["item"] = {k: item[k] for k in ("id", "kind", "prompt", "skill_id")}
            result["item"]["choices"] = json.loads(item["choices"])
            result["item"]["skill"] = self.store.one("SELECT label FROM skills WHERE id=?", (item["skill_id"],))["label"]
            draft = self.store.one("SELECT body FROM drafts WHERE assignment_id=? AND slot=?", (a_id, a["cursor"]))
            result["draft"] = json.loads(draft["body"]) if draft else None
            result["assisted"] = slots[a["cursor"]]["assisted"]
        result["pending_readings"] = []
        for attempt in self.store.rows("SELECT id,snapshot_hash,vision,confirmed,status,slot FROM attempts WHERE assignment_id=? AND ink!='{}'", (a_id,)):
            if attempt["vision"] != "{}" and (not attempt["confirmed"] or attempt["status"] == "needs_clarification"):
                result["pending_readings"].append({"id": attempt["id"], "snapshot_hash": attempt["snapshot_hash"], "slot": attempt["slot"], "reading": json.loads(attempt["vision"]),
                    "proposed_reading": attempt["confirmed"], "needs_clarification": attempt["status"] == "needs_clarification"})
        if a["closed"]:
            result["review"] = self.review(a_id)
            result["round_status"] = round_status(a["kind"], [s["status"] for s in slots]) if a["kind"] in SIZES else "closed"
        return result

    def event(self, a_id, request):
        allowed = {"kind", "event_id", "expected_revision", "text", "ink", "slot", "attempt_id", "snapshot_hash", "reading"}
        if not isinstance(request, dict) or set(request)-allowed:
            raise HTTPException(422, "Unsupported event fields.")
        kind = request.get("kind")
        fields = {"save_draft": {"text", "ink", "slot"}, "submit_attempt": {"text", "ink", "slot"},
                  "confirm_reading": {"attempt_id", "snapshot_hash", "reading"}, "message": {"text"}}
        common = {"kind", "event_id", "expected_revision"}
        if set(request)-common-fields.get(kind, set()):
            raise HTTPException(422, "This action does not accept that content.")
        if type(request.get("expected_revision")) is not int or not isinstance(request.get("event_id"), str) or not 1 <= len(request["event_id"]) <= 150:
            raise HTTPException(422, "An event ID and numeric revision are required.")
        if kind not in {"save_draft", "submit_attempt", "skip", "pause", "resume", "request_hint", "request_lesson", "message", "abandon", "confirm_reading", "request_review", "retire_solution", "inspect_region"}:
            raise HTTPException(403, "This action is unavailable.")
        fingerprint = digest(request)
        with self.store.transaction() as c:
            a = self.assignment(a_id, c=c)
            old = c.execute("SELECT * FROM events WHERE assignment_id=? AND event_id=?", (a_id, request["event_id"])).fetchone()
            if old:
                if old["hash"] != fingerprint:
                    raise HTTPException(409, "That event ID was already used for different content.")
                original = json.loads(old["result"])
                # A replay never reopens cards in a later sealed/paused phase.
                globally_sealed = c.execute("SELECT 1 FROM assignments WHERE closed=0 AND (phase IN ('diagnostic','mock','independent_check') OR (phase='paused' AND previous_phase IN ('diagnostic','mock','independent_check')))").fetchone()
                if original.get("card") and (a["phase"] not in ("repair", "review") or globally_sealed):
                    return {"action": "receipt", "message": "This action was already recorded.", "revision": a["revision"], "replayed": True}
                return {**original, "replayed": True}
            if a["revision"] != request["expected_revision"]:
                raise HTTPException(409, "Another tab saved newer work. Your local draft is preserved. Reload the session to compare.")
            if a["phase"] == "paused" and kind != "resume":
                raise HTTPException(403, "Resume this session before continuing.")
            if a["closed"] and kind not in ("request_review", "retire_solution", "confirm_reading", "message"):
                raise HTTPException(409, "This session is closed. Start a fresh round.")
            if kind in ("request_hint", "request_lesson", "inspect_region") and a["phase"] != "repair":
                raise HTTPException(403, "Coaching is paused during independent work. You can save, skip, or pause.")
            if kind in ("save_draft", "submit_attempt", "skip") and a["phase"] not in ("repair", "diagnostic", "mock", "independent_check"):
                raise HTTPException(403, "This action is unavailable in this phase.")
            slots = a["slots"]
            slot = slots[a["cursor"]] if a["cursor"] < len(slots) else None
            item = dict(c.execute("SELECT * FROM items WHERE id=?", (slot["item_id"],)).fetchone()) if slot else None
            result = {"action": "receipt", "message": "Work recorded.", "revision": a["revision"]+1}
            if kind in ("save_draft", "submit_attempt"):
                if request.get("slot") != a["cursor"] or type(request.get("slot")) is not int:
                    raise HTTPException(409, "This draft belongs to a different question. Both drafts have been preserved on this device.")
                text = request.get("text", "")
                if not isinstance(text, str) or len(text) > 60000:
                    raise HTTPException(422, "Keep the response under 60,000 characters.")
                ink = self.validate_ink(request.get("ink", {}))
                if kind == "save_draft":
                    c.execute("INSERT OR REPLACE INTO drafts VALUES (?,?,?)", (a_id, a["cursor"], dumps({"text": text, "ink": ink})))
                    result["message"] = "Saved to assignment."
                else:
                    if not text.strip() and not any(p.get("strokes") for p in ink.get("pages", [])):
                        raise HTTPException(422, "Write an answer or choose Skip. Blank work is not a submission.")
                    if item["kind"] == "recognition" and text not in json.loads(item["choices"]):
                        raise HTTPException(422, "Choose one of the displayed options.")
                    attempt_id = uid("at_")
                    snap_hash = digest({"text": text, "ink": ink})
                    first = c.execute("SELECT assignment_id FROM presentations WHERE family=?", (item["family"],)).fetchone()
                    fresh = bool(first and first[0] == a_id and not c.execute("SELECT 1 FROM exposure WHERE family=?", (item["family"],)).fetchone())
                    status = "awaiting_transcription" if ink.get("pages") and any(p.get("strokes") for p in ink["pages"]) else "queued"
                    c.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (attempt_id, a_id, item["id"], a["cursor"], text, dumps(ink), snap_hash, "", "{}", status, "{}", int(slot["assisted"]), int(fresh), time.time()))
                    slot.update({"status": "pending", "attempt_id": attempt_id})
                    result.update({"attempt_id": attempt_id, "snapshot_hash": snap_hash, "message": "Response recorded. Feedback will be available after the round closes."})
                    self._advance(c, a)
            elif kind == "skip":
                slot["status"] = "skipped"
                self._advance(c, a)
                result["message"] = "Skipped and kept in your study record."
            elif kind == "pause":
                a["previous_phase"], a["phase"] = a["phase"], "paused"
                result["message"] = "Paused. Your question and remaining slots are saved."
            elif kind == "resume":
                if a["phase"] != "paused":
                    raise HTTPException(409, "This session is already running.")
                a["phase"] = a["previous_phase"]
                result["message"] = "Resumed at the same question."
            elif kind == "abandon":
                for s in slots:
                    if s["status"] == "open":
                        s["status"] = "skipped"
                a.update({"phase": "review", "closed": 1, "ended": time.time(), "cursor": len(slots)})
                a["settings"]["interrupted"] = True
                result["message"] = "Session ended with omissions. Submitted work remains in your record."
            elif kind in ("request_hint", "inspect_region", "request_lesson"):
                global_sealed = c.execute("SELECT id FROM assignments WHERE closed=0 AND id!=? AND (phase IN ('diagnostic','mock','independent_check') OR (phase='paused' AND previous_phase IN ('diagnostic','mock','independent_check')))", (a_id,)).fetchone()
                if global_sealed:
                    raise HTTPException(403, "Finish the independent assessment before opening a lesson.")
                if kind == "request_lesson":
                    # Reviewed analogy uses different objects. Assistance is still recorded.
                    card = item["lesson"]
                    c.execute("INSERT OR IGNORE INTO exposure VALUES (?,?,?)", (item["family"], "lesson assistance", time.time()))
                    result.update({"action": "lesson", "card": card, "message": "A separate foundation example. This attempt is now assisted."})
                else:
                    draft = c.execute("SELECT body FROM drafts WHERE assignment_id=? AND slot=?", (a_id, a["cursor"])).fetchone()
                    body = json.loads(draft[0]) if draft else {}
                    meaningful = bool(len(re.findall(r"[\w∀∃=⇒∘]", body.get("text", ""))) >= 35 or sum(len(p.get("strokes", [])) for p in body.get("ink", {}).get("pages", [])) >= 4)
                    count = c.execute("SELECT COUNT(*) FROM disclosures WHERE family=? AND kind='hint'", (item["family"],)).fetchone()[0]
                    hints = json.loads(item["hints"])
                    if not meaningful or count >= min(2, len(hints)):
                        result.update({"action": "practice_options", "message": "Try writing your starting definition first, or open the foundation lesson. No additional hint is available."})
                    else:
                        c.execute("INSERT INTO disclosures VALUES (?,?,?,?,?,?)", (uid(), item["family"], a_id, "hint", count+1, time.time()))
                        c.execute("INSERT OR IGNORE INTO exposure VALUES (?,?,?)", (item["family"], "hint", time.time()))
                        result.update({"action": "hint", "card": hints[count], "message": f"Hint {count+1} of 2. This attempt is assisted."})
                if result.get("card"):
                    slot["assisted"] = True
                    math_evidence.withdraw_legacy(c, [item["family"]], "a hint or lesson card was opened for this task family")
                    c.execute("UPDATE evidence SET eligible=0 WHERE family=?", (item["family"],))
            elif kind == "confirm_reading":
                attempt = c.execute("SELECT * FROM attempts WHERE id=? AND assignment_id=?", (request.get("attempt_id"), a_id)).fetchone()
                if not attempt or attempt["snapshot_hash"] != request.get("snapshot_hash"):
                    raise HTTPException(409, "That reading is for a different snapshot.")
                if (attempt["confirmed"] and attempt["status"] != "needs_clarification") or attempt["vision"] == "{}":
                    raise HTTPException(409, "This reading is not waiting for confirmation.")
                reading = request.get("reading")
                if not isinstance(reading, str) or not reading.strip() or len(reading) > 60000:
                    raise HTTPException(422, "Enter the literal reading of the original ink.")
                vision = json.loads(attempt["vision"])
                # Corrections require a separate image consistency check before grading.
                status = "queued" if reading.strip() == vision.get("transcription", "").strip() and vision.get("readable") else "consistency_pending"
                c.execute("UPDATE attempts SET confirmed=?,status=? WHERE id=?", (reading, status, attempt["id"]))
                c.execute("INSERT INTO transcription_corrections VALUES (?,?,?,?,?)", (uid(), attempt["id"], attempt["snapshot_hash"], reading, time.time()))
                result["message"] = "Literal reading saved. Transcription confirmation uses no hints."
            elif kind == "retire_solution":
                if not a["closed"] or a["settings"].get("release") != "retire_after_close":
                    raise HTTPException(403, "Solutions are unavailable for a live form.")
                for s in slots:
                    family = c.execute("SELECT family FROM items WHERE id=?", (s["item_id"],)).fetchone()[0]
                    if c.execute("SELECT 1 FROM reservations r JOIN assignments a ON a.id=r.assignment_id WHERE r.family=? AND a.closed=0", (family,)).fetchone():
                        raise HTTPException(409, "This family is still reserved by an active form.")
                    c.execute("INSERT OR IGNORE INTO exposure VALUES (?,?,?)", (family, "irreversible solution retirement", time.time()))
                    math_evidence.withdraw_legacy(c, [family], "the solutions of this task family were retired")
                    c.execute("UPDATE evidence SET eligible=0 WHERE family=?", (family,))
                a["settings"]["retired"] = True
                result["message"] = "Form retired across the workspace. It can no longer supply independent credit."
            elif kind == "request_review":
                if not a["closed"]:
                    raise HTTPException(403, "Review becomes available when the form closes.")
                result["message"] = "Review is available."
            elif kind == "message":
                result.update({"action": "practice_options" if a["phase"] == "repair" else "logistics",
                               "message": "You can save your work, submit, skip, or pause." + (" A foundation lesson is also available." if a["phase"] == "repair" else " Coaching resumes after independent work closes.")})
            a["revision"] += 1
            c.execute("UPDATE assignments SET phase=?,previous_phase=?,revision=?,slots=?,cursor=?,closed=?,settings=?,ended=? WHERE id=?",
                (a["phase"], a["previous_phase"], a["revision"], dumps(slots), a["cursor"], a["closed"], dumps(a["settings"]), a["ended"], a_id))
            if a["closed"]:
                c.execute("DELETE FROM reservations WHERE assignment_id=?", (a_id,))
            c.execute("INSERT INTO events VALUES (?,?,?,?,?)", (a_id, request["event_id"], fingerprint, dumps(result), time.time()))
        return result

    def _advance(self, c, a):
        a["cursor"] += 1
        if a["cursor"] == len(a["slots"]):
            a.update({"closed": 1, "phase": "review", "ended": time.time()})
        else:
            item = c.execute("SELECT * FROM items WHERE id=?", (a["slots"][a["cursor"]]["item_id"],)).fetchone()
            self._present(c, a["id"], item)

    @staticmethod
    def validate_ink(ink):
        if not isinstance(ink, dict) or len(dumps(ink)) > 8_000_000:
            raise HTTPException(422, "The drawing is too large or has an invalid format.")
        if not ink:
            return {}
        if set(ink)-{"pages", "page", "zoom", "pan", "tool", "history", "redo", "version", "selection"}:
            raise HTTPException(422, "Invalid drawing fields.")
        pages = ink.get("pages", [])
        if not isinstance(pages, list) or len(pages) > 12:
            raise HTTPException(422, "A response can contain up to 12 pages.")
        for page in pages:
            if not isinstance(page, dict) or not isinstance(page.get("strokes"), list) or len(page["strokes"]) > 2000:
                raise HTTPException(422, "Invalid drawing page.")
            for stroke in page["strokes"]:
                if not isinstance(stroke, dict) or not isinstance(stroke.get("points"), list) or len(stroke["points"]) > 20000:
                    raise HTTPException(422, "Invalid drawing stroke.")
                for point in stroke["points"]:
                    if not isinstance(point, list) or len(point) not in (2, 3) or not all(type(x) in (int, float) and abs(x) < 100000 for x in point):
                        raise HTTPException(422, "Invalid drawing coordinates.")
        return ink

    def review(self, a_id):
        a = self.assignment(a_id)
        if not a["closed"]:
            raise HTTPException(403, "Close the entire form before reviewing it.")
        result = []
        for n, slot in enumerate(a["slots"]):
            item = self.store.one("SELECT * FROM items WHERE id=?", (slot["item_id"],))
            attempt = self.store.one("SELECT * FROM attempts WHERE assignment_id=? AND slot=?", (a_id, n))
            row = {"slot": n, "prompt": item["prompt"], "kind": item["kind"], "status": slot["status"],
                   "text": attempt["text"] if attempt else "", "assisted": slot.get("assisted", False),
                   "verdict": json.loads(attempt["verdict"]) if attempt else {"outcome": "unassessed", "feedback": "Skipped; no performance evidence."}}
            if attempt and attempt["ink"] != "{}":
                row["attempt_id"] = attempt["id"]
                row["confirmed"] = attempt["confirmed"]
            if a["settings"].get("retired"):
                key = self.store.key(item["id"])
                row["solution"] = key.get("solution") or key.get("answer") or "No reviewed worked solution is available. Use the feedback and a fresh follow-up."
            result.append(row)
        return result
