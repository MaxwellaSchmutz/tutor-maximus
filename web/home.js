// Course list: one card per course of the signed-in account, from GET /api/home.
const list=document.getElementById('courses');
function note(text){const p=document.createElement('p');p.className='site-note';p.textContent=text;list.replaceChildren(p);}
function card(course){
  const node=document.createElement(course.href?'a':'div'),title=document.createElement('h2'),status=document.createElement('p');
  node.className='site-card course-card';if(course.href)node.href=course.href;
  title.textContent=course.title;status.textContent=course.status;node.append(title,status);
  if(course.next){const next=document.createElement('p');next.className='course-next';next.textContent=course.next;node.append(next);}
  return node;
}
async function load(){
  try{
    const reply=await fetch('/api/home',{cache:'no-store'});
    if(reply.status===401){location.replace('/');return;}
    if(!reply.ok)throw new Error();
    const home=await reply.json();
    if(home.courses.length)list.replaceChildren(...home.courses.map(card));else note('No courses yet.');
  }catch{note('The course list could not be loaded. Reload the page.');}
}
void load();
