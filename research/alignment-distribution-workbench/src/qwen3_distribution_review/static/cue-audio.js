(() => {
  const root = document.querySelector("#comparison");
  const canvas = document.querySelector("#comparison-canvas");
  const audio = document.querySelector("#chart-audio");
  const status = document.querySelector("#chart-audio-status");
  if (!root || !canvas || !audio || !status) return;

  const scaleX = (value, domain, left, right) =>
    left + (value - domain[0]) / (domain[1] - domain[0]) * (right - left);

  const hitPrediction = event => {
    const review = window.qwenCueReview;
    if (!review) return null;
    const { comparison } = review;
    const domain = review.visibleDomain();
    const rowHeight = 58;
    const left = 145;
    const right = canvas.clientWidth - 24;
    const x = event.offsetX * canvas.clientWidth / canvas.getBoundingClientRect().width;
    const y = event.offsetY * canvas.clientHeight / canvas.getBoundingClientRect().height;
    const tokenIndex = Math.floor((y - 30) / rowHeight);
    if (tokenIndex < 0 || tokenIndex >= comparison.tokens.length) return null;
    const token = comparison.tokens[tokenIndex];
    let nearest = null;
    comparison.placements.forEach((placement, placementIndex) => {
      const start = placement.endpoints.find(
        row => row.token_id === token.token_id && row.endpoint === "start"
      );
      const end = placement.endpoints.find(
        row => row.token_id === token.token_id && row.endpoint === "end"
      );
      if (!start || !end) return;
      const lineY = 42 + tokenIndex * rowHeight + placementIndex * 8;
      const low = Math.max(domain[0], Math.min(domain[1], Math.min(
        start.episode_argmax_s, end.episode_argmax_s
      )));
      const high = Math.max(domain[0], Math.min(domain[1], Math.max(
        start.episode_argmax_s, end.episode_argmax_s
      )));
      const x1 = scaleX(low, domain, left, right);
      const x2 = scaleX(high, domain, left, right);
      const distanceY = Math.abs(y - lineY);
      const insideX = x >= Math.min(x1, x2) - 9 && x <= Math.max(x1, x2) + 9;
      if (insideX && distanceY <= 5 && (!nearest || distanceY < nearest.distanceY)) {
        nearest = { placement, token, start, end, distanceY };
      }
    });
    return nearest;
  };

  const playPrediction = prediction => {
    const { placement, token, start, end } = prediction;
    const low = Math.min(start.episode_argmax_s, end.episode_argmax_s);
    const high = Math.max(start.episode_argmax_s, end.episode_argmax_s);
    const url = new URL(
      `${root.dataset.tokenClipBase}/${encodeURIComponent(placement.placement_id)}/token`,
      window.location.origin
    );
    url.searchParams.set("token_id", token.token_id);
    audio.src = url;
    status.textContent =
      `Playing “${token.text}” from Placement ${placement.placement_number} ` +
      `(${placement.placement_id.toUpperCase()}), predicted at ${low.toFixed(3)}–${high.toFixed(3)}s episode time.`;
    audio.play().catch(() => {
      status.textContent += " Press play if the browser blocked automatic playback.";
    });
  };

  canvas.addEventListener("mousemove", event => {
    canvas.style.cursor = hitPrediction(event) ? "pointer" : "crosshair";
  });
  canvas.addEventListener("mouseleave", () => { canvas.style.cursor = "crosshair"; });
  canvas.addEventListener("click", event => {
    const prediction = hitPrediction(event);
    if (prediction) playPrediction(prediction);
  });
})();
