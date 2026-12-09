"""Server-rendered shell for one interactive placement comparison."""

from __future__ import annotations

from html import escape
from urllib.parse import quote


def cue_body(
    cue_id: str,
    sample: dict,
    requests: list[dict],
    *,
    base_path: str,
    judgment_form: str,
    history_count: int,
    comparison_history: str,
) -> str:
    """Explain the experiment before presenting its model outputs."""

    reference_start = float(sample["start_s"])
    reference_end = float(sample["end_s"])
    placement_rows = "".join(
        _placement_geometry(row, ordinal, reference_start, reference_end, base_path, cue_id)
        for ordinal, row in enumerate(requests, 1)
    )
    return f"""<nav class="crumb"><a href="{base_path}/">Index</a> »
    <a href="{base_path}/queue">Queue</a> » {escape(cue_id)}</nav>
    <h2 lang="ja">{escape(str(sample.get('text') or cue_id))}</h2>
    <section class="reading-guide">
      <h3>What this page tests</h3>
      <p><strong>P means placement.</strong> The same subtitle is deliberately moved through five
      different positions inside a 60-second audio crop. P1 puts it near the right edge; P5 puts
      it near the left edge. A robust aligner should return the same episode times every time.</p>
      <p><strong>Source subtitle reference:</strong> {reference_start:.3f}–{reference_end:.3f}s on
      the episode clock. This is a coarse reference from the subtitle file, not token-level truth.
      Stable disagreement should be checked by listening.</p>
      <div id="automatic-diagnostic" class="automatic-diagnostic">Loading placement comparison…</div>
    </section>
    <section class="comparison-section">
      <h3>1. Where the subtitle was placed</h3>
      <p>Blue is the 60-second crop. Orange is where the source subtitle says this cue belongs.</p>
      <div class="placement-geometry">{placement_rows}</div>
    </section>
    <section id="comparison" class="comparison-section"
      data-comparison-url="{base_path}/api/cue/{quote(cue_id)}/comparison"
      data-distribution-url="{base_path}/api/cue/{quote(cue_id)}/distribution"
      data-token-clip-base="{base_path}/clip/{quote(cue_id)}"
      data-source-window-url="{base_path}/clip/{quote(cue_id)}/audition/source-window">
      <h3>2. Do all placements agree after conversion back to episode time?</h3>
      <p>Each colored segment is one placement's predicted start–end span for a token. Click a
      segment to play exactly that predicted span. Zero-width predictions play one 80 ms timestamp
      interval. Use the placement players above when you want broader listening context. Tight,
      ordered clusters are good. Wide spreads, reversed ordering, or marks pinned to a crop edge
      are bad. Gray marks are crop-edge hits or strict four-against-one extremes. Triangles
      indicate predictions outside the visible range. The faint orange band is
      the original subtitle interval; drag its darker copy by the top handle to compare the same
      duration at another episode-time position. Gray means either a crop-edge hit, or one
      placement at least 3 seconds from its nearest peer and at least 8 times farther than the
      complete range of the other four (also gray at 8 seconds when those four span at most 4).
      Gray endpoints remain visible but do not expand “Fit retained.” Four-placement agreement
      does not prove that the gray prediction is wrong. Opacity shows normalized entropy by
      default: solid marks are concentrated and pale marks distribute probability more broadly.</p>
      <div id="placement-legend" class="placement-legend"></div>
      <div class="chart-controls" aria-label="Comparison zoom controls">
        <button type="button" data-chart-action="zoom-in">Zoom in</button>
        <button type="button" data-chart-action="zoom-out">Zoom out</button>
        <button type="button" data-chart-action="reference">Source ±4s</button>
        <button type="button" data-chart-action="fit">Fit retained</button>
        <button type="button" data-chart-action="fit-all">Fit including gray</button>
        <span id="comparison-domain"></span>
      </div>
      <div class="chart-listen"><strong>Chart audio:</strong>
      <span id="chart-audio-status">Click a colored prediction segment to listen.</span>
      <audio id="chart-audio" controls preload="metadata"></audio></div>
      <div class="source-audition">
        <div><strong>Movable source span:</strong> <span id="source-window-status">
        Drag the outlined source window left or right.</span></div>
        <button type="button" id="source-window-play">Play dragged span</button>
        <audio id="source-window-audio" controls preload="metadata"></audio>
        <span class="source-key"><i class="source-original-key"></i>original</span>
        <span class="source-key"><i class="source-drag-key"></i>draggable copy</span>
      </div>
      <div class="canvas-scroll"><canvas id="comparison-canvas"></canvas></div>
      <table class="forum placement-results"><thead><tr><th>Placement</th><th>Meaning</th>
      <th>Normalized entropy<br><small>median · highest</small></th>
      <th>Source location in crop</th><th>Predicted episode envelope</th>
      <th>Envelope comparison</th><th>Flagged endpoints</th>
      </tr></thead><tbody id="placement-results"></tbody></table>
    </section>
    <section id="distribution-detail" class="comparison-section">
      <h3>3. Inspect one token endpoint across all five placements</h3>
      <p>The curves are clipped to the valid 60-second audio, converted to episode time, and
      overlaid. Click a token in the chart above or choose it here.</p>
      <div class="detail-controls"><label>Token <select id="detail-token"></select></label>
      <label>Endpoint <select id="detail-endpoint"><option value="start">start</option>
      <option value="end">end</option></select></label>
      <button type="button" id="load-detail">Load comparison</button></div>
      <div class="canvas-scroll detail-chart"><canvas id="distribution-canvas"></canvas></div>
      <div id="distribution-status" class="distribution-status">Select an endpoint.</div>
      <details class="strength-details"><summary>Show distribution strength metrics</summary>
      <p>These values come from the probability distribution used for argmax. Low entropy,
      high peak probability, and a large lead over the runner-up mean a concentrated prediction.
      Absolute raw-logit magnitude is not shown because a shared logit offset has no effect on
      the predicted probabilities.</p>
      <table class="forum"><thead><tr><th>Placement</th><th>Normalized entropy</th>
      <th>Peak probability</th><th>Lead over runner-up</th><th>80% mass width</th>
      <th>Top-64 mass</th></tr></thead><tbody id="strength-results"></tbody></table></details>
    </section>
    {judgment_form}
    <p>Append-only judgment history: {history_count} revision(s).</p>{comparison_history}"""


def _placement_geometry(
    row: dict,
    ordinal: int,
    reference_start: float,
    reference_end: float,
    base_path: str,
    cue_id: str,
) -> str:
    crop_start = float(row["crop_start_s"])
    crop_end = float(row["crop_end_s"])
    duration = crop_end - crop_start
    local_start = reference_start - crop_start
    local_end = reference_end - crop_start
    left = max(0.0, min(100.0, local_start / duration * 100))
    width = max(0.8, min(100.0 - left, (local_end - local_start) / duration * 100))
    position = _position_name(((local_start + local_end) / 2) / duration)
    placement_id = escape(str(row["placement_id"]))
    return f"""<article class="placement-rail">
      <div class="placement-heading"><strong>Placement {ordinal} ({placement_id.upper()})</strong>
      <span>{position} · source at {local_start:.1f}–{local_end:.1f}s locally</span></div>
      <div class="crop-rail" role="img" aria-label="Placement {ordinal}, source subtitle at
      {local_start:.1f} to {local_end:.1f} seconds of a 60-second crop">
        <i style="left:{left:.3f}%;width:{width:.3f}%"></i><span class="rail-start">0s</span>
        <span class="rail-end">60s</span>
      </div>
      <audio controls preload="none" src="{base_path}/clip/{quote(cue_id)}/{quote(str(row['placement_id']))}"></audio>
    </article>"""


def _position_name(ratio: float) -> str:
    if ratio >= .8:
        return "near right edge"
    if ratio >= .6:
        return "right of center"
    if ratio >= .4:
        return "centered"
    if ratio >= .2:
        return "left of center"
    return "near left edge"
