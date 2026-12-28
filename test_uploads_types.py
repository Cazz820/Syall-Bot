import io

import pytest

from syllabus_bot.parsing import ParseError, extract_text


def test_pptx_text_and_notes():
    from pptx import Presentation
    deck = Presentation()
    s = deck.slides.add_slide(deck.slide_layouts[1])
    s.shapes.title.text = "Midterm on March 5"
    s.placeholders[1].text = "Chapters 1-4"
    s.notes_slide.notes_text_frame.text = "Bring a calculator"
    buf = io.BytesIO(); deck.save(buf)
    text = extract_text("week1.pptx", buf.getvalue())
    assert "Midterm on March 5" in text and "Chapters 1-4" in text and "Bring a calculator" in text


def test_xlsx_rows():
    import openpyxl
    book = openpyxl.Workbook(); ws = book.active
    ws.append(["Item", "Due"]); ws.append(["Essay", "Apr 2"])
    buf = io.BytesIO(); book.save(buf)
    text = extract_text("grades.xlsx", buf.getvalue())
    assert "Essay | Apr 2" in text


def test_csv_html_rtf():
    assert "Quiz | Mar 3" in extract_text("a.csv", b"Quiz,Mar 3\n")
    html = extract_text("a.html", b"<html><style>x{}</style><body><h1>Syllabus</h1><p>Exam May 1</p><script>bad()</script></body></html>")
    assert "Exam May 1" in html and "bad()" not in html and "x{}" not in html
    rtf = extract_text("a.rtf", rb"{\rtf1\ansi Final exam\par May 9}")
    assert "Final exam" in rtf and "May 9" in rtf and "rtf1" not in rtf


def test_odt():
    from odf.opendocument import OpenDocumentText
    from odf.text import P
    doc = OpenDocumentText(); doc.text.addElement(P(text="Reading: chapter 7"))
    buf = io.BytesIO(); doc.save(buf)
    assert "chapter 7" in extract_text("r.odt", buf.getvalue())


def test_old_formats_get_helpful_message():
    with pytest.raises(ParseError, match=r"save it as \.pptx"):
        extract_text("old.ppt", b"x")
    with pytest.raises(ParseError, match="isn't supported"):
        extract_text("pic.png", b"x")


def test_empty_pptx_reports_no_text():
    from pptx import Presentation
    buf = io.BytesIO(); Presentation().save(buf)
    with pytest.raises(ParseError):
        extract_text("blank.pptx", buf.getvalue())
