# src/internet/fetch.py
import ipaddress
import socket
import requests
from bs4 import BeautifulSoup
from urllib.parse import urlparse, urljoin

_MAX_REDIRECTS = 5

# A normal desktop-browser User-Agent. Many sites (Cloudflare-fronted ones,
# Reddit, news sites) answer a bot-like UA such as "Aegis/1.0" with 403, so
# pages the user asked about could not be read. Sent with matching Accept
# headers so the request looks like an ordinary browser page load.
BROWSER_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")
_BROWSER_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# Wikimedia sites are the exception: their User-Agent policy asks automated
# clients to identify themselves, and they answer a browser UA coming from a
# script with 429. Send an honest, descriptive UA to those hosts only.
try:
    from ..__version__ import __version__ as _AEGIS_VERSION
except Exception:  # noqa: BLE001
    _AEGIS_VERSION = "1"
BOT_USER_AGENT = f"Aegis/{_AEGIS_VERSION} (local assistant)"  # no personal/contact info
_BOT_UA_DOMAINS = ("wikipedia.org", "wikimedia.org")


def user_agent_for(url: str, default: str) -> str:
    """BOT_USER_AGENT for wikipedia.org / wikimedia.org and their subdomains,
    else `default` (the browser UA)."""
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    if any(host == d or host.endswith("." + d) for d in _BOT_UA_DOMAINS):
        return BOT_USER_AGENT
    return default


def _domain_allowed(url: str, allow_domains: list, allow_all: bool = False) -> bool:
    if allow_all:
        return True  # master switch on: any site may be opened
    if not allow_domains:
        # No master switch and no list: nothing is allowed. (Allow-all is now an
        # explicit flag, not "empty list", so an empty list means "no sites".)
        return False
    # Compare the bare hostname (no port, no userinfo) against each entry:
    # an exact match or a true subdomain. A plain suffix match is NOT enough
    # ('evilwikipedia.org' must not pass for 'wikipedia.org').
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    if not host:
        return False
    for ad in allow_domains:
        ad = str(ad).strip().lower().strip(".")
        if ad and (host == ad or host.endswith("." + ad)):
            return True
    return False


def _is_private_host(host: str) -> bool:
    """True if the host is, or resolves to, a loopback / private / link-local /
    otherwise non-public address. Such hosts are never fetched, so a page or a
    redirect cannot point the assistant at the local machine or the LAN."""
    host = (host or "").strip("[]").lower().rstrip(".")
    if not host:
        return True
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError:
            return False  # cannot resolve: let the fetch fail normally
        addrs = []
        for info in infos:
            try:
                addrs.append(ipaddress.ip_address(info[4][0].split("%")[0]))
            except ValueError:
                pass
    for ip in addrs:
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            return True
    return False


def check_url(url: str, allow_domains: list, allow_all: bool = False) -> str | None:
    """Return None if the URL may be opened, else a '[Blocked ...]' status.
    Used before every fetch, on every redirect hop and on cache hits."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if parsed.scheme not in ("http", "https") or not host:
        return f"[Blocked: '{url}' is not an http(s) web address.]"
    if _is_private_host(host):
        return f"[Blocked: '{host}' is a local or private network address.]"
    if not _domain_allowed(url, allow_domains, allow_all):
        return (f"[Blocked: '{host}' is not in the allowed-domains list. Turn on "
                f"'Allow all sites' in Web Access, or add this domain, to read it.]")
    return None


def fetch_text(url: str, user_agent: str, allow_domains: list, max_chars: int = 9000, allow_all: bool = False) -> str:
    """Fetch a page and return cleaned visible text, or a bracketed status
    string starting with '[Blocked' or '[Error' that the model can relay to the
    user. Never raises for ordinary network/HTTP problems.

    allow_all is the master switch: when True, any site may be opened and the
    allow_domains list is ignored. When False, only allow_domains are opened."""
    try:
        # Follow redirects by hand so every hop (and the final URL) is checked
        # against the allowlist and the private-address block.
        for _ in range(_MAX_REDIRECTS + 1):
            blocked = check_url(url, allow_domains, allow_all)
            if blocked:
                return blocked
            resp = requests.get(url, headers={**_BROWSER_HEADERS,
                                              "User-Agent": user_agent_for(url, user_agent)},
                                timeout=12, allow_redirects=False)
            if resp.is_redirect and resp.headers.get("location"):
                url = urljoin(url, resp.headers["location"])
                continue
            break
        else:
            return f"[Error: too many redirects fetching {url}]"
        resp.raise_for_status()
    except requests.exceptions.Timeout:
        return f"[Error: timed out fetching {url}]"
    except requests.exceptions.HTTPError as e:
        return f"[Error: {getattr(e.response, 'status_code', 'HTTP')} fetching {url}]"
    except Exception as e:
        return f"[Error fetching {url}: {e}]"
    # A page that sends "Content-Type: text/html" with no charset makes requests
    # assume ISO-8859-1, which garbles UTF-8 text ("What's" -> mojibake). Let it
    # detect the real encoding from the bytes in that case.
    if "charset" not in (resp.headers.get("content-type") or "").lower():
        resp.encoding = resp.apparent_encoding or resp.encoding
    html = resp.text
    # Main-content extraction first (drops menus, cookie banners, related-link
    # lists and other boilerplate, so the size cap is spent on the article).
    text = _extract_main_text(html, url)
    if not text:
        # trafilatura found nothing (or is not installed): old whole-page dump.
        soup = BeautifulSoup(html, "html.parser")
        for t in soup(["script", "style", "noscript", "nav", "footer", "aside"]):
            t.decompose()
        text = " ".join(soup.get_text(" ").split())
    return text[:max_chars]


def _extract_main_text(html: str, url: str) -> str:
    """Main content of an HTML page via trafilatura, as plain text with one
    paragraph per line, or "" if it finds nothing, fails, or is not installed.
    Never raises."""
    try:
        import trafilatura
        text = trafilatura.extract(html, url=url, include_comments=False,
                                   include_tables=True, output_format="txt")
    except Exception as e:  # noqa: BLE001
        print(f"[fetch] trafilatura unavailable/failed ({type(e).__name__}: {e}); using fallback")
        return ""
    if not text:
        return ""
    # Collapse whitespace inside lines but keep paragraph breaks.
    lines = (" ".join(ln.split()) for ln in text.splitlines())
    return "\n".join(ln for ln in lines if ln)


def extract_relevant(text: str, query: str, window: int = 450, max_chars: int = 1400,
                     top_n: int = 3) -> str:
    """Return the portions of `text` most relevant to `query`.

    A light, dependency-free heuristic: score fixed windows by how many query
    words they contain and keep the best `top_n` non-overlapping ones, in page
    order and joined with ' ... ' (plus a little of the start for context).
    Keeping several windows means an answer split across the page (e.g. a
    name in one place and a date in another) is not lost. This is what lets the
    research loop hand the model the passages that actually answer the question
    instead of a whole page. If nothing matches, return the beginning of the
    text.
    """
    if not text or text.startswith("[Blocked") or text.startswith("[Error"):
        return text
    words = [w for w in "".join(c.lower() if c.isalnum() else " " for c in query).split() if len(w) > 2]
    if not words:
        return text[:max_chars]
    low = text.lower()
    step = window // 2 or 1
    scored = []
    for i in range(0, max(1, len(text)), step):
        chunk = low[i:i + window]
        score = sum(chunk.count(w) for w in words)
        if score > 0:
            scored.append((score, i))
    if not scored:
        return text[:max_chars]
    # Best-scoring first (earlier position breaks ties); skip windows that
    # overlap one already chosen.
    scored.sort(key=lambda si: (-si[0], si[1]))
    chosen = []
    for _score, i in scored:
        if all(abs(i - j) >= window for j in chosen):
            chosen.append(i)
            if len(chosen) >= top_n:
                break
    chosen.sort()
    # Each scored window exactly, so top_n windows (window * top_n plus
    # separators) fit inside max_chars and the last one is not cut off.
    pieces = [text[i:i + window].strip() for i in chosen]
    snippet = " ... ".join(p for p in pieces if p)
    # Prepend a little of the page start for context if we jumped deep in,
    # but only when it still fits.
    head = text[:200].strip()
    if (chosen[0] > 250 and head and head not in snippet
            and len(head) + 5 + len(snippet) <= max_chars):
        snippet = head + " ... " + snippet
    return snippet[:max_chars]
