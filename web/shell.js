// Site header, the same on every page. Plain script: <script src="shell.js"></script>.
// Shows the brand, the course named in <body data-course>, the signed-in name and Sign out.
(function(){
  var script=document.currentScript,mark=script&&script.src?new URL('mark.svg',script.src).href:'/assets/mark.svg';
  function el(tag,cls,text){var node=document.createElement(tag);node.className=cls;if(text)node.textContent=text;return node;}
  function build(){
    if(document.querySelector('.site-bar'))return;
    var bar=el('header','site-bar'),brand=el('a','site-brand'),img=document.createElement('img'),course=el('span','site-course'),user=el('div','site-user');
    brand.href='/';brand.setAttribute('aria-label','Tutor Maximus');img.src=mark;img.alt='';img.width=24;img.height=24;brand.append(img,el('span','','Tutor Maximus'));
    function setCourse(title){course.textContent=title||'';course.hidden=!title;}
    setCourse(document.body.dataset.course);
    bar.append(brand,course,user);document.body.prepend(bar);document.body.classList.add('has-bar');
    window.siteBar={course:setCourse,name:''};
    fetch('/api/me',{cache:'no-store'}).then(function(r){return r.ok?r.json():null;}).then(function(me){
      if(!me||!me.name)return;
      window.siteBar.name=me.name;
      var out=el('button','site-button quiet','Sign out');out.type='button';
      out.onclick=function(){out.disabled=true;fetch('/api/logout',{method:'POST',headers:{'x-csrf-token':me.csrf}}).catch(function(){}).then(function(){location.href='/';});};
      var name=el('span','site-name',me.name);name.title=me.name;user.append(name,out);
    }).catch(function(){});
  }
  if(document.body)build();else document.addEventListener('DOMContentLoaded',build);
})();
