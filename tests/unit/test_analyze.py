from __future__ import annotations

import pikepdf

from pdfscan.pdf.analyze import (
    PdfAnalysis,
    _check_tagged_tables,
    _overlap_fraction,
    _page_has_table_grid,
    analyze_pdf,
)

_ALLOWED_TEXT_TYPES = {"Image Only", "Hybrid", "Text", None}


def _make_blank_pdf(path, pages: int = 1) -> None:
    pdf = pikepdf.Pdf.new()
    for _ in range(pages):
        pdf.add_blank_page(page_size=(200, 200))
    pdf.save(path)
    pdf.close()


def _make_meta_pdf(path) -> None:
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    with pdf.open_metadata() as meta:
        meta["dc:title"] = "A Meaningful Title"
    pdf.Root.Lang = pikepdf.String("en-US")
    pdf.save(path)
    pdf.close()


def test_page_count_blank_two_pages(tmp_path):
    p = tmp_path / "blank2.pdf"
    _make_blank_pdf(p, pages=2)
    result = analyze_pdf(p)
    assert isinstance(result, PdfAnalysis)
    assert result.page_count == 2


def test_metadata_title_and_language_set(tmp_path):
    p = tmp_path / "meta.pdf"
    _make_meta_pdf(p)
    result = analyze_pdf(p)
    assert result is not None
    assert result.title_set is True
    assert result.language_set is True


def test_metadata_absent(tmp_path):
    p = tmp_path / "plain.pdf"
    _make_blank_pdf(p, pages=1)
    result = analyze_pdf(p)
    assert result is not None
    assert result.title_set is False
    assert result.language_set is False


def test_non_pdf_returns_none(tmp_path):
    p = tmp_path / "not_a.pdf"
    p.write_text("this is plainly not a PDF file", encoding="utf-8")
    assert analyze_pdf(p) is None


def test_text_type_is_one_of_allowed(tmp_path):
    p = tmp_path / "blank.pdf"
    _make_blank_pdf(p, pages=1)
    result = analyze_pdf(p)
    assert result is not None
    # Blank synthetic pages have no text and no image, so the exact value is
    # not deterministic across pdfminer versions -- just assert it is valid.
    assert result.text_type in _ALLOWED_TEXT_TYPES


def test_blank_pdf_is_untagged_and_formless(tmp_path):
    p = tmp_path / "blank.pdf"
    _make_blank_pdf(p, pages=1)
    result = analyze_pdf(p)
    assert result is not None
    assert result.tagged is False
    assert result.has_form is False


def test_blank_pdf_not_complex_graphic(tmp_path):
    p = tmp_path / "blank.pdf"
    _make_blank_pdf(p, pages=1)
    result = analyze_pdf(p)
    assert result is not None
    assert result.complex_graphic is False


# --- table detection ----------------------------------------------------------
def _make_tagged_table_pdf(path) -> None:
    """A minimal tagged PDF whose structure tree contains a /Table element."""
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    table = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name("/StructElem"), S=pikepdf.Name("/Table"))
    )
    doc = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name("/StructElem"), S=pikepdf.Name("/Document"), K=table)
    )
    pdf.Root.StructTreeRoot = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name("/StructTreeRoot"), K=doc)
    )
    pdf.save(path)
    pdf.close()


def test_tagged_table_structure_detected(tmp_path):
    p = tmp_path / "tabled.pdf"
    _make_tagged_table_pdf(p)
    result = analyze_pdf(p)
    assert result is not None
    assert result.tagged is True
    assert result.has_table is True


def test_blank_pdf_has_no_table(tmp_path):
    p = tmp_path / "blank.pdf"
    _make_blank_pdf(p, pages=1)
    result = analyze_pdf(p)
    assert result is not None
    assert result.has_table is False


def test_check_tagged_tables_false_without_struct_tree(tmp_path):
    p = tmp_path / "blank.pdf"
    _make_blank_pdf(p, pages=1)
    pdf = pikepdf.Pdf.open(p)
    assert _check_tagged_tables(pdf) is False
    pdf.close()


# --- form detection -----------------------------------------------------------
def _make_split_widget_form_pdf(path) -> None:
    """AcroForm whose widget annotation has NO direct /FT (it is inherited from
    the parent field) -- the case the old page-annots /FT scan missed."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(200, 200))
    field = pdf.make_indirect(
        pikepdf.Dictionary(FT=pikepdf.Name("/Btn"), T=pikepdf.String("choice"), Kids=pikepdf.Array())
    )
    widget = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Annot"),
            Subtype=pikepdf.Name("/Widget"),
            Rect=pikepdf.Array([0, 0, 100, 20]),
            Parent=field,
        )
    )
    field.Kids.append(widget)
    page.Annots = pikepdf.Array([widget])
    pdf.Root.AcroForm = pdf.make_indirect(pikepdf.Dictionary(Fields=pikepdf.Array([field])))
    pdf.save(path)
    pdf.close()


def _make_xfa_form_pdf(path) -> None:
    """An XFA (LiveCycle) form: /AcroForm has /XFA but an empty /Fields."""
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    xfa = pdf.make_stream(b"<xdp:xdp xmlns:xdp='http://ns.adobe.com/xdp/'></xdp:xdp>")
    pdf.Root.AcroForm = pdf.make_indirect(
        pikepdf.Dictionary(Fields=pikepdf.Array(), XFA=xfa)
    )
    pdf.save(path)
    pdf.close()


def test_split_widget_acroform_detected(tmp_path):
    p = tmp_path / "form.pdf"
    _make_split_widget_form_pdf(p)
    result = analyze_pdf(p)
    assert result is not None
    assert result.has_form is True  # detected via /AcroForm /Fields (widget has no /FT)


def test_xfa_form_detected(tmp_path):
    p = tmp_path / "xfa.pdf"
    _make_xfa_form_pdf(p)
    result = analyze_pdf(p)
    assert result is not None
    assert result.has_form is True  # detected via /AcroForm /XFA


def test_blank_pdf_has_no_form(tmp_path):
    p = tmp_path / "blank.pdf"
    _make_blank_pdf(p, pages=1)
    result = analyze_pdf(p)
    assert result is not None
    assert result.has_form is False


# --- ruling-line grid heuristic (untagged bordered tables) --------------------
def test_page_has_table_grid_true_for_grid():
    from pdfminer.layout import LTLine

    page = [LTLine(1, (0, y), (100, y)) for y in (0, 30, 60)]  # 3 horizontal rules
    page += [LTLine(1, (x, 0), (x, 60)) for x in (0, 50)]  # 2 vertical rules
    assert _page_has_table_grid(page) is True


def test_page_has_table_grid_false_for_single_line():
    from pdfminer.layout import LTLine

    assert _page_has_table_grid([LTLine(1, (0, 0), (100, 0))]) is False


# --- _overlap_fraction geometry (the core of complex_graphic) -----------------
def test_overlap_fraction_text_fully_inside_image():
    assert _overlap_fraction((10, 10, 20, 20), (0, 0, 100, 100)) == 1.0


def test_overlap_fraction_no_overlap():
    assert _overlap_fraction((0, 0, 10, 10), (50, 50, 60, 60)) == 0.0


def test_overlap_fraction_partial():
    # Left half of the text box lies outside the image (image starts at x=5).
    assert abs(_overlap_fraction((0, 0, 10, 10), (5, 0, 100, 100)) - 0.5) < 1e-9


def test_overlap_fraction_degenerate_text_box():
    assert _overlap_fraction((5, 5, 5, 5), (0, 0, 10, 10)) == 0.0
