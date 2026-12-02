from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

RoutePayload = Tuple[int, Dict[str, str], Union[bytes, str]]
RouteEntry = Union[RoutePayload, Callable[[BaseHTTPRequestHandler], RoutePayload]]


class LocalTestServer:
    """Real ThreadingHTTPServer bound to 127.0.0.1:0 for offline HTTP integration tests."""

    def __init__(self, routes: Optional[Dict[str, RouteEntry]] = None) -> None:
        self.routes: Dict[str, RouteEntry] = dict(routes or {})
        self.delays: Dict[str, float] = {}
        self.requests_log: List[Tuple[str, str, Dict[str, str]]] = []
        self._lock = threading.Lock()
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port: int = 0

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def set_routes(self, routes: Dict[str, RouteEntry]) -> None:
        self.routes = dict(routes)

    def __enter__(self) -> LocalTestServer:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _handle(self, send_body: bool) -> None:
                path_only = self.path.split("?", 1)[0]
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                with parent._lock:
                    parent.requests_log.append((self.command, self.path, hdrs))

                delay = parent.delays.get(path_only, 0.0)
                if delay > 0:
                    time.sleep(delay)

                entry = parent.routes.get(self.path) or parent.routes.get(path_only)
                if entry is None:
                    status, resp_headers, body = (
                        404,
                        {"Content-Type": "text/plain; charset=utf-8"},
                        b"Not Found",
                    )
                elif callable(entry):
                    status, resp_headers, body = entry(self)
                else:
                    status, resp_headers, body = entry

                body_bytes = body.encode("utf-8") if isinstance(body, str) else bytes(body)
                self.send_response(status)
                has_ct = any(k.lower() == "content-type" for k in resp_headers)
                if not has_ct:
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body_bytes)))
                self.send_header("Connection", "close")
                for hk, hv in resp_headers.items():
                    self.send_header(hk, hv)
                self.end_headers()
                if send_body and body_bytes:
                    try:
                        self.wfile.write(body_bytes)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

            def do_GET(self) -> None:
                self._handle(send_body=True)

            def do_HEAD(self) -> None:
                self._handle(send_body=False)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


def make_optimized_site_routes(base_url: str) -> Dict[str, RouteEntry]:
    sec_headers = {
        "Content-Type": "text/html; charset=utf-8",
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
        "Content-Security-Policy": "default-src 'self'",
        "X-Frame-Options": "SAMEORIGIN",
    }
    json_ld = """{
      "@context": "https://schema.org",
      "@graph": [
        {
          "@type": "LocalBusiness",
          "@id": "%s/#organization",
          "name": "BrightSmile Dental",
          "url": "%s",
          "telephone": "+1-512-555-0148",
          "email": "care@brightsmile.example",
          "address": "410 Congress Ave, Austin, TX 78701",
          "sameAs": ["https://www.linkedin.com/company/brightsmile-dental"]
        },
        {
          "@type": "WebSite",
          "@id": "%s/#website",
          "url": "%s",
          "name": "BrightSmile Dental"
        },
        {
          "@type": "FAQPage",
          "mainEntity": [
            {
              "@type": "Question",
              "name": "How much does a routine dental exam cost?",
              "acceptedAnswer": {
                "@type": "Answer",
                "text": "New patient exams and digital X-rays are $129 or covered 100 percent by most PPO insurance plans."
              }
            }
          ]
        }
      ]
    }""" % (base_url, base_url, base_url, base_url)

    html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>BrightSmile Dental | Austin Family &amp; Cosmetic Care</title>
  <meta name="description" content="BrightSmile Dental delivers same-week preventive exams, Invisalign, and emergency dental care in downtown Austin with transparent pricing and online booking.">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta property="og:title" content="BrightSmile Dental Austin">
  <meta property="og:description" content="Same-week preventive and cosmetic dentistry in downtown Austin.">
  <meta property="og:site_name" content="BrightSmile Dental">
  <link rel="canonical" href="{base_url}/">
  <script type="application/ld+json">{json_ld}</script>
  <script src="https://www.googletagmanager.com/gtm.js?id=GTM-ABC1234"></script>
  <script>gtag('config', 'G-TEST123456');</script>
</head>
<body>
  <a href="#main">Skip to main content</a>
  <header>
    <nav>
      <a href="/services">Services</a>
      <a href="/pricing">Pricing</a>
      <a href="/about">About Us</a>
      <a href="tel:+15125550148">Call +1-512-555-0148</a>
      <a href="mailto:care@brightsmile.example">Email Care Team</a>
      <a href="/book" class="btn-primary">Book Free Consult</a>
    </nav>
  </header>
  <main id="main">
    <h1>Modern Family and Cosmetic Dentistry in Downtown Austin</h1>
    <p>BrightSmile Dental combines low-dose 3D imaging, gentle hygienists, and transparent upfront treatment plans so Austin families never face surprise dental bills or long waiting room delays.</p>

    <form action="/lead" method="post">
      <label for="lead_email">Work or Personal Email</label>
      <input id="lead_email" name="email" type="email" required>
      <button type="submit">Schedule Visit</button>
    </form>

    <img src="/clinic.jpg" alt="BrightSmile Dental sunlit Austin treatment room" width="800" height="500">

    <h2>What does a new patient dental exam include?</h2>
    <p>Every new patient appointment at BrightSmile Dental includes comprehensive periodontal charting, low-radiation digital X-rays, an oral cancer screening, and a personalized preventive care roadmap reviewed chairside with your dentist in plain language before any treatment is scheduled.</p>

    <h2>How quickly can I book an emergency dental visit?</h2>
    <p>We reserve dedicated same-day emergency slots every weekday morning and afternoon for broken teeth, acute toothaches, lost crowns, and swelling so Austin patients can get fast diagnostic relief without visiting an urgent care clinic.</p>

    <h2>Do you accept PPO dental insurance and HSA cards?</h2>
    <p>Our front desk submits electronic claims directly to all major PPO dental insurance carriers, verifies your remaining annual benefits before treatment begins, and accepts HSA, FSA, and zero-interest monthly payment options for implants and clear aligners.</p>

    <h2>Why choose BrightSmile Dental for Invisalign clear aligners?</h2>
    <p>Using digital intraoral scanning instead of messy putty impressions, our clinicians simulate your projected tooth movement in under ten minutes and provide milestone check-ins with clear total pricing that includes retainers and whitening.</p>

    <h3>Preventive &amp; Restorative Highlights</h3>
    <ul>
      <li>Same-day ceramic crowns crafted on site with digital CAD/CAM precision.</li>
      <li>Gentle ultrasonic cleanings with noise-canceling headphones and warm towels.</li>
      <li>Transparent written estimates delivered before any procedure starts.</li>
    </ul>
  </main>
  <footer>
    <a href="https://www.linkedin.com/company/brightsmile-dental">LinkedIn</a>
  </footer>
</body>
</html>"""

    robots = "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            "User-agent: OAI-SearchBot",
            "Allow: /",
            "User-agent: GPTBot",
            "Allow: /",
            "User-agent: ChatGPT-User",
            "Allow: /",
            "User-agent: PerplexityBot",
            "Allow: /",
            "User-agent: Claude-SearchBot",
            "Allow: /",
            "User-agent: ClaudeBot",
            "Allow: /",
            "User-agent: Google-Extended",
            "Allow: /",
            "User-agent: CCBot",
            "Allow: /",
            f"Sitemap: {base_url}/sitemap.xml",
        ]
    )

    llms_txt = f"""# BrightSmile Dental

> BrightSmile Dental provides preventive, restorative, and cosmetic dentistry in downtown Austin with transparent pricing and same-day emergency slots.

## Services
- [Services]({base_url}/services): Preventive cleanings, ceramic crowns, and Invisalign.
- [Pricing]({base_url}/pricing): Transparent new-patient and PPO benefit options.
- [About]({base_url}/about): Meet our Austin clinical team.
"""

    sitemap = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{base_url}/</loc><lastmod>2026-11-01</lastmod></url>
  <url><loc>{base_url}/services</loc><lastmod>2026-11-01</lastmod></url>
  <url><loc>{base_url}/pricing</loc><lastmod>2026-11-01</lastmod></url>
</urlset>"""

    subpage_ok = (200, sec_headers, "<!doctype html><html lang='en'><head><title>BrightSmile Page</title></head><body><main><h1>BrightSmile Page</h1><p>Austin dental care details.</p></main></body></html>")
    return {
        "/": (200, sec_headers, html),
        "/services": subpage_ok,
        "/pricing": subpage_ok,
        "/about": subpage_ok,
        "/book": subpage_ok,
        "/robots.txt": (200, {"Content-Type": "text/plain; charset=utf-8"}, robots),
        "/llms.txt": (200, {"Content-Type": "text/markdown; charset=utf-8"}, llms_txt),
        "/sitemap.xml": (200, {"Content-Type": "application/xml; charset=utf-8"}, sitemap),
    }


def make_poor_site_routes(base_url: str) -> Dict[str, RouteEntry]:
    html = """<!doctype html>
<html>
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1, user-scalable=no, maximum-scale=1">
  <meta name="robots" content="noindex, nofollow">
</head>
<body>
  <h1>First Heading</h1>
  <h1>Second Heading</h1>
  <h3>Skipped Heading Level</h3>
  <img src="/hero.png">
  <form action="/submit">
    <input type="text" name="fullname">
    <button type="submit"></button>
  </form>
  <a href="/dead"></a>
  <p>Short thin page with minimal information.</p>
</body>
</html>"""
    robots = "\n".join(
        [
            "User-agent: OAI-SearchBot",
            "Disallow: /",
            "User-agent: GPTBot",
            "Disallow: /",
            "User-agent: ChatGPT-User",
            "Disallow: /",
            "User-agent: PerplexityBot",
            "Disallow: /",
            "User-agent: Claude-SearchBot",
            "Disallow: /",
        ]
    )
    return {
        "/": (200, {"Content-Type": "text/html; charset=utf-8", "X-Robots-Tag": "noindex"}, html),
        "/robots.txt": (200, {"Content-Type": "text/plain; charset=utf-8"}, robots),
        "/llms.txt": (404, {"Content-Type": "text/plain"}, "Not Found"),
        "/sitemap.xml": (404, {"Content-Type": "text/plain"}, "Not Found"),
    }


def make_waf_site_routes(status: int = 403) -> Dict[str, RouteEntry]:
    if status == 429:
        return {
            "/": (
                429,
                {"Content-Type": "text/html", "Retry-After": "60"},
                "<html><body><h1>429 Too Many Requests</h1><p>Rate limit exceeded.</p></body></html>",
            ),
        }
    return {
        "/": (
            403,
            {"Content-Type": "text/html", "CF-RAY": "8a1234567890-DFW", "CF-Mitigated": "challenge"},
            "<html><head><title>Just a moment...</title></head><body>Attention Required! | Cloudflare</body></html>",
        ),
    }


def make_spa_shell_routes() -> Dict[str, RouteEntry]:
    html = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>React App</title>
  <meta name="viewport" content="width=device-width, initial-scale=1">
</head>
<body>
  <div id="root"></div>
  <noscript>You need to enable JavaScript to run this app.</noscript>
  <script src="/static/js/bundle.js"></script>
  <script src="/static/js/vendors.js"></script>
</body>
</html>"""
    return {
        "/": (200, {"Content-Type": "text/html; charset=utf-8"}, html),
        "/robots.txt": (404, {"Content-Type": "text/plain"}, "Not Found"),
        "/llms.txt": (200, {"Content-Type": "text/html"}, html),  # soft-404!
        "/sitemap.xml": (404, {"Content-Type": "text/plain"}, "Not Found"),
    }


def make_malformed_html_routes() -> Dict[str, RouteEntry]:
    html = """<html><head><title>Broken Markup Site<meta name="description" content="A real site with broken tags and malformed JSON-LD.">
    <script type="application/ld+json">{not: valid json}</script>
    <body><h1>Broken Markup Site<p>Some real visible text survives malformed tags without crashing the parser and provides enough words for extraction.
    <div><span>Nested unclosed tags everywhere"""
    return {
        "/": (200, {"Content-Type": "text/html; charset=utf-8"}, html),
    }


def make_multipage_site_routes(base_url: str) -> Dict[str, RouteEntry]:
    sec_headers = {"Content-Type": "text/html; charset=utf-8"}
    home = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Northstar Plumbing | Commercial &amp; Residential</title>
  <meta name="description" content="Licensed commercial and residential plumbing across Seattle with 24/7 emergency dispatch and upfront flat-rate pricing.">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="canonical" href="{base_url}/">
</head>
<body>
  <a href="#main">Skip to content</a>
  <main id="main">
    <h1>Seattle Licensed Plumbers</h1>
    <p>Northstar Plumbing delivers fast leak detection, trenchless sewer repair, and commercial water heater service across King County.</p>
    <a href="/services">Our Services</a>
    <a href="/pricing">Transparent Pricing</a>
    <a href="/missing-page">Broken Link</a>
    <a href="https://external.example.com/partner">External Partner</a>
    <a href="tel:+12065550191">Call Now</a>
  </main>
</body>
</html>"""
    services = """<!doctype html>
<html lang="en">
<head><title>Plumbing Services | Northstar</title><meta name="description" content="Emergency leak repair, repiping, and water heaters."></head>
<body><main><h1>Plumbing Services</h1><p>Comprehensive residential and commercial pipe repair and drain clearing.</p></main></body>
</html>"""
    pricing = """<!doctype html>
<html lang="en">
<head><title>Flat Rate Pricing | Northstar</title><meta name="description" content="Upfront flat-rate pricing before work begins."></head>
<body><main><h1>Pricing</h1><p>Every diagnostic includes a written flat-rate quote.</p></main></body>
</html>"""
    return {
        "/": (200, sec_headers, home),
        "/services": (200, sec_headers, services),
        "/pricing": (200, sec_headers, pricing),
        "/missing-page": (404, {"Content-Type": "text/plain"}, "Missing"),
    }
