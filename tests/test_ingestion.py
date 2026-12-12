from io import BytesIO

import pytest
from docx import Document
from openpyxl import Workbook

import hybrid_rag.ingestion as ingestion
from hybrid_rag.config import Settings
from hybrid_rag.ingestion import ExtractedBlock, chunk_blocks, extract_document


def test_docx_paragraphs_and_tables_are_preserved() -> None:
    document = Document()
    document.add_paragraph("Credit agreement overview")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Maximum leverage"
    table.cell(0, 1).text = "4.00x"
    output = BytesIO()
    document.save(output)

    blocks = extract_document("agreement.docx", output.getvalue(), Settings())
    assert any("Credit agreement overview" in block.text for block in blocks)
    assert any("Maximum leverage | 4.00x" == block.text for block in blocks)
    assert any("table 1" in block.location for block in blocks)


def test_xlsx_extraction_preserves_sheet_and_cell_locations() -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Credit Metrics"
    sheet.append(["Metric", "Value"])
    sheet.append(["Reported leverage", 3.25])
    output = BytesIO()
    workbook.save(output)

    blocks = extract_document("financials.xlsx", output.getvalue(), Settings())
    assert any("A2=Reported leverage" in block.text and "B2=3.25" in block.text for block in blocks)
    assert any("sheet Credit Metrics" in block.location for block in blocks)


def test_text_chunking_normalizes_whitespace_and_keeps_location() -> None:
    blocks = chunk_blocks([ExtractedBlock("maximum   leverage\n is 4.00x", "page 4")], max_chars=14)
    assert [block.location for block in blocks] == ["page 4", "page 4"]
    assert "".join(block.text for block in blocks) == "maximum leverage is 4.00x"


def test_unsupported_format_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unsupported file type"):
        extract_document("payload.exe", b"not a loan document", Settings())


def test_pdf_layout_path_keeps_ocr_lines_and_table_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeClient:
        def __init__(self, endpoint: str, credential: object):
            pass

        def begin_analyze_document(self, model_id: str, body: object) -> object:
            page = type("Page", (), {
                "page_number": 7,
                "lines": [type("Line", (), {"content": "Maximum leverage covenant"})()],
            })()
            region = type("Region", (), {"page_number": 7})()
            cells = [
                type("Cell", (), {"row_index": 0, "column_index": 0, "content": "Reported leverage"})(),
                type("Cell", (), {"row_index": 0, "column_index": 1, "content": "3.25x"})(),
            ]
            table = type("Table", (), {"cells": cells, "bounding_regions": [region]})()
            result = type("Result", (), {"pages": [page], "tables": [table]})()
            return type("Poller", (), {"result": lambda self: result})()

    monkeypatch.setattr(ingestion, "DocumentIntelligenceClient", FakeClient)
    blocks = extract_document(
        "scanned.pdf",
        b"synthetic pdf bytes",
        Settings(document_intelligence_endpoint="https://example.test", document_intelligence_key="test"),
    )
    assert any("Maximum leverage" in block.text for block in blocks)
    assert any("Reported leverage | 3.25x" in block.text for block in blocks)
    assert any("table 1, row 1" in block.location and "page 7" in block.location for block in blocks)
