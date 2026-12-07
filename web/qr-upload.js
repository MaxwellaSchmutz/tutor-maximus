import {qrcode} from './vendor/qrcode-generator/qrcode.mjs';

// The phone link is a short-lived, scoped capability. It is encoded locally;
// neither the URL nor the photo is sent to a QR-generation service.
function drawCode(canvas, value){
  const qr=qrcode(0,'M');
  qr.addData(value,'Byte');
  qr.make();
  const cells=qr.getModuleCount(),quiet=4,pixel=6;
  canvas.width=canvas.height=(cells+quiet*2)*pixel;
  const ctx=canvas.getContext('2d');
  ctx.fillStyle='#fff';ctx.fillRect(0,0,canvas.width,canvas.height);
  ctx.fillStyle='#000';
  for(let y=0;y<cells;y++)for(let x=0;x<cells;x++){
    if(qr.isDark(y,x))ctx.fillRect((x+quiet)*pixel,(y+quiet)*pixel,pixel,pixel);
  }
}

/** Open a temporary phone-photo handoff for exactly one saved question.
 * api(path,body?) uses the workspace's authenticated, CSRF-protected API.
 * onPhotos([{id,data_url}]) must durably add photos or throw; called once per new photo ID.
 * canReceive() must become false if the question or submission state changes.
 */
export async function openPhonePhoto({courseId,sessionId,questionId,api,onPhotos,canReceive,path:customPath,requestField='question_id'}){
  const path=customPath||`/api/courses/${encodeURIComponent(courseId)}/study/${encodeURIComponent(sessionId)}/photo-transfers`;
  // Duplicated tabs may inherit sessionStorage; the workspace assigns each
  // active tab a distinct ID before opening this module.
  const tabId=sessionStorage.getItem('studio-tab-id')||'default';
  const transferKey=`studio-phone-transfer:${tabId}:${courseId}:${sessionId}:${questionId}`;
  const dialog=document.createElement('dialog');
  dialog.className='phone-photo-dialog';
  dialog.setAttribute('aria-labelledby','phone-photo-title');
  dialog.innerHTML=`<div class="phone-photo-card">
    <div class="phone-photo-heading"><div><span class="phone-photo-eyebrow">Phone to workspace</span><h2 id="phone-photo-title">Add a photo from your phone</h2></div><button type="button" class="phone-photo-close" aria-label="Close phone photo upload">×</button></div>
    <p>Scan the code with your phone’s camera. Keep this window open while you take or choose photos.</p>
    <p class="phone-photo-network" hidden>Your phone and computer need to be on the same Wi-Fi network.</p>
    <div class="phone-photo-qr-wrap"><canvas class="phone-photo-qr" role="img" aria-label="QR code for the temporary phone photo upload" hidden></canvas><span class="phone-photo-loading">Preparing your code…</span></div>
    <p class="phone-photo-status" role="status" aria-live="polite">Connecting…</p>
    <details class="phone-photo-copy" hidden><summary>Can’t scan? Copy the temporary link</summary><label>Temporary upload link<input readonly aria-label="Temporary phone upload link"></label><button type="button" class="phone-photo-copy-button">Copy link</button><p>Open this link on your phone. Anyone with it can send photos until it expires.</p></details>
    <button type="button" class="phone-photo-download" hidden>Download received photos</button>
    <button type="button" class="phone-photo-finish">Done</button>
  </div>`;
  document.body.append(dialog);
  const canvas=dialog.querySelector('canvas'),status=dialog.querySelector('.phone-photo-status');
  const loading=dialog.querySelector('.phone-photo-loading'),copy=dialog.querySelector('.phone-photo-copy');
  const linkInput=copy.querySelector('input'),download=dialog.querySelector('.phone-photo-download');
  const closeButtons=[dialog.querySelector('.phone-photo-close'),dialog.querySelector('.phone-photo-finish')];
  let saved;try{saved=JSON.parse(sessionStorage.getItem(transferKey)||'null');}catch{}
  if(saved?.transfer?.expires_at&&saved.transfer.expires_at*1000<=Date.now())saved=null;
  const seen=new Set(Array.isArray(saved?.seen)?saved.seen:[]),received=new Map();
  let transfer=null,stopped=false,timer=null,processing=false;
  function saveTransfer(){try{sessionStorage.setItem(transferKey,JSON.stringify({transfer,seen:[...seen]}));}catch{}}
  function say(message){status.textContent=message;}
  function setProcessing(value){processing=value;for(const button of closeButtons)button.disabled=value;}
  async function closeTransfer(){
    stopped=true;clearTimeout(timer);
    if(transfer)try{await api(`${path}/${encodeURIComponent(transfer.transfer_id)}/close`,{});sessionStorage.removeItem(transferKey);}catch{}
  }
  async function finish(){
    if(processing)return;
    const old=dialog;
    if(old.open)old.close();old.remove();
    await closeTransfer();
  }
  for(const button of closeButtons)button.addEventListener('click',()=>void finish());
  dialog.addEventListener('cancel',event=>{event.preventDefault();void finish();});
  dialog.addEventListener('close',()=>{if(!stopped)void finish();});
  dialog.querySelector('.phone-photo-copy-button').addEventListener('click',async()=>{
    try{await navigator.clipboard.writeText(linkInput.value);say('Link copied. Open it on your phone.');}
    catch{linkInput.focus();linkInput.select();say('Select and copy the link above.');}
  });
  download.addEventListener('click',()=>{
    for(const [id,url] of received){if(seen.has(id))continue;const a=document.createElement('a');a.href=url;a.download='tutor-phone-photo.jpg';document.body.append(a);a.click();a.remove();}
  });
  dialog.showModal();
  closeButtons[0].focus();
  try{
    if(!canReceive())throw new Error('Return to your current question before adding photos.');
    transfer=saved?.transfer||await api(path,{[requestField]:questionId});
    if(stopped){await closeTransfer();return;}
    if(!canReceive())throw new Error('The question changed. Close this window and open a new code.');
    if(typeof transfer.url!=='string'||!/^https?:\/\//i.test(transfer.url)||!transfer.transfer_id)throw new Error('The phone link could not be prepared. Try again.');
    dialog.querySelector('.phone-photo-network').hidden=new URL(transfer.url).protocol==='https:';
    saveTransfer();drawCode(canvas,transfer.url);
    canvas.hidden=false;loading.hidden=true;copy.hidden=false;linkInput.value=transfer.url;
    say('Ready to scan. Photos will appear in your response.');
  }catch(err){
    if(!stopped){loading.textContent='Code unavailable';say(err.message||'Could not start phone upload. Try again.');}
    if(transfer)void closeTransfer();
    return;
  }
  async function poll(){
    if(stopped)return;
    if(!canReceive()){say('The question or submission changed. Close this window and open a new code.');return;}
    try{
      const result=await api(`${path}/${encodeURIComponent(transfer.transfer_id)}`);
      if(stopped)return;
      if(!canReceive()){say('The question or submission changed. Close this window and open a new code.');return;}
      if(result.question_id!==questionId)throw new Error('The current question changed. Open a new code.');
      if(['expired','closed'].includes(result.status)){try{sessionStorage.removeItem(transferKey);}catch{}say('This code has expired. Close this window and open a new code.');return;}
      const incoming=(Array.isArray(result.photos)?result.photos:[]).filter(photo=>photo&&typeof photo.id==='string'&&!seen.has(photo.id));
      for(const item of incoming)if(typeof item.data_url==='string')received.set(item.id,item.data_url);
      if(incoming.length){
        setProcessing(true);say('Adding photos to your response…');
        try{
          await onPhotos(incoming);
          for(const item of incoming)seen.add(item.id);
          saveTransfer();
          download.hidden=true;
          say(`${seen.size} ${seen.size===1?'photo received':'photos received'} for this response. You can add more from your phone.`);
        }catch(err){download.hidden=false;say(err.message||'Could not add the received photos. Download them or try again.');}
        finally{setProcessing(false);}
      }
      if(!stopped)timer=setTimeout(poll,1600);
    }catch(err){
      if(!stopped){
        if(err.status===404||err.status===410){try{sessionStorage.removeItem(transferKey);}catch{}say('This code is no longer active. Close this window and open a new code.');return;}
        say(err.message||'Connection interrupted. Reconnecting…');timer=setTimeout(poll,3000);
      }
    }
  }
  void poll();
}
