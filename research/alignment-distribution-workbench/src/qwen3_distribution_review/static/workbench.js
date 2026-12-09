(() => {
  const COLORS = ["#b33a3a", "#1768ac", "#41833c", "#8a4ea3", "#d27a00"];
  const outlierUi = window.qwenOutliers;
  const uncertaintyUi = window.qwenUncertainty;
  const comparisonRoot = document.querySelector("#comparison");
  let comparison = null;
  let domain = null;
  let detail = null;

  const setupCanvas = (canvas, cssHeight) => {
    const width = Math.max(720, canvas.parentElement.clientWidth - 2);
    const ratio = window.devicePixelRatio || 1;
    canvas.style.width = `${width}px`;
    canvas.style.height = `${cssHeight}px`;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(cssHeight * ratio);
    const context = canvas.getContext("2d");
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    return { context, width, height: cssHeight };
  };

  const xScale = (value, left, right) =>
    left + (value - domain[0]) / (domain[1] - domain[0]) * (right - left);

  const drawAxes = (context, width, height, left, right) => {
    context.fillStyle = "#fff";
    context.fillRect(left, 26, right - left, height - 52);
    const sourceLeft = xScale(comparison.reference_start_s, left, right);
    const sourceRight = xScale(comparison.reference_end_s, left, right);
    context.fillStyle = "rgba(242,163,59,.08)";
    context.fillRect(
      Math.max(left, sourceLeft), 26,
      Math.max(0, Math.min(right, sourceRight) - Math.max(left, sourceLeft)), height - 52
    );
    context.strokeStyle = "#7a91a5";
    context.strokeRect(left, 26, right - left, height - 52);
    context.font = "11px Verdana, 'Noto Sans CJK JP', sans-serif";
    context.fillStyle = "#102f44";
    context.textAlign = "center";
    for (let index = 0; index <= 5; index += 1) {
      const value = domain[0] + index / 5 * (domain[1] - domain[0]);
      const x = xScale(value, left, right);
      context.strokeStyle = "#d1d7dc";
      context.beginPath();
      context.moveTo(x, 26);
      context.lineTo(x, height - 26);
      context.stroke();
      context.fillText(`${value.toFixed(1)}s`, x, height - 8);
    }
    context.textAlign = "left";
    context.fillText("Episode time", left, 15);
  };

  const endpointFor = (placement, tokenId, endpoint) =>
    placement.endpoints.find(row => row.token_id === tokenId && row.endpoint === endpoint);

  const drawOutlier = (context, value, y, left, right, color) => {
    const onLeft = value < domain[0];
    const x = onLeft ? left + 2 : right - 2;
    context.fillStyle = color;
    context.beginPath();
    context.moveTo(x, y);
    context.lineTo(x + (onLeft ? 8 : -8), y - 4);
    context.lineTo(x + (onLeft ? 8 : -8), y + 4);
    context.closePath();
    context.fill();
  };

  const drawComparison = () => {
    if (!comparison) return;
    const canvas = document.querySelector("#comparison-canvas");
    const rowHeight = 58;
    const { context, width, height } = setupCanvas(canvas, 55 + comparison.tokens.length * rowHeight);
    const left = 145;
    const right = width - 24;
    drawAxes(context, width, height, left, right);
    context.font = "12px Verdana, 'Noto Sans CJK JP', sans-serif";
    comparison.tokens.forEach((token, tokenIndex) => {
      const top = 34 + tokenIndex * rowHeight;
      context.fillStyle = tokenIndex % 2 ? "rgba(221,230,238,.45)" : "rgba(238,243,247,.3)";
      context.fillRect(1, top - 4, width - 2, rowHeight);
      context.fillStyle = "#102f44";
      context.fillText(token.text, 8, top + 25);
      comparison.placements.forEach((placement, placementIndex) => {
        const start = endpointFor(placement, token.token_id, "start");
        const end = endpointFor(placement, token.token_id, "end");
        if (!start || !end) return;
        const y = top + 8 + placementIndex * 8;
        const color = COLORS[placementIndex % COLORS.length];
        const startValue = start.episode_argmax_s;
        const endValue = end.episode_argmax_s;
        const intervalColor = outlierUi.intervalColor(start, end, color);
        context.globalAlpha = uncertaintyUi.endpointAlpha(start);
        if (startValue < domain[0] || startValue > domain[1]) drawOutlier(context, startValue, y, left, right, outlierUi.endpointColor(start, color));
        context.globalAlpha = uncertaintyUi.endpointAlpha(end);
        if (endValue < domain[0] || endValue > domain[1]) drawOutlier(context, endValue, y, left, right, outlierUi.endpointColor(end, color));
        const visibleStart = Math.max(domain[0], Math.min(domain[1], startValue));
        const visibleEnd = Math.max(domain[0], Math.min(domain[1], endValue));
        context.strokeStyle = intervalColor;
        context.lineWidth = intervalColor === outlierUi.GRAY ? 1 : 2;
        context.globalAlpha = uncertaintyUi.intervalAlpha(start, end);
        context.beginPath();
        context.moveTo(xScale(visibleStart, left, right), y);
        context.lineTo(xScale(visibleEnd, left, right), y);
        context.stroke();
        if (startValue >= domain[0] && startValue <= domain[1]) {
          context.globalAlpha = uncertaintyUi.endpointAlpha(start);
          context.fillStyle = outlierUi.endpointColor(start, color);
          context.fillRect(xScale(startValue, left, right) - 2, y - 3, 4, 6);
        }
        if (endValue >= domain[0] && endValue <= domain[1]) {
          context.globalAlpha = uncertaintyUi.endpointAlpha(end);
          context.fillStyle = outlierUi.endpointColor(end, color);
          context.beginPath();
          context.arc(xScale(endValue, left, right), y, 3, 0, Math.PI * 2);
          context.fill();
        }
        context.globalAlpha = 1;
      });
    });
    if (window.qwenSourceWindow) window.qwenSourceWindow.draw({
      context, width, height, left, right, domain, comparison
    });
    document.querySelector("#comparison-domain").textContent =
      `showing ${domain[0].toFixed(2)}–${domain[1].toFixed(2)}s episode time`;
  };

  const drawDetail = () => {
    if (!detail || !comparison) return;
    const canvas = document.querySelector("#distribution-canvas");
    const { context, width, height } = setupCanvas(canvas, 330);
    const left = 64;
    const right = width - 24;
    drawAxes(context, width, height, left, right);
    let maximum = 0;
    const retained = detail.series.filter(series => !series.excluded_from_fit);
    (retained.length ? retained : detail.series).forEach(series => series.probabilities.forEach((value, index) => {
      const time = series.episode_start_s + index * detail.step_s;
      if (time >= domain[0] && time <= domain[1]) maximum = Math.max(maximum, value);
    }));
    maximum = maximum || 1;
    detail.series.forEach((series, seriesIndex) => {
      context.strokeStyle = series.excluded_from_fit ? outlierUi.GRAY : COLORS[seriesIndex % COLORS.length];
      context.lineWidth = series.excluded_from_fit ? 1 : 1.5;
      context.setLineDash(series.excluded_from_fit ? [4, 3] : []);
      context.beginPath();
      let started = false;
      series.probabilities.forEach((value, index) => {
        const time = series.episode_start_s + index * detail.step_s;
        if (time < domain[0] || time > domain[1]) return;
        const x = xScale(time, left, right);
        const y = height - 27 - value / maximum * (height - 62);
        if (started) context.lineTo(x, y); else context.moveTo(x, y);
        started = true;
      });
      context.stroke();
      context.setLineDash([]);
    });
    document.querySelector("#distribution-status").textContent =
      `${detail.token_text} · ${detail.endpoint} endpoint · five placements on episode time`;
  };

  const setDomain = action => {
    const midpoint = (domain[0] + domain[1]) / 2;
    const width = domain[1] - domain[0];
    if (action === "zoom-in") domain = [midpoint - width / 4, midpoint + width / 4];
    if (action === "zoom-out") domain = [midpoint - width, midpoint + width];
    if (action === "reference") domain = [comparison.reference_start_s - 4, comparison.reference_end_s + 4];
    if (action === "fit") {
      const values = outlierUi.fitValues(comparison);
      const low = Math.min(comparison.reference_start_s, ...values);
      const high = Math.max(comparison.reference_end_s, ...values);
      const padding = Math.max(1, (high - low) * .04);
      domain = [low - padding, high + padding];
    }
    if (action === "fit-all") {
      const values = comparison.placements.flatMap(p => p.endpoints.map(row => row.episode_argmax_s));
      const low = Math.min(comparison.reference_start_s, ...values);
      const high = Math.max(comparison.reference_end_s, ...values);
      const padding = Math.max(1, (high - low) * .04);
      domain = [low - padding, high + padding];
    }
    drawComparison();
    drawDetail();
  };

  const loadDetail = async () => {
    const tokenId = document.querySelector("#detail-token").value;
    const endpoint = document.querySelector("#detail-endpoint").value;
    const url = new URL(comparisonRoot.dataset.distributionUrl, window.location.origin);
    url.searchParams.set("token_id", tokenId);
    url.searchParams.set("endpoint", endpoint);
    document.querySelector("#distribution-status").textContent = "Loading distributions…";
    const response = await fetch(url);
    if (!response.ok) throw new Error(`distribution request failed (${response.status})`);
    detail = await response.json();
    uncertaintyUi.renderStrength(detail);
    drawDetail();
  };

  const renderSummary = () => {
    const diagnostics = comparison.diagnostics;
    const attention = diagnostics.excluded_endpoint_count || diagnostics.widest_retained_disagreement_s > 1;
    const box = document.querySelector("#automatic-diagnostic");
    box.classList.toggle("bad", Boolean(attention));
    box.innerHTML = `<strong>${attention ? "Needs attention" : "Placements appear stable"}:</strong> ` +
      `${diagnostics.excluded_endpoint_count} endpoints are gray and excluded from default fitting ` +
      `(${diagnostics.crop_edge_hits} crop-edge hits; ${diagnostics.extreme_outlier_endpoints} four-placement consensus extremes); ` +
      `widest disagreement after exclusion is ${diagnostics.widest_retained_disagreement_s.toFixed(2)}s.`;
    document.querySelector("#placement-legend").innerHTML = comparison.placements.map((placement, index) =>
      `<span><i style="background:${COLORS[index % COLORS.length]}"></i>` +
      `Placement ${placement.placement_number} (${placement.placement_id.toUpperCase()})</span>`
    ).join("") + `<span><i style="background:${outlierUi.GRAY}"></i>Gray crop edge or consensus extreme</span>` +
      `<span>Opacity: solid = concentrated; pale = higher entropy</span>`;
    const sourceDuration = comparison.reference_end_s - comparison.reference_start_s;
    document.querySelector("#placement-results").innerHTML = comparison.placements.map(placement => {
      const signed = value => `${value >= 0 ? "+" : ""}${value.toFixed(3)}s`;
      const hasEnvelope = Number.isFinite(placement.predicted_episode_start_s) && Number.isFinite(placement.predicted_episode_end_s);
      const predictedDuration = hasEnvelope ? placement.predicted_episode_end_s - placement.predicted_episode_start_s : null;
      const prediction = hasEnvelope ? `${placement.predicted_episode_start_s.toFixed(3)}–${placement.predicted_episode_end_s.toFixed(3)}s` : "No retained envelope";
      const envelope = hasEnvelope ? `starts ${signed(placement.predicted_episode_start_s - comparison.reference_start_s)}; duration ${signed(predictedDuration - sourceDuration)}` : "All starts or ends were isolated extremes";
      return `<tr><td>Placement ${placement.placement_number} (${placement.placement_id.toUpperCase()})</td>` +
      `<td>${outlierUi.positionName(placement)}</td>` +
      `<td>${uncertaintyUi.placementEntropy(placement)}</td>` +
      `<td>${placement.reference_local_start_s.toFixed(3)}–${placement.reference_local_end_s.toFixed(3)}s</td>` +
      `<td>${prediction}</td><td>${envelope}</td>` +
      `<td>${placement.crop_edge_hits} crop edge; ${placement.extreme_outlier_endpoints} gray extreme</td></tr>`;
    }).join("");
    const select = document.querySelector("#detail-token");
    select.innerHTML = comparison.tokens.map(token =>
      `<option value="${token.token_id.replaceAll('"', '&quot;')}">${token.text}</option>`
    ).join("");
  };

  const initializeComparison = async () => {
    const response = await fetch(comparisonRoot.dataset.comparisonUrl);
    if (!response.ok) throw new Error(`comparison request failed (${response.status})`);
    comparison = await response.json();
    domain = [comparison.reference_start_s - 4, comparison.reference_end_s + 4];
    window.qwenCueReview = {
      comparison,
      visibleDomain: () => domain,
      redrawComparison: drawComparison,
    };
    renderSummary();
    drawComparison();
    await loadDetail();
    document.querySelectorAll("[data-chart-action]").forEach(button =>
      button.addEventListener("click", () => setDomain(button.dataset.chartAction))
    );
    document.querySelector("#load-detail").addEventListener("click", loadDetail);
    document.querySelector("#comparison-canvas").addEventListener("click", event => {
      const canvas = event.currentTarget;
      const rowHeight = 58;
      const y = event.offsetY * canvas.clientHeight / canvas.getBoundingClientRect().height;
      const index = Math.max(0, Math.min(comparison.tokens.length - 1, Math.floor((y - 30) / rowHeight)));
      document.querySelector("#detail-token").value = comparison.tokens[index].token_id;
      loadDetail();
    });
    new ResizeObserver(() => { drawComparison(); drawDetail(); }).observe(comparisonRoot);
  };

  if (comparisonRoot) initializeComparison().catch(error => {
    document.querySelector("#automatic-diagnostic").textContent = error.message;
  });

  const links = [...document.querySelectorAll(".queue a[data-cue-link]")];
  let activeLink = -1;
  document.addEventListener("keydown", event => {
    if (!links.length || ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
    if (event.key === "j") activeLink = Math.min(links.length - 1, activeLink + 1);
    else if (event.key === "k") activeLink = Math.max(0, activeLink - 1);
    else if (event.key === "Enter" && activeLink >= 0) return links[activeLink].click();
    else return;
    links[activeLink].focus();
  });

  const progress = document.querySelector("#run-progress");
  if (progress) {
    const poll = async () => {
      const data = await (await fetch(progress.dataset.statusUrl)).json();
      progress.querySelector(".run-state").textContent = data.status;
      progress.querySelector(".run-message").textContent = data.message;
      progress.querySelector(".captured").textContent = data.captured;
      progress.querySelector(".rendered").textContent = data.rendered;
      const percent = Math.min(100, Math.round((data.captured + data.rendered) / (Math.max(1, data.planned) * 2) * 100));
      progress.querySelector(".meter i").style.width = `${percent}%`;
      if (data.review_url) {
        progress.querySelector(".run-action").innerHTML = `<a class="button" href="${data.review_url}">Open review material »</a>`;
        return;
      }
      if (data.status === "failed") {
        progress.querySelector(".run-action").innerHTML = '<a class="button" href="/lab">Return to control panel to retry</a>';
        return;
      }
      setTimeout(poll, 1500);
    };
    setTimeout(poll, 800);
  }
})();
