"""Read-only views of the URL inventory: totals per vendor and random samples for review."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cwc.models import Url, Vendor


@dataclass
class VendorInventory:
    total: int = 0
    included: int = 0
    excluded: int = 0
    included_by_type: Counter = field(default_factory=Counter)
    excluded_by_reason: Counter = field(default_factory=Counter)


def inventory(session: Session) -> dict[str, VendorInventory]:
    rows = session.execute(
        select(Vendor.slug, Url.decision, Url.exclude_reason, Url.page_type, func.count())
        .join(Vendor)
        .group_by(Vendor.slug, Url.decision, Url.exclude_reason, Url.page_type)
    )
    result: dict[str, VendorInventory] = {}
    for slug, decision, reason, page_type, count in rows:
        inv = result.setdefault(slug, VendorInventory())
        inv.total += count
        if decision == "include":
            inv.included += count
            inv.included_by_type[page_type or "other"] += count
        else:
            inv.excluded += count
            inv.excluded_by_reason[reason or "unknown"] += count
    return result


def sample_included(session: Session, vendor_slug: str, n: int = 30, seed: int = 0) -> list[Url]:
    """A reproducible random sample of included URLs, for the manual acceptance check."""
    urls = list(
        session.scalars(
            select(Url).join(Vendor).where(Vendor.slug == vendor_slug, Url.decision == "include").order_by(Url.url_norm)
        )
    )
    return random.Random(seed).sample(urls, min(n, len(urls)))
