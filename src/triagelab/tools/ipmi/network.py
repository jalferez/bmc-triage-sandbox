"""ipmitool lan / user / channel / session."""

from __future__ import annotations

import ipaddress

from triagelab.core.models import IpmiUser
from triagelab.tools.common import Usage
from triagelab.tools.ipmi.common import PRIVS, Cmd, bool_text, need, parse_num

LAN_CHANNEL = 1


def _ip(text: str) -> str:
    try:
        return str(ipaddress.IPv4Address(text))
    except ValueError:
        raise Usage(f"Invalid IP address: {text}") from None


def _channel(c: Cmd, i: int) -> int:
    ch = parse_num(c.arg(i, str(LAN_CHANNEL)), "channel")
    if ch != LAN_CHANNEL:
        raise Usage(f"Channel {ch} is not a LAN channel")
    return ch


def lan_print(c: Cmd) -> list[str]:
    m = c.node.manager
    src = "Static Address" if m.ip_source == "static" else "DHCP Address"
    vlan = "Disabled" if m.vlan_id is None else str(m.vlan_id)
    return [
        "Set in Progress         : Set Complete",
        "Auth Type Support       : MD5 PASSWORD ",
        "Auth Type Enable        : Callback : MD5 PASSWORD ",
        "                        : User     : MD5 PASSWORD ",
        "                        : Operator : MD5 PASSWORD ",
        "                        : Admin    : MD5 PASSWORD ",
        "                        : OEM      : ",
        f"IP Address Source       : {src}",
        f"IP Address              : {m.ip_address}",
        f"Subnet Mask             : {m.netmask}",
        f"MAC Address             : {m.mac_address}",
        "SNMP Community String   : public",
        "IP Header               : TTL=0x40 Flags=0x40 Precedence=0x00 TOS=0x10",
        "BMC ARP Control         : ARP Responses Enabled, Gratuitous ARP Disabled",
        f"Default Gateway IP      : {m.gateway}",
        f"Default Gateway MAC     : {m.gateway_mac}",
        "Backup Gateway IP       : 0.0.0.0",
        "Backup Gateway MAC      : 00:00:00:00:00:00",
        f"802.1q VLAN ID          : {vlan}",
        "802.1q VLAN Priority    : 0",
        "RMCP+ Cipher Suites     : 3,17",
        "Cipher Suite Priv Max   : aaXXXXXXXXXXXXX",
        "                        :     X=Cipher Suite Unused",
        "                        :     c=CALLBACK",
        "                        :     u=USER",
        "                        :     o=OPERATOR",
        "                        :     a=ADMIN",
        "                        :     O=OEM",
        "Bad Password Threshold  : Not Available",
    ]


LAN_USAGE = """\
usage: lan <command> [option]
   print [<channel>]
   set <channel> ipaddr <x.x.x.x>
   set <channel> netmask <x.x.x.x>
   set <channel> defgw ipaddr <x.x.x.x>
   set <channel> ipsrc <static|dhcp>
   set <channel> vlan id <off|1-4094>
   set <channel> access <on|off>
   stats get [<channel>]"""


def lan_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0, "print")
    m = c.node.manager
    if sub == "print":
        _channel(c, 1)
        return lan_print(c)
    if sub == "stats" and c.arg(1) == "get":
        _channel(c, 2)
        up = int((c.s.now - (m.booted_at or c.s.now)).total_seconds())
        return [
            f"IP Rx Packet              : {up * 3}",
            "IP Rx Header Errors       : 0",
            "IP Rx Address Errors      : 0",
            "IP Rx Fragmented          : 0",
            f"IP Tx Packet              : {up * 2}",
            "UDP Rx Packet             : 0",
            f"RMCP Rx Valid             : {up // 30}",
            "UDP Proxy Packet Received : 0",
            "UDP Proxy Packet Dropped  : 0",
        ]
    if sub != "set" or len(c.args) < 4:
        raise Usage(LAN_USAGE)
    _channel(c, 1)
    what, val = c.arg(2), c.arg(3)
    if what == "ipaddr":
        m.ip_address = _ip(val)
        return [f"Setting LAN IP Address to {m.ip_address}"]
    if what == "netmask":
        m.netmask = _ip(val)
        return [f"Setting LAN Subnet Mask to {m.netmask}"]
    if what == "defgw" and val == "ipaddr":
        m.gateway = _ip(c.arg(4))
        return [f"Setting LAN Default Gateway IP to {m.gateway}"]
    if what == "ipsrc":
        need(val in ("static", "dhcp"), "ipsrc must be static or dhcp")
        m.ip_source = val
        if val == "dhcp":
            m.ip_address = "0.0.0.0"  # nobody hands out leases in the sandbox
        return [f"Setting LAN IP Address Source to {val}"]
    if what == "vlan" and val == "id":
        v = c.arg(4)
        if v == "off":
            m.vlan_id = None
            return ["Disabling 802.1q VLAN"]
        vid = parse_num(v, "VLAN id")
        need(1 <= vid <= 4094, "VLAN ID must be between 1 and 4094")
        m.vlan_id = vid
        return [f"Setting 802.1q VLAN ID to {vid}"]
    if what == "access":
        need(val in ("on", "off"), "access must be on or off")
        m.lan_access = val == "on"
        return [f"Set Channel Access for channel {LAN_CHANNEL} was successful."]
    raise Usage(LAN_USAGE)


# user


def _user(c: Cmd, raw: str) -> IpmiUser:
    uid = parse_num(raw, "user id")
    for u in c.node.manager.users:
        if u.id == uid:
            return u
    raise Usage(f"Invalid user ID: {uid}. Valid range is 1-{len(c.node.manager.users)}")


def user_list(c: Cmd) -> list[str]:
    out = ["ID  Name             Callin  Link Auth  IPMI Msg   Channel Priv Limit"]
    for u in c.node.manager.users:
        out.append(
            f"{u.id:<4}{u.name:<17}{'true':<8}{bool_text(u.link_auth):<11}"
            f"{bool_text(u.ipmi_msg):<11}{u.privilege}"
        )
    return out


USER_USAGE = """\
User Commands:
   summary      [<channel number>]
   list         [<channel number>]
   set name     <user id> <username>
   set password <user id> [<password>]
   disable      <user id>
   enable       <user id>
   priv         <user id> <privilege level> [<channel number>]
                Privilege levels:
                 * 0x1 - Callback
                 * 0x2 - User
                 * 0x3 - Operator
                 * 0x4 - Administrator
                 * 0xF - No Access
   test         <user id> <16|20> [<password>]"""


def user_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0)
    users = c.node.manager.users
    if sub == "summary":
        enabled = sum(1 for u in users if u.enabled)
        return [
            f"Maximum IDs         : {len(users)}",
            f"Enabled User Count  : {enabled}",
            "Fixed Name Count    : 2",
        ]
    if sub == "list":
        return user_list(c)
    if sub == "set" and c.arg(1) == "name" and len(c.args) >= 4:
        u = _user(c, c.arg(2))
        need(len(c.arg(3)) <= 16, "Username is too long (> 16 bytes)")
        u.name = c.arg(3)
        return []
    if sub == "set" and c.arg(1) == "password" and len(c.args) >= 3:
        u = _user(c, c.arg(2))
        pw = c.arg(3)
        if not pw:
            import getpass

            pw = getpass.getpass(f"Password for user {u.id}: ")
            again = getpass.getpass(f"Password for user {u.id}: ")
            if pw != again:
                raise Usage("Passwords do not match.")
        need(len(pw) <= 20, "Password is too long (> 20 bytes)")
        u.password = pw
        return [f"Set User Password command successful (user {u.id})"]
    if sub in ("enable", "disable") and len(c.args) >= 2:
        u = _user(c, c.arg(1))
        u.enabled = sub == "enable"
        return []
    if sub == "priv" and len(c.args) >= 3:
        u = _user(c, c.arg(1))
        level = parse_num(c.arg(2), "privilege level")
        need(level in PRIVS, "Invalid privilege level")
        u.privilege = PRIVS[level]
        return [f"Set Privilege Level command successful (user {u.id})"]
    if sub == "test" and len(c.args) >= 3:
        u = _user(c, c.arg(1))
        return ["Success" if c.arg(3) == u.password else "Failure: password incorrect"]
    raise Usage(USER_USAGE)


# channel / session


def channel_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0)
    if sub == "info":
        ch = parse_num(c.arg(1, "1"), "channel")
        if ch == 0:
            medium, proto = "IPMB (I2C)", "IPMB-1.0"
        elif ch == LAN_CHANNEL:
            medium, proto = "802.3 LAN", "IPMB-1.0"
        elif ch == 15:
            medium, proto = "System Interface", "KCS"
        else:
            return [f"Channel {ch} is not available"]
        access = "always available" if c.node.manager.lan_access else "disabled"
        return [
            f"Channel 0x{ch:x} info:",
            f"  Channel Medium Type   : {medium}",
            f"  Channel Protocol Type : {proto}",
            f"  Session Support       : {'multi-session' if ch == LAN_CHANNEL else 'session-less'}",
            "  Active Session Count  : 0",
            "  Protocol Vendor ID    : 7154",
            "  Volatile(active) Settings",
            "    Alerting            : enabled",
            "    Per-message Auth    : enabled",
            "    User Level Auth     : enabled",
            f"    Access Mode         : {access}",
            "  Non-Volatile Settings",
            "    Alerting            : enabled",
            "    Per-message Auth    : enabled",
            "    User Level Auth     : enabled",
            f"    Access Mode         : {access}",
        ]
    if sub == "getaccess":
        parse_num(c.arg(1, "1"), "channel")
        users = c.node.manager.users
        if c.arg(2):
            users = [_user(c, c.arg(2))]
        out = [
            f"Maximum User IDs     : {len(c.node.manager.users)}",
            f"Enabled User IDs     : {sum(1 for u in c.node.manager.users if u.enabled)}",
            "",
        ]
        for u in users:
            out += [
                f"User ID              : {u.id}",
                f"User Name            : {u.name}",
                "Fixed Name           : " + ("Yes" if u.id <= 2 else "No"),
                "Access Available     : call-in / callback",
                f"Link Authentication  : {'enabled' if u.link_auth else 'disabled'}",
                f"IPMI Messaging       : {'enabled' if u.ipmi_msg else 'disabled'}",
                f"Privilege Level      : {u.privilege}",
                f"Enable Status        : {'enabled' if u.enabled else 'disabled'}",
                "",
            ]
        return out
    raise Usage("Channel Commands: info [channel], getaccess <channel> [user id]")


def session_cmd(c: Cmd) -> list[str]:
    need(
        c.arg(0) == "info" and c.arg(1) in ("active", "all"),
        "Session Commands: info <active | all | id 0xnnnnnnnn | handle 0xnn>",
    )
    admin = next((u for u in c.node.manager.users if u.privilege == "ADMINISTRATOR"), None)
    return [
        "session handle                : 1",
        "slot count                    : 15",
        "active sessions               : 1",
        f"user id                       : {admin.id if admin else 2}",
        "privilege level               : ADMINISTRATOR",
        "session type                  : IPMIv2/RMCP+",
        "channel number                : 0x01",
        "console ip                    : 192.0.2.50",
        "console mac                   : 02:00:5e:10:00:32",
        "console port                  : 49152",
    ]
