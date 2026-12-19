"""Public scholarly source discovery for the background research workflow."""
import json
from threading import Lock
from time import monotonic
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def discover_sources(query):
    params = urlencode({
        "query.bibliographic": query,
        "rows": 6,
        "select": "DOI,title,issued,container-title,abstract,type,update-to",
    })
    request = Request(
        "https://api.crossref.org/works?" + params,
        headers={"User-Agent": "KrishnaJarvis/1.0"},
    )
    with urlopen(request, timeout=12) as response:
        items = json.loads(response.read(512_000))["message"]["items"]
    sources = []
    for item in items:
        if not item.get("DOI") or not item.get("title"):
            continue
        sources.append({
            "url": "https://doi.org/" + item["DOI"],
            "title": item["title"][0][:300],
            "issued": item.get("issued", {}).get("date-parts"),
            "venue": (item.get("container-title") or [""])[0],
            "type": item.get("type"),
            "updates": item.get("update-to", []),
            "abstract": (item.get("abstract") or "")[:1600],
        })
    return sources


def web_evidence(response, collected_at):
    """Use citation annotations as evidence and retain uncited URLs as leads."""
    cited = {}
    leads = set()
    for item in response.output:
        data = item.model_dump()
        if item.type == "web_search_call" and data.get("status") == "completed":
            action = data.get("action") or {}
            leads.update(source["url"] for source in action.get("sources") or []
                         if source.get("url", "").startswith("https://"))
        if item.type == "message":
            for part in data.get("content", []):
                for note in part.get("annotations", []):
                    url = note.get("url", "")
                    if note.get("type") == "url_citation" and url.startswith("https://"):
                        cited[url] = {"url": url, "title": note.get("title") or url,
                                      "collected_at": collected_at}
    return {"collected_at": collected_at, "sources": list(cited.values()),
            "discovered_urls": sorted(leads - cited.keys())[:20],
            "analysis": response.output_text}



# Small public-only evidence registry. URLs are linked by the official RSS directories.
_PUBLIC_NEWS = (
    ('fed-monetary', 'Federal Reserve monetary policy',
     'https://www.federalreserve.gov/feeds/press_monetary.xml',
     frozenset(('www.federalreserve.gov', 'federalreserve.gov')), 45 * 24),
    ('rbi-press', 'Reserve Bank of India press releases',
     'https://rbi.org.in/pressreleases_rss.xml',
     frozenset(('rbi.org.in', 'www.rbi.org.in', 'rbidocs.rbi.org.in', 'website.rbi.org.in')), 72),
    ('sebi-official', 'SEBI official releases and circulars',
     'https://www.sebi.gov.in/sebirss.xml', frozenset(('www.sebi.gov.in','sebi.gov.in')), 72),
)
_NEWS_MAX_BYTES = 512_000
_NEWS_MAX_ITEMS = 8


def _read_public_feed(url):
    import subprocess

    if url not in {row[2] for row in _PUBLIC_NEWS}:
        raise ValueError('feed is not allowlisted')
    # No curlrc, cookies, redirects, proxy, owner input, or credentials.
    result = subprocess.run(
        ['/usr/bin/curl', '--disable', '--noproxy', '*', '--proto', '=https',
         '--silent', '--show-error', '--fail', '--connect-timeout', '2',
         '--max-time', '3', '--max-filesize', str(_NEWS_MAX_BYTES), '--', url],
        check=True, timeout=4, capture_output=True,
    )
    if len(result.stdout) > _NEWS_MAX_BYTES:
        raise ValueError('feed exceeded size limit')
    return result.stdout


def _parse_public_feed(blob, *, hosts, now, max_age_hours, date_only=None):
    from datetime import timedelta, timezone
    from email.utils import parsedate_to_datetime
    from urllib.parse import urlsplit
    import xml.etree.ElementTree as xml

    if not isinstance(blob, bytes) or len(blob) > _NEWS_MAX_BYTES:
        raise ValueError('invalid feed size')
    raw = blob.upper()
    if b'\x00' in raw or b'<!DOCTYPE' in raw or b'<!ENTITY' in raw:
        raise ValueError('feed document type not accepted')
    root = xml.fromstring(blob)
    channel = root.find('channel')
    if root.tag != 'rss' or channel is None:
        raise ValueError('feed was not RSS')
    items = {}
    for entry in channel.findall('item')[:256]:
        title = ' '.join((entry.findtext('title') or '').split())[:280]
        url = (entry.findtext('link') or '').strip()
        try:
            parsed = urlsplit(url)
            if (not title or len(url) > 1800 or parsed.scheme != 'https'
                    or parsed.hostname not in hosts or parsed.username or parsed.password
                    or parsed.port not in (None, 443) or not parsed.path.startswith('/')):
                continue
            published = parsedate_to_datetime(entry.findtext('pubDate') or '')
            if published.tzinfo is None:
                # An RBI calendar date is useful, but not an instant or scoring input.
                if date_only is not None:
                    today = (now + timedelta(hours=5, minutes=30)).date()
                    day = published.date()
                    if 0 <= (today - day).days <= 14:
                        date_only.setdefault(url, dict(title=title, url=url, published_date=day.isoformat()))
                continue
            published = published.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            continue
        if published > now:
            continue
        freshness = 'current' if now - published <= timedelta(hours=max_age_hours) else 'stale'
        item = dict(title=title, url=url, published_at=published.isoformat(), status=freshness)
        if url not in items or (item['published_at'], title) > (
                items[url]['published_at'], items[url]['title']):
            items[url] = item
    return sorted(items.values(), key=lambda row: (row['published_at'], row['url']),
                  reverse=True)[:_NEWS_MAX_ITEMS]


def public_news_snapshot(*, now=None, fetch=None):
    """Bounded public news evidence, not market data or independent verification."""
    from datetime import datetime, timezone
    import subprocess
    import xml.etree.ElementTree as xml

    now = datetime.now(timezone.utc) if now is None else now
    if now.tzinfo is None:
        raise ValueError('snapshot time must include a timezone')
    now = now.astimezone(timezone.utc)
    fetch = fetch or _read_public_feed
    sources = []
    for source_id, name, feed, hosts, max_age_hours in _PUBLIC_NEWS:
        row = dict(id=source_id, name=name, feed=feed, status='unavailable',
                   freshness_hours=max_age_hours, newest_published_at=None, items=[])
        dates = {} if source_id in ('rbi-press','sebi-official') else None
        try:
            items = _parse_public_feed(fetch(feed), hosts=hosts, now=now,
                                       max_age_hours=max_age_hours, date_only=dates)
        except (OSError, subprocess.SubprocessError, ValueError, xml.ParseError):
            row['reason'] = 'Official feed could not be fetched or validated.'
        else:
            if items:
                row.update(status=items[0]['status'], newest_published_at=items[0]['published_at'],
                           items=items)
            else:
                row['reason'] = 'Official feed did not contain a usable past-dated item.'
        if dates is not None:
            exact_urls = {i['url'] for i in row['items']}
            row['date_only_items'] = sorted(
                (val for url, val in dates.items() if url not in exact_urls),
                key=lambda item: item['published_date'], reverse=True)[:_NEWS_MAX_ITEMS]
            if not row['items'] and row['date_only_items']:
                row['reason'] = 'Official feed supplied dates but no verified publication times.'
        sources.append(row)
    states = {row['status'] for row in sources}
    return dict(checked_at=now.isoformat(),
                status=next(iter(states)) if len(states) == 1 else 'partial',
                sources=sources)


_news_cache_lock = Lock()
_news_cache = None


def cached_public_news():
    """Coalesce read-only dashboard polling across tabs; never relabel cached time."""
    global _news_cache
    with _news_cache_lock:
        if _news_cache is None or monotonic() - _news_cache[0] >= 120:
            _news_cache = (monotonic(), public_news_snapshot())
        return _news_cache[1]


def nifty_news_context(snapshot):
    """Paper research context, separate from broker evidence and forecast scoring."""
    from datetime import datetime, timedelta, timezone

    checked_at = datetime.fromisoformat(snapshot['checked_at'])
    today = checked_at.astimezone(
        timezone(timedelta(hours=5, minutes=30))).date().isoformat()
    reviewed = []
    if '2026-12-04' <= today <= '2026-12-18':
        reviewed.append(dict(
            published_date='2026-12-04', source='RBI monetary policy statement',
            title='RBI raised the repo rate from 5.50% to 6.00%',
            url='https://www.rbi.org.in/scriptS/BS_PressReleaseDisplay.aspx?prid=64116',
            why='Higher rates can raise borrowing costs. That alone does not establish the direction of NIFTY or option premiums.',
            observed='4 Dec close: NIFTY 25,698.90, up 50.40 points vs the prior close. This is the full-session move, not proof the RBI decision caused it.',
            observed_url='https://nsearchives.nseindia.com/content/indices/ind_close_all_04122026.csv',
        ))
    upcoming = []
    if today >= '2026-12-01' and checked_at < datetime(2026, 12, 9, 19, tzinfo=timezone.utc):
        upcoming.append(dict(
            label='Meeting: 8–9 Dec (US dates) · decision scheduled 10 Dec, 12:30 am IST', source='Federal Reserve calendar',
            title='US Federal Reserve policy meeting',
            url='https://www.federalreserve.gov/newsevents/2026-december.htm',
            why='Rate decisions and guidance can move US yields, the dollar and global risk sentiment. The outcome and NIFTY reaction are not known in advance.',
        ))
    return {**snapshot, 'reviewed': reviewed, 'upcoming': upcoming}


def nifty_news_reactions(snapshot, path):
    # Use only existing LIVE observations written by IndexOptions, never daily or browser values.
    from contextlib import closing
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    import math
    import re
    import sqlite3

    ist=timezone(timedelta(hours=5,minutes=30))
    def stamp(value):
        try:
            d=datetime.fromisoformat(value.replace("Z","+00:00"))
            return d if d.utcoffset() is not None else None
        except (AttributeError,TypeError,ValueError):
            return None
    def in_session(t):
        return t.weekday()<5 and 555<=t.hour*60+t.minute<930
    checked=stamp(snapshot.get("checked_at"))
    if not checked:return []
    events={}
    relevant=re.compile(r"monetary policy|repo rate|federal open market|fomc|inflation|equity derivatives|index derivatives|market-wide|market infrastructure",re.I)
    for src in snapshot.get("sources",[]):
        for item in [*src.get("items",[]),*src.get("date_only_items",[])]:
            published=stamp(item.get("published_at"))
            if not relevant.search(item.get("title","")) or (published and not timedelta(0)<=checked-published<=timedelta(days=5)):
                continue
            key=item.get("url")
            if key and (key not in events or published):
                events[key]=(src,item,published)
    result=[]
    for src,item,published in sorted(events.values(),key=lambda x:x[2].isoformat() if x[2] else x[1].get("published_date",""),reverse=True)[:6]:
        event={k:item[k] for k in ("title","url","published_at","published_date") if k in item}
        event.update(source=src.get("name"),windows=[])
        result.append(event)
        if not published:
            event["state"]="Publication time not verified"
            continue
        local=published.astimezone(ist)
        if not in_session(local):
            event["state"]="Outside configured NSE observation window"
            continue
        start=published.timestamp(); day=local.date().isoformat()
        samples=[]
        try:
            with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as c:
                samples=c.execute('''SELECT exchange_at,spot,expiry FROM index_option_observations
                   WHERE code='nifty' AND session_date=? AND exchange_at BETWEEN ? AND ?
                   ORDER BY exchange_at,expiry LIMIT 300''',(day,start-120,min(start+1920,checked.timestamp()))).fetchall()
        except (OSError,sqlite3.Error,ValueError):
            pass
        samples=[x for x in samples if isinstance(x[1],(int,float)) and math.isfinite(x[1]) and x[1]>0]
        pre=max((x for x in samples if x[0]<start),default=None,key=lambda x:x[0])
        event["state"]="Awaiting matched index observations"
        for minutes in (5,15,30):
            target=published+timedelta(minutes=minutes)
            window={"minutes":minutes,"state":"Unscored: missing before/after quote"}
            event["windows"].append(window)
            if not in_session(target.astimezone(ist)):
                window["state"]="Outside configured NSE observation window"
                continue
            if checked<target:
                window["state"]="Awaiting target"
                continue
            matched=next((x for x in samples if pre and x[2]==pre[2] and target.timestamp()<=x[0]<=target.timestamp()+120),None)
            if matched:
                a,b=pre[1],matched[1]
                window.update(state="Observed",before_at=datetime.fromtimestamp(pre[0],timezone.utc).isoformat(),
                 after_at=datetime.fromtimestamp(matched[0],timezone.utc).isoformat(),before=a,after=b,
                 points=round(b-a,2),percent=round((b/a-1)*100,4))
                event["state"]="Observed NIFTY moves; causation not established"
    return result


def assess_news_context(topic, snapshot, previous=None):
    """Compare trusted server-generated public_news_snapshot results; no I/O."""
    import re
    from datetime import datetime, timedelta, timezone
    from urllib.parse import urlsplit

    def words(value):
        return set(re.findall(r'[^\W_]+', value.casefold()))

    def instant(value):
        if not isinstance(value, str) or len(value) > 40:
            return None
        try:
            value = datetime.fromisoformat(value)
            return value.astimezone(timezone.utc) if value.tzinfo else None
        except (ValueError, OverflowError):
            return None

    if not isinstance(topic, str) or not 0 < len(topic.strip()) <= 100:
        raise ValueError('A declared topic of up to 100 characters is required.')
    terms = sorted(words(topic) - {'a','an','the','to','for','of','and','in','on','by'})
    if not 1 <= len(terms) <= 10:
        raise ValueError('Use one to ten specific topic words.')
    registry = {entry[0]: entry[1:] for entry in _PUBLIC_NEWS}
    previous = previous if isinstance(previous, dict) and previous.get('topic_terms') == terms else {}
    last = instant(previous.get('checked_at'))
    water = previous.get('watermarks')
    water = water if isinstance(water, dict) else {}
    prior = {key: dt for key in registry if (dt := instant(water.get(key))) and last and dt <= last}
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    now = instant(snapshot.get('checked_at'))
    result = dict(topic=' '.join(topic.split()), topic_terms=terms, status='unavailable',
                  checked_at=(max(now, last) if now and last else now or last).isoformat()
                  if now or last else None, matched=[], new_releases=[], available_sources=[],
                  watermarks={key: value.isoformat() for key, value in prior.items()})
    if now is None or last and now <= last:
        return result
    unique = {}
    sources = snapshot.get('sources')
    for s in sources[:len(registry)] if isinstance(sources, list) else ():
        if not isinstance(s, dict) or not isinstance(s.get('id'), str) or s['id'] not in registry:
            continue
        key = s['id']
        name, feed, hosts, max_hours = registry[key]
        if key in result['available_sources'] or s.get('feed') != feed or s.get('status') != 'current':
            continue
        items = s.get('items')
        good = False
        for i in items[:_NEWS_MAX_ITEMS] if isinstance(items, list) else ():
            if not isinstance(i, dict) or i.get('status') != 'current':
                continue
            published = instant(i.get('published_at'))
            title, url = i.get('title'), i.get('url')
            if (published is None or not timedelta(0) <= now - published <= timedelta(hours=max_hours)
                    or not isinstance(title, str) or not 0 < len(title.strip()) <= 280
                    or not isinstance(url, str) or len(url) > 1800):
                continue
            try:
                u = urlsplit(url)
                if (u.scheme != 'https' or u.hostname not in hosts or u.username or u.password
                        or u.port not in (None, 443) or not u.path.startswith('/')):
                    continue
            except ValueError:
                continue
            good = True
            if set(terms).issubset(words(title)):
                event = (published, key, url)
                proof = dict(source=key, source_name=name, feed=feed, title=title,
                             url=url, published_at=published.isoformat())
                if event not in unique or title < unique[event]['title']:
                    unique[event] = proof
        if good:
            result['available_sources'].append(key)
            result['watermarks'][key] = now.isoformat()
    order = sorted(unique, reverse=True)
    result['matched'] = [unique[e] for e in order]
    result['new_releases'] = [unique[e] for e in order if e[1] in prior and e[0] > prior[e[1]]]
    if result['available_sources']:
        result['status'] = ('updated' if result['new_releases'] else
                            'unchanged' if any(key in prior for key in result['available_sources'])
                            else 'baseline')
    return result
