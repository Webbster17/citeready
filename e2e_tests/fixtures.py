"""Opaque-box E2E test harness, deterministic local fixture servers, proxy trap,
Chrome headless runner, and Python 3.9.6 AST boundary verifier for CiteReady.

Strictly standard library only (Python 3.9.6 compatible). Zero imports of
``citeready`` or ``src`` internals.
"""
from __future__ import annotations

import ast
import gzip
import hashlib
import hmac
import html
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
import urllib.error
import urllib.parse
import urllib.request
import zlib


PROJECT_ROOT = Path(__file__).resolve().parent.parent
E2E_DIR = Path(__file__).resolve().parent
CHROME_EXECUTABLE = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
FORBIDDEN_PORTS = frozenset((5 * 1000, 7 * 1000))
DEFAULT_WEBHOOK_SECRET = "whsec_e2e_test_secret_1234567890"

AI_BOTS: Tuple[str, ...] = (
    "OAI-SearchBot",
    "GPTBot",
    "ChatGPT-User",
    "PerplexityBot",
    "Claude-SearchBot",
    "ClaudeBot",
    "Google-Extended",
    "CCBot",
)


def allocate_ephemeral_port(host: str = "127.0.0.1") -> int:
    """Bind an OS-assigned ephemeral port on loopback, rejecting 5000/7000."""
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
            port = int(sock.getsockname()[1])
        if port > 0 and port not in FORBIDDEN_PORTS:
            return port
    raise RuntimeError("Unable to allocate a free ephemeral port outside forbidden range.")


# ---------------------------------------------------------------------------
# Fixture Site Definitions & HTTP Server
# ---------------------------------------------------------------------------

def _optimal_robots(base_url: str) -> str:
    lines = ["User-agent: *", "Allow: /", ""]
    for bot in AI_BOTS:
        lines.extend([f"User-agent: {bot}", "Allow: /", ""])
    lines.append(f"Sitemap: {base_url}/sitemap.xml")
    return "\n".join(lines) + "\n"


def _optimal_llms(base_url: str) -> str:
    return (
        "# ApexCloud Analytics\n\n"
        "> Enterprise AI-ready revenue intelligence & conversion analytics for B2B SaaS teams.\n\n"
        "ApexCloud Analytics helps B2B SaaS companies monitor AI search visibility, technical crawl "
        "health, and conversion attribution across paid and organic acquisition channels.\n\n"
        "## Core Pages\n"
        f"- [Services]({base_url}/services): AI-search visibility, schema automation, and funnel tracking.\n"
        f"- [Pricing]({base_url}/pricing): Transparent monthly plans starting at $99/mo.\n"
        f"- [FAQ]({base_url}/faq): Answers on deployment, security, and integrations.\n"
    )


def _optimal_sitemap(base_url: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{base_url}/</loc></url>\n"
        f"  <url><loc>{base_url}/services</loc></url>\n"
        f"  <url><loc>{base_url}/faq</loc></url>\n"
        f"  <url><loc>{base_url}/pricing</loc></url>\n"
        "</urlset>\n"
    )


def _optimal_html(base_url: str) -> str:
    org_ld = {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": "ApexCloud Analytics",
        "url": base_url,
        "sameAs": ["https://www.linkedin.com/company/apexcloud-analytics"],
        "telephone": "+1-555-010-2000",
        "email": "hello@apexcloud-analytics.test",
    }
    faq_ld = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": "What does ApexCloud Analytics do?",
                "acceptedAnswer": {
                    "@type": "Answer",
                    "text": "ApexCloud Analytics provides server-rendered attribution, technical crawl monitoring, and AI citation analytics for B2B SaaS teams.",
                },
            },
            {
                "@type": "Question",
                "name": "How fast can teams deploy ApexCloud?",
                "acceptedAnswer": {
                    "@type": "Answer",
                    "text": "Teams deploy ApexCloud in under 15 minutes with a single lightweight tag and automated sitemap discovery.",
                },
            },
        ],
    }
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>ApexCloud Analytics | AI-Ready B2B Revenue Intelligence</title>\n"
        '  <meta name="description" content="ApexCloud Analytics helps B2B SaaS teams improve AI search citations, technical SEO health, and paid conversion rates with verified metrics.">\n'
        f'  <link rel="canonical" href="{base_url}/">\n'
        '  <meta property="og:title" content="ApexCloud Analytics">\n'
        '  <meta property="og:description" content="ApexCloud Analytics helps B2B SaaS teams improve AI search citations, technical SEO health, and paid conversion rates with verified metrics.">\n'
        '  <meta property="og:type" content="website">\n'
        f'  <script type="application/ld+json">{json.dumps(org_ld)}</script>\n'
        f'  <script type="application/ld+json">{json.dumps(faq_ld)}</script>\n'
        "</head>\n"
        "<body>\n"
        '  <a href="#main-content" class="skip-link">Skip to main content</a>\n'
        "  <header>\n"
        "    <nav>\n"
        '      <a href="/">Home</a>\n'
        '      <a href="/services">Services</a>\n'
        '      <a href="/pricing">Pricing</a>\n'
        '      <a href="/faq">FAQ</a>\n'
        '      <a href="#book" class="cta">Book Live Demo</a>\n'
        "    </nav>\n"
        "  </header>\n"
        '  <main id="main-content">\n'
        "    <h1>AI-Ready Revenue Intelligence for B2B SaaS Teams</h1>\n"
        "    <p>ApexCloud Analytics helps growth and engineering leaders measure how AI answer engines, search crawlers, and paid traffic convert across every landing page. Our deterministic pipeline audits structured entities, server-rendered answer clarity, security posture, and accessibility baselines in seconds.</p>\n"
        '    <img src="/team.png" alt="ApexCloud Analytics engineering team reviewing conversion metrics">\n'
        "    <section>\n"
        "      <h2>What does ApexCloud Analytics do?</h2>\n"
        "      <p>ApexCloud Analytics unifies technical crawl telemetry, AI bot access policies, schema validation, and conversion pixel verification into a single scored workspace so marketing teams fix leaky funnels before scaling ad spend. Engineering teams receive reproducible diagnostics, canonical link verification, and automated sitemap inspection across staging and production deployments.</p>\n"
        "      <h2>How does ApexCloud improve AI search visibility?</h2>\n"
        "      <p>We verify that search crawlers and generative citation bots can read your robots policy, llms directory, canonical links, and verified JSON-LD entities directly from server-rendered HTML without waiting on client scripts. Revenue operations teams use these structured benchmarks to eliminate silent crawl traps, keep product pricing answers extractable, and maintain consistent brand attribution across major conversational search assistants.</p>\n"
        "      <h3>Key Capabilities</h3>\n"
        "      <ul>\n"
        "        <li>Deterministic AI-bot robots.txt and llms.txt verification across live-search and training crawlers</li>\n"
        "        <li>Server-rendered FAQ answer capsules and Schema.org JSON-LD entity validation</li>\n"
        "        <li>Conversion tracking verification for GA4, GTM, and Meta Pixel attribution pipelines</li>\n"
        "        <li>Automated security header checks covering HSTS, Content Security Policy, and framing rules</li>\n"
        "        <li>Technical accessibility triage covering image alt text, document language, and form labels</li>\n"
        "      </ul>\n"
        "      <h2>Why do B2B growth teams standardize on server-rendered readiness?</h2>\n"
        "      <p>Modern buyers research software categories through conversational assistants before ever clicking an organic result or paid search advertisement. When critical product documentation, implementation timelines, and transparent pricing tables are trapped inside unrendered client bundles or blocked by overly restrictive crawler directives, qualified prospects never see accurate citations. ApexCloud Analytics surfaces every technical blocker clearly and pairs prioritized remediation steps with copy-ready configuration templates.</p>\n"
        "    </section>\n"
        '    <section id="book">\n'
        "      <h2>Schedule a Readiness Walkthrough</h2>\n"
        '      <p>Call us at <a href="tel:+15550102000">+1-555-010-2000</a> or email <a href="mailto:hello@apexcloud-analytics.test">hello@apexcloud-analytics.test</a>.</p>\n'
        '      <form action="/lead" method="post">\n'
        '        <label for="work-email">Work Email</label>\n'
        '        <input id="work-email" name="email" type="email" required>\n'
        '        <button type="submit">Request Demo</button>\n'
        "      </form>\n"
        "    </section>\n"
        "  </main>\n"
        '  <script async src="https://www.googletagmanager.com/gtag/js?id=G-ABC1234567"></script>\n'
        "  <script>\n"
        "    window.dataLayer = window.dataLayer || [];\n"
        "    function gtag(){dataLayer.push(arguments);}\n"
        "    gtag('config', 'G-ABC1234567');\n"
        "    // GTM-XYZ1234\n"
        "    if (typeof fbq === 'function') { fbq('init', '1234567890'); }\n"
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )


def _law_firm_html(base_url: str) -> str:
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>Harborview Law Group</title>\n"
        "</head>\n"
        "<body>\n"
        "  <header>\n"
        '    <a href="/">Home</a>\n'
        '    <a href="/practice-areas">Practice Areas</a>\n'
        '    <a href="/attorneys">Attorneys</a>\n'
        "  </header>\n"
        '  <div class="hero">\n'
        "    <h1>Harborview Injury &amp; Family Law LLP</h1>\n"
        "    <p>Trusted trial attorneys serving Harborview families and injured workers for over twenty years.</p>\n"
        '    <img src="/attorneys.jpg">\n'
        '    <a href="/contact">Learn More</a>\n'
        '    <p>Phone: <a href="tel:+15550194422">+1-555-019-4422</a> | Email: <a href="mailto:intake@harborviewlaw.test">intake@harborviewlaw.test</a></p>\n'
        "  </div>\n"
        '  <script async src="https://www.googletagmanager.com/gtag/js?id=G-LAW9988776"></script>\n'
        "  <script>\n"
        "    // GTM-LAW1234\n"
        "    // connect.facebook.net/en_US/fbevents.js fbq('init', '9988776655');\n"
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )


def _medspa_html(base_url: str) -> str:
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>Lumina MedSpa &amp; Aesthetic Clinic</title>\n"
        f'  <link rel="canonical" href="{base_url}/">\n'
        "</head>\n"
        "<body>\n"
        "  <main>\n"
        "    <h1>Lumina MedSpa &amp; Laser Aesthetics</h1>\n"
        "    <p>Medical-grade skin rejuvenation, injectables, and laser treatments in Austin.</p>\n"
        '    <img src="/clinic.jpg" alt="Lumina MedSpa treatment suite">\n'
        '    <img src="/laser.jpg">\n'
        '    <a href="/treatments">Treatments</a>\n'
        '    <a href="tel:+15125550188">Call (512) 555-0188</a>\n'
        '    <a href="mailto:concierge@luminamedspa.test">concierge@luminamedspa.test</a>\n'
        "  </main>\n"
        '  <script>gtag("config", "G-MEDSPA1234");</script>\n'
        "</body>\n"
        "</html>\n"
    )


def _plumbing_html(base_url: str) -> str:
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>Apex Plumbing &amp; Emergency HVAC</title>\n"
        "</head>\n"
        "<body>\n"
        "  <div>\n"
        "    <h1>24/7 Emergency Plumbing &amp; Drain Repair</h1>\n"
        "    <p>Licensed residential and commercial plumbers with same-day dispatch.</p>\n"
        '    <a href="/services">Services</a>\n'
        '    <a href="tel:+15550137788">Call Dispatch</a>\n'
        "  </div>\n"
        "</body>\n"
        "</html>\n"
    )


def _wcag_broken_html(base_url: str) -> str:
    return (
        "<!DOCTYPE html>\n"
        "<html>\n"
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1, user-scalable=no, maximum-scale=1">\n'
        "  <title>Broken Accessibility Demo</title>\n"
        "</head>\n"
        "<body>\n"
        "  <div>\n"
        "    <h1>Main Heading</h1>\n"
        "    <h4>Skipped Heading Level</h4>\n"
        '    <img src="/banner.jpg">\n'
        '    <img src="/badge.jpg">\n'
        '    <form action="/submit">\n'
        '      <input type="text" name="full_name">\n'
        '      <select name="topic"><option>General</option></select>\n'
        '      <textarea name="notes"></textarea>\n'
        "      <button></button>\n"
        "    </form>\n"
        '    <a href="/go"></a>\n'
        "  </div>\n"
        "</body>\n"
        "</html>\n"
    )


def _spa_empty_html(base_url: str) -> str:
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>SPA App</title>\n"
        "</head>\n"
        "<body>\n"
        '  <div id="root"></div>\n'
        '  <script defer src="/assets/bundle.js"></script>\n'
        "  <noscript>Please enable JavaScript to view this application.</noscript>\n"
        "</body>\n"
        "</html>\n"
    )


def _security_headers() -> Dict[str, str]:
    return {
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
        "Content-Security-Policy": "default-src 'self'",
        "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff",
    }


RouteSpec = Tuple[int, Dict[str, str], bytes, float]
RouteResolver = Callable[[str, str], RouteSpec]


def _text_spec(
    status: int,
    text: str,
    content_type: str = "text/html; charset=utf-8",
    headers: Optional[Dict[str, str]] = None,
    delay_s: float = 0.0,
) -> RouteSpec:
    hdrs = {"Content-Type": content_type}
    if headers:
        hdrs.update(headers)
    return (status, hdrs, text.encode("utf-8"), delay_s)


def _bytes_spec(
    status: int,
    body: bytes,
    content_type: str = "text/html; charset=utf-8",
    headers: Optional[Dict[str, str]] = None,
    delay_s: float = 0.0,
) -> RouteSpec:
    hdrs = {"Content-Type": content_type}
    if headers:
        hdrs.update(headers)
    return (status, hdrs, body, delay_s)


def _build_profile_resolver(profile: str) -> RouteResolver:
    def resolve(path: str, base_url: str) -> RouteSpec:
        clean_path = path.split("?", 1)[0] or "/"

        if profile == "optimal_site":
            if clean_path == "/robots.txt":
                return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
            if clean_path in ("/llms.txt", "/llms-full.txt"):
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean_path == "/sitemap.xml":
                return _text_spec(200, _optimal_sitemap(base_url), "application/xml; charset=utf-8")
            if clean_path == "/xss-title":
                html = _optimal_html(base_url).replace(
                    "<title>ApexCloud Analytics | AI-Ready B2B Revenue Intelligence</title>",
                    "<title>Evil </script><script>alert(1)</script> Co</title>",
                )
                return _text_spec(200, html, headers=_security_headers())
            if clean_path == "/unicode-title":
                html = _optimal_html(base_url).replace(
                    "<title>ApexCloud Analytics | AI-Ready B2B Revenue Intelligence</title>",
                    "<title>Café København — ÆØÅ</title>",
                )
                return _text_spec(200, html, headers=_security_headers())
            if clean_path in ("/", "/services", "/faq", "/pricing"):
                return _text_spec(200, _optimal_html(base_url), headers=_security_headers())
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        if profile == "law_firm_smb_site":
            if clean_path == "/robots.txt":
                robots = (
                    "User-agent: GPTBot\nDisallow: /\n\n"
                    "User-agent: ClaudeBot\nDisallow: /\n\n"
                    "User-agent: CCBot\nDisallow: /\n"
                )
                return _text_spec(200, robots, "text/plain; charset=utf-8")
            if clean_path in ("/llms.txt", "/sitemap.xml"):
                return _text_spec(404, "Not Found", "text/plain; charset=utf-8")
            if clean_path in ("/", "/practice-areas", "/attorneys", "/contact"):
                return _text_spec(200, _law_firm_html(base_url))
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        if profile == "medspa_smb_site":
            if clean_path == "/robots.txt":
                robots = "User-agent: OAI-SearchBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
                return _text_spec(200, robots, "text/plain; charset=utf-8")
            if clean_path in ("/llms.txt", "/sitemap.xml"):
                return _text_spec(404, "Not Found", "text/plain; charset=utf-8")
            if clean_path in ("/", "/treatments"):
                return _text_spec(200, _medspa_html(base_url))
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        if profile == "plumbing_smb_site":
            if clean_path == "/robots.txt":
                return _text_spec(200, "User-agent: *\nAllow: /\n", "text/plain; charset=utf-8")
            if clean_path in ("/llms.txt", "/sitemap.xml"):
                return _text_spec(404, "Not Found", "text/plain; charset=utf-8")
            if clean_path in ("/", "/services"):
                return _text_spec(200, _plumbing_html(base_url))
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        if profile == "waf_403_site":
            body = (
                "<!DOCTYPE html><html><head><title>Attention Required! | Cloudflare</title></head>"
                "<body><h1>Sorry, you have been blocked</h1>"
                "<p>You are unable to access this site. Cloudflare Ray ID: 8a1b2c3d4e5f</p></body></html>"
            )
            return _text_spec(
                403,
                body,
                headers={"Server": "cloudflare", "cf-mitigated": "challenge"},
            )

        if profile == "waf_429_site":
            body = (
                "<!DOCTYPE html><html><head><title>429 Too Many Requests</title></head>"
                "<body><h1>Rate limit exceeded</h1><p>Please retry later.</p></body></html>"
            )
            return _text_spec(429, body, headers={"Retry-After": "60"})

        if profile == "waf_503_site":
            body = (
                "<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
                "<body><h1>Checking your browser before accessing the site.</h1>"
                "<p>DDoS protection</p></body></html>"
            )
            return _text_spec(503, body, headers={"Server": "cloudflare", "Retry-After": "5"})

        if profile == "spa_empty_site":
            if clean_path == "/robots.txt":
                return _text_spec(200, "User-agent: *\nAllow: /\n", "text/plain; charset=utf-8")
            if clean_path == "/llms.txt":
                return _text_spec(404, "Not Found", "text/plain; charset=utf-8")
            if clean_path == "/assets/bundle.js":
                return _text_spec(200, "console.log('spa');", "application/javascript; charset=utf-8")
            return _text_spec(200, _spa_empty_html(base_url))

        if profile == "redirect_site":
            if clean_path in ("/", "/start"):
                return _text_spec(301, "", "text/plain; charset=utf-8", headers={"Location": "/v2/landing"})
            if clean_path in ("/v2/landing", "/step2"):
                return _text_spec(
                    302,
                    "",
                    "text/plain; charset=utf-8",
                    headers={"Location": f"{base_url}/final"},
                )
            if clean_path == "/final":
                html = _optimal_html(base_url).replace(
                    f'<link rel="canonical" href="{base_url}/">',
                    f'<link rel="canonical" href="{base_url}/final">',
                ).replace(
                    "<title>ApexCloud Analytics | AI-Ready B2B Revenue Intelligence</title>",
                    "<title>Final Destination — ApexCloud Analytics</title>",
                ).replace(
                    "<h1>AI-Ready Revenue Intelligence for B2B SaaS Teams</h1>",
                    "<h1>Final Destination</h1>",
                )
                return _text_spec(200, html, headers=_security_headers())
            if clean_path == "/loop":
                return _text_spec(302, "", "text/plain; charset=utf-8", headers={"Location": "/loop"})
            if clean_path == "/loop-a":
                return _text_spec(302, "", "text/plain; charset=utf-8", headers={"Location": "/loop-b"})
            if clean_path == "/loop-b":
                return _text_spec(302, "", "text/plain; charset=utf-8", headers={"Location": "/loop-a"})
            if clean_path.startswith("/hop/"):
                try:
                    hop_n = int(clean_path.rsplit("/", 1)[-1])
                except ValueError:
                    return _text_spec(404, "Not Found", "text/plain; charset=utf-8")
                if hop_n < 12:
                    return _text_spec(
                        302,
                        "",
                        "text/plain; charset=utf-8",
                        headers={"Location": f"/hop/{hop_n + 1}"},
                    )
                return _text_spec(200, _optimal_html(base_url), headers=_security_headers())
            if clean_path == "/redir-file":
                return _text_spec(
                    302,
                    "",
                    "text/plain; charset=utf-8",
                    headers={"Location": "file:///etc/passwd"},
                )
            if clean_path == "/robots.txt":
                return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
            if clean_path == "/llms.txt":
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean_path == "/sitemap.xml":
                return _text_spec(200, _optimal_sitemap(base_url), "application/xml; charset=utf-8")
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        if profile == "wcag_broken_site":
            if clean_path == "/robots.txt":
                return _text_spec(200, "User-agent: *\nAllow: /\n", "text/plain; charset=utf-8")
            return _text_spec(200, _wcag_broken_html(base_url))

        if profile == "compressed_site":
            if clean_path == "/robots.txt":
                return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
            if clean_path == "/llms.txt":
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean_path == "/sitemap.xml":
                return _text_spec(200, _optimal_sitemap(base_url), "application/xml; charset=utf-8")
            html = _optimal_html(base_url).replace(
                "<title>ApexCloud Analytics | AI-Ready B2B Revenue Intelligence</title>",
                "<title>Compressed Site</title>",
            ).replace(
                "<h1>AI-Ready Revenue Intelligence for B2B SaaS Teams</h1>",
                "<h1>Compressed Hero</h1>",
            )
            raw = html.encode("utf-8")
            if clean_path == "/deflate":
                return _bytes_spec(
                    200,
                    zlib.compress(raw),
                    headers={"Content-Encoding": "deflate", **_security_headers()},
                )
            return _bytes_spec(
                200,
                gzip.compress(raw),
                headers={"Content-Encoding": "gzip", **_security_headers()},
            )

        if profile == "latin1_site":
            if clean_path == "/robots.txt":
                return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
            if clean_path == "/llms.txt":
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean_path == "/sitemap.xml":
                return _text_spec(200, _optimal_sitemap(base_url), "application/xml; charset=utf-8")
            latin1_html = (
                "<!DOCTYPE html>\n"
                '<html lang="fr">\n'
                "<head>\n"
                '  <meta charset="iso-8859-1">\n'
                '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
                "  <title>Café København Boulangerie</title>\n"
                '  <meta name="description" content="Artisan Café pastries and coffee roasted daily.">\n'
                f'  <link rel="canonical" href="{base_url}/">\n'
                "</head>\n"
                "<body>\n"
                "  <main>\n"
                "    <h1>Café København</h1>\n"
                "    <p>Freshly baked croissants and espresso every morning at Café København.</p>\n"
                "  </main>\n"
                "</body>\n"
                "</html>\n"
            ).encode("iso-8859-1", errors="replace")
            return _bytes_spec(
                200,
                latin1_html,
                content_type="text/html; charset=iso-8859-1",
            )

        if profile == "slow_site":
            if clean_path == "/robots.txt":
                return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
            if clean_path == "/llms.txt":
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean_path == "/sitemap.xml":
                return _text_spec(200, _optimal_sitemap(base_url), "application/xml; charset=utf-8")
            if clean_path == "/slow-2500ms":
                return _text_spec(200, _optimal_html(base_url), delay_s=2.5)
            return _text_spec(200, _optimal_html(base_url), delay_s=0.18)

        if profile == "noindex_site":
            if clean_path == "/robots.txt":
                return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
            if clean_path == "/llms.txt":
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean_path == "/sitemap.xml":
                return _text_spec(200, _optimal_sitemap(base_url), "application/xml; charset=utf-8")
            if clean_path == "/x-robots":
                html = _optimal_html(base_url).replace(
                    f'<link rel="canonical" href="{base_url}/">',
                    f'<link rel="canonical" href="{base_url}/x-robots">',
                )
                return _text_spec(
                    200,
                    html,
                    headers={**_security_headers(), "X-Robots-Tag": "noindex"},
                )
            html = _optimal_html(base_url).replace(
                "<head>\n",
                '<head>\n  <meta name="robots" content="noindex, nofollow">\n',
            )
            return _text_spec(200, html, headers=_security_headers())

        if profile == "xss_title_site":
            if clean_path == "/robots.txt":
                return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
            if clean_path == "/llms.txt":
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean_path == "/sitemap.xml":
                return _text_spec(200, _optimal_sitemap(base_url), "application/xml; charset=utf-8")
            html = _optimal_html(base_url).replace(
                "<title>ApexCloud Analytics | AI-Ready B2B Revenue Intelligence</title>",
                "<title>Evil </script><script>alert(1)</script> Co</title>",
            )
            return _text_spec(200, html, headers=_security_headers())

        if profile == "unicode_title_site":
            if clean_path == "/robots.txt":
                return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
            if clean_path == "/llms.txt":
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean_path == "/sitemap.xml":
                return _text_spec(200, _optimal_sitemap(base_url), "application/xml; charset=utf-8")
            html = _optimal_html(base_url).replace(
                "<title>ApexCloud Analytics | AI-Ready B2B Revenue Intelligence</title>",
                "<title>Café København — ÆØÅ</title>",
            )
            return _text_spec(200, html, headers=_security_headers())

        raise ValueError(f"Unknown fixture profile: {profile!r}")

    return resolve


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class FixtureSite:
    """Ephemeral ``127.0.0.1:0`` target website for opaque-box E2E tests."""

    def __init__(
        self,
        profile: str = "optimal_site",
        *,
        routes: Optional[Dict[str, RouteSpec]] = None,
        resolver: Optional[RouteResolver] = None,
    ) -> None:
        self.profile = profile
        self._routes = dict(routes) if routes is not None else None
        self._resolver = resolver or (None if self._routes is not None else _build_profile_resolver(profile))
        self._lock = threading.Lock()
        self._request_log: List[Tuple[str, str]] = []
        self._server: Optional[_ReusableThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port: int = 0
        self.base_url: str = ""

    @property
    def request_log(self) -> List[Tuple[str, str]]:
        with self._lock:
            return list(self._request_log)

    def clear_requests(self) -> None:
        with self._lock:
            self._request_log.clear()

    def url(self, path: str = "/") -> str:
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base_url}{path}"

    def _resolve_route(self, path: str) -> RouteSpec:
        clean_path = path.split("?", 1)[0] or "/"
        if clean_path == "/favicon.ico":
            return (204, {}, b"", 0.0)
        if self._routes is not None:
            if path in self._routes:
                return self._routes[path]
            if clean_path in self._routes:
                return self._routes[clean_path]
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")
        assert self._resolver is not None
        return self._resolver(path, self.base_url)

    def start(self) -> "FixtureSite":
        if self._server is not None:
            return self
        site = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _handle(self, method: str) -> None:
                with site._lock:
                    site._request_log.append((method, self.path))
                status, headers, body, delay_s = site._resolve_route(self.path)
                if delay_s > 0:
                    time.sleep(delay_s)
                try:
                    self.send_response(status)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if method != "HEAD" and body:
                        self.wfile.write(body)
                except BrokenPipeError:
                    pass

            def do_GET(self) -> None:
                self._handle("GET")

            def do_HEAD(self) -> None:
                self._handle("HEAD")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(length)
                self._handle("POST")

        # Bind 127.0.0.1:0; retry if OS ever assigns a forbidden port.
        for _ in range(10):
            srv = _ReusableThreadingHTTPServer(("127.0.0.1", 0), Handler)
            assigned_port = int(srv.server_address[1])
            if assigned_port in FORBIDDEN_PORTS:
                srv.server_close()
                continue
            self._server = srv
            self.port = assigned_port
            self.base_url = f"http://127.0.0.1:{assigned_port}"
            break
        if self._server is None:
            raise RuntimeError("Could not bind FixtureSite outside forbidden ports.")

        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name=f"FixtureSite-{self.profile}-{self.port}",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self) -> "FixtureSite":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


ALL_DEFAULT_PROFILES: Tuple[str, ...] = (
    "optimal_site",
    "law_firm_smb_site",
    "medspa_smb_site",
    "plumbing_smb_site",
    "waf_403_site",
    "waf_429_site",
    "waf_503_site",
    "spa_empty_site",
    "redirect_site",
    "wcag_broken_site",
    "compressed_site",
    "latin1_site",
    "slow_site",
    "noindex_site",
    "xss_title_site",
    "unicode_title_site",
)


class FixtureCluster:
    """Manages multiple named ``FixtureSite`` instances in one context."""

    def __init__(self, profiles: Optional[Sequence[str]] = None) -> None:
        selected = list(profiles) if profiles is not None else list(ALL_DEFAULT_PROFILES)
        self.sites: Dict[str, FixtureSite] = {name: FixtureSite(name) for name in selected}

    def start(self) -> "FixtureCluster":
        try:
            for site in self.sites.values():
                site.start()
        except Exception:
            self.stop()
            raise
        return self

    def stop(self) -> None:
        for site in self.sites.values():
            site.stop()

    def __getitem__(self, name: str) -> FixtureSite:
        return self.sites[name]

    def get(self, name: str) -> Optional[FixtureSite]:
        return self.sites.get(name)

    def __enter__(self) -> "FixtureCluster":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def make_custom_site(
    routes: Optional[Dict[str, RouteSpec]] = None,
    *,
    resolver: Optional[RouteResolver] = None,
    name: str = "custom",
) -> FixtureSite:
    """Helper for bespoke boundary fixture origins."""
    return FixtureSite(profile=name, routes=routes, resolver=resolver)


# ---------------------------------------------------------------------------
# Network Trap Proxy (Offline Isolation Verification)
# ---------------------------------------------------------------------------

class NetworkTrapProxy:
    """Local HTTP/HTTPS proxy on ``127.0.0.1:0`` that traps unexpected outbound calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.recorded_requests: List[Tuple[str, str]] = []
        self._server: Optional[_ReusableThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port: int = 0
        self.proxy_url: str = ""

    def clear(self) -> None:
        with self._lock:
            self.recorded_requests.clear()

    def env_overlay(self) -> Dict[str, str]:
        return {
            "HTTP_PROXY": self.proxy_url,
            "HTTPS_PROXY": self.proxy_url,
            "http_proxy": self.proxy_url,
            "https_proxy": self.proxy_url,
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }

    def assert_no_external_calls(self) -> None:
        with self._lock:
            hits = list(self.recorded_requests)
        if hits:
            raise AssertionError(f"Unexpected outbound external network calls captured: {hits}")

    def start(self) -> "NetworkTrapProxy":
        if self._server is not None:
            return self
        trap = self

        class ProxyHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _trap(self, method: str) -> None:
                with trap._lock:
                    trap.recorded_requests.append((method, self.path))
                body = b'{"error": "NetworkTrapProxy blocked outbound external call"}'
                try:
                    self.send_response(502)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if method != "HEAD":
                        self.wfile.write(body)
                except BrokenPipeError:
                    pass

            def do_CONNECT(self) -> None:
                self._trap("CONNECT")

            def do_GET(self) -> None:
                self._trap("GET")

            def do_HEAD(self) -> None:
                self._trap("HEAD")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(length)
                self._trap("POST")

            def do_PUT(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(length)
                self._trap("PUT")

            def do_PATCH(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(length)
                self._trap("PATCH")

            def do_DELETE(self) -> None:
                self._trap("DELETE")

            def do_OPTIONS(self) -> None:
                self._trap("OPTIONS")

        for _ in range(10):
            srv = _ReusableThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
            assigned = int(srv.server_address[1])
            if assigned in FORBIDDEN_PORTS:
                srv.server_close()
                continue
            self._server = srv
            self.port = assigned
            self.proxy_url = f"http://127.0.0.1:{assigned}"
            break
        if self._server is None:
            raise RuntimeError("Failed to bind NetworkTrapProxy.")

        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name=f"NetworkTrapProxy-{self.port}",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self) -> "NetworkTrapProxy":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


# ---------------------------------------------------------------------------
# Independent Stripe Webhook HMAC-SHA256 Signer
# ---------------------------------------------------------------------------

def sign_stripe_webhook(
    payload_bytes: bytes,
    secret: str,
    timestamp: Optional[int] = None,
) -> str:
    """Compute Stripe ``t=<ts>,v1=<hex>`` signature over exact raw payload bytes."""
    if not isinstance(payload_bytes, (bytes, bytearray)):
        raise TypeError("payload_bytes must be bytes")
    ts = int(time.time()) if timestamp is None else int(timestamp)
    signed_msg = f"{ts}.".encode("utf-8") + bytes(payload_bytes)
    digest = hmac.new(secret.encode("utf-8"), signed_msg, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


# ---------------------------------------------------------------------------
# Resilient HTTP & CLI Helpers (Opaque-Box)
# ---------------------------------------------------------------------------

class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Optional[urllib.request.Request]:
        return None


def http_request(
    url: str,
    *,
    method: str = "GET",
    body: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 15.0,
    follow_redirects: bool = True,
) -> Tuple[int, Dict[str, str], bytes, str]:
    """Perform an HTTP request returning ``(status, lower_headers, body_bytes, final_url)``."""
    req = urllib.request.Request(url=url, data=body, method=method.upper())
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)

    opener = (
        urllib.request.build_opener()
        if follow_redirects
        else urllib.request.build_opener(_NoRedirectHandler())
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp_headers, raw, str(resp.geturl())
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp is not None else b""
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return int(exc.code), resp_headers, raw, str(exc.geturl() or url)


def http_json(
    url: str,
    *,
    method: str = "GET",
    payload: Optional[Any] = None,
    raw_body: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 15.0,
) -> Tuple[int, Dict[str, str], Any]:
    """Perform an HTTP JSON request returning ``(status, lower_headers, parsed_json_or_text)``."""
    req_headers: Dict[str, str] = {"Accept": "application/json"}
    body_bytes: Optional[bytes] = raw_body
    if payload is not None:
        body_bytes = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    elif raw_body is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)

    status, resp_headers, raw, _ = http_request(
        url,
        method=method,
        body=body_bytes,
        headers=req_headers,
        timeout=timeout,
    )
    text = raw.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError:
        parsed = text
    return status, resp_headers, parsed


def build_isolated_env(
    *,
    db_path: Optional[str] = None,
    env_overrides: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Construct clean subprocess environment for CiteReady CLI/server runs."""
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["STRIPE_SECRET_KEY"] = ""
    env["STRIPE_WEBHOOK_SECRET"] = DEFAULT_WEBHOOK_SECRET
    env["GEMINI_API_KEY"] = ""
    env["ALLOW_PRIVATE_NETWORKS"] = "1"
    env["CITEREADY_REQUIRE_ENTITLEMENT"] = "0"
    src_path = str(PROJECT_ROOT / "src")
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing_pp}" if existing_pp else src_path
    if db_path is not None:
        env["CITEREADY_DB_PATH"] = db_path
    if env_overrides:
        env.update(env_overrides)
    return env


def run_cli(
    args: Sequence[str],
    *,
    db_path: Optional[str] = None,
    env_overrides: Optional[Dict[str, str]] = None,
    timeout: float = 30.0,
    cwd: Optional[Path] = None,
) -> subprocess.CompletedProcess:
    """Execute ``python3 -m citeready <args>`` via subprocess."""
    env = build_isolated_env(db_path=db_path, env_overrides=env_overrides)
    cmd = [sys.executable, "-m", "citeready", *list(args)]
    return subprocess.run(
        cmd,
        cwd=str(cwd or PROJECT_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# Subprocess CiteReady HTTP Server Lifecycle Manager
# ---------------------------------------------------------------------------

class CiteReadyServer:
    """Starts ``python3 -m citeready serve`` on an ephemeral port with isolated SQLite DB."""

    def __init__(
        self,
        *,
        db_path: Optional[str] = None,
        env_overrides: Optional[Dict[str, str]] = None,
        require_entitlement: bool = False,
        allow_private_networks: bool = True,
        startup_timeout_s: float = 12.0,
    ) -> None:
        self._tmp_dir: Optional[tempfile.TemporaryDirectory] = None
        if db_path is None:
            self._tmp_dir = tempfile.TemporaryDirectory(prefix="citeready_e2e_db_")
            self.db_path = str(Path(self._tmp_dir.name) / "citeready.db")
        else:
            self.db_path = db_path
        self.env_overrides = dict(env_overrides or {})
        self.require_entitlement = require_entitlement
        self.allow_private_networks = allow_private_networks
        self.startup_timeout_s = startup_timeout_s
        self.port: int = 0
        self.base_url: str = ""
        self._proc: Optional[subprocess.Popen] = None

    def url(self, path: str = "/") -> str:
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base_url}{path}"

    def start(self) -> "CiteReadyServer":
        if self._proc is not None:
            return self
        self.port = allocate_ephemeral_port("127.0.0.1")
        if self.port in FORBIDDEN_PORTS:
            raise AssertionError(f"Refusing forbidden port {self.port}")
        self.base_url = f"http://127.0.0.1:{self.port}"

        overrides = {
            "HOST": "127.0.0.1",
            "PORT": str(self.port),
            "APP_BASE_URL": self.base_url,
            "ALLOW_PRIVATE_NETWORKS": "1" if self.allow_private_networks else "0",
            "CITEREADY_REQUIRE_ENTITLEMENT": "1" if self.require_entitlement else "0",
        }
        overrides.update(self.env_overrides)
        env = build_isolated_env(db_path=self.db_path, env_overrides=overrides)

        self._proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "citeready",
                "serve",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
            ],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            close_fds=True,
        )

        deadline = time.monotonic() + self.startup_timeout_s
        last_err: Optional[str] = None
        while time.monotonic() < deadline:
            rc = self._proc.poll()
            if rc is not None:
                out, err = self._proc.communicate(timeout=2)
                self._cleanup_temp()
                raise RuntimeError(
                    f"citeready serve exited prematurely (rc={rc}).\nSTDOUT:\n{out}\nSTDERR:\n{err}"
                )
            try:
                status, _, data = http_json(self.url("/api/health"), timeout=1.0)
                if status == 200 and isinstance(data, dict):
                    return self
                last_err = f"status={status} body={data!r}"
            except Exception as exc:
                last_err = str(exc)
            time.sleep(0.1)

        self.stop()
        raise RuntimeError(
            f"citeready serve failed to become healthy within {self.startup_timeout_s}s: {last_err}"
        )

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3.0)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        self._cleanup_temp()

    def _cleanup_temp(self) -> None:
        if self._tmp_dir is not None:
            try:
                self._tmp_dir.cleanup()
            except Exception:
                pass
            self._tmp_dir = None

    def __enter__(self) -> "CiteReadyServer":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


# ---------------------------------------------------------------------------
# Headless Google Chrome DOM Runner (macOS Chrome 148+)
# ---------------------------------------------------------------------------

def run_headless_chrome_dom(url: str, timeout_s: float = 20.0) -> str:
    """Launch headless Chrome with isolated user-data-dir and return dumped DOM HTML."""
    if not CHROME_EXECUTABLE.exists():
        raise FileNotFoundError(f"Google Chrome binary not found at {CHROME_EXECUTABLE}")

    tmp_dir = tempfile.mkdtemp(prefix="citeready_chrome_e2e_")
    cmd = [
        str(CHROME_EXECUTABLE),
        "--headless",
        "--disable-gpu",
        f"--user-data-dir={tmp_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--no-pings",
        "--disable-extensions",
        "--virtual-time-budget=1500",
        "--dump-dom",
        url,
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        close_fds=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)
        raise TimeoutError(f"Headless Chrome timed out loading {url}") from exc
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    if proc.returncode != 0:
        raise RuntimeError(
            f"Headless Chrome failed (rc={proc.returncode}) for {url}.\nSTDERR:\n{stderr}"
        )
    return stdout


# ---------------------------------------------------------------------------
# Python 3.9.6 Opaque-Box AST Validator
# ---------------------------------------------------------------------------

def _is_stdlib_or_sibling_module(mod_name: str, sibling_names: Iterable[str]) -> Tuple[bool, str]:
    top_mod = mod_name.split(".", 1)[0]
    if top_mod in ("citeready", "src"):
        return False, f"forbidden internal import {mod_name!r}"
    if top_mod in sibling_names or top_mod == "e2e_tests":
        return True, "sibling"
    if top_mod in sys.builtin_module_names:
        return True, "builtin"

    spec = importlib.util.find_spec(top_mod)
    if spec is None:
        return False, f"unresolvable module {mod_name!r}"
    origin = spec.origin or ""
    if origin in ("built-in", "frozen"):
        return True, origin

    paths = sysconfig.get_paths()
    stdlib_roots = [
        os.path.realpath(p)
        for p in (paths.get("stdlib"), paths.get("platstdlib"))
        if p
    ]
    resolved_origin = os.path.realpath(origin)
    if (
        any(resolved_origin.startswith(root + os.sep) or resolved_origin == root for root in stdlib_roots)
        and "site-packages" not in resolved_origin
        and "dist-packages" not in resolved_origin
    ):
        return True, resolved_origin
    return False, f"non-stdlib module {mod_name!r} at {resolved_origin!r}"


def _is_sys_path_expr(expr: ast.AST) -> bool:
    return (
        isinstance(expr, ast.Attribute)
        and expr.attr == "path"
        and isinstance(expr.value, ast.Name)
        and expr.value.id == "sys"
    )


def verify_opaque_box_ast(e2e_dir: Optional[Path] = None) -> List[str]:
    """Validate all Python files in ``e2e_dir`` enforce opaque-box & stdlib-only rules.

    Returns a list of violation strings (empty list means compliant).
    """
    target_dir = Path(e2e_dir or E2E_DIR)
    py_files = sorted(target_dir.rglob("*.py"))
    sibling_names = {p.stem for p in py_files if p.stem != "__init__"}
    violations: List[str] = []

    for py_file in py_files:
        rel_name = str(py_file.relative_to(target_dir))
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))

        # Track simple variable assignments of forbidden integer ports / strings
        forbidden_int_vars: Dict[str, int] = {}
        forbidden_addr_vars: Dict[str, int] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                tname = node.targets[0].id
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, int) and node.value.value in FORBIDDEN_PORTS:
                    forbidden_int_vars[tname] = node.value.value
                elif isinstance(node.value, ast.Tuple) and len(node.value.elts) == 2:
                    p_elt = node.value.elts[1]
                    if isinstance(p_elt, ast.Constant) and isinstance(p_elt.value, int) and p_elt.value in FORBIDDEN_PORTS:
                        forbidden_addr_vars[tname] = p_elt.value
                    elif isinstance(p_elt, ast.Name) and p_elt.id in forbidden_int_vars:
                        forbidden_addr_vars[tname] = forbidden_int_vars[p_elt.id]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                tname = node.target.id
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, int) and node.value.value in FORBIDDEN_PORTS:
                    forbidden_int_vars[tname] = node.value.value

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    ok, reason = _is_stdlib_or_sibling_module(alias.name, sibling_names)
                    if not ok:
                        violations.append(f"{rel_name}:{node.lineno}: {reason}")
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    if node.module and any(part in ("citeready", "src") for part in node.module.split(".")):
                        violations.append(
                            f"{rel_name}:{node.lineno}: forbidden relative import {node.module!r}"
                        )
                    for alias in node.names:
                        if alias.name.split(".")[0] in ("citeready", "src"):
                            violations.append(
                                f"{rel_name}:{node.lineno}: forbidden relative import {alias.name!r}"
                            )
                    continue
                if node.module:
                    ok, reason = _is_stdlib_or_sibling_module(node.module, sibling_names)
                    if not ok:
                        violations.append(f"{rel_name}:{node.lineno}: {reason}")
            elif isinstance(node, ast.AugAssign) and _is_sys_path_expr(node.target):
                violations.append(f"{rel_name}:{node.lineno}: forbidden sys.path mutation")
            elif isinstance(node, ast.Assign) and any(_is_sys_path_expr(t) for t in node.targets):
                violations.append(f"{rel_name}:{node.lineno}: forbidden sys.path assignment")
            elif isinstance(node, ast.Call):
                # Detect any sys.path.insert / append / extend regardless of argument AST node type
                if isinstance(node.func, ast.Attribute) and node.func.attr in ("insert", "append", "extend"):
                    if _is_sys_path_expr(node.func.value):
                        violations.append(
                            f"{rel_name}:{node.lineno}: forbidden sys.path.{node.func.attr} mutation"
                        )
                # Detect dynamic import calls: importlib.import_module(...) / __import__(...)
                is_dyn_import = (
                    (isinstance(node.func, ast.Attribute) and node.func.attr == "import_module")
                    or (isinstance(node.func, ast.Name) and node.func.id in ("import_module", "__import__"))
                )
                if is_dyn_import:
                    mod_arg = node.args[0] if node.args else None
                    if mod_arg is None:
                        for kw in node.keywords:
                            if kw.arg == "name":
                                mod_arg = kw.value
                                break
                    if isinstance(mod_arg, ast.Constant) and isinstance(mod_arg.value, str):
                        ok, reason = _is_stdlib_or_sibling_module(mod_arg.value, sibling_names)
                        if not ok:
                            violations.append(f"{rel_name}:{node.lineno}: dynamic import {reason}")
                    else:
                        violations.append(
                            f"{rel_name}:{node.lineno}: forbidden dynamic import call with non-constant target"
                        )
                # Detect .bind(...) with forbidden port (literal, variable, or addr variable)
                if isinstance(node.func, ast.Attribute) and node.func.attr == "bind" and node.args:
                    bind_arg = node.args[0]
                    if isinstance(bind_arg, ast.Name) and bind_arg.id in forbidden_addr_vars:
                        violations.append(
                            f"{rel_name}:{node.lineno}: forbidden port {forbidden_addr_vars[bind_arg.id]} in bind()"
                        )
                    elif isinstance(bind_arg, ast.Tuple) and len(bind_arg.elts) == 2:
                        p_node = bind_arg.elts[1]
                        if isinstance(p_node, ast.Name) and p_node.id in forbidden_int_vars:
                            violations.append(
                                f"{rel_name}:{node.lineno}: forbidden port {forbidden_int_vars[p_node.id]} in bind()"
                            )
            elif isinstance(node, ast.Tuple) and len(node.elts) == 2:
                # Detect hardcoded (host, 5000) / (host, 7000) or variable-assigned forbidden port tuples
                port_node = node.elts[1]
                if isinstance(port_node, ast.Constant) and port_node.value in FORBIDDEN_PORTS:
                    violations.append(
                        f"{rel_name}:{node.lineno}: hardcoded forbidden port {port_node.value}"
                    )
                elif isinstance(port_node, ast.Name) and port_node.id in forbidden_int_vars:
                    violations.append(
                        f"{rel_name}:{node.lineno}: variable forbidden port {forbidden_int_vars[port_node.id]}"
                    )
            elif isinstance(node, ast.JoinedStr):
                # Reconstruct f-string pieces to detect ":5000" / ":7000" even across {5000} or {port}
                parts: List[str] = []
                for val in node.values:
                    if isinstance(val, ast.Constant) and isinstance(val.value, str):
                        parts.append(val.value)
                    elif isinstance(val, ast.FormattedValue):
                        if isinstance(val.value, ast.Constant):
                            parts.append(str(val.value.value))
                        elif isinstance(val.value, ast.Name) and val.value.id in forbidden_int_vars:
                            parts.append(str(forbidden_int_vars[val.value.id]))
                        else:
                            parts.append("{expr}")
                rendered = "".join(parts)
                for fp in FORBIDDEN_PORTS:
                    marker = ":" + str(fp)
                    if marker in rendered:
                        violations.append(
                            f"{rel_name}:{node.lineno}: forbidden port f-string {marker!r}"
                        )
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                for fp in FORBIDDEN_PORTS:
                    marker = ":" + str(fp)
                    if marker in node.value:
                        violations.append(
                            f"{rel_name}:{node.lineno}: forbidden port string {marker!r}"
                        )

    return violations


# ---------------------------------------------------------------------------
# Shared Resilient Assertion Helpers
# ---------------------------------------------------------------------------

def find_checks(
    audit: Dict[str, Any],
    *,
    pillar: Optional[str] = None,
    keywords: Sequence[str] = (),
    search_recommendation: bool = False,
) -> List[Dict[str, Any]]:
    """Match CheckItems by pillar and case-insensitive keyword across id/title/evidence."""
    results: List[Dict[str, Any]] = []
    lower_kws = [k.lower() for k in keywords]
    for chk in audit.get("checks") or []:
        if not isinstance(chk, dict):
            continue
        if pillar and str(chk.get("pillar", "")).lower() != pillar.lower():
            continue
        if lower_kws:
            fields = [
                str(chk.get("id", "")),
                str(chk.get("title", "")),
                str(chk.get("evidence", "")),
            ]
            if search_recommendation:
                fields.append(str(chk.get("recommendation", "")))
            haystack = " ".join(fields).lower()
            if not any(kw in haystack for kw in lower_kws):
                continue
        results.append(chk)
    return results


def assert_wcag_triage_disclaimer(text: str) -> None:
    """Verify explicit ~30-40% automated WCAG triage disclaimer (not legal certification)."""
    plain = re.sub(r"<[^>]+>", " ", html.unescape(text))
    norm = re.sub(r"\s+", " ", plain).lower()
    anchors = list(re.finditer(r"\b(?:wcag|accessibility)\b", norm))
    if not anchors:
        raise AssertionError(f"Expected 'wcag' or 'accessibility' near disclaimer, got: {text[:240]!r}")

    pct_re = re.compile(r"30\s*(?:%|percent)?\s*(?:-|–|—|to)\s*40\s*%")
    neg_re = re.compile(r"\b(?:not|never|no|cannot|can't)\b|does\s+not|do\s+not|is\s+not")
    for m in anchors:
        window = norm[max(0, m.start() - 250) : min(len(norm), m.end() + 350)]
        has_pct = bool(pct_re.search(window))
        has_triage = "triage" in window or "automated" in window
        has_neg = bool(neg_re.search(window))
        has_legal = "legal" in window or "certification" in window or "compliance" in window
        if has_pct and has_triage and has_neg and has_legal:
            return

    raise AssertionError(
        "Expected ~30-40% automated triage + non-legal/certification caveat near 'wcag'/'accessibility', "
        f"got: {text[:300]!r}"
    )
