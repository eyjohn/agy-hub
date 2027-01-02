const WAKE_URL = "__AGY_WAKE_URL__";
const WAKE_MODE = "__AGY_WAKE_MODE__";
const WAKE_MSG = "__AGY_WAKE_MSG__";
const WAKE_TOKEN = "__AGY_WAKE_TOKEN__";
const APP_NAME = "__AGY_APP_NAME__";
const LOGO_URI = "__AGY_LOGO_URI__";

const OFFLINE_HTML = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>${APP_NAME} — Offline</title>
<style>
  :root{--bg:#0a0a0a;--card:#141414;--border:#262626;--fg:#fafafa;--muted:#a1a1aa;--btn-bg:#fafafa;--btn-fg:#0a0a0a;--sec-bg:#262626;--sec-fg:#fafafa}
  @media (prefers-color-scheme:light){:root{--bg:#fafafa;--card:#ffffff;--border:#e4e4e7;--fg:#09090b;--muted:#71717a;--btn-bg:#09090b;--btn-fg:#fafafa;--sec-bg:#f4f4f5;--sec-fg:#09090b}}
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;padding:20px}
  .card{width:100%;max-width:400px;padding:24px;text-align:center}
  .brand{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;margin-bottom:14px}
  .brand img{width:56px;height:56px}
  .brand span{font-size:16px;font-weight:600;letter-spacing:-.01em}
  p{margin:0 0 18px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .actions{display:flex;gap:8px;flex-wrap:wrap;justify-content:center}
  a.btn,button{appearance:none;border:0;border-radius:8px;padding:9px 14px;font:500 13px/1 inherit;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;justify-content:center}
  a.btn{background:var(--btn-bg);color:var(--btn-fg)}
  button{background:var(--sec-bg);color:var(--sec-fg)}
</style>
</head>
<body>
  <div class="card">
    <div class="brand">
      <img src="${LOGO_URI}" alt="" />
      <span>${APP_NAME}</span>
    </div>
    <p id="msg">${WAKE_MSG}</p>
    <div class="actions">
      ${WAKE_URL && WAKE_MODE !== 'auto' ? `<a class="btn" href="${WAKE_URL}">Wake VM</a>` : ''}
      <button id="retry" style="display:none;background:var(--btn-bg);color:var(--btn-fg)" onclick="location.reload()">Retry</button>
      <button id="bypass" onclick="if(window.__agyPoll)clearInterval(window.__agyPoll);this.disabled=true;this.textContent='Opening…';const u=new URL(location.href);u.searchParams.set('no-sw','1');setTimeout(()=>{this.disabled=false;this.textContent='Open anyway';},5000);location.replace(u.toString())">Open anyway</button>
    </div>
  </div>
  <script>
    const wakeUrl = ${JSON.stringify(WAKE_URL)};
    const wakeMode = ${JSON.stringify(WAKE_MODE)};
    const wakeToken = ${JSON.stringify(WAKE_TOKEN)};
    const msgEl = document.getElementById('msg');
    const retryEl = document.getElementById('retry');
    const MAX_POLLS = 36;
    let started = false;
    function runWake() {
      if (started || document.visibilityState !== 'visible') return;
      started = true;
      msgEl.textContent = 'Waking VM…';
      let cachedTok = wakeToken;
      try {
        cachedTok = localStorage.getItem('agy_wake_token') || wakeToken;
      } catch (_) {}
      const wakePromise = cachedTok
        ? fetch(wakeUrl, {
            method: 'POST',
            cache: 'no-store',
            headers: { 'Authorization': 'Bearer ' + cachedTok },
          })
            .then((r) => r.json().catch(() => null))
            .then((d) => {
              if (d && d.token) {
                try { localStorage.setItem('agy_wake_token', d.token); } catch (_) {}
              }
            })
        : fetch(wakeUrl, { mode: 'no-cors', cache: 'no-store' });
      wakePromise
        .catch(() => {})
        .finally(() => { if (window.__agyPoll) msgEl.textContent = 'Waiting for host…'; });
      let checking = false;
      let polls = 0;
      window.__agyPoll = setInterval(() => {
        if (document.visibilityState !== 'visible' || checking) return;
        if (polls >= MAX_POLLS) {
          clearInterval(window.__agyPoll);
          window.__agyPoll = null;
          msgEl.textContent = 'Host did not respond.';
          if (retryEl) retryEl.style.display = 'inline-flex';
          return;
        }
        checking = true;
        polls += 1;
        if (msgEl.textContent.startsWith('Waiting')) msgEl.textContent = 'Waiting for host… (' + polls + ')';
        fetch('/', { cache: 'no-store', credentials: 'same-origin', redirect: 'manual', signal: AbortSignal.timeout ? AbortSignal.timeout(4000) : undefined }).then((r) => {
          if (r.type === 'opaqueredirect' || r.status === 401 || r.status === 403 || r.headers.get('cf-access-aud') || (r.ok && r.headers.get('X-Agy-Hub-Proxy') === 'active')) location.reload();
          else checking = false;
        }).catch(() => { checking = false; });
      }, 2500);
    }
    if (wakeUrl && wakeMode === 'auto') {
      if (document.visibilityState === 'visible') runWake();
      else document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') runWake(); }, { once: true });
    }
  </script>
</body>
</html>`;

self.addEventListener('install', (event) => {
  self.skipWaiting();
});
self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});
self.addEventListener('fetch', (event) => {
  if (event.request.mode !== 'navigate') return;
  const reqUrl = new URL(event.request.url);
  if (reqUrl.pathname.startsWith('/cdn-cgi/') || reqUrl.searchParams.has('no-sw')) return;
  event.respondWith(
    fetch(event.request, { redirect: 'manual' }).then((res) => {
      if (res.type === 'opaqueredirect' || res.status === 401 || res.status === 403 || res.headers.get('cf-access-aud') || (res.ok && res.headers.get('X-Agy-Hub-Proxy') === 'active')) {
        return res;
      }
      return new Response(OFFLINE_HTML, { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } });
    }).catch(() => new Response(OFFLINE_HTML, { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } }))
  );
});
