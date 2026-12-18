from io import BytesIO

from docx import Document
from reportlab.pdfgen import canvas

from .conftest import register


def upload(client, name, content, mime="application/octet-stream"):
    return client.post("/api/meetings/upload", files={"file": (name, content, mime)}, data={"selected_type": "universal"})


def test_upload_txt_and_download_owner_file(client):
    register(client)
    text = "Это достаточно длинный текст универсальной встречи для проверки загрузки."
    response = upload(client, "заметки.txt", text.encode("utf-8"), "text/plain")
    assert response.status_code == 201
    body = response.json()
    assert body["edited_text"] == text
    downloaded = client.get(f"/api/meetings/{body['id']}/source")
    assert downloaded.status_code == 200
    assert downloaded.content == text.encode("utf-8")


def test_extract_docx(client):
    register(client)
    stream = BytesIO(); document = Document(); document.add_paragraph("Текст встречи из документа DOCX, достаточный для анализа."); document.save(stream)
    response = upload(client, "meeting.docx", stream.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert response.status_code == 201
    assert "DOCX" in response.json()["edited_text"]


def test_extract_pdf_with_text(client):
    register(client)
    stream = BytesIO(); pdf = canvas.Canvas(stream); pdf.drawString(72, 750, "Meeting PDF text layer contains enough text for extraction and analysis."); pdf.save()
    response = upload(client, "meeting.pdf", stream.getvalue(), "application/pdf")
    assert response.status_code == 201
    assert "Meeting PDF" in response.json()["edited_text"]


def test_pdf_without_text_and_unsupported_file(client):
    register(client)
    blank = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF"
    no_text = upload(client, "scan.pdf", blank, "application/pdf")
    assert no_text.status_code in {400, 422}
    unsupported = upload(client, "table.xlsx", b"PK fake", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    assert unsupported.status_code == 415
    assert "TXT, DOCX и PDF" in unsupported.json()["detail"]
