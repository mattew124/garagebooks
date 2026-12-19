// Draws an invoice PDF in the page with pdf.js (static/pdfjs/), so it shows whatever the browser's own PDF setting
// is (some download every PDF). The page's #pdf-viewer holds the file's address and the library's addresses; no
// inline script or style is used, as the CSP allows only files.
(function () {
  var box = document.getElementById("pdf-viewer");
  if (!box) return;
  var status = document.getElementById("pdf-status");
  var zooms = [0.6, 0.8, 1, 1.25, 1.5, 2, 3];
  var zoom = 2;                      // an index into zooms: 1 = the width of the page area
  var doc = null, pending = 0;

  function say(text) { status.textContent = text; status.hidden = !text; }

  function fail(text) {
    say(text + " ");
    var link = document.createElement("a");
    link.href = box.dataset.raw;
    link.textContent = "Open the file itself";
    status.appendChild(link);
  }

  async function draw() {
    var mine = ++pending;           // a newer draw (resize, zoom) abandons this one
    var width = box.clientWidth;
    var ratio = window.devicePixelRatio || 1;
    var canvases = [];
    for (var n = 1; n <= doc.numPages; n++) {
      var page = await doc.getPage(n);
      if (mine !== pending) return;
      var base = page.getViewport({ scale: 1 });
      var scale = (width / base.width) * zooms[zoom];
      var viewport = page.getViewport({ scale: scale * ratio });
      var canvas = document.createElement("canvas");
      canvas.width = Math.floor(viewport.width);
      canvas.height = Math.floor(viewport.height);
      canvas.style.width = Math.floor(viewport.width / ratio) + "px";
      canvas.style.height = Math.floor(viewport.height / ratio) + "px";
      await page.render({ canvas: canvas, canvasContext: canvas.getContext("2d"), viewport: viewport }).promise;
      if (mine !== pending) return;
      canvases.push(canvas);
      if (n === 1) { box.replaceChildren(canvas); say(""); } else { box.appendChild(canvas); }
    }
  }

  function zoomBy(step) {
    var next = Math.min(zooms.length - 1, Math.max(0, zoom + step));
    if (next === zoom || !doc) return;
    zoom = next;
    draw().catch(function () { fail("The invoice couldn't be drawn."); });
  }
  document.querySelectorAll("[data-zoom]").forEach(function (button) {
    button.addEventListener("click", function () { zoomBy(Number(button.dataset.zoom)); });
  });

  var resizing = null, lastWidth = box.clientWidth;
  window.addEventListener("resize", function () {
    clearTimeout(resizing);
    resizing = setTimeout(function () {
      if (doc && box.clientWidth !== lastWidth) { lastWidth = box.clientWidth; draw().catch(function () {}); }
    }, 250);
  });

  (async function () {
    try {
      var pdfjs = await import(box.dataset.lib);
      pdfjs.GlobalWorkerOptions.workerSrc = box.dataset.worker;
      var response = await fetch(box.dataset.src, { credentials: "same-origin" });
      if (!response.ok) { fail("The invoice couldn't be loaded (" + response.status + ")."); return; }
      doc = await pdfjs.getDocument({ data: new Uint8Array(await response.arrayBuffer()) }).promise;
      await draw();
    } catch (e) {
      fail("The invoice couldn't be shown here.");
    }
  })();
})();
