from nmwater.core.freshness import full_reread


def test_full_reread_only_on_a_deep_run():
    pol = {"full_reread_kinds": ["gwlevels"]}
    assert full_reread(pol, deep=True) == ["gwlevels"]
    assert full_reread(pol, deep=False) == []
    assert full_reread({}, deep=True) == []
