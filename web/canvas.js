const copy=x=>structuredClone(x);
const empty=()=>({pages:[{strokes:[]}],page:0,zoom:1,pan:{x:0,y:0},tool:'pen',history:[],redo:[],version:0,selection:null});

export class Sketchpad{
  constructor(container,ink,onChange){
    this.root=container;this.ink=ink?.pages?.length?copy(ink):empty();this.onChange=onChange;
    this.canvas=container.querySelector('canvas');this.ctx=this.canvas.getContext('2d');
    this.viewport=container.querySelector('.canvas-viewport');this.stroke=null;this.drag=null;
    this.canvas.width=1000;this.canvas.height=1300;
    this.resizeObserver=new ResizeObserver(()=>this.draw());this.resizeObserver.observe(this.viewport);
    this.boundDown=e=>this.down(e);this.boundMove=e=>this.move(e);this.boundUp=e=>this.up(e);
    this.viewport.addEventListener('pointerdown',this.boundDown);
    this.viewport.addEventListener('pointermove',this.boundMove);
    this.viewport.addEventListener('pointerup',this.boundUp);
    this.viewport.addEventListener('pointercancel',this.boundUp);
    this.root.querySelectorAll('[data-tool]').forEach(b=>b.addEventListener('click',()=>{this.ink.tool=b.dataset.tool;this.ui();this.change();}));
    this.root.querySelectorAll('[data-canvas]').forEach(b=>b.addEventListener('click',()=>this.command(b.dataset.canvas)));
    this.ui();this.draw();
  }
  snapshot(){return copy(this.ink);}
  destroy(){this.resizeObserver.disconnect();this.viewport.removeEventListener('pointerdown',this.boundDown);this.viewport.removeEventListener('pointermove',this.boundMove);this.viewport.removeEventListener('pointerup',this.boundUp);this.viewport.removeEventListener('pointercancel',this.boundUp);}
  scale(){return (this.viewport.clientWidth/1000)*this.ink.zoom;}
  point(e){const r=this.viewport.getBoundingClientRect(),s=this.scale();return [(e.clientX-r.left-this.ink.pan.x)/s,(e.clientY-r.top-this.ink.pan.y)/s,Math.max(.1,e.pressure||.5)];}
  remember(){this.ink.history.push({pages:copy(this.ink.pages),page:this.ink.page});if(this.ink.history.length>35)this.ink.history.shift();this.ink.redo=[];}
  down(e){
    if(e.button!==0&&e.pointerType==='mouse')return;e.preventDefault();this.viewport.setPointerCapture(e.pointerId);
    const p=this.point(e);
    if(this.ink.tool==='pan'){this.drag={x:e.clientX,y:e.clientY,pan:copy(this.ink.pan)};return;}
    if(this.ink.tool==='lasso'){this.drag={start:p,end:p};this.ink.selection=null;this.draw();return;}
    this.remember();
    if(this.ink.tool==='eraser'){this.drag={erase:true};this.erase(p);return;}
    this.stroke={id:crypto.randomUUID(),points:[p]};this.ink.pages[this.ink.page].strokes.push(this.stroke);this.draw();
  }
  move(e){
    if(!this.stroke&&!this.drag)return;e.preventDefault();
    if(this.drag?.pan){this.ink.pan={x:this.drag.pan.x+e.clientX-this.drag.x,y:this.drag.pan.y+e.clientY-this.drag.y};this.draw();return;}
    const p=this.point(e);
    if(this.drag?.start){this.drag.end=p;this.draw();return;}
    if(this.drag?.erase){this.erase(p);return;}
    const events=e.getCoalescedEvents?.()||[e];for(const event of events){const point=this.point(event);if(point[0]>=0&&point[0]<=1000&&point[1]>=0&&point[1]<=1300)this.stroke.points.push(point);}
    this.draw();
  }
  up(e){if(!this.drag&&!this.stroke)return;
    if(this.drag?.start){const a=this.drag.start,b=this.drag.end;this.ink.selection={page:this.ink.page,x:Math.min(a[0],b[0]),y:Math.min(a[1],b[1]),width:Math.abs(a[0]-b[0]),height:Math.abs(a[1]-b[1])};}
    this.stroke=null;this.drag=null;this.ink.version++;this.draw();this.ui();this.change();
  }
  erase(p){const radius=15/this.ink.zoom;this.ink.pages[this.ink.page].strokes=this.ink.pages[this.ink.page].strokes.filter(s=>!s.points.some(v=>Math.hypot(v[0]-p[0],v[1]-p[1])<radius));this.draw();}
  command(action){
    if(action==='undo'&&this.ink.history.length){this.ink.redo.push({pages:copy(this.ink.pages),page:this.ink.page});const old=this.ink.history.pop();this.ink.pages=old.pages;this.ink.page=old.page;}
    if(action==='redo'&&this.ink.redo.length){this.ink.history.push({pages:copy(this.ink.pages),page:this.ink.page});const old=this.ink.redo.pop();this.ink.pages=old.pages;this.ink.page=old.page;}
    if(action==='zoom-in')this.ink.zoom=Math.min(3,this.ink.zoom+.25);
    if(action==='zoom-out')this.ink.zoom=Math.max(.5,this.ink.zoom-.25);
    if(action==='reset-view'){this.ink.zoom=1;this.ink.pan={x:0,y:0};}
    if(action==='new-page'&&this.ink.pages.length<12){this.remember();this.ink.pages.push({strokes:[]});this.ink.page=this.ink.pages.length-1;this.ink.pan={x:0,y:0};}
    if(action==='previous-page')this.ink.page=Math.max(0,this.ink.page-1);
    if(action==='next-page')this.ink.page=Math.min(this.ink.pages.length-1,this.ink.page+1);
    this.ink.version++;this.ink.selection=null;this.draw();this.ui();this.change();
  }
  change(){this.onChange(this.snapshot());}
  ui(){
    this.root.querySelectorAll('[data-tool]').forEach(b=>{b.classList.toggle('active',b.dataset.tool===this.ink.tool);b.setAttribute('aria-pressed',String(b.dataset.tool===this.ink.tool));});
    this.root.querySelector('[data-page-label]').textContent=`Page ${this.ink.page+1} of ${this.ink.pages.length}`;
    this.root.querySelector('[data-zoom-label]').textContent=`${Math.round(this.ink.zoom*100)}%`;
    this.root.querySelector('[data-canvas="previous-page"]').disabled=this.ink.page===0;
    this.root.querySelector('[data-canvas="next-page"]').disabled=this.ink.page===this.ink.pages.length-1;
    this.viewport.style.cursor={pan:'grab',eraser:'cell',lasso:'crosshair',pen:'crosshair'}[this.ink.tool];
  }
  draw(){
    const c=this.ctx,s=this.scale();this.canvas.style.width=`${1000*s}px`;this.canvas.style.height=`${1300*s}px`;
    this.canvas.style.transform=`translate(${this.ink.pan.x}px,${this.ink.pan.y}px)`;c.clearRect(0,0,1000,1300);c.strokeStyle='#263b32';c.fillStyle='#263b32';c.lineCap='round';c.lineJoin='round';
    for(const stroke of this.ink.pages[this.ink.page].strokes){if(!stroke.points.length)continue;c.lineWidth=2.6;c.beginPath();c.moveTo(stroke.points[0][0],stroke.points[0][1]);for(const p of stroke.points.slice(1))c.lineTo(p[0],p[1]);c.stroke();if(stroke.points.length===1){const p=stroke.points[0];c.beginPath();c.arc(p[0],p[1],1.8,0,Math.PI*2);c.fill();}}
    const selected=this.drag?.start?{x:Math.min(this.drag.start[0],this.drag.end[0]),y:Math.min(this.drag.start[1],this.drag.end[1]),width:Math.abs(this.drag.start[0]-this.drag.end[0]),height:Math.abs(this.drag.start[1]-this.drag.end[1])}:this.ink.selection;
    if(selected){c.save();c.strokeStyle='#8a9e6f';c.fillStyle='#91ad6d18';c.setLineDash([9,6]);c.lineWidth=2;c.fillRect(selected.x,selected.y,selected.width,selected.height);c.strokeRect(selected.x,selected.y,selected.width,selected.height);c.restore();}
  }
}
