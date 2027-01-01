"""Read path bounds without allocating Point objects for every plot segment."""
import pymupdf as fitz


def paths(page):
    """For callers that only use bounds, colour and path operation names."""
    compact = getattr(page, "get_cdrawings", None)
    if compact is None:
        yield from page.get_drawings()
        return
    for path in compact():
        path["rect"] = fitz.Rect(path["rect"])
        yield path
