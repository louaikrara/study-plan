# Zero-dependency stdlib document preparation with SHA-256 caching

We keep the local skill free of mandatory third-party Python packages by building document preparation on the Python 3.10+ standard library, auto-detecting optional local PDF tools (Poppler `pdfinfo`, `pdftotext`, `pdfimages`, `pdftoppm`, plus any already-installed Python PDF libraries) and caching extracted per-page text under `.exam-prep/prep/<sha256>/`. Preparing documents before worker dispatch avoids repeated worker timeouts, analyzes duplicate files once, and supplies workers with only their assigned page ranges without adding a `pip`/`uv` install step that breaks zero-setup portability across student machines.

## Considered Options

- **Require a Python PDF library (`pymupdf` or `pypdf`) installed via `pip`/`uv`**: Rejected because requiring package installation or virtual environments breaks the zero-dependency installer promise across Linux, macOS, and Windows.
- **Keep document preparation prompt-only inside each worker**: Rejected because workers repeatedly re-parse large PDFs, duplicate files get analyzed multiple times, and scanned or diagram-heavy course/TD/TP PDFs time out or fail extraction.

## Consequences

- Compact per-page text caches persist under `.exam-prep/prep/<sha256>/` across runs and updates for identical files; rendered page PNGs for scanned or diagram-heavy pages follow the existing disposable-render retention policy (`remove` after validation by default, `keep` only by choice).
- Large PDFs exceeding the page-range split threshold (default 20 pages) are partitioned into bounded slices before dispatch.
- When local PDF CLI tools are absent, preparation degrades cleanly with an explicit disclosure rather than failing silently.
