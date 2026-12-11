"""Next-exercise selection for any course graph.

Pure: no database, no clock, no network, no model call. choose() reads a knowledge graph
(the kgraph.graph shape), the replayed estimates (learner_model.estimate_all) and
application-owned facts about the last attempt, and returns one explained decision.
The first matching rule in RULES wins; gate-blocked, excluded and retired skills are
never chosen. Nothing here decides readiness for a course: it only orders practice.
"""

SELECTOR_VERSION = "selector-1"
RULES = ("independent_check", "notation_drill", "delayed_review", "prerequisite_check", "diagnostic", "practice", "none")
OVERALL = "overall"
INACTIVE = ("retired", "missing_prerequisite")
DEAD_EDGES = ("retired", "unsupported")
MAX_ALTERNATIVES = 6


def candidates(g):
    """Skill nodes a learner can be asked about, in course order."""
    nodes = [dict(node, id=node.get("id", key)) for key, node in (g.get("nodes") or {}).items()]
    return sorted((n for n in nodes if n.get("kind", "skill") == "skill" and n.get("status", "active") not in INACTIVE),
                  key=lambda n: (n.get("position") or 0, n["id"]))


def _edges(g):
    return [(e["src"], e["dst"]) for e in g.get("edges") or []
            if e.get("kind") == "prerequisite" and e.get("status", "active") not in DEAD_EDGES]


def prerequisites(g, node_id):
    """Direct prerequisites: an edge src REQUIRES dst."""
    return [dst for src, dst in _edges(g) if src == node_id]


def dependents(g, node_id):
    """Every node that requires node_id, directly or through other nodes."""
    edges, seen, todo = _edges(g), set(), [node_id]
    while todo:
        current = todo.pop()
        for src, dst in edges:
            if dst == current and src not in seen and src != node_id:
                seen.add(src)
                todo.append(src)
    return sorted(seen)


def _est(estimates, skill_id, dimension=OVERALL):
    return (estimates or {}).get((skill_id, dimension))


def _n(est):
    return (est or {}).get("n_effective") or 0


def _channels(estimates, skill_id):
    return {dim: est for (sid, dim), est in (estimates or {}).items() if sid == skill_id and dim != OVERALL}


def ready(est, channels=None):
    """The readiness-1 advance clauses, from estimate fields only (retention is not required to stop practising)."""
    if not est or _n(est) == 0:
        return False
    successes = est.get("successes") or 0
    return (successes >= 2 and est.get("success_families", successes) >= 2 and est.get("last_outcome") == "success"
            and est.get("stability") != "inconsistent"
            and not any((c or {}).get("last_outcome") == "gap" for c in (channels or {}).values()))


def gate_due(est, gate):
    """The course gate's review time, or None once the ledger has overtaken it.

    A gate's date only moves inside the course's own workspace. When a counted independent
    result for the skill is dated at or after that time and the replayed schedule has a
    later review of its own, the check the gate was waiting for has happened: the replayed
    schedule is followed and the gate's date is no longer a review that is due.
    """
    due = (gate or {}).get("due") or None
    review = ((est or {}).get("review") or {}).get("due")
    verified = (est or {}).get("last_verified")
    if due and review and verified and verified >= due and review > due:
        return None
    return due


def _inputs(est, gate=None):
    est = est or {}
    due = (est.get("review") or {}).get("due")
    gated = gate_due(est, gate)
    out = {key: est.get(key) for key in ("mean", "lo", "hi", "successes", "gaps", "evidence", "stability", "retention", "last_outcome")}
    out.update(n_effective=_n(est), due=due if due is not None else gated, gate_due=gated,
               interval_days=(est.get("review") or {}).get("interval_days"))
    return out


def _pct(value):
    return "unknown" if value is None else f"{round(100 * value)}%"


def choose(g, estimates, now, *, gates=None, last=None, exclude=()):
    gates, last, estimates = gates or {}, last or {}, estimates or {}
    nodes = candidates(g)
    by_id = {n["id"]: n for n in nodes}
    order = {n["id"]: i for i, n in enumerate(nodes)}
    skipped = {}
    for n in nodes:
        gate = gates.get(n["id"]) or {}
        if n["id"] in exclude:
            skipped[n["id"]] = "excluded for this selection"
        elif gate.get("blocked"):
            skipped[n["id"]] = "blocked by the course gate" + (f" ({gate['status']})" if gate.get("status") else "")
    free = [n["id"] for n in nodes if n["id"] not in skipped]
    label = lambda sid: by_id[sid].get("label") or sid
    picks = []

    def pick(rule, skill_id, reason, detail=None):
        picks.append(dict(rule=rule, skill_id=skill_id, reason=reason, detail=detail or {}))

    last_id, channels, last_detail = last.get("skill_id"), last.get("channels") or {}, last.get("detail") or {}

    # 1. A success with help is not evidence; ask the same skill again without help.
    if last_id in free and last.get("outcome") == "success" and last.get("condition") in ("assisted", "guided"):
        pick("independent_check", last_id,
             f"The last success on {label(last_id)} was {last['condition']}, so it did not count. A fresh task without help checks it.",
             dict(after_condition=last["condition"]))

    # 2. Idea right, written form wrong: drill the form, not the idea.
    if channels.get("conceptual") == "success" and channels.get("notation") == "gap":
        notation = [sid for sid in free if by_id[sid].get("dimension") == "notation"]
        linked = set(prerequisites(g, last_id)) | set(dependents(g, last_id)) | {last_id}
        target = next((sid for sid in notation if sid in linked), None) or (notation[0] if len(notation) == 1 else None)
        target = target or (last_id if last_id in free else None)
        if target:
            tag = last_detail.get("syntax_tag") or last_detail.get("tag") or last_detail.get("error_tag")
            detail = dict(channel="notation", tag=tag, from_skill=last_id)
            detail.update({k: last_detail[k] for k in ("line", "construct") if k in last_detail})
            pick("notation_drill", target,
                 "The last answer showed the idea but not the written form"
                 + (f" ({tag})" if tag else "") + ". A short drill on that form comes before a new problem.", detail)

    # 3. The earliest review that is already due.
    due = []
    for sid in free:
        sources = ((((_est(estimates, sid) or {}).get("review") or {}).get("due"), "review schedule"),
                   (gate_due(_est(estimates, sid), gates.get(sid)), "course gate"))
        times = [(t, source) for t, source in sources if t and 0 < t <= now]     # 0 or None: nothing scheduled
        if times:
            due.append((min(times)[0], order[sid], sid, min(times)[1]))
    if due:
        t, _, sid, source = min(due)
        pick("delayed_review", sid,
             f"A delayed check on {label(sid)} has been due for {max(0, (now - t) / 86400):.1f} days ({source}). "
             "Only a check after a gap shows whether it was retained.", dict(due=t, source=source, overdue_days=round(max(0, (now - t) / 86400), 2)))

    # 4. Repeated gaps with an unverified prerequisite: check the prerequisite first.
    for sid in free:
        est = _est(estimates, sid) or {}
        last_by_channel = {dim: c.get("last_outcome") for dim, c in _channels(estimates, sid).items()}
        form_only = last_by_channel.get("conceptual") == "success" and last_by_channel.get("notation") == "gap"
        weak = [p for p in prerequisites(g, sid) if p in free and _n(_est(estimates, p)) < 2]
        if (est.get("gaps") or 0) >= 2 and weak and not form_only:
            pre = min(weak, key=order.get)
            pick("prerequisite_check", pre,
                 f"{label(sid)} has {est['gaps']} independent gaps in different task families, and its prerequisite "
                 f"{label(pre)} has {_n(_est(estimates, pre))} independent observations.",
                 dict(for_skill=sid, gaps=est["gaps"], prerequisite_n_effective=_n(_est(estimates, pre))))
            break

    # 5. Never practise a guess: observe every skill once before ranking any of them.
    unseen = sorted((sid for sid in free if _n(_est(estimates, sid)) == 0), key=lambda sid: (-len(dependents(g, sid)), order[sid]))
    if unseen:
        sid = unseen[0]
        pick("diagnostic", sid,
             f"There is no independent observation of {label(sid)} yet"
             + (f", and {len(dependents(g, sid))} later skills depend on it." if dependents(g, sid) else "."),
             dict(dependents=len(dependents(g, sid)), unobserved=len(unseen)))

    # 6. Among observed skills that are not ready, the weakest plausible lower bound.
    open_ = [sid for sid in free if _n(_est(estimates, sid)) > 0 and not ready(_est(estimates, sid), _channels(estimates, sid))]
    if open_:
        sid = min(open_, key=lambda s: (_est(estimates, s).get("lo") if _est(estimates, s).get("lo") is not None else 0.0,
                                        _n(_est(estimates, s)), order[s]))
        est = _est(estimates, sid)
        pick("practice", sid,
             f"{label(sid)} has the lowest plausible lower bound among skills not yet ready "
             f"({_pct(est.get('lo'))} to {_pct(est.get('hi'))} from {_n(est)} independent observations).",
             dict(not_ready=len(open_)))

    if picks:
        first = picks[0]
    else:
        first = dict(rule="none", skill_id=None, detail=dict(skipped=len(skipped)),
                     reason="Every available skill meets the readiness rule and no review is due." if free
                     else "No skill is available to select.")
    alternatives, seen = [], {(first["rule"], first["skill_id"])}
    for other in picks[1:]:
        if (other["rule"], other["skill_id"]) not in seen:
            seen.add((other["rule"], other["skill_id"]))
            alternatives.append(dict(skill_id=other["skill_id"], kind=other["rule"],
                                     why_not=f"{other['rule']} ranks below {first['rule']} in {SELECTOR_VERSION}"))
    alternatives += [dict(skill_id=sid, kind="skipped", why_not=why) for sid, why in skipped.items()]
    chosen = first["skill_id"]
    return dict(skill_id=chosen, kind=first["rule"], rule=first["rule"], reason=first["reason"],
                inputs=_inputs(_est(estimates, chosen), gates.get(chosen)) if chosen else {},
                detail=first["detail"], alternatives=alternatives[:MAX_ALTERNATIVES], selector_version=SELECTOR_VERSION)


def diagnostic_plan(g, estimates, k=5):
    """Up to k skill ids for a first check: unobserved skills that most others depend on, then the thinnest evidence."""
    nodes = candidates(g)
    order = {n["id"]: i for i, n in enumerate(nodes)}
    unseen = sorted((sid for sid in order if _n(_est(estimates, sid)) == 0), key=lambda sid: (-len(dependents(g, sid)), order[sid]))
    thin = sorted((sid for sid in order if sid not in unseen and not ready(_est(estimates, sid), _channels(estimates, sid))),
                  key=lambda sid: (_n(_est(estimates, sid)), order[sid]))
    return (unseen + thin)[:max(0, k)]
