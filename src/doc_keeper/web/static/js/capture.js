/* Capture screen: collect the pages of one document, then hand them to the offline queue. */
(function () {
  "use strict";
  var pages = [];          // { file, url } in document order
  var draftId = null;      // set when the screen was opened from the Android Share menu
  var usedCamera = false;

  var cameraInput = document.getElementById("camera-input");
  var photoInput = document.getElementById("photo-input");
  var fileInput = document.getElementById("file-input");
  var maxPages = Number(document.getElementById("capture").dataset.maxPages);
  var splitRow = document.getElementById("split-row");
  var splitEl = document.getElementById("split");
  var splitHint = document.getElementById("split-hint");
  var splitHintText = splitHint.textContent;
  // Word, Excel and email files: the vault converts them, so each stays its own document.
  var wholeTypes = (document.getElementById("capture").dataset.whole || "").split(",");
  function wholeFile(file) {
    var ext = /\.[a-z0-9]+$/i.exec(file.name || "");
    return wholeTypes.indexOf(file.type) >= 0 || (ext && wholeTypes.indexOf(ext[0].toLowerCase()) >= 0);
  }
  var pagesCard = document.getElementById("pages-card");
  var pagesEl = document.getElementById("pages");
  var saveBtn = document.getElementById("save");
  var typeEl = document.getElementById("doc-type");
  var titleEl = document.getElementById("doc-title");
  var noteEl = document.getElementById("doc-note");
  var personEl = document.getElementById("doc-person");
  var thingEl = document.getElementById("doc-thing");

  function previewable(file) {
    return /^image\//.test(file.type) && !/hei[cf]/i.test(file.type) && !/\.hei[cf]$/i.test(file.name || "");
  }

  function iconButton(icon, label, onClick) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "icon-btn";
    b.setAttribute("aria-label", label);
    b.innerHTML = '<svg aria-hidden="true"><use href="#i-' + icon + '"/></svg>';
    b.addEventListener("click", onClick);
    return b;
  }

  function render() {
    pagesEl.innerHTML = "";
    pages.forEach(function (page, index) {
      var tile = document.createElement("div");
      tile.className = "page-thumb";
      if (page.url) {
        var img = document.createElement("img");
        img.src = page.url;
        img.alt = "Page " + (index + 1);
        tile.appendChild(img);
      } else {
        var label = document.createElement("div");
        label.className = "pdf";
        var ext = /\.([a-z0-9]+)$/i.exec(page.file.name || "");
        label.textContent = /pdf/i.test(page.file.type) ? "PDF" : (ext ? ext[1].toUpperCase() : "FILE");
        tile.appendChild(label);
      }
      var num = document.createElement("span");
      num.className = "num";
      num.textContent = index + 1;
      tile.appendChild(num);
      var tools = document.createElement("div");
      tools.className = "tools";
      tools.appendChild(iconButton("left", "Move earlier", function () { move(index, -1); }));
      tools.appendChild(iconButton("x", "Remove page", function () { removePage(index); }));
      tools.appendChild(iconButton("right", "Move later", function () { move(index, 1); }));
      tile.appendChild(tools);
      pagesEl.appendChild(tile);
    });
    var add = document.createElement("button");
    add.type = "button";
    add.className = "add-tile";
    add.setAttribute("aria-label", "Add another page");
    add.innerHTML = '<svg class="ic" aria-hidden="true"><use href="#i-plus"/></svg>';
    add.addEventListener("click", function () { cameraInput.click(); });
    pagesEl.appendChild(add);

    pagesCard.hidden = pages.length === 0;
    splitRow.hidden = pages.length < 2;
    if (pages.length < 2) splitEl.checked = false;
    var mustSplit = pages.length > 1 && pages.some(function (p) { return wholeFile(p.file); });
    if (mustSplit) splitEl.checked = true;
    splitEl.disabled = mustSplit;
    splitHint.textContent = mustSplit
      ? "Word, Excel and email files are always saved as their own documents."
      : splitHintText;
    var split = splitEl.checked;
    var tooMany = !split && pages.length > maxPages;
    // Separate documents each get their own title from Keeper, so one typed title would be wrong.
    titleEl.disabled = split;
    titleEl.placeholder = split ? "Keeper titles each one" : "e.g. Dishwasher receipt";
    saveBtn.disabled = pages.length === 0 || tooMany;
    if (!pages.length) saveBtn.textContent = "Save document";
    else if (split) saveBtn.textContent = "Save " + pages.length + " documents";
    else if (tooMany) saveBtn.textContent = "One document holds up to " + maxPages + " pages";
    else saveBtn.textContent = "Save document (" + pages.length + (pages.length === 1 ? " page)" : " pages)");
  }

  function addFiles(files) {
    Array.prototype.forEach.call(files, function (file) {
      pages.push({ file: file, url: previewable(file) ? URL.createObjectURL(file) : null });
    });
    render();
  }

  function move(index, delta) {
    var target = index + delta;
    if (target < 0 || target >= pages.length) return;
    var item = pages.splice(index, 1)[0];
    pages.splice(target, 0, item);
    render();
  }

  function removePage(index) {
    var item = pages.splice(index, 1)[0];
    if (item && item.url) URL.revokeObjectURL(item.url);
    render();
  }

  function reset() {
    pages.forEach(function (p) { if (p.url) URL.revokeObjectURL(p.url); });
    pages = [];
    draftId = null;
    usedCamera = false;
    splitEl.checked = false;
    typeEl.value = "";
    titleEl.value = "";
    noteEl.value = "";
    if (personEl) personEl.value = "";
    if (thingEl) thingEl.value = "";
    history.replaceState(null, "", location.pathname);
    render();
  }

  function hints(withTitle) {
    var h = {};
    if (typeEl.value) h.doc_type = typeEl.value;
    if (withTitle && titleEl.value.trim()) h.title = titleEl.value.trim();
    if (noteEl.value.trim()) h.note = noteEl.value.trim();
    if (personEl && personEl.value) h.person_id = personEl.value;
    if (thingEl && thingEl.value) h.item_id = thingEl.value;
    return h;
  }

  document.getElementById("take-photo").addEventListener("click", function () { cameraInput.click(); });
  document.getElementById("pick-photos").addEventListener("click", function () { photoInput.click(); });
  document.getElementById("pick-files").addEventListener("click", function () { fileInput.click(); });
  cameraInput.addEventListener("change", function () {
    if (cameraInput.files.length) usedCamera = true;
    addFiles(cameraInput.files);
    cameraInput.value = "";
  });
  [photoInput, fileInput].forEach(function (input) {
    input.addEventListener("change", function () {
      addFiles(input.files);
      input.value = "";
    });
  });
  splitEl.addEventListener("change", render);

  /* Desktop: drop files anywhere on the page, or paste a screenshot or copied files. */
  var overlay = document.getElementById("drop-overlay");
  var dragDepth = 0;
  function carriesFiles(e) {
    return e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types, "Files") >= 0;
  }
  document.addEventListener("dragenter", function (e) {
    if (!carriesFiles(e)) return;
    e.preventDefault();
    dragDepth++;
    overlay.hidden = false;
  });
  document.addEventListener("dragover", function (e) {
    if (carriesFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; }
  });
  document.addEventListener("dragleave", function (e) {
    if (!carriesFiles(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) overlay.hidden = true;
  });
  document.addEventListener("drop", function (e) {
    if (!carriesFiles(e)) return;
    e.preventDefault();
    dragDepth = 0;
    overlay.hidden = true;
    addFiles(e.dataTransfer.files);
  });
  document.addEventListener("paste", function (e) {
    var files = e.clipboardData && e.clipboardData.files;
    if (!files || !files.length) return;  // ordinary text paste into a field
    e.preventDefault();
    addFiles(files);
    DK.toast(files.length === 1 ? "Pasted 1 page." : "Pasted " + files.length + " pages.");
  });

  /* One capture for the whole document, or one per page when split. A split shared draft is
   * replaced by its per-page captures in the same transaction. */
  function captures() {
    var source = draftId ? "share" : (usedCamera ? "camera" : "upload");
    var files = pages.map(function (p) { return p.file; });
    if (!splitEl.checked) {
      return [{ capture: { id: draftId || DKQueue.uuid(), source: source, hints: hints(true), status: "queued" },
                files: files }];
    }
    return files.map(function (file) {
      return { capture: { id: DKQueue.uuid(), source: source, hints: hints(false), status: "queued" },
               files: [file] };
    });
  }

  saveBtn.addEventListener("click", async function () {
    if (!pages.length) return;
    saveBtn.disabled = true;
    var batch = captures();
    try {
      await DKQueue.saveAll(batch, splitEl.checked ? draftId : null);
    } catch (err) {
      saveBtn.disabled = false;
      DK.toast("Could not save on this phone: " + (err && err.message ? err.message : err));
      return;
    }
    reset();
    DK.toast(batch.length > 1 ? "Saved " + batch.length + " documents. Uploading..." : "Saved. Uploading...");
    DK.requestBackgroundSync();
    var result = await DK.flush();
    if (result.sent > 1) DK.toast("Uploaded " + result.sent + " documents. Keeper is filing them.");
    else if (result.sent) DK.toast("Uploaded. Keeper is filing it.");
    else if (result.rejected) DK.toast("The homelab refused it. See below.");
    else if (result.pending) DK.toast("Saved on this phone. It will upload when the homelab is reachable.", 5000);
  });

  async function loadDraft(id) {
    var capture = await DKQueue.get(id);
    if (!capture) return;
    var items = await DKQueue.pages(id);
    draftId = id;
    if (capture.hints && capture.hints.title) titleEl.value = capture.hints.title;
    addFiles(items.map(function (p) { return new File([p.blob], p.name, { type: p.type }); }));
    DK.toast("Shared file ready. Add details if you like, then save.");
  }

  var params = new URLSearchParams(location.search);
  if (params.get("draft")) loadDraft(params.get("draft"));
  if (params.get("error")) DK.toast(params.get("error"), 6000);
  if (params.get("shared") === "none") DK.toast("Nothing was shared. Try sharing the file again.");
  render();
})();
