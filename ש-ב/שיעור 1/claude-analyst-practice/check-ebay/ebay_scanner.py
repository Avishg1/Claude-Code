#!/usr/bin/env python3
"""סורק eBay אחר פריטים שנשלחים לישראל (ברירת מחדל: S3XY Knob לטסלה).

הרצה:
    python ebay_scanner.py                      סריקה של פריט ברירת המחדל + שליחה במייל וב-WhatsApp
    python ebay_scanner.py --query "Tesla mat"  סריקה של פריט אחר + שליחה
    python ebay_scanner.py --no-send            סריקה ודוח בלבד, בלי שליחה
    python ebay_scanner.py --serve              מסך חיפוש בדפדפן: מקלידים פריט ומחפשים
    python ebay_scanner.py --demo               דוח עם נתוני הדגמה (לא צריך מפתחות)
    python ebay_scanner.py --loop               ריצה רציפה, סריקה כל שעתיים
"""
import argparse
import base64
import datetime as dt
import html
import json
import os
import re
import smtplib
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
REPORTS = BASE / "reports"
LOGS = BASE / "logs"
COPYRIGHT = "© כל הזכויות שמורות לאבישי גרינברג"

DEFAULTS = {
    "EBAY_MARKETPLACE": "EBAY_US",
    "DELIVERY_COUNTRY": "IL",
    "DEFAULT_ITEM": "S3XY Knob",
    "SEARCH_QUERIES": "S3XY Knob,S3XY Knob Tesla",
    "TITLE_REGEX": r"(s3xy|sexy)\s*-?\s*knob",
    "SMTP_HOST": "smtp.gmail.com",
    "SMTP_PORT": "465",
    "SEND_ONLY_WHEN_NEW": "false",
    "INTERVAL_HOURS": "2",
    "KEEP_REPORTS": "48",
    "SERVER_PORT": "8765",
    # מצב ציבורי (אתר באינטרנט): בלי שליחה, בלי מעקב "חדשים", עם מטמון והגבלת קצב
    "PUBLIC_MODE": "false",
    "PUBLIC_MAX_RESULTS": "400",
    "RATE_LIMIT_PER_10MIN": "20",
    "CACHE_MINUTES": "10",
}
# ערכים שאפשר להגדיר גם כמשתני סביבה (כך מגדירים אותם בשרת האירוח)
ENV_KEYS = set(DEFAULTS) | {"EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "EMAIL_TO", "SMTP_USER",
                            "SMTP_PASSWORD", "WHATSAPP_PHONE", "CALLMEBOT_APIKEY"}

CONDITIONS = {
    "1000": "חדש", "1500": "חדש (אחר)", "1750": "חדש עם פגמים",
    "2000": "מחודש מאושר", "2010": "מחודש – מצוין", "2020": "מחודש – טוב מאוד",
    "2030": "מחודש – טוב", "2500": "מחודש ע״י המוכר", "2750": "כמו חדש",
    "3000": "משומש", "4000": "משומש – טוב מאוד", "5000": "משומש – טוב",
    "6000": "משומש – סביר", "7000": "לחלקים / לא תקין",
}
GROUP_NAMES = {"new": "חדש", "used": "משומש", "refurb": "מחודש", "parts": "לחלקים", "other": "אחר"}
CURRENCY = {"USD": "$", "EUR": "€", "GBP": "£", "ILS": "₪"}


# ---------- כלים כלליים ----------

def log(msg):
    LOGS.mkdir(exist_ok=True)
    line = f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    with open(LOGS / "scanner.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_config():
    cfg = dict(DEFAULTS)
    path = BASE / "config.env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            val = val.strip().strip('"').strip("'")
            if val:
                cfg[key.strip()] = val
    for key in ENV_KEYS:
        if os.environ.get(key):
            cfg[key] = os.environ[key]
    return cfg


def http(url, data=None, headers=None, method=None, timeout=40):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"HTTP {e.code} מ-{url.split('?')[0]}: {body}") from None


def money(value, cur):
    if value is None:
        return "—"
    return f"{CURRENCY.get(cur, cur + ' ')}{value:,.2f}"


def now_he():
    return dt.datetime.now().strftime("%d.%m.%Y %H:%M")


def search_url(query):
    return "https://www.ebay.com/sch/i.html?" + urllib.parse.urlencode({"_nkw": query})


def is_default(cfg, query):
    return not query or query.strip().lower() == cfg["DEFAULT_ITEM"].strip().lower()


def slug(query):
    return re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")[:40] or "item"


# ---------- eBay ----------

_token = {"value": None, "expires": 0.0}
_token_lock = threading.Lock()


def ebay_token(cfg):
    """טוקן גישה ל-eBay; נשמר בזיכרון עד 5 דקות לפני שתוקפו (כשעתיים) פג."""
    with _token_lock:
        if _token["value"] and time.time() < _token["expires"]:
            return _token["value"]
        _token["value"], ttl = _fetch_token(cfg)
        _token["expires"] = time.time() + ttl - 300
        return _token["value"]


def _fetch_token(cfg):
    cred = base64.b64encode(f"{cfg['EBAY_CLIENT_ID']}:{cfg['EBAY_CLIENT_SECRET']}".encode()).decode()
    body = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "scope": "https://api.ebay.com/oauth/api_scope",
    }).encode()
    res = json.loads(http(
        "https://api.ebay.com/identity/v1/oauth2/token", body,
        {"Authorization": f"Basic {cred}", "Content-Type": "application/x-www-form-urlencoded"}, "POST"))
    return res["access_token"], int(res.get("expires_in", 7200))


def ebay_search(cfg, token, query, max_results=1000):
    country = cfg["DELIVERY_COUNTRY"]
    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": cfg["EBAY_MARKETPLACE"],
        # מחירי המשלוח מחושבים ליעד הזה
        "X-EBAY-C-ENDUSERCTX": f"contextualLocation=country%3D{country}",
    }
    items, offset = [], 0
    while True:
        params = {"q": query, "limit": str(min(200, max_results - offset)), "offset": str(offset),
                  "filter": f"deliveryCountry:{country}"}
        url = "https://api.ebay.com/buy/browse/v1/item_summary/search?" + urllib.parse.urlencode(params)
        res = json.loads(http(url, headers=headers))
        batch = res.get("itemSummaries", [])
        items += batch
        offset += len(batch)
        if not batch or offset >= res.get("total", 0) or offset >= max_results:
            return items


def cond_group(cid):
    if not cid:
        return "other"
    if cid.startswith("1"):
        return "new"
    if cid == "7000":
        return "parts"
    if cid.startswith("2") and cid != "2750":
        return "refurb"
    return "used"


def normalize(raw):
    buying = raw.get("buyingOptions") or []
    is_auction = "AUCTION" in buying and "FIXED_PRICE" not in buying
    p = (raw.get("currentBidPrice") if is_auction else None) or raw.get("price") or {}
    price = float(p["value"]) if p.get("value") else None
    cur = p.get("currency", "USD")
    ship = None
    opts = raw.get("shippingOptions") or []
    if opts and opts[0].get("shippingCost", {}).get("value") is not None:
        ship = float(opts[0]["shippingCost"]["value"])
    cid = str(raw.get("conditionId", ""))
    legacy = raw.get("legacyItemId")
    img = (raw.get("image") or {}).get("imageUrl") or \
          ((raw.get("thumbnailImages") or [{}])[0]).get("imageUrl", "")
    seller = raw.get("seller") or {}
    return {
        "id": raw.get("itemId"),
        "title": raw.get("title", ""),
        "condition": CONDITIONS.get(cid) or raw.get("condition") or "לא צוין",
        "group": cond_group(cid),
        "price": price,
        "currency": cur,
        "shipping": ship,
        "total": (price or 0) + (ship or 0) if price is not None else None,
        "url": f"https://www.ebay.com/itm/{legacy}" if legacy else raw.get("itemWebUrl", ""),
        "image": img,
        "auction": is_auction,
        "seller": seller.get("username", ""),
        "feedback": seller.get("feedbackPercentage", ""),
        "location": (raw.get("itemLocation") or {}).get("country", ""),
    }


def scan(cfg, query=None, max_results=1000):
    """query=None (או פריט ברירת המחדל): השאילתות והסינון מ-config.env.
    פריט אחר: חיפוש לפי הטקסט שהוקלד, וכל מילה בו חייבת להופיע בכותרת."""
    for key in ("EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET"):
        if not cfg.get(key):
            raise RuntimeError(f"חסר {key} בקובץ config.env (ראה README.md)")
    if is_default(cfg, query):
        queries = [s.strip() for s in cfg["SEARCH_QUERIES"].split(",") if s.strip()]
        rx = re.compile(cfg["TITLE_REGEX"], re.I)
        match = lambda title: bool(rx.search(title))
    else:
        queries = [query.strip()]
        words = re.findall(r"\w+", query.lower())
        match = lambda title: all(w in title.lower() for w in words)
    token = ebay_token(cfg)
    found = {}
    for q in queries:
        raws = ebay_search(cfg, token, q, max_results)
        log(f"שאילתה '{q}': {len(raws)} תוצאות גולמיות")
        for raw in raws:
            item = normalize(raw)
            if item["id"] and match(item["title"]):
                found[item["id"]] = item
    return list(found.values())


def demo_items():
    def d(i, title, cid, price, ship, auction=False):
        return {"id": f"demo-{i}", "title": title, "condition": CONDITIONS[cid], "group": cond_group(cid),
                "price": price, "currency": "USD", "shipping": ship, "total": price + (ship or 0),
                "url": search_url("S3XY Knob"), "image": "", "auction": auction,
                "seller": f"demo_seller_{i}", "feedback": "99.5", "location": "US", "is_new": i <= 2}
    return [
        d(1, "S3XY Knob by Enhance Auto for Tesla Model 3 / Y – Smart Scroll Controller", "1000", 129.00, 24.50),
        d(2, "Tesla Model Y S3XY Knob – Customizable Physical Buttons, Brand New in Box", "1000", 139.99, 0.0),
        d(3, "S3XY Knob Tesla Model 3 Highland – used once, works perfectly", "3000", 95.00, 32.00),
        d(4, "Enhance S3XY Knob + Commander bundle for Tesla – open box", "1500", 210.00, 28.75),
        d(5, "S3XY KNOB Tesla Model S/X accessory – for parts, not working", "7000", 35.00, 19.90, auction=True),
        d(6, "S3XY Knob for Tesla Model 3/Y – seller refurbished, 90 day warranty", "2500", 104.50, None),
    ]


# ---------- מצב (פריטים שכבר נראו) – קובץ נפרד לכל פריט חיפוש ----------

def mark_new(cfg, items, query=None):
    DATA.mkdir(exist_ok=True)
    path = DATA / ("seen.json" if is_default(cfg, query) else f"seen_{slug(query)}.json")
    seen = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    first_run = not seen
    stamp = dt.datetime.now().isoformat(timespec="minutes")
    for it in items:
        it["is_new"] = (it["id"] not in seen) and not first_run
        seen.setdefault(it["id"], stamp)
    path.write_text(json.dumps(seen, ensure_ascii=False, indent=1), encoding="utf-8")
    return sum(it["is_new"] for it in items)


# ---------- דוח HTML ----------

PLACEHOLDER = ("data:image/svg+xml;utf8," + urllib.parse.quote(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 80"><rect width="80" height="80" fill="#f7f7f7"/>'
    '<circle cx="40" cy="40" r="20" fill="none" stroke="#c7c7c7" stroke-width="4"/>'
    '<circle cx="40" cy="40" r="7" fill="#c7c7c7"/></svg>'))

CSS = """
:root{--text:#191919;--muted:#707070;--line:#e5e5e5;--soft:#f7f7f7;--blue:#3665f3;--blue-d:#382aef;
--green:#05823f;--red:#e0103a;--yellow:#f5af02;--bg:#fff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 "Rubik",Arial,Helvetica,sans-serif;padding-bottom:56px}
a{color:inherit}
.wrap{max-width:1240px;margin:0 auto;padding:0 16px}
.topbar{border-bottom:1px solid var(--line);font-size:12px;color:var(--muted)}
.topbar .wrap{display:flex;justify-content:space-between;gap:12px;padding-block:7px;flex-wrap:wrap}
.topbar b{color:var(--text);font-weight:500}
.head{display:flex;align-items:center;gap:16px;padding-block:16px}
.logo{font-size:30px;font-weight:700;letter-spacing:-1px;text-decoration:none;white-space:nowrap;color:var(--text)}
.logo span{color:var(--blue)}
.search{flex:1;display:flex;align-items:center;gap:8px;border:2px solid var(--text);border-radius:24px;padding:0 16px;height:44px;margin:0}
.search:focus-within{border-color:var(--blue)}
.search svg{flex:none;color:var(--muted)}
.search input{flex:1;border:0;outline:0;font:inherit;font-size:15px;background:transparent;min-width:0;color:var(--text)}
.btn{display:inline-flex;align-items:center;justify-content:center;border-radius:24px;border:0;font:inherit;font-weight:500;
cursor:pointer;text-decoration:none;white-space:nowrap}
.btn-primary{background:var(--blue);color:#fff;height:44px;padding:0 36px;font-size:15px}
.btn-primary:hover{background:var(--blue-d)}
.btn-primary:disabled{opacity:.7;cursor:progress}
.btn-sm{height:32px;padding:0 18px;font-size:13px}
.crumbs{font-size:12px;color:var(--muted);padding-block:4px 12px;border-bottom:1px solid var(--line)}
.crumbs a{text-decoration:none}.crumbs a:hover{text-decoration:underline}
.note{border-radius:8px;padding:10px 14px;margin:16px 0 0}
.demo{background:#fff8e1;border:1px solid #f5d77a}
.err{background:#fdecef;border:1px solid #f3a7b5;color:#8a0020}
.bar{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-block:16px 8px}
h1{font-size:20px;font-weight:500;margin:0}
h1 strong{font-weight:700;unicode-bidi:isolate}
.chips{display:flex;gap:8px;flex-wrap:wrap;padding-block:4px 14px}
.chip{border:1px solid #c7c7c7;background:#fff;border-radius:16px;height:32px;padding:0 14px;font:inherit;font-size:13px;cursor:pointer;color:var(--text)}
.chip:hover{border-color:var(--text)}
.chip[aria-pressed=true]{background:var(--text);border-color:var(--text);color:#fff}
.chip.fixed{background:var(--soft);cursor:default;border-color:var(--line);display:inline-flex;align-items:center}
select{font:inherit;font-size:13px;border:1px solid #c7c7c7;border-radius:16px;height:32px;padding:0 12px;background:#fff;color:var(--text)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin-bottom:16px}
.stat{background:var(--soft);border-radius:12px;padding:12px 16px}
.stat small{display:block;color:var(--muted);font-size:12px}
.stat b{font-size:20px}
table{width:100%;border-collapse:collapse}
thead th{text-align:start;font-size:12px;font-weight:500;color:var(--muted);padding:10px 12px;border-bottom:1px solid var(--line);white-space:nowrap}
tbody td{padding:16px 12px;border-bottom:1px solid var(--line);vertical-align:top}
tbody tr:hover{background:#fafafa}
.thumb{width:96px;height:96px;border-radius:8px;object-fit:cover;background:var(--soft);display:block}
.title{font-size:15px;text-decoration:none;display:block;margin-bottom:4px;direction:ltr;text-align:right;unicode-bidi:plaintext}
.title:hover{text-decoration:underline;color:var(--blue)}
.meta{font-size:12px;color:var(--muted)}
.badge{display:inline-block;font-size:11px;font-weight:500;border-radius:4px;padding:1px 6px;margin-inline-start:4px;vertical-align:middle}
.b-new{background:var(--red);color:#fff}
.b-auc{background:var(--soft);color:var(--text);border:1px solid var(--line)}
.cond{font-weight:500}
.cond.g-parts{color:var(--red)}
.price{font-size:20px;font-weight:700;white-space:nowrap}
.ship{color:var(--muted);white-space:nowrap}.ship.free{color:var(--green);font-weight:500}
.total{font-weight:700;white-space:nowrap}
.num{direction:ltr;unicode-bidi:isolate}
.empty{text-align:center;color:var(--muted);padding:40px 0}
body.busy main{opacity:.45;pointer-events:none;transition:opacity .2s}
.copy{position:fixed;right:16px;bottom:12px;font-size:12px;color:var(--muted);background:rgba(255,255,255,.92);
padding:4px 10px;border-radius:12px;border:1px solid var(--line);z-index:10}
@media (max-width:760px){
 .head{flex-wrap:wrap}.logo{font-size:24px}.search{order:3;flex-basis:100%}.head .btn-primary{order:2;margin-inline-start:auto;padding:0 20px}
 thead{display:none}
 tbody tr{display:grid;grid-template-columns:96px 1fr;gap:4px 12px;padding:14px 0;border-bottom:1px solid var(--line)}
 tbody td{padding:0;border:0}
 tbody td:first-child{grid-row:span 6}
 td[data-l]::before{content:attr(data-l) ": ";color:var(--muted);font-size:12px}
 .price{font-size:18px}
}
"""

JS = """
const live=document.body.dataset.live==='1';
const tbody=document.querySelector('tbody');const rows=[...tbody.rows];
const q=document.getElementById('q'),go=document.getElementById('go'),count=document.getElementById('count'),empty=document.getElementById('empty');
let group='all';
function apply(){const s=live?'':q.value.trim().toLowerCase();let n=0;
 rows.forEach(r=>{const ok=(group==='all'||r.dataset.g===group)&&(!s||r.dataset.t.includes(s));r.hidden=!ok;if(ok)n++});
 count.textContent=n;empty.hidden=n>0}
document.querySelectorAll('.chip[data-g]').forEach(b=>b.addEventListener('click',()=>{
 document.querySelectorAll('.chip[data-g]').forEach(x=>x.setAttribute('aria-pressed','false'));
 b.setAttribute('aria-pressed','true');group=b.dataset.g;apply()}));
if(live){document.getElementById('sf').addEventListener('submit',e=>{
 if(!q.value.trim()){q.value=q.dataset.default}
 go.textContent='מחפש…';go.disabled=true;document.body.classList.add('busy')})}
else{q.addEventListener('input',apply);go.addEventListener('click',apply)}
document.getElementById('sort').addEventListener('change',e=>{const v=e.target.value;
 rows.sort((a,b)=>v==='desc'?b.dataset.p-a.dataset.p:v==='new'?(b.dataset.n-a.dataset.n)||(a.dataset.p-b.dataset.p):a.dataset.p-b.dataset.p);
 rows.forEach(r=>tbody.appendChild(r))});
"""

SEARCH_ICON = ('<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
               'aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/></svg>')


def ship_text(it):
    if it["shipping"] is None:
        return '<span class="ship">משלוח: לא צוין</span>'
    if it["shipping"] == 0:
        return '<span class="ship free">משלוח חינם</span>'
    return f'<span class="ship">+<span class="num">{money(it["shipping"], it["currency"])}</span></span>'


def build_report(items, n_new, label, default_item=None, demo=False, live=False, error=None, public=False):
    """live=True: שורת החיפוש מחפשת ב-eBay דרך השרת. אחרת היא מסננת את הטבלה.
    public=True: אתר ציבורי – בלי מעקב "חדשים בסריקה"."""
    e = html.escape
    default_item = default_item or label
    items = sorted(items, key=lambda x: (x["total"] is None, x["total"] or 0))
    groups = [g for g in ("new", "used", "refurb", "parts", "other") if any(i["group"] == g for i in items)]
    priced = [i["total"] for i in items if i["total"] is not None]
    cur = items[0]["currency"] if items else "USD"
    stats = [
        ("פריטים שנשלחים לישראל", str(len(items))),
        ("הזול ביותר (כולל משלוח)", money(min(priced), cur) if priced else "—"),
        ("מחיר ממוצע (כולל משלוח)", money(sum(priced) / len(priced), cur) if priced else "—"),
    ] + ([] if public else [("חדשים מאז הסריקה הקודמת", str(n_new))])
    rows = []
    for it in items:
        badges = ('<span class="badge b-new">חדש בסריקה</span>' if it.get("is_new") else "") + \
                 ('<span class="badge b-auc">מכרז</span>' if it["auction"] else "")
        seller = (f'מוכר: {e(it["seller"])}' + (f' ({e(str(it["feedback"]))}%)' if it["feedback"] else "")) if it["seller"] else ""
        loc = f' · נשלח מ-{e(it["location"])}' if it["location"] else ""
        rows.append(f"""<tr data-g="{it['group']}" data-t="{e(it['title'].lower())}" data-p="{it['total'] or 0:.2f}" data-n="{int(bool(it.get('is_new')))}">
<td><a href="{e(it['url'])}" target="_blank" rel="noopener"><img class="thumb" src="{e(it['image'] or PLACEHOLDER)}" alt="" loading="lazy"></a></td>
<td><a class="title" href="{e(it['url'])}" target="_blank" rel="noopener">{e(it['title'])}</a><div class="meta">{seller}{loc} {badges}</div></td>
<td data-l="מצב"><span class="cond g-{it['group']}">{e(it['condition'])}</span></td>
<td data-l="מחיר"><span class="price num">{money(it['price'], it['currency'])}</span></td>
<td data-l="משלוח לישראל">{ship_text(it)}</td>
<td data-l="סה״כ"><span class="total num">{money(it['total'], it['currency'])}</span></td>
<td><a class="btn btn-primary btn-sm" href="{e(it['url'])}" target="_blank" rel="noopener" aria-label="צפה בפריט ב-eBay">צפה בפריט</a></td>
</tr>""")
    chips = '<button class="chip" data-g="all" aria-pressed="true" type="button">הכל</button>' + "".join(
        f'<button class="chip" data-g="{g}" aria-pressed="false" type="button">{GROUP_NAMES[g]}</button>' for g in groups)
    notes = ""
    if demo:
        notes += '<div class="note demo"><b>מצב הדגמה:</b> הנתונים בדוח הם לדוגמה בלבד ואינם תוצאות אמיתיות מ-eBay.</div>'
    if error:
        notes += f'<div class="note err"><b>החיפוש נכשל:</b> {e(error)}</div>'
    if live:
        search = f"""<form class="search" id="sf" action="/" method="get" role="search">{SEARCH_ICON}
 <input id="q" name="q" type="search" value="{e(label)}" data-default="{e(default_item)}" placeholder="הקלד פריט לחיפוש ב-eBay (ברירת מחדל: {e(default_item)})" aria-label="פריט לחיפוש ב-eBay" autocomplete="off"></form>
 <button class="btn btn-primary" id="go" type="submit" form="sf">חיפוש</button>"""
        top = "חיפוש פריטים ב-eBay" if public else "חיפוש חי ב-eBay"
    else:
        search = f"""<label class="search">{SEARCH_ICON}
 <input id="q" type="search" placeholder="סינון לפי מילה בכותרת…" aria-label="סינון פריטים לפי כותרת"></label>
 <button class="btn btn-primary" id="go" type="button">סינון</button>"""
        top = "סריקה אוטומטית של eBay כל שעתיים"
    empty_msg = "לא נמצאו פריטים שנשלחים לישראל." if not error else "אין תוצאות להצגה."
    return f"""<!doctype html>
<html lang="he" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>סורק פריטים – {e(label)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Rubik:wght@400;500;700&display=swap" rel="stylesheet">
<style>{CSS}</style>
</head>
<body data-live="{int(live)}">
<div class="topbar"><div class="wrap"><span>{top} · <b>משלוח לישראל בלבד</b></span><span>עודכן: <b>{now_he()}</b></span></div></div>
<header class="wrap head">
 <a class="logo" href="{'/' if live else '#'}">סורק<span>פריטים</span></a>
 {search}
</header>
<nav class="wrap crumbs" aria-label="ניווט"><a href="{e(search_url(label))}" target="_blank" rel="noopener">eBay</a> › חיפוש › <span dir="ltr">{e(label)}</span></nav>
<main class="wrap">
{notes}
<div class="bar"><h1><span id="count">{len(items)}</span> תוצאות עבור <strong dir="ltr">{e(label)}</strong></h1>
<label>מיון: <select id="sort" aria-label="מיון תוצאות">
<option value="asc">מחיר כולל משלוח: מהנמוך לגבוה</option>
<option value="desc">מחיר כולל משלוח: מהגבוה לנמוך</option>
{'' if public else '<option value="new">חדשים בסריקה תחילה</option>'}</select></label></div>
<div class="chips" role="group" aria-label="סינון לפי מצב">{chips}<span class="chip fixed">✓ נשלח לישראל</span></div>
<div class="stats">{"".join(f'<div class="stat"><small>{a}</small><b class="num">{b}</b></div>' for a, b in stats)}</div>
<table>
<thead><tr><th>תמונה</th><th>פריט</th><th>מצב</th><th>מחיר</th><th>משלוח לישראל</th><th>סה״כ</th><th>קישור</th></tr></thead>
<tbody>{"".join(rows)}</tbody>
</table>
<p class="empty" id="empty" {'hidden' if items else ''}>{empty_msg}</p>
</main>
<footer class="copy">{COPYRIGHT}</footer>
<script>{JS}</script>
</body>
</html>"""


def build_email_html(items, n_new, label, demo=False):
    e = html.escape
    items = sorted(items, key=lambda x: (x["total"] is None, x["total"] or 0))[:40]
    td = "padding:10px 8px;border-bottom:1px solid #e5e5e5;vertical-align:top;font-size:14px;"
    rows = "".join(f"""<tr>
<td style="{td}"><a href="{e(it['url'])}" style="color:#191919;text-decoration:none" dir="ltr">{e(it['title'])}</a>
{'<span style="background:#e0103a;color:#fff;font-size:11px;border-radius:4px;padding:1px 5px">חדש</span>' if it.get('is_new') else ''}</td>
<td style="{td}white-space:nowrap">{e(it['condition'])}</td>
<td style="{td}white-space:nowrap;font-weight:bold" dir="ltr">{money(it['price'], it['currency'])}</td>
<td style="{td}white-space:nowrap" dir="ltr">{'חינם' if it['shipping'] == 0 else money(it['shipping'], it['currency'])}</td>
<td style="{td}"><a href="{e(it['url'])}" style="background:#3665f3;color:#fff;text-decoration:none;border-radius:16px;padding:6px 14px;font-size:13px;white-space:nowrap">צפה בפריט</a></td>
</tr>""" for it in items)
    th = "text-align:right;font-size:12px;color:#707070;font-weight:normal;padding:8px;border-bottom:1px solid #e5e5e5;"
    return f"""<!doctype html><html lang="he" dir="rtl"><head><meta charset="utf-8"></head>
<body style="margin:0;background:#f7f7f7;font-family:Arial,Helvetica,sans-serif;color:#191919" dir="rtl">
<div style="max-width:760px;margin:0 auto;background:#fff;padding:20px" dir="rtl">
<div style="font-size:26px;font-weight:bold">סורק<span style="color:#3665f3">פריטים</span></div>
<p style="color:#707070;font-size:13px;margin:4px 0 16px">דוח סריקת eBay · {now_he()}</p>
{'<p style="background:#fff8e1;padding:8px;border-radius:6px">מצב הדגמה: הנתונים לדוגמה בלבד.</p>' if demo else ''}
<h2 style="font-size:18px;margin:0 0 12px">נמצאו {len(items)} פריטי <span dir="ltr">{e(label)}</span> שנשלחים לישראל · {n_new} חדשים</h2>
<table role="presentation" style="width:100%;border-collapse:collapse" dir="rtl">
<tr><th style="{th}">פריט</th><th style="{th}">מצב</th><th style="{th}">מחיר</th><th style="{th}">משלוח</th><th style="{th}"></th></tr>
{rows}</table>
<p style="font-size:12px;color:#707070">הדוח המלא מצורף כקובץ HTML.</p>
<p style="text-align:right;font-size:12px;color:#707070;margin-top:24px">{COPYRIGHT}</p>
</div></body></html>"""


def build_whatsapp_text(items, n_new, label, demo=False):
    items = sorted(items, key=lambda x: (x["total"] is None, x["total"] or 0))
    lines = [f"🔎 סריקת eBay · {label} · {now_he()}"]
    if demo:
        lines.append("(הדגמה – נתונים לדוגמה)")
    lines.append(f"נמצאו {len(items)} פריטים שנשלחים לישראל ({n_new} חדשים)")
    for i, it in enumerate(items[:8], 1):
        star = "🆕 " if it.get("is_new") else ""
        ship = "חינם" if it["shipping"] == 0 else "לא צוין" if it["shipping"] is None else money(it["shipping"], it["currency"])
        lines += ["", f"{i}. {star}{it['title'][:70]}",
                  f"{it['condition']} | {money(it['price'], it['currency'])} | משלוח: {ship}",
                  it["url"]]
    if len(items) > 8:
        lines += ["", f"ועוד {len(items) - 8} פריטים – הדוח המלא נשלח במייל."]
    lines += ["", COPYRIGHT]
    return "\n".join(lines)


# ---------- שליחה ----------

def send_email(cfg, items, n_new, label, report_path, demo):
    need = ("EMAIL_TO", "SMTP_USER", "SMTP_PASSWORD")
    if not all(cfg.get(k) for k in need):
        log("מייל: דילוג – חסרים EMAIL_TO / SMTP_USER / SMTP_PASSWORD ב-config.env")
        return
    msg = EmailMessage()
    msg["Subject"] = f"{label} ב-eBay: {len(items)} פריטים לישראל ({n_new} חדשים) – {now_he()}"
    msg["From"] = cfg["SMTP_USER"]
    msg["To"] = cfg["EMAIL_TO"]
    msg.set_content(build_whatsapp_text(items, n_new, label, demo))
    msg.add_alternative(build_email_html(items, n_new, label, demo), subtype="html")
    msg.add_attachment(report_path.read_bytes(), maintype="text", subtype="html",
                       filename=f"ebay-{slug(label)}-report.html")
    with smtplib.SMTP_SSL(cfg["SMTP_HOST"], int(cfg["SMTP_PORT"]), context=ssl.create_default_context()) as s:
        # Google מציגה את סיסמת האפליקציה בקבוצות עם רווחים, אז מסירים אותם
        s.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"].replace(" ", ""))
        s.send_message(msg)
    log(f"מייל נשלח אל {cfg['EMAIL_TO']}")


def send_whatsapp(cfg, items, n_new, label, demo):
    if not (cfg.get("WHATSAPP_PHONE") and cfg.get("CALLMEBOT_APIKEY")):
        log("WhatsApp: דילוג – חסרים WHATSAPP_PHONE / CALLMEBOT_APIKEY ב-config.env")
        return
    text = build_whatsapp_text(items, n_new, label, demo)
    url = "https://api.callmebot.com/whatsapp.php?" + urllib.parse.urlencode(
        {"phone": cfg["WHATSAPP_PHONE"], "text": text, "apikey": cfg["CALLMEBOT_APIKEY"]})
    http(url)
    log("הודעת WhatsApp נשלחה")


# ---------- ריצה ----------

def save_report(content, name="latest"):
    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / f"report_{name}_{dt.datetime.now():%Y%m%d_%H%M}.html"
    path.write_text(content, encoding="utf-8")
    (REPORTS / f"{name}.html").write_text(content, encoding="utf-8")
    return path


def cleanup(cfg):
    old = sorted(REPORTS.glob("report_*.html"), key=lambda p: p.stat().st_mtime)[:-int(cfg["KEEP_REPORTS"])]
    for p in old:
        p.unlink()


def run_once(cfg, query=None, demo=False, send=True):
    label = cfg["DEFAULT_ITEM"] if is_default(cfg, query) else query.strip()
    if demo:
        items, label = demo_items(), cfg["DEFAULT_ITEM"]
        n_new = sum(i["is_new"] for i in items)
    else:
        items = scan(cfg, label)
        n_new = mark_new(cfg, items, label)
    log(f"'{label}': נמצאו {len(items)} פריטים מתאימים, {n_new} חדשים")
    name = "latest" if is_default(cfg, label) else f"latest_{slug(label)}"
    path = save_report(build_report(items, n_new, label, cfg["DEFAULT_ITEM"], demo=demo), name)
    cleanup(cfg)
    log(f"דוח נשמר: {REPORTS / (name + '.html')}")
    if not send:
        return
    if cfg["SEND_ONLY_WHEN_NEW"].lower() == "true" and n_new == 0 and not demo:
        log("אין פריטים חדשים – לא נשלחו הודעות (SEND_ONLY_WHEN_NEW=true)")
        return
    for fn, args in ((send_email, (cfg, items, n_new, label, path, demo)),
                     (send_whatsapp, (cfg, items, n_new, label, demo))):
        try:
            fn(*args)
        except Exception as ex:
            log(f"שגיאה בשליחה ({fn.__name__}): {ex}")


def serve(cfg, host, port, open_browser=True, public=False):
    """שרת חיפוש: מקלידים פריט בשורת החיפוש ומקבלים תוצאות חיות מ-eBay.
    public=True: לאתר באינטרנט – בלי שליחה ובלי כתיבת קבצי מעקב, עם מטמון והגבלת קצב לכל משתמש."""
    cache, hits, lock = {}, {}, threading.Lock()
    cache_ttl = float(cfg["CACHE_MINUTES"]) * 60
    limit = int(cfg["RATE_LIMIT_PER_10MIN"])
    max_results = int(cfg["PUBLIC_MAX_RESULTS"]) if public else 1000

    def search(label):
        key = label.lower()
        with lock:
            hit = cache.get(key)
            if hit and time.time() - hit[0] < cache_ttl:
                return [dict(i) for i in hit[1]], True
        items = scan(cfg, label, max_results)
        with lock:
            if len(cache) > 200:
                cache.clear()
            cache[key] = (time.time(), items)
        return [dict(i) for i in items], False

    def allowed(ip):
        now = time.time()
        with lock:
            recent = [t for t in hits.get(ip, []) if now - t < 600]
            if len(recent) >= limit:
                hits[ip] = recent
                return False
            hits[ip] = recent + [now]
            if len(hits) > 5000:
                hits.clear()
            return True

    class Handler(BaseHTTPRequestHandler):
        def send_page(self, body, status=200, ctype="text/html; charset=utf-8"):
            body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            if url.path == "/healthz":
                self.send_page("ok", ctype="text/plain; charset=utf-8")
                return
            if url.path != "/":
                self.send_error(404)
                return
            q = (urllib.parse.parse_qs(url.query).get("q") or [""])[0].strip()[:120]
            label = q or cfg["DEFAULT_ITEM"]
            ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()
            page_args = dict(default_item=cfg["DEFAULT_ITEM"], live=True, public=public)
            if public and not allowed(ip):
                self.send_page(build_report([], 0, label, error="יותר מדי חיפושים ברצף. נסה שוב בעוד כמה דקות.",
                                            **page_args), 429)
                return
            try:
                items, cached = search(label)
                n_new = 0 if public else mark_new(cfg, items, label)
                page = build_report(items, n_new, label, **page_args)
                log(f"חיפוש במסך: '{label}' – {len(items)} פריטים{' (מהמטמון)' if cached else ''}")
            except Exception as ex:
                log(f"חיפוש במסך נכשל: '{label}': {ex}")
                msg = "לא הצלחנו להתחבר ל-eBay כרגע. נסה שוב בעוד רגע." if public else str(ex)
                page = build_report([], 0, label, error=msg, **page_args)
            self.send_page(page)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    address = f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}/"
    log(f"מסך החיפוש פועל בכתובת {address}{' (מצב ציבורי)' if public else ''} (לסגירה: Ctrl+C)")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(address)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("מסך החיפוש נסגר")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = load_config()
    ap = argparse.ArgumentParser(description="סורק eBay לפריטים שנשלחים לישראל")
    ap.add_argument("-q", "--query", help=f"פריט לחיפוש (ברירת מחדל: {cfg['DEFAULT_ITEM']})")
    ap.add_argument("--serve", action="store_true", help="מסך חיפוש בדפדפן")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT") or cfg["SERVER_PORT"]),
                    help="פורט למסך החיפוש (בשרת האירוח: משתנה הסביבה PORT)")
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"),
                    help="כתובת האזנה; 0.0.0.0 בשרת אירוח")
    ap.add_argument("--public", action="store_true", help="מצב אתר ציבורי (או PUBLIC_MODE=true)")
    ap.add_argument("--no-browser", action="store_true", help="לא לפתוח דפדפן אוטומטית עם --serve")
    ap.add_argument("--demo", action="store_true", help="נתוני הדגמה, בלי פנייה ל-eBay")
    ap.add_argument("--no-send", action="store_true", help="בלי שליחת מייל ו-WhatsApp")
    ap.add_argument("--loop", action="store_true", help="ריצה רציפה כל INTERVAL_HOURS שעות")
    a = ap.parse_args()
    if a.serve:
        public = a.public or cfg["PUBLIC_MODE"].lower() == "true"
        serve(cfg, a.host, a.port, not (a.no_browser or public), public)
        return
    while True:
        try:
            run_once(cfg, a.query, demo=a.demo, send=not a.no_send)
        except Exception as ex:
            log(f"שגיאה: {ex}")
            if not a.loop:
                sys.exit(1)
        if not a.loop:
            break
        time.sleep(float(cfg["INTERVAL_HOURS"]) * 3600)


if __name__ == "__main__":
    main()
