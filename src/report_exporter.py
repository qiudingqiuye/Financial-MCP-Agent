"""
Small stdlib-only report exporters for the local web UI.

The DOCX writer creates a minimal Office Open XML document. The PDF route uses
the browser's print flow by serving a printable HTML page, which keeps Chinese
text rendering reliable without adding heavyweight dependencies.
"""
from __future__ import annotations

import html
import sys
import zipfile
from pathlib import Path


def _plain_lines(markdown_text: str) -> list[str]:
    lines: list[str] = []
    for raw_line in markdown_text.splitlines():
        line = raw_line.strip()
        if not line:
            lines.append("")
            continue
        line = line.lstrip("#").strip()
        if line.startswith("- "):
            line = "• " + line[2:]
        line = line.replace("**", "").replace("`", "")
        lines.append(line)
    return lines


def export_docx(markdown_text: str, output_path: Path) -> Path:
    """Write a minimal DOCX file containing the report text."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    paragraphs = []
    for line in _plain_lines(markdown_text):
        escaped = html.escape(line)
        paragraphs.append(
            "<w:p><w:r><w:rPr><w:rFonts w:eastAsia=\"Microsoft YaHei\"/></w:rPr>"
            f"<w:t xml:space=\"preserve\">{escaped}</w:t></w:r></w:p>"
        )

    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    {''.join(paragraphs)}
    <w:sectPr>
      <w:pgSz w:w="11906" w:h="16838"/>
      <w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/>
    </w:sectPr>
  </w:body>
</w:document>"""
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", rels)
        archive.writestr("word/document.xml", document_xml)
    return output_path


def main() -> int:
    if len(sys.argv) != 4:
        print("Usage: report_exporter.py input.md docx output.docx", file=sys.stderr)
        return 2
    input_path = Path(sys.argv[1])
    export_format = sys.argv[2]
    output_path = Path(sys.argv[3])
    markdown_text = input_path.read_text(encoding="utf-8")
    if export_format != "docx":
        print(f"Unsupported format: {export_format}", file=sys.stderr)
        return 2
    export_docx(markdown_text, output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

