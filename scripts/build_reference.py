"""
Builds docs/ANPR-Pipeline-Reference.pdf from docs/PIPELINE_REFERENCE.md:  make docs-reference

    PIPELINE_REFERENCE.md  --(python-markdown)-->  HTML with print styles  --(headless Chrome)-->  PDF

Same way as scripts/build_docs.py (the guide), whose styles it reuses.
"""
import datetime
import subprocess
import tempfile
from pathlib import Path

import markdown

from build_docs import CSS, DOCS, chrome

SOURCE, OUT = DOCS / "PIPELINE_REFERENCE.md", DOCS / "ANPR-Pipeline-Reference.pdf"

EXTRA_CSS = """
td, th { overflow-wrap: break-word; }
td code, th code { white-space: normal; overflow-wrap: break-word; font-size: 8.4pt; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 8.2pt; }
h2 { font-size: 18pt; }
ol { columns: 2; column-gap: 14mm; }
"""


def main() -> None:
    body = markdown.markdown(SOURCE.read_text(), extensions=["tables", "fenced_code", "toc", "sane_lists"])
    cover = f"""<section class="cover">
      <h0>ANPR Pipeline</h0><div class="sub">Complete Reference</div><div class="bar"></div>
      <div>Flow · data stored · Kafka messages · rules · failures · housekeeping · retries · limits ·
           configuration · pluggable parts · next steps</div>
      <div class="meta">Built {datetime.date.today():%d %B %Y} from docs/PIPELINE_REFERENCE.md (make docs-reference)</div>
      </section>"""
    html = f"""<!doctype html><html><head><meta charset="utf-8"><title>ANPR Pipeline Reference</title>
      <base href="{DOCS.as_uri()}/"><style>{CSS}{EXTRA_CSS}</style></head><body>{cover}{body}</body></html>"""
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "reference.html"
        page.write_text(html)
        subprocess.run([chrome(), "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        "--allow-file-access-from-files", f"--print-to-pdf={OUT}", page.as_uri()],
                       check=True, capture_output=True, timeout=180)
    print(f"Written: {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
