"""No radio address, file path or proxy trust can be selected via the web."""
import ipaddress
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def validate_ip(ip: str) -> str:
    addr = ipaddress.IPv4Address(ip)
    if not any(addr in net for net in NETWORKS) or addr.packed[-1] in (0, 255):
        raise ValueError("Use one unicast RFC1918 IPv4 address (excluding .0 and .255)")
    return str(addr)


def validate_port(port: int) -> int:
    if port % 2 or not 1024 <= port <= 65534 or port in (8080, 50536):
        raise ValueError("Use a dedicated even RTP port in 1024..65534")
    return port


@dataclass(frozen=True)
class Config:
    root: Path
    origin: str
    trial: bool = False
    mode: str = "demo"
    ip: str = ""
    rtp_port: int = 41000
    budget: int = 2048 << 20
    reserve: int = 1024 << 20
    days: int = 30
    pre: float = 0.24
    delay: float = 0.65
    ai: bool = False

    def __post_init__(self):
        u = urlsplit(self.origin)
        if self.trial:
            if (not u.port or self.origin != f"http://127.0.0.1:{u.port}"
                    or self.mode != "demo" or self.ai):
                raise ValueError("Trial is loopback demo only")
        elif not (re.fullmatch(r"https://[a-z0-9][a-z0-9.-]{0,251}[a-z0-9](:[0-9]{1,5})?", self.origin)
                  and u.port not in (0, 443)):
            raise ValueError("Set canonical RADIO_ORIGIN (HTTPS, omit :443 and trailing slash)")
        if self.mode == "hardware":
            validate_ip(self.ip)
            validate_port(self.rtp_port)
        elif self.mode != "demo" or self.ip:
            raise ValueError("Invalid receiver configuration")
        if not (0 <= self.pre <= 1.0 and 0.1 <= self.delay <= 4 and 1 <= self.days <= 3650
                and 1 << 20 <= self.budget <= 1 << 50 and 0 <= self.reserve <= 1 << 50):
            raise ValueError("Invalid recording limits")


def environment() -> Config:
    e = os.environ
    mode = e.get("RADIO_MODE", "demo")
    if mode == "hardware":
        # "gate" is not a promise by the owner. egress.require_gate() tests it.
        if e.get("RADIO_FIREWALL_CONFIRMED") not in ("yes", "gate"):
            raise ValueError("Hardware requires the network safety checks")
        if e.get("RADIO_CLEAR_ONLY_CONFIRMED") != "yes":
            raise ValueError("Explicitly confirm authorized clear-only receiver programming")
        if validate_ip(e["NAS_LAN_IP"]) == validate_ip(e["SCANNER_IP"]):
            raise ValueError("NAS and scanner addresses must differ")
    return recording_config(e, mode)


def recording_config(e, mode: str) -> Config:
    """Parse recording limits and addresses independently of launch authorizations."""
    return Config(
        Path(e.get("RADIO_DATA", "/data")), e["RADIO_ORIGIN"], mode=mode,
        ai=e.get("RADIO_AI") == "1", ip=e.get("SCANNER_IP", ""), rtp_port=int(e.get("RTP_PORT", "41000")),
        budget=int(e.get("RADIO_BUDGET_MIB", "2048")) << 20,
        reserve=int(e.get("RADIO_RESERVE_MIB", "1024")) << 20,
        days=int(e.get("RETENTION_DAYS", "30")),
        pre=int(e.get("PRE_ROLL_MS", "240")) / 1000,
        delay=int(e.get("END_DELAY_MS", "650")) / 1000,
    )
