"""Convert Word's Flat OPC XML (Document.WordOpenXML) into a real .docx package."""
from __future__ import annotations

import base64
import io
import zipfile
from xml.etree import ElementTree as ET

PKG_NS = "http://schemas.microsoft.com/office/2006/xmlPackage"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)  # deterministic zips so identical content dedups


def flat_opc_to_docx(flat_xml: str | bytes) -> bytes:
    if isinstance(flat_xml, str):
        flat_xml = flat_xml.encode("utf-8")
    root = ET.fromstring(flat_xml)
    parts: list[tuple[str, str, bytes]] = []
    for part in root.findall(f"{{{PKG_NS}}}part"):
        name = part.get(f"{{{PKG_NS}}}name")
        ctype = part.get(f"{{{PKG_NS}}}contentType") or "application/octet-stream"
        if not name:
            continue
        xml_data = part.find(f"{{{PKG_NS}}}xmlData")
        bin_data = part.find(f"{{{PKG_NS}}}binaryData")
        if xml_data is not None and len(xml_data):
            body = ET.tostring(xml_data[0], encoding="utf-8", xml_declaration=True)
        elif bin_data is not None and bin_data.text:
            body = base64.b64decode("".join(bin_data.text.split()))
        else:
            body = b""
        parts.append((name.lstrip("/"), ctype, body))
    if not parts:
        raise ValueError("No parts found in Flat OPC document")

    types = ET.Element(f"{{{CT_NS}}}Types")
    for name, ctype, _ in sorted(parts):
        ET.SubElement(types, f"{{{CT_NS}}}Override", PartName="/" + name, ContentType=ctype)
    ET.register_namespace("", CT_NS)
    ct_xml = ET.tostring(types, encoding="utf-8", xml_declaration=True)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo("[Content_Types].xml", _FIXED_TIME), ct_xml,
                    compress_type=zipfile.ZIP_DEFLATED)
        for name, _ctype, body in sorted(parts):
            zf.writestr(zipfile.ZipInfo(name, _FIXED_TIME), body, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()
