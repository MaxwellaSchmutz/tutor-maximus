// Sign-in form. After sign-in: back to the page that sent the visitor here, else the course list.
const form=document.getElementById('signin'),error=document.getElementById('signin-error');
form.addEventListener('submit',async event=>{
  event.preventDefault();
  const button=form.querySelector('button'),data=new FormData(form);
  button.disabled=true;error.textContent='';
  try{
    const reply=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:data.get('name'),password:data.get('password')})});
    if(!reply.ok){const body=await reply.json().catch(()=>({}));throw new Error(typeof body.detail==='string'?body.detail:'Sign-in failed. Try again.');}
    const next=new URLSearchParams(location.search).get('next')||'';
    location.replace(/^\/(?![\/\\])/.test(next)?next:'/');
  }catch(problem){error.textContent=problem instanceof TypeError?'The service cannot be reached. Try again.':problem.message;button.disabled=false;}
});
