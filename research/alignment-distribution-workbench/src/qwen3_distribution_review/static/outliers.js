(() => {
  const GRAY = "#999";
  const isExtreme = row => Boolean(row?.excluded_from_fit);

  const positionName = placement => {
    const duration = placement.crop_end_s - placement.crop_start_s;
    const midpoint = (placement.reference_local_start_s + placement.reference_local_end_s) / 2;
    const ratio = midpoint / duration;
    if (ratio >= .8) return "near right edge";
    if (ratio >= .6) return "right of center";
    if (ratio >= .4) return "centered";
    if (ratio >= .2) return "left of center";
    return "near left edge";
  };

  window.qwenOutliers = {
    GRAY,
    isExtreme,
    positionName,
    endpointColor: (row, color) => isExtreme(row) ? GRAY : color,
    intervalColor: (start, end, color) =>
      isExtreme(start) || isExtreme(end) ? GRAY : color,
    fitValues: comparison => comparison.placements.flatMap(placement =>
      placement.endpoints
        .filter(row => !isExtreme(row))
        .map(row => row.episode_argmax_s)
    ),
  };
})();
