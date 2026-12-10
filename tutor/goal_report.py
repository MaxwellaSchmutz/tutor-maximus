"""Evidence-based colors for the active learning goal; models cannot award badges."""
import json
import time

from . import learner_model, ledger

DAY=86400
LABELS=('Unassessed','Working','Practiced','Retained','Harder work complete')
IMPORT_LINKS=(
    ('m290.identity_comparison',0),
    ('m290.function_equality',0),
    ('m290.function_equality',1),
    ('m290.function_equality',2),
)

def repaired(event):
    return any(r.get('outcome')=='correct' and r.get('complete') is True for r in event.get('revisions',[]))


def estimate_card(est):
    """One line on how much independent evidence there is and whether it was rechecked later. Never a percentage."""
    est=est or {};n=est.get('n_effective') or 0
    if not n:
        skipped=sum((est.get('tallies') or {}).values())
        return 'no independent observation yet'+(' (%d recorded, not counted)'%skipped if skipped else '')
    families=est.get('families') or 0
    retention={'demonstrated':'retention demonstrated','gap_observed':'a delayed check showed a gap'}.get(est.get('retention'),'retention untested')
    return '%d independent observation%s, %d task famil%s; %s'%(n,'' if n==1 else 's',families,'y' if families==1 else 'ies',retention)


def build_report(store,row,coverage):
    window=row['state'].get('goal_window') or {'id':row['id'],'started_at':None,
        'origin':row['state'].get('goal_origin','supplied_context'),'date_known':False}
    started=window.get('started_at')
    retained={r['later_episode_id'] for r in store.rows('''SELECT r.later_episode_id
        FROM chat_retention_reviews r JOIN chat_episodes a ON a.id=r.earlier_episode_id
        JOIN chat_episodes b ON b.id=r.later_episode_id
        JOIN chat_episode_skill ka ON ka.episode_id=a.id
        JOIN chat_episode_skill kb ON kb.episode_id=b.id
        WHERE a.course_id=? AND b.course_id=? AND r.verified=1 AND ka.verified=1 AND kb.verified=1
        AND ka.goal_id=r.goal_id AND kb.goal_id=r.goal_id
        AND ka.requirement_index=r.requirement_index AND kb.requirement_index=r.requirement_index
        AND a.independent=1 AND b.independent=1 AND a.novelty_verified=1 AND b.novelty_verified=1
        AND a.outcome='correct' AND b.outcome='correct' AND a.assistance='[]' AND b.assistance='[]'
        AND b.answered-a.answered>=?''',(row['course_id'],row['course_id'],DAY))}
    advanced={r['episode_id'] for r in store.rows('''SELECT x.episode_id FROM chat_challenge_checks x
        JOIN chat_episodes e ON e.id=x.episode_id
        WHERE e.course_id=? AND x.verified=1 AND e.independent=1 AND e.novelty_verified=1
        AND e.outcome='correct' AND e.assistance='[]' ''',(row['course_id'],))}
    imported={}
    if started is None:
        evidence=row['state'].get('import_report',{}).get('evidence',[])
        for i,entry in enumerate(evidence):
            if i<len(IMPORT_LINKS):imported.setdefault(IMPORT_LINKS[i],[]).append(entry)
    # The shared ledger's counted evidence per requirement: rows for the whole goal and rows for that requirement.
    now=time.time();counted={};cards={}
    for o in ledger.observations(store,row['course_id'],dimension='overall'):counted.setdefault(o.skill_id,[]).append(o)
    def evidence(goal_id,index):
        rows=[o for o in counted.get(goal_id,[]) if o.facet in ('',str(index))];key=tuple(o.obs_id for o in rows)
        if key not in cards:     # most requirements share one set of rows, often none
            est=learner_model.estimate(rows,now,skill_id=goal_id,dimension='overall');n=est['n_effective']
            cards[key]=(estimate_card(est),'none' if not n else 'thin' if n==1 else 'repeated')
        return cards[key]
    items=[]
    for goal in coverage.get('goals',[]):
        requirements=[]
        for index,req in enumerate(goal.get('requirements',[])):
            events=req.get('evidence',[]);observed=imported.get((goal['id'],index),[])
            card,confidence=evidence(goal['id'],index)
            eligible=[e for e in events if e.get('independent') and e.get('outcome')=='correct' and not e.get('assistance')]
            delay_ok=any(e['episode_id'] in retained for e in eligible)
            harder=any(e['episode_id'] in advanced for e in eligible)
            successful=any(e.get('outcome')=='correct' or repaired(e) for e in events) or any(e.get('outcome')=='correct_assisted' for e in observed)
            assessed=[e for e in events if e.get('outcome') not in (None,'unassessed','no_response')]
            attempted=bool(assessed or any(e.get('outcome')!='unassessed' for e in observed))
            level=4 if delay_ok and harder else 3 if delay_ok else 2 if successful else 1 if attempted else 0
            latest=max(assessed,key=lambda e:e.get('answered') or 0) if assessed else None
            # New unresolved difficulty is visible even after an earlier success.
            if latest and latest.get('outcome') in ('incorrect','partial','uncertain'):
                level=2 if repaired(latest) else 1
            latest_error=latest and latest.get('outcome') in ('incorrect','partial','uncertain')
            has_help=any(e.get('assistance') for e in events) or any(e.get('assisted') for e in observed)
            note=('Proof repaired; a fresh independent check is due.' if latest_error and repaired(latest) else
                  'The latest grade was uncertain, so it is not counted either way.' if latest_error and latest.get('outcome')=='uncertain' else
                  'Needs practice or justification.' if latest_error else
                  observed[-1].get('note','') if observed and not assessed else
                  'Retained with independently checked harder work.' if level==4 else
                  'Independent success repeated after a recorded delay.' if level==3 else
                  'Independent success; delayed check still due.' if eligible else
                  'Correct with assistance; independent transfer remains untested.' if successful and has_help else
                  'Correct; independent transfer and retention remain unverified.' if successful else
                  'Needs practice or justification.' if attempted else 'No assessed attempt yet.')
            requirements.append({'id':req['id'],'text':req['text'],'level':level,'status':LABELS[level],
                'note':note,'evidence_count':len(events)+len(observed),
                'estimate':card,'confidence':confidence,
                'attempts_since_goal':sum(started is not None and (e.get('answered') or 0)>=started for e in events)})
        levels=[r['level'] for r in requirements]
        if not levels:level=0
        elif all(x>=4 for x in levels):level=4
        elif all(x>=3 for x in levels):level=3
        elif all(x>=2 for x in levels):level=2
        elif any(levels):level=1
        elif goal.get('goal_evidence'):level=1
        else:level=0
        items.append({'id':goal['id'],'title':goal['target'],'section':goal.get('section'),
                      'level':level,'status':LABELS[level],'requirements':requirements})
    for board in coverage.get('imported_board_skills',[]):
        events=board.get('evidence',[])
        level=2 if any(e.get('outcome')=='correct' for e in events) else 1 if events else 0
        items.append({'id':board['id'],'title':board['text'],'section':None,'level':level,
            'status':LABELS[level],'requirements':[{'text':board['provenance'],'level':level,'status':LABELS[level]}]})
    # Unmapped observations stay visible rather than being assigned to the wrong skill.
    for evidence in coverage.get('unassigned_evidence',[]):
        if started is not None and (evidence.get('answered') or 0)<started:continue
        if not evidence.get('first_answer'):continue
        level=2 if evidence.get('outcome')=='correct' else 1
        items.append({'id':'episode:'+evidence['episode_id'],'title':evidence.get('skill') or 'Practice',
            'level':level,'status':LABELS[level],'section':None,'requirements':[
                {'text':evidence.get('problem',''),'level':level,'status':LABELS[level],
                 'note':'Evidence is not yet matched to a specific requirement.'}]})
    return {'goal':row['goal'],'window':window,'items':items,
            'counts':{str(n):sum(i['level']==n for i in items) for n in range(5)}}
