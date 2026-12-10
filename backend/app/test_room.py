"""Phase 7 end-to-end check on a rendered room of known size (real pycolmap SfM, real geometry;
true depth maps stand in for the depth model). Takes a few minutes.
Run from this folder: python test_room.py"""
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

L, W, H = 5.0, 4.0, 2.6                       # room, metres
IW, IH, F = 960, 540, 650.0                   # camera
rng = np.random.default_rng(3)


PX = 4   # texture pixels per cm: fine detail, like real walls and spines


def texture(w_m, h_m, seed):
    r = np.random.default_rng(seed)
    t = np.full((int(h_m * 100 * PX) + 2, int(w_m * 100 * PX) + 2, 3), r.integers(110, 200, 3), np.uint8)
    for size, count in ((40, 0.4), (12, 3), (4, 12)):          # multi-scale blobs
        for _ in range(int(w_m * h_m * 100 * count)):
            x, y = int(r.integers(0, t.shape[1])), int(r.integers(0, t.shape[0]))
            s = int(r.integers(2, size))
            cv2.rectangle(t, (x, y), (x + s, y + int(r.integers(2, size))),
                          tuple(int(c) for c in r.integers(0, 255, 3)), -1)
    t = np.clip(t.astype(np.int16) + r.normal(0, 10, t.shape), 0, 255).astype(np.uint8)
    return cv2.GaussianBlur(t, (3, 3), 0)


TEX = {"x0": texture(W, H, 1), "xL": texture(W, H, 2), "y0": texture(L, H, 3), "yW": texture(L, H, 4),
       "floor": texture(L, W, 5), "ceil": texture(L, W, 6)}
BOOKS = []                                    # 12 books on the x=0 wall, 24 cm tall
y = 1.2
for k in range(12):
    bw = 0.03 + 0.01 * (k % 3)
    BOOKS.append((y, y + bw, 1.0, 1.24))
    cv2.rectangle(TEX["x0"], (int(y * 100 * PX), 100 * PX), (int((y + bw) * 100 * PX), 124 * PX),
                  tuple(int(c) for c in rng.integers(0, 255, 3)), -1)
    y += bw + 0.005


def look(C, yaw, pitch):
    f = np.array([math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), math.sin(pitch)])
    r = np.cross(f, [0, 0, 1.0]); r /= np.linalg.norm(r)
    dn = np.cross(f, r)
    Rwc = np.stack([r, dn, f], 1)              # columns: camera x, y, z in world
    return Rwc


def render(C, Rwc):
    vs, us = np.mgrid[0:IH, 0:IW]
    dc = np.stack([(us - IW / 2) / F, (vs - IH / 2) / F, np.ones_like(us, float)], -1).reshape(-1, 3)
    d = dc @ Rwc.T
    best_t = np.full(len(d), np.inf)
    col = np.zeros((len(d), 3), np.uint8)
    for ax, val, key, (a1, a2), (m1, m2) in ((0, 0, "x0", (1, 2), (W, H)), (0, L, "xL", (1, 2), (W, H)),
                                             (1, 0, "y0", (0, 2), (L, H)), (1, W, "yW", (0, 2), (L, H)),
                                             (2, 0, "floor", (0, 1), (L, W)), (2, H, "ceil", (0, 1), (L, W))):
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (val - C[ax]) / d[:, ax]
        P = C + t[:, None] * d
        ok = (t > 0) & (t < best_t) & (P[:, a1] >= -1e-6) & (P[:, a1] <= m1 + 1e-6) & (P[:, a2] >= -1e-6) & (P[:, a2] <= m2 + 1e-6)
        tex = TEX[key]
        u = np.clip((P[ok, a1] * 100 * PX).astype(int), 0, tex.shape[1] - 1)
        v = np.clip((P[ok, a2] * 100 * PX).astype(int), 0, tex.shape[0] - 1)
        col[ok] = tex[v, u]
        best_t[ok] = t[ok]
    return col.reshape(IH, IW, 3), best_t.reshape(IH, IW)


def project(C, Rwc, X):
    pc = Rwc.T @ (np.asarray(X) - C)
    if pc[2] <= 0.1:
        return None
    return F * pc[0] / pc[2] + IW / 2, F * pc[1] / pc[2] + IH / 2


# walk a loop 1.1 m from the walls facing outward, turning at corners, tilting at corners
poses = []
corners = [(1.1, 1.1), (L - 1.1, 1.1), (L - 1.1, W - 1.1), (1.1, W - 1.1)]
facing = [-math.pi / 2, 0.0, math.pi / 2, math.pi]          # wall each side looks at
for s in range(4):
    (x0, y0), (x1, y1) = corners[s], corners[(s + 1) % 4]
    n = max(2, int(math.dist((x0, y0), (x1, y1)) / 0.25))
    for k in range(n):
        u = k / n
        poses.append(((x0 + u * (x1 - x0), y0 + u * (y1 - y0), 1.45), facing[s], math.radians(-10)))
    for k in range(1, 6):                                    # turn the corner
        poses.append(((x1, y1, 1.45), facing[s] + k * math.pi / 2 / 5, math.radians(-10)))
    nxt = facing[(s + 1) % 4]                                # a slow tilt up to the ceiling and
    for deg in (0, 12, 24, 36, 48, 36, 24, 12, 0, -12, -24, -36, -24, -10):   # down to the floor
        poses.append(((x1 + 0.03 * math.cos(deg), y1, 1.45), nxt, math.radians(deg)))


def render_session(sid):
    sdir = Path() / "sessions" / sid
    shutil.rmtree(sdir, ignore_errors=True)
    (sdir / "frames").mkdir(parents=True)
    for sub in ("truedepth", "biased"):
        (sdir / sub).mkdir()
    ev, sights = [], {k: [] for k in range(len(BOOKS))}
    for n, (C, yaw, pitch) in enumerate(poses, 1):
        C = np.array(C)
        Rwc = look(C, yaw, pitch)
        img, depth = render(C, Rwc)
        name = f"{n:06d}.jpg"
        cv2.imwrite(str(sdir / "frames" / name), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        noisy = depth * (1 + rng.normal(0, 0.01, depth.shape))
        np.save(sdir / "truedepth" / f"{n:06d}.npy", noisy.astype(np.float32))
        np.save(sdir / "biased" / f"{n:06d}.npy", (noisy * 1.10).astype(np.float32))   # model 10% long
        ev.append({"kind": "frame", "n": n, "file": f"frames/{name}", "client_ts": n * 200,
                   "sharp": True, "keyframe": True})
        for k, (ya, yb, za, zb) in enumerate(BOOKS):
            pts = [project(C, Rwc, (0.0, yy, zz)) for yy in (ya, yb) for zz in (za, zb)]
            if any(p is None for p in pts):
                continue
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            if min(xs) > 10 and max(xs) < IW - 10 and min(ys) > 10 and max(ys) < IH - 10:
                sights[k].append({"n": n, "file": f"frames/{name}", "box": [min(xs), min(ys), max(xs), max(ys)],
                                  "conf": 0.9, "edge": False, "sharp": True})
    (sdir / "events.jsonl").write_text("\n".join(json.dumps(e) for e in ev) + "\n")
    books = [{"id": k + 1, "sightings": s} for k, s in sights.items() if s]
    (sdir / "book_count.json").write_text(json.dumps({"books": books}))
    (sdir / "book_records.json").write_text(json.dumps({"books": [
        {"track_id": b["id"], "status": "identified", "spine_height_cm": 24.0,
         "dims_source": "database: test"} for b in books]}))
    return sdir


def measure(sid, depth_dir):
    r = subprocess.run([sys.executable, str(Path() / "scripts" / "build_room.py"), sid,
                        "--depth-dir", str(depth_dir), "--no-openings"], capture_output=True, text=True)
    out = [l for l in r.stdout.splitlines() if not l.startswith(("I2", "W2"))]
    print("\n".join(out[-8:]))
    if r.returncode:
        print(r.stderr[-1500:])
    return json.loads((Path() / "sessions" / sid / "room.json").read_text())


true_floor, true_wall = L * W, 2 * (L + W) * H
print(f"{len(poses)} frames of a {L} x {W} x {H} m room: floor {true_floor} m2, walls {true_wall} m2")
sdir = render_session("_render_test")

r = measure("_render_test", sdir / "truedepth")          # reconstructs once; the next run reuses it
ef = (r["floor_area_m2"] - true_floor) / true_floor
ew = (r["wall_area_m2"] - true_wall) / true_wall
print(f"accurate depth: floor {r['floor_area_m2']} ({ef:+.1%}), walls {r['wall_area_m2']} ({ew:+.1%}), "
      f"ceiling {r['ceiling_height_m']}")
assert abs(ef) < 0.10 and abs(ew) < 0.15 and abs(r["ceiling_height_m"] - H) < 0.10, r
assert not any("ceiling" in f for f in r["flags"]), r["flags"]

r = measure("_render_test", sdir / "biased")
ef = (r["floor_area_m2"] - true_floor) / true_floor
ew = (r["wall_area_m2"] - true_wall) / true_wall
e0 = (r["depth_only_floor_area_m2"] - true_floor) / true_floor
print(f"depth 10% too long + books: floor {r['floor_area_m2']} ({ef:+.1%}; depth model alone {e0:+.1%}), "
      f"walls {r['wall_area_m2']} ({ew:+.1%})")
assert abs(ef) < 0.10 and abs(ew) < 0.15 and e0 > 0.15, r

shutil.rmtree(sdir, ignore_errors=True)
print("room checks passed")