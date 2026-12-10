/* After the sweep: the pipeline's progress, then the summary and links to the claim packet. */

const STAGES = ["Checking the footage", "Counting books", "Reading spines", "Identifying books",
  "Pricing books", "Identifying and pricing other items", "Measuring the room", "Writing the claim packet"];

const fmt = (s) => (s >= 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s} s`);

export default function PacketPanel({ packet, apiBase }) {
  if (!packet) return null;
  const at = STAGES.indexOf(packet.label);
  return (
    <section className="lc-card lc-packet">
      <h2>Claim packet</h2>
      {packet.type === "packet_ready" ? (
        <>
          <p className="lc-summary">{packet.summary}</p>
          <div className="lc-controls">
            <a className="lc-btn" href={`${apiBase}${packet.report_url}`} target="_blank" rel="noreferrer">Open report</a>
            <a className="lc-btn secondary" href={`${apiBase}${packet.packet_url}`} target="_blank" rel="noreferrer">claim_packet.json</a>
          </div>
          <p className="lc-muted">
            Ready {packet.seconds} s after the sweep ended.
            {packet.valid === false && " The evidence check found problems: see the top of the report."}
          </p>
        </>
      ) : packet.state === "error" ? (
        <p className="lc-error">Could not prepare the packet: {packet.detail}</p>
      ) : (
        <>
          <p className="lc-muted">Preparing the packet. This takes a few minutes; the assistant reads you a summary when it is ready.</p>
          {packet.seconds != null && (
            <p className="lc-muted">
              {fmt(packet.seconds)} so far
              {packet.quiet_s >= 15 && ` · working on "${packet.label}", no new output for ${fmt(packet.quiet_s)}`}
            </p>
          )}
          {packet.stalled && (
            <p className="lc-error">
              No output for {fmt(packet.quiet_s)}. It may be stuck (often a slow lookup): check the
              backend console. The last thing it printed was: {packet.last_line || "nothing yet"}
            </p>
          )}
          <ol className="lc-progress">
            {STAGES.map((s, k) => (
              <li key={s} className={k < at ? "done" : k === at ? "now" : ""}>{s}</li>
            ))}
          </ol>
        </>
      )}
    </section>
  );
}