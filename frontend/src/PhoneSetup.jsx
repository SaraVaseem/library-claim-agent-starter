/* How to use the phone as the laptop's camera. Shown until the camera is running. */

// names phone-webcam apps give their camera in Chrome
const PHONE_CAMS = /iriun|camo|droidcam|epoccam|continuity|iphone|android|ivcam/i;

export function looksLikePhone(label) {
  return PHONE_CAMS.test(label || "");
}

export default function PhoneSetup({ open }) {
  return (
    <details className="lc-card lc-setup" open={open}>
      <summary>Connect your phone as the camera</summary>
      <p className="lc-muted">
        The sweep is filmed with your phone's camera while this page runs on your laptop.
        Do this once before you start:
      </p>
      <ol className="lc-steps">
        <li>
          <strong>Install a phone-webcam app on both devices.</strong> Iriun Webcam works on iPhone and
          Android with Windows and Mac (other apps such as Camo or DroidCam work too). Install the phone
          app and the matching laptop app.
        </li>
        <li>
          <strong>Connect them.</strong> Open the app on both, follow its instructions (same Wi-Fi, or a
          USB cable), and check that the phone's picture appears in the laptop app.
        </li>
        <li>
          <strong>Choose it in Chrome.</strong> Open <code>chrome://settings/content/camera</code> (Settings
          → Privacy and security → Site settings → Camera) and pick <em>Iriun Webcam</em>, or your
          app's camera, from the list.
        </li>
        <li>
          <strong>Reload this page and press Start camera.</strong> You should see what the phone sees,
          with its back camera facing the shelves.
        </li>
      </ol>
    </details>
  );
}