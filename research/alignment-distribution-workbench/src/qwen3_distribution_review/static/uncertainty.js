(() => {
  const entropy = row => Math.max(0, Math.min(1, Number(row?.normalized_entropy) || 0));
  const endpointAlpha = row => .25 + .75 * (1 - entropy(row));
  const intervalAlpha = (start, end) => (endpointAlpha(start) + endpointAlpha(end)) / 2;
  const percent = value => `${(100 * value).toFixed(1)}%`;

  const placementEntropy = placement => {
    const values = placement.endpoints.map(entropy).sort((a, b) => a - b);
    const median = values[Math.floor(values.length / 2)] || 0;
    const highest = values.at(-1) || 0;
    return `median ${median.toFixed(2)} · highest ${highest.toFixed(2)}`;
  };

  const renderStrength = detail => {
    const body = document.querySelector("#strength-results");
    if (!body) return;
    body.innerHTML = detail.series.map((series, index) => {
      const value = series.strength;
      const state = series.excluded_from_fit ? " · gray" : "";
      return `<tr><td>Placement ${index + 1} (${series.placement_id.toUpperCase()})${state}</td>` +
        `<td>${value.normalized_entropy.toFixed(3)}</td>` +
        `<td>${percent(value.peak_probability)}</td>` +
        `<td>${percent(value.runner_up_margin)}</td>` +
        `<td>${value.mass_80_width_s.toFixed(2)}s</td>` +
        `<td>${percent(value.top64_retained_mass)}</td></tr>`;
    }).join("");
  };

  window.qwenUncertainty = {
    endpointAlpha,
    intervalAlpha,
    placementEntropy,
    renderStrength,
  };
})();
