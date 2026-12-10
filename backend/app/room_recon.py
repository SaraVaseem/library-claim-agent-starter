"""Phase 7 reconstruction: camera path + metric point cloud from the sweep's frames.

  run_sfm()          pycolmap structure-from-motion on the sharp frames: camera poses and a
                     sparse 3D model, correct in shape but in unknown units
  DepthModel         Depth Anything V2 Metric Indoor: a depth map in metres for each frame
  metric_scale()     units -> metres: compares the model's depth with the reconstruction's at
                     every reconstructed point; also gives each frame's own factor
  book_scale()       independent check with books of known height (Phase 4)
  dense_points()     every frame's depth map, aligned to the reconstruction, as world points
  object_size()      width/height in metres of a detected box (doors, windows, shelving)
"""
import statistics
from pathlib import Path

import numpy as np


# ---- structure from motion ---------------------------------------------------------------

def run_sfm(image_dir, names, work_dir, overlap=15, max_features=2048, exhaustive=None, max_image_size=1024):
    """Returns every reconstructed piece (pycolmap.Reconstruction), largest first. Turning on
    the spot at a corner gives no parallax, so a sweep often comes out as one piece per wall;
    merge_pieces() joins them. Matching: every pair when there are few frames, else walking order."""
    import pycolmap
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    db = work / "database.db"
    if db.exists():
        db.unlink()
    ro = pycolmap.ImageReaderOptions()
    ro.camera_model = "SIMPLE_RADIAL"            # one phone camera, small lens distortion
    fe = pycolmap.FeatureExtractionOptions()
    fe.sift.max_num_features = max_features      # fewer, larger-scale features: much faster mapping
    fe.max_image_size = max_image_size
    pycolmap.extract_features(db, image_dir, image_names=list(names),
                              camera_mode=pycolmap.CameraMode.SINGLE, reader_options=ro,
                              extraction_options=fe)
    if exhaustive is None:
        exhaustive = len(names) <= 60
    if exhaustive:
        pycolmap.match_exhaustive(db)
    else:
        sp = pycolmap.SequentialPairingOptions()
        sp.overlap = overlap                     # frames are in walking order
        pycolmap.match_sequential(db, pairing_options=sp)
    recs = list(pycolmap.incremental_mapping(db, image_dir, work / "sparse").values())
    if not recs:
        return []
    # A browser video carries no lens data, so each piece estimates the focal length itself,
    # and a piece filmed while turning on the spot can get it badly wrong (seen: 5205 px where
    # the others agreed on 649). If the pieces disagree, fix it to the median piece and redo
    # the mapping: same features and matches, better-posed geometry.
    fs = [r.cameras[next(iter(r.cameras))].params[0] for r in recs]
    if len(recs) >= 3 and (max(fs) - min(fs)) / float(np.median(fs)) > 0.10:
        f = float(np.median(fs))
        d = pycolmap.Database.open(str(db))
        for cam in d.read_all_cameras():
            cam.params[0] = f
            cam.has_prior_focal_length = True
            d.update_camera(cam)
        d.close()
        opts = pycolmap.IncrementalPipelineOptions()
        opts.ba_refine_focal_length = False
        redo = list(pycolmap.incremental_mapping(db, image_dir, work / "sparse_fixed_focal", opts).values())
        if redo:
            recs = redo
    return sorted(recs, key=lambda r: -r.num_reg_images())


def cameras(rec):
    """Per registered frame: name, K, R, t (world->camera), centre, image-down in world,
    and its observed 3D points as (u, v, X)."""
    out = {}
    pts = rec.points3D
    for iid, im in rec.images.items():
        if not im.has_pose:
            continue
        T = np.asarray(im.cam_from_world().matrix())
        R, t = T[:, :3], T[:, 3]
        cam = rec.cameras[im.camera_id]
        obs = [(p.xy[0], p.xy[1], np.asarray(pts[p.point3D_id].xyz))
               for p in im.points2D if p.has_point3D() and p.point3D_id in pts]
        out[im.name] = {"K": np.asarray(cam.calibration_matrix()), "R": R, "t": t,
                        "center": -R.T @ t, "down": R.T @ np.array([0.0, 1.0, 0.0]),
                        "obs": obs, "size": (cam.width, cam.height)}
    return out


# ---- metric depth -------------------------------------------------------------------------

class DepthModel:
    """Depth Anything V2 Metric Indoor (transformers). Returns depth in metres at the frame's
    own resolution. Sizes: Small (25M params), Base (98M), Large (335M)."""

    def __init__(self, size="Base"):
        import torch
        from transformers import AutoImageProcessor, AutoModelForDepthEstimation
        name = f"depth-anything/Depth-Anything-V2-Metric-Indoor-{size}-hf"
        self.proc = AutoImageProcessor.from_pretrained(name)
        self.model = AutoModelForDepthEstimation.from_pretrained(name).eval()
        self.dev = "cuda" if torch.cuda.is_available() else "cpu"
        self.model.to(self.dev)
        self.torch = torch
        self.name = name

    def __call__(self, bgr):
        from PIL import Image
        h, w = bgr.shape[:2]
        img = Image.fromarray(bgr[:, :, ::-1])
        inp = self.proc(images=img, return_tensors="pt").to(self.dev)
        with self.torch.no_grad():
            out = self.model(**inp)
        d = self.proc.post_process_depth_estimation(out, target_sizes=[(h, w)])[0]["predicted_depth"]
        return d.squeeze().float().cpu().numpy()


def _sample(depth, u, v):
    h, w = depth.shape
    x, y = int(round(u)), int(round(v))
    if 0 <= x < w and 0 <= y < h:
        return float(depth[y, x])
    return None


def metric_scale(cams, depths, min_pts=20):
    """Global metres-per-unit and each frame's own depth-model/reconstruction factor.
    Returns (scale, per_frame_factor, stats)."""
    ratios, per = [], {}
    for name, c in cams.items():
        D = depths.get(name)
        if D is None:
            continue
        rs = []
        for u, v, X in c["obs"]:
            z = (c["R"] @ X + c["t"])[2]
            m = _sample(D, u, v)
            if z > 0 and m and 0.2 < m < 12:
                rs.append(m / z)
        if len(rs) >= min_pts:
            per[name] = statistics.median(rs)
            ratios += rs
    if not ratios:
        raise ValueError("no reconstructed points could be compared with the depth model")
    s = statistics.median(ratios)
    frame_s = list(per.values())
    spread = statistics.median(abs(f - s) / s for f in frame_s) if frame_s else None
    return s, per, {"points_compared": len(ratios), "frames": len(per),
                    "frame_spread": round(spread, 3) if spread is not None else None}


def book_scale(cams, depths, per, scale, books, min_books=5):
    """Books of known height (Phase 4 database sizes) measured in the metric cloud:
    median(known / measured). Returns (correction, stats) or (None, stats)."""
    rs = []
    for b in books:
        H = b["height_cm"] / 100
        for s in b["sightings"]:
            name = Path(s["file"]).name
            c, D = cams.get(name), depths.get(name)
            if c is None or D is None or name not in per or s.get("edge") or not s.get("sharp", True):
                continue
            x1, y1, x2, y2 = s["box"]
            if (y2 - y1) < 1.3 * (x2 - x1):
                continue        # upright spines only
            # Put the spine's top and bottom in 3D with the depth at each end, so the camera
            # looking at the shelf at an angle does not shorten the measurement.
            cx, inset = (x1 + x2) / 2, 0.08 * (y2 - y1)
            ends = []
            for yy in (y1 + inset, y2 - inset):
                patch = D[int(yy - 2):int(yy + 3), int(cx - 2):int(cx + 3)]
                if patch.size == 0:
                    break
                z = float(np.median(patch)) * scale / per[name]
                ends.append(np.linalg.inv(c["K"]) @ np.array([cx, yy, 1.0]) * z)
            if len(ends) < 2:
                continue
            measured = float(np.linalg.norm(ends[0] - ends[1])) / (1 - 2 * 0.08)
            if measured > 0:
                rs.append(H / measured)
    stats = {"sightings": len(rs), "books": len(books)}
    if len(rs) < min_books:
        return None, stats
    corr = statistics.median(rs)
    stats.update(correction=round(corr, 3),
                 spread=round(statistics.median(abs(r - corr) / corr for r in rs), 3))
    return corr, stats


def dense_points(cams, depths, per, scale, stride=8, max_depth=8.0):
    """Every frame's depth map, aligned to the reconstruction, as world points in metres."""
    allp = []
    for name, c in cams.items():
        D = depths.get(name)
        if D is None or name not in per:
            continue
        h, w = D.shape
        vs, us = np.mgrid[stride // 2:h:stride, stride // 2:w:stride]
        z_units = D[vs, us] / per[name]                     # this frame's depth in recon units
        ok = (D[vs, us] > 0.3) & (D[vs, us] < max_depth)
        Kinv = np.linalg.inv(c["K"])
        rays = np.stack([us[ok], vs[ok], np.ones(ok.sum())]) .astype(float)
        pc = (Kinv @ rays) * z_units[ok]                    # camera coords, z = depth
        pw = c["R"].T @ (pc - c["t"][:, None])
        allp.append((pw * scale).T)
    return np.concatenate(allp) if allp else np.zeros((0, 3))


def object_size(c, D, per_f, scale, box):
    """(width_m, height_m, world_centre) of a detected box, from the aligned depth inside it."""
    x1, y1, x2, y2 = box
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    patch = D[int(cy - (y2 - y1) / 4):int(cy + (y2 - y1) / 4), int(cx - (x2 - x1) / 4):int(cx + (x2 - x1) / 4)]
    if patch.size == 0:
        return None
    z = float(np.median(patch)) / per_f                 # recon units
    f = c["K"][0, 0]
    Xc = np.linalg.inv(c["K"]) @ np.array([cx, cy, 1.0]) * z
    Xw = (c["R"].T @ (Xc - c["t"])) * scale
    return (x2 - x1) * z * scale / f, (y2 - y1) * z * scale / c["K"][1, 1], Xw


def cluster(centres, radius=0.6):
    """Group 3D detections of the same object seen from several frames."""
    groups = []
    for i, p in enumerate(centres):
        for g in groups:
            if np.linalg.norm(np.mean([centres[j] for j in g], 0) - p) < radius:
                g.append(i)
                break
        else:
            groups.append([i])
    return groups


def merge_pieces(recs, depths):
    """Put every piece in one metric frame. Each piece gets its own metres-per-unit from the
    depth model; pieces that share a frame are then joined through that frame's pose (exact
    once both are metric). Returns (cams, per, stats): cams in metres (t metric, scale 1),
    per[name] = this frame's depth-model factor in that metric frame."""
    pieces, rejected = [], []
    for rec in recs:
        c = cameras(rec)
        try:
            s, per, st = metric_scale(c, depths)
        except ValueError:
            continue
        # In a sound piece every frame agrees on metres-per-unit; a broken one (wrong focal
        # length, degenerate motion) does not, and would bend the whole room.
        if st["frame_spread"] is not None and st["frame_spread"] > 0.12:
            rejected.append({"frames": len(c), "frame_spread": st["frame_spread"]})
            continue
        m = {}
        for n, v in c.items():
            if n not in per:
                continue
            m[n] = dict(v, t=v["t"] * s, center=v["center"] * s, obs=[(u, w, X * s) for u, w, X in v["obs"]])
        pieces.append({"cams": m, "per": {n: f / s for n, f in per.items() if n in m}, "scale": s,
                       "points": st["points_compared"]})
    if not pieces:
        raise ValueError("no piece of the reconstruction could be scaled with the depth model")
    base = max(pieces, key=lambda p: len(p["cams"]))
    cams, per = dict(base["cams"]), dict(base["per"])
    joined, left = [len(base["cams"])], [p for p in pieces if p is not base]
    while left:
        for p in left:
            shared = [n for n in p["cams"] if n in cams]
            if shared:
                break
        else:
            break
        n = max(shared, key=lambda k: len(p["cams"][k]["obs"]))
        Rb, tb = cams[n]["R"], cams[n]["t"]
        Rp, tp = p["cams"][n]["R"], p["cams"][n]["t"]
        R = Rb.T @ Rp                         # piece world -> merged world
        T = Rb.T @ (tp - tb)
        for k, v in p["cams"].items():
            if k in cams:
                continue
            Rk = v["R"] @ R.T
            tk = v["t"] - Rk @ T
            cams[k] = dict(v, R=Rk, t=tk, center=-Rk.T @ tk, down=Rk.T @ np.array([0.0, 1.0, 0.0]),
                           obs=[(u, w, R @ X + T) for u, w, X in v["obs"]])
            per[k] = p["per"][k]
        joined.append(len(p["cams"]))
        left.remove(p)
    stats = {"pieces": len(pieces), "pieces_joined": len(joined), "frames_per_piece": joined,
             "pieces_not_joined": [len(p["cams"]) for p in left], "pieces_rejected": rejected,
             "piece_scales": [round(p["scale"], 5) for p in pieces]}
    return cams, per, stats


def add_turning_frames(cams, per, names, image_dir, depths, min_inliers=60):
    """Frames filmed while turning or tilting on the spot have no parallax, so structure-from-
    motion often cannot place them (corners, ceiling tilts). Such a frame differs from its
    neighbour in time only by a rotation, which a 2D match measures exactly (H = K R K^-1).
    Each one is placed at its neighbour's position with that rotation, chaining outward from
    placed frames. Returns the names added."""
    import cv2
    sift = cv2.SIFT_create(2000)
    feats = {}

    def feat(n):
        if n not in feats:
            g = cv2.imread(str(Path(image_dir) / n), cv2.IMREAD_GRAYSCALE)
            feats[n] = sift.detectAndCompute(g, None) if g is not None else (None, None)
        return feats[n]

    bf = cv2.BFMatcher(cv2.NORM_L2)
    added, changed = [], True
    while changed:
        changed = False
        for i, n in enumerate(names):
            if n in cams or n not in depths:
                continue
            for j in (i - 1, i + 1, i - 2, i + 2):
                if not (0 <= j < len(names)) or names[j] not in cams:
                    continue
                nb = names[j]
                (k1, d1), (k2, d2) = feat(nb), feat(n)
                if d1 is None or d2 is None or len(k1) < 20 or len(k2) < 20:
                    continue
                good = [m for m, o in bf.knnMatch(d1, d2, k=2) if m.distance < 0.75 * o.distance]
                if len(good) < min_inliers:
                    continue
                src = np.float32([k1[m.queryIdx].pt for m in good])
                dst = np.float32([k2[m.trainIdx].pt for m in good])
                H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
                if H is None or mask.sum() < min_inliers or mask.mean() < 0.3:
                    continue
                K = cams[nb]["K"]
                M = np.linalg.inv(K) @ H @ K
                U, S, Vt = np.linalg.svd(M)
                if S[2] <= 0 or S[0] / S[2] > 1.15:     # not a pure rotation: skip
                    continue
                Rrel = U @ Vt
                if np.linalg.det(Rrel) < 0:
                    continue
                c = cams[nb]
                R = Rrel @ c["R"]
                t = -R @ c["center"]
                cams[n] = dict(c, R=R, t=t, center=c["center"], down=R.T @ np.array([0.0, 1.0, 0.0]), obs=[])
                per[n] = per[nb]
                added.append(n)
                changed = True
                break
    return added