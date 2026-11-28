/* Browser preview logic — talks to preview/server.py, which runs converter.py. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const dropzone = $("dropzone");
  const fileList = $("fileList");
  const logEl = $("log");
  const statusEl = $("status");
  const progressFill = $("progressFill");
  const progressLabel = $("progressLabel");
  const progressEl = $("progress");
  const cancelBtn = $("cancelBtn");
  const outputEl = $("output");
  const outputBody = $("outputBody");
  const dropNote = $("dropNote");

  let knownFiles = [];
  let busy = false;
  let selectedRunToken = 0;

  const options = () => ({
    extract: $("opt-extract").checked,
    overwrite: $("opt-overwrite").checked,
    frontmatter: $("opt-frontmatter").checked,
    raw_tables: $("opt-rawtables").checked,
  });

  const lineClass = (text) => {
    if (text.startsWith("[OK]")) return "ok";
    if (text.startsWith("[SKIP]")) return "skip";
    if (text.startsWith("[ERR]")) return "err";
    if (text.startsWith("[WARN]")) return "warn";
    if (text.startsWith("[INFO]")) return "info";
    return "";
  };

  function appendLog(text) {
    const empty = logEl.querySelector(".log-empty");
    if (empty) empty.remove();
    const div = document.createElement("div");
    div.className = `log-line ${lineClass(text)}`;
    div.textContent = text.replace(/ {2}/g, "\u00a0\u00a0");
    logEl.appendChild(div);
    logEl.scrollTop = logEl.scrollHeight;
  }

  function setBusy(value) {
    busy = value;
    document.body.classList.toggle("busy", value);
    // The preview API answers each batch in a single synchronous request, so
    // there is nothing to interrupt. Cancel stays disabled and explains why;
    // real cancellation lives in the native app (worker.request_cancel()).
    cancelBtn.disabled = true;
    document.querySelectorAll(".chip").forEach((chip) => {
      chip.disabled = value;
    });
  }

  function setProgress(done, total, label) {
    const pct = total > 0 ? Math.round((done / total) * 100) : 0;
    progressFill.style.width = `${pct}%`;
    progressLabel.textContent = label;
    progressEl.setAttribute("aria-valuemax", String(total || 1));
    progressEl.setAttribute("aria-valuenow", String(done));
  }

  async function loadFiles() {
    try {
      const response = await fetch("/api/files");
      const payload = await response.json();
      knownFiles = payload.files || [];
    } catch (error) {
      knownFiles = [];
    }
    renderChips();
  }

  function renderChips() {
    fileList.innerHTML = "";
    knownFiles.forEach((file) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = `chip ${file.kind === "html" ? "" : "other"}`.trim();
      chip.disabled = busy;
      chip.innerHTML = `<span class="dot"></span><span>${file.name}</span>`;
      chip.addEventListener("click", () => convert([file.name]));
      fileList.appendChild(chip);
    });
  }

  function renderOutput(samples) {
    outputBody.innerHTML = "";
    if (!samples || samples.length === 0) {
      outputEl.hidden = true;
      return;
    }
    outputEl.hidden = false;
    samples.forEach((sample) => {
      const card = document.createElement("div");
      card.className = "sample";
      const head = document.createElement("div");
      head.className = "sample-head";
      const title = document.createElement("span");
      title.textContent = sample.name;
      head.appendChild(title);
      if (sample.image) {
        const asset = document.createElement("span");
        asset.className = "asset";
        asset.textContent = sample.image;
        head.appendChild(asset);
      }
      const pre = document.createElement("pre");
      pre.textContent = sample.markdown;
      card.appendChild(head);
      card.appendChild(pre);
      outputBody.appendChild(card);
    });
  }

  async function convert(files) {
    if (busy || !files || files.length === 0) return;
    const token = ++selectedRunToken;
    setBusy(true);
    setProgress(0, files.length, `0 / ${files.length} files (0%)`);
    statusEl.textContent = `Converting ${files.length} file(s)…`;
    outputEl.hidden = true;

    try {
      const response = await fetch("/api/convert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ files, options: options() }),
      });
      const result = await response.json();
      if (token !== selectedRunToken) return;

      const total = result.total || files.length;
      let done = 0;
      (result.log || []).forEach((line) => {
        appendLog(line);
        if (line.startsWith("[OK]") || line.startsWith("[ERR]")) {
          done += 1;
          setProgress(done, total, `${done} / ${total} files (${Math.round((done / total) * 100)}%)`);
        }
      });

      setProgress(total, total || 1, total ? `Done (${total} / ${total})` : "Idle");
      statusEl.textContent = `Finished — ${result.converted} converted, ${result.failed} failed.`;
      renderOutput(result.samples);
    } catch (error) {
      appendLog(`[ERR] Preview request failed: ${error}`);
      statusEl.textContent = "Preview request failed — see the log.";
    } finally {
      if (token === selectedRunToken) setBusy(false);
    }
  }

  /* --- drag and drop --- */
  const dragHasFiles = (event) =>
    event.dataTransfer && Array.from(event.dataTransfer.types || []).includes("Files");

  dropzone.addEventListener("dragenter", (event) => {
    if (!dragHasFiles(event)) return;
    event.preventDefault();
    dropzone.classList.add("drag");
  });
  dropzone.addEventListener("dragover", (event) => {
    if (!dragHasFiles(event)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag"));
  dropzone.addEventListener("drop", (event) => {
    event.preventDefault();
    dropzone.classList.remove("drag");
    if (!event.dataTransfer) return;
    const names = Array.from(event.dataTransfer.files).map((file) => file.name);
    const known = names.filter((name) => knownFiles.some((entry) => entry.name === name));
    const unknown = names.filter((name) => !known.includes(name));
    unknown.forEach((name) => appendLog(`[SKIP] ${name} (not in this preview)`));
    if (known.length) {
      convert(known);
    } else {
      appendLog("[WARN] No .html/.htm files found in the selection.");
      statusEl.textContent = "Nothing to convert — use the sample files above.";
    }
  });

  dropzone.addEventListener("click", () => {
    if (busy) return;
    appendLog("[INFO] The native app opens a file dialog here — using the sample files in this preview.");
    dropNote.textContent = "Preview: pick a sample file above to convert it.";
    fileList.scrollIntoView({ behavior: "smooth", block: "nearest" });
  });
  dropzone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      dropzone.click();
    }
  });

  $("browseBtn").addEventListener("click", () => {
    if (busy) return;
    appendLog("[INFO] Browsing sample files — click one to convert it.");
    fileList.scrollIntoView({ behavior: "smooth", block: "center" });
  });

  $("browseFolderBtn").addEventListener("click", () => {
    if (busy) return;
    // Mirrors the native "Browse Folder…": every page in the folder is queued.
    const pages = knownFiles.filter((file) => file.kind === "html").map((file) => file.name);
    appendLog(`[INFO] Folder selection: ${pages.length} page(s) found.`);
    convert(pages);
  });

  $("clearBtn").addEventListener("click", () => {
    logEl.innerHTML = '<div class="log-empty">Conversion results appear here.</div>';
    outputEl.hidden = true;
    setProgress(0, 1, "Idle");
    statusEl.textContent = "Ready — drop some HTML files to get started.";
  });

  cancelBtn.addEventListener("click", () => {
    // Unreachable while disabled; kept so the control stays honest if enabled.
    appendLog(
      "[INFO] Cancellation runs in the native app. This preview answers each batch in one request.",
    );
  });

  loadFiles();
  setProgress(0, 1, "Idle");
  setBusy(false);
})();
