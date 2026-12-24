// Draws an invoice PDF in the page with pdf.js (static/pdfjs/), so it shows whatever the browser's own PDF setting
// is (some download every PDF). The page's #pdf-viewer holds the file's address and the library's addresses; no
// inline script or style is used, as the CSP allows only files.
(function () {
  var box = document.getElementById("pdf-viewer");
  if (!box) return;
  var status = document.getElementById("pdf-status");
  var label = document.getElementById("pdf-zoom");
  // Zoom is a percentage of the PDF's actual size (100% = 96 dpi, so an A4 page is about 794 px wide). The page opens
  // at the width of the screen, but never larger than 100%; the steps go from a thumbnail up to 300%.
  var STEPS = [10, 25, 33, 50, 67, 75, 90, 100, 110, 125, 150, 200, 300];
  var CSS_PER_POINT = 96 / 72;
  var MAX_PIXELS = 16e6;             // the most a canvas may hold on a phone (iOS Safari's limit is about 16.7 million)
  var doc = null, percent = 100, pending = 0, firstWidth = 612;

  function say(text) { status.textContent = text; status.hidden = !text; }

  function fail(text) {
    say(text + " ");
    var link = document.createElement("a");
    link.href = box.dataset.raw;
    link.textContent = "Open the file itself";
    status.appendChild(link);
  }

  function show() { label.textContent = Math.round(percent) + "%"; }

  function fitPercent() {
    var fit = box.clientWidth / (firstWidth * CSS_PER_POINT) * 100;
    return Math.max(STEPS[0], Math.min(100, Math.floor(fit)));
  }

  // One page, drawn at the current zoom. The canvas is sharp on a dense screen without going over MAX_PIXELS.
  async function paint(page) {
    var css = page.getViewport({ scale: percent / 100 * CSS_PER_POINT });
    var ratio = Math.min(window.devicePixelRatio || 1, Math.sqrt(MAX_PIXELS / (css.width * css.height)));
    var viewport = page.getViewport({ scale: percent / 100 * CSS_PER_POINT * ratio });
    var canvas = document.createElement("canvas");
    canvas.width = Math.floor(viewport.width);
    canvas.height = Math.floor(viewport.height);
    canvas.style.width = Math.floor(css.width) + "px";
    canvas.style.height = Math.floor(css.height) + "px";
    await page.render({ canvas: canvas, canvasContext: canvas.getContext("2d"), viewport: viewport }).promise;
    return canvas;
  }

  // All pages at the current zoom. The first load shows each page as it is ready; a zoom swaps them all at once, so the
  // page doesn't jump to the top while it redraws.
  async function draw(progressive) {
    var mine = ++pending;           // a newer draw (zoom, resize) abandons this one
    var drawn = [];
    for (var n = 1; n <= doc.numPages; n++) {
      var page = await doc.getPage(n);
      if (mine !== pending) return;
      var canvas = await paint(page);
      if (mine !== pending) return;
      drawn.push(canvas);
      if (progressive) { if (n === 1) { box.replaceChildren(canvas); say(""); } else { box.appendChild(canvas); } }
    }
    if (!progressive) box.replaceChildren.apply(box, drawn);
  }

  function zoomTo(next) {
    if (!doc || next === percent) return;
    percent = next;
    show();
    draw(false).catch(function () { fail("The invoice couldn't be drawn."); });
  }

  function stepFrom(direction) {
    if (direction > 0) { return STEPS.find(function (s) { return s > percent + 0.5; }) || STEPS[STEPS.length - 1]; }
    return STEPS.slice().reverse().find(function (s) { return s < percent - 0.5; }) || STEPS[0];
  }

  document.querySelectorAll("[data-zoom]").forEach(function (button) {
    button.addEventListener("click", function () {
      var direction = Number(button.dataset.zoom);
      zoomTo(direction === 0 ? fitPercent() : stepFrom(direction));
    });
  });

  var resizing = null, lastWidth = box.clientWidth;
  window.addEventListener("resize", function () {
    clearTimeout(resizing);
    resizing = setTimeout(function () {
      if (doc && box.clientWidth !== lastWidth) { lastWidth = box.clientWidth; zoomTo(fitPercent()); }
    }, 250);
  });

  // The file's bytes, with a percentage while they arrive (the address says how long it is when the server knows).
  async function download() {
    var response = await fetch(box.dataset.src, { credentials: "same-origin" });
    if (!response.ok) throw new Error("HTTP " + response.status);
    var total = Number(response.headers.get("Content-Length")) || 0;
    if (!response.body || !total) return new Uint8Array(await response.arrayBuffer());
    var reader = response.body.getReader(), got = 0, chunks = [];
    for (;;) {
      var part = await reader.read();
      if (part.done) break;
      chunks.push(part.value);
      got += part.value.length;
      say("Loading the invoice… " + Math.floor(got / total * 100) + "%");
    }
    var bytes = new Uint8Array(got), at = 0;
    chunks.forEach(function (chunk) { bytes.set(chunk, at); at += chunk.length; });
    return bytes;
  }

  (async function () {
    try {
      // The library and the file load at the same time: neither waits for the other.
      var results = await Promise.all([import(box.dataset.lib), download()]);
      var pdfjs = results[0];
      pdfjs.GlobalWorkerOptions.workerSrc = box.dataset.worker;
      say("Drawing the invoice…");
      doc = await pdfjs.getDocument({ data: results[1] }).promise;
      var first = await doc.getPage(1);
      firstWidth = first.getViewport({ scale: 1 }).width;
      percent = fitPercent();
      show();
      await draw(true);
    } catch (e) {
      fail("The invoice couldn't be shown here" + (e && /^HTTP/.test(e.message) ? " (" + e.message + ")." : "."));
    }
  })();
})();
