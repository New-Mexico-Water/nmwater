"""catalog/reservoir_operations.yaml: every entry says what a document records, with a known status and a source that can be opened."""

import yaml

from nmwater.derived import reservoirs as rv


def test_every_entry_has_a_known_status_a_description_and_linked_sources():
    doc = yaml.safe_load(rv.OPERATIONS.read_text())
    registry = yaml.safe_load(rv.REGISTRY.read_text())["reservoirs"]
    assert all(s["url"].startswith("https://") and s["title"] for s in doc["sources"].values())
    for key, entry in doc["reservoirs"].items():
        assert key in registry, key
        assert len({(o["year"], o["kind"]) for o in entry["years"]}) == len(entry["years"]), key
        for o in entry["years"]:
            assert o["status"] in rv.OPERATION_STATUS and o["what"] and o["kind"], (key, o)
            assert o["sources"] and set(o["sources"]) <= set(doc["sources"]), (key, o["year"])
            assert o["slug"] and o["title"] and o["evidence"] in ("report", "news"), (key, o["year"])
            if o.get("start"):
                assert o["start"].year == o["year"] and (not o.get("end") or o["start"] < o["end"]), (key, o["year"])
            if o["status"] in rv.PAGE_STATUS and o.get("start"):         # an entry with a page of its own says who, why, and what is not known
                assert o.get("who") and o.get("why") and o["kind"] in doc["kinds"], (key, o["year"])
                if o["evidence"] == "news":
                    assert o.get("not_stated"), (key, o["year"])
        slugs = [o["slug"] for o in entry["years"]]
        assert len(slugs) == len(set(slugs)), key


def test_labels_say_what_happened_and_how_sure_it_is_and_a_reservoir_without_entries_has_none():
    labels = rv.operation_labels(rv.operations("cochiti")[0])
    assert labels[2010] == "spring pulse (carried out)" and labels[2009] == "spring pulse (not confirmed)" and "spring pulse (approved, not carried out)" in labels[2013] and "sediment plug (occurred)" in labels[2013]
    assert 2005 not in labels and 2023 not in labels          # large rises from flood operations are not labelled: only documents label a year
    assert rv.operations("heron") == ([], rv.operations("cochiti")[1], "")
