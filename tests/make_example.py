"""Rebuild examples/sample_feed.xml from the saved fixture page (offline, no network)."""
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import site_to_feed as s2f  # noqa: E402
from fakeweb import FakeSession, standard_routes  # noqa: E402

NOW = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.timezone.utc)


def main():
    rules = s2f.load_rules(os.path.join(ROOT, "examples", "sample_rules.json"))
    fetcher = s2f.Fetcher(rules.contact, session=FakeSession(standard_routes()),
                          sleep=lambda seconds: None)
    items, notes, data = s2f.run(rules, fetcher, now=NOW)
    s2f.write_atomic(os.path.join(ROOT, "examples", "sample_feed.xml"), data)
    print(f"Wrote {len(items)} item(s) to examples/sample_feed.xml; notes: {len(notes)}")


if __name__ == "__main__":
    main()
