from __future__ import annotations

import os
import socket
import sys
import time
import unittest
import zlib
from typing import List

_SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from citeready.engine import run_audit
from citeready.scanner import (
    AI_BOTS,
    SSRFError,
    fetch_url,
    is_ip_public,
    scan_site,
)
from citeready.scanner.fetcher import _PinnedHTTPConnection
from citeready.scanner.llms import parse_llms_txt
from citeready.scanner.html_parser import parse_html
from citeready.scanner.robots import parse_robots_txt
from citeready.scanner.sitemap import safe_parse_xml
from tests.test_m1_fixtures import LocalTestServer


class TestScannerAndSSRF(unittest.TestCase):
    def test_is_ip_public_edge_cases(self) -> None:
        self.assertTrue(is_ip_public("93.184.216.34"))
        self.assertTrue(is_ip_public("2606:4700:4700::1111"))
        self.assertTrue(is_ip_public("::ffff:8.8.8.8"))

        blocked_ips = [
            "127.0.0.1",
            "10.0.0.1",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "100.64.0.1",
            "224.0.0.1",
            "0.0.0.0",
            "::1",
            "fc00::1",
            "fe80::1",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
        ]
        for ip in blocked_ips:
            with self.subTest(ip=ip):
                self.assertFalse(is_ip_public(ip), f"{ip} must NOT be considered public")

    def test_ssrf_blocks_private_and_loopback_by_default(self) -> None:
        with LocalTestServer({"/": (200, {}, "ok")}) as srv:
            targets = [
                f"http://127.0.0.1:{srv.port}/",
                f"http://localhost:{srv.port}/",
                "http://10.0.0.1/",
                "http://172.16.0.1/",
                "http://192.168.1.1/",
                "http://169.254.169.254/latest/meta-data/",
                "http://100.64.0.1/",
                "http://224.0.0.1/",
                f"http://[::1]:{srv.port}/",
                "http://[fe80::1]/",
                "http://[fc00::1]/",
                f"http://0.0.0.0:{srv.port}/",
                "http://[::ffff:127.0.0.1]/",
                "http://[::ffff:169.254.169.254]/",
            ]
            for url in targets:
                with self.subTest(url=url):
                    with self.assertRaises(SSRFError):
                        scan_site(url, allow_private_networks=False)
                    with self.assertRaises(SSRFError):
                        run_audit(url, allow_private_networks=False)
            self.assertEqual(len(srv.requests_log), 0)

    def test_ssrf_blocks_non_http_schemes_and_userinfo(self) -> None:
        bad_urls = [
            "file:///etc/passwd",
            "ftp://example.com/resource",
            "javascript:alert(1)",
            "gopher://127.0.0.1:6379/_INFO",
            "https://user:pass@93.184.216.34/",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(SSRFError):
                    scan_site(url, allow_private_networks=False)
                with self.assertRaises(SSRFError):
                    run_audit(url, allow_private_networks=False)

    def test_ssrf_allows_loopback_when_enabled(self) -> None:
        with LocalTestServer({"/": (200, {}, "<html><body><h1>Local OK</h1></body></html>")}) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            self.assertEqual(res.http_status, 200)
            self.assertGreater(len(srv.requests_log), 0)

    def test_ssrf_blocks_redirect_to_private_ip(self) -> None:
        with LocalTestServer({"/secret": (200, {}, "SECRET_METADATA")}) as server_b:
            routes_a = {
                "/to-metadata": (
                    302,
                    {"Location": "http://169.254.169.254/latest/meta-data/"},
                    "",
                ),
                "/to-server-b": (
                    302,
                    {"Location": f"{server_b.base_url}/secret"},
                    "",
                ),
            }
            with LocalTestServer(routes_a) as server_a:
                def resolve_hop1(host: str, port: int) -> List[str]:
                    if host == "public-hop.test":
                        return ["93.184.216.34"]
                    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                    return [str(info[4][0]).split("%", 1)[0] for info in infos]

                def conn_factory(scheme: str, host: str, port: int, pinned_ip: str, timeout: float):
                    if pinned_ip == "93.184.216.34":
                        return _PinnedHTTPConnection(host, server_a.port, "127.0.0.1", timeout=timeout)
                    return _PinnedHTTPConnection(host, port, pinned_ip, timeout=timeout)

                for path in ("/to-metadata", "/to-server-b"):
                    with self.subTest(path=path):
                        with self.assertRaises(SSRFError):
                            fetch_url(
                                f"http://public-hop.test:{server_a.port}{path}",
                                allow_private_networks=False,
                                resolve_host=resolve_hop1,
                                connection_factory=conn_factory,
                            )
                        with self.assertRaises(SSRFError):
                            run_audit(
                                f"http://public-hop.test:{server_a.port}{path}",
                                allow_private_networks=False,
                                resolve_host=resolve_hop1,
                                connection_factory=conn_factory,
                            )
                self.assertEqual(len(server_b.requests_log), 0)

    def test_real_redirect_chain_and_loop(self) -> None:
        routes = {
            "/start": (301, {"Location": "/middle"}, ""),
            "/middle": (302, {"Location": "/dest"}, ""),
            "/dest": (200, {}, "<html><body><h1>Arrived</h1></body></html>"),
            "/loop-a": (302, {"Location": "/loop-b"}, ""),
            "/loop-b": (302, {"Location": "/loop-a"}, ""),
        }
        with LocalTestServer(routes) as srv:
            res = fetch_url(f"{srv.base_url}/start", allow_private_networks=True)
            self.assertEqual(res.http_status, 200)
            self.assertEqual(res.final_url, f"{srv.base_url}/dest")
            self.assertEqual(len(res.redirect_chain), 2)

            loop_audit = run_audit(f"{srv.base_url}/loop-a", allow_private_networks=True)
            self.assertEqual(loop_audit.overall_score, 0)
            self.assertEqual(loop_audit.grade, "F")
            self.assertEqual(loop_audit.signals["fetch_state"], "network_error")

    def test_real_timeout_handling(self) -> None:
        with LocalTestServer({"/": (200, {}, "<html><body>slow</body></html>")}) as srv:
            srv.delays["/"] = 1.0
            res = run_audit(srv.base_url, allow_private_networks=True, timeout_s=0.15)
            self.assertEqual(res.http_status, 0)
            self.assertEqual(res.overall_score, 0)
            self.assertEqual(res.grade, "F")
            self.assertEqual(res.signals["fetch_state"], "network_error")
            self.assertEqual(res.signals["error_type"], "timeout")

    def test_connection_refused_handling(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        unused_port = sock.getsockname()[1]
        sock.close()

        res = run_audit(f"http://127.0.0.1:{unused_port}/", allow_private_networks=True, timeout_s=1.5)
        self.assertEqual(res.http_status, 0)
        self.assertEqual(res.overall_score, 0)
        self.assertEqual(res.grade, "F")
        self.assertEqual(res.signals["fetch_state"], "network_error")
        self.assertTrue(all(c.status == "fail" for c in res.checks))

    def test_gzip_decompression_and_charset(self) -> None:
        html_str = "<!doctype html><html lang='fr'><head><title>Café Ready</title></head><body><h1>Bonjour Café</h1></body></html>"
        gz = zlib.compress(html_str.encode("latin-1"))
        # gzip header wrapper
        comp = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
        gz_bytes = comp.compress(html_str.encode("latin-1")) + comp.flush()
        with LocalTestServer(
            {
                "/": (
                    200,
                    {"Content-Type": "text/html; charset=iso-8859-1", "Content-Encoding": "gzip"},
                    gz_bytes,
                )
            }
        ) as srv:
            res = fetch_url(srv.base_url, allow_private_networks=True)
            self.assertEqual(res.http_status, 200)
            self.assertIn("Café Ready", res.body_text)
            self.assertFalse(res.decompression_error)
        _ = gz

    def test_robots_rfc9309_wildcards_and_8_ai_bots(self) -> None:
        robots_txt = "\n".join(
            [
                "User-agent: *",
                "Disallow: /private/*.pdf$",
                "Allow: /",
                "",
                "User-agent: GPTBot",
                "Disallow: /",
                "Allow: /public/",
                "",
                "User-agent: PerplexityBot",
                "Allow: /",
                "Sitemap: https://example.com/sitemap.xml",
            ]
        )
        statuses, blocked, allowed, sitemaps, wildcard_disallow, explicit = parse_robots_txt(
            robots_txt, target_path="/"
        )
        self.assertEqual(set(statuses.keys()), set(AI_BOTS))
        self.assertEqual(statuses["GPTBot"], "blocked_explicit")
        self.assertEqual(statuses["PerplexityBot"], "allowed_explicit")
        self.assertEqual(statuses["OAI-SearchBot"], "allowed_wildcard")
        self.assertIn("GPTBot", blocked)
        self.assertIn("PerplexityBot", allowed)
        self.assertFalse(wildcard_disallow)
        self.assertTrue(explicit)
        self.assertEqual(sitemaps, ["https://example.com/sitemap.xml"])

        # Wildcard *$ check on specific path
        st_pdf, _, _, _, _, _ = parse_robots_txt(robots_txt, target_path="/private/secret.pdf")
        self.assertEqual(st_pdf["OAI-SearchBot"], "blocked_wildcard")

    def test_sitemap_xxe_and_billion_laughs_rejected(self) -> None:
        xxe_payload = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY a "hello">]><urlset><url><loc>&a;</loc></url></urlset>'
        with self.assertRaises(ValueError):
            safe_parse_xml(xxe_payload)

    def test_sitemapindex_resolves_child_urlset_over_http(self) -> None:
        with LocalTestServer() as srv:
            index_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>{srv.base_url}/sitemap-pages.xml</loc></sitemap>
</sitemapindex>"""
            child_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{srv.base_url}/</loc></url>
  <url><loc>{srv.base_url}/services</loc></url>
  <url><loc>{srv.base_url}/contact</loc></url>
</urlset>"""
            srv.set_routes(
                {
                    "/": (200, {"Content-Type": "text/html"}, "<html><body><h1>Home</h1></body></html>"),
                    "/sitemap.xml": (200, {"Content-Type": "application/xml"}, index_xml),
                    "/sitemap-pages.xml": (200, {"Content-Type": "application/xml"}, child_xml),
                }
            )
            bundle = scan_site(srv.base_url, allow_private_networks=True)
            self.assertIsNotNone(bundle.sitemap)
            self.assertTrue(bundle.sitemap.found)
            self.assertEqual(bundle.sitemap.sitemap_type, "sitemapindex")
            self.assertEqual(bundle.sitemap.url_count, 3)
            self.assertIn(f"{srv.base_url}/services", bundle.sitemap.sample_urls)

    def test_llms_soft_404_rejected_in_real_fetch(self) -> None:
        with LocalTestServer(
            {
                "/": (200, {"Content-Type": "text/html"}, "<html><body><h1>Home</h1></body></html>"),
                "/llms.txt": (200, {"Content-Type": "text/html"}, "<!doctype html><html><body>SPA Shell</body></html>"),
            }
        ) as srv:
            bundle = scan_site(srv.base_url, allow_private_networks=True)
            self.assertIsNotNone(bundle.llms)
            self.assertFalse(bundle.llms.found)
            self.assertTrue(bundle.llms.is_html_soft_404)

        parsed = parse_llms_txt("# Brand\n> Summary\n## Offerings\n- [Docs](https://example.com/docs)\n")
        self.assertEqual(parsed.title, "Brand")
        self.assertEqual(len(parsed.links), 1)

    def test_malformed_ipv6_urls_in_html_redirect_and_sitemaps(self) -> None:
        bad_html = (
            "<!doctype html><html lang='en'><head>"
            "<title>Bad URLs Test Site</title>"
            "<link rel='canonical' href='http://[bad/c'>"
            "<link rel='icon' href='http://[bad/icon.png'>"
            "<meta property='og:image' content='http://[bad/i'>"
            "</head><body><main><h1>Welcome</h1>"
            "<p>Enough visible content words to pass extractability checks even with bad href links in markup.</p>"
            "<a href='http://[bad/1'>Broken Bracket Link</a>"
            "<a href='/good'>Good Link</a>"
            "</main></body></html>"
        )
        ext = parse_html(bad_html, "https://example.com/")
        self.assertEqual(ext.canonical_urls, ["http://[bad/c"])

        with LocalTestServer() as srv:
            index_xml = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>http://[bad/child.xml</loc></sitemap>
</sitemapindex>"""
            urlset_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>http://[bad/subpage</loc></url>
  <url><loc>{srv.base_url}/good</loc></url>
</urlset>"""
            srv.set_routes(
                {
                    "/": (200, {"Content-Type": "text/html"}, bad_html),
                    "/good": (200, {"Content-Type": "text/html"}, "<html><body><h1>Good</h1></body></html>"),
                    "/redir-bad": (302, {"Location": "http://[bad/next"}, ""),
                    "/sitemap.xml": (200, {"Content-Type": "application/xml"}, index_xml),
                    "/urlset.xml": (200, {"Content-Type": "application/xml"}, urlset_xml),
                    "/robots-urlset.txt": (200, {"Content-Type": "text/plain"}, f"Sitemap: {srv.base_url}/urlset.xml\n"),
                }
            )

            # HTML with bad href/canonical/og:image/icon + sitemapindex with bad child <loc>
            res_single = run_audit(srv.base_url, allow_private_networks=True, max_pages=1)
            self.assertEqual(res_single.http_status, 200)
            self.assertEqual({c.id: c for c in res_single.checks}["seo_canonical"].score, 0)

            res_html = run_audit(srv.base_url, allow_private_networks=True, max_pages=2)
            self.assertEqual(res_html.http_status, 200)
            self.assertEqual(res_html.signals["pages_audited"], 2)
            checks_by_id = {c.id: c for c in res_html.checks}
            self.assertIn("home=0", checks_by_id["seo_canonical"].evidence)

            # 302 Location with malformed IPv6 bracket
            res_redir_fetch = fetch_url(f"{srv.base_url}/redir-bad", allow_private_networks=True)
            self.assertEqual(res_redir_fetch.error_type, "invalid_url")
            res_redir_audit = run_audit(f"{srv.base_url}/redir-bad", allow_private_networks=True)
            self.assertEqual(res_redir_audit.overall_score, 0)
            self.assertEqual(res_redir_audit.signals["fetch_state"], "invalid_url")

            # <urlset> containing bad bracket URL alongside valid URL
            srv.routes["/sitemap.xml"] = (200, {"Content-Type": "application/xml"}, urlset_xml)
            res_urlset = run_audit(srv.base_url, allow_private_networks=True, max_pages=2)
            self.assertEqual(res_urlset.http_status, 200)
            self.assertIn(f"{srv.base_url}/good", res_urlset.signals["crawled_urls"])

    def test_robots_redos_defense_and_rfc9309_matching(self) -> None:
        evil_robots = "User-agent: *\nDisallow: /" + ("a*" * 25) + "b\n"
        t0 = time.monotonic()
        statuses, _, _, _, _, _ = parse_robots_txt(evil_robots, target_path="/" + "a" * 30)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.1)
        self.assertEqual(statuses["GPTBot"], "allowed_wildcard")

        statuses_match, _, _, _, _, _ = parse_robots_txt(evil_robots, target_path="/" + ("a" * 30) + "b/tail")
        self.assertEqual(statuses_match["GPTBot"], "blocked_wildcard")

        anchored = "User-agent: *\nDisallow: /a*b$\n"
        st_exact, _, _, _, _, _ = parse_robots_txt(anchored, target_path="/axxxb")
        st_prefix_only, _, _, _, _, _ = parse_robots_txt(anchored, target_path="/axxxb/more")
        self.assertEqual(st_exact["GPTBot"], "blocked_wildcard")
        self.assertEqual(st_prefix_only["GPTBot"], "allowed_wildcard")

    def test_decompression_bomb_sets_truncated_flag(self) -> None:
        raw_payload = ("<html><body>" + ("A" * 200_000) + "</body></html>").encode("utf-8")
        gz_comp = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
        gz_bytes = gz_comp.compress(raw_payload) + gz_comp.flush()
        df_bytes = zlib.compress(raw_payload)

        with LocalTestServer(
            {
                "/gz": (200, {"Content-Type": "text/html", "Content-Encoding": "gzip"}, gz_bytes),
                "/df": (200, {"Content-Type": "text/html", "Content-Encoding": "deflate"}, df_bytes),
            }
        ) as srv:
            self.assertLess(len(gz_bytes), 65_536)
            res_gz = fetch_url(f"{srv.base_url}/gz", allow_private_networks=True, max_bytes=65_536)
            self.assertTrue(res_gz.truncated)
            self.assertFalse(res_gz.decompression_error)
            self.assertEqual(len(res_gz.body_bytes), 65_536)

            res_df = fetch_url(f"{srv.base_url}/df", allow_private_networks=True, max_bytes=65_536)
            self.assertTrue(res_df.truncated)
            self.assertFalse(res_df.decompression_error)
            self.assertEqual(len(res_df.body_bytes), 65_536)

    def test_html_parser_excludes_head_and_title_from_visible_words(self) -> None:
        long_title = " ".join(f"TitleWord{i}" for i in range(1, 26))
        html = (
            f"<!doctype html><html><head><title>{long_title}</title></head>"
            "<body><button><svg><title>Menu Icon</title></svg></button><p>Hello world</p></body></html>"
        )
        ext = parse_html(html, "https://example.com/")
        self.assertEqual(ext.title, long_title)
        self.assertEqual(ext.visible_word_count, 2)
        self.assertEqual(ext.empty_buttons_count, 0)

        # Unclosed <head> and <title> before <body> must not swallow body words
        unclosed_html = "<html><head><title>Site Title<meta name='description' content='desc'><body><p>One two three four five</p>"
        ext_unclosed = parse_html(unclosed_html, "https://example.com/")
        self.assertEqual(ext_unclosed.title, "Site Title")
        self.assertEqual(ext_unclosed.visible_word_count, 5)


if __name__ == "__main__":
    unittest.main()
