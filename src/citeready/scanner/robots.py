from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from citeready.scanner.fetcher import ConnectionFactoryFn, fetch_url
from citeready.scanner.types import RobotsResult
from citeready.scanner.url_guard import ResolveHostFn, safe_urljoin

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

LIVE_SEARCH_BOTS: Tuple[str, ...] = (
    "OAI-SearchBot",
    "ChatGPT-User",
    "PerplexityBot",
    "Claude-SearchBot",
)


def _normalize_robots_pattern(pattern: str) -> Tuple[str, bool]:
    anchored_end = pattern.endswith("$")
    raw_core = pattern[:-1] if anchored_end else pattern
    collapsed: List[str] = []
    prev_star = False
    for ch in raw_core:
        if ch == "*":
            if not prev_star:
                collapsed.append("*")
                prev_star = True
        else:
            collapsed.append(ch)
            prev_star = False
    return "".join(collapsed), anchored_end


def _match_robots_pattern(core: str, anchored_end: bool, path: str) -> bool:
    """Deterministic O(N*M) iterative two-pointer glob matcher (RFC 9309 '*' and trailing '$')."""
    m = len(core)
    n = len(path)
    if not anchored_end and m == 0:
        return True

    pi = 0
    si = 0
    star_pi = -1
    star_si = -1

    while si < n:
        if pi < m and core[pi] == "*":
            star_pi = pi
            star_si = si
            pi += 1
            if not anchored_end and pi == m:
                return True
        elif pi < m and core[pi] == path[si]:
            pi += 1
            si += 1
            if not anchored_end and pi == m:
                return True
        elif star_pi != -1:
            pi = star_pi + 1
            star_si += 1
            si = star_si
        else:
            return False

    while pi < m and core[pi] == "*":
        pi += 1
    return pi == m


def _is_html_body(content_type: str, text: str) -> bool:
    ct = (content_type or "").lower()
    if "text/html" in ct or "application/xhtml" in ct:
        return True
    head = text.lstrip()[:128].lower()
    return head.startswith("<!doctype html") or head.startswith("<html")


def parse_robots_txt(
    raw_text: str,
    target_path: str = "/",
) -> Tuple[Dict[str, str], List[str], List[str], List[str], bool, bool]:
    """Parse robots.txt per RFC 9309 for the 8 AI bots."""
    clean_text = raw_text.lstrip("\ufeff")
    if not target_path.startswith("/"):
        target_path = "/" + target_path

    # Each group: (agents_lower: list[str], rules: list[tuple[bool_is_allow, str_pattern, tuple[str_core, bool_anchored]]])
    groups: List[Tuple[List[str], List[Tuple[bool, str, Tuple[str, bool]]]]] = []
    current_agents: List[str] = []
    current_rules: List[Tuple[bool, str, Tuple[str, bool]]] = []
    seen_non_ua_in_group = False
    sitemaps: List[str] = []
    seen_sitemaps = set()

    for raw_line in clean_text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            if current_agents and (current_rules or seen_non_ua_in_group):
                groups.append((current_agents, current_rules))
                current_agents = []
                current_rules = []
                seen_non_ua_in_group = False
            continue

        if ":" not in line:
            continue
        field, value = line.split(":", 1)
        directive = field.strip().lower()
        val = value.strip()

        if directive == "sitemap":
            if val and val not in seen_sitemaps:
                seen_sitemaps.add(val)
                sitemaps.append(val)
            continue

        if directive == "user-agent":
            if seen_non_ua_in_group and current_agents:
                groups.append((current_agents, current_rules))
                current_agents = []
                current_rules = []
                seen_non_ua_in_group = False
            if val:
                current_agents.append(val.lower())
        elif directive in ("allow", "disallow"):
            seen_non_ua_in_group = True
            if not current_agents:
                continue
            if directive == "disallow" and val == "":
                # Empty Disallow means allow all per RFC 9309
                continue
            if directive == "allow" and val == "":
                continue
            pattern = val if val.startswith("/") or val.startswith("*") else "/" + val
            current_rules.append((directive == "allow", pattern, _normalize_robots_pattern(pattern)))
        else:
            if current_agents:
                seen_non_ua_in_group = True

    if current_agents:
        groups.append((current_agents, current_rules))

    wildcard_rules: List[Tuple[bool, str, Tuple[str, bool]]] = []
    for agents, rules in groups:
        if "*" in agents:
            wildcard_rules.extend(rules)

    def _eval_rules(rules: List[Tuple[bool, str, Tuple[str, bool]]], path: str) -> Optional[bool]:
        best_len = -1
        best_allow: Optional[bool] = None
        for is_allow, pat, (core, anchored_end) in rules:
            if _match_robots_pattern(core, anchored_end, path):
                plen = len(pat.encode("utf-8"))
                if plen > best_len or (plen == best_len and is_allow and not best_allow):
                    best_len = plen
                    best_allow = is_allow
        return best_allow

    has_wildcard_disallow_all = False
    if wildcard_rules:
        res_root = _eval_rules(wildcard_rules, "/")
        if res_root is False:
            has_wildcard_disallow_all = True

    bot_statuses: Dict[str, str] = {}
    allowed_bots: List[str] = []
    blocked_bots: List[str] = []
    explicit_ai_rules = False

    for bot in AI_BOTS:
        bot_l = bot.lower()
        explicit_rules: List[Tuple[bool, str, Tuple[str, bool]]] = []
        matched_explicit = False
        for agents, rules in groups:
            if bot_l in agents:
                matched_explicit = True
                explicit_rules.extend(rules)

        if matched_explicit:
            explicit_ai_rules = True
            decision = _eval_rules(explicit_rules, target_path)
            if decision is False:
                bot_statuses[bot] = "blocked_explicit"
                blocked_bots.append(bot)
            else:
                bot_statuses[bot] = "allowed_explicit"
                allowed_bots.append(bot)
        elif wildcard_rules:
            decision = _eval_rules(wildcard_rules, target_path)
            if decision is False:
                bot_statuses[bot] = "blocked_wildcard"
                blocked_bots.append(bot)
            else:
                bot_statuses[bot] = "allowed_wildcard"
                allowed_bots.append(bot)
        else:
            bot_statuses[bot] = "allowed_default"
            allowed_bots.append(bot)

    return (
        bot_statuses,
        blocked_bots,
        allowed_bots,
        sitemaps,
        has_wildcard_disallow_all,
        explicit_ai_rules,
    )


def fetch_and_parse_robots(
    origin: str,
    *,
    target_path: str = "/",
    allow_private_networks: bool = False,
    timeout_s: float = 5.0,
    max_bytes: int = 524_288,
    resolve_host: Optional[ResolveHostFn] = None,
    connection_factory: Optional[ConnectionFactoryFn] = None,
) -> RobotsResult:
    robots_url = safe_urljoin(origin.rstrip("/") + "/", "robots.txt") or (origin.rstrip("/") + "/robots.txt")
    res = fetch_url(
        robots_url,
        allow_private_networks=allow_private_networks,
        timeout_s=timeout_s,
        max_bytes=max_bytes,
        resolve_host=resolve_host,
        connection_factory=connection_factory,
    )

    if res.error_type or res.http_status >= 500 or res.http_status == 0:
        return RobotsResult(
            found=False,
            http_status=res.http_status,
            raw_text="",
            bot_statuses={b: "unknown_fetch_error" for b in AI_BOTS},
            blocked_bots=[],
            allowed_bots=[],
            sitemaps=[],
            error_type=res.error_type or f"http_{res.http_status}",
        )

    if res.http_status != 200 or _is_html_body(res.content_type, res.body_text):
        return RobotsResult(
            found=False,
            http_status=res.http_status,
            raw_text="",
            bot_statuses={b: "allowed_default" for b in AI_BOTS},
            blocked_bots=[],
            allowed_bots=list(AI_BOTS),
            sitemaps=[],
        )

    (
        bot_statuses,
        blocked_bots,
        allowed_bots,
        sitemaps,
        has_wildcard_disallow_all,
        explicit_ai_rules,
    ) = parse_robots_txt(res.body_text, target_path=target_path)

    return RobotsResult(
        found=True,
        http_status=res.http_status,
        raw_text=res.body_text,
        bot_statuses=bot_statuses,
        blocked_bots=blocked_bots,
        allowed_bots=allowed_bots,
        sitemaps=sitemaps,
        has_wildcard_disallow_all=has_wildcard_disallow_all,
        explicit_ai_rules=explicit_ai_rules,
    )
