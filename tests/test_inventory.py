import re

from conftest import ReplayFirecrawl
from test_discovery import TODAY, session  # noqa: F401  (pytest fixture)

from cwc.config import load_site
from cwc.discovery.run import discover_site, start_run
from cwc.inventory import inventory, sample_included


def discover(session, slug):  # noqa: F811
    run = start_run(session, kind="discover", today=TODAY)
    discover_site(session, load_site(slug), ReplayFirecrawl(), run)
    session.commit()


def test_inventory_totals_add_up_per_vendor(session):  # noqa: F811
    discover(session, "cohesity")
    inv = inventory(session)["cohesity"]
    assert inv.total == 2272
    assert inv.included + inv.excluded == inv.total
    assert sum(inv.included_by_type.values()) == inv.included
    assert sum(inv.excluded_by_reason.values()) == inv.excluded
    assert inv.excluded_by_reason["login_or_form"] >= 162
    assert inv.included_by_type["press"] == 419


def test_sample_is_reproducible_and_only_included(session):  # noqa: F811
    discover(session, "rubrik")
    first = sample_included(session, "rubrik", n=30, seed=7)
    again = sample_included(session, "rubrik", n=30, seed=7)
    assert [u.url for u in first] == [u.url for u in again]
    assert len(first) == 30 and all(u.decision == "include" for u in first)
    assert not any(re.match(r"https://www\.rubrik\.com/(de|fr|ja|it|nl|id|tr_tr)/", u.url) for u in first)
