import hashlib
import io
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential
from azure.identity import DefaultAzureCredential
from azure.storage.blob import BlobServiceClient
from docx import Document as DocxDocument
from openpyxl import load_workbook
from pypdf import PdfReader

from hybrid_rag.ai import AzureModel
from hybrid_rag.config import Settings
from hybrid_rag.database import PostgresRepository
from hybrid_rag.models import Principal

ALLOWED_TYPES = {".pdf", ".docx", ".xlsx", ".txt", ".md"}


@dataclass
class ExtractedBlock:
    text: str
    location: str


def extract_document(filename: str, content: bytes, settings: Settings) -> list[ExtractedBlock]:
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_TYPES:
        raise ValueError(f"Unsupported file type: {suffix or '(none)'}")
    if suffix == ".pdf":
        if settings.document_intelligence_endpoint:
            credential = (
                AzureKeyCredential(settings.document_intelligence_key)
                if settings.document_intelligence_key
                else DefaultAzureCredential()
            )
            client = DocumentIntelligenceClient(settings.document_intelligence_endpoint, credential)
            poller = client.begin_analyze_document("prebuilt-layout", body=io.BytesIO(content))
            result = poller.result()
            blocks = [
                ExtractedBlock(text=line.content, location=f"page {page.page_number}")
                for page in (result.pages or [])
                for line in (page.lines or [])
                if line.content.strip()
            ]
            for table_index, table in enumerate(result.tables or [], start=1):
                rows: dict[int, list[tuple[int, str]]] = {}
                for cell in table.cells or []:
                    rows.setdefault(cell.row_index, []).append((cell.column_index, cell.content or ""))
                regions = table.bounding_regions or []
                page_label = f"page {regions[0].page_number}, " if regions else ""
                for row_index, row_cells in sorted(rows.items()):
                    values = [value for _, value in sorted(row_cells)]
                    if any(value.strip() for value in values):
                        blocks.append(ExtractedBlock(
                            text=" | ".join(values),
                            location=f"{page_label}table {table_index}, row {row_index + 1}",
                        ))
            if blocks:
                return blocks
        reader = PdfReader(io.BytesIO(content))
        return [
            ExtractedBlock(text=page.extract_text() or "", location=f"page {index}")
            for index, page in enumerate(reader.pages, start=1)
            if (page.extract_text() or "").strip()
        ]
    if suffix == ".docx":
        document = DocxDocument(io.BytesIO(content))
        blocks = [ExtractedBlock(p.text, "document paragraph") for p in document.paragraphs if p.text.strip()]
        for table_index, docx_table in enumerate(document.tables, start=1):
            for row_index, row in enumerate(docx_table.rows, start=1):
                values = [cell.text.strip() for cell in row.cells]
                if any(values):
                    blocks.append(ExtractedBlock(" | ".join(values), f"table {table_index}, row {row_index}"))
        return blocks
    if suffix == ".xlsx":
        workbook = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        blocks = []
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows():
                values = [str(cell.value).strip() for cell in row if cell.value is not None]
                if values:
                    row_text = ", ".join(
                        f"{cell.coordinate}={cell.value}" for cell in row if cell.value is not None
                    )
                    blocks.append(ExtractedBlock(row_text, f"sheet {sheet.title}, row {row[0].row}"))
        return blocks
    text = content.decode("utf-8", errors="replace")
    return [ExtractedBlock(text=text, location="text file")]


def chunk_blocks(blocks: list[ExtractedBlock], max_chars: int = 1400) -> list[ExtractedBlock]:
    chunks: list[ExtractedBlock] = []
    for block in blocks:
        normalized = re.sub(r"\s+", " ", block.text).strip()
        if not normalized:
            continue
        for offset in range(0, len(normalized), max_chars):
            piece = normalized[offset : offset + max_chars]
            if piece:
                chunks.append(ExtractedBlock(piece, block.location))
    return chunks


def ingest_bytes(
    repository: PostgresRepository,
    model: AzureModel,
    settings: Settings,
    principal: Principal,
    facility_id: str,
    filename: str,
    content: bytes,
    document_type: str = "regulatory",
    effective_date: date | None = None,
) -> dict[str, Any]:
    digest = hashlib.sha256(content).hexdigest()
    filename = Path(filename.replace("\\", "/")).name
    blocks = chunk_blocks(extract_document(filename, content, settings))
    if not blocks:
        raise ValueError("No readable text was found in the document")
    document_id = str(uuid4())
    portfolio_id = _portfolio_for_facility(repository, facility_id)
    _store_original(settings, digest, filename, content)
    with repository.connection() as conn:
        doc = conn.execute(
            """INSERT INTO documents (id, file_name, sha256, facility_id, portfolio_id, data_class, document_type, effective_date)
               VALUES (%s,%s,%s,%s,%s,'credit',%s,COALESCE(%s,current_date))
               ON CONFLICT (sha256, facility_id) DO NOTHING
               RETURNING id::text""",
            (document_id, filename, digest, facility_id, portfolio_id, document_type, effective_date),
        ).fetchone()
        if not doc:
            row = conn.execute(
                "SELECT id::text FROM documents WHERE sha256=%s AND facility_id=%s",
                (digest, facility_id),
            ).fetchone()
            if row is None:
                raise RuntimeError("Duplicate document row could not be found")
            return {"document_id": row["id"], "status": "already_ingested", "chunks": 0}
        for block in blocks:
            embedding = model.embed(block.text)
            vector = None if embedding is None else "[" + ",".join(str(value) for value in embedding) + "]"
            conn.execute(
                "INSERT INTO document_chunks (document_id, content, location, embedding) VALUES (%s,%s,%s,%s::vector)",
                (document_id, block.text, block.location, vector),
            )
        repository._audit(conn, principal, "document.ingest", document_id, {"facility_id": facility_id, "sha256": digest})
    return {"document_id": document_id, "status": "ingested", "chunks": len(blocks)}


def _portfolio_for_facility(repository: PostgresRepository, facility_id: str) -> str:
    with repository.connection(transactions=True) as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            row = conn.execute("SELECT portfolio_id FROM facilities WHERE id::text=%s", (facility_id,)).fetchone()
    if not row:
        raise ValueError("Unknown facility")
    return row["portfolio_id"]


def _store_original(settings: Settings, digest: str, filename: str, content: bytes) -> None:
    if settings.azure_storage_connection_string or settings.azure_storage_account_url:
        if settings.azure_storage_connection_string:
            service = BlobServiceClient.from_connection_string(settings.azure_storage_connection_string)
        else:
            service = BlobServiceClient(
                settings.azure_storage_account_url, credential=DefaultAzureCredential()
            )
        container = service.get_container_client(settings.azure_storage_container)
        try:
            container.create_container()
        except Exception:
            pass
        container.upload_blob(f"{digest}/{Path(filename).name}", content, overwrite=True)
        return
    target = Path(settings.local_document_dir) / digest / Path(filename).name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
