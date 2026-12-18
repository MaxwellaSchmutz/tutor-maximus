const CACHE='tutor-maximus-shell-v19';
const SHELL=['/workspace','/assets/theme.css','/assets/shell.js','/assets/app.js','/assets/studio.js','/assets/studio.css','/assets/chat.js','/assets/chat-layout.js','/assets/chat.css','/assets/context-uploads.js','/assets/source-practice.js','/assets/style.css','/assets/canvas.js','/assets/storage.js','/assets/qr-upload.js','/assets/qr-upload.css','/assets/vendor/qrcode-generator/qrcode.mjs','/assets/mark.svg','/assets/vendor/katex/katex.min.css','/assets/vendor/katex/katex.min.js','/assets/vendor/katex/auto-render.min.js'];
self.addEventListener('install',event=>{event.waitUntil(caches.open(CACHE).then(cache=>cache.addAll(SHELL)).then(()=>self.skipWaiting()));});
self.addEventListener('activate',event=>{event.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim()));});
self.addEventListener('fetch',event=>{
  const url=new URL(event.request.url);
  if(event.request.method!=='GET'||url.origin!==self.location.origin)return;
  // No assessment API, grade, source file, or key response is cached here.
  // Only the workspace page is kept for offline use. Sign-in, the course list and /python/ always come from the network.
  // When "/" cannot be reached, the kept workspace page opens in its place and shows the draft saved on this device.
  if(event.request.mode==='navigate'){if(url.pathname==='/workspace'||url.pathname==='/')event.respondWith(fetch(event.request).catch(()=>caches.match('/workspace')));}
  else if(SHELL.includes(url.pathname)||url.pathname.startsWith('/assets/vendor/katex/fonts/'))event.respondWith(fetch(event.request).then(response=>{if(response.ok){const copy=response.clone();void caches.open(CACHE).then(cache=>cache.put(event.request,copy));}return response;}).catch(()=>caches.match(event.request)));
});
