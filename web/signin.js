// Sign-in form. After sign-in: back to the page that sent the visitor here, else this address again
// (the course list, or the workspace for an old link such as /?classic=1).
// Only an address on this site is followed. The browser's own parser decides, so a tab or backslash cannot hide another host.
function local(next){
  try{const url=new URL(next,location.origin);return next&&url.origin===location.origin?url.pathname+url.search+url.hash:'';}catch{return '';}
}
const form=document.getElementById('signin'),error=document.getElementById('signin-error');
form.addEventListener('submit',async event=>{
  event.preventDefault();
  const button=form.querySelector('button'),data=new FormData(form);
  button.disabled=true;error.textContent='';
  try{
    const reply=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:data.get('name'),password:data.get('password')})});
    if(!reply.ok){const body=await reply.json().catch(()=>({}));throw new Error(typeof body.detail==='string'?body.detail:'Sign-in failed. Try again.');}
    const query=new URLSearchParams(location.search),next=local(query.get('next')||'');
    if(next)location.replace(next);else if(query.has('next'))location.replace('/');else location.reload();
  }catch(problem){error.textContent=problem instanceof TypeError?'The service cannot be reached. Try again.':problem.message;button.disabled=false;}
});
