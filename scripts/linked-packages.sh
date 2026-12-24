#!/bin/sh
# Runs inside the app's image (sbom.yml): prints the Debian packages that own every program and library the
# app loads: Python, its compiled packages, poppler and tesseract, and every library those link (ldd resolves
# the whole chain). A package not listed is installed but never loaded by the app. Loading is not the same as
# reaching the vulnerable code, so this narrows a review; it doesn't replace one. tests/test_sbom_usage.py.
set -e
{
    readlink -f /usr/local/bin/python3
    find /usr/local/lib -name '*.so*' -type f 2>/dev/null
    for b in pdftotext pdftoppm pdfinfo pdfimages pdftocairo tesseract; do command -v "$b" || true; done
} > /tmp/roots
while read -r f; do
    echo "$f"
    ldd "$f" 2>/dev/null | awk '/=> \// {print $3}'
done < /tmp/roots | xargs readlink -f | sort -u > /tmp/files
# dpkg records some files under /usr and some under / (merged /usr), so try both spellings.
while read -r f; do
    dpkg -S "$f" 2>/dev/null || dpkg -S "${f#/usr}" 2>/dev/null || true
done < /tmp/files | cut -d: -f1 | sort -u
