# Native reader text direction without generated bidi markers

We removed the custom mixed-language mode and all generated Unicode directional controls (`RLM`, `LRM`, `LRI`, `RLI`, `FSI`, `PDI`) from rendered outputs, leaving three standalone output languages (Arabic, English, French) and letting Markdown readers handle text direction natively. Generated bidi isolates and direction marks broke mixed-direction formulas, punctuation, and headings inconsistently across readers, while verbatim original course, chapter, topic, and exercise titles already solve the need to match source terminology without a custom mix prompt.

## Considered Options

- **Keep Unicode bidi isolates (`RLM`/`LRI`/`PDI`) for Arabic outputs**: Rejected because readers (including Zed) handle explicit bidi controls inconsistently around formulas, punctuation, and Markdown links.
- **Keep custom mixed-language mode (`D Custom mix`)**: Rejected because verbatim preservation of original source titles across all output languages removes the main reason students needed mixing instructions.

## Consequences

- `scripts/markdown_lint.py` rejects generated bidi control characters in new outputs.
- `scripts/progress.py` retains bidi stripping on read so upgrading existing RTL checklists preserves all checkmarks and inline notes, and saved `"custom"` profiles resolve silently to their base prose language on upgrade.
