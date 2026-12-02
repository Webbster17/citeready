from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from citeready.models import CheckItem, FixPack
from citeready.scanner.robots import _match_robots_pattern, _normalize_robots_pattern
from citeready.scanner.url_guard import safe_hostname, safe_urljoin, safe_urlsplit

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

_BOILERPLATE_HEADINGS = frozenset(
    {
        "menu",
        "close",
        "cookie",
        "cookies",
        "cookie policy",
        "navigation",
        "search",
        "skip to content",
        "toggle navigation",
        "privacy",
        "terms",
    }
)


def _clean_text(val: Any, max_len: int = 500) -> str:
    if val is None:
        return ""
    s = str(val).replace("\r", " ").replace("\n", " ")
    s = "".join(ch for ch in s if ord(ch) >= 0x20 and ord(ch) != 0x7F)
    s = re.sub(r"\s+", " ", s).strip()
    if max_len > 0 and len(s) > max_len:
        s = s[: max_len - 3].rstrip() + "..."
    return s


def _escape_md_label(text: str) -> str:
    return text.replace("[", "\\[").replace("]", "\\]")


def _safe_md_url(url: str) -> str:
    return (
        str(url or "")
        .strip()
        .replace(" ", "%20")
        .replace("(", "%28")
        .replace(")", "%29")
        .replace("<", "%3C")
        .replace(">", "%3E")
    )


def _clean_netloc(parsed: urllib.parse.SplitResult) -> Optional[str]:
    hostname = safe_hostname(parsed)
    if not hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    host_part = f"[{hostname}]" if ":" in hostname else hostname
    return f"{host_part}:{port}" if port is not None else host_part


def _derive_origin_and_canonical(url: str, page_meta: Mapping[str, Any]) -> Tuple[str, str]:
    candidates = (
        page_meta.get("final_url"),
        page_meta.get("url"),
        url,
        "https://example.com/",
    )
    for item in candidates:
        raw = _clean_text(item, max_len=1024)
        if not raw:
            continue
        if "://" not in raw:
            raw = "https://" + raw.lstrip("/")
        parsed = safe_urlsplit(raw)
        if parsed is None:
            continue
        netloc = _clean_netloc(parsed)
        if not netloc:
            continue
        scheme = parsed.scheme.lower() if parsed.scheme.lower() in ("http", "https") else "https"
        path = parsed.path or "/"
        if not path.startswith("/"):
            path = "/" + path
        origin = f"{scheme}://{netloc}"
        canonical = urllib.parse.urlunsplit((scheme, netloc, path, parsed.query, ""))
        return origin, canonical
    return "https://example.com", "https://example.com/"


def _domain_to_brand(hostname: str) -> str:
    host = (hostname or "").lower().strip()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return "Website"
    parts = host.split(".")
    core = parts[0] if len(parts) >= 2 else host
    words = [w for w in re.split(r"[-_]+", core) if w]
    if not words:
        return host
    return " ".join(w.capitalize() for w in words)


def _derive_brand_name(page_meta: Mapping[str, Any], origin: str) -> str:
    for key in ("brand_name", "site_name", "og_site_name"):
        val = _clean_text(page_meta.get(key), max_len=120)
        if val:
            return val
    title = _clean_text(page_meta.get("title"), max_len=160)
    if title:
        for sep in (" | ", " — ", " – ", " - ", " : "):
            if sep in title:
                first = title.split(sep, 1)[0].strip()
                if 2 <= len(first) <= 80:
                    return first
        if len(title) <= 80:
            return title
    hostname = safe_hostname(origin)
    return _domain_to_brand(hostname)


def _coerce_str_list(val: Any) -> List[str]:
    out: List[str] = []
    if isinstance(val, str):
        cleaned = _clean_text(val, max_len=240)
        if cleaned:
            out.append(cleaned)
    elif isinstance(val, (list, tuple)):
        for item in val:
            cleaned = _clean_text(item, max_len=240)
            if cleaned and cleaned not in out:
                out.append(cleaned)
    return out


def _coerce_faqs(raw_faqs: Any) -> List[Dict[str, str]]:
    faqs: List[Dict[str, str]] = []
    if not isinstance(raw_faqs, (list, tuple)):
        return faqs
    seen = set()
    for item in raw_faqs:
        q = ""
        a = ""
        if isinstance(item, Mapping):
            q = _clean_text(item.get("question") or item.get("q"), max_len=240)
            a = _clean_text(item.get("answer") or item.get("a"), max_len=600)
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            q = _clean_text(item[0], max_len=240)
            a = _clean_text(item[1], max_len=600)
        if q and a and q.lower() not in seen:
            seen.add(q.lower())
            faqs.append({"question": q, "answer": a})
    return faqs[:10]


def _coerce_links(
    page_meta: Mapping[str, Any],
    origin: str,
) -> List[Dict[str, str]]:
    origin_host = safe_hostname(origin)
    if origin_host.startswith("www."):
        origin_host = origin_host[4:]

    collected: List[Dict[str, str]] = []
    seen = set()
    for source_key in ("crawled_pages", "internal_links"):
        items = page_meta.get(source_key)
        if not isinstance(items, (list, tuple)):
            continue
        for item in items:
            if isinstance(item, str):
                raw_url = item.strip()
                label = ""
                desc = ""
            elif isinstance(item, Mapping):
                raw_url = str(item.get("url") or "").strip()
                label = _clean_text(item.get("title") or item.get("text") or "", max_len=100)
                desc = _clean_text(item.get("description") or "", max_len=160)
            else:
                continue
            if not raw_url:
                continue
            abs_url = safe_urljoin(origin + "/", raw_url)
            if not abs_url:
                continue
            parsed = safe_urlsplit(abs_url)
            if parsed is None or parsed.scheme.lower() not in ("http", "https"):
                continue
            if parsed.username is not None or parsed.password is not None:
                continue
            clean_netloc = _clean_netloc(parsed)
            if not clean_netloc:
                continue
            host = safe_hostname(parsed)
            if host.startswith("www."):
                host = host[4:]
            if host != origin_host:
                continue
            clean_url = urllib.parse.urlunsplit((parsed.scheme.lower(), clean_netloc, parsed.path or "/", parsed.query, ""))
            if clean_url in seen:
                continue
            seen.add(clean_url)
            if not label:
                slug = (parsed.path or "/").strip("/")
                label = slug.replace("-", " ").replace("/", " — ").title() if slug else "Home"
            collected.append({"url": clean_url, "title": label, "description": desc})
            if len(collected) >= 20:
                return collected
    return collected


def _coerce_sitemaps(page_meta: Mapping[str, Any], origin: str) -> List[str]:
    sitemaps: List[str] = []
    for key in ("sitemap_urls", "sitemap_url"):
        val = page_meta.get(key)
        candidates = (val,) if isinstance(val, str) else (val if isinstance(val, (list, tuple)) else ())
        for item in candidates:
            s = _clean_text(item, max_len=500)
            if not s:
                continue
            parsed = safe_urlsplit(s)
            if parsed is None or parsed.scheme.lower() not in ("http", "https"):
                continue
            if parsed.username is not None or parsed.password is not None:
                continue
            clean_netloc = _clean_netloc(parsed)
            if not clean_netloc:
                continue
            clean_sm = urllib.parse.urlunsplit((parsed.scheme.lower(), clean_netloc, parsed.path or "/", parsed.query, ""))
            if clean_sm not in sitemaps:
                sitemaps.append(clean_sm)
    if not sitemaps:
        sitemaps.append(f"{origin}/sitemap.xml")
    return sitemaps


def build_llms_txt(
    url: str,
    page_meta: Mapping[str, Any],
    checks: Optional[Sequence[CheckItem]] = None,
) -> str:
    origin, canonical_url = _derive_origin_and_canonical(url, page_meta)
    brand_name = _derive_brand_name(page_meta, origin)
    desc = _clean_text(
        page_meta.get("description")
        or page_meta.get("meta_description")
        or page_meta.get("og_description")
        or page_meta.get("first_paragraph"),
        max_len=280,
    )
    if not desc:
        desc = f"Official website and primary information hub for {brand_name} ({origin})."

    phones = _coerce_str_list(page_meta.get("phones") or page_meta.get("phone") or page_meta.get("tel_links"))
    emails = _coerce_str_list(page_meta.get("emails") or page_meta.get("email") or page_meta.get("mailto_links"))
    addresses = _coerce_str_list(page_meta.get("addresses") or page_meta.get("address"))
    hours = _coerce_str_list(page_meta.get("opening_hours"))
    socials = [
        s for s in _coerce_str_list(page_meta.get("same_as") or page_meta.get("social_links"))
        if s.startswith(("http://", "https://"))
    ]

    lines: List[str] = [
        f"# {brand_name}",
        "",
        f"> {desc}",
        "",
        "## Organization & Contact",
        f"- Website: {canonical_url}",
    ]
    if phones:
        lines.append(f"- Phone: {', '.join(phones[:3])}")
    if emails:
        lines.append(f"- Email: {', '.join(emails[:3])}")
    if addresses:
        lines.append(f"- Address: {addresses[0]}")
    if hours:
        lines.append(f"- Hours: {', '.join(hours[:3])}")
    if socials:
        lines.append(f"- Profiles: {', '.join(socials[:5])}")

    # Core topics & offerings
    topics: List[str] = []
    seen_topics = set()
    h1 = _clean_text(page_meta.get("h1"), max_len=140)
    if h1 and h1.lower() not in _BOILERPLATE_HEADINGS:
        seen_topics.add(h1.lower())
        topics.append(h1)

    raw_headings = page_meta.get("headings")
    if isinstance(raw_headings, (list, tuple)):
        for h in raw_headings:
            if isinstance(h, Mapping):
                htext = _clean_text(h.get("text") or h.get("title"), max_len=140)
            elif isinstance(h, (list, tuple)) and len(h) >= 2:
                htext = _clean_text(h[1], max_len=140)
            else:
                htext = _clean_text(h, max_len=140)
            if htext and htext.lower() not in seen_topics and htext.lower() not in _BOILERPLATE_HEADINGS:
                seen_topics.add(htext.lower())
                topics.append(htext)
            if len(topics) >= 10:
                break

    if topics:
        lines.extend(["", "## Core Topics & Offerings"])
        for t in topics:
            lines.append(f"- {t}")

    # Key pages
    links = _coerce_links(page_meta, origin)
    lines.extend(["", "## Key Pages"])
    if links:
        for lnk in links:
            lbl = _escape_md_label(lnk["title"])
            safe_url = _safe_md_url(lnk["url"])
            if lnk["description"]:
                lines.append(f"- [{lbl}]({safe_url}): {lnk['description']}")
            else:
                lines.append(f"- [{lbl}]({safe_url})")
    else:
        lines.append(f"- [{_escape_md_label(brand_name)} Home]({_safe_md_url(f'{origin}/')}): Primary landing page")

    # FAQs
    faqs = _coerce_faqs(page_meta.get("faqs"))
    if faqs:
        lines.extend(["", "## Frequently Asked Questions"])
        for faq in faqs:
            lines.append(f"- **{faq['question']}**: {faq['answer']}")

    # Sitemaps
    sitemaps = _coerce_sitemaps(page_meta, origin)
    lines.extend(["", "## Sitemaps"])
    for sm in sitemaps[:3]:
        lines.append(f"- [XML Sitemap]({_safe_md_url(sm)})")

    output = "\n".join(lines).strip() + "\n"
    while len(output.encode("utf-8")) > 48_000 and len(lines) > 10:
        lines.pop(-3 if len(lines) > 12 else -1)
        output = "\n".join(lines).strip() + "\n"
    return output


def build_robots_txt_patch(
    url: str,
    page_meta: Mapping[str, Any],
    checks: Optional[Sequence[CheckItem]] = None,
) -> str:
    origin, _ = _derive_origin_and_canonical(url, page_meta)
    raw_robots = str(page_meta.get("robots_txt") or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    sitemaps = _coerce_sitemaps(page_meta, origin)

    ai_bots_lower = {b.lower(): b for b in AI_BOTS}

    existing_sitemaps: List[str] = []
    seen_sitemaps = set()
    # Parse existing robots.txt into ordered blocks (preserving non-AI blocks verbatim)
    # Each block: {"agents": list[str], "lines": list[str]}
    blocks: List[Dict[str, Any]] = []
    current_agents: List[str] = []
    current_lines: List[str] = []
    seen_non_ua = False

    for line in raw_robots.splitlines():
        stripped = line.strip()
        no_comment = stripped.split("#", 1)[0].strip()
        if not stripped:
            if current_agents or current_lines:
                blocks.append({"agents": current_agents, "lines": current_lines})
                current_agents = []
                current_lines = []
                seen_non_ua = False
            continue

        if ":" in no_comment:
            key, val = no_comment.split(":", 1)
            k_low = key.strip().lower()
            v_clean = val.strip()
            if k_low == "sitemap":
                s_candidate = _clean_text(v_clean, max_len=500)
                if s_candidate:
                    parsed_sm = safe_urlsplit(s_candidate)
                    if (
                        parsed_sm is not None
                        and parsed_sm.scheme.lower() in ("http", "https")
                        and parsed_sm.username is None
                        and parsed_sm.password is None
                    ):
                        clean_sm_netloc = _clean_netloc(parsed_sm)
                        if clean_sm_netloc:
                            clean_sm = urllib.parse.urlunsplit(
                                (
                                    parsed_sm.scheme.lower(),
                                    clean_sm_netloc,
                                    parsed_sm.path or "/",
                                    parsed_sm.query,
                                    "",
                                )
                            )
                            if clean_sm not in seen_sitemaps:
                                seen_sitemaps.add(clean_sm)
                                existing_sitemaps.append(clean_sm)
                continue
            if k_low == "user-agent":
                if seen_non_ua and (current_agents or current_lines):
                    blocks.append({"agents": current_agents, "lines": current_lines})
                    current_agents = []
                    current_lines = []
                    seen_non_ua = False
                if v_clean:
                    current_agents.append(v_clean)
                current_lines.append(stripped)
                continue
            else:
                seen_non_ua = True
                current_lines.append(stripped)
                continue

        # Comment or non-kv line
        current_lines.append(stripped)

    if current_agents or current_lines:
        blocks.append({"agents": current_agents, "lines": current_lines})

    # Rebuild blocks: preserve non-AI blocks, patch AI blocks to Allow: / without blanket Disallow: /
    out_blocks: List[str] = []
    covered_ai_bots = set()
    has_any_wildcard = False

    for blk in blocks:
        agents = blk["agents"]
        blk_lines = blk["lines"]
        agents_low = [a.lower() for a in agents]
        if "*" in agents_low:
            has_any_wildcard = True

        matched_ai = [ai_bots_lower[a] for a in agents_low if a in ai_bots_lower]
        non_ai_agents = [a for a in agents if a.lower() not in ai_bots_lower]

        if not matched_ai:
            out_blocks.append("\n".join(blk_lines))
            continue

        # If a block mixed AI bots and non-AI bots, keep the non-AI agents separately
        if non_ai_agents:
            preserved_lines = [
                ln for ln in blk_lines
                if not ln.lower().startswith("user-agent:")
            ]
            non_ai_block = [f"User-agent: {a}" for a in non_ai_agents] + preserved_lines
            out_blocks.append("\n".join(non_ai_block))

        # Emit patched AI bot directives without blanket Disallow: / or Disallow: *
        kept_directives: List[str] = []
        for ln in blk_lines:
            no_c = ln.split("#", 1)[0].strip()
            if ":" in no_c:
                dk, dv = no_c.split(":", 1)
                dk_l = dk.strip().lower()
                dv_s = dv.strip()
                if dk_l == "user-agent":
                    continue
                if dk_l == "disallow" and dv_s:
                    pat = dv_s if dv_s.startswith("/") or dv_s.startswith("*") else "/" + dv_s
                    core, anchored_end = _normalize_robots_pattern(pat)
                    if _match_robots_pattern(core, anchored_end, "/"):
                        continue
                kept_directives.append(ln)

        for bot in matched_ai:
            covered_ai_bots.add(bot)
            bot_lines = [f"User-agent: {bot}", "Allow: /"]
            for kd in kept_directives:
                if kd.strip().lower() != "allow: /":
                    bot_lines.append(kd)
            out_blocks.append("\n".join(bot_lines))

    if not raw_robots.strip() or not has_any_wildcard:
        if not raw_robots.strip():
            out_blocks.insert(0, "User-agent: *\nAllow: /")

    for bot in AI_BOTS:
        if bot not in covered_ai_bots:
            out_blocks.append(f"User-agent: {bot}\nAllow: /")

    final_sitemaps = existing_sitemaps if existing_sitemaps else sitemaps
    sitemap_lines = [f"Sitemap: {sm}" for sm in final_sitemaps]

    header_note = "# CiteReady AI-Search (GEO/AEO) robots.txt patch"
    parts = [header_note, "", "\n\n".join(out_blocks)]
    if sitemap_lines:
        parts.extend(["", "\n".join(sitemap_lines)])
    return "\n".join(parts).strip() + "\n"


def build_json_ld(
    url: str,
    page_meta: Mapping[str, Any],
    checks: Optional[Sequence[CheckItem]] = None,
) -> Dict[str, Any]:
    origin, canonical_url = _derive_origin_and_canonical(url, page_meta)
    brand_name = _derive_brand_name(page_meta, origin)
    desc = _clean_text(
        page_meta.get("description")
        or page_meta.get("meta_description")
        or page_meta.get("og_description")
        or page_meta.get("first_paragraph"),
        max_len=320,
    )

    phones = _coerce_str_list(page_meta.get("phones") or page_meta.get("phone") or page_meta.get("tel_links"))
    emails = _coerce_str_list(page_meta.get("emails") or page_meta.get("email") or page_meta.get("mailto_links"))
    raw_addr = page_meta.get("address") or page_meta.get("addresses")
    hours = _coerce_str_list(page_meta.get("opening_hours"))
    same_as = [
        s for s in _coerce_str_list(page_meta.get("same_as") or page_meta.get("social_links"))
        if s.startswith(("http://", "https://"))
    ]
    logo_url = _clean_text(page_meta.get("logo_url"), max_len=500)
    language = _clean_text(page_meta.get("language") or page_meta.get("html_lang"), max_len=32)

    has_local_signals = bool(raw_addr or phones or hours)
    org_type = "LocalBusiness" if has_local_signals else "Organization"

    org_entity: Dict[str, Any] = {
        "@type": org_type,
        "@id": f"{origin}/#organization",
        "name": brand_name,
        "url": origin,
    }
    if desc:
        org_entity["description"] = desc
    if logo_url and logo_url.startswith(("http://", "https://")):
        org_entity["logo"] = logo_url
    if phones:
        org_entity["telephone"] = phones[0]
    if emails:
        org_entity["email"] = emails[0]
    if raw_addr:
        if isinstance(raw_addr, Mapping):
            addr_obj = {"@type": "PostalAddress"}
            for k, v in raw_addr.items():
                if v:
                    addr_obj[str(k)] = _clean_text(v, max_len=160)
            if len(addr_obj) > 1:
                org_entity["address"] = addr_obj
        else:
            addrs = _coerce_str_list(raw_addr)
            if addrs:
                org_entity["address"] = {
                    "@type": "PostalAddress",
                    "streetAddress": addrs[0],
                }
    if hours:
        org_entity["openingHours"] = hours if len(hours) > 1 else hours[0]
    if same_as:
        org_entity["sameAs"] = same_as

    website_entity: Dict[str, Any] = {
        "@type": "WebSite",
        "@id": f"{origin}/#website",
        "url": origin,
        "name": brand_name,
        "publisher": {"@id": f"{origin}/#organization"},
    }
    if language:
        website_entity["inLanguage"] = language

    graph: List[Dict[str, Any]] = [org_entity, website_entity]

    faqs = _coerce_faqs(page_meta.get("faqs"))
    if faqs:
        faq_entity: Dict[str, Any] = {
            "@type": "FAQPage",
            "@id": f"{canonical_url}#faq",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": item["question"],
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": item["answer"],
                    },
                }
                for item in faqs
            ],
        }
        graph.append(faq_entity)

    return {
        "@context": "https://schema.org",
        "@graph": graph,
    }


def render_json_ld_html(json_ld: Mapping[str, Any]) -> str:
    raw_json = json.dumps(json_ld, indent=2, ensure_ascii=False)
    safe_json = (
        raw_json.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    return f'<script type="application/ld+json">\n{safe_json}\n</script>'


def generate_fix_pack(
    url: str,
    page_meta: dict,
    checks: list,
) -> FixPack:
    meta: Mapping[str, Any] = page_meta if isinstance(page_meta, Mapping) else {}
    llms_txt = build_llms_txt(url, meta, checks)
    robots_patch = build_robots_txt_patch(url, meta, checks)
    json_ld = build_json_ld(url, meta, checks)
    json_ld_html = render_json_ld_html(json_ld)
    return FixPack(
        llms_txt=llms_txt,
        robots_txt_patch=robots_patch,
        json_ld=json_ld,
        json_ld_html=json_ld_html,
    )
