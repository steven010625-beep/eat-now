// 離線快取：有網路時一律拿最新版（網頁 2.5 秒內沒回應就先用快取），沒網路時用上次存的
const CACHE = 'eatnow-v1';
const SHELL = ['./', 'index.html', 'stores.json', 'manifest.webmanifest', 'icons/apple-touch-icon.png', 'icons/icon-192.png', 'icons/icon-512.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const req = e.request, url = new URL(req.url);
  // 只處理自己網站的 GET；GitHub 同步、路線服務等其他網站不經過快取
  if (req.method !== 'GET' || url.origin !== location.origin) return;
  const isPage = req.mode === 'navigate';
  // stores.json 網址後面有 ?時間 防止舊資料，快取時統一存成同一個
  const key = isPage ? 'index.html' : url.pathname.endsWith('/stores.json') ? 'stores.json' : req;
  e.respondWith(fresh(req, key, isPage ? 2500 : 0));
});

async function fresh(req, key, wait) {
  const cache = await caches.open(CACHE);
  const net = fetch(req).then(res => {
    if (res.ok) cache.put(key, res.clone());
    return res;
  });
  const fallback = async () => (await cache.match(key, {ignoreSearch: true})) || net;
  if (!wait) return net.catch(fallback);
  // 網頁：網路太慢就先用快取，網路的結果仍會存起來給下次用
  return new Promise(resolve => {
    let done = false;
    const use = r => { if (!done) { done = true; resolve(r); } };
    const timer = setTimeout(() => fallback().then(use, () => use(Response.error())), wait);
    net.then(r => { clearTimeout(timer); use(r); }, () => { clearTimeout(timer); fallback().then(use, () => use(Response.error())); });
  });
}
