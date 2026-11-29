"""bb-release-notes.py: the upgrade page the release PR writes."""
from conftest import load_script

rn = load_script("bb-release-notes")


def test_the_upgrade_steps_use_upgrade_to_with_a_plan_first():
    text = rn.notes("4.1.1", "4.2.0", None, None, [], [])
    steps = text.split("## Upgrading a site", 1)[1]
    assert "upgrade --site <site>.yaml --to 4.2.0 --plan" in steps
    assert "upgrade --site <site>.yaml --to 4.2.0\n" in steps
    assert "bb-install.py install" not in steps
    assert "Velero" in steps and "bb-fleet.py" in steps
