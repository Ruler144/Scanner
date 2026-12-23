"""Bounded interpretation of a complete GSI/PSI ScannerInfo snapshot."""
import re
import unicodedata
from dataclasses import dataclass
from xml.etree.ElementTree import Element, ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

from .model import Channel


@dataclass(frozen=True)
class Snapshot:
    channel: Channel
    state: str
    explicit_clear: bool = False


def load_xml(xml: bytes) -> Element:
    """Bound the work for one datagram or a fully assembled report."""
    if not xml or len(xml) > 32768:
        raise ValueError("invalid XML length")
    try:
        root = fromstring(xml.decode("utf-8-sig"), forbid_dtd=True,
                          forbid_entities=True, forbid_external=True)
    except (UnicodeError, ParseError, DefusedXmlException, LookupError) as error:
        raise ValueError("invalid status XML") from error
    stack = [(root, 1)]
    n = 0
    while stack:
        node, depth = stack.pop()
        n += 1
        if (n > 128 or depth > 8 or len(node.attrib) > 64
                or any(len(v) > 512 for v in node.attrib.values())):
            raise ValueError("XML complexity limit")
        stack.extend((child, depth + 1) for child in node)
    return root


def _index(root: Element) -> dict[str, dict[str, str]]:
    """Reject ambiguous identity nodes instead of combining multiple channels."""
    if root.tag != "ScannerInfo":
        raise ValueError("unexpected root")
    fields = {"System", "Department", "Site", "SiteFrequency", "TGID",
              "ConvFrequency", "UnitID", "Property"}
    found = {"ScannerInfo": root.attrib}
    for node in root:
        if node.tag in fields:
            if node.tag in found:
                raise ValueError("duplicate field")
            found[node.tag] = node.attrib
    if "TGID" in found and "ConvFrequency" in found:
        raise ValueError("ambiguous channel")
    return found


def _label(text: str) -> str:
    # No bidi overrides or other invisible controls in labels or search results.
    cleaned = "".join(c for c in text if not unicodedata.category(c).startswith("C"))
    return " ".join(cleaned.split())[:64]


def _identifier(raw: str, *, unit: bool = False) -> str:
    prefix = r"(?:UID(?:\s*:\s*|\s+)|i)?" if unit else r"(?:TGID\s*:\s*)?"
    match = re.fullmatch(prefix + r"([0-9]{1,9})", raw.strip(), re.I)
    return match[1] if match and int(match[1]) else ""


def _frequency(raw: str) -> int | None:
    match = re.fullmatch(r"([0-9]{1,10})(?:\.([0-9]{1,6}))?\s*(MHz|kHz|Hz)?",
                         raw.strip(), re.I)
    if not match:
        return None
    whole, fraction, suffix = match.groups()
    # Decimal radio display frequencies are MHz. Bare integers must be Hz.
    unit = (suffix or ("MHz" if fraction else "Hz")).lower()
    places = {"mhz": 6, "khz": 3, "hz": 0}[unit]
    digits = (fraction or "").rstrip("0")
    if len(digits) > places:
        return None
    hz = int(whole + digits.ljust(places, "0"))
    return hz if 100_000 <= hz <= 2_000_000_000 else None


# Firmware wording is not documented. Match any status word that starts with a
# known marker, including forms such as AES256, P25_ENC and Encryption. The
# letter guard keeps ordinary words such as Emergency and Silence clear.
_CIPHER = re.compile(r"(?<![a-z])(?:enc|scrambl|aes|adp|rc4|des(?![a-z]))")


def _encryption(root: Element) -> tuple[bool, bool]:
    clear = False
    for node in root.iter():
        for key, value in node.attrib.items():
            value = value.strip().lower()
            if key.lower() in {"enc", "encrypted", "encryption", "scrambled"}:
                if value not in {"", "off", "none", "false", "0", "no", "clear"}:
                    return True, False
                if ((node is root or node is root.find("Property")) and
                        key.lower() in {"encrypted", "encryption", "enc"} and
                        value in {"off", "false", "0", "no", "clear"}):
                    clear = True
            if key.lower() in {"p25status", "status", "d_status", "digitalstatus", "mode"}:
                if _CIPHER.search(value):
                    return True, False
    return False, clear


def parse_status(xml: bytes) -> Snapshot:
    root = load_xml(xml)
    encrypted, clear = _encryption(root)
    if encrypted:
        return Snapshot(Channel(), "encrypted")
    fields = _index(root)

    def attr(node: str, *keys: str) -> str:
        values = fields.get(node, {})
        return next((values[k] for k in keys if k in values), "")

    mute = (attr("Property", "Mute") or attr("ScannerInfo", "Mute")).strip().lower()
    if mute in {"on", "1", "true", "mute", "muted", "close", "closed"}:
        state = "quiet"
    elif mute in {"off", "0", "false", "unmute", "unmuted", "open"}:
        state = "receiving"
    elif "Property" in fields or "TGID" in fields or "ConvFrequency" in fields:
        return Snapshot(Channel(), "stale")
    else:
        raise ValueError("missing status fields")

    trunked = "TGID" in fields
    node = "TGID" if trunked else "ConvFrequency"
    freq = attr("SiteFrequency", "Freq", "Frequency") if trunked else ""
    mod = attr("Site", "Mod") if trunked else ""
    # v2.00 p.20 documents ConvFrequency.U_Id only. Accept explicitly
    # identified unit fields on trunked channels as a firmware extension.
    unit = attr(node, "U_Id", "UID") or attr("UnitID", "UID", "UnitID")
    channel = Channel(
        kind="trunked" if trunked else "conventional" if node in fields else "unknown",
        name=_label(attr(node, "Name")),
        system=_label(attr("System", "Name")),
        department=_label(attr("Department", "Name")),
        site=_label(attr("Site", "Name")),
        talkgroup=_identifier(attr("TGID", "TGID")),
        unit=_identifier(unit, unit=True),
        hz=_frequency(freq or attr(node, "Freq", "Frequency")),
        modulation=_label(mod or attr(node, "Mod", "Modulation")),
    )
    return Snapshot(channel, state, clear)
