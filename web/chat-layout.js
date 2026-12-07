/* Small, escaped view helpers for the plain conversation. */
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export function mathToolbar(locked,waiting){
 const symbols=[['∀','For all'],['∃','There exists'],['∈','Element of'],['∉','Not an element of'],['⊆','Subset'],['ℤ','Integers'],['ℝ','Real numbers'],['→','Maps to'],['↦','Maps input to'],['≠','Not equal'],['≡','Congruent']];
 const add='<details class="chat-add"><summary aria-label="Add work" title="Add work">+</summary><div class="chat-add-menu">'+[['write','Write your response'],['phone','Upload photo from QR'],['attach','Photo upload']].map(([key,label])=>'<button type="button" data-'+key+' '+(locked?'disabled':'')+'>'+label+'</button>').join('')+'</div></details>';
 return '<div class="chat-composer-tools">'+add+'<div class="chat-math-symbols" role="toolbar" aria-label="Math symbols">'+symbols.map(([symbol,label])=>'<button type="button" class="chat-math-symbol" data-math-symbol="'+symbol+'" aria-label="'+label+'" title="'+label+'" '+(locked?'disabled':'')+'>'+symbol+'</button>').join('')+'</div><button class="chat-send" aria-label="Send message" title="Send message (Enter)" '+(locked||waiting?'disabled':'')+'><svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M12 19V5m-6 6 6-6 6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></button></div>';
}
export function focusTimer(session,open,busy){
 const t=session?.timer||{},state=t.state||'paused';
 const actions={running:['pause','Pause'],paused:['resume','Resume'],finish_problem:['problem_done','I finished this problem'],break_ready:['start_break','Start break'],on_break:['end_break','End break']};
 const [action,label]=actions[state]||actions.paused;
 return '<div class="chat-timer-wrap"><button class="chat-timer-trigger" data-timer-toggle data-state="'+esc(state)+'" aria-expanded="'+open+'" aria-controls="focus-timer"><span class="timer-dot"></span>Timer'+(state==='running'?'<span data-timer-mini></span>':'')+'</button><section class="chat-timer-popover" id="focus-timer" '+(open?'':'hidden')+' aria-label="Focus timer"><h2>Focus timer</h2><div class="chat-timer-value" data-timer-value>--:--</div><form id="timer-duration"><label for="focus-minutes">Minutes</label><div class="timer-duration-row"><input id="focus-minutes" data-next-minutes type="number" min="1" max="1440" value="'+Math.max(1,Math.round((Number(t.duration_seconds)||2700)/60))+'" required><button class="chat-small-button" '+(busy?'disabled':'')+'>Start</button></div></form><p>'+(state==='finish_problem'?'Time is up. Finish this problem before your break.':state==='break_ready'?'Ready for a break.':state==='on_break'?'On a break.':state==='paused'?'Paused.':'Focus time is running.')+'</p><div class="chat-timer-actions"><button class="chat-small-button" data-timer-action="'+action+'">'+label+'</button></div></section></div>';
}
export function chatTools(locked,sealed){
 return '<details class="chat-tools"><summary aria-label="Tools" title="Tools">⋯</summary><div class="chat-tools-menu">'+[
 ['course-problem','Course problem',locked||sealed]
 ].map(([key,label,disabled])=>'<button type="button" data-'+key+' '+(disabled?'disabled':'')+'>'+label+'</button>').join('')+'</div></details>';
}
export function progressIcon(level){
 const names=['Unassessed','Working','Practiced','Retained','Harder work complete'];
 const n=Math.max(0,Math.min(4,Number(level)||0));
 return '<span class="goal-status" data-level="'+n+'" role="img" aria-label="'+names[n]+'" title="'+names[n]+'">'+(n===4?'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7l5 4 4-7 4 7 5-4-2 12H5Z"/><path d="M5 22h14"/></svg>':'')+'</span>';
}
export function goalProgress(session){
 const track=session?.progress?.track,waiting=session?.pending?.kind==='plan';
 const heading='<div class="goal-progress-heading"><h2>Progress</h2><span>Since your last goal</span></div>';
 if(session?.progress?.sealed)return '<aside class="chat-progress" aria-label="Learning progress">'+heading+'<p class="chat-progress-empty">Feedback opens after your independent attempt.</p></aside>';
 const goal=track?.goal||session?.goal||'Tell me your learning goal in the chat.';
 const items=Array.isArray(track?.items)?track.items:[];
 const legend=['Unassessed','Working','Practiced','Retained','Challenge'].map((name,i)=>'<span title="'+(['No assessed attempt','Learning or repairing','Correct practice; independent retention still due','Independent success and a delayed recheck','Retained skill plus independently checked harder work'][i])+'">'+progressIcon(i)+'<small>'+name+'</small></span>').join('');
 const list=items.map(item=>'<li><details class="goal-topic" data-goal-id="'+esc(item.id)+'"><summary>'+progressIcon(item.level)+'<span>'+esc(item.title)+'</span></summary><ul>'+item.requirements.map(req=>'<li>'+progressIcon(req.level)+'<div><p>'+esc(req.text)+'</p>'+(req.note?'<small>'+esc(req.note)+'</small>':'')+'</div></li>').join('')+'</ul></details></li>').join('');
 const parked=session?.plan?.parking_lot||[];
 return '<aside class="chat-progress" aria-label="Learning progress">'+heading+'<p class="chat-goal" title="'+esc(goal)+'">'+esc(goal)+'</p><div class="goal-legend" aria-label="Progress stages">'+legend+'</div>'+(waiting?'<p class="chat-progress-empty" role="status">Updating your goal…</p>':'')+(items.length?'<ol class="goal-topic-list">'+list+'</ol>':'<p class="chat-progress-empty">Your goal’s skills will appear here as the plan is prepared.</p>')+(parked.length?'<details class="goal-parking"><summary>For later</summary>'+parked.map(p=>'<p>'+esc(typeof p==='string'?p:p.title||p.topic||'Deferred material')+'</p>').join('')+'</details>':'')+'</aside>';
}
export function contextReport(session){
 const report=session?.progress?.context_report;
 if(!report?.evidence?.length)return '';
 return '<section class="chat-progress-section chat-context-report"><h3>From your conversation</h3><p class="chat-progress-empty">'+(session.goal_origin==='supplied_context'?'Your starting progress, inferred from the supplied turns.':'Earlier evidence; your current goal is tracked separately above.')+'</p><ul class="context-evidence">'+report.evidence.map(e=>'<li data-evidence-status="'+esc(e.status)+'"><strong>'+esc(e.skill)+'</strong><span>'+(e.status==='not_yet'?'Not assessed':'Shaky')+(e.outcome==='correct_assisted'?' · correct with a cue':e.outcome==='uncertain'?' · unresolved evidence':'')+'</span><p>'+esc(e.note)+'</p><small>Source: turns '+e.turns.map(Number).join(', ')+' · original dates unknown</small><details><summary>Next check</summary><p>'+esc(e.next)+'</p></details></li>').join('')+'</ul><p class="chat-progress-empty">'+esc(report.retention)+'</p></section>';
}
export function sourceNotice(d){
 if(!d)return '';
 if(d.checking)return '<div class="chat-source-status" role="status"><span class="source-spinner" aria-hidden="true"></span><div><strong>Wait — checking saved materials</strong><span>Loading source maps.</span></div></div>';
 if(d.waiting){
  const phases=[...new Set((d.sources||[]).filter(x=>x.status==='running').map(x=>x.phase==='pro'?'Pro is building source maps':'Flash is structuring source content'))];
  const mapped=(d.sources||[]).filter(x=>['ready','partial'].includes(x.status)).length;
  return '<div class="chat-source-status" role="status"><span class="source-spinner" aria-hidden="true"></span><div><strong>Wait — preparing your materials</strong><span>'+esc(phases.join(' · ')||'Sources are queued')+'. '+(d.done_parts||0)+'/'+(d.total_parts||0)+' readable parts structured; '+mapped+'/'+(d.total||0)+' source maps finished.</span></div></div>';
 }
 if(d.failed)return '<div class="chat-source-status source-warning" role="alert"><div><strong>'+d.failed+' source '+(d.failed===1?'map needs':'maps need')+' a retry</strong><span>'+esc(d.error||'Original files and completed parts are saved.')+'</span>'+(d.sources||[]).filter(x=>x.status==='failed').map(x=>'<span>'+esc(x.name)+': '+esc(x.error)+'</span>').join('')+'</div><button class="chat-small-button" data-digest-retry>Retry</button></div>';
 if(d.partial)return '<details class="source-partial"><summary>'+d.partial+' '+(d.partial===1?'source has':'sources have')+' unread or unconfirmed content</summary><p>Readable text has been structured by Flash and mapped by Pro. Images and diagrams below have not been fully digested.</p>'+d.sources.filter(x=>['partial','unreadable'].includes(x.status)).map(x=>'<p>'+esc(x.name)+' · '+(x.unreadable||0)+' '+(x.unreadable===1?'page':'pages')+' need review</p>').join('')+'<button class="chat-small-button" data-resume-materials>Review materials</button></details>';
 return '';
}
