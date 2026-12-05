// Camera QR scanning. Uses the browser's built-in BarcodeDetector when available, otherwise the bundled jsQR.
// Everything here is local: no CDN. Failures are explained so the cause is obvious.
(function () {
  const btn = document.getElementById("start-scan");
  if (!btn) return;
  const stopBtn = document.getElementById("stop-scan");
  const status = document.getElementById("scan-status");
  const box = document.getElementById("scanner");
  const video = document.getElementById("video");
  const canvas = document.getElementById("canvas");
  const help = document.getElementById("camera-help");
  const picker = document.getElementById("camera-picker");
  const select = document.getElementById("camera-select");
  let stream = null, running = false, detector = null, startedAt = 0, hinted = false;

  function say(msg) { status.textContent = msg; }
  function showHelp(html) { help.innerHTML = html; help.hidden = false; }
  function stop() {
    running = false;
    if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
    video.srcObject = null; box.hidden = true; stopBtn.hidden = true; btn.hidden = false; btn.disabled = false;
  }
  function found(text) {
    stop(); say("QR code found. Opening…");
    document.getElementById("scan-payload").value = text;
    document.getElementById("scan-form").submit();
  }

  async function makeDetector() {
    if ("BarcodeDetector" in window) {
      try {
        const formats = await window.BarcodeDetector.getSupportedFormats();
        if (formats.includes("qr_code")) return new window.BarcodeDetector({ formats: ["qr_code"] });
      } catch (e) { /* fall through to jsQR */ }
    }
    return null;
  }

  async function tick() {
    if (!running) return;
    try {
      if (video.readyState >= 2 && video.videoWidth) {
        if (detector) {
          const codes = await detector.detect(video);
          if (codes.length && codes[0].rawValue) return found(codes[0].rawValue);
        } else if (window.jsQR) {
          canvas.width = video.videoWidth; canvas.height = video.videoHeight;
          const ctx = canvas.getContext("2d", { willReadFrequently: true });
          ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
          const img = ctx.getImageData(0, 0, canvas.width, canvas.height);
          const code = window.jsQR(img.data, img.width, img.height, { inversionAttempts: "attemptBoth" });
          if (code && code.data) return found(code.data);
        }
      }
    } catch (e) { /* keep trying */ }
    if (!hinted && Date.now() - startedAt > 20000) {
      hinted = true;
      say("Still looking. Hold the code steady, closer, and in good light. You can also upload a photo or report a problem with the code.");
    }
    requestAnimationFrame(tick);
  }

  function explain(err) {
    const name = err && err.name;
    if (name === "NotAllowedError" || name === "SecurityError") {
      say("Camera access was blocked.");
      showHelp("<strong>Allow the camera for this site.</strong><p>Click the camera or lock icon in your browser's address bar, set Camera to <em>Allow</em>, then press <em>Start camera</em> again. On Windows also check Settings → Privacy &amp; security → Camera, and make sure no other app is using it.</p>");
    } else if (name === "NotFoundError" || name === "OverconstrainedError") {
      say("No camera was found on this device.");
      showHelp("<strong>No camera available.</strong><p>Plug in or enable a camera, or use <em>Upload a QR photo</em> instead.</p>");
    } else if (name === "NotReadableError" || name === "AbortError") {
      say("The camera could not be opened.");
      showHelp("<strong>The camera is busy.</strong><p>Close other apps or browser tabs that use the camera (video calls, other scanners), then press <em>Start camera</em> again.</p>");
    } else {
      say("The camera could not be started.");
      showHelp("<strong>The camera is blocked or unavailable.</strong><p>Check that this site is allowed to use the camera (the camera or lock icon in the address bar), that no other app is using it, then press <em>Start camera</em>. Or use <em>Upload a QR photo</em> instead. (" + (name || "unknown error") + ")</p>");
    }
  }

  async function listCameras() {
    try {
      const cams = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
      if (cams.length > 1) {
        select.innerHTML = "";
        cams.forEach((c, i) => { const o = document.createElement("option"); o.value = c.deviceId; o.textContent = c.label || ("Camera " + (i + 1)); select.appendChild(o); });
        const cur = stream && stream.getVideoTracks()[0] && stream.getVideoTracks()[0].getSettings().deviceId;
        if (cur) select.value = cur;
        picker.hidden = false;
      }
    } catch (e) { /* optional */ }
  }

  async function open(deviceId) {
    const tries = deviceId
      ? [{ video: { deviceId: { exact: deviceId } } }]
      : [{ video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 } } }, { video: true }];
    let lastErr;
    for (const constraints of tries) {
      try { return await navigator.mediaDevices.getUserMedia(constraints); } catch (e) {
        lastErr = e;
        if (e.name === "NotAllowedError" || e.name === "SecurityError") break;   // asking again will not help
      }
    }
    throw lastErr;
  }

  async function start(deviceId) {
    help.hidden = true; hinted = false;
    if (!window.isSecureContext) {
      say("The camera needs a secure page.");
      showHelp("<strong>Open this site as <code>http://localhost:5000</code> or <code>http://127.0.0.1:5000</code>.</strong><p>Browsers only allow the camera on localhost or HTTPS. A network address such as <code>http://192.168…</code> is blocked. Use <em>Upload a QR photo</em>, or see the README for HTTPS on a phone.</p>");
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      say("This browser cannot use the camera here. Use Upload a QR photo instead.");
      return;
    }
    if (stream) stop();
    btn.disabled = true; say("Requesting the camera… choose Allow if your browser asks.");
    try {
      stream = await open(deviceId);
      video.srcObject = stream; await video.play();
      detector = await makeDetector();
      if (!detector && !window.jsQR) { stop(); say("The scanner could not load. Use Upload a QR photo instead."); return; }
      box.hidden = false; btn.hidden = true; stopBtn.hidden = false;
      await listCameras();
      say("Point the camera at the QR code.");
      running = true; startedAt = Date.now(); requestAnimationFrame(tick);
    } catch (e) {
      stop(); explain(e);
    }
  }

  btn.addEventListener("click", () => start());
  stopBtn.addEventListener("click", () => { stop(); say("Camera stopped."); });
  select.addEventListener("change", () => start(select.value));
  window.addEventListener("pagehide", stop);
  // Start straight away, except right after a failed scan: the camera would still be pointing at the same
  // wrong code and would loop. In that case the person presses Start camera when ready.
  const card = document.getElementById("camera-card");
  if (!card || card.dataset.autostart !== "0") start();
})();
