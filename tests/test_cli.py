import json

from typer.testing import CliRunner

from triagelab.cli.main import app

runner = CliRunner()


def test_status_before_init_fails(store):
    r = runner.invoke(app, ["status"])
    assert r.exit_code == 1
    assert "lab init" in r.output


def test_init_status_reset(store):
    r = runner.invoke(app, ["init"])
    assert r.exit_code == 0, r.output
    r = runner.invoke(app, ["status"])
    assert r.exit_code == 0
    assert "node01" in r.output and "OSRunning" in r.output

    # second init refuses without --force
    assert runner.invoke(app, ["init"]).exit_code == 1
    assert runner.invoke(app, ["init", "--force"]).exit_code == 0
    assert runner.invoke(app, ["reset", "--yes"]).exit_code == 0


def test_state_dump(store):
    runner.invoke(app, ["init"])
    r = runner.invoke(app, ["debug", "state", "pcie"])
    assert r.exit_code == 0
    devices = json.loads(r.output)["devices"]
    assert any(d["slot"] == "SLOT2" for d in devices)
    assert runner.invoke(app, ["debug", "state", "bogus"]).exit_code == 2


def test_power_hw_fault_flow(store):
    runner.invoke(app, ["init"])
    r = runner.invoke(app, ["fault", "inject", "pcie_link_degrade", "SLOT2", "-p", "width=8"])
    assert r.exit_code == 0, r.output
    r = runner.invoke(app, ["hw", "reseat", "SLOT2"])
    assert "Refused" in r.output
    assert runner.invoke(app, ["power", "force-off"]).exit_code == 0
    assert runner.invoke(app, ["power", "force-off"]).exit_code == 1  # already off
    assert "Reseated SLOT2" in runner.invoke(app, ["hw", "reseat", "SLOT2"]).output
    assert "resolved" in runner.invoke(app, ["fault", "list"]).output
    assert runner.invoke(app, ["power", "bogus"]).exit_code == 2


def test_debug_sensors_and_log(store):
    runner.invoke(app, ["init"])
    r = runner.invoke(app, ["debug", "sensors"])
    assert r.exit_code == 0 and "Inlet Temp" in r.output
    r = runner.invoke(app, ["debug", "log", "sel"])
    assert "firmware started" in r.output
