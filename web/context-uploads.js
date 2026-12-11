import {sourceNotice} from './chat-layout.js';
const CHUNK = 8 * 1024 * 1024;
const LIMIT = 5_000_000_000;
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const uploadKey = courseId => `course-context-uploads:${courseId}`;
const readRecords = courseId => { try { return JSON.parse(localStorage.getItem(uploadKey(courseId)) || '[]'); } catch { return []; } };
const saveRecords = (courseId, records) => localStorage.setItem(uploadKey(courseId), JSON.stringify(records));
const hexHash = async blob => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', await blob.arrayBuffer())), b => b.toString(16).padStart(2, '0')).join('');
const sizeText = n => n >= 1_000_000_000 ? `${(n / 1_000_000_000).toFixed(2)} GB` : `${(n / 1_000_000).toFixed(1)} MB`;

// Retains upload identity before any request, and the digest before each PUT.
// Reselecting a file verifies every committed chunk before continuing.
export function openCourseDialog({ api, csrf, onRefreshCourses, onOpenCourse, onSaveDraft, onClassicSources, existingCourse = null }) {
 let courseId = existingCourse?.id || null, records = courseId ? readRecords(courseId) : [], uploads = [], running = false, stopped = false, abort = null, files = [], cancelling = new Set(), allowUnreadable = false, reviewing = false;
 const dialog = document.createElement('dialog');
 dialog.className = 'chat-dialog context-dialog'; dialog.setAttribute('aria-label', existingCourse ? 'Course materials' : 'New class');
 dialog.innerHTML = `<div class="chat-dialog-body"><div class="chat-dialog-head"><h2>${existingCourse ? 'Course materials' : 'New class'}</h2><button type="button" class="chat-icon-button" data-close aria-label="Close">&times;</button></div><form id="context-form">${existingCourse ? '' : '<label>Class name<input name="title" required maxlength="200"></label><label>What are you learning?<textarea name="goal" required maxlength="6000"></textarea></label>'}<label>Course materials<input name="files" type="file" accept=".pdf,.txt,.md,.markdown,.py,.png,.jpg,.jpeg,.webp,application/pdf,text/plain,text/markdown,text/x-python,image/png,image/jpeg,image/webp" multiple></label><p>Up to 5 GB of original files combined per class. Indexing can take time and use additional disk space. Images and scanned pages need your review. PDFs, text, Markdown, Python (.py) files and PNG, JPEG or WebP images are accepted.</p><p>Choose a source type for each file. Answer keys stay private; submitted or graded work is not automatically counted as your learning evidence.</p><div class="context-selected"></div><div class="context-list" aria-live="polite"></div><div class="context-digest" aria-live="polite"></div><p data-defer-warning hidden>Setting unread material aside excludes the whole file from tutoring. Generated problems cannot be compared with that file until it is included again.</p><div class="chat-error" role="alert" hidden></div><div class="chat-dialog-actions"><button class="chat-primary" data-submit>${existingCourse ? 'Upload selected files' : 'Create class'}</button><button type="button" class="chat-small-button" data-continue-unreadable hidden>Set unread materials aside and continue</button><button type="button" class="chat-small-button" data-later>Continue later</button>${existingCourse?'<button type="button" class="chat-small-button" data-earlier-sources>Earlier course materials</button>':''}</div></form></div>`;
 document.body.append(dialog);
 const form=dialog.querySelector('form'), fileInput=form.querySelector('[name=files]'), selected=form.querySelector('.context-selected'), list=form.querySelector('.context-list'), error=form.querySelector('[role=alert]'), submit=form.querySelector('[data-submit]');
 const url=()=>`/api/courses/${encodeURIComponent(courseId)}/context-uploads`;
 const showError=message=>{error.textContent=message;error.hidden=!message;};
 function draw(){
  const byId=new Map(uploads.map(u=>[u.id,u]));
  const entries=records.map(record=>({record,upload:byId.get(record.uploadId)}));
  const known=new Set(records.map(r=>r.uploadId));for(const upload of uploads)if(!known.has(upload.id))entries.push({record:null,upload});
  list.innerHTML=entries.map(({record,upload})=>{const name=upload?.name||record?.name||'Material',size=upload?.size??record?.size??0,offset=upload?.offset??record?.offset??0,status=upload?.status||'waiting',detail=cancelling.has(upload?.id)?'Cancelling...':upload?.deferred?'Set aside; excluded from tutoring and problem checks.':upload?.error||({uploading:`${sizeText(offset)} of ${sizeText(size)} uploaded`,indexing:`Reading material${upload?.total_units?` (${upload.indexed_units||0}/${upload.total_units})`:''}...`,ready:'Ready',partial:'Partly indexed; some content could not be read.',unreadable:upload?.role==='key'?'Private answer key saved; visual content has not been read.':'Saved, but could not be read.',failed:'Could not finish reading this material.'}[status]||'Ready to upload');return `<div class="context-item" data-upload-id="${escapeHtml(upload?.id||'')}"><div class="context-item-heading"><strong>${escapeHtml(name)}</strong>${upload?`<button type="button" class="context-remove" data-remove-upload ${running||cancelling.has(upload.id)?'disabled':''}>${status==='uploading'?'Cancel upload':'Remove'}</button>`:''}</div><small>${escapeHtml(detail)}</small>${upload?.deferred?'<button type="button" class="chat-small-button" data-include-upload>Include again</button>':''}${status==='uploading'||status==='waiting'?`<progress value="${Number(offset)||0}" max="${Number(size)||1}"></progress>`:''}${upload&&upload.role!=='key'&&['partial','unreadable'].includes(status)?`<div class="context-review-actions"><label>Page <input data-review-page type="number" min="1" max="${Number(upload.total_units)||1}" value="1"></label><button type="button" class="chat-small-button" data-read-page>Read and confirm a page</button></div><div class="context-review"></div>`:''}</div>`;}).join('');
  const blocked=uploads.filter(u=>!u.deferred&&(['failed','unreadable'].includes(u.status)||(u.status==='partial'&&u.unreadable_units&&['book','practice','assessment'].includes(u.role))));
  form.querySelector('[data-continue-unreadable]').hidden=!blocked.length;form.querySelector('[data-defer-warning]').hidden=!blocked.length;
 }
 async function refresh(){if(!courseId)return;const result=await api(url());uploads=Array.isArray(result.uploads)?result.uploads:[];if(!reviewing)draw();return result;}
 async function createCourse(){if(courseId)return;const values=new FormData(form);await onSaveDraft();const result=await api('/api/courses',{title:String(values.get('title')||'').trim(),goal:String(values.get('goal')||'').trim(),minutes:30,defer_prepare:true});courseId=result.id;records=readRecords(courseId);await onRefreshCourses();form.querySelectorAll('[name=title],[name=goal]').forEach(el=>el.disabled=true);}
 function recordFor(file,role){
  let record=records.find(r=>r.name===file.name&&r.size===file.size&&r.modified===file.lastModified&&r.status!=='ready');
  if(record&&record.role!==role)throw new Error(`The source type for ${file.name} cannot change while resuming. Remove the old upload first.`);
  if(!record){record={name:file.name,size:file.size,modified:file.lastModified,role,eventId:crypto.randomUUID(),uploadId:null,offset:0,hashes:{},status:'waiting'};records.push(record);saveRecords(courseId,records);}
  return record;
 }
 async function uploadFile(file,role){
  const record=recordFor(file,role);
  if(!record.uploadId){const created=await api(url(),{name:file.name,size:file.size,role:record.role,event_id:record.eventId});record.uploadId=created.upload.id;saveRecords(courseId,records);}
  let current=(await api(`${url()}/${encodeURIComponent(record.uploadId)}`)).upload;
  if(current.name!==file.name||current.size!==file.size)throw new Error(`Select the original file again for ${file.name}.`);
  if(current.status!=='uploading'){record.status=current.status;record.offset=current.offset;saveRecords(courseId,records);return;}
  for(let pos=0;pos<current.offset;pos+=CHUNK){const part=file.slice(pos,Math.min(pos+CHUNK,file.size)),hash=await hexHash(part);if(!record.hashes[String(pos)]||record.hashes[String(pos)]!==hash)throw new Error(`${file.name} differs from the file previously uploaded. Reselect the original file.`);}
  while(current.offset<file.size){
   if(stopped)throw new Error('Upload paused. Reselect the same files to continue.');
   const pos=current.offset,part=file.slice(pos,Math.min(pos+CHUNK,file.size)),hash=await hexHash(part);record.hashes[String(pos)]=hash;saveRecords(courseId,records);
   let response,lastError;
   for(let attempt=0;attempt<5;attempt++){
    if(stopped)throw new Error('Upload paused. Reselect the same files to continue.');
    try{abort=new AbortController();response=await fetch(`${url()}/${encodeURIComponent(record.uploadId)}`,{method:'PUT',headers:{'X-CSRF-Token':csrf(),'Upload-Offset':String(pos),'X-Chunk-SHA256':hash,'Content-Type':'application/octet-stream'},body:part,signal:abort.signal});abort=null;if(response.ok||![429,502,503,504].includes(response.status))break;lastError=new Error(`Upload temporarily unavailable (${response.status}).`);}
    catch(e){abort=null;if(stopped||e.name==='AbortError')throw e;lastError=e;}
    if(attempt<4)await new Promise(resolve=>setTimeout(resolve,Math.min(8000,500*2**attempt)));
   }
   if(!response)throw lastError||new Error('Upload failed. Reselect the file to retry.');
   if(!response.ok){const info=await response.json().catch(()=>({}));throw new Error(typeof info.detail==='string'?info.detail:`Upload failed (${response.status}). Reselect the file to retry.`);}
   current=(await response.json()).upload;record.offset=current.offset;saveRecords(courseId,records);const index=uploads.findIndex(u=>u.id===current.id);if(index<0)uploads.push(current);else uploads[index]=current;draw();
  }
  current=(await api(`${url()}/${encodeURIComponent(record.uploadId)}/complete`,{})).upload;record.status=current.status;record.offset=current.offset;saveRecords(courseId,records);await refresh();
 }
 async function waitForIndexing(){
  while(!stopped){await refresh();const chosen=records.filter(r=>r.uploadId).map(r=>uploads.find(u=>u.id===r.uploadId)).filter(Boolean);
   const blocked=chosen.filter(u=>!u.deferred&&(['failed','unreadable'].includes(u.status)||(u.status==='partial'&&u.unreadable_units&&['book','practice','assessment'].includes(u.role))));
   if(blocked.length)throw new Error('Some material has unread pages. Review or remove it, or explicitly set it aside before preparing this class.');
   if(chosen.every(u=>u.deferred||['ready','partial'].includes(u.status)))break;
   await new Promise(resolve=>setTimeout(resolve,1500));
  }
 }
 async function waitForDigests(){const target=dialog.querySelector('.context-digest'),path='/api/courses/'+encodeURIComponent(courseId)+'/source-digests';let result=await api(path,{retry:true});while(!stopped){target.innerHTML=sourceNotice(result);target.querySelector('[data-digest-retry]')?.addEventListener('click',()=>void waitForDigests().catch(e=>showError(e.message)));if(!result.waiting){if(result.failed)throw new Error('Some source maps could not finish. Completed parts are saved; retry preparation.');return;}await new Promise(resolve=>setTimeout(resolve,1500));result=await api(path);}}
 async function finishLater(){stopped=true;abort?.abort();if(courseId){await onRefreshCourses();dialog.close();await onOpenCourse(courseId);}else dialog.close();}
 dialog.querySelectorAll('[data-close],[data-later]').forEach(b=>b.onclick=()=>void finishLater().catch(e=>showError(e.message)));
 form.querySelector('[data-continue-unreadable]').onclick=async()=>{const button=form.querySelector('[data-continue-unreadable]');button.disabled=true;showError('');try{const blocked=uploads.filter(u=>!u.deferred&&(['failed','unreadable'].includes(u.status)||(u.status==='partial'&&u.unreadable_units&&['book','practice','assessment'].includes(u.role))));for(const upload of blocked)await api(`${url()}/${encodeURIComponent(upload.id)}/defer`,{deferred:true});await refresh();allowUnreadable=true;form.requestSubmit();}catch(e){showError(e.message);}finally{button.disabled=false;}};
 dialog.querySelector('[data-earlier-sources]')?.addEventListener('click',()=>{if(running){showError('Pause the current upload before opening earlier materials.');return;}dialog.close();void onClassicSources().catch(e=>showError(e.message));});
 dialog.addEventListener('cancel',ev=>{ev.preventDefault();void finishLater().catch(e=>showError(e.message));});
 dialog.addEventListener('close',()=>{stopped=true;abort?.abort();dialog.remove();});
 fileInput.onchange=()=>{files=[...fileInput.files];selected.innerHTML=files.map((file,i)=>{const old=records.find(r=>r.name===file.name&&r.size===file.size&&r.modified===file.lastModified&&r.status!=='ready'),role=old?.role||'';return `<label>Source type for ${escapeHtml(file.name)}<select required data-file-role="${i}" ${old?'disabled':''}><option value="">Choose source type</option><option value="notes" ${role==='notes'?'selected':''}>Class notes</option><option value="book" ${role==='book'?'selected':''}>Textbook</option><option value="practice" ${role==='practice'?'selected':''}>Practice or assessment</option><option value="key" ${role==='key'?'selected':''}>Answer key</option><option value="learner_work" ${role==='learner_work'?'selected':''}>My work</option></select></label>`;}).join('');showError('');};
 list.addEventListener('click',async ev=>{
  const read=ev.target.closest('[data-read-page]'),confirm=ev.target.closest('[data-confirm-reading]'),remove=ev.target.closest('[data-remove-upload]'),include=ev.target.closest('[data-include-upload]');if(!read&&!confirm&&!remove&&!include)return;
  const item=ev.target.closest('[data-upload-id]'),uploadId=item?.dataset.uploadId,page=Number(item?.querySelector('[data-review-page]')?.value),panel=item?.querySelector('.context-review');
  if(!uploadId||(!remove&&!include&&(!Number.isInteger(page)||page<1)))return;ev.target.disabled=true;showError('');if(read)reviewing=true;
  try{if(include){await api(`${url()}/${encodeURIComponent(uploadId)}/defer`,{deferred:false});await refresh();}else if(remove){const entry=uploads.find(u=>u.id===uploadId),msg=['ready','partial'].includes(entry?.status)?'Remove this stored material and its indexed context?':'Cancel and remove this material?';if(window.confirm(msg)){reviewing=false;const response=await fetch(`${url()}/${encodeURIComponent(uploadId)}`,{method:'DELETE',headers:{'X-CSRF-Token':csrf()}});const result=await response.json().catch(()=>({}));if(!response.ok)throw new Error(result.detail||'Could not remove this material.');if(result.cancel_requested){cancelling.add(uploadId);draw();for(let i=0;i<80&&!stopped;i++){await new Promise(resolve=>setTimeout(resolve,1500));await refresh();if(!uploads.some(u=>u.id===uploadId))break;}cancelling.delete(uploadId);if(uploads.some(u=>u.id===uploadId))throw new Error('Cancellation is still processing. You can check again or retry removal.');}records=records.filter(r=>r.uploadId!==uploadId);saveRecords(courseId,records);await refresh();}}else if(read){const result=await api(`${url()}/${encodeURIComponent(uploadId)}/reading`,{page});panel.innerHTML=`<img class="context-page" src="${url()}/${encodeURIComponent(uploadId)}/pages/${page}" alt="Original page ${page}"><label>Check this reading against the original<textarea data-confirm-text>${escapeHtml(result.reading||'')}</textarea></label><p>Unclear text is marked [?]. Edit it before confirming.</p><button type="button" class="chat-primary" data-confirm-reading>Confirm reading</button>`;}else{const reading=panel.querySelector('[data-confirm-text]').value;await api(`${url()}/${encodeURIComponent(uploadId)}/reading/confirm`,{page,reading});reviewing=false;await refresh();}}
  catch(e){if(read){reviewing=false;draw();}showError(e.message);}finally{if(ev.target.isConnected)ev.target.disabled=false;}
 });
 form.onsubmit=async ev=>{
  ev.preventDefault();if(running)return;running=true;stopped=false;submit.disabled=true;submit.textContent='Wait';showError('');
  try{await createCourse();const status=await refresh();const newBytes=files.filter(f=>!records.some(r=>r.name===f.name&&r.size===f.size&&r.modified===f.lastModified&&(r.uploadId||uploads.some(u=>u.name===r.name&&u.size===r.size)))).reduce((n,f)=>n+f.size,0);if((status.used_bytes||0)+newBytes>LIMIT)throw new Error('These files exceed the 5 GB class limit.');
   for(let i=0;i<files.length;i++){const role=selected.querySelector(`[data-file-role="${i}"]`)?.value;if(!role)throw new Error(`Choose a source type for ${files[i].name}.`);await uploadFile(files[i],role);}
   if(!files.length&&records.some(r=>r.uploadId&&uploads.some(u=>u.id===r.uploadId&&u.status==='uploading')))throw new Error('Reselect the original files to resume the interrupted uploads.');
   await waitForIndexing();await waitForDigests();if(stopped)return;if(!existingCourse||existingCourse.status==='preparing')await api(`/api/courses/${encodeURIComponent(courseId)}/prepare`,{});await onRefreshCourses();dialog.close();await onOpenCourse(courseId);
  }catch(e){if(!stopped)showError(e.name==='AbortError'?'Upload paused. Reselect the same files to continue.':e.message);}finally{running=false;submit.disabled=false;submit.textContent=existingCourse?'Upload selected files':'Create class';}
 };
 dialog.showModal();dialog.querySelector('input')?.focus();if(courseId)void refresh().catch(e=>showError(e.message));
}
