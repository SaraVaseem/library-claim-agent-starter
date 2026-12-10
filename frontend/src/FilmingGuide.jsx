import { useEffect, useState } from "react";

/* Animated guide to filming the sweep. Each step shows what to do and why it matters.
   The same steps are in the agent's prompt (agent_prompt.py), so what the person sees and
   what the agent says agree. Animations stop for people who prefer reduced motion. */

const SKIN = "#d9a882";
const SKIN_DARK = "#b9825c";
const PHONE = "#1f2430";
const BOOK_COLORS = ["#8c4a3c", "#3f5e7a", "#6f7d4f", "#b08a3e", "#5b4a6b", "#9a6a4a", "#476b66", "#7a3f52"];

// deterministic "random" books along a shelf
function shelfBooks(x0, x1, bottom, seed, maxH = 34) {
  const out = [];
  let x = x0;
  let s = seed;
  const rnd = () => ((s = (s * 9301 + 49297) % 233280) / 233280);
  while (x < x1 - 4) {
    const w = Math.min(5 + Math.floor(rnd() * 7), x1 - x);
    const h = maxH - 10 + Math.floor(rnd() * 10);
    out.push({ x, y: bottom - h, w: w - 1, h, c: BOOK_COLORS[Math.floor(rnd() * BOOK_COLORS.length)] });
    x += w;
  }
  return out;
}

function Bookcase({ x, y, w, h, shelves = 4, seed = 3 }) {
  const row = h / shelves;
  return (
    <g>
      <rect x={x - 4} y={y - 4} width={w + 8} height={h + 8} rx="3" fill="#c9b59a" />
      <rect x={x} y={y} width={w} height={h} fill="#efe6d8" />
      {Array.from({ length: shelves }, (_, i) => (
        <g key={i}>
          {shelfBooks(x + 2, x + w - 2, y + row * (i + 1) - 3, seed + i * 7, row - 6).map((b, j) => (
            <rect key={j} x={b.x} y={b.y} width={b.w} height={b.h} fill={b.c} rx="0.6" />
          ))}
          <rect x={x} y={y + row * (i + 1) - 3} width={w} height="3" fill="#c9b59a" />
        </g>
      ))}
    </g>
  );
}

/* 1. Brace: phone in one hand, its bottom edge resting on the back of the other hand. */
function BraceScene() {
  return (
    <svg viewBox="0 0 320 220" role="img" aria-label="A phone held upright in one hand, its bottom edge resting on the back of the other hand">
      <g className="lc-anim-brace-shake">
        {/* motion lines while unsupported */}
        <g className="lc-anim-fade-out" stroke="#9aa3b2" strokeWidth="2.5" strokeLinecap="round">
          <path d="M126 52 q-8 10 0 20" fill="none" />
          <path d="M116 46 q-10 16 0 32" fill="none" />
          <path d="M230 52 q8 10 0 20" fill="none" />
          <path d="M240 46 q10 16 0 32" fill="none" />
        </g>
        {/* gripping hand: forearm from below left, palm behind the phone */}
        <path d="M0 214 L60 136 C72 120 94 106 120 101 L158 95 L158 142 L132 150 C112 157 96 170 84 186 L58 220 L0 220 Z"
          fill={SKIN} stroke={SKIN_DARK} strokeWidth="1.5" strokeLinejoin="round" />
        {/* phone */}
        <rect x="150" y="34" width="62" height="118" rx="9" fill={PHONE} />
        <rect x="155" y="42" width="52" height="98" rx="4" fill="#e9eef5" />
        {shelfBooks(157, 205, 78, 11, 26).map((b, i) => (
          <rect key={i} x={b.x} y={b.y} width={b.w} height={b.h} fill={b.c} />
        ))}
        <rect x="155" y="78" width="52" height="2" fill="#c9b59a" />
        {shelfBooks(157, 205, 118, 5, 26).map((b, i) => (
          <rect key={`b${i}`} x={b.x} y={b.y} width={b.w} height={b.h} fill={b.c} />
        ))}
        <rect x="155" y="118" width="52" height="2" fill="#c9b59a" />
        {/* thumb over the left edge, fingertips round the right edge */}
        <path d="M140 104 C150 96 166 94 176 97 C182 99 182 107 176 109 C166 112 152 113 144 114 C136 114 134 108 140 104 Z"
          fill={SKIN} stroke={SKIN_DARK} strokeWidth="1.5" />
        {[62, 78, 94, 110].map((y) => (
          <path key={y} d={`M208 ${y} h6 a6 6 0 0 1 0 12 h-6 z`} fill={SKIN} stroke={SKIN_DARK} strokeWidth="1.5" />
        ))}
      </g>
      {/* support hand, palm down, slides in from the right: the phone's bottom edge rests on it */}
      <g className="lc-anim-support-in">
        <path d="M320 150 H204 C176 150 146 151 116 155 C102 157 98 167 108 171 C142 177 174 181 204 183 H320 Z"
          fill={SKIN} stroke={SKIN_DARK} strokeWidth="1.5" strokeLinejoin="round" />
        <path d="M206 182 C196 190 176 195 160 194 C152 193 152 187 159 186 C174 184 188 180 198 176 Z"
          fill={SKIN} stroke={SKIN_DARK} strokeWidth="1.5" />
        <path d="M122 158 q-4 5 0 10 M134 157 q-4 5 0 10 M146 156 q-4 5 0 10" stroke={SKIN_DARK} strokeWidth="1.2" fill="none" />
        <path d="M232 156 q3 3 0 6 M246 156 q3 3 0 6 M260 156 q3 3 0 6" stroke={SKIN_DARK} strokeWidth="1" fill="none" opacity="0.7" />
      </g>
      <g className="lc-anim-pop-in">
        <circle cx="270" cy="60" r="16" fill="#1a7f4b" />
        <path d="M262 60 l6 6 l10 -12" stroke="#fff" strokeWidth="3" fill="none" strokeLinecap="round" strokeLinejoin="round" />
      </g>
    </svg>
  );
}

/* 2. Wide shot: step back until the whole bookcase or wall is in view. */
function WideScene() {
  return (
    <svg viewBox="0 0 320 220" role="img" aria-label="The camera frame widening until the whole bookcase fits">
      <rect x="0" y="196" width="320" height="24" fill="#e6e1d8" />
      <Bookcase x={92} y={34} w={136} h={156} />
      <g className="lc-anim-lamp">
        <rect x="262" y="120" width="4" height="76" fill="#6b6b6b" />
        <path d="M248 120 h32 l-8 -22 h-16 z" fill="#e7c76a" />
      </g>
      <g className="lc-anim-widen">
        <Viewfinder x={78} y={22} w={164} h={180} />
      </g>
      <g className="lc-anim-arrow-back" fill="#3a4250">
        <path d="M30 110 h28 M30 110 l9 -8 M30 110 l9 8" stroke="#3a4250" strokeWidth="3" strokeLinecap="round" fill="none" />
      </g>
    </svg>
  );
}

function Viewfinder({ x, y, w, h, color = "#e8590c" }) {
  const c = 14;
  const s = { stroke: color, strokeWidth: 3.5, fill: "none", strokeLinecap: "round" };
  return (
    <g>
      <path d={`M${x} ${y + c} V${y} H${x + c}`} {...s} />
      <path d={`M${x + w - c} ${y} H${x + w} V${y + c}`} {...s} />
      <path d={`M${x} ${y + h - c} V${y + h} H${x + c}`} {...s} />
      <path d={`M${x + w - c} ${y + h} H${x + w} V${y + h - c}`} {...s} />
    </g>
  );
}

/* 3. Close: bring the phone in until one shelf fills the screen; the spines come into focus. */
function CloseScene() {
  const spines = shelfBooks(150, 300, 190, 17, 120);
  return (
    <svg viewBox="0 0 320 220" role="img" aria-label="The phone moves close to one shelf until the book spines are large and sharp">
      <defs>
        <filter id="lc-soft" x="-10%" y="-10%" width="120%" height="120%">
          <feGaussianBlur stdDeviation="3">
            <animate attributeName="stdDeviation" values="3.5;3.5;0;0" keyTimes="0;0.3;0.6;1" dur="6s" repeatCount="indefinite" />
          </feGaussianBlur>
        </filter>
        <clipPath id="lc-screen"><rect x="146" y="36" width="158" height="158" rx="6" /></clipPath>
      </defs>
      <Bookcase x={14} y={40} w={96} h={140} shelves={4} seed={3} />
      <g className="lc-anim-target">
        <Viewfinder x={10} y={66} w={60} h={42} />
      </g>
      <path d="M118 96 H136" stroke="#3a4250" strokeWidth="3" strokeLinecap="round" />
      <path d="M128 88 l9 8 l-9 8" stroke="#3a4250" strokeWidth="3" fill="none" strokeLinecap="round" strokeLinejoin="round" />
      <g className="lc-anim-approach">
        <rect x="140" y="28" width="170" height="174" rx="12" fill={PHONE} />
        <g clipPath="url(#lc-screen)">
          <rect x="146" y="36" width="158" height="158" fill="#efe6d8" />
          <g filter="url(#lc-soft)">
            {spines.map((b, i) => (
              <g key={i}>
                <rect x={b.x} y={b.y} width={b.w} height={b.h} fill={b.c} />
                {b.w > 5 && (
                  <>
                    <rect x={b.x + b.w / 2 - 1.5} y={b.y + 12} width="3" height={b.h * 0.42} rx="1.5" fill="#f7f0e2" />
                    <rect x={b.x + b.w / 2 - 1.5} y={b.y + b.h * 0.62} width="3" height={b.h * 0.16} rx="1.5" fill="#f7f0e2" opacity="0.85" />
                  </>
                )}
              </g>
            ))}
            <rect x="146" y="190" width="158" height="4" fill="#c9b59a" />
          </g>
        </g>
      </g>
    </svg>
  );
}

/* 4. Slowly, shelf by shelf: along one shelf, down, back along the next. */
function ShelfByShelfScene() {
  return (
    <svg viewBox="0 0 320 220" role="img" aria-label="The camera frame moves slowly along each shelf in turn, top to bottom">
      <Bookcase x={40} y={24} w={240} h={176} shelves={4} seed={9} />
      <path d="M62 46 H258 V90 H62 V134 H258 V178 H62" stroke="#e8590c" strokeWidth="1.5" strokeDasharray="4 5" fill="none" opacity="0.6" />
      <g className="lc-anim-snake">
        <Viewfinder x={36} y={24} w={52} h={44} />
      </g>
    </svg>
  );
}

/* 5. Corners, ceiling and floor: walk round the room along the walls, never spin on the spot. */
function CornersScene() {
  const path = "M78 62 H242 Q258 62 258 78 V142 Q258 158 242 158 H78 Q62 158 62 142 V78 Q62 62 78 62 Z";
  return (
    <svg viewBox="0 0 320 220" role="img" aria-label="Seen from above: walking round the room along the walls, tilting up and down at each corner">
      <rect x="30" y="30" width="260" height="160" rx="4" fill="#f6f2ea" stroke="#3a4250" strokeWidth="5" />
      <rect x="40" y="30" width="110" height="10" fill="#9a6a4a" />
      <rect x="170" y="30" width="100" height="10" fill="#9a6a4a" />
      <rect x="280" y="60" width="10" height="90" fill="#9a6a4a" />
      <rect x="30" y="80" width="10" height="70" fill="#9a6a4a" />
      <rect x="120" y="180" width="80" height="10" fill="#f6f2ea" />
      <path d="M120 186 h80" stroke="#3a4250" strokeWidth="2" strokeDasharray="5 4" />
      <path d={path} stroke="#e8590c" strokeWidth="1.5" strokeDasharray="4 5" fill="none" opacity="0.7" />
      {[[62, 62], [258, 62], [258, 158], [62, 158]].map(([x, y], i) => (
        // pulse as the walker passes each corner (8 s loop): top-left, top-right, bottom-right, bottom-left
        <g key={i} className="lc-anim-corner" style={{ animationDelay: `${[7.5, 2.2, 3.5, 6.2][i]}s` }}>
          <circle cx={x} cy={y} r="13" fill="#fff" stroke="#3a4250" strokeWidth="1.5" />
          <path d={`M${x} ${y - 7} l-4 5 h8 z M${x} ${y + 7} l-4 -5 h8 z`} fill="#3a4250" />
        </g>
      ))}
      <g>
        <path d="M0 0 L-14 -30 L14 -30 Z" fill="#e8590c" opacity="0.28" />
        <circle r="8" fill="#3a4250" />
        <rect x="-3" y="-11" width="6" height="5" rx="1" fill="#e8590c" />
        <animateMotion dur="8s" repeatCount="indefinite" rotate="auto" path={path} />
      </g>
    </svg>
  );
}

const STEPS = [
  {
    key: "brace", title: "Brace the phone", Scene: BraceScene, seconds: 6,
    what: "Hold the phone upright in one hand and rest its bottom edge on the back of your other hand.",
    why: "Your lower hand works like a tripod. A steady camera gives sharp frames, and only sharp frames can be read.",
  },
  {
    key: "wide", title: "Start wide", Scene: WideScene, seconds: 6,
    what: "Step back until a whole bookcase or wall fits on screen, lamps, art and furniture included.",
    why: "Wide views are used to count every book and every other item, and to measure the room.",
  },
  {
    key: "close", title: "Come close to the spines", Scene: CloseScene, seconds: 6,
    what: "Then bring the phone close, about a hand-span (20–30 cm) away, until one shelf fills the screen and you can read the titles on it.",
    why: "Titles are read from these close views. From across the room the letters are too small to read.",
  },
  {
    key: "shelves", title: "Slowly, shelf by shelf", Scene: ShelfByShelfScene, seconds: 8,
    what: "Move along each shelf at a slow walking pace, then down to the next. Keep every shelf in view for a moment.",
    why: "Each book must be seen clearly in several frames to be counted once and read. Rushing blurs the spines.",
  },
  {
    key: "corners", title: "Corners, ceiling and floor", Scene: CornersScene, seconds: 8,
    what: "Walk round the room along the walls, turning at corners rather than spinning on the spot. At each corner, tilt up to the ceiling and down to the floor.",
    why: "Corners, ceiling and floor are where the room's size and height are measured.",
  },
];

export default function FilmingGuide({ startOpen = true }) {
  const [open, setOpen] = useState(startOpen);
  const [i, setI] = useState(0);
  const [playing, setPlaying] = useState(true);
  const reduced = typeof window !== "undefined"
    && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

  useEffect(() => setOpen(startOpen), [startOpen]);

  useEffect(() => {
    if (!open || !playing || reduced) return;
    const t = setTimeout(() => setI((x) => (x + 1) % STEPS.length), STEPS[i].seconds * 1000 * 2);
    return () => clearTimeout(t);
  }, [i, open, playing, reduced]);

  const step = STEPS[i];
  const { Scene } = step;
  return (
    <section className="lc-card lc-guide">
      <button className="lc-guide-toggle" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <span>How to film the room</span>
        <span className="lc-muted">{open ? "Hide" : `Show · ${STEPS.length} steps`}</span>
      </button>
      {open && (
        <>
          <div className="lc-guide-stage" key={step.key} style={{ "--lc-cycle": `${step.seconds}s` }}>
            <Scene />
          </div>
          <div className="lc-guide-text">
            <p className="lc-step-count">Step {i + 1} of {STEPS.length}</p>
            <h3>{step.title}</h3>
            <p>{step.what}</p>
            <p className="lc-why"><strong>Why it matters:</strong> {step.why}</p>
          </div>
          <div className="lc-guide-nav">
            <button className="lc-icon-btn" onClick={() => setI((i - 1 + STEPS.length) % STEPS.length)} aria-label="Previous step">‹</button>
            <div className="lc-dots" role="tablist">
              {STEPS.map((s, k) => (
                <button key={s.key} role="tab" aria-selected={k === i} aria-label={s.title}
                  className={k === i ? "lc-dot on" : "lc-dot"} onClick={() => setI(k)} />
              ))}
            </div>
            <button className="lc-icon-btn" onClick={() => setI((i + 1) % STEPS.length)} aria-label="Next step">›</button>
            {!reduced && (
              <button className="lc-text-btn" onClick={() => setPlaying((p) => !p)}>{playing ? "Pause" : "Play"}</button>
            )}
          </div>
        </>
      )}
    </section>
  );
}