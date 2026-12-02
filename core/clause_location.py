"""Verify a numbered transcription against an inclusive physical page range."""

import re
import unicodedata


def matches_numbered_pages(parts, number, body):
    def compact(value):
        return ''.join(unicodedata.normalize('NFC', value).split())

    pages = [compact(p) for p in parts]
    number, body = compact(number), compact(body)
    if not pages or not all(pages) or not number or not body:
        return False
    # Reject suffixes of other numeric headings (e.g. 3.1 inside 13.1).
    pattern = r'(?<![\d.])' + re.escape(number + body)
    return any(m.start() < len(pages[0]) and m.end() > sum(map(len, pages[:-1]))
               for m in re.finditer(pattern, ''.join(pages)))
