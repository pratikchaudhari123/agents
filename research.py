"""Public scholarly source discovery for the background research workflow."""
import json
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
