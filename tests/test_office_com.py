import io
import zipfile
from dataclasses import dataclass

from draftvault.flatopc import flat_opc_to_docx
from draftvault.office_com import ComSnapshotter, OfficeBusy, virtual_path

FLAT = """<?xml version="1.0" standalone="yes"?>
<pkg:package xmlns:pkg="http://schemas.microsoft.com/office/2006/xmlPackage">
 <pkg:part pkg:name="/_rels/.rels" pkg:contentType="application/vnd.openxmlformats-package.relationships+xml">
  <pkg:xmlData><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
   <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
  </Relationships></pkg:xmlData>
 </pkg:part>
 <pkg:part pkg:name="/word/document.xml" pkg:contentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml">
  <pkg:xmlData><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Unsaved draft text</w:t></w:r></w:p></w:body></w:document></pkg:xmlData>
 </pkg:part>
 <pkg:part pkg:name="/word/media/image1.png" pkg:contentType="image/png" pkg:compression="store">
  <pkg:binaryData>iVBORw0K</pkg:binaryData>
 </pkg:part>
</pkg:package>"""


def test_flat_opc_to_docx():
    data = flat_opc_to_docx(FLAT)
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = set(zf.namelist())
    assert {"[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/media/image1.png"} <= names
    assert b"Unsaved draft text" in zf.read("word/document.xml")
    assert zf.read("word/media/image1.png") == b"\x89PNG\r\n"
    ct = zf.read("[Content_Types].xml").decode()
    assert 'PartName="/word/document.xml"' in ct
    assert flat_opc_to_docx(FLAT) == data  # deterministic, so identical content dedups


@dataclass
class FakeDoc:
    app: str
    name: str
    full_name: str
    is_dirty: bool = True
    content: bytes = b"x"
    busy: bool = False
    calls: int = 0

    @property
    def dirty(self):
        return self.is_dirty

    def snapshot(self, workdir):
        self.calls += 1
        if self.busy:
            raise OfficeBusy()
        return self.content, ".xlsx" if self.app == "Excel" else ".docx"


class FakeProvider:
    def __init__(self, docs):
        self.docs = docs

    def documents(self):
        return list(self.docs)


def test_virtual_paths():
    assert virtual_path(FakeDoc("Excel", "Book1", "Book1"), ".xlsx").replace("\\", "/") == "<unsaved>/Excel/Book1.xlsx"
    assert virtual_path(FakeDoc("Word", "Bid.docx", r"C:\Users\x\Desktop\Bid.docx"), ".docx") == r"C:\Users\x\Desktop\Bid.docx"


def test_snapshots_dirty_docs_only_and_respects_interval(vault, clock):
    unsaved = FakeDoc("Excel", "Book1", "Book1", content=b"new book")
    edited = FakeDoc("Word", "Bid.docx", "/home/u/Desktop/Bid.docx", content=b"edits")
    clean = FakeDoc("Word", "Clean.docx", "/home/u/Desktop/Clean.docx", is_dirty=False)
    snap = ComSnapshotter(vault, FakeProvider([unsaved, edited, clean]), min_interval_per_doc_s=300,
                          clock=clock, workdir="/tmp")
    got = snap.sweep()
    assert sorted(v.note for v in got) == ["Bid", "Book1"]
    assert all(v.source == "com_snapshot" for v in got)
    assert clean.calls == 0
    clock.advance(60)
    edited.content = b"more edits"
    assert snap.sweep() == []          # inside min interval
    clock.advance(300)
    assert [v.note for v in snap.sweep()] == ["Bid"]  # Book1 unchanged -> deduped


def test_busy_doc_is_retried_next_sweep(vault, clock):
    doc = FakeDoc("Excel", "Book2", "Book2", busy=True)
    snap = ComSnapshotter(vault, FakeProvider([doc]), min_interval_per_doc_s=300, clock=clock, workdir="/tmp")
    assert snap.sweep() == []
    doc.busy = False
    clock.advance(1)
    assert len(snap.sweep()) == 1  # busy attempt didn't start the interval timer


def test_provider_failure_is_swallowed(vault, clock):
    class Broken:
        def documents(self):
            raise RuntimeError("RPC server unavailable")
    assert ComSnapshotter(vault, Broken(), clock=clock, workdir="/tmp").sweep() == []
