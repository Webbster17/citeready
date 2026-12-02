from __future__ import annotations

import json
import re
import urllib.parse
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

from citeready.scanner.types import HtmlExtraction
from citeready.scanner.url_guard import safe_hostname, safe_urljoin, safe_urlsplit

VOID_ELEMENTS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

IGNORED_TEXT_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "head", "title"})
_HEAD_CLOSE_ON_START_TAGS = frozenset(
    {
        "body",
        "main",
        "header",
        "nav",
        "footer",
        "section",
        "article",
        "aside",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "p",
        "div",
        "form",
        "ul",
        "ol",
        "dl",
        "table",
        "details",
    }
)
_TITLE_CLOSE_ON_START_TAGS = frozenset({"meta", "link", "script", "style", "noscript", "base"})
_P_CLOSE_ON_START_TAGS = frozenset(
    {
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "div",
        "section",
        "article",
        "main",
        "form",
        "ul",
        "ol",
        "dl",
        "table",
        "header",
        "footer",
        "nav",
        "aside",
        "blockquote",
        "pre",
    }
)
FORM_CONTROL_TAGS = frozenset({"input", "select", "textarea"})
SKIPPED_INPUT_TYPES = frozenset({"hidden", "submit", "button", "reset", "image"})

CTA_KEYWORDS_RE = re.compile(
    r"\b(book|demo|get started|quote|contact|schedule|buy|start|audit|pricing|free|call|consult|request|sign up|subscribe|order)\b",
    re.IGNORECASE,
)
CTA_CLASS_RE = re.compile(r"\b(cta|btn-primary|button-primary|hero-btn)\b", re.IGNORECASE)
QUESTION_PREFIX_RE = re.compile(
    r"^(how|what|why|when|where|who|can|does|do|is|are|should|will|which)\b",
    re.IGNORECASE,
)
GA4_RE = re.compile(r"\bG-[A-Z0-9]{6,12}\b")
GTM_RE = re.compile(r"\bGTM-[A-Z0-9]{4,10}\b")
AW_RE = re.compile(r"\bAW-[0-9]{6,12}\b")
SOCIAL_DOMAINS = ("linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com", "tiktok.com")
PHONE_TEXT_RE = re.compile(r"(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}")


def _clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _strip_www(host: str) -> str:
    h = (host or "").lower()
    return h[4:] if h.startswith("www.") else h


def _flatten_json_ld(data: Any, _depth: int = 0) -> List[Dict[str, Any]]:
    if _depth > 64:
        return []
    objs: List[Dict[str, Any]] = []
    if isinstance(data, dict):
        if "@graph" in data and isinstance(data["@graph"], list):
            for item in data["@graph"]:
                objs.extend(_flatten_json_ld(item, _depth + 1))
            # Also retain outer metadata if it has @type directly
            if "@type" in data:
                objs.append(data)
        else:
            objs.append(data)
    elif isinstance(data, list):
        for item in data:
            objs.extend(_flatten_json_ld(item, _depth + 1))
    return objs


def _extract_types(obj: Dict[str, Any]) -> List[str]:
    if not isinstance(obj, dict):
        return []
    t = obj.get("@type")
    if isinstance(t, str):
        s = t.strip()
        return [s] if s else []
    if isinstance(t, list):
        return [x.strip() for x in t if isinstance(x, str) and x.strip()]
    return []


class _CiteReadyHTMLParser(HTMLParser):
    def __init__(self, base_url: str, raw_len: int) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.base_host = _strip_www(safe_hostname(base_url))
        self.raw_len = max(1, raw_len)

        self.stack: List[str] = []
        self.saw_html = False
        self.saw_body = False
        self.body_start_offset: Optional[int] = None
        self.unclosed_count = 0

        self.html_lang = ""
        self.titles: List[str] = []
        self._in_title = False
        self._title_buf: List[str] = []

        self.meta_descriptions: List[str] = []
        self.meta_robots: List[str] = []
        self.viewport = ""
        self.canonical_urls: List[str] = []
        self.og_tags: Dict[str, str] = {}
        self.og_site_name = ""
        self.logo_url = ""

        self.headings: List[Tuple[int, str]] = []
        self._active_heading_level: Optional[int] = None
        self._heading_buf: List[str] = []

        self.has_main_landmark = False
        self.has_skip_link = False

        self.json_ld_blocks_count = 0
        self.json_ld_objects: List[Dict[str, Any]] = []
        self.json_ld_types: List[str] = []
        self.json_ld_errors: List[str] = []
        self._in_json_ld = False
        self._json_ld_buf: List[str] = []

        self._in_script = False
        self._script_buf: List[str] = []
        self.script_tag_count = 0
        self.script_srcs: List[str] = []
        self.inline_scripts: List[str] = []

        self._in_noscript = False
        self._noscript_buf: List[str] = []
        self.noscript_texts: List[str] = []

        self.has_spa_mount = False

        self.internal_links: List[Dict[str, str]] = []
        self._seen_internal_urls = set()
        self.external_links: List[str] = []
        self._seen_external_urls = set()
        self.tel_links: List[str] = []
        self.mailto_links: List[str] = []
        self.social_links: List[str] = []

        self.forms_count = 0
        self.lead_forms_count = 0
        self._in_form = False
        self._current_form_is_search = False
        self._current_form_inputs = 0
        self._current_form_offset = 0
        self._first_lead_form_offset: Optional[int] = None

        self.cta_candidates: List[Dict[str, Any]] = []

        self.img_total = 0
        self.img_with_alt = 0
        self.img_missing_alt = 0
        self.img_empty_alt = 0

        # Form controls & labels
        self.label_for_ids: set = set()
        self._label_depth = 0
        self._current_label_for = ""
        self._current_label_buf: List[str] = []
        self.form_controls: List[Dict[str, Any]] = []

        # Interactive <a> and <button> tracking (for empty interactives & CTAs)
        self._active_interactive: Optional[Dict[str, Any]] = None
        self.empty_links_count = 0
        self.empty_buttons_count = 0
        self._total_links_seen = 0

        # Visible text & capsule / FAQ extraction
        self._visible_chunks: List[str] = []
        self._in_p = False
        self._p_buf: List[str] = []
        self._in_list = False
        self._list_buf: List[str] = []
        self.first_paragraph = ""
        self._last_heading_text = ""
        self._last_heading_level = 0
        self._last_heading_consumed = True
        self.answer_capsules = 0
        self.question_headings = 0
        self.faqs: List[Dict[str, str]] = []

        # <dt>/<dd> and <details>/<summary> FAQ support
        self._in_dt = False
        self._dt_buf: List[str] = []
        self._last_dt = ""
        self._in_dd = False
        self._dd_buf: List[str] = []
        self._in_details = False
        self._in_summary = False
        self._summary_buf: List[str] = []
        self._details_summary = ""
        self._details_body_buf: List[str] = []

        self._in_svg = False
        self._svg_has_label = False
        self._svg_depth = 0

    def _ignored_depth(self) -> bool:
        return any(tag in IGNORED_TEXT_TAGS for tag in self.stack)

    def _approx_offset(self) -> int:
        # Rough character offset estimate via cumulative visible/markup progress
        return sum(len(x) for x in self._visible_chunks)

    def _flush_title(self) -> None:
        if self._in_title:
            self._in_title = False
            title_text = _clean_ws("".join(self._title_buf))
            if title_text:
                self.titles.append(title_text)

    def _flush_p(self) -> None:
        if self._in_p:
            self._in_p = False
            ptext = _clean_ws("".join(self._p_buf))
            if ptext:
                words = len(ptext.split())
                if not self.first_paragraph and words >= 8:
                    self.first_paragraph = ptext[:280]
                if not self._last_heading_consumed and self._last_heading_level in (2, 3):
                    if 15 <= words <= 120:
                        self.answer_capsules += 1
                    if (
                        "?" in self._last_heading_text or QUESTION_PREFIX_RE.match(self._last_heading_text)
                    ) and words >= 6:
                        self.faqs.append({"question": self._last_heading_text, "answer": ptext})
                    self._last_heading_consumed = True

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map: Dict[str, str] = {}
        raw_attr_keys = set()
        for k, v in attrs:
            lk = k.lower()
            raw_attr_keys.add(lk)
            attr_map[lk] = "" if v is None else v

        # Implicitly close unclosed <title> or <head> when subsequent metadata/body tags open
        if self._in_title and (t in _TITLE_CLOSE_ON_START_TAGS or t in _HEAD_CLOSE_ON_START_TAGS):
            self._flush_title()
            while self.stack and self.stack[-1] == "title":
                self.stack.pop()
        if (t == "body" or (t in _HEAD_CLOSE_ON_START_TAGS and not self.saw_body)) and "head" in self.stack:
            while self.stack:
                popped = self.stack.pop()
                if popped == "head":
                    break

        if self._in_p and t in _P_CLOSE_ON_START_TAGS:
            self._flush_p()
            while self.stack and self.stack[-1] == "p":
                self.stack.pop()
        if t == "label" and self._label_depth > 0:
            self._label_depth = 0
            while self.stack and self.stack[-1] == "label":
                self.stack.pop()
        elif t in _P_CLOSE_ON_START_TAGS and self._label_depth > 0:
            self._label_depth = 0
            while self.stack and self.stack[-1] == "label":
                self.stack.pop()

        if t not in VOID_ELEMENTS:
            self.stack.append(t)

        if t == "html":
            self.saw_html = True
            if attr_map.get("lang", "").strip():
                self.html_lang = attr_map["lang"].strip()
        elif t == "body":
            self.saw_body = True
            self.body_start_offset = self.getpos()[0]

        if t == "main" or attr_map.get("role", "").strip().lower() == "main":
            self.has_main_landmark = True

        # SPA mount node heuristics
        elem_id = attr_map.get("id", "").strip().lower()
        if elem_id in ("root", "app", "__next", "__nuxt") or "data-reactroot" in raw_attr_keys or "ng-app" in raw_attr_keys:
            self.has_spa_mount = True

        if t == "title" and not self._in_svg:
            self._in_title = True
            self._title_buf = []

        elif t == "meta":
            name = attr_map.get("name", "").strip().lower()
            prop = attr_map.get("property", "").strip().lower()
            content = attr_map.get("content", "").strip()
            if name == "description" and content:
                self.meta_descriptions.append(content)
            elif name in ("robots", "googlebot") and content:
                self.meta_robots.append(content)
            elif name == "viewport":
                self.viewport = content
            if prop.startswith("og:") and content:
                self.og_tags[prop] = content
                if prop == "og:site_name":
                    self.og_site_name = content
                elif prop == "og:image" and not self.logo_url:
                    resolved_logo = safe_urljoin(self.base_url, content)
                    if resolved_logo:
                        self.logo_url = resolved_logo

        elif t == "link":
            rels = {r.lower() for r in attr_map.get("rel", "").split()}
            href = attr_map.get("href", "").strip()
            if "canonical" in rels and "href" in raw_attr_keys:
                if href:
                    resolved = safe_urljoin(self.base_url, href)
                    self.canonical_urls.append(resolved if resolved is not None else href)
                else:
                    self.canonical_urls.append("")
            elif ("icon" in rels or "apple-touch-icon" in rels) and href and not self.logo_url:
                resolved_icon = safe_urljoin(self.base_url, href)
                if resolved_icon:
                    self.logo_url = resolved_icon

        elif t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._active_heading_level = int(t[1])
            self._heading_buf = []

        elif t == "script":
            self.script_tag_count += 1
            stype = attr_map.get("type", "").strip().lower().split(";", 1)[0].strip()
            src = attr_map.get("src", "").strip()
            if src:
                self.script_srcs.append(src)
            if stype == "application/ld+json":
                self._in_json_ld = True
                self._json_ld_buf = []
            else:
                self._in_script = True
                self._script_buf = []

        elif t == "noscript":
            self._in_noscript = True
            self._noscript_buf = []

        elif t == "img":
            self.img_total += 1
            has_alt = "alt" in raw_attr_keys
            alt_val = attr_map.get("alt", "")
            is_decorative_aria = (
                attr_map.get("aria-hidden", "").strip().lower() == "true"
                or attr_map.get("role", "").strip().lower() in ("presentation", "none")
            )
            if has_alt or is_decorative_aria:
                self.img_with_alt += 1
                if has_alt and alt_val.strip() == "":
                    self.img_empty_alt += 1
            else:
                self.img_missing_alt += 1

            if self._active_interactive is not None and alt_val.strip():
                self._active_interactive["has_label"] = True

        elif t == "svg":
            self._in_svg = True
            self._svg_depth += 1
            if attr_map.get("aria-label", "").strip() or attr_map.get("aria-labelledby", "").strip():
                self._svg_has_label = True
                if self._active_interactive is not None:
                    self._active_interactive["has_label"] = True

        elif t == "label":
            self._label_depth += 1
            lbl_for = attr_map.get("for", "").strip()
            if lbl_for:
                self.label_for_ids.add(lbl_for)

        elif t in FORM_CONTROL_TAGS:
            input_type = attr_map.get("type", "text").strip().lower() if t == "input" else t
            if t == "input" and input_type in SKIPPED_INPUT_TYPES:
                pass
            else:
                if self._in_form and input_type != "search":
                    self._current_form_is_search = False
                if self._in_form:
                    self._current_form_inputs += 1
                ctrl_id = attr_map.get("id", "").strip()
                has_inline_label = bool(
                    self._label_depth > 0
                    or attr_map.get("aria-label", "").strip()
                    or attr_map.get("aria-labelledby", "").strip()
                    or attr_map.get("title", "").strip()
                )
                self.form_controls.append({"id": ctrl_id, "inline_labeled": has_inline_label})

        elif t == "form":
            self.forms_count += 1
            self._in_form = True
            action = attr_map.get("action", "").lower()
            role = attr_map.get("role", "").lower()
            cls_id = (attr_map.get("class", "") + " " + attr_map.get("id", "")).lower()
            self._current_form_is_search = role == "search" or "search" in action or "search" in cls_id
            self._current_form_inputs = 0
            self._current_form_offset = self.getpos()[0]

        elif t in ("a", "button"):
            if t == "a":
                self._total_links_seen += 1
            href = attr_map.get("href", "").strip()
            is_real_link = t == "a" and "href" in raw_attr_keys
            has_label = bool(
                attr_map.get("aria-label", "").strip()
                or attr_map.get("aria-labelledby", "").strip()
                or attr_map.get("title", "").strip()
            )
            if t == "button" and attr_map.get("type", "").strip().lower() == "submit" and attr_map.get("value", "").strip():
                has_label = True
            self._active_interactive = {
                "tag": t,
                "href": href,
                "is_real_link": is_real_link,
                "class": attr_map.get("class", ""),
                "text_buf": [],
                "has_label": has_label,
                "line": self.getpos()[0],
                "link_index": self._total_links_seen,
            }

        elif t == "p":
            self._in_p = True
            self._p_buf = []
        elif t in ("ul", "ol"):
            self._in_list = True
            self._list_buf = []
        elif t == "dt":
            self._in_dt = True
            self._dt_buf = []
        elif t == "dd":
            self._in_dd = True
            self._dd_buf = []
        elif t == "details":
            self._in_details = True
            self._details_summary = ""
            self._details_body_buf = []
        elif t == "summary" and self._in_details:
            self._in_summary = True
            self._summary_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in VOID_ELEMENTS:
            return

        if t in self.stack:
            # Pop down to matching tag to stay resilient to unclosed inner tags
            while self.stack:
                popped = self.stack.pop()
                if popped == t:
                    break
                if popped == "p" and self._in_p:
                    self._flush_p()
                elif popped == "label":
                    self._label_depth = max(0, self._label_depth - 1)
                self.unclosed_count += 1

        if t == "title" and self._in_title:
            self._flush_title()
        elif t == "head" and self._in_title:
            self._flush_title()

        elif t in ("h1", "h2", "h3", "h4", "h5", "h6") and self._active_heading_level == int(t[1]):
            level = self._active_heading_level
            self._active_heading_level = None
            htext = _clean_ws("".join(self._heading_buf))
            if htext:
                self.headings.append((level, htext))
                if level in (2, 3):
                    self._last_heading_text = htext
                    self._last_heading_level = level
                    self._last_heading_consumed = False
                    if "?" in htext or QUESTION_PREFIX_RE.match(htext):
                        self.question_headings += 1

        elif t == "script":
            if self._in_json_ld:
                self._in_json_ld = False
                self.json_ld_blocks_count += 1
                raw_block = "".join(self._json_ld_buf).strip()
                if raw_block:
                    try:
                        parsed = json.loads(raw_block)
                        objs = _flatten_json_ld(parsed)
                        self.json_ld_objects.extend(objs)
                        for obj in objs:
                            for tp in _extract_types(obj):
                                if tp not in self.json_ld_types:
                                    self.json_ld_types.append(tp)
                    except (ValueError, TypeError, RecursionError) as exc:
                        self.json_ld_errors.append(str(exc))
            elif self._in_script:
                self._in_script = False
                self.inline_scripts.append("".join(self._script_buf))

        elif t == "noscript" and self._in_noscript:
            self._in_noscript = False
            txt = _clean_ws("".join(self._noscript_buf))
            if txt:
                self.noscript_texts.append(txt)

        elif t == "svg" and self._in_svg:
            self._svg_depth = max(0, self._svg_depth - 1)
            if self._svg_depth == 0:
                self._in_svg = False
                self._svg_has_label = False

        elif t == "label":
            self._label_depth = max(0, self._label_depth - 1)

        elif t == "form":
            self._label_depth = 0
            if self._in_form:
                self._in_form = False
                if (not self._current_form_is_search and self._current_form_inputs >= 1) or self._current_form_inputs > 1:
                    self.lead_forms_count += 1
                    if self._first_lead_form_offset is None or self._current_form_offset < self._first_lead_form_offset:
                        self._first_lead_form_offset = self._current_form_offset

        elif t in ("a", "button") and self._active_interactive is not None and self._active_interactive["tag"] == t:
            item = self._active_interactive
            self._active_interactive = None
            text = _clean_ws("".join(item["text_buf"]))
            href = item["href"]
            has_accessible_name = bool(text or item["has_label"])

            if t == "a" and item["is_real_link"]:
                if not has_accessible_name:
                    self.empty_links_count += 1
                self._process_link(href, text, item["link_index"])
            elif t == "button":
                if not has_accessible_name:
                    self.empty_buttons_count += 1

            # Check CTA candidate
            combined = f"{text} {item['class']}"
            if (text and CTA_KEYWORDS_RE.search(text)) or CTA_CLASS_RE.search(item["class"]):
                self.cta_candidates.append({"text": text or "[cta]", "href": href, "line": item["line"]})

        elif t == "p" and self._in_p:
            self._flush_p()

        elif t in ("ul", "ol") and self._in_list:
            self._in_list = False
            ltext = _clean_ws("".join(self._list_buf))
            if ltext and not self._last_heading_consumed and self._last_heading_level in (2, 3):
                words = len(ltext.split())
                if 15 <= words <= 120:
                    self.answer_capsules += 1
                self._last_heading_consumed = True

        elif t == "dt" and self._in_dt:
            self._in_dt = False
            self._last_dt = _clean_ws("".join(self._dt_buf))
        elif t == "dd" and self._in_dd:
            self._in_dd = False
            dd_text = _clean_ws("".join(self._dd_buf))
            if self._last_dt and dd_text:
                self.faqs.append({"question": self._last_dt, "answer": dd_text})
                self._last_dt = ""

        elif t == "summary" and self._in_summary:
            self._in_summary = False
            self._details_summary = _clean_ws("".join(self._summary_buf))
        elif t == "details" and self._in_details:
            self._in_details = False
            body = _clean_ws("".join(self._details_body_buf))
            if self._details_summary and body:
                self.faqs.append({"question": self._details_summary, "answer": body})

    def _process_link(self, href: str, text: str, link_index: int) -> None:
        if not href:
            return
        lower = href.lower()
        if lower.startswith("tel:"):
            phone = href[4:].strip()
            if phone and phone not in self.tel_links:
                self.tel_links.append(phone)
            return
        if lower.startswith("mailto:"):
            email = href[7:].split("?", 1)[0].strip()
            if email and email not in self.mailto_links:
                self.mailto_links.append(email)
            return
        if lower.startswith(("javascript:", "data:")):
            return
        if href.startswith("#"):
            if link_index <= 10:
                target = lower
                if "skip" in text.lower() or target in ("#main", "#content", "#main-content", "#skip", "#maincontent"):
                    self.has_skip_link = True
            return

        abs_url = safe_urljoin(self.base_url, href)
        if not abs_url:
            return
        parsed = safe_urlsplit(abs_url)
        if parsed is None:
            return
        host_raw = safe_hostname(parsed)
        if parsed.scheme.lower() not in ("http", "https") or not host_raw:
            return
        clean_url = urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path or "/", parsed.query, ""))
        link_host = _strip_www(host_raw)
        if link_host == self.base_host:
            if clean_url not in self._seen_internal_urls:
                self._seen_internal_urls.add(clean_url)
                self.internal_links.append({"url": clean_url, "text": text})
        else:
            if clean_url not in self._seen_external_urls:
                self._seen_external_urls.add(clean_url)
                self.external_links.append(clean_url)
                if any(dom in link_host for dom in SOCIAL_DOMAINS):
                    if clean_url not in self.social_links:
                        self.social_links.append(clean_url)

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_svg:
            # SVG <title> provides accessible name
            if self.stack and self.stack[-1] == "title" and data.strip() and self._active_interactive is not None:
                self._active_interactive["has_label"] = True
            return
        if self._in_title:
            self._title_buf.append(data)
            return
        if self._in_json_ld:
            self._json_ld_buf.append(data)
            return
        if self._in_script:
            self._script_buf.append(data)
            return
        if self._in_noscript:
            self._noscript_buf.append(data)
            return

        if self._ignored_depth():
            return

        if self._active_heading_level is not None:
            self._heading_buf.append(data)
        if self._active_interactive is not None:
            self._active_interactive["text_buf"].append(data)
        if self._in_p:
            self._p_buf.append(data)
        if self._in_list:
            self._list_buf.append(data)
        if self._in_dt:
            self._dt_buf.append(data)
        if self._in_dd:
            self._dd_buf.append(data)
        if self._in_summary:
            self._summary_buf.append(data)
        elif self._in_details:
            self._details_body_buf.append(data)

        self._visible_chunks.append(data)

    def finalize(self, raw_html: str) -> HtmlExtraction:
        self._flush_p()
        visible_text = _clean_ws(" ".join(self._visible_chunks))
        words = visible_text.split() if visible_text else []
        visible_word_count = len(words)
        html_bytes_len = max(1, len(raw_html.encode("utf-8", errors="replace")))
        text_ratio = len(visible_text.encode("utf-8", errors="replace")) / float(html_bytes_len)

        # Resolve deferred <label for="...">
        labeled = 0
        unlabeled = 0
        for ctrl in self.form_controls:
            if ctrl["inline_labeled"] or (ctrl["id"] and ctrl["id"] in self.label_for_ids):
                labeled += 1
            else:
                unlabeled += 1

        # Skipped heading levels
        skipped = 0
        prev_lvl: Optional[int] = None
        for lvl, _txt in self.headings:
            if prev_lvl is not None and (lvl - prev_lvl) > 1:
                skipped += 1
            prev_lvl = lvl

        h1_texts = [txt for lvl, txt in self.headings if lvl == 1]

        # Pixels detection
        all_script_text = "\n".join(self.script_srcs + self.inline_scripts)
        ga4 = bool(GA4_RE.search(all_script_text) or "googletagmanager.com/gtag/js" in all_script_text.lower())
        gtm = bool(GTM_RE.search(all_script_text) or "googletagmanager.com/gtm.js" in all_script_text.lower())
        meta_pixel = bool("fbevents.js" in all_script_text.lower() or "fbq(" in all_script_text.lower())
        google_ads = bool(AW_RE.search(all_script_text))

        # Viewport zoom lock detection
        zoom_locked = False
        max_scale: Optional[float] = None
        if self.viewport:
            vp_lower = self.viewport.lower()
            if re.search(r"user-scalable\s*=\s*(no|0)\b", vp_lower):
                zoom_locked = True
            m_scale = re.search(r"maximum-scale\s*=\s*([0-9]+(?:\.[0-9]+)?)", vp_lower)
            if m_scale:
                try:
                    max_scale = float(m_scale.group(1))
                    if max_scale <= 1.0:
                        zoom_locked = True
                except ValueError:
                    pass

        # Above-fold CTA check (first 55% of raw HTML lines)
        total_lines = max(1, raw_html.count("\n") + 1)
        fold_line = max(1, int(total_lines * 0.55))
        cta_above_fold = any(c["line"] <= fold_line for c in self.cta_candidates) or (
            self._first_lead_form_offset is not None and self._first_lead_form_offset <= fold_line
        )

        # SPA shell detection
        noscript_js_gate = any(
            "enable javascript" in ns.lower() or "javascript is required" in ns.lower() or "requires javascript" in ns.lower()
            for ns in self.noscript_texts
        )
        is_spa_shell = (
            visible_word_count < 50
            and (self.has_spa_mount or noscript_js_gate or self.script_tag_count >= 2)
        ) or (visible_word_count < 20 and len(self.script_srcs) >= 1)

        # Malformed HTML heuristic
        malformed = bool(raw_html.strip()) and (not self.saw_html or not self.saw_body or self.unclosed_count > 10)

        # Enrich logo/address/hours from JSON-LD objects if present
        addresses: List[str] = []
        opening_hours: List[str] = []
        logo_url = self.logo_url
        for obj in self.json_ld_objects:
            if not logo_url and isinstance(obj.get("logo"), str):
                logo_url = obj["logo"].strip()
            elif not logo_url and isinstance(obj.get("logo"), dict) and isinstance(obj["logo"].get("url"), str):
                logo_url = obj["logo"]["url"].strip()
            addr = obj.get("address")
            if isinstance(addr, str) and addr.strip():
                addresses.append(addr.strip())
            elif isinstance(addr, dict):
                parts = []
                for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode", "addressCountry"):
                    raw_part = addr.get(k)
                    if isinstance(raw_part, str) and raw_part.strip():
                        parts.append(raw_part.strip())
                    elif isinstance(raw_part, (int, float)) and not isinstance(raw_part, bool):
                        parts.append(str(raw_part))
                    elif isinstance(raw_part, dict) and isinstance(raw_part.get("name"), str) and raw_part["name"].strip():
                        parts.append(raw_part["name"].strip())
                if parts:
                    addresses.append(", ".join(parts))
            oh = obj.get("openingHours")
            if isinstance(oh, str) and oh.strip():
                opening_hours.append(oh.strip())
            elif isinstance(oh, list):
                for item in oh:
                    if isinstance(item, str) and item.strip():
                        opening_hours.append(item.strip())

        return HtmlExtraction(
            html_lang=self.html_lang,
            title=self.titles[0] if self.titles else "",
            title_count=len(self.titles),
            meta_description=self.meta_descriptions[0] if self.meta_descriptions else "",
            meta_description_count=len(self.meta_descriptions),
            meta_robots=self.meta_robots,
            viewport=self.viewport,
            canonical_urls=self.canonical_urls,
            og_tags=self.og_tags,
            og_site_name=self.og_site_name,
            headings=self.headings,
            h1_texts=h1_texts,
            skipped_headings=skipped,
            has_main_landmark=self.has_main_landmark,
            has_skip_link=self.has_skip_link,
            json_ld_objects=self.json_ld_objects,
            json_ld_types=self.json_ld_types,
            json_ld_errors=self.json_ld_errors,
            json_ld_blocks_count=self.json_ld_blocks_count,
            internal_links=self.internal_links,
            external_links=self.external_links,
            tel_links=self.tel_links,
            mailto_links=self.mailto_links,
            social_links=self.social_links,
            forms_count=self.forms_count,
            lead_forms_count=self.lead_forms_count,
            cta_candidates=self.cta_candidates,
            cta_above_fold=cta_above_fold,
            pixels={
                "ga4": ga4,
                "gtm": gtm,
                "meta_pixel": meta_pixel,
                "google_ads": google_ads,
            },
            img_total=self.img_total,
            img_with_alt=self.img_with_alt,
            img_missing_alt=self.img_missing_alt,
            img_empty_alt=self.img_empty_alt,
            form_controls_total=len(self.form_controls),
            form_controls_labeled=labeled,
            form_controls_unlabeled=unlabeled,
            empty_links_count=self.empty_links_count,
            empty_buttons_count=self.empty_buttons_count,
            viewport_zoom_locked=zoom_locked,
            viewport_max_scale=max_scale,
            visible_text=visible_text,
            visible_word_count=visible_word_count,
            text_to_html_ratio=text_ratio,
            answer_capsules=self.answer_capsules,
            question_headings=self.question_headings,
            is_spa_shell=is_spa_shell,
            malformed_html=malformed,
            script_tag_count=self.script_tag_count,
            faqs=self.faqs[:12],
            first_paragraph=self.first_paragraph,
            addresses=addresses,
            opening_hours=opening_hours,
            logo_url=logo_url,
        )


def parse_html(raw_html: str, base_url: str) -> HtmlExtraction:
    parser = _CiteReadyHTMLParser(base_url=base_url, raw_len=len(raw_html.encode("utf-8", errors="replace")))
    parser.feed(raw_html)
    parser.close()
    return parser.finalize(raw_html)
