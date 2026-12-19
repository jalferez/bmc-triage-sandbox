from typer.testing import CliRunner

from triagelab.cli.main import app
from triagelab.core import actions, guide
from triagelab.core.models import PowerState
from triagelab.core.runtime import session

runner = CliRunner(env={"COLUMNS": "200"})


def lab(*args):
    return runner.invoke(app, list(args))


def test_map_draws_both_computers_and_every_bus(node_store):
    r = lab("map")
    assert r.exit_code == 0, r.output
    for word in ("BMC", "HOST", "KCS", "SOL", "POST", "STANDBY", "MAIN"):
        assert word in r.output, word
    for bus in range(1, 7):
        assert f"bus {bus}:" in r.output
    for slot in ("SLOT1", "SLOT2", "SLOT3"):
        assert slot in r.output


def test_map_lines_up(node_store):
    with session(node_store) as s:
        lines = guide.node_map(s.node)
    # box rows all the same width, and nothing wider than a normal terminal
    boxes = [ln for ln in lines if ln.startswith(("|", "+"))]
    assert len({len(ln) for ln in boxes}) == 1
    assert max(map(len, lines)) <= 100


def test_map_follows_the_node(node_store):
    with session(node_store) as s:
        s.node.system.power_state = PowerState.OFF
        lines = "\n".join(guide.node_map(s.node))
    assert "[Off]" in lines


def test_every_part_has_an_explanation(node_store):
    with session(node_store) as s:
        parts = list(actions.hw_targets(s.node))
        for part in [*parts, "BMC", "HOST", "MEMORY", "CPU1_MEM3", "slot2"]:
            info = guide.part_info(s.node, part)
            assert info is not None, part
            assert info.what and info.seen_by and info.check and info.hands_on, part


def test_map_one_part(node_store):
    r = lab("map", "PSU1")
    assert r.exit_code == 0, r.output
    assert "PMBus" in r.output and "Hot-swap" in r.output
    r = lab("map", "slot2")
    assert r.exit_code == 0 and "lspci" in r.output and "power off" in r.output
    r = lab("map", "BMC")
    assert r.exit_code == 0 and "standby" in r.output


def test_map_unknown_part(node_store):
    r = lab("map", "FLUX_CAPACITOR")
    assert r.exit_code == 1
    assert "lab hw parts" in r.output


def test_guide_lists_symptoms_and_rule_one(node_store):
    r = lab("guide")
    assert r.exit_code == 0
    assert "sel elist" in r.output
    for i, sym in enumerate(guide.SYMPTOMS, 1):
        assert f"{i}. {sym.title}" in r.output


def test_guide_one_symptom(node_store):
    r = lab("guide", "3")
    assert r.exit_code == 0
    assert guide.SYMPTOMS[2].title in r.output
    assert "Start at:" in r.output and "Usual causes" in r.output
    assert lab("guide", "0").exit_code == 1
    assert lab("guide", str(len(guide.SYMPTOMS) + 1)).exit_code == 1


def test_every_symptom_says_where_to_start():
    for sym in guide.SYMPTOMS:
        assert sym.start.split()[0].rstrip(".,:") in ("BMC", "Host", "HOST", "Both", "Your"), sym
        assert sym.steps and sym.causes


def test_map_and_guide_work_during_a_skills_test(node_store):
    assert lab("test", "start", "--count", "3", "--seed", "5", "-y").exit_code == 0
    assert lab("map").exit_code == 0
    assert lab("map", "PSU2").exit_code == 0
    assert lab("guide", "1").exit_code == 0
