"""Phase 7 geometry: from a metric point cloud of the room to floor area, wall area and
ceiling height. Pure numpy/OpenCV, so it can be tested on synthetic rooms.

  analyze(points, cam_centers, up_hint)  -> the measurements, how each was found, and flags

Steps:
  1. up        from the cameras (a phone filming is held upright, so the image "down" axis of
               every frame points roughly at the floor), refined by the floor plane's normal
  2. floor     plane fitted (RANSAC) to the lowest points, normal kept close to up
  3. ceiling   same for the highest points; if too few were filmed, the top of the walls is
               used and flagged as a lower bound
  4. walls     points at wall height, seen from above, rotated to the room's own axes (the
               angle that makes the wall lines sharpest). Footprint = the area enclosed by the
               outermost wall points if the walls close; otherwise the axis-aligned rectangle
               between the outermost walls, flagged
  5. areas     floor = footprint area; walls = perimeter x ceiling height, minus openings
"""
import math

import cv2
import numpy as np

SQFT = 10.7639
CELL = 0.05             # footprint grid cell, metres


def unit(v):
    v = np.asarray(v, float)
    return v / (np.linalg.norm(v) + 1e-12)


def fit_plane(points, up, max_tilt_deg=15, thresh=0.03, iters=400, seed=0):
    """RANSAC plane whose normal is within max_tilt_deg of `up`. Returns (normal, d, inliers)
    with normal . p + d = 0 and normal pointing along +up, or None."""
    if len(points) < 50:
        return None
    rng = np.random.default_rng(seed)
    cos_tilt = math.cos(math.radians(max_tilt_deg))
    best, best_n = None, 0
    for _ in range(iters):
        a, b, c = points[rng.choice(len(points), 3, replace=False)]
        n = np.cross(b - a, c - a)
        if np.linalg.norm(n) < 1e-9:
            continue
        n = unit(n)
        if n @ up < 0:
            n = -n
        if n @ up < cos_tilt:
            continue
        d = -n @ a
        inl = np.abs(points @ n + d) < thresh
        k = int(inl.sum())
        if k > best_n:
            best, best_n = (n, d, inl), k
    if best is None:
        return None
    n, d, inl = best
    # least-squares refine on the inliers
    p = points[inl]
    c = p.mean(0)
    _, _, vt = np.linalg.svd(p - c)
    n = unit(vt[-1])
    if n @ up < 0:
        n = -n
    d = -n @ c
    return n, d, np.abs(points @ n + d) < thresh


def manhattan_angle(xy, cell=CELL):
    """Rotation (degrees, 0-90) that lines the wall points up with the x/y axes: the angle where
    the histograms of x and y are sharpest (lowest entropy)."""
    best, best_h = 0.0, None
    for deg in np.arange(0, 90, 0.5):
        t = math.radians(deg)
        r = xy @ np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
        h = 0.0
        for col in (r[:, 0], r[:, 1]):
            hist, _ = np.histogram(col, bins=max(10, int(np.ptp(col) / cell)))
            p = hist[hist > 0] / hist.sum()
            h -= float((p * np.log(p)).sum())
        if best_h is None or h < best_h:
            best, best_h = float(deg), h
    return best


def footprint(xy, cam_xy=None, cell=CELL, min_count=3, close_m=0.30):
    """Room outline from wall points seen from above (already rotated to the room's axes).
    Returns dict(area, perimeter, rect_area, rect_perimeter, length, width, closed, contour)."""
    lo = np.percentile(xy, 0.5, axis=0)
    hi = np.percentile(xy, 99.5, axis=0)
    length, width = float(hi[0] - lo[0]), float(hi[1] - lo[1])
    rect_area, rect_perim = length * width, 2 * (length + width)

    pad = 0.5
    org = lo - pad
    size = np.ceil((hi - lo + 2 * pad) / cell).astype(int) + 1
    grid = np.zeros((size[1], size[0]), np.int32)
    ij = np.floor((xy - org) / cell).astype(int)
    ok = (ij[:, 0] >= 0) & (ij[:, 1] >= 0) & (ij[:, 0] < size[0]) & (ij[:, 1] < size[1])
    np.add.at(grid, (ij[ok, 1], ij[ok, 0]), 1)
    occ = (grid >= min_count).astype(np.uint8) * 255
    k = max(1, int(round(close_m / cell)))
    occ = cv2.morphologyEx(occ, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    cnts, _ = cv2.findContours(occ, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = {"length": length, "width": width, "rect_area": rect_area, "rect_perimeter": rect_perim,
           "closed": False, "area": rect_area, "perimeter": rect_perim, "contour": None}
    if not cnts:
        return out
    c = max(cnts, key=cv2.contourArea)
    filled = np.zeros_like(occ)
    cv2.drawContours(filled, [c], -1, 255, -1)
    # the walls "close" when the cameras sit inside the filled outline and it is not just a sliver
    inside = True
    if cam_xy is not None and len(cam_xy):
        cij = np.floor((np.asarray(cam_xy) - org) / cell).astype(int)
        cij = cij[(cij[:, 0] >= 0) & (cij[:, 1] >= 0) & (cij[:, 0] < size[0]) & (cij[:, 1] < size[1])]
        inside = len(cij) > 0 and filled[cij[:, 1], cij[:, 0]].mean() > 0.9
    hole_free = cv2.contourArea(c) * cell * cell
    if inside and hole_free >= 0.6 * rect_area:
        approx = cv2.approxPolyDP(c, 0.10 / cell, True)
        # the contour runs along the outside of the wall band; pull it in by half a cell
        out.update(closed=True, area=float(hole_free), perimeter=float(cv2.arcLength(approx, True) * cell),
                   contour=(approx.reshape(-1, 2) * cell + org).tolist())
    return out


def _layer(h, mask, need_frac=0.1, highest=True, min_pts=50, bin_m=0.03):
    """Height of the highest (or lowest) horizontal layer holding enough of the masked points."""
    if mask.sum() < min_pts:
        return None, 0
    hh = h[mask]
    counts, edges = np.histogram(hh, bins=np.arange(hh.min(), hh.max() + bin_m, bin_m))
    need = max(min_pts, need_frac * mask.sum())
    ks = np.nonzero(counts >= need)[0]
    if not len(ks):
        return None, 0
    k = ks[-1] if highest else ks[0]
    sel = mask & (np.abs(h - (edges[k] + edges[k + 1]) / 2) < bin_m)
    return float(np.median(h[sel])), int(sel.sum())


def analyze(points, cam_centers, cam_down, openings_m2=0.0, max_points=400_000):
    """points: (N,3) metric room points. cam_centers: (M,3). cam_down: (M,3) each frame's image
    'down' direction in world coordinates. Returns measurements, method notes and flags.

    With eye-level filming, floor and ceiling are seen only briefly (corner tilts) and a random
    plane search picks horizontal slices of wall instead. So: walls first, from a band relative
    to eye level; then floor and ceiling as the lowest and highest dense layers of the points
    AWAY from the walls, where nothing else can be that low or high."""
    pts = np.asarray(points, float)
    if len(pts) > max_points:
        pts = pts[np.random.default_rng(0).choice(len(pts), max_points, replace=False)]
    cams = np.asarray(cam_centers, float)
    up = -unit(np.mean(np.asarray(cam_down, float), axis=0))
    flags = []

    def walls(up, h_rel, band):
        e1 = unit(np.cross(up, [1, 0, 0] if abs(up[0]) < 0.9 else [0, 1, 0]))
        e2 = np.cross(up, e1)
        m = (h_rel > band[0]) & (h_rel < band[1])
        xy = np.c_[pts[m] @ e1, pts[m] @ e2]
        if len(xy) < 200:
            raise ValueError("too few wall points: the sweep needs to show the walls")
        t = math.radians(manhattan_angle(xy))
        rot = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
        xy = xy @ rot
        cam_xy = np.c_[cams @ e1, cams @ e2] @ rot
        fp = footprint(xy, cam_xy)
        lo = np.percentile(xy, 0.5, axis=0) + 0.25
        hi = np.percentile(xy, 99.5, axis=0) - 0.25
        pxy = np.c_[pts @ e1, pts @ e2] @ rot
        interior = (pxy[:, 0] > lo[0]) & (pxy[:, 0] < hi[0]) & (pxy[:, 1] > lo[1]) & (pxy[:, 1] < hi[1])
        return e1, e2, rot, math.degrees(t), fp, interior

    # 1. walls from a band around eye level (0.9 m below to 0.2 m above the cameras)
    eye = float(np.median(cams @ up))
    h_eye = pts @ up - eye
    e1, e2, rot, ang, fp, interior = walls(up, h_eye, (-0.9, 0.2))

    # 2. floor: lowest dense layer away from the walls, then "up" refined from its plane
    floor_h, nf = _layer(h_eye, interior & (h_eye < -0.5), highest=False)
    if floor_h is not None:
        fl = pts[interior & (np.abs(h_eye - floor_h) < 0.03)]
        c0 = fl.mean(0)
        n = unit(np.linalg.svd(fl - c0)[2][-1])
        if n @ up < 0:
            n = -n
        if n @ up > math.cos(math.radians(10)):
            up = n
        d = -up @ c0
        floor_basis = f"floor: {nf} points in one horizontal layer away from the walls"
    else:
        low = pts[h_eye < np.percentile(h_eye, 5)]
        fit = fit_plane(low, up)
        if fit is None:
            raise ValueError("no floor found: the sweep needs some views of the floor")
        up, d = fit[0], fit[1]
        floor_basis = "floor: plane through the lowest points (floor barely filmed)"
        flags.append("floor barely filmed: heights are less certain")
    hgt = pts @ up + d
    cams_h = cams @ up + d
    e1, e2, rot, ang, fp, interior = walls(up, hgt, (0.3, 1.8))   # redo with the refined up
    if not fp["closed"]:
        flags.append("walls not all filmed: floor area is the rectangle between the outermost walls")

    # 3. ceiling: highest dense layer away from the walls
    ceiling_h, nc = _layer(hgt, interior & (hgt > cams_h.max() + 0.3), highest=True)
    if ceiling_h is not None:
        ceiling_basis = f"ceiling: {nc} points in one horizontal layer away from the walls"
    else:
        ceiling_h = float(np.percentile(hgt, 99.5))
        ceiling_basis = "top of the filmed walls (ceiling not seen clearly): a LOWER BOUND"
        flags.append("ceiling not filmed clearly: ceiling height and wall area are lower bounds")

    floor_area = fp["area"]
    perim = fp["perimeter"]
    wall_gross = perim * ceiling_h
    wall_net = max(0.0, wall_gross - openings_m2)
    return {
        "up": up.tolist(), "floor_plane": {"normal": up.tolist(), "d": float(d)}, "floor_basis": floor_basis,
        "camera_height_m": round(float(np.median(cams_h)), 3),
        "ceiling_height_m": round(ceiling_h, 3), "ceiling_basis": ceiling_basis,
        "length_m": round(fp["length"], 3), "width_m": round(fp["width"], 3),
        "footprint": "outline of the filmed walls" if fp["closed"] else "rectangle between outermost walls",
        "floor_area_m2": round(floor_area, 2), "floor_area_ft2": round(floor_area * SQFT, 1),
        "rect_floor_area_m2": round(fp["rect_area"], 2), "perimeter_m": round(perim, 2),
        "wall_area_gross_m2": round(wall_gross, 2), "openings_m2": round(openings_m2, 2),
        "wall_area_m2": round(wall_net, 2), "wall_area_ft2": round(wall_net * SQFT, 1),
        "room_axes_deg": ang, "outline": fp["contour"], "flags": flags,
        "_frame": {"e1": e1, "e2": e2, "rot": rot, "d": d},
    }