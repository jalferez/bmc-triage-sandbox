"""Can anything on the management network reach the BMC?

The management switch port is untagged on 192.0.2.0/24 with the gateway at
192.0.2.1. The serial console doesn't care about any of this, which is how
you fix a BMC that fell off the network.
"""

from __future__ import annotations

import ipaddress

from triagelab.core.models import NodeState

MGMT_NET = ipaddress.IPv4Network("192.0.2.0/24")
MGMT_GW = "192.0.2.1"
BMC_IP = "192.0.2.10"  # what the DHCP reservation / inventory says it should be


def problems(node: NodeState) -> list[str]:
    """What's wrong with the BMC's LAN settings, in plain words. Empty = all good."""
    m = node.manager
    out = []
    if not m.lan_access:
        out.append("LAN channel access is disabled")
    if m.vlan_id is not None:
        out.append(f"VLAN {m.vlan_id} is set, the management port is untagged")
    if m.ip_source != "static":
        out.append("IP source is DHCP, there's no DHCP server on the management network")
    try:
        ip = ipaddress.IPv4Address(m.ip_address)
        net = ipaddress.IPv4Network(f"{m.ip_address}/{m.netmask}", strict=False)
    except ValueError:
        out.append("IP settings are not valid")
        return out
    if ip not in MGMT_NET:
        out.append(f"{ip} is not on the management network {MGMT_NET}")
    elif net != MGMT_NET:
        out.append(f"netmask {m.netmask} doesn't match the management network {MGMT_NET}")
    if m.gateway != MGMT_GW:
        out.append(f"default gateway is {m.gateway}, should be {MGMT_GW}")
    return out


def bmc_reachable(node: NodeState) -> bool:
    """The host (same subnet) can reach the BMC. A wrong gateway only hurts other subnets."""
    return not [p for p in problems(node) if "gateway" not in p]


def lan_ok(node: NodeState, expect_ip: str = BMC_IP) -> bool:
    return not problems(node) and node.manager.ip_address == expect_ip
