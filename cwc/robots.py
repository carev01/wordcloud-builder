"""robots.txt matcher following RFC 9309, including the * and $ wildcards.

Python's urllib.robotparser ignores wildcards, and Veeam's rules depend on them.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit


class Robots:
    def __init__(self, text: str = "") -> None:
        self.groups: dict[str, list[tuple[bool, str]]] = {}
        self.delays: dict[str, float] = {}
        self.sitemaps: list[str] = []
        agents: list[str] = []
        in_rules = False
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            field, value = (part.strip() for part in line.split(":", 1))
            field = field.lower()
            if field == "user-agent":
                if in_rules:
                    agents, in_rules = [], False
                agents.append(value.lower())
                self.groups.setdefault(value.lower(), [])
            elif field in ("allow", "disallow"):
                in_rules = True
                if value:
                    for agent in agents:
                        self.groups[agent].append((field == "allow", value))
            elif field == "crawl-delay":
                in_rules = True
                try:
                    for agent in agents:
                        self.delays[agent] = float(value)
                except ValueError:
                    pass
            elif field == "sitemap":
                self.sitemaps.append(value)

    @staticmethod
    def looks_like_robots(text: str) -> bool:
        """True when the body is a robots file and not an HTML error or block page."""
        return bool(re.search(r"(?im)^\s*(user-agent|sitemap|disallow)\s*:", text))

    @staticmethod
    def _pattern(rule: str) -> re.Pattern:
        anchored = rule.endswith("$")
        body = ".*".join(re.escape(part) for part in rule.rstrip("$").split("*"))
        return re.compile("^" + body + ("$" if anchored else ""))

    def crawl_delay(self, agent: str = "*") -> float | None:
        """Seconds the site asks crawlers to leave between requests, if it says."""
        return self.delays.get(agent.lower(), self.delays.get("*"))

    def allows(self, url: str, agent: str = "*") -> bool:
        """The longest matching rule wins; Allow wins a tie; no match means allowed."""
        parts = urlsplit(url)
        target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        rules = self.groups.get(agent.lower())
        if rules is None:
            rules = self.groups.get("*", [])
        best = (-1, True)
        for allow, rule in rules:
            if self._pattern(rule).match(target):
                best = max(best, (len(rule), allow))
        return best[1]
