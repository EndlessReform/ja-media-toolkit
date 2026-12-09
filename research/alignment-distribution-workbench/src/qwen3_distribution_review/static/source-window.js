(() => {
  const root = document.querySelector("#comparison");
  const canvas = document.querySelector("#comparison-canvas");
  const audio = document.querySelector("#source-window-audio");
  const button = document.querySelector("#source-window-play");
  const status = document.querySelector("#source-window-status");
  if (!root || !canvas || !audio || !button || !status) return;

  let geometry = null;
  let auditionStart = null;
  let loadedStart = null;
  let drag = null;
  let suppressClick = false;

  const sourceDuration = () =>
    geometry.comparison.reference_end_s - geometry.comparison.reference_start_s;

  const clampStart = value => Math.max(
    0,
    Math.min(value, geometry.comparison.audio_duration_s - sourceDuration())
  );

  const xFor = value => geometry.left +
    (value - geometry.domain[0]) / (geometry.domain[1] - geometry.domain[0]) *
    (geometry.right - geometry.left);

  const timeFor = clientX => {
    const bounds = canvas.getBoundingClientRect();
    const cssX = (clientX - bounds.left) * canvas.clientWidth / bounds.width;
    return geometry.domain[0] +
      (cssX - geometry.left) / (geometry.right - geometry.left) *
      (geometry.domain[1] - geometry.domain[0]);
  };

  const pointerPosition = event => {
    const bounds = canvas.getBoundingClientRect();
    return {
      x: (event.clientX - bounds.left) * canvas.clientWidth / bounds.width,
      y: (event.clientY - bounds.top) * canvas.clientHeight / bounds.height,
    };
  };

  const handleContains = event => {
    if (!geometry || auditionStart === null) return false;
    const position = pointerPosition(event);
    const x1 = Math.max(geometry.left, xFor(auditionStart));
    const x2 = Math.min(geometry.right, xFor(auditionStart + sourceDuration()));
    return position.x >= x1 - 5 && position.x <= x2 + 5 &&
      position.y >= 26 && position.y <= 46;
  };

  const updateStatus = message => {
    if (!geometry || auditionStart === null) return;
    const reference = geometry.comparison.reference_start_s;
    const end = auditionStart + sourceDuration();
    const offset = auditionStart - reference;
    const signed = `${offset >= 0 ? "+" : ""}${offset.toFixed(3)}s`;
    status.textContent =
      `${auditionStart.toFixed(3)}–${end.toFixed(3)}s · offset ${signed} · ` +
      `fixed duration ${sourceDuration().toFixed(3)}s${message ? ` · ${message}` : ""}`;
  };

  const invalidateAudio = () => {
    audio.pause();
    if (loadedStart === null && !audio.getAttribute("src")) return;
    loadedStart = null;
    audio.removeAttribute("src");
    audio.load();
    button.textContent = "Play dragged span";
  };

  const loadAudio = () => {
    if (loadedStart === auditionStart) return;
    const url = new URL(root.dataset.sourceWindowUrl, window.location.origin);
    url.searchParams.set("start_s", auditionStart.toFixed(3));
    audio.src = url;
    loadedStart = auditionStart;
  };

  const toggleAudio = () => {
    if (!audio.paused) {
      audio.pause();
      return;
    }
    loadAudio();
    audio.play().catch(() => updateStatus("press play if autoplay was blocked"));
  };

  const draw = nextGeometry => {
    geometry = nextGeometry;
    if (auditionStart === null) {
      auditionStart = geometry.comparison.reference_start_s;
      updateStatus("drag the top handle to audition another position");
    }
    const { context, height, left, right } = geometry;
    const rawLeft = xFor(auditionStart);
    const rawRight = xFor(auditionStart + sourceDuration());
    const visibleLeft = Math.max(left, rawLeft);
    const visibleRight = Math.min(right, rawRight);
    if (visibleRight <= visibleLeft) return;

    context.save();
    context.fillStyle = "rgba(242,163,59,.16)";
    context.fillRect(visibleLeft, 26, visibleRight - visibleLeft, height - 52);
    context.strokeStyle = "#8d550d";
    context.lineWidth = 2;
    context.setLineDash([6, 4]);
    context.strokeRect(visibleLeft, 27, visibleRight - visibleLeft, height - 54);
    context.setLineDash([]);
    context.fillStyle = "rgba(242,163,59,.82)";
    context.fillRect(visibleLeft, 27, visibleRight - visibleLeft, 17);
    context.fillStyle = "#492b08";
    context.font = "bold 10px Verdana, sans-serif";
    context.fillText("DRAG SOURCE", visibleLeft + 5, 39);
    context.restore();
  };

  canvas.addEventListener("pointerdown", event => {
    if (!handleContains(event)) return;
    drag = {
      pointerId: event.pointerId,
      grabOffset: timeFor(event.clientX) - auditionStart,
      origin: auditionStart,
    };
    canvas.setPointerCapture(event.pointerId);
    canvas.style.cursor = "grabbing";
    event.preventDefault();
    event.stopPropagation();
  }, true);

  canvas.addEventListener("pointermove", event => {
    if (!drag || drag.pointerId !== event.pointerId) return;
    const next = clampStart(timeFor(event.clientX) - drag.grabOffset);
    if (Math.abs(next - auditionStart) >= .001) {
      auditionStart = next;
      suppressClick = true;
      invalidateAudio();
      updateStatus("ready to play");
      window.qwenCueReview.redrawComparison();
    }
    event.preventDefault();
    event.stopPropagation();
  }, true);

  canvas.addEventListener("pointerup", event => {
    if (!drag || drag.pointerId !== event.pointerId) return;
    canvas.releasePointerCapture(event.pointerId);
    drag = null;
    canvas.style.cursor = "grab";
    event.preventDefault();
    event.stopPropagation();
  }, true);

  canvas.addEventListener("pointercancel", event => {
    if (!drag || drag.pointerId !== event.pointerId) return;
    drag = null;
    canvas.style.cursor = "grab";
  }, true);

  canvas.addEventListener("click", event => {
    if (!handleContains(event) && !suppressClick) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!suppressClick) toggleAudio();
    suppressClick = false;
  }, true);

  canvas.addEventListener("mousemove", event => {
    if (!drag && handleContains(event)) {
      canvas.style.cursor = "grab";
      event.stopImmediatePropagation();
    }
  }, true);

  button.addEventListener("click", toggleAudio);
  audio.addEventListener("play", () => {
    button.textContent = "Pause dragged span";
    updateStatus("playing");
  });
  audio.addEventListener("pause", () => {
    button.textContent = "Play dragged span";
  });
  audio.addEventListener("ended", () => {
    button.textContent = "Play dragged span";
    updateStatus("finished");
  });

  window.qwenSourceWindow = { draw };
})();
