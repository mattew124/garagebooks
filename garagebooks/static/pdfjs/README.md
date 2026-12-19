# pdf.js (vendored)

[pdf.js](https://github.com/mozilla/pdf.js) 6.5.438, Apache-2.0 (`LICENSE` here), taken unmodified from the `pdfjs-dist`
npm package: `build/pdf.min.mjs` and `build/pdf.worker.min.mjs`. `../pdf-viewer.js` uses it to draw an invoice in the
page, so the browser's own PDF setting (some browsers download PDFs) doesn't matter. To update, replace both files
from a newer `pdfjs-dist` and run the browser tests (`tests/e2e/test_local_folder.py`).
