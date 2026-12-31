#!/usr/bin/env python3
"""用 Google 地圖查店家資料（給 Claude 補「待補資料」的店用）。

用法：
  python3 tools/gmaps.py "八方雲集 南崁"                 # 店名（預設在南崁附近搜尋）
  python3 tools/gmaps.py "https://maps.app.goo.gl/xxxx"   # Google 地圖分享網址
  python3 tools/gmaps.py --ftid 0x3442a0764ff7fad3:0x8932d21ed829db41
  可以一次給好幾個，每個印一行 JSON。

輸出欄位：name, address, tel, cat（Google 的分類）, lat, lng, ftid, map, hours（7 天，星期日開始，
格式和 stores.json 一樣）, est（時間不確定的星期，0=星期日）, note, candidates（搜尋有多個結果時的前幾名）

做法：開無頭 Chrome，用一般瀏覽器的 User-Agent（用 HeadlessChrome 的話 Google 只給今天的時間），
從頁面的 APP_INITIALIZATION_STATE 讀整週營業時間。只用 Python 內建模組。
"""
import base64, json, os, re, shutil, socket, struct, subprocess, sys, tempfile, time, urllib.parse, urllib.request

CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
NEAR = '@25.0405,121.2895,15z'  # 南崁（店家清單的中心）
DAY_IDX = {'星期日': 0, '星期一': 1, '星期二': 2, '星期三': 3, '星期四': 4, '星期五': 5, '星期六': 6}


class CDP:
    """最小的 Chrome DevTools Protocol 客戶端（websocket 自己寫，不用裝套件）。"""

    def __init__(self, port):
        for _ in range(50):
            try:
                tabs = json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/json'))
                break
            except OSError:
                time.sleep(0.2)
        ws = [t for t in tabs if t['type'] == 'page'][0]['webSocketDebuggerUrl']
        path = ws.split(str(port), 1)[1]
        self.s = socket.create_connection(('127.0.0.1', port))
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.send((f'GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n'
                     f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n').encode())
        buf = b''
        while b'\r\n\r\n' not in buf:
            buf += self.s.recv(1)
        self.n = 0

    def _send(self, obj):
        d = json.dumps(obj).encode()
        m = os.urandom(4)
        n = len(d)
        h = b'\x81' + (bytes([0x80 | n]) if n < 126 else bytes([0xFE]) + struct.pack('>H', n) if n < 65536
                       else bytes([0xFF]) + struct.pack('>Q', n))
        self.s.send(h + m + bytes(b ^ m[i % 4] for i, b in enumerate(d)))

    def _rx(self, n):
        b = b''
        while len(b) < n:
            b += self.s.recv(n - len(b))
        return b

    def _recv(self):
        _, b = self._rx(2)
        n = b & 127
        if n == 126:
            n = struct.unpack('>H', self._rx(2))[0]
        elif n == 127:
            n = struct.unpack('>Q', self._rx(8))[0]
        return json.loads(self._rx(n))

    def call(self, method, params=None):
        self.n += 1
        self._send({'id': self.n, 'method': method, 'params': params or {}})
        while True:
            r = self._recv()
            if r.get('id') == self.n:
                return r.get('result', {})

    def js(self, expr):
        r = self.call('Runtime.evaluate', {'expression': expr, 'awaitPromise': True, 'returnByValue': True})
        return r.get('result', {}).get('value')

    def goto(self, url, wait=7):
        self.call('Page.navigate', {'url': url})
        time.sleep(wait)


READ_PLACE = r"""(()=>{
  const q=s=>document.querySelector(s);
  const lab=s=>(q(s)?.getAttribute('aria-label')||'').replace(/^[^:：]+[:：]\s*/,'').trim();
  const st=JSON.stringify(window.APP_INITIALIZATION_STATE||'');
  // 營業時間：["星期六",6,[2026,12,26],[["10:30–20:00",...]],0,1,(節日資訊)]
  const days=[];const re=/\[\\"(星期[一二三四五六日])\\",\d,\[\d+,\d+,\d+\],(\[\[.*?\]\]|null),\d,\d(,\[.*?)?\]/g;let m;
  while((m=re.exec(st))){days.push({day:m[1],raw:m[2],extra:(m[3]||'').slice(0,200)})}
  const rows=[...document.querySelectorAll('tr')].map(r=>[...r.cells].map(c=>c.innerText.trim())).filter(c=>/星期/.test(c[0]||''));
  return {name:q('h1')?.innerText||'',address:lab('button[data-item-id="address"]'),
    tel:lab('button[data-item-id^="phone"]'),cat:q('button[jsaction*="category"]')?.innerText||'',
    url:location.href,days,rows};
})()"""

LIST_RESULTS = r"""JSON.stringify([...document.querySelectorAll('a.hfpxzc')].slice(0,5).map(a=>({name:a.getAttribute('aria-label'),href:a.href})))"""


def clean_range(t):
    t = t.replace('–', '-').replace('—', '-').replace(' ', '')
    if '24小時' in t:
        return '24 小時'
    if '休息' in t or '休業' in t:
        return '休息'
    return t


def parse_day(raw):
    """把 [["11:00–14:00",...],["17:00–20:30",...]] 變成 "11:00-14:00, 17:00-20:30"。"""
    if raw in (None, 'null'):
        return '休息'
    parts = re.findall(r'\\"([^\\"]+)\\"', raw)
    parts = [clean_range(p) for p in parts if re.search(r'\d|休|24', p)]
    return ', '.join(dict.fromkeys(parts)) or '休息'


def place(cdp):
    info = cdp.js(READ_PLACE)
    hours, est, notes = [''] * 7, [], []
    seen = set()
    # 有外送、自取等時段的店會有好幾組（每組 8 筆），門市時間是最後一組
    for d in info['days'][-8:]:
        i = DAY_IDX[d['day']]
        if i in seen:
            continue
        seen.add(i)
        hours[i] = parse_day(d['raw'])
        if d['extra']:  # 這天是節日：Google 顯示的可能是特殊時間
            row = next((r for r in info['rows'] if r[0].startswith(d['day'])), None)
            label = row[0] if row else d['day']
            special = '可能有所不同' not in d['extra']  # 有這句話代表只是提醒，不是特殊時間
            if special:
                est.append(i)
                notes.append(f'{label} 是節日特殊時間')
    m = re.search(r'!3d(-?[\d.]+)!4d(-?[\d.]+)', info['url'])
    f = re.search(r'!1s(0x[0-9a-f]+:0x[0-9a-f]+)', info['url'])
    ftid = f.group(1) if f else ''
    return {'name': info['name'], 'address': info['address'], 'tel': info['tel'], 'cat': info['cat'],
            'lat': round(float(m.group(1)), 6) if m else None, 'lng': round(float(m.group(2)), 6) if m else None,
            'ftid': ftid, 'map': f'https://www.google.com/maps/place/data=!4m2!3m1!1s{ftid}' if ftid else info['url'],
            'hours': hours if len(seen) == 7 else hours, 'daysFound': len(seen), 'est': sorted(est),
            'note': '；'.join(notes)}


def lookup(cdp, query, ftid=None):
    if ftid:
        cdp.goto(f'https://www.google.com/maps/place/data=!4m2!3m1!1s{ftid}?hl=zh-TW')
        return place(cdp)
    if query.startswith('http'):
        cdp.goto(query + ('&' if '?' in query else '?') + 'hl=zh-TW', 9)
    else:
        cdp.goto(f'https://www.google.com/maps/search/{urllib.parse.quote(query)}/{NEAR}?hl=zh-TW', 8)
    cands = json.loads(cdp.js(LIST_RESULTS) or '[]')
    if cands and not cdp.js("!!document.querySelector('h1')?.innerText"):
        cdp.goto(cands[0]['href'] + '&hl=zh-TW', 7)  # 搜尋有好幾個結果：先取第一個
    r = place(cdp)
    r['candidates'] = [c['name'] for c in cands]
    return r


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return
    jobs, i = [], 0
    while i < len(args):
        if args[i] == '--ftid':
            jobs.append((None, args[i + 1]))
            i += 2
        else:
            jobs.append((args[i], None))
            i += 1
    prof = tempfile.mkdtemp(prefix='gmaps-')
    port = 9300 + os.getpid() % 500
    proc = subprocess.Popen([CHROME, '--headless=new', '--disable-gpu', f'--user-data-dir={prof}', '--lang=zh-TW',
                             '--window-size=1200,1000', f'--remote-debugging-port={port}', 'about:blank'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        cdp = CDP(port)
        cdp.call('Network.enable')
        cdp.call('Network.setUserAgentOverride', {'userAgent': UA, 'acceptLanguage': 'zh-TW,zh;q=0.9'})
        cdp.call('Page.enable')
        for q, f in jobs:
            try:
                r = lookup(cdp, q, f)
            except Exception as e:  # 一家失敗不影響其他家
                r = {'error': str(e)}
            r['query'] = q or f
            print(json.dumps(r, ensure_ascii=False), flush=True)
    finally:
        proc.terminate()
        proc.wait()
        shutil.rmtree(prof, ignore_errors=True)


if __name__ == '__main__':
    main()
