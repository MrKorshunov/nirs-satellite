"""Recover the page map from a draft export for the native Word TOC cache."""
import argparse
import json
from pathlib import Path
import subprocess

from docx import Document


def normalize(text):
    return " ".join(text.split())


def locate_headings(docx, pdf):
    headings = [normalize(p.text) for p in Document(docx).paragraphs if p.style.name in {"Heading 1", "Heading 2"}]
    text = subprocess.check_output(["pdftotext", "-layout", str(pdf), "-"], text=True)
    pages = text.split("\f")
    contents = {}
    for heading in headings:
        for index, page in enumerate(pages[2:], 3):
            lines = [normalize(line) for line in page.splitlines() if line.strip()]
            if any(line == heading or " ".join(lines[i:i + 2]) == heading
                   for i, line in enumerate(lines)):
                contents[heading] = index
                break
    if len(contents) != len(headings):
        raise ValueError(f"Unmatched or duplicate headings: {set(headings) - contents.keys()}")
    return contents


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("docx", type=Path)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.write_text(json.dumps(locate_headings(args.docx, args.pdf), ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")


if __name__ == "__main__":
    main()
