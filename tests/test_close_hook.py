from draftvault.close_hook import BeforeCloseHandler
from draftvault.office_com import distinct_apps, distinct_docs
from tests.test_office_com import FakeDoc


def test_dirty_doc_captured_on_close(vault, clock):
    h = BeforeCloseHandler(vault, workdir="/tmp", clock=clock)
    v = h.on_before_close(FakeDoc("Excel", "Budget.xlsx", "/home/u/Desktop/Budget.xlsx", content=b"unsaved edits"))
    assert v is not None and v.note == "Budget [closing]" and v.source == "com_snapshot"
    assert vault.read_version(v.id) == b"unsaved edits"


def test_clean_or_busy_doc_skipped(vault, clock):
    h = BeforeCloseHandler(vault, workdir="/tmp", clock=clock)
    assert h.on_before_close(FakeDoc("Word", "A.docx", "/a/A.docx", is_dirty=False)) is None
    assert h.on_before_close(FakeDoc("Word", "B.docx", "/a/B.docx", busy=True)) is None
    assert vault.stats()["versions"] == 0


def test_close_after_periodic_snapshot_dedups(vault, clock):
    doc = FakeDoc("Excel", "Book1", "Book1", content=b"same")
    from draftvault.office_com import ComSnapshotter
    from tests.test_office_com import FakeProvider
    ComSnapshotter(vault, FakeProvider([doc]), clock=clock, workdir="/tmp").sweep()
    clock.advance(30)
    assert BeforeCloseHandler(vault, workdir="/tmp", clock=clock).on_before_close(doc) is None


class App:
    def __init__(self, hwnd):
        self.Hwnd = hwnd


def test_distinct_apps_by_hwnd():
    a1, a1_again, a2 = App(100), App(100), App(200)
    bad = object()  # raises on .Hwnd
    assert distinct_apps([a1, None, a1_again, bad, a2], key=lambda a: int(a.Hwnd)) == [a1, a2]


def test_distinct_docs():
    d1 = FakeDoc("Excel", "A.xlsx", "/x/A.xlsx")
    d1b = FakeDoc("Excel", "A.xlsx", "/x/A.xlsx")
    d2 = FakeDoc("Excel", "Book1", "Book1")
    assert distinct_docs([d1, d1b, d2]) == [d1, d2]
