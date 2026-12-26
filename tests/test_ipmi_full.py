import pytest

from triagelab.core import faults, fru, i2cmap
from triagelab.core.baseline import load_baseline
from triagelab.core.models import PowerState
from triagelab.core.runtime import session
from triagelab.tools.__main__ import run
from triagelab.tools.common import DISCONNECT


@pytest.fixture
def sh(node_store, capsys, monkeypatch):
    monkeypatch.setenv("TRIAGELAB_FAST", "1")

    def _run(ctx, line):
        import shlex

        parts = shlex.split(line)
        code = run(ctx, parts[0], parts[1:], store=node_store)
        out = capsys.readouterr()
        return code, out.out + out.err

    return _run


def inject(store, ftype, target):
    with session(store) as s:
        faults.inject(s.node, ftype, target, s.now)


# encodings


def test_fru_roundtrip_all_records():
    node = load_baseline()
    for f in node.frus:
        img = fru.encode(f)
        assert len(img) == 256
        d = fru.decode(img)
        if f.board:
            assert d.board["serial"] == f.board.serial
        if f.product:
            assert d.product["name"] == f.product.name


def test_fru_checksum_detected():
    img = bytearray(fru.encode(load_baseline().frus[0]))
    img[0x0C] ^= 0xFF
    with pytest.raises(fru.FruError):
        fru.decode(bytes(img))


def test_linear11_roundtrip():
    for v in (0.85, 12.05, 230.0, 422.0, 38.5, -5.0):
        assert abs(i2cmap.from_linear11(i2cmap.linear11(v)) - v) < max(0.01, abs(v) * 0.002)


# i2c tools


def test_i2c_buses_and_dump(sh):
    _, out = sh("bmc", "i2cdetect -l")
    assert [line.split("\t")[0] for line in out.strip().splitlines()] == [
        "i2c-1",
        "i2c-2",
        "i2c-3",
        "i2c-4",
        "i2c-5",
        "i2c-6",
        "i2c-7",
    ]
    _, out = sh("bmc", "i2cdump -y -f 6 0x50")
    assert "Sandbox Compute Node SCN-1" in _ascii(out)
    assert "SBXB0000001" in _ascii(out)
    _, out = sh("bmc", "i2cdump -y 6 0x50")
    assert "busy" in out
    code, _ = sh("host", "i2cget -y 0 0x55 0x00")
    assert code != 0  # no SPD EEPROMs: the memory is soldered


def _ascii(dump: str) -> str:
    # the right-hand text column of an i2cdump, joined into one string
    return "".join(line[-16:] for line in dump.splitlines() if line[:3].endswith(":"))


def test_i2cdump_dead_device_shows_xx(sh, node_store):
    inject(node_store, "i2c_device_dead", "3:0x48")
    _, out = sh("bmc", "i2cdump -y -f 3 0x48 -r 0x00-0x0f")
    assert "00: XX XX XX XX" in out


def test_pmbus_word_reads(sh):
    _, out = sh("bmc", "i2cget -y -f 1 0x58 0x88 w")
    assert abs(i2cmap.from_linear11(int(out.strip(), 16)) - 230) < 2
    _, out = sh("bmc", "i2cget -y -f 4 0x60 0x20")
    assert out.strip() == "0x17"


def test_i2cset(sh):
    code, out = sh("bmc", "i2cset -y -f 5 0x3a 0x40 0x5a")
    assert code == 0
    _, out = sh("bmc", "i2cget -y -f 5 0x3a 0x40")
    assert out.strip() == "0x5a"
    code, out = sh("bmc", "i2cset -y -f 6 0x50 0x10 0x00")
    assert code == 1 and "Write failed" in out
    _, out = sh("bmc", "i2cset -y -f -r 3 0x48 0x00 0x63")
    assert "mismatch" in out  # live sensor register, write doesn't stick


# ipmitool


def test_help_and_vendor(sh):
    _, out = sh("bmc", "ipmitool help")
    for cmd in ("raw", "i2c", "spd", "lan", "chassis", "sdr", "sel", "fru", "dcmi", "user"):
        assert f"\t{cmd} " in out
    code, out = sh("bmc", "ipmitool delloem lcd")
    assert code == 1 and "vendor specific" in out


def test_sdr_variants(sh, node_store, clk):
    _, out = sh("bmc", "ipmitool sdr elist compact")
    assert "PSU Redundancy   | C5h | ok  |  10.1 | Fully Redundant" in out
    _, out = sh("bmc", "ipmitool sdr type Voltage")
    assert "CPU0 Vcore" in out and "Coolant" not in out
    _, out = sh("bmc", "ipmitool sdr entity 30")
    assert out.count("Leak") == 6 and "Coolant Flow" in out
    _, out = sh("bmc", "ipmitool sdr entity 32")
    assert "CPU0 Mem Temp" in out and "CPU1 VDDQ" in out
    inject(node_store, "coolant_flow_low", "CPU0_PLATE")
    clk.advance(20)
    _, out = sh("bmc", "ipmitool sdr elist compact")
    assert "Cooling Status   | A7h | nc  |  30.1 | Flow Low" in out


def test_sensor_thresh_changes_events(sh, clk):
    _, out = sh("bmc", 'ipmitool sensor thresh "Inlet Temp" unc 20')
    assert "Upper Non-Critical threshold to 20.000" in out
    clk.advance(10)
    _, out = sh("bmc", "ipmitool sel elist")
    assert "Inlet Temp | Upper Non-critical going high" in out
    _, out = sh("bmc", 'ipmitool sensor get "Inlet Temp"')
    assert "Upper Non-Critical    : 20.000" in out and "Status                : nc" in out


def test_sel_get_delete_time(sh):
    sh("bmc", "ipmitool event 3")
    _, out = sh("bmc", "ipmitool sel elist last 1")
    assert "Memory #0x53 | Correctable ECC" in out
    rid = int(out.split("|")[0], 16)
    _, out = sh("bmc", f"ipmitool sel get {rid}")
    assert "Sensor Type           : Memory" in out
    sh("bmc", f"ipmitool sel delete {rid}")
    _, out = sh("bmc", "ipmitool sel elist")
    assert "Correctable ECC" not in out
    sh("bmc", 'ipmitool sel time set "01/01/2030 00:00:00"')
    _, out = sh("bmc", "ipmitool sel time get")
    assert out.startswith("01/01/2030 00:00")


def test_chassis_extras(sh, node_store, clk):
    _, out = sh("bmc", "ipmitool chassis policy always-on")
    assert "always-on" in out
    _, out = sh("bmc", "ipmitool chassis status")
    assert "Power Restore Policy : always-on" in out
    sh("bmc", "ipmitool chassis bootdev pxe")
    _, out = sh("bmc", "ipmitool chassis bootparam get 5")
    assert "Force PXE" in out and "BIOS EFI boot" in out
    assert "Boot parameter data: a004000000" in out
    sh("bmc", "ipmitool power cycle")
    _, out = sh("bmc", "ipmitool chassis bootparam get 5")
    assert "No override" in out  # used up by the boot
    assert "Boot parameter data: 2000000000" in out
    from triagelab.console.transcripts import host_boot_lines

    with session(node_store) as s:
        text = "\n".join(t for _, t in host_boot_lines(s.node)[0])
    assert "PXE-E16: No valid offer received." in text
    _, out = sh("bmc", "ipmitool chassis restart_cause")
    assert "chassis power control command" in out


def test_power_alias_from_host(sh, node_store):
    code, out = sh("host", "ipmitool power off")
    assert code == DISCONNECT
    with session(node_store) as s:
        assert s.node.system.power_state is PowerState.OFF
    _, out = sh("bmc", "ipmitool power status")
    assert "off" in out


def test_fru_print_edit_and_dead_eeprom(sh, node_store):
    _, out = sh("bmc", "ipmitool fru print")
    assert out.count("FRU Device Description") == 5
    sh("bmc", "ipmitool fru edit 0 field p 5 RACK-42-U07")
    _, out = sh("bmc", "ipmitool fru print 0")
    assert "Product Asset Tag     : RACK-42-U07" in out
    _, out = sh("bmc", "ipmitool dcmi asset_tag")
    assert "RACK-42-U07" in out
    inject(node_store, "i2c_device_dead", "3:0x50")
    _, out = sh("bmc", "ipmitool fru print 1")
    assert "Device not present" in out


def test_users_and_lan_login(sh):
    _, out = sh("bmc", "ipmitool user list 1")
    assert "admin            true    true       true       ADMINISTRATOR" in out
    code, _ = sh("bmc", "ipmitool -I lanplus -H 192.0.2.10 -U operator -P operator1 power status")
    assert code == 1  # operator is disabled by default
    sh("bmc", "ipmitool user enable 3")
    code, out = sh("bmc", "ipmitool -I lanplus -H 192.0.2.10 -U operator -P operator1 power status")
    assert code == 0 and "Chassis Power is on" in out
    _, out = sh("bmc", "ipmitool user test 2 16 admin")
    assert "Success" in out


def test_lan_set(sh):
    sh("bmc", "ipmitool lan set 1 ipaddr 192.0.2.77")
    _, out = sh("bmc", "ipmitool lan print 1")
    assert "IP Address              : 192.0.2.77" in out
    code, out = sh("bmc", "ipmitool lan set 1 ipaddr 999.1.1.1")
    assert code == 1 and "Invalid IP" in out
    sh("bmc", "ipmitool lan set 1 ipsrc dhcp")
    _, out = sh("bmc", "ipmitool lan print")
    assert "DHCP Address" in out and "IP Address              : 0.0.0.0" in out
    code, _ = sh("bmc", "ipmitool -I lanplus -H 192.0.2.10 -U admin -P admin mc info")
    assert code == 1  # nothing answers on the old address any more


def test_raw_i2c_spd(sh):
    _, out = sh("bmc", "ipmitool raw 0x06 0x01")
    assert out.strip().startswith("20 01 01 04")
    _, out = sh("bmc", "ipmitool raw 0x04 0x2d 0x01")
    assert out.strip().startswith("18 c0")
    code, out = sh("bmc", "ipmitool raw 0x2e 0x01")
    assert code == 1 and "rsp=0xc1" in out
    _, out = sh("bmc", "ipmitool i2c bus=3 0x90 1 0x00")
    assert out.strip().endswith("18")
    _, out = sh("bmc", "ipmitool i2c bus=3 0x48 1 0x00")
    assert "NAK" in out  # 7-bit address given where 8-bit is expected
    _, out = sh("bmc", "ipmitool spd 0 0xa0")
    assert "NAK" in out  # soldered LPDDR5X has no SPD EEPROM to read


def test_dcmi_and_misc(sh):
    _, out = sh("bmc", "ipmitool dcmi power reading")
    assert "Instantaneous power reading" in out
    sh("bmc", "ipmitool dcmi power set_limit limit 350")
    sh("bmc", "ipmitool dcmi power activate")
    _, out = sh("bmc", "ipmitool dcmi power get_limit")
    assert "Power Limit Active" in out and "350 Watts" in out
    for line in (
        "mc guid",
        "mc selftest",
        "mc watchdog get",
        "mc getenables",
        "channel info 1",
        "channel getaccess 1 2",
        "session info active",
        "sol info",
        "pef status",
        "pef info",
        "dcmi discover",
        "dcmi sensors",
        "dcmi get_temp_reading",
        "chassis poh",
        "chassis selftest",
        "lan stats get 1",
        "user summary",
        "sdr info",
        "sdr type list",
    ):
        code, out = sh("bmc", f"ipmitool {line}")
        assert code == 0 and out.strip(), line


def test_sol_disabled(sh):
    sh("bmc", "ipmitool sol set enabled false")
    code, out = sh("bmc", "ipmitool sol activate")
    assert code == 1 and "SOL payload disabled" in out


def test_exec(sh, tmp_path):
    f = tmp_path / "cmds.txt"
    f.write_text("# comment\npower status\nmc guid\nquit\nsel clear\n")
    _, out = sh("bmc", f"ipmitool exec {f}")
    assert "Chassis Power is on" in out and "System GUID" in out and "Clearing" not in out


def test_bmc_console_login_uses_user_table(node_store, sh, monkeypatch):
    from triagelab.console import console as con

    assert con._check_password(node_store, "bmc", "admin", "admin")
    assert con._check_password(node_store, "host", "host", "host")
    assert not con._check_password(node_store, "host", "admin", "admin")
    sh("bmc", "ipmitool user set password 2 n3wpass")
    assert not con._check_password(node_store, "bmc", "admin", "admin")
    assert con._check_password(node_store, "bmc", "admin", "n3wpass")


def test_cooling_chips_on_bus5(sh, node_store, clk):
    _, out = sh("bmc", "i2cdetect -y 5")
    assert "UU" in out
    _, out = sh("bmc", "i2cget -y -f 5 0x3a 0x10")
    assert out.strip() == "0x10"  # 1.6 L/min * 10
    _, out = sh("bmc", "i2cget -y -f 5 0x2c 0x02")
    assert out.strip() == "0x06"  # six leak channels
    inject(node_store, "coolant_leak", "CPU1_PLATE")
    clk.advance(5)
    _, out = sh("bmc", "i2cget -y -f 5 0x2c 0x00")
    assert out.strip() == "0x02"  # channel 1 wet
    _, out = sh("bmc", "i2cget -y -f 5 0x2c 0x11")
    assert out.strip() == "0x12"
    _, out = sh("bmc", "ipmitool raw 0x04 0x2d 0x30")
    assert out.split()[0] == "10"  # flow raw reading, L/min * 10 in hex


def test_uname_and_hostname_are_the_lab_box(sh, node_store):
    assert sh("host", "uname -n") == (0, "node01\n")
    code, out = sh("host", "uname -a")
    assert code == 0 and out.startswith("Linux node01 6.8.0-sbx") and "x86_64" in out
    assert sh("bmc", "hostname") == (0, "node01-bmc\n")
    code, out = sh("bmc", "uname -rm")
    assert out == "6.6.0-sbx-bmc armv7l\n"
    assert sh("host", "uname -q")[0] == 1
