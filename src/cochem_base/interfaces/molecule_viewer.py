"""Display supplied geometry with the genuine, pinned local 3Dmol renderer.

Drawn bonds aid visual inspection; they are not calculated bond orders. This
module does not optimize coordinates or derive electronic observables.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_ASSET = "cochem-base/molecule-viewer/3Dmol-2.5.5-min.js"
_SHA256 = "f7cc78921ae72e7623e89cdd111434f58c2efddd2ffda1cd212644b406fb8016"
_SRI = "sha256-" + base64.b64encode(bytes.fromhex(_SHA256)).decode("ascii")


def static_asset_root() -> Path:
    """BASE-owned files exposed by Voilà's existing static-file handler."""
    return Path(__file__).resolve().parent / "static"


def verify_renderer_asset(path: Path | None = None) -> bytes:
    """Reject missing or changed renderer bytes against the reviewed source pin."""
    source = path if path is not None else static_asset_root() / _ASSET
    if source.is_symlink() or not source.is_file():
        raise ValueError("The verified molecular renderer is unavailable.")
    payload = source.read_bytes()
    if hashlib.sha256(payload).hexdigest() != _SHA256:
        raise ValueError("The molecular renderer differs from its reviewed source.")
    return payload


def renderer_url(base_url: str, *, asset: bytes) -> str:
    """Honor Voilà's supported client prefix; ordinary notebooks work offline."""
    if not base_url:
        return "data:text/javascript;base64," + base64.b64encode(asset).decode("ascii")
    parsed = urlsplit(base_url)
    if (
        not base_url.startswith("/")
        or base_url.startswith("//")
        or parsed.scheme
        or parsed.netloc
        or parsed.query
        or parsed.fragment
        or "\\" in base_url
        or any(ord(char) < 32 for char in base_url)
        or any(char in base_url for char in "<>\"'")
        or ".." in base_url.split("/")
    ):
        raise ValueError("The dashboard URL prefix must be a local absolute path.")
    return base_url.rstrip("/") + "/voila/static/" + _ASSET


def molecule_viewer_html(
    xyz_data: str,
    *,
    base_url: str | None = None,
    fragment_split_index: int | None = None,
    hbond_pairs: Sequence[tuple[int, int]] | None = None,
    viewer_height_px: int = 260,
) -> str:
    """Return an accessible preview with bounded loading and explicit failures."""
    from cochem_base.geometry.nuclide_geometry import parse_geometry_identity

    identity = parse_geometry_identity(xyz_data)
    atom_count = len(identity.elements)
    if (
        isinstance(viewer_height_px, bool)
        or not isinstance(viewer_height_px, int)
        or not (120 <= viewer_height_px <= 1200)
    ):
        raise ValueError("viewer_height_px must be an integer between 120 and 1200.")

    validated_split: int | None = None
    if fragment_split_index is not None:
        if (
            isinstance(fragment_split_index, bool)
            or not isinstance(fragment_split_index, int)
            or not (1 <= fragment_split_index < atom_count)
        ):
            raise ValueError(
                f"fragment_split_index must be an integer in [1, {atom_count - 1}], got {fragment_split_index!r}."
            )
        validated_split = fragment_split_index

    normalized_pairs: list[list[int]] = []
    hbond_lines: list[dict[str, Any]] = []
    if hbond_pairs is not None:
        for pair in hbond_pairs:
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                raise ValueError(f"Each hbond pair must be a 2-tuple of atom indices, got {pair!r}.")
            idx_a, idx_b = pair
            if (
                isinstance(idx_a, bool)
                or isinstance(idx_b, bool)
                or not isinstance(idx_a, int)
                or not isinstance(idx_b, int)
                or not (0 <= idx_a < atom_count)
                or not (0 <= idx_b < atom_count)
                or idx_a == idx_b
            ):
                raise ValueError(f"Invalid hbond atom index pair {pair!r} for {atom_count} atoms.")
            coord_a = identity.coordinates_angstrom[idx_a]
            coord_b = identity.coordinates_angstrom[idx_b]
            normalized_pairs.append([idx_a, idx_b])
            hbond_lines.append(
                {
                    "pair": [idx_a, idx_b],
                    "start": {"x": float(coord_a[0]), "y": float(coord_a[1]), "z": float(coord_a[2])},
                    "end": {"x": float(coord_b[0]), "y": float(coord_b[1]), "z": float(coord_b[2])},
                }
            )

    xyz = (
        str(atom_count)
        + "\nBASE display geometry; nuclear labels retained in input\n"
        + "\n".join(
            element + " " + " ".join(format(value, ".17g") for value in row)
            for element, row in zip(identity.elements, identity.coordinates_angstrom, strict=True)
        )
        + "\n"
    )
    prefix = os.environ.get("VOILA_BASE_URL", "") if base_url is None else base_url
    source_url = renderer_url(prefix, asset=verify_renderer_asset())
    identifier = "cochem-molecule-" + uuid.uuid4().hex
    config_payload: dict[str, Any] = {
        "id": identifier,
        "xyz": xyz,
        "url": source_url,
        "integrity": _SRI,
        "digest": _SHA256,
    }
    if validated_split is not None:
        config_payload["fragment_split_index"] = validated_split
    if normalized_pairs:
        config_payload["hbond_pairs"] = normalized_pairs
        config_payload["hbond_lines"] = hbond_lines
    config = json.dumps(config_payload, allow_nan=False)
    return f"""<div class="cochem-molecule-preview" style="width:100%;max-width:100%;box-sizing:border-box;overflow:hidden;overflow-x:hidden !important;">
<p id="{identifier}-status" role="status" aria-live="polite" style="margin:4px 0;">Loading structure preview…</p>
<div id="{identifier}" data-cochem-viewer-state="loading" role="img"
 aria-label="Molecular structure preview of {atom_count} atoms; visual bonds are not calculated bond orders."
 style="position:relative;width:100%;max-width:100%;box-sizing:border-box;height:{viewer_height_px}px;overflow:hidden;overflow-x:hidden !important;"></div>
</div><script>
(function() {{
  const config = {config};
  const container = document.getElementById(config.id);
  const status = document.getElementById(config.id + '-status');
  if (!container || !status) return;
  const cache = window._cochemMoleculeRenderers || (window._cochemMoleculeRenderers = Object.create(null));
  function unavailable() {{
    if (!container.isConnected) return;
    container.replaceChildren();
    container.dataset.cochemViewerState = 'error';
    status.setAttribute('role', 'alert');
    status.textContent = 'Structure preview could not load. Your geometry is still available. Choose the geometry again to retry.';
  }}
  function load() {{
    if (cache[config.digest]) return cache[config.digest];
    const promise = new Promise(function(resolve, reject) {{
      const script = document.createElement('script');
      let settled = false;
      function finish(error) {{
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        script.onload = script.onerror = null;
        if (error) {{ script.remove(); reject(error); }}
        else if (window.$3Dmol && typeof window.$3Dmol.createViewer === 'function') resolve(window.$3Dmol);
        else {{ script.remove(); reject(new Error('Renderer API is absent.')); }}
      }}
      const timer = setTimeout(function() {{ finish(new Error('Renderer load timed out.')); }}, 10000);
      script.async = true;
      script.src = config.url;
      script.integrity = config.integrity;
      script.crossOrigin = 'anonymous';
      script.onload = function() {{ finish(null); }};
      script.onerror = function() {{ finish(new Error('Renderer could not load.')); }};
      document.head.appendChild(script);
    }});
    cache[config.digest] = promise;
    promise.catch(function() {{ if (cache[config.digest] === promise) delete cache[config.digest]; }});
    return promise;
  }}
  load().then(function(library) {{
    if (!container.isConnected) return;
    const viewer = library.createViewer(container, {{backgroundColor:'white'}});
    const model = viewer.addModel(config.xyz, 'xyz');
    const totalAtoms = model.selectedAtoms({{}}).length;
    if (typeof config.fragment_split_index === 'number' && config.fragment_split_index > 0 && config.fragment_split_index < totalAtoms) {{
      const monA = [];
      const monB = [];
      for (let idx = 0; idx < totalAtoms; idx += 1) {{
        if (idx < config.fragment_split_index) monA.push(idx);
        else monB.push(idx);
      }}
      viewer.setStyle({{index: monA}}, {{stick:{{}}, sphere:{{radius:0.4}}}});
      viewer.setStyle({{index: monB}}, {{stick:{{colorscheme:'cyanCarbon', radius:0.18}}, sphere:{{radius:0.38, colorscheme:'cyanCarbon'}}}});
      container.dataset.cochemFragmentSplit = String(config.fragment_split_index);
    }} else {{
      viewer.setStyle({{}}, {{stick:{{}},sphere:{{radius:0.4}}}});
    }}
    if (Array.isArray(config.hbond_lines)) {{
      for (let k = 0; k < config.hbond_lines.length; k += 1) {{
        const line = config.hbond_lines[k];
        if (typeof viewer.addCylinder === 'function') {{
          viewer.addCylinder({{
            start: line.start,
            end: line.end,
            radius: 0.06,
            dashed: true,
            dashLength: 0.18,
            gapLength: 0.14,
            color: '#0284c7'
          }});
        }} else if (typeof viewer.addLine === 'function') {{
          viewer.addLine({{start: line.start, end: line.end, dashed: true, color: '#0284c7'}});
        }}
      }}
    }}
    viewer.zoomTo();
    viewer.rotate(25, 'y');
    viewer.rotate(15, 'x');
    viewer.render();
    const canvas = container.querySelector('canvas');
    if (!canvas) throw new Error('Renderer created no canvas.');
    canvas.style.display = 'block';
    canvas.style.width = '100%';
    canvas.style.maxWidth = '100%';
    canvas.style.boxSizing = 'border-box';
    if (typeof ResizeObserver === 'function') {{
      const ro = new ResizeObserver(function() {{
        if (!container.isConnected) {{ ro.disconnect(); return; }}
        if (container.clientWidth > 0 && container.clientHeight > 0) {{
          viewer.resize();
          viewer.render();
          const c = container.querySelector('canvas');
          if (c) {{
            c.style.width = '100%';
            c.style.maxWidth = '100%';
          }}
        }}
      }});
      ro.observe(container);
    }}
    container._cochemMoleculeViewer = viewer;
    container.dataset.cochemAtomCount = String(totalAtoms);
    container.dataset.cochemViewerState = 'rendered';
    status.textContent = 'Structure preview ready.';
  }}).catch(unavailable);
}})();
</script>"""
