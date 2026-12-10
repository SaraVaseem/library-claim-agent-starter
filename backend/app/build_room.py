"""Phase 7: room measurements from the same sweep. Floor area, wall area, ceiling height and
shelving-covered wall area, with how each number was found.

  python build_room.py mxf74t9sr58mcq --sweep 1
  python build_room.py mxf74t9sr58mcq --sweep 1 --depth-size Large   # slower, more accurate depth

7A  pycolmap structure-from-motion on the sharp frames: camera path + sparse 3D model
7B  scale to metres: Depth Anything V2 Metric Indoor compared with the model at every
    reconstructed point; then books of known height (Phase 4) as an independent ruler, which
    replaces the depth model's scale when at least 5 book sightings agree
7C  floor plane, room axes, footprint (outline of the filmed walls, or the rectangle between
    the outermost walls), floor area in m2 and ft2
7D  ceiling height, wall area = perimeter x height - doors/windows (YOLOE, merged in 3D);
    shelving-covered wall area from the Phase 6 shelving items
Outputs sessions/<id>/room.json and room/topdown.png (footprint, walls, camera path).
SfM results and depth maps are cached in sessions/<id>/room/; --redo-sfm starts over.
"""
import argparse, csv, importlib.util, json, math, statistics, sys, time
from pathlib import Path
import cv2
import numpy as np

def load(name):
    p = next(iter(sorted(Path().glob(f"*/{name}.py"))), Path(f"{name}.py"))
    sys.path.insert(0, str(p.parent))
    spec = importlib.util.spec_from_file_location(name, p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--sweep", type=int)
    ap.add_argument("--max-frames", type=int, default=100,
                    help="sharp frames used (evenly spread); more = slower, the packet is due 5 min after the sweep")
    ap.add_argument("--overlap", type=int, default=15, help="frames matched to each frame (walking order)")
    ap.add_argument("--depth-size", choices=["Small", "Base", "Large"], default="Base")
    ap.add_argument("--depth-dir", help="use precomputed depth maps (<frame>.npy, metres) instead of the model")
    ap.add_argument("--stride", type=int, default=8, help="depth pixels sampled per frame (every Nth)")
    ap.add_argument("--no-openings", action="store_true")
    ap.add_argument("--openings-model", default="yoloe-26x-seg.pt")
    ap.add_argument("--redo-sfm", action="store_true")
    a = ap.parse_args()

    rr, rg = load("room_recon"), load("room_geometry")
    sdir = Path() / "sessions" / a.session
    work = sdir / "room"
    work.mkdir(exist_ok=True)

    # ---- frames: sharp ones, in walking order, evenly thinned -------------------------------
    ev = [json.loads(l) for l in (sdir / "events.jsonl").read_text().splitlines() if l.strip()]
    frames = sorted((e for e in ev if e["kind"] == "frame"), key=lambda e: e["n"])
    if a.sweep:
        sw = json.loads((sdir / f"sweep_{a.sweep}.json").read_text())
        frames = [f for f in frames if sw["start_frame_n"] < f["n"] <= sw["end_frame_n"]]
    qcsv = sdir / "quality.csv"
    if qcsv.exists():
        with open(qcsv, newline="", encoding="utf-8") as fh:
            sharp = {r["file"] for r in csv.DictReader(fh) if r["sharp"] == "1"}
        frames = [f for f in frames if f["file"] in sharp]
    elif frames and "sharp" in frames[-1]:
        frames = [f for f in frames if f.get("sharp")]
    if len(frames) > a.max_frames:
        frames = [frames[int(i * len(frames) / a.max_frames)] for i in range(a.max_frames)]
    names = [Path(f["file"]).name for f in frames]
    if len(names) < 10:
        raise SystemExit(f"only {len(names)} sharp frames: not enough to reconstruct the room")

    # ---- 7A: structure from motion (cached) ------------------------------------------------
    import pycolmap
    pieces_dir = work / "pieces"
    t0 = time.time()
    if pieces_dir.exists() and any(pieces_dir.iterdir()) and not a.redo_sfm:
        recs = [pycolmap.Reconstruction(str(p)) for p in sorted(pieces_dir.iterdir())]
        print(f"reusing {len(recs)} reconstructed piece(s) in {pieces_dir}")
    else:
        recs = rr.run_sfm(sdir / "frames", names, work, overlap=a.overlap)
        if not recs:
            raise SystemExit("structure-from-motion failed: frames too blurry, too few, or too little overlap")
        for i, r in enumerate(recs):
            (pieces_dir / str(i)).mkdir(parents=True, exist_ok=True)
            r.write(str(pieces_dir / str(i)))
        print(f"reconstructed {len(recs)} piece(s) {[r.num_reg_images() for r in recs]} of {len(names)} "
              f"frames in {time.time() - t0:.0f}s")
    registered = {im.name for r in recs for im in r.images.values() if im.has_pose}
    names = sorted(set(names) | registered)       # a cached reconstruction may hold other frames

    # ---- 7B: metric depth, then pieces joined in metres -------------------------------------
    depths, model = {}, None
    ddir = work / "depth"
    ddir.mkdir(exist_ok=True)
    for name in sorted(registered):
        if a.depth_dir:
            p = Path(a.depth_dir) / f"{Path(name).stem}.npy"
            if p.exists():
                depths[name] = np.load(p).astype(np.float32)
            continue
        cache = ddir / f"{Path(name).stem}_{a.depth_size}.npy"
        if cache.exists():
            depths[name] = np.load(cache).astype(np.float32)
            continue
        if model is None:
            model = rr.DepthModel(a.depth_size)
            print(f"depth model: {model.name} on {model.dev}")
        D = model(cv2.imread(str(sdir / "frames" / name)))
        np.save(cache, D.astype(np.float16))
        depths[name] = D
    # frames the reconstruction could not place (turning or tilting on the spot) need depth too
    for name in names:
        if name in depths:
            continue
        if a.depth_dir:
            p = Path(a.depth_dir) / f"{Path(name).stem}.npy"
            if p.exists():
                depths[name] = np.load(p).astype(np.float32)
            continue
        cache = ddir / f"{Path(name).stem}_{a.depth_size}.npy"
        if cache.exists():
            depths[name] = np.load(cache).astype(np.float32)
            continue
        if model is None:
            model = rr.DepthModel(a.depth_size)
        D = model(cv2.imread(str(sdir / "frames" / name)))
        np.save(cache, D.astype(np.float16))
        depths[name] = D
    cams, per, sstats = rr.merge_pieces(recs, depths)
    turned = rr.add_turning_frames(cams, per, names, sdir / "frames", depths)
    sstats["frames_placed_by_rotation"] = len(turned)
    scale = 1.0                                   # cams are already in metres
    flags = []
    if sstats["pieces_rejected"]:
        flags.append(f"{len(sstats['pieces_rejected'])} piece(s) of the reconstruction were internally "
                     f"inconsistent and left out ({sum(p['frames'] for p in sstats['pieces_rejected'])} frames)")
    if sstats["pieces_not_joined"]:
        flags.append(f"{len(sstats['pieces_not_joined'])} piece(s) of the sweep share no frame with the rest "
                     f"({sum(sstats['pieces_not_joined'])} frames left out): parts of the room may be missing")
    if len(cams) < 0.6 * len(names):
        flags.append(f"only {len(cams)}/{len(names)} frames placed in 3D: parts of the room may be missing")
    scale_basis = (f"depth model ({'precomputed' if a.depth_dir else a.depth_size}), "
                   f"{sstats['pieces_joined']} piece(s) joined through shared frames")

    books = []
    if (sdir / "book_count.json").exists() and (sdir / "book_records.json").exists():
        recs = {b["track_id"]: b for b in json.loads((sdir / "book_records.json").read_text())["books"]}
        for b in json.loads((sdir / "book_count.json").read_text())["books"]:
            r = recs.get(b["id"])
            if r and r.get("status") == "identified" and r.get("spine_height_cm") \
                    and str(r.get("dims_source", "")).startswith("database"):
                books.append({"height_cm": r["spine_height_cm"], "sightings": b["sightings"]})
    corr, bstats = rr.book_scale(cams, depths, per, scale, books)
    depth_only_scale = scale
    if corr is not None and bstats["spread"] < 0.15 and 0.75 <= corr <= 1.33:
        scale *= corr
        scale_basis += f"; corrected by {corr:.3f} from {bstats['sightings']} sightings of books of known height"
    elif corr is not None and bstats["spread"] >= 0.15:
        flags.append(f"books disagree with each other (spread {bstats['spread']:.0%}): depth-model scale kept")
    elif corr is not None:
        flags.append(f"books say the depth model is off by {corr:.2f}x, beyond the 25% it is trusted to "
                     f"correct: depth-model scale kept, check the reconstruction")

    # ---- dense cloud ---------------------------------------------------------------------
    P = rr.dense_points(cams, depths, per, scale, stride=a.stride)
    vox = np.unique(np.floor(P / 0.03).astype(np.int64), axis=0, return_index=True)[1]
    P = P[vox]
    centers = np.array([c["center"] for c in cams.values()]) * scale
    downs = np.array([c["down"] for c in cams.values()])

    # ---- doors and windows (merged in 3D) ----------------------------------------------------
    openings, open_list = 0.0, []
    if not a.no_openings:
        det_path = work / f"openings_{Path(a.openings_model).stem}.json"
        dets = json.loads(det_path.read_text()) if det_path.exists() else None
        if dets is None:
            from ultralytics import YOLOE
            m = YOLOE(a.openings_model)
            m.set_classes(["door", "window"])
            dets = {}
            for name in list(cams)[::2]:
                r = m.predict(str(sdir / "frames" / name), conf=0.3, verbose=False)[0]
                dets[name] = [{"box": [float(v) for v in b.xyxy[0].tolist()], "cls": r.names[int(b.cls[0])],
                               "conf": float(b.conf[0])} for b in r.boxes]
            det_path.write_text(json.dumps(dets))
        for kind in ("door", "window"):
            got = []
            for name, ds in dets.items():
                if name not in per:
                    continue
                for d in ds:
                    if d["cls"] != kind:
                        continue
                    sz = rr.object_size(cams[name], depths[name], per[name], scale, d["box"])
                    if sz and 0.3 < sz[0] < 4 and 0.3 < sz[1] < 3.5:
                        got.append(sz)
            for g in rr.cluster([s[2] for s in got]):
                w = statistics.median(got[i][0] for i in g)
                h = statistics.median(got[i][1] for i in g)
                open_list.append({"kind": kind, "width_m": round(w, 2), "height_m": round(h, 2),
                                  "area_m2": round(w * h, 2), "sightings": len(g)})
                openings += w * h

    room = rg.analyze(P, centers, downs, openings_m2=openings)
    frame = room.pop("_frame")

    # ---- shelving-covered wall (Phase 6 items) -------------------------------------------------
    shelving, shelf_list = 0.0, []
    if (sdir / "items.json").exists():
        for it in json.loads((sdir / "items.json").read_text())["items"]:
            if it.get("category") != "shelving":
                continue
            name = Path(it["frame_ref"]).name
            if name not in per:
                shelf_list.append({"id": it["id"], "note": "its frame was not placed in 3D: not measured"})
                continue
            sz = rr.object_size(cams[name], depths[name], per[name], scale, it["box"])
            if sz:
                shelf_list.append({"id": it["id"], "width_m": round(sz[0], 2), "height_m": round(sz[1], 2),
                                   "area_m2": round(sz[0] * sz[1], 2)})
                shelving += sz[0] * sz[1]
    room.update(shelving_covered_wall_m2=round(shelving, 2),
                shelving_covered_wall_ft2=round(shelving * rg.SQFT, 1), shelving=shelf_list,
                openings=open_list, scale_m_per_unit=round(scale, 5), scale_basis=scale_basis,
                depth_only_floor_area_m2=round(room["floor_area_m2"] * (depth_only_scale / scale) ** 2, 2),
                reconstruction=sstats, book_check=bstats, frames_used=len(names),
                frames_placed=len(cams), points=len(P))
    room["flags"] = flags + room["flags"]
    (sdir / "room.json").write_text(json.dumps(room, indent=2))

    # ---- top-down picture for the report -----------------------------------------------------
    up, d = np.array(room["up"]), frame["d"]
    hgt = P @ up + d
    band = P[(hgt > 0.3) & (hgt < 1.8)]
    xy = np.c_[band @ frame["e1"], band @ frame["e2"]] @ frame["rot"]
    cxy = np.c_[centers @ frame["e1"], centers @ frame["e2"]] @ frame["rot"]
    lo = np.minimum(xy.min(0), cxy.min(0)) - 0.5
    px = 100
    size = (np.maximum(xy.max(0), cxy.max(0)) + 0.5 - lo) * px
    img = np.full((int(size[1]) + 1, int(size[0]) + 1, 3), 255, np.uint8)
    for x, y in ((xy - lo) * px).astype(int):
        img[y, x] = (150, 150, 150)
    if room["outline"]:
        cv2.polylines(img, [((np.array(room["outline"]) - lo) * px).astype(np.int32)], True, (40, 40, 220), 2)
    cv2.polylines(img, [((cxy - lo) * px).astype(np.int32)], False, (200, 120, 0), 2)
    cv2.putText(img, f"{room['floor_area_m2']} m2 floor, {room['wall_area_m2']} m2 walls, "
                     f"ceiling {room['ceiling_height_m']} m", (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)
    cv2.imwrite(str(work / "topdown.png"), cv2.flip(img, 0))

    print(f"\nscale: {scale_basis}")
    print(f"room {room['length_m']} x {room['width_m']} m, ceiling {room['ceiling_height_m']} m "
          f"({room['ceiling_basis']})")
    print(f"floor {room['floor_area_m2']} m2 = {room['floor_area_ft2']} ft2  [{room['footprint']}]")
    print(f"walls {room['wall_area_m2']} m2 = {room['wall_area_ft2']} ft2 (gross {room['wall_area_gross_m2']}, "
          f"openings {room['openings_m2']} from {len(open_list)} doors/windows)")
    print(f"shelving covers {room['shelving_covered_wall_m2']} m2 of wall ({len(shelf_list)} units)")
    for f in room["flags"]:
        print(f"  FLAG: {f}")
    print(f"-> {sdir / 'room.json'}, {work / 'topdown.png'}")


if __name__ == "__main__":
    main()